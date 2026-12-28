// 单局战报 `/report/:match_id`：公开只读页。
// 从 ctx.params.rest 解析 match_id（仅正整数）；显示期次/场次、暂定/正式与
// 判负标识、双方与胜者、比分/时间/备注、称号汇总与事件明细（含 0 分称号）、
// 总榜名次变化（新上榜 / 反超登顶）、下一场已确定对阵；未录入或已作废（void）
// 显示友好说明并持续自动刷新。
// 每 5 秒串行轮询（后台暂停、visibilitychange 恢复、切页清理）；数据变化才重绘，
// 结果更正或作废撤下时自动刷新为最新内容或 404 说明。

import { el } from "../dom.js";
import { hubPageHeader, hubNav, periodHubStatuses } from "../hub-nav.js";
import { api, errorMessage } from "../api.js";
import {
  button,
  card,
  link,
  loadErrorNode,
  skeletonView,
  notice,
  pageHeading,
} from "../components.js";
import {
  REPORT_LINKS,
  REPORT_POLL_MS,
  isForfeitReport,
  nextMatchInfo,
  parseMatchId,
  rankChangeInfo,
  reportErrorInfo,
  reportEventDetailParts,
  reportEventName,
  reportEventTitle,
  reportEvents,
  reportFingerprint,
  reportForfeitNotice,
  reportHeadline,
  reportMatchMetaLines,
  reportRankChanges,
  reportScoreText,
  reportSeasonLine,
  reportSides,
  reportStatusBadges,
  reportStatusNotice,
  reportTitleChips,
} from "../report-utils.js";
import {
  deltaClass,
  formatSignedDelta,
  isMyRow,
  normalizePlayerId,
  titleChipText,
} from "../standings-utils.js";
import {
  buildReportViewModel,
  createShareModal,
  renderSharePages,
  reportIsOfficial,
} from "../share-image.js";

function errorStateKey(err) {
  const info = reportErrorInfo(err);
  const status = err && typeof err.status === "number" ? err.status : 0;
  const message = err && typeof err.message === "string" ? err.message : "";
  return `${info.kind}|${status}|${message}`;
}

function renderInvalidMatchId(view, raw) {
  const heading = hubPageHeader({
    title: "单局战报",
    subtitle: "单场对局的称号明细、名次变化与下一场",
    nav: hubNav("period", "bracket"),
  });
  const wrap = card("场次编号不合法");
  const reason =
    raw === undefined || raw === null || raw === ""
      ? "缺少场次编号"
      : `场次编号「${String(raw).slice(0, 40)}」不合法`;
  wrap.append(notice(`${reason}；请从分组与对阵页点击比赛进入单局战报。`, "error"));
  const actions = el("p", { class: "actions-row" });
  for (const item of REPORT_LINKS) {
    actions.append(link(item.href, item.label, { class: "btn btn-ghost" }));
  }
  wrap.append(actions);
  view.replaceChildren(heading, wrap);
}

