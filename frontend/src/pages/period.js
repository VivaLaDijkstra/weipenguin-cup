// 本期出勤 `/period`：公开可看；话事人/候补发车、报名者上下车、
// 在任 4 席点关车门/重新开门/清车/开始选人；每 2 秒串行轮询（后台暂停、切页清理）。

import { el } from "../dom.js";
import { hubPageHeader, hubNav, periodHubStatuses, updateHubNav } from "../hub-nav.js";
import { api, errorMessage } from "../api.js";
import {
  button,
  card,
  link,
  loadErrorNode,
  skeletonView,
  messageArea,
  notice,
  pageHeading,
  showToast,
} from "../components.js";
import { electedViaLabel, formatDateTimeOr, formatPositions, seasonStatusLabel } from "../format.js";
import { stageNextStep } from "../next-step.js";
import {
  actionLabel,
  actionResultMessage,
  boardControls,
  buildActionSummaries,
  buildHonorMap,
  captainSourceLabel,
  clickerLabel,
  departControls,
  honorBadgeText,
  honorMapFingerprint,
  honorNamesFor,
  isPeriodTerminal,
  myRoleSummary,
  periodActionEndpoint,
  periodFingerprint,
  periodStatusLabel,
  seasonBanner,
  sortBySeq,
  sortCaptains,
  sortFormalCaptains,
  sortOnBoard,
  sortRoster,
  sortSubstitutes,
} from "../period-utils.js";

const POLL_MS = 2000;
const HONORS_POLL_MS = 15000;
const FROZEN_STATUSES = new Set(["closed", "drafting", "drafted", "settled"]);
const ACTION_BUTTON_KEYS = ["close", "reopen", "clear", "start_draft"];
const HONOR_NOTE_TEXT = "荣誉标识来自最近一次正式结算；结算后自动更新。";

function playerName(row, fallbackId) {
  if (row && row.nickname) return row.nickname;
  const id = row && row.player_id !== undefined ? row.player_id : fallbackId;
  return id !== undefined && id !== null ? `玩家 #${id}` : "未知玩家";
}

function isMe(row, myId) {
  return myId !== null && row && Number(row.player_id) === myId;
}

function presenceBadge(present) {
  return present
    ? el("span", { class: "badge badge-mine" }, "来")
    : el("span", { class: "badge badge-muted" }, "没来");
}

function seatedBadge(seated, source) {
  if (!seated) return el("span", { class: "badge badge-muted" }, "未在任");
  return el("span", { class: "badge badge-strong" }, source === "acting" ? "在任（顶班）" : "在任");
}

