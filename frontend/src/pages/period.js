// 本期名单 `/period`：公开可看；话事人点「发车」入席、报名者上车/下车、
// 在任 4 席点关车门/重新开门/清车/开始选人；每 2 秒串行轮询（后台暂停、切页清理）。

import { el } from "../dom.js";
import { hubPageHeader, hubNav } from "../hub-nav.js";
import { api, errorMessage } from "../api.js";
import {
  button,
  card,
  link,
  loadErrorNode,
  skeletonView,
  messageArea,
  notice,
  showToast,
} from "../components.js";
import { electedViaLabel, formatDateTimeOr, formatPositions, seasonStatusLabel } from "../format.js";
import { stageNextStep } from "../next-step.js";
import {
  actionLabel,
  actionResultMessage,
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
  periodMyActionInfo,
  periodStatusLabel,
  seasonBanner,
  sortBySeq,
  sortCaptains,
  sortFormalCaptains,
  sortOnBoard,
  sortRoster,
  sortSubstitutes,
  startDraftWaitingInfo,
} from "../period-utils.js";

const POLL_MS = 2000;
const HONORS_POLL_MS = 15000;
const LOCKED_STATUSES = new Set(["closed", "drafting", "drafted", "settled"]);
const HONOR_NOTE_TEXT = "荣誉标识来自最近一次正式结算；结算后自动更新。";

function playerName(row, fallbackId) {
  if (row && row.nickname) return row.nickname;
  const id = row && row.player_id !== undefined ? row.player_id : fallbackId;
  return id !== undefined && id !== null ? `玩家 #${id}` : "未知玩家";
}

function isMe(row, myId) {
  return myId !== null && row && Number(row.player_id) === myId;
}