export async function renderReport(view, ctx) {
  const rawId = ctx && ctx.params ? ctx.params.rest : undefined;
  const matchId = parseMatchId(rawId);
  if (matchId === null) {
    renderInvalidMatchId(view, rawId);
    return;
  }

  view.replaceChildren(skeletonView("cards"));
  const endpoint = `/api/reports/${matchId}`;
  const myId = normalizePlayerId(ctx && ctx.session ? ctx.session.player : null);

  let data = null;
  let errorInfo = null;
  let errorKey = "";
  let pollError = "";
  let lastFingerprint = "";
  let stopped = false;
  let timer = null;
  let inFlight = false;
  let pollSeq = 0;
  let shareBusy = false;
  let shareModal = null;
  let shareErrorText = "";
  let shareBtn = null;
  let shareMsgHost = null;

  try {
    data = await api.get(endpoint);
    lastFingerprint = reportFingerprint(data);
  } catch (err) {
    const info = reportErrorInfo(err);
    if (!info.canPoll) {
      view.replaceChildren(loadErrorNode(err, () => ctx.reload()));
      return;
    }
    errorInfo = info;
    errorKey = errorStateKey(err);
  }

  const reportPeriod = data && data.period ? data.period : null;
  const hub = hubNav(
    "period",
    "bracket",
    periodHubStatuses(reportPeriod ? reportPeriod.status : null, {}),
  );
  const heading = hubPageHeader({
    title: "单局战报",
    subtitle: "称号明细 · 名次变化 · 下一场对阵",
    rule: "单场对局的称号得分明细、总榜名次变化与下一场已确定对阵；录入结果后即可查看，暂定/正式自动更新。",
    nav: hub,
  });
  const statusHost = el("div");
  const shareHost = el("div");
  const sidesHost = el("div");
  const eventsHost = el("div");
  const rankHost = el("div");
  const nextHost = el("div");
  const linksHost = el("div");
  const footnote = el("p", { class: "footnote" });
  const pollHost = el("div", { class: "poll-status", "aria-live": "polite" });
  view.replaceChildren(
    heading,
    statusHost,
    shareHost,
    sidesHost,
    eventsHost,
    rankHost,
    nextHost,
    linksHost,
    footnote,
    pollHost,
  );

  function updatePollNote() {
    footnote.textContent = errorInfo
      ? `本页只读 · 每 ${Math.round(REPORT_POLL_MS / 1000)} 秒自动刷新（后台暂停）；结果录入/作废后自动更新。`
      : `本页只读 · 每 ${Math.round(REPORT_POLL_MS / 1000)} 秒自动刷新（后台暂停）；结果更正或作废后自动更新。`;
  }

  function updatePollError() {
    pollHost.textContent = pollError
      ? `状态刷新中…（网络异常，将自动重试：${pollError}）`
      : "";
  }

  function renderStatus() {
    const wrap = card("战报状态");
    const badges = el("div", { class: "status-line" });
    for (const badge of reportStatusBadges(data)) {
      badges.append(el("span", { class: badge.className }, badge.label));
    }
    wrap.append(badges);
    wrap.append(el("p", { class: "report-headline" }, reportHeadline(data)));
    const seasonLine = reportSeasonLine(data);
    if (seasonLine) wrap.append(el("p", { class: "meta" }, seasonLine));
    wrap.append(
      notice(
        reportStatusNotice(data),
        data.status === "provisional" ? "warning" : "info",
      ),
    );
    const forfeit = reportForfeitNotice(data);
    if (forfeit) wrap.append(notice(forfeit, "warning"));
    for (const line of reportMatchMetaLines(data)) {
      wrap.append(el("p", { class: "meta" }, line));
    }
    statusHost.append(wrap);
  }

  function renderSides() {
    const sides = reportSides(data);
    const forfeit = isForfeitReport(data);
    const wrap = card("对阵与胜者");
    const board = el("div", { class: "report-sides" });

    const makeSide = (side) => {
      const node = el("div", {
        class: `report-side${side.isWinner ? " winner" : ""}${
          side.isLoser && forfeit ? " forfeit-loser" : ""
        }`,
        "data-side": side.side,
      });
      const head = el("div", { class: "status-line" });
      head.append(
        el("span", { class: "report-side-tag" }, side.side === "a" ? "A 方" : "B 方"),
        el("strong", { class: "report-side-name" }, side.label),
      );
      if (side.isWinner) head.append(el("span", { class: "badge badge-mine" }, "胜者"));
      if (side.isLoser && forfeit) {
        head.append(el("span", { class: "badge badge-warn" }, "判负/弃权"));
      }
      node.append(head);

      const bits = [];
      if (side.sp !== null) bits.push(`队伍总 SP：${side.sp}`);
      if (side.captainNickname && !side.label.includes(side.captainNickname)) {
        bits.push(`话事人：${side.captainNickname}`);
      }
      if (bits.length) node.append(el("p", { class: "meta" }, bits.join(" · ")));

      if (side.members.length) {
        const members = el("div", { class: "report-members" });
        for (const member of side.members) {
          const mine = member.player_id !== null && member.player_id === myId;
          members.append(
            el(
              "span",
              { class: `badge ${member.isCaptain ? "badge-strong" : "badge-muted"}` },
              member.isCaptain ? `${member.nickname}（话事人）` : member.nickname,
              mine ? " · 我" : "",
            ),
          );
        }
        node.append(members);
      }
      return node;
    };

    board.append(makeSide(sides.a), makeSide(sides.b));
    wrap.append(board);

    const score = reportScoreText(data);
    if (score) wrap.append(el("p", { class: "report-score" }, `比分：${score}`));
    const winnerLabel = sides.a.isWinner
      ? sides.a.label
      : sides.b.isWinner
        ? sides.b.label
        : "";
    if (winnerLabel) {
      wrap.append(el("p", { class: "report-winner-line" }, `胜方：${winnerLabel}`));
    }
    sidesHost.append(wrap);
  }

  function renderEvents() {
    const wrap = card("称号与得分明细");
    const chips = reportTitleChips(data);
    if (chips.length) {
      const summaryBox = el("div");
      summaryBox.append(el("p", { class: "subhead" }, "称号汇总"));
      const chipsRow = el("div", { class: "standings-titles report-title-summary" });
      for (const item of chips) {
        const label = titleChipText(item);
        chipsRow.append(
          el(
            "span",
            {
              class: `badge title-chip ${deltaClass(item.delta)}`,
              "data-title-code": item.code || "unknown",
              title: label,
            },
            label,
          ),
        );
      }
      summaryBox.append(chipsRow);
      wrap.append(summaryBox);
    }

    const events = reportEvents(data);
    if (!events.length) {
      wrap.append(notice("本场暂无称号得分事件。", "info"));
      eventsHost.append(wrap);
      return;
    }
    wrap.append(el("p", { class: "subhead" }, `事件明细（${events.length} 条）`));
    const list = el("ul", { class: "report-event-list" });
    for (const event of events) {
      const item = el("li", { class: "report-event" });
      const head = el("div", { class: "report-event-head" });
      const eventTitleText = `${reportEventTitle(event)} ${formatSignedDelta(event.delta)}`;
      head.append(
        el(
          "span",
          {
            class: `badge title-chip ${deltaClass(event.delta)}`,
            "data-title-code": event.title_code || "unknown",
            title: eventTitleText,
          },
          eventTitleText,
        ),
        el("strong", { class: "report-event-player" }, reportEventName(event)),
      );
      if (isMyRow(event, myId)) head.append(el("span", { class: "badge badge-mine" }, "我"));
      item.append(head);
      const parts = reportEventDetailParts(event);
      if (parts.length) item.append(el("p", { class: "meta" }, parts.join(" · ")));
      list.append(item);
    }
    wrap.append(list);
    eventsHost.append(wrap);
  }

  function renderRankChanges() {
    const wrap = card("总榜名次变化");
    wrap.append(
      el(
        "p",
        { class: "meta" },
        "本场前后累计总榜对比（含此前已录入场次的正式/暂定增量）；「新上榜」「反超登顶」以服务端判定为准。",
      ),
    );
    const changes = reportRankChanges(data);
    if (!changes.length) {
      wrap.append(notice("本场没有影响总榜的选手。", "info"));
      rankHost.append(wrap);
      return;
    }
    const list = el("ul", { class: "rank-change-list" });
    for (const change of changes) {
      const info = rankChangeInfo(change);
      if (!info) continue;
      const mine = info.playerId !== null && info.playerId === myId;
      const item = el("li", { class: `rank-change${mine ? " is-mine" : ""}` });
      const head = el("div", { class: "rank-change-head" });
      head.append(el("strong", { class: "rank-change-name" }, info.nickname));
      if (mine) head.append(el("span", { class: "badge badge-mine" }, "我"));
      if (info.badge) head.append(el("span", { class: info.badgeClass }, info.badge));
      head.append(
        el(
          "span",
          { class: `rank-change-delta ${deltaClass(info.delta)}` },
          `${info.deltaText} 分`,
        ),
      );
      item.append(head);
      const move = info.movementText ? ` · ${info.movementText}` : "";
      item.append(el("p", { class: "meta" }, `${info.totalText} · ${info.rankText}${move}`));
      list.append(item);
    }
    wrap.append(list);
    rankHost.append(wrap);
  }

  // ---------- 分享战报图片（FR-13.5） ----------
  function renderShare() {
    shareHost.replaceChildren();
    shareBtn = null;
    shareMsgHost = null;
    if (!data) return;
    const official = reportIsOfficial(data);
    const statusLabel = official ? "正式" : "暂定";
    shareBtn = button("生成战报图片", {
      class: "btn-primary",
      onclick: () => generateReportImage(),
    });
    const hint = el(
      "p",
      { class: "meta" },
      `将生成${statusLabel}战报竖图（1080×1920，长标题/名次列表自动分页）；手机长按保存，桌面可在弹窗内点「下载图片」。`,
    );
    shareMsgHost = el("div");
    shareHost.append(card("分享战报", el("div", { class: "actions-row" }, shareBtn), hint, shareMsgHost));
    updateShareUi();
  }

  function updateShareUi() {
    if (!shareBtn || !shareMsgHost) return;
    shareBtn.disabled = shareBusy;
    shareBtn.textContent = shareBusy ? "生成中…" : "生成战报图片";
    if (shareErrorText) {
      shareMsgHost.replaceChildren(
        el(
          "div",
          { class: "share-msg" },
          notice(shareErrorText, "error"),
          button("重试", { class: "btn-small", onclick: () => generateReportImage() }),
        ),
      );
    } else {
      shareMsgHost.replaceChildren();
    }
  }

  function generateReportImage() {
    if (stopped || shareBusy) return;
    if (!data) {
      if (shareModal && shareModal.isOpen()) {
        shareModal.setError("当前战报暂不可用，请关闭后刷新页面。");
      }
      return;
    }
    const snapshot = data;
    shareBusy = true;
    shareErrorText = "";
    updateShareUi();
    if (!shareModal) {
      shareModal = createShareModal({
        title: "单局战报",
        onRegenerate: () => {
          generateReportImage();
        },
        onClose: () => {
          shareModal = null;
          updateShareUi();
        },
      });
    }
    const modal = shareModal;
    const official = reportIsOfficial(snapshot);
    modal.open({ subtitle: `${reportHeadline(snapshot)} · ${official ? "正式" : "暂定"}` });
    modal.setLoading("正在生成战报图片…");
    try {
      const model = buildReportViewModel(snapshot, { now: new Date() });
      const images = renderSharePages(model);
      modal.setImages(images, { subtitle: `${model.meta.subtitle} · ${model.meta.statusLabel}` });
    } catch (err) {
      const text = errorMessage(err) || "图片生成失败，请重试";
      modal.setError(text);
      shareErrorText = `战报图片生成失败：${text}`;
    } finally {
      shareBusy = false;
      updateShareUi();
    }
  }

  function renderNextMatch() {
    const wrap = card("下一场已确定对阵");
    const info = nextMatchInfo(data.next_match);
    if (!info) {
      const isFinal = data && data.stage === "final";
      wrap.append(
        notice(
          isFinal
            ? "已是本期决赛，没有下一场。"
            : "暂无下一场已确定对阵（后续场次双方尚未确定）。",
          "info",
        ),
      );
      nextHost.append(wrap);
      return;
    }
    wrap.append(el("p", { class: "bracket-next" }, info.text));
    if (info.finished) {
      const bits = [];
      if (info.winnerLabel) bits.push(`胜者：${info.winnerLabel}`);
      if (info.score) bits.push(`比分：${info.score}`);
      if (info.isForfeit) bits.push("判负");
      wrap.append(el("p", { class: "meta" }, `本场已结束${bits.length ? ` · ${bits.join(" · ")}` : ""}。`));
      if (info.matchId !== null) {
        wrap.append(
          el("p", { class: "actions-row" }, link(`/report/${info.matchId}`, "查看该场战报 →")),
        );
      }
    } else {
      wrap.append(
        el("p", { class: "meta" }, "下一场已确定双方的对阵；比赛时间待定（以群内通知为准）。"),
      );
    }
    const sides = el("div", { class: "report-next-sides" });
    const addSide = (label, members) => {
      if (!members.length) return;
      const box = el("div", { class: "report-next-side" });
      box.append(el("span", { class: "meta" }, `${label}：`));
      for (const member of members) {
        box.append(
          el(
            "span",
            { class: `badge ${member.isCaptain ? "badge-strong" : "badge-muted"}` },
            member.isCaptain ? `${member.nickname}（话事人）` : member.nickname,
          ),
        );
      }
      sides.append(box);
    };
    addSide(info.sideA, info.membersA);
    addSide(info.sideB, info.membersB);
    if (sides.childNodes.length) wrap.append(sides);
    nextHost.append(wrap);
  }

  function paintError() {
    statusHost.replaceChildren();
    shareHost.replaceChildren();
    shareBtn = null;
    shareMsgHost = null;
    sidesHost.replaceChildren();
    eventsHost.replaceChildren();
    rankHost.replaceChildren();
    nextHost.replaceChildren();
    linksHost.replaceChildren();
    if (!errorInfo) {
      updatePollNote();
      updatePollError();
      return;
    }
    const wrap = card(errorInfo.title);
    const errorKind =
      errorInfo.kind === "void" ||
      errorInfo.kind === "incomplete" ||
      errorInfo.kind === "not_found";
    wrap.append(notice(errorInfo.text, errorKind ? "error" : "warning"));
    wrap.append(
      el(
        "p",
        { class: "meta" },
        `场次编号 #${matchId} · 本页只读；每 ${Math.round(
          REPORT_POLL_MS / 1000,
        )} 秒自动刷新（后台暂停）。`,
      ),
    );
    const actions = el("p", { class: "actions-row" });
    actions.append(
      button("立即刷新", {
        class: "btn-ghost",
        onclick: () => pollOnce(),
      }),
    );
    for (const item of REPORT_LINKS) {
      actions.append(link(item.href, item.label, { class: "btn btn-ghost" }));
    }
    wrap.append(actions);
    statusHost.append(wrap);
    updatePollNote();
    updatePollError();
  }

  function paintReport() {
    statusHost.replaceChildren();
    shareHost.replaceChildren();
    sidesHost.replaceChildren();
    eventsHost.replaceChildren();
    rankHost.replaceChildren();
    nextHost.replaceChildren();
    linksHost.replaceChildren();
    if (!data) {
      paintError();
      return;
    }
    renderStatus();
    renderShare();
    renderSides();
    renderEvents();
    renderRankChanges();
    renderNextMatch();
    const actions = el("p", { class: "actions-row" });
    for (const item of REPORT_LINKS) {
      actions.append(link(item.href, item.label, { class: "btn btn-ghost" }));
    }
    linksHost.append(actions);
    updatePollNote();
    updatePollError();
  }

  function schedule() {
    if (stopped) return;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    if (typeof document !== "undefined" && document.hidden) return;
    if (inFlight) return;
    timer = setTimeout(() => {
      timer = null;
      pollOnce();
    }, REPORT_POLL_MS);
  }

  async function pollOnce() {
    if (stopped || inFlight) return;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    const seq = ++pollSeq;
    inFlight = true;
    try {
      const fresh = await api.get(endpoint);
      if (stopped || seq !== pollSeq) return;
      pollError = "";
      const key = reportFingerprint(fresh);
      const wasError = errorInfo !== null;
      errorInfo = null;
      errorKey = "";
      if (wasError || data === null || key !== lastFingerprint) {
        data = fresh;
        lastFingerprint = key;
        paintReport();
      } else {
        updatePollError();
        updatePollNote();
      }
    } catch (err) {
      if (stopped || seq !== pollSeq) return;
      const info = reportErrorInfo(err);
      if (info.canPoll) {
        const key = errorStateKey(err);
        pollError = "";
        if (errorInfo === null || key !== errorKey) {
          errorInfo = info;
          errorKey = key;
          data = null;
          lastFingerprint = "";
          paintError();
        } else {
          updatePollError();
        }
      } else if (data !== null || errorInfo !== null) {
        pollError = errorMessage(err);
        updatePollError();
      } else {
        errorInfo = info;
        errorKey = errorStateKey(err);
        paintError();
      }
    } finally {
      if (!stopped && seq === pollSeq) {
        inFlight = false;
        updatePollError();
        schedule();
      }
    }
  }

  function onVisibilityChange() {
    if (stopped) return;
    if (typeof document !== "undefined" && document.hidden) {
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
      return;
    }
    if (inFlight) return;
    pollOnce();
  }

  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", onVisibilityChange);
  }
  if (data) paintReport();
  else paintError();
  schedule();

  return () => {
    stopped = true;
    pollSeq += 1;
    if (shareModal) {
      const modal = shareModal;
      shareModal = null;
      modal.close();
    }
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", onVisibilityChange);
    }
  };
}