export async function renderPeriod(view, ctx) {
  view.replaceChildren(skeletonView("period"));
  let initial;
  try {
    initial = await api.get("/api/period");
  } catch (err) {
    view.replaceChildren(loadErrorNode(err, () => ctx.reload()));
    return;
  }

  let data = initial;
  let stopped = false;
  let timer = null;
  let pollSeq = 0;
  let inFlight = false;
  let busyAction = null;
  let lastKey = "";
  let pollError = "";
  let pendingConfirm = null;
  let honorMap = new Map();
  let honorStatus = "";
  let honorKey = "";
  let honorLoaded = false;
  let honorError = "";
  let honorSeq = 0;
  let honorTimer = null;
  let honorSignature = "";

  const initialPeriod = initial && initial.period ? initial.period : null;
  const hub = hubNav(
    "period",
    "period",
    periodHubStatuses(initialPeriod ? initialPeriod.status : null, {
      onBoardCount:
        initialPeriod && initialPeriod.boarding && Array.isArray(initialPeriod.boarding.on_board)
          ? initialPeriod.boarding.on_board.length
          : null,
      rosterCount: initialPeriod && Array.isArray(initialPeriod.roster) ? initialPeriod.roster.length : null,
    }),
  );
  const heading = hubPageHeader({
    title: "本期出勤",
    subtitle:
      "发车＝话事人点「发车」入席（4/4 即发车）· 上车＝报名者加入名单（前 16 位在车上，其余排队）· 4/4 关车门 · 4/4 开始选人",
    rule: "每期同一天：话事人点「发车」入席（4/4 发车），报名者上车（前 16 位在车上、其余排队），在任 4 席 4/4「关车门」冻结 20 人名单，再 4/4「开始选人」。页面每 2 秒自动刷新。",
    nav: hub,
  });
  const msg = messageArea();
  const statusHost = el("div");
  const honorNoteHost = el("div");
  const captainsHost = el("div");
  const actionsHost = el("div");
  const boardingHost = el("div");
  const rosterHost = el("div");
  const pollHost = el("div", { class: "poll-status", "aria-live": "polite" });
  view.replaceChildren(
    heading,
    msg.node,
    statusHost,
    honorNoteHost,
    captainsHost,
    actionsHost,
    boardingHost,
    rosterHost,
    pollHost,
  );

  // ---------- 荣誉标识 ----------
  function honorBadges(playerId) {
    const badges = [];
    for (const name of honorNamesFor(honorMap, playerId)) {
      const label = honorBadgeText(name);
      if (!label) continue;
      badges.push(
        el(
          "span",
          {
            class: "badge badge-strong",
            "data-honor": name,
            title: "荣誉标识来自最近一次正式结算",
          },
          label,
        ),
      );
    }
    return badges;
  }

  function honorNoteText() {
    let text = HONOR_NOTE_TEXT;
    if (honorError) {
      text += "（荣誉数据暂未加载，稍后自动重试）";
    } else if (honorLoaded && honorStatus !== "official") {
      text += "（尚无已结算期次，暂无荣誉标识）";
    }
    return text;
  }

  function renderHonorNote() {
    honorNoteHost.replaceChildren();
    if (!data || !data.period) return;
    honorNoteHost.append(el("p", { class: "meta honor-note" }, honorNoteText()));
  }

  function honorRefreshSignature(state) {
    if (!state || typeof state !== "object") return "";
    const period = state.period || null;
    const season = state.season || null;
    return [
      period && period.id !== undefined && period.id !== null ? period.id : "",
      period && period.period_no !== undefined && period.period_no !== null ? period.period_no : "",
      period && period.status ? period.status : "",
      season && season.status ? season.status : "",
    ].join("|");
  }

  async function fetchHonors() {
    if (stopped) return;
    const seq = ++honorSeq;
    try {
      const payload = await api.get("/api/honors?period=all");
      if (stopped || seq !== honorSeq) return;
      const nextMap = buildHonorMap(payload);
      const nextStatus = payload && typeof payload.status === "string" ? payload.status : "";
      const nextKey = `${nextStatus}|${honorMapFingerprint(nextMap)}`;
      const noteChanged = !honorLoaded || honorError !== "" || honorStatus !== nextStatus;
      honorLoaded = true;
      honorError = "";
      honorStatus = nextStatus;
      if (nextKey !== honorKey) {
        honorKey = nextKey;
        honorMap = nextMap;
        paint();
      } else if (noteChanged) {
        renderHonorNote();
      }
    } catch (_err) {
      if (stopped || seq !== honorSeq) return;
      const firstError = honorError === "";
      honorError = "network";
      if (firstError) renderHonorNote();
    } finally {
      if (!stopped && seq === honorSeq) scheduleHonors();
    }
  }

  function scheduleHonors() {
    if (stopped) return;
    if (honorTimer !== null) {
      clearTimeout(honorTimer);
      honorTimer = null;
    }
    if (typeof document !== "undefined" && document.hidden) return;
    if (data && isPeriodTerminal(data) && honorLoaded && !honorError) return;
    honorTimer = setTimeout(() => {
      honorTimer = null;
      fetchHonors();
    }, HONORS_POLL_MS);
  }

  function myId() {
    if (data && data.my && data.my.player_id !== undefined) return Number(data.my.player_id);
    if (ctx.session.player && ctx.session.player.player_id !== undefined) {
      const id = Number(ctx.session.player.player_id);
      return Number.isFinite(id) ? id : null;
    }
    return null;
  }

  function updatePollError() {
    pollHost.textContent = pollError ? `状态刷新失败：${pollError}（正在自动重试）` : "";
  }

  // ---------- 状态卡 ----------
  function renderStatus() {
    statusHost.replaceChildren();
    const season = data && data.season ? data.season : null;
    const period = data && data.period ? data.period : null;

    if (!period) {
      const wrap = card(season ? "暂无进行中的期次" : "赛事尚未开始");
      if (season) {
        wrap.append(
          el(
            "div",
            { class: "status-line" },
            el("span", { class: `badge status-${season.status}` }, seasonStatusLabel(season.status)),
            el("span", null, `赛季：${season.name || "S1"}`),
          ),
        );
        const banner = seasonBanner(season);
        if (banner) wrap.append(notice(banner.text, banner.kind));
      }
      const step =
        season && season.status === "ongoing"
          ? { href: "/", label: "返回赛事大厅" }
          : stageNextStep(season, {
              isPlayer: Boolean(ctx && ctx.session && ctx.session.player),
            });
      wrap.append(
        notice(
          season
            ? "当前没有进行中的期次，等待运营开启下一期。"
            : "赛季尚未初始化，请等待运营开放报名。",
          "info",
        ),
        el(
          "p",
          { class: "actions-row" },
          link(step.href, step.label, { class: "btn btn-primary" }),
        ),
      );
      statusHost.append(wrap);
      return;
    }

    const wrap = card(null);
    wrap.classList.add("season-accent-card");
    const line = el(
      "div",
      { class: "status-line" },
      el("span", { class: `badge status-${period.status}` }, periodStatusLabel(period.status)),
      el("span", { class: "badge badge-strong" }, `第 ${period.period_no} 期`),
      season
        ? el("span", { class: "badge" }, `赛季：${seasonStatusLabel(season.status)}`)
        : null,
    );
    wrap.append(line);

    const banner = seasonBanner(season);
    if (banner) wrap.append(notice(banner.text, banner.kind));

    // 我的身份 / 游客提示（已结算或赛季结束只读，不引导登录参与）
    const seasonEnded = Boolean(
      season && ["finished", "ended_early"].includes(season.status),
    );
    const locked = period.status === "settled" || seasonEnded;
    if (data.my) {
      const my = data.my;
      wrap.append(
        el(
          "div",
          { class: "status-line identity-line" },
          el("strong", null, `我的身份：${playerName(my)}`),
          ...honorBadges(my.player_id),
          el("span", { class: "badge badge-strong" }, myRoleSummary(data)),
        ),
      );
      if (!locked) {
        const bits = [];
        if (my.role === "captain" || my.role === "substitute") {
          bits.push(my.present ? "已点「发车」（来）" : "尚未点「发车」");
        }
        if (my.on_board) bits.push(`在车上（seq ${my.board_seq ?? "—"}）`);
        else if (my.queued) bits.push(`排队中（seq ${my.board_seq ?? "—"}）`);
        if (my.frozen) bits.push("车位冻结中（顶班话事人）");
        if (bits.length) wrap.append(el("p", { class: "meta" }, `我的状态：${bits.join(" · ")}`));
      }
    } else if (period.status === "settled") {
      // 已结算组合文案在下方阶段说明统一展示，避免同一提示出现两次
    } else if (seasonEnded) {
      wrap.append(notice("赛季已结束，本期不可再参与。", "info"));
    } else if (ctx.session.player) {
      wrap.append(notice("当前账号不在本期有效参与名单中，仅可只读围观。", "info"));
    } else if (["idle", "boarding"].includes(period.status)) {
      wrap.append(
        notice("你当前是游客（只读）。登录后可参与发车 / 上车。", "info"),
        el("p", { class: "actions-row" }, link("/login?next=/period", "登录后参与")),
      );
    } else if (period.status === "closed") {
      wrap.append(notice("本期已关车门，名单已冻结，仅可只读围观。", "info"));
    } else if (period.status === "drafting") {
      wrap.append(notice("选人进行中，仅可只读围观；可前往选人页查看实时轮次。", "info"));
    } else if (period.status === "drafted") {
      wrap.append(notice("选人已完成，等待赛果录入与结算，仅可只读围观。", "info"));
    } else {
      wrap.append(notice("当前期次不可参与，仅可只读围观。", "info"));
    }

    // 时间线
    const times = [];
    if (period.departed_at) times.push(`发车：${formatDateTimeOr(period.departed_at)}`);
    if (period.closed_at) times.push(`关车门：${formatDateTimeOr(period.closed_at)}`);
    if (period.draft_started_at) times.push(`开始选人：${formatDateTimeOr(period.draft_started_at)}`);
    if (period.drafted_at) times.push(`选人完成：${formatDateTimeOr(period.drafted_at)}`);
    if (period.settled_at) times.push(`结算：${formatDateTimeOr(period.settled_at)}`);
    if (times.length) wrap.append(el("p", { class: "meta" }, times.join(" · ")));

    // 阶段说明
    const boarding = period.boarding || {};
    const limit = Number(boarding.limit) || 16;
    const onBoardCount = Number(boarding.on_board_count) || 0;
    if (period.status === "idle") {
      wrap.append(
        el(
          "p",
          { class: "meta" },
          "尚未发车：正式/候补话事人点「发车」入席，坐满 4 席（4/4）即发车；无超时、无自动替补。",
        ),
      );
    } else if (period.status === "boarding") {
      wrap.append(
        notice(
          `已发车：在任 4 席话事人 4/4 点「关车门」（需车上 ≥${limit} 位宝可梦，当前 ${onBoardCount}/${limit}）；报名者在下方上车/下车。`,
          "info",
        ),
      );
    } else if (period.status === "closed") {
      wrap.append(
        notice(
          "已关车门：20 人名单已冻结。在任 4 席 4/4 点「开始选人」进入选人；如需换人，请先 3/4「重新开门」（旧快照作废）→ 重算在任 4 席 → 重新 4/4 关车门。",
          "ok",
        ),
      );
    } else if (period.status === "drafting") {
      wrap.append(
        notice("选人进行中：名单与在任 4 席已冻结，出勤操作停止。", "info"),
        el("p", { class: "actions-row" }, link("/draft", "前往选人页 →", { class: "btn btn-primary" })),
      );
    } else if (period.status === "drafted") {
      wrap.append(
        notice("选人已完成：四队名单与总 SP 已写入，等待赛果录入与结算。", "ok"),
        el("p", { class: "actions-row" }, link("/draft", "查看选人结果 →", { class: "btn btn-ghost" })),
      );
    } else if (period.status === "settled") {
      const seasonEndedForNotice = Boolean(
        season && ["finished", "ended_early"].includes(season.status),
      );
      wrap.append(
        notice(
          season && !seasonEndedForNotice
            ? `赛季仍在进行，当前第 ${period.period_no} 期已结算；名单与积分已锁定，下一期开放后再参与。`
            : `第 ${period.period_no} 期已结算，名单与积分已锁定。`,
          "info",
        ),
        el("p", { class: "actions-row" }, link("/draft", "查看选人结果 →", { class: "btn btn-ghost" })),
      );
    }

    statusHost.append(wrap);
  }

  // ---------- 话事人与候补 ----------
  function renderCaptains() {
    captainsHost.replaceChildren();
    const period = data && data.period;
    if (!period) return;
    const me = myId();
    const presenceFrozen = FROZEN_STATUSES.has(period.status);
    const wrap = card("话事人与候补");

    // 在任 4 席
    const seats = sortCaptains(period.captains || []);
    wrap.append(el("h4", { class: "subhead" }, `在任 4 席（${seats.length}/4）`));
    if (!seats.length) {
      wrap.append(el("p", { class: "muted" }, "尚无在任话事人：话事人点「发车」后入席；4 席坐满 4/4 即发车。"));
    } else {
      const list = el("div", { class: "roster-block" });
      for (const seat of seats) {
        const head = el(
          "div",
          { class: "player-head" },
          el("span", { class: "rank-badge" }, `#${seat.seed_no}`),
          el("span", { class: "player-name" }, playerName(seat)),
          ...honorBadges(seat.player_id),
          el("span", { class: "badge" }, captainSourceLabel(seat.source)),
          isMe(seat, me) ? el("span", { class: "badge badge-mine" }, "我") : null,
        );
        const metaBits = [];
        if (seat.source === "acting") {
          const replaced = seat.replaced_nickname || (seat.replaced_player_id ? `玩家 #${seat.replaced_player_id}` : "—");
          metaBits.push(`顶替：${replaced}`);
        }
        if (seat.sp !== null && seat.sp !== undefined) metaBits.push(`SP ${seat.sp}`);
        if (seat.mmr !== null && seat.mmr !== undefined) metaBits.push(`MMR ${seat.mmr}`);
        const row = el("div", { class: "list-item" }, head);
        if (metaBits.length) row.append(el("p", { class: "meta" }, metaBits.join(" · ")));
        list.append(row);
      }
      wrap.append(list);
    }

    // 正式话事人
    const formal = sortFormalCaptains(period.formal_captains || []);
    wrap.append(el("h4", { class: "subhead" }, `正式话事人（${formal.length}/4）`));
    if (!formal.length) {
      wrap.append(el("p", { class: "muted" }, "暂无正式话事人信息。"));
    } else {
      const list = el("div", { class: "roster-block" });
      for (const f of formal) {
        const head = el(
          "div",
          { class: "player-head" },
          el("span", { class: "rank-badge" }, `原 ${f.base_seed_no} 号`),
          el("span", { class: "player-name" }, playerName(f)),
          ...honorBadges(f.player_id),
          presenceFrozen ? null : presenceBadge(Boolean(f.present)),
          seatedBadge(Boolean(f.seated), f.source),
          isMe(f, me) ? el("span", { class: "badge badge-mine" }, "我") : null,
        );
        const metaBits = [];
        if (f.elected_via) metaBits.push(`当选方式：${electedViaLabel(f.elected_via)}`);
        if (f.sp !== null && f.sp !== undefined) metaBits.push(`SP ${f.sp}`);
        if (f.mmr !== null && f.mmr !== undefined) metaBits.push(`MMR ${f.mmr}`);
        const row = el("div", { class: "list-item" }, head);
        if (metaBits.length) row.append(el("p", { class: "meta" }, metaBits.join(" · ")));
        list.append(row);
      }
      wrap.append(list);
    }

    // 候补话事人
    const substitutes = sortSubstitutes(period.substitutes || []);
    wrap.append(el("h4", { class: "subhead" }, `候补话事人（${substitutes.length}）`));
    if (!substitutes.length) {
      wrap.append(el("p", { class: "muted" }, "本期无候补话事人（有效候选不足 6 位）。"));
    } else {
      const list = el("div", { class: "roster-block" });
      for (const sub of substitutes) {
        const head = el(
          "div",
          { class: "player-head" },
          el("span", { class: "rank-badge" }, `第 ${sub.rank} 名`),
          el("span", { class: "player-name" }, playerName(sub)),
          ...honorBadges(sub.player_id),
          presenceFrozen ? null : presenceBadge(Boolean(sub.present)),
          seatedBadge(Boolean(sub.seated), "acting"),
          isMe(sub, me) ? el("span", { class: "badge badge-mine" }, "我") : null,
        );
        const metaBits = [];
        if (sub.seated) {
          metaBits.push("顶班在任 4 席，当期享话事人权限");
          if (sub.seed_no) metaBits.push(`${sub.seed_no} 号种子`);
        } else if (sub.present) {
          metaBits.push("已发车但未占席（正式优先）；照常可当宝可梦上车");
        } else {
          metaBits.push("候补话事人平时按普通报名者上车");
        }
        if (sub.sp !== null && sub.sp !== undefined) metaBits.push(`SP ${sub.sp}`);
        const row = el("div", { class: "list-item" }, head);
        row.append(el("p", { class: "meta" }, metaBits.join(" · ")));
        list.append(row);
      }
      wrap.append(list);
    }

    wrap.append(
      el(
        "p",
        { class: "actions-row" },
        link("/vote", "查看话事人投票结果 →", { class: "btn btn-ghost btn-small" }),
      ),
    );

    captainsHost.append(wrap);
  }

  // ---------- 动作计数与操作 ----------
  function renderActions() {
    actionsHost.replaceChildren();
    const period = data && data.period;
    if (!period) return;
    const wrap = card("动作计数与操作");
    const summaries = buildActionSummaries(data);

    wrap.append(
      el(
        "p",
        { class: "meta" },
        "计数来自服务端：刚完成的动作显示上一轮 x/N 与已点话事人；其余显示当前 epoch。",
      ),
    );

    // 五个动作进度 + 已点击话事人
    const progressList = el("div", { class: "action-progress-list" });
    for (const s of summaries) {
      const row = el("div", { class: "action-progress", "data-action": s.key });
      const head = el(
        "div",
        { class: "status-line" },
        el("strong", null, s.progress),
        s.completed ? el("span", { class: "badge badge-mine" }, "本轮已完成") : null,
        s.myClicked ? el("span", { class: "badge badge-strong" }, "我已点") : null,
        !s.completed && !s.allowed
          ? el("span", { class: "badge badge-muted" }, "当前状态不可用")
          : null,
      );
      row.append(head);
      const chips = el("div", { class: "clicker-row" });
      if (s.clickers.length) {
        for (const clicker of s.clickers) {
          chips.append(
            el(
              "span",
              {
                class: `click-chip${clicker.clicked ? " clicked" : ""}`,
                title: clicker.clicked ? "已点" : "未点",
              },
              `${clicker.clicked ? "✓" : "○"} ${clickerLabel(clicker)}`,
            ),
          );
        }
      } else {
        chips.append(el("span", { class: "muted" }, "暂无话事人点击记录"));
      }
      row.append(chips);
      progressList.append(row);
    }
    wrap.append(progressList);

    // 最近动作
    const last = data.last_action;
    if (last && last.action) {
      const at = last.at ? ` · ${formatDateTimeOr(last.at)}` : "";
      wrap.append(
        el(
          "p",
          { class: "meta" },
          `最近动作：${actionLabel(last.action)}（${last.count ?? "—"}/${last.required ?? "—"}${at} · 状态 → ${periodStatusLabel(last.status_after)}）`,
        ),
      );
    }

    // 已结算/赛季结束：动作记录仅展示，不出现参与按钮或登录引导
    const seasonState = data && data.season ? data.season : null;
    const seasonEndedAction = Boolean(
      seasonState && ["finished", "ended_early"].includes(seasonState.status),
    );
    if (period.status === "settled" || seasonEndedAction) {
      wrap.append(
        el(
          "p",
          { class: "meta" },
          period.status === "settled"
            ? "本期已结算，动作记录仅作展示；下一期开放后再参与。"
            : "赛季已结束，本期不可再参与。",
        ),
      );
      actionsHost.append(wrap);
      return;
    }

    // 未登录 / 无参与资格（只有仍开放发车/上车的阶段才引导登录参与）
    if (!data.my) {
      if (ctx.session.player) {
        wrap.append(notice("当前账号不在本期有效参与名单中，仅可只读围观。", "info"));
      } else if (["idle", "boarding"].includes(period.status)) {
        wrap.append(
          notice("登录后可参与发车 / 上车；话事人可操作关车门、重新开门、清车与开始选人。", "info"),
          el("p", { class: "actions-row" }, link("/login?next=/period", "登录后参与", { class: "btn btn-primary" })),
        );
      } else {
        wrap.append(
          notice("当前阶段出勤操作已关闭，仅可只读围观；登录入口在页面右上角。", "info"),
        );
      }
      actionsHost.append(wrap);
      return;
    }

    const my = data.my;
    const controls = el("div", { class: "personal-controls" });

    // 话事人/候补：发车 / 取消来
    const dc = departControls(data);
    if (dc) {
      const item = el("div", { class: "action-item" });
      const busy = busyAction === dc.action;
      if (dc.action === "undepart" && pendingConfirm === "undepart") {
        const line = el(
          "div",
          { class: "status-line" },
          button("确认取消来？", {
            class: "btn-danger",
            "data-action-btn": "confirm-undepart",
            disabled: Boolean(busyAction),
            onclick: () => requestAction("undepart"),
          }),
          button("取消", {
            class: "btn-ghost",
            "data-action-btn": "cancel-confirm",
            disabled: Boolean(busyAction),
            onclick: () => {
              pendingConfirm = null;
              paint();
            },
          }),
        );
        item.append(
          line,
          el(
            "span",
            { class: "action-hint action-hint-warn" },
            "再次确认取消来：会重算在任 4 席，可能挤出顶班候补并改变车上/排队顺序。",
          ),
        );
      } else {
        const btn = button(busy ? "提交中…" : dc.label, {
          class: dc.action === "undepart" ? "btn-ghost" : "btn-primary",
          "data-action-btn": dc.action,
          disabled: Boolean(busyAction) || !dc.enabled,
          onclick: () => requestAction(dc.action),
        });
        const line = el("div", { class: "status-line" }, btn);
        if (dc.clicked) line.append(el("span", { class: "badge badge-mine" }, "已点"));
        item.append(line);
        if (dc.hint) item.append(el("span", { class: "action-hint" }, dc.hint));
      }
      if (my.role === "substitute" && my.present && !my.seated && period.status !== "closed") {
        item.append(
          el("span", { class: "action-hint" }, "已点「发车」但未进在任 4 席（正式优先）；有空位时按候补顺位（第 5 → 第 6）补入。"),
        );
      }
      controls.append(item);
    }

    // 在任话事人：关车门 / 重新开门 / 清车 / 开始选人
    if (my.can_click_actions) {
      const grid = el("div", { class: "action-grid" });
      for (const key of ACTION_BUTTON_KEYS) {
        const s = summaries.find((item) => item.key === key);
        if (!s) continue;
        const busy = busyAction === key;
        const cls =
          key === "clear" ? "btn-danger" : key === "reopen" ? "btn-ghost" : "btn-primary";
        const item = el("div", { class: "action-item" });
        if (pendingConfirm === key) {
          const confirmBtn = button(`确认${s.label || key}？`, {
            class: cls,
            "data-action-btn": `confirm-${key}`,
            disabled: Boolean(busyAction),
            onclick: () => requestAction(key),
          });
          const cancelBtn = button("取消", {
            class: "btn-ghost",
            "data-action-btn": "cancel-confirm",
            disabled: Boolean(busyAction),
            onclick: () => {
              pendingConfirm = null;
              paint();
            },
          });
          item.append(el("div", { class: "status-line" }, confirmBtn, cancelBtn));
          item.append(
            el(
              "span",
              { class: "action-hint action-hint-warn" },
              key === "clear"
                ? "再次确认清车：会清空上车名单与冻结快照并回到未发车状态（不可撤销）。"
                : "再次确认开始选人：进入选人后 20 人名单冻结，不可返回修改。",
            ),
          );
        } else {
          const btn = button(busy ? "提交中…" : s.buttonLabel, {
            class: cls,
            "data-action-btn": key,
            disabled: Boolean(busyAction) || s.disabled,
            onclick: () => requestAction(key),
          });
          item.append(btn);
          if (s.hint) item.append(el("span", { class: "action-hint" }, s.hint));
        }
        grid.append(item);
      }
      controls.append(grid);
      controls.append(
        el(
          "p",
          { class: "meta" },
          "条件：关车门需已发车且车上 ≥16 人；重新开门 3/4（仅已关车门）；清车 2/4（已发车/已关车门，选人开始后不可清车）；开始选人 4/4（已关车门）。服务端校验为准，冲突会提示并刷新状态。",
        ),
      );
    } else if (my.is_seated_captain) {
      controls.append(
        notice(
          period.status === "drafting" || period.status === "drafted"
            ? "你是在任话事人；选人已开始，出勤按钮已冻结。"
            : "你是在任话事人；当前状态不可操作出勤按钮。",
          "info",
        ),
      );
    } else if (my.role === "captain") {
      controls.append(
        notice("你当前不在在任 4 席；仅当前在任 4 席（含顶班候补）可点关车门 / 重新开门 / 清车 / 开始选人。", "info"),
      );
    } else if (my.role === "substitute" && !my.seated) {
      controls.append(
        el(
          "p",
          { class: "meta" },
          "候补话事人平时按普通报名者参与上车；点「发车」后若正式话事人不足 4 位可顶班入席。",
        ),
      );
    }

    // 报名者/未在任候补：上车 / 下车
    const bc = boardControls(data);
    if (bc) {
      const item = el("div", { class: "action-item personal-board" });
      if (bc.stateLabel) {
        item.append(el("div", { class: "status-line" }, el("span", { class: "badge badge-strong" }, bc.stateLabel)));
      }
      const row = el("div", { class: "status-line" });
      if (bc.canBoard) {
        const busy = busyAction === "board";
        row.append(
          button(busy ? "提交中…" : "上车", {
            class: "btn-primary",
            "data-action-btn": "board",
            disabled: Boolean(busyAction),
            onclick: () => performWrite("board"),
          }),
        );
      }
      if (bc.canLeave) {
        const busy = busyAction === "leave";
        row.append(
          button(busy ? "提交中…" : "下车", {
            class: "btn-ghost",
            "data-action-btn": "leave",
            disabled: Boolean(busyAction),
            onclick: () => performWrite("leave"),
          }),
        );
      }
      if (row.childNodes.length) item.append(row);
      if (bc.hint) item.append(el("span", { class: "action-hint" }, bc.hint));
      if (bc.queued) {
        item.append(el("span", { class: "action-hint" }, "有人下车后排队者自然前移；不设候补队列与超时失效。"));
      }
      controls.append(item);
    } else if (my.role === "captain" || my.seated) {
      controls.append(
        el(
          "p",
          { class: "meta" },
          my.seated ? "在任话事人自动在 20 人名单中，无需上车/下车。" : "正式话事人自动在 20 人名单中，无需上车/下车。",
        ),
      );
    }

    wrap.append(controls);

    if (["drafting", "drafted", "settled"].includes(period.status)) {
      wrap.append(
        el("p", { class: "actions-row" }, link("/draft", "前往选人页 →", { class: "btn btn-primary" })),
      );
    }

    actionsHost.append(wrap);
  }

  // ---------- 车上 16 人与排队 ----------
  function renderBoarding() {
    boardingHost.replaceChildren();
    const period = data && data.period;
    if (!period) return;
    const boarding = period.boarding || {};
    const limit = Number(boarding.limit) || 16;
    const onBoard = sortOnBoard(boarding.on_board || []);
    const onBoardCount =
      boarding.on_board_count !== null && boarding.on_board_count !== undefined
        ? Number(boarding.on_board_count)
        : onBoard.length;
    const queue = sortBySeq(boarding.queue || []);
    const frozen = sortBySeq(boarding.frozen || []);
    const me = myId();

    const wrap = card(`车上宝可梦（${onBoardCount}/${limit}）`);
    wrap.append(
      el(
        "p",
        { class: "meta" },
        `在车上 ${onBoardCount}/${limit} · 排队 ${queue.length} 人 · 冻结车位 ${frozen.length} 个`,
      ),
    );
    if (FROZEN_STATUSES.has(period.status)) {
      wrap.append(
        el(
          "p",
          { class: "meta" },
          "已关车门：车上 16 人来自冻结的 20 人快照（slot_no 固定），不再重新排序。",
        ),
      );
    }

    wrap.append(el("h4", { class: "subhead" }, `在车上（${onBoard.length}）`));
    if (!onBoard.length) {
      wrap.append(
        el(
          "p",
          { class: "muted" },
          period.status === "idle" ? "尚未发车，暂无人在车上。" : "暂无人在车上。",
        ),
      );
    } else {
      const list = el("div", { class: "roster-block" });
      for (const row of onBoard) {
        const head = el(
          "div",
          { class: "player-head" },
          el("span", { class: "rank-badge" }, `#${row.slot_no ?? "—"}`),
          el("span", { class: "player-name" }, playerName(row)),
          ...honorBadges(row.player_id),
          isMe(row, me) || row.is_me ? el("span", { class: "badge badge-mine" }, "我") : null,
        );
        const bits = [];
        if (row.seq !== null && row.seq !== undefined) bits.push(`seq ${row.seq}`);
        if (row.sp !== null && row.sp !== undefined) bits.push(`SP ${row.sp}`);
        if (row.mmr !== null && row.mmr !== undefined) bits.push(`MMR ${row.mmr}`);
        if (Array.isArray(row.positions)) bits.push(`位置 ${formatPositions(row.positions)}`);
        const item = el("div", { class: "list-item" }, head);
        if (bits.length) item.append(el("p", { class: "meta" }, bits.join(" · ")));
        list.append(item);
      }
      wrap.append(list);
    }

    wrap.append(el("h4", { class: "subhead" }, `排队（${queue.length}）`));
    if (!queue.length) {
      wrap.append(el("p", { class: "muted" }, "暂无排队。"));
    } else {
      const list = el("div", { class: "roster-block" });
      for (const [qIdx, row] of queue.entries()) {
        const head = el(
          "div",
          { class: "player-head" },
          el("span", { class: "rank-badge" }, `排队第 ${qIdx + 1} 位`),
          el("span", { class: "player-name" }, playerName(row)),
          ...honorBadges(row.player_id),
          isMe(row, me) || row.is_me ? el("span", { class: "badge badge-mine" }, "我") : null,
        );
        const bits = [];
        if (row.seq !== null && row.seq !== undefined) bits.push(`seq ${row.seq}`);
        if (row.sp !== null && row.sp !== undefined) bits.push(`SP ${row.sp}`);
        if (row.mmr !== null && row.mmr !== undefined) bits.push(`MMR ${row.mmr}`);
        const item = el("div", { class: "list-item" }, head);
        if (bits.length) item.append(el("p", { class: "meta" }, bits.join(" · ")));
        list.append(item);
      }
      wrap.append(list);
    }

    if (frozen.length) {
      wrap.append(el("h4", { class: "subhead" }, `车位冻结（${frozen.length}）`));
      wrap.append(
        el("p", { class: "meta" }, "顶班候补原车位保留冻结、暂不占 16 个名额；被正式话事人挤出后按原 seq 恢复。"),
      );
      const list = el("div", { class: "roster-block" });
      for (const row of frozen) {
        const head = el(
          "div",
          { class: "player-head" },
          el("span", { class: "rank-badge" }, `seq ${row.seq ?? "—"}`),
          el("span", { class: "player-name" }, playerName(row)),
          ...honorBadges(row.player_id),
          el("span", { class: "badge badge-warn" }, "冻结"),
          isMe(row, me) || row.is_me ? el("span", { class: "badge badge-mine" }, "我") : null,
        );
        list.append(el("div", { class: "list-item" }, head));
      }
      wrap.append(list);
    }

    boardingHost.append(wrap);
  }

  // ---------- closed 及之后的 20 人快照 ----------
  function renderRoster() {
    rosterHost.replaceChildren();
    const period = data && data.period;
    if (!period) return;
    const roster = sortRoster(period.roster || []);
    if (!FROZEN_STATUSES.has(period.status) || !roster.length) return;
    const me = myId();
    const wrap = card(`冻结名单（${roster.length} 人快照）`);
    wrap.append(
      el(
        "p",
        { class: "meta" },
        "关车门时写入的唯一数据源：4 位话事人 + 16 位宝可梦（含 MMR / SP 快照）。",
      ),
    );
    const list = el("div", { class: "roster-block" });
    for (const row of roster) {
      const isCaptain = row.role === "captain";
      const head = el(
        "div",
        { class: "player-head" },
        el("span", { class: "rank-badge" }, `${isCaptain ? "话事人" : "宝可梦"} #${row.slot_no ?? "—"}`),
        el("span", { class: "player-name" }, playerName(row)),
        ...honorBadges(row.player_id),
        isMe(row, me) ? el("span", { class: "badge badge-mine" }, "我") : null,
      );
      const bits = [];
      if (row.mmr !== null && row.mmr !== undefined) bits.push(`MMR ${row.mmr}`);
      if (row.sp !== null && row.sp !== undefined) bits.push(`SP ${row.sp}`);
      const item = el("div", { class: "list-item" }, head);
      if (bits.length) item.append(el("p", { class: "meta" }, bits.join(" · ")));
      list.append(item);
    }
    wrap.append(list);
    rosterHost.append(wrap);
  }

  function paint() {
    if (data && data.period) {
      updateHubNav(
        hub,
        periodHubStatuses(data.period.status, {
          onBoardCount:
            data.period.boarding && Array.isArray(data.period.boarding.on_board)
              ? data.period.boarding.on_board.length
              : null,
          rosterCount: Array.isArray(data.period.roster) ? data.period.roster.length : null,
        }),
      );
    }
    renderStatus();
    renderHonorNote();
    renderCaptains();
    renderActions();
    renderBoarding();
    renderRoster();
    updatePollError();
  }

  function applyData(fresh, { force = false } = {}) {
    if (pendingConfirm && fresh) {
      const keyNow = periodFingerprint(fresh);
      if (keyNow !== lastKey) pendingConfirm = null;
    }
    data = fresh;
    const key = periodFingerprint(fresh);
    const changed = key !== lastKey;
    lastKey = key;
    const sig = honorRefreshSignature(fresh);
    if (sig !== honorSignature) {
      honorSignature = sig;
      fetchHonors();
    }
    if (changed || force) paint();
    return changed;
  }

  // ---------- 写操作 ----------
  function requestAction(action) {
    if (action === "clear" || action === "start_draft" || action === "undepart") {
      if (pendingConfirm !== action) {
        pendingConfirm = action;
        paint();
        return;
      }
      pendingConfirm = null;
    }
    performWrite(action);
  }

  async function performWrite(action) {
    if (stopped || busyAction) return;
    const endpoint = periodActionEndpoint(action);
    if (!endpoint) return;
    busyAction = action;
    msg.clear();
    // 作废在途轮询并暂停定时器；写响应返回后直接用其状态重绘并续排。
    pollSeq += 1;
    inFlight = false;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    paint();
    try {
      const res = await api.post(endpoint);
      if (stopped) return;
      busyAction = null;
      pollError = "";
      applyData(res, { force: true });
      const changedFlag = !(res && res.changed === false);
      const messageAction = res && res.action ? res.action : action;
      let text = actionResultMessage(messageAction, changedFlag, res);
      if (action === "start_draft" && res && res.status === "drafting") {
        text = `${text}，可前往选人页。`;
      }
      msg.show(text, "ok");
      showToast(text, "ok");
      schedule();
    } catch (err) {
      if (stopped) return;
      busyAction = null;
      msg.show(errorMessage(err), "error");
      showToast(errorMessage(err), "error");
      paint();
      await fetchState(true);
    }
  }

  // ---------- 轮询（2 秒，串行，后台暂停，切页清理） ----------
  async function fetchState(manual = false) {
    if (stopped || busyAction) return;
    if (!manual && (inFlight || timer !== null)) return;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    const seq = ++pollSeq;
    inFlight = true;
    try {
      const fresh = await api.get("/api/period");
      if (stopped || seq !== pollSeq) return;
      if (busyAction) return;
      pollError = "";
      applyData(fresh);
    } catch (err) {
      if (stopped || seq !== pollSeq) return;
      if (busyAction) return;
      pollError = errorMessage(err);
    } finally {
      if (!stopped && seq === pollSeq) {
        inFlight = false;
        updatePollError();
        schedule();
      }
    }
  }

  function schedule() {
    if (stopped) return;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    if (typeof document !== "undefined" && document.hidden) return;
    if (busyAction || inFlight) return;
    if (data && isPeriodTerminal(data)) return;
    timer = setTimeout(() => {
      timer = null;
      fetchState(false);
    }, POLL_MS);
  }

  function onVisibilityChange() {
    if (stopped) return;
    if (typeof document !== "undefined" && document.hidden) {
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
      if (honorTimer !== null) {
        clearTimeout(honorTimer);
        honorTimer = null;
      }
      return;
    }
    if (busyAction) {
      scheduleHonors();
      return;
    }
    if (data && isPeriodTerminal(data)) {
      if (!honorLoaded || honorError) fetchHonors();
      else scheduleHonors();
      return;
    }
    fetchState(true);
    fetchHonors();
  }

  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", onVisibilityChange);
  }
  applyData(initial);
  schedule();

  return () => {
    stopped = true;
    honorSeq += 1;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    if (honorTimer !== null) {
      clearTimeout(honorTimer);
      honorTimer = null;
    }
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", onVisibilityChange);
    }
  };
}