function presenceBadge(present, role) {
  if (present) return el("span", { class: "badge badge-mine" }, "我来");
  const label = role === "substitute" ? "这期不顶班" : "这期不来";
  return el("span", { class: "badge badge-muted" }, label);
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

  const hub = hubNav("period", "period");
  const heading = hubPageHeader({
    title: "本期名单",
    rule: "每期：4 位话事人点「发车」，4/4 即发车。发车后宝可梦上车，前 16 位在车上，满员后排队。在任 4 席 4/4「关车门」锁定 20 人名单，再 4/4「开始选人」；换人需先 3/4「重新开门」。",
    nav: hub,
  });
  const msg = messageArea();
  const statusHost = el("div");
  const focusHost = el("div");
  const quickHost = el("div");
  const boardingHost = el("div");
  const actionProgressHost = el("div");
  const captainsHost = el("div");
  const honorNoteHost = el("div");
  const pollHost = el("div", { class: "poll-status", "aria-live": "polite" });
  view.replaceChildren(
    heading,
    msg.node,
    statusHost,
    focusHost,
    quickHost,
    boardingHost,
    actionProgressHost,
    captainsHost,
    honorNoteHost,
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
    const details = el(
      "details",
      { class: "rule-fold period-honor-fold" },
      el("summary", null, "荣誉说明"),
      el("p", { class: "meta honor-note" }, honorNoteText()),
    );
    honorNoteHost.append(details);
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
    pollHost.textContent = pollError ? `更新失败 · ${pollError}，正在重试` : "";
  }

  // ---------- 状态与身份 ----------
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
          ? { href: "/", label: "回首页" }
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
    wrap.classList.add("season-accent-card", "period-status-card");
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

    const seasonEnded = Boolean(
      season && ["finished", "ended_early"].includes(season.status),
    );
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
    } else if (seasonEnded) {
      wrap.append(notice("赛季已结束，本期不可再参与。", "info"));
    } else if (ctx.session.player) {
      wrap.append(notice("当前账号不在本期名单中，仅可围观。", "info"));
    } else if (["idle", "boarding"].includes(period.status)) {
      wrap.append(
        notice("登录后可参与发车、上车。", "info"),
        el("p", { class: "actions-row" }, link("/login?next=/period", "登录后参与")),
      );
    } else if (period.status !== "settled") {
      wrap.append(notice("仅可围观。", "info"));
    }

    const actions = el("p", { class: "actions-row" });
    if (period.status === "drafting") {
      wrap.append(notice("选人进行中。", "info"));
      actions.append(link("/draft", "看选人", { class: "btn btn-primary" }));
    } else if (period.status === "drafted") {
      wrap.append(notice("选人已完成。", "ok"));
      actions.append(
        link("/draft", "看选人结果", { class: "btn btn-ghost btn-small" }),
        link("/bracket", "看对阵", { class: "btn btn-primary" }),
      );
    } else if (period.status === "settled") {
      const seasonEndedForNotice = Boolean(
        season && ["finished", "ended_early"].includes(season.status),
      );
      wrap.append(
        notice(
          season && !seasonEndedForNotice
            ? `第 ${period.period_no} 期已结算；下一期开放后再参与。`
            : `第 ${period.period_no} 期已结算。`,
          "info",
        ),
      );
      actions.append(
        link("/bracket", "看对阵", { class: "btn btn-ghost btn-small" }),
        link("/standings", "看排行榜", { class: "btn btn-primary" }),
      );
    } else if (period.status === "closed" && period.my && !data.my) {
      wrap.append(notice("已关车门，名单已锁定。", "info"));
    }
    if (actions.childNodes.length) wrap.append(actions);
    statusHost.append(wrap);
  }

  // ---------- 话事人与候补（按需展开） ----------
  function renderCaptains() {
    captainsHost.replaceChildren();
    const period = data && data.period;
    if (!period) return;
    const me = myId();
    const presenceFrozen = LOCKED_STATUSES.has(period.status);
    const wrap = card("话事人与候补");

    // 在任 4 席
    const seats = sortCaptains(period.captains || []);
    wrap.append(el("h4", { class: "subhead" }, `在任 4 席（${seats.length}/4）`));
    if (!seats.length) {
      wrap.append(el("p", { class: "muted" }, "尚无在任话事人。"));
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
        if (seat.mmr !== null && seat.mmr !== undefined) metaBits.push(`MMR ${seat.mmr}`);
        if (Array.isArray(seat.positions) && seat.positions.length) {
          metaBits.push(`位置 ${formatPositions(seat.positions)}`);
        }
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
          presenceFrozen ? null : presenceBadge(Boolean(f.present), "captain"),
          seatedBadge(Boolean(f.seated), f.source),
          isMe(f, me) ? el("span", { class: "badge badge-mine" }, "我") : null,
        );
        const metaBits = [];
        if (f.elected_via) metaBits.push(`当选方式：${electedViaLabel(f.elected_via)}`);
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
      wrap.append(el("p", { class: "muted" }, "本期无候补话事人。"));
    } else {
      const list = el("div", { class: "roster-block" });
      for (const sub of substitutes) {
        const head = el(
          "div",
          { class: "player-head" },
          el("span", { class: "rank-badge" }, `第 ${sub.rank} 名`),
          el("span", { class: "player-name" }, playerName(sub)),
          ...honorBadges(sub.player_id),
          presenceFrozen ? null : presenceBadge(Boolean(sub.present), "substitute"),
          seatedBadge(Boolean(sub.seated), "acting"),
          isMe(sub, me) ? el("span", { class: "badge badge-mine" }, "我") : null,
        );
        const metaBits = [];
        if (sub.seated) {
          metaBits.push("顶班在任");
          if (sub.seed_no) metaBits.push(`${sub.seed_no} 号种子`);
        } else if (sub.present) {
          metaBits.push("已选发车但未顶班；照常可当宝可梦上车");
        } else {
          metaBits.push("候补话事人平时按宝可梦上车");
        }
        if (sub.mmr !== null && sub.mmr !== undefined) metaBits.push(`MMR ${sub.mmr}`);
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
        link("/vote", "看话事人投票结果", { class: "btn btn-ghost btn-small" }),
      ),
    );

    const details = el(
      "details",
      { class: "rule-fold period-identity-fold" },
      el("summary", null, "完整身份表与候补"),
      wrap,
    );
    captainsHost.append(details);
  }

  // ---------- 当前操作（首屏唯一主行动） ----------
  const CONFIRM_WARNINGS = {
    undepart: "确认后按规则重算在任 4 席，可能改变车上/排队顺序。",
    close: "确认关车门？名单将锁定为 20 人；如需修改，需重新开门。",
    reopen: "确认重新开门？回到上车阶段，需重新关车门。",
    clear: "确认清车？会清空上车名单并回到未发车状态，确认后不能改。",
    start_draft: "确认开始选人？进入选人后名单锁定，确认后不能改。",
  };

  function renderMyActions() {
    focusHost.replaceChildren();
    const period = data && data.period;
    if (!period) return;
    const season = data && data.season ? data.season : null;
    const seasonEnded = Boolean(
      season && ["finished", "ended_early"].includes(season.status),
    );
    if (period.status === "settled" || seasonEnded) return;
    if (!["idle", "boarding", "closed"].includes(period.status)) return;
    if (!data.my) return;
    const my = data.my;
    const info = periodMyActionInfo(data);
    if (!info) return;
    const summaries = buildActionSummaries(data);
    const byKey = Object.fromEntries(summaries.map((item) => [item.key, item]));
    const waitInfo = startDraftWaitingInfo(data);
    const status = period.status;
    const wrap = card(null);
    wrap.classList.add("period-focus-card");
    wrap.setAttribute("aria-label", "当前操作");
    const headline = el("p", { class: "period-focus-headline" });
    const detail = el("p", { class: "meta period-focus-detail" });
    const controls = el("div", { class: "status-line period-focus-actions" });
    const secondary = el("div", { class: "status-line period-focus-secondary" });
    const hintHost = el("div", { class: "period-focus-hints" });
    const hints = [];
    wrap.append(headline, detail, controls, hintHost);

    const busy = Boolean(busyAction);
    const cancelConfirmBtn = () =>
      button("取消", {
        class: "btn-ghost",
        "data-action-btn": "cancel-confirm",
        disabled: busy,
        onclick: () => {
          pendingConfirm = null;
          paint();
        },
      });
    const pushConfirmable = (action, label, cls, { disabled = false, warning = "" } = {}) => {
      if (pendingConfirm === action) {
        controls.append(
          button(`确认${label}？`, {
            class: cls,
            "data-action-btn": `confirm-${action}`,
            disabled: busy,
            onclick: () => requestAction(action),
          }),
          cancelConfirmBtn(),
        );
        if (warning) hints.push(warning);
        return;
      }
      controls.append(
        button(busyAction === action ? "提交中…" : label, {
          class: cls,
          "data-action-btn": action,
          disabled: busy || disabled,
          onclick: () => requestAction(action),
        }),
      );
    };
    const pushWrite = (action, label, cls, { disabled = false, hint = "" } = {}) => {
      controls.append(
        button(busyAction === action ? "提交中…" : label, {
          class: cls,
          "data-action-btn": action,
          disabled: busy || disabled,
          onclick: () => performWrite(action),
        }),
      );
      if (hint) hints.push(hint);
    };
    const pushSecondary = (action, label, cls = "btn-ghost btn-small") => {
      const s = byKey[action];
      if (!s || s.completed) return;
      if (pendingConfirm === action) {
        secondary.append(
          button(`确认${label}？`, {
            class: cls,
            "data-action-btn": `confirm-${action}`,
            disabled: busy,
            onclick: () => requestAction(action),
          }),
          cancelConfirmBtn(),
        );
        if (CONFIRM_WARNINGS[action]) hints.push(CONFIRM_WARNINGS[action]);
        return;
      }
      if (s.myClicked) {
        secondary.append(
          el("span", { class: "badge badge-strong" }, `已选${label} · 等${Math.max(0, s.required - s.count)} 位`),
        );
        return;
      }
      if (s.disabled) return;
      secondary.append(
        button(busyAction === action ? "提交中…" : label, {
          class: cls,
          "data-action-btn": action,
          disabled: busy,
          onclick: () => requestAction(action),
        }),
      );
    };

    let headlineText = "";
    const detailParts = [];
    const seated = Boolean(my.seated);
    const isCaptainSide = my.role === "captain" || my.role === "substitute";

    if (my.frozen) {
      headlineText = "顶班中 · 原车位保留";
      if (!info.board) detailParts.push("原车位保留，暂不占 16 个名额。");
    }

    // 1) 报名者/未在任候补：上车 / 下车 / 排队
    if (info.board) {
      if (!headlineText) headlineText = info.board.headline;
      if (info.board.detail) detailParts.push(info.board.detail);
      if (info.board.state === "can_board" || info.board.state === "can_queue") {
        const label = info.board.primaryLabel || "上车";
        pushWrite("board", label, "btn-primary", {
          disabled: !my.can_board,
          hint: info.board.state === "can_queue" ? "满员时加入排队，有人下车后按顺序前移。" : "",
        });
      }
      if (info.board.canLeave) {
        pushWrite("leave", "下车", "btn-ghost", { disabled: !my.can_leave });
      }
    }

    // 2) 个人发车 / 撤回（正式：这期不来；候补：这期不顶班）
    if (isCaptainSide) {
      const present = Boolean(my.present);
      const dc = departControls(data);
      const withdrawLabel = my.role === "substitute" ? "这期不顶班" : "这期不来";
      if (seated && my.frozen && !detailParts.includes("原车位保留，暂不占 16 个名额。")) {
        detailParts.push("原车位保留，暂不占 16 个名额。");
      }
      if (!headlineText) {
        if (status === "idle") {
          const dep = byKey.depart;
          const count = dep ? dep.count : 0;
          const required = dep ? dep.required : 4;
          headlineText = `未发车 · ${count}/${required}`;
          detailParts.push(`还差 ${Math.max(0, required - count)} 位`);
        } else if (status === "boarding") {
          headlineText = "已发车";
        } else if (status === "closed") {
          headlineText = "已关车门 · 名单已锁定";
        }
      }
      if (pendingConfirm === "undepart") {
        controls.append(
          button(`确认${withdrawLabel}？`, {
            class: "btn-ghost",
            "data-action-btn": "confirm-undepart",
            disabled: busy,
            onclick: () => requestAction("undepart"),
          }),
          cancelConfirmBtn(),
        );
        hints.push(`确认后按规则重算在任 4 席。`);
      } else if (present) {
        if (dc && dc.canUndepart) {
          controls.append(
            button(busyAction === "undepart" ? "提交中…" : withdrawLabel, {
              class: "btn-ghost",
              "data-action-btn": "undepart",
              disabled: busy || !dc.canUndepart,
              onclick: () => requestAction("undepart"),
            }),
          );
        }
        if (status === "closed") detailParts.push("换人需重新开门。");
        else if (dc && dc.hint) detailParts.push(dc.hint);
      } else if (dc) {
        const cls = info.board ? "btn-ghost" : "btn-primary";
        controls.append(
          button(busyAction === "depart" ? "提交中…" : "发车", {
            class: cls,
            "data-action-btn": "depart",
            disabled: busy || !dc.canDepart,
            onclick: () => requestAction("depart"),
          }),
        );
        if (status === "closed") detailParts.push("换人需重新开门。");
        else if (my.role === "substitute" && !seated && info.board) {
          detailParts.push("候补点「发车」：正式话事人不足 4 位时按顺位顶班。");
        } else if (dc.hint) detailParts.push(dc.hint);
      }
    }

    // 3) 在任 4 席：关车门 / 开始选人（主）+ 重新开门 / 清车（次）
    if (my.can_click_actions) {
      if (status === "closed" && waitInfo) {
        headlineText = waitInfo.headline;
        if (waitInfo.myClicked) {
          // 已选：headline 已写明等谁；不显示按钮
        } else if (waitInfo.canClick) {
          pushConfirmable("start_draft", "开始选人", "btn-primary", {
            warning: CONFIRM_WARNINGS.start_draft,
          });
          if (waitInfo.hint && !pendingConfirm) detailParts.push(waitInfo.hint);
        } else if (waitInfo.hint) {
          detailParts.push(waitInfo.hint);
        }
      } else if (status === "boarding") {
        const cs = byKey.close;
        if (!headlineText) headlineText = "已发车";
        const limit = Number(period.boarding && period.boarding.limit) || 16;
        const onBoardCount = Number(period.boarding && period.boarding.on_board_count) || 0;
        if (cs) {
          const clickers = cs.clickers || [];
          const missing = clickers.filter((c) => !c.clicked).map((c) => c.nickname);
          if (cs.myClicked) {
            headlineText = `已选关车门 · ${cs.count}/${cs.required}`;
            if (missing.length) detailParts.push(`等${missing.join("、")}`);
          } else if (onBoardCount < limit) {
            detailParts.push(`车上 ${onBoardCount}/${limit}，满 ${limit} 人后可关车门。`);
          } else if (!cs.disabled) {
            const remaining = Math.max(0, cs.required - cs.count);
            headlineText =
              cs.count === cs.required - 1
                ? `还差你 · 关车门 ${cs.count}/${cs.required}`
                : `关车门 ${cs.count}/${cs.required} · 还差 ${remaining} 位`;
            pushConfirmable("close", "关车门", "btn-primary", {
              warning: CONFIRM_WARNINGS.close,
            });
            if (missing.length) detailParts.push(`等${missing.join("、")}`);
          } else if (cs.hint) {
            detailParts.push(cs.hint);
          }
        }
      }
      // 次级入口：重新开门 / 清车
      const canReopen = status === "closed" && byKey.reopen && !byKey.reopen.completed;
      const canClear =
        (status === "boarding" || status === "closed") && byKey.clear && !byKey.clear.completed;
      if (canReopen) pushSecondary("reopen", "重新开门", "btn-ghost btn-small");
      if (canClear) pushSecondary("clear", "清车", "btn-danger btn-small");
    }

    headline.textContent = headlineText || "等待其他话事人";
    const uniqueDetails = [...new Set(detailParts.filter(Boolean))];
    detail.textContent = uniqueDetails.join(" · ");
    detail.hidden = uniqueDetails.length === 0;
    controls.hidden = controls.childNodes.length === 0;
    if (secondary.childNodes.length) wrap.append(secondary);
    const uniqueHints = [...new Set(hints.filter(Boolean))];
    if (uniqueHints.length) {
      hintHost.append(...uniqueHints.map((h) => el("p", { class: "meta period-focus-hint" }, h)));
    } else {
      hintHost.hidden = true;
    }
    focusHost.append(wrap);
  }

  // ---------- 紧凑实时名单（第二层） ----------
  function renderQuickRoster() {
    quickHost.replaceChildren();
    const period = data && data.period;
    if (!period) return;
    const status = period.status;
    const boarding = period.boarding || {};
    const limit = Number(boarding.limit) || 16;
    const onBoard = sortOnBoard(boarding.on_board || []);
    const onBoardCount =
      boarding.on_board_count !== null && boarding.on_board_count !== undefined
        ? Number(boarding.on_board_count)
        : onBoard.length;
    const queue = sortBySeq(boarding.queue || []);
    const frozen = sortBySeq(boarding.frozen || []);
    const roster = sortRoster(period.roster || []);
    const seats = sortCaptains(period.captains || []);
    const me = myId();
    const my = data && data.my ? data.my : null;
    const info = periodMyActionInfo(data);
    const wrap = card("名单");
    wrap.classList.add("period-quick-roster");

    const chip = (label, mine, extraClass = "") =>
      el(
        "span",
        { class: `period-chip${mine ? " is-mine" : ""}${extraClass ? ` ${extraClass}` : ""}` },
        el("span", null, label),
        mine ? el("span", { class: "badge badge-mine" }, "我") : null,
      );
    const addGroup = (label, items, emptyText = "") => {
      const group = el("div", { class: "period-chip-group" });
      group.append(el("span", { class: "period-chip-label" }, label));
      const row = el("div", { class: "period-chip-row" });
      if (items.length) row.append(...items);
      else if (emptyText) row.append(el("span", { class: "muted" }, emptyText));
      group.append(row);
      wrap.append(group);
    };

    if (LOCKED_STATUSES.has(status) && roster.length) {
      const counts =
        status === "closed" && period.actions && period.actions.start_draft
          ? (() => {
              const sd = period.actions.start_draft;
              return ` · 开始选人 ${sd.count ?? 0}/${sd.required ?? 4}`;
            })()
          : "";
      wrap.append(
        el(
          "p",
          { class: "meta period-quick-counts" },
          `名单已锁定 · ${roster.length} 人${counts}`,
        ),
      );
      if (status === "closed") {
        const sd = period.actions && period.actions.start_draft;
        const clickers =
          sd && Array.isArray(sd.captains) && sd.captains.length
            ? sd.captains
            : seats.map((s) => ({
                player_id: s.player_id,
                nickname: s.nickname,
                clicked: true,
              }));
        const seatChips = clickers.slice(0, 4).map((c) => {
          const mine = Number(c.player_id) === me;
          const clicked = Boolean(c.clicked);
          const cls = `period-chip is-seat${mine ? " is-mine" : ""}${!clicked ? " is-pending" : ""}`;
          return el(
            "span",
            {
              class: cls,
              "aria-label": `${playerName(c)} ${clicked ? "已选开始选人" : "尚未选开始选人"}`,
            },
            el(
              "span",
              { class: `period-check${clicked ? "" : " is-unchecked"}`, "aria-hidden": "true" },
              clicked ? "✓" : "○",
            ),
            el("span", null, `${playerName(c)}${mine ? "（我）" : ""}`),
          );
        });
        while (seatChips.length < 4) {
          seatChips.push(el("span", { class: "period-chip is-seat is-empty" }, "空位"));
        }
        addGroup("话事人", seatChips);
        const pokemon = roster.filter((row) => row.role !== "captain");
        addGroup(
          "车上",
          pokemon.map((row, idx) => {
            const slot = row.slot_no ?? idx + 1;
            return chip(`第 ${slot} 位 ${playerName(row)}`, isMe(row, me));
          }),
          "暂无名单",
        );
      } else {
        addGroup(
          "锁定名单",
          roster.map((row) =>
            chip(
              `${row.role === "captain" ? "话事人" : "宝可梦"} · ${playerName(row)}`,
              isMe(row, me),
            ),
          ),
          "暂无名单",
        );
      }
    } else {
      wrap.append(
        el(
          "p",
          { class: "meta period-quick-counts" },
          `在任 ${seats.length}/4 · 车上 ${onBoardCount}/${limit} · 排队 ${queue.length}${frozen.length ? ` · 原车位保留 ${frozen.length}` : ""}`,
        ),
      );

      // 四个话事人位置：未发车显示已点「发车」的人，已发车显示在任 4 席
      const seatChips = [];
      if (status === "idle") {
        const dep = period.actions && period.actions.depart;
        const list = dep && Array.isArray(dep.captains) ? dep.captains : [];
        const present = list.filter((c) => c && (c.clicked || c.present));
        const ordered = [
          ...present.filter((c) => c.kind !== "substitute"),
          ...present.filter((c) => c.kind === "substitute"),
        ].slice(0, 4);
        for (const c of ordered) {
          const mine = Number(c.player_id) === me;
          seatChips.push(
            el(
              "span",
              { class: `period-chip is-seat${mine ? " is-mine" : ""}` },
              el("span", { class: "period-check", "aria-hidden": "true" }, "✓"),
              el("span", null, `${playerName(c)}${mine ? "（我）" : ""}`),
            ),
          );
        }
      } else {
        for (const seat of seats.slice(0, 4)) {
          const mine = isMe(seat, me);
          const retain = mine && my && my.frozen ? " · 原车位保留" : "";
          seatChips.push(
            el(
              "span",
              { class: `period-chip is-seat${mine ? " is-mine" : ""}` },
              el("span", { class: "period-check", "aria-hidden": "true" }, "✓"),
              el(
                "span",
                null,
                `${playerName(seat)}${seat.source === "acting" ? "（顶班）" : ""}${mine ? "（我）" : ""}${retain}`,
              ),
            ),
          );
        }
      }
      while (seatChips.length < 4) {
        seatChips.push(el("span", { class: "period-chip is-seat is-empty" }, "空位"));
      }
      addGroup("话事人", seatChips);

      // 车上名额（带实际位置；最后一个空位旁贴上车/排队入口）
      const boardChips = onBoard.map((row, idx) =>
        chip(`第 ${row.slot_no ?? idx + 1} 位 ${playerName(row)}`, isMe(row, me) || Boolean(row.is_me)),
      );
      if (status === "boarding") {
        const emptyCount = Math.max(0, limit - onBoardCount);
        if (emptyCount > 0) {
          const nextSlot = onBoardCount + 1;
          const canBoardHere = Boolean(
            info && info.board && info.board.state === "can_board" && my && my.can_board,
          );
          if (canBoardHere) {
            boardChips.push(
              el(
                "span",
                { class: "period-chip is-empty is-actionable" },
                el("span", null, `第 ${nextSlot} 位 · 空位`),
                button(busyAction === "board" ? "提交中…" : "上车", {
                  class: "btn btn-primary btn-small",
                  "data-action-btn": "board-inline",
                  disabled: Boolean(busyAction),
                  onclick: () => performWrite("board"),
                }),
              ),
            );
          } else {
            boardChips.push(el("span", { class: "period-chip is-empty" }, `第 ${nextSlot} 位 · 空位`));
          }
          if (emptyCount > 1) {
            boardChips.push(
              el("span", { class: "period-chip is-empty" }, `空位 × ${emptyCount - 1}`),
            );
          }
        }
      }
      if (
        status === "boarding" &&
        queue.length &&
        info &&
        info.board &&
        info.board.state === "can_queue" &&
        my &&
        my.can_board
      ) {
        boardChips.push(
          el(
            "span",
            { class: "period-chip is-actionable" },
            el("span", null, `排队 ${queue.length} 人`),
            button(busyAction === "board" ? "提交中…" : "加入排队", {
              class: "btn btn-primary btn-small",
              "data-action-btn": "queue-inline",
              disabled: Boolean(busyAction),
              onclick: () => performWrite("board"),
            }),
          ),
        );
      }
      addGroup("车上", boardChips, status === "idle" ? "尚未发车" : "暂无人在车上");

      if (queue.length) {
        addGroup(
          "排队",
          queue.map((row, idx) =>
            chip(`排队第 ${idx + 1} 位 ${playerName(row)}`, isMe(row, me) || Boolean(row.is_me)),
          ),
        );
      }
      const subs = sortSubstitutes(period.substitutes || []);
      const waitingSubs = subs.filter((sub) => sub.present && !sub.seated);
      if (waitingSubs.length) {
        addGroup(
          "候补",
          waitingSubs.map((sub) =>
            el(
              "span",
              { class: `period-chip${isMe(sub, me) ? " is-mine" : ""}` },
              el("span", { class: "period-check", "aria-hidden": "true" }, "✓"),
              el("span", null, `${playerName(sub)}（候补）${isMe(sub, me) ? "（我）" : ""}`),
            ),
          ),
        );
      }
      if (frozen.length) {
        addGroup(
          "原车位保留",
          frozen.map((row) =>
            chip(`原车位保留 ${playerName(row)}`, isMe(row, me) || Boolean(row.is_me)),
          ),
        );
      }
    }
    quickHost.append(wrap);
  }

  // ---------- 完整乘客详情（按需展开） ----------
  function renderBoarding() {
    boardingHost.replaceChildren();
    const period = data && data.period;
    if (!period) return;
    if (LOCKED_STATUSES.has(period.status)) return;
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
    const wrap = card(`完整乘客名单（${onBoardCount}/${limit}）`);
    if (period.status === "boarding") {
      wrap.append(
        el("p", { class: "meta" }, `在车上 ${onBoardCount}/${limit} · 排队 ${queue.length} 人`),
      );
    }
    wrap.append(el("h4", { class: "subhead" }, `在车上（${onBoard.length}）`));
    if (!onBoard.length) {
      wrap.append(
        el(
          "p",
          { class: "muted" },
          period.status === "idle" ? "尚未发车。" : "暂无人在车上。",
        ),
      );
    } else {
      const list = el("div", { class: "roster-block" });
      for (const row of onBoard) {
        const head = el(
          "div",
          { class: "player-head" },
          el("span", { class: "rank-badge" }, `第 ${row.slot_no ?? "—"} 位`),
          el("span", { class: "player-name" }, playerName(row)),
          ...honorBadges(row.player_id),
          isMe(row, me) || row.is_me ? el("span", { class: "badge badge-mine" }, "我") : null,
        );
        const bits = [];
        if (row.mmr !== null && row.mmr !== undefined) bits.push(`MMR ${row.mmr}`);
        if (Array.isArray(row.positions) && row.positions.length) {
          bits.push(`位置 ${formatPositions(row.positions)}`);
        }
        const item = el("div", { class: "list-item" }, head);
        if (bits.length) item.append(el("p", { class: "meta" }, bits.join(" · ")));
        list.append(item);
      }
      wrap.append(list);
    }

    if (queue.length) {
      wrap.append(el("h4", { class: "subhead" }, `排队（${queue.length}）`));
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
        if (row.mmr !== null && row.mmr !== undefined) bits.push(`MMR ${row.mmr}`);
        const item = el("div", { class: "list-item" }, head);
        if (bits.length) item.append(el("p", { class: "meta" }, bits.join(" · ")));
        list.append(item);
      }
      wrap.append(list);
    }

    if (frozen.length) {
      wrap.append(el("h4", { class: "subhead" }, `原车位保留（${frozen.length}）`));
      wrap.append(
        el("p", { class: "meta" }, "顶班候补的原车位保留，不占 16 个名额；被正式话事人挤出后按原位置恢复。"),
      );
      const list = el("div", { class: "roster-block" });
      for (const row of frozen) {
        const head = el(
          "div",
          { class: "player-head" },
          el("span", { class: "rank-badge" }, "原车位"),
          el("span", { class: "player-name" }, playerName(row)),
          ...honorBadges(row.player_id),
          el("span", { class: "badge badge-warn" }, "原车位保留"),
          isMe(row, me) || row.is_me ? el("span", { class: "badge badge-mine" }, "我") : null,
        );
        list.append(el("div", { class: "list-item" }, head));
      }
      wrap.append(list);
    }
    const details = el(
      "details",
      { class: "rule-fold period-boarding-fold" },
      el("summary", null, "完整乘客名单（含 MMR 与位置）"),
      wrap,
    );
    boardingHost.append(details);
  }

  // ---------- 操作进度、历史与规则（按需展开） ----------
  function renderActionProgress() {
    actionProgressHost.replaceChildren();
    const period = data && data.period;
    if (!period) return;
    const summaries = buildActionSummaries(data);
    const details = el("details", { class: "rule-fold period-progress-fold" });
    details.append(el("summary", null, "动作进度与记录"));
    const wrap = card(null);
    const progressList = el("div", { class: "action-progress-list" });
    for (const s of summaries) {
      const row = el("div", { class: "action-progress", "data-action": s.key });
      const head = el(
        "div",
        { class: "status-line" },
        el("strong", null, s.progress),
        s.completed ? el("span", { class: "badge badge-mine" }, "已完成") : null,
        s.myClicked ? el("span", { class: "badge badge-strong" }, "我已选") : null,
        !s.completed && !s.allowed
          ? el("span", { class: "badge badge-muted" }, "当前不可操作")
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
                title: clicker.clicked ? "已选" : "未选",
              },
              `${clicker.clicked ? "✓" : "○"} ${clickerLabel(clicker)}`,
            ),
          );
        }
      } else {
        chips.append(el("span", { class: "muted" }, "暂无记录"));
      }
      row.append(chips);
      progressList.append(row);
    }
    wrap.append(progressList);
    const last = data.last_action;
    if (last && last.action) {
      const at = last.at ? ` · ${formatDateTimeOr(last.at)}` : "";
      wrap.append(
        el(
          "p",
          { class: "meta" },
          `最近动作：${actionLabel(last.action)}（${last.count ?? "—"}/${last.required ?? "—"}${at}）`,
        ),
      );
    }
    const times = [];
    if (period.departed_at) times.push(`发车：${formatDateTimeOr(period.departed_at)}`);
    if (period.closed_at) times.push(`关车门：${formatDateTimeOr(period.closed_at)}`);
    if (period.draft_started_at) times.push(`开始选人：${formatDateTimeOr(period.draft_started_at)}`);
    if (period.drafted_at) times.push(`选人完成：${formatDateTimeOr(period.drafted_at)}`);
    if (period.settled_at) times.push(`结算：${formatDateTimeOr(period.settled_at)}`);
    if (times.length) wrap.append(el("p", { class: "meta" }, times.join(" · ")));
    wrap.append(
      el(
        "p",
        { class: "meta" },
        "条件：关车门需已发车且车上满 16 人；重新开门需已关车门；清车需已发车或已关车门；开始选人需已关车门。",
      ),
    );
    details.append(wrap);
    details.open = false;
    actionProgressHost.append(details);
  }

  function paint() {
    renderStatus();
    renderMyActions();
    renderQuickRoster();
    renderBoarding();
    renderActionProgress();
    renderCaptains();
    renderHonorNote();
    updatePollError();
  }

  function applyData(fresh, { force = false, allowNav = true } = {}) {
    const previousStatus = data && data.period ? data.period.status : null;
    if (pendingConfirm && fresh) {
      const keyNow = periodFingerprint(fresh);
      if (keyNow !== lastKey) pendingConfirm = null;
    }
    data = fresh;
    const key = periodFingerprint(fresh);
    const changed = key !== lastKey;
    lastKey = key;
    if (
      allowNav &&
      changed &&
      previousStatus === "closed" &&
      fresh &&
      fresh.period &&
      fresh.period.status === "drafting" &&
      fresh.my &&
      fresh.my.seated &&
      !stopped
    ) {
      void ctx.navigate("/draft");
      return changed;
    }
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
    if (
      action === "clear" ||
      action === "reopen" ||
      action === "start_draft" ||
      action === "undepart"
    ) {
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
    pendingConfirm = null;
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
      applyData(res, { force: true, allowNav: false });
      const changedFlag = !(res && res.changed === false);
      const messageAction = res && res.action ? res.action : action;
      const text = actionResultMessage(messageAction, changedFlag, res);
      msg.show(text, "ok");
      showToast(text, "ok");
      if (action === "start_draft" && res && res.status === "drafting") {
        await ctx.navigate("/draft");
        return;
      }
      schedule();
    } catch (err) {
      if (stopped) return;
      busyAction = null;
      pendingConfirm = null;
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
  applyData(initial, { force: true });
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
