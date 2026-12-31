// 选人页 `/draft`：公开可看；当前轮次话事人先预览、核对、确认后选入（确认后不能改）。
// 倒计时用 server_now_ms 校准本机时钟；轮询串行、后台暂停、切页清理。

import { el } from "../dom.js";
import { hubNav, periodHubStatuses, updateHubNav } from "../hub-nav.js";
import { api, errorMessage } from "../api.js";
import {
  button,
  card,
  link,
  loadErrorNode,
  messageArea,
  notice,
  showToast,
  skeletonView,
} from "../components.js";
import { formatPositions } from "../format.js";
import { formatSignedDelta } from "../standings-utils.js";
import { stageNextStep } from "../next-step.js";
import {
  actionResultMessage,
  buildStartDraftPanel,
  isStartDraftPanelStale,
  periodFingerprint,
  periodStatusLabel,
  startDraftPayload,
  startDraftWaitingInfo,
} from "../period-utils.js";
import {
  buildHonorMap,
  buildDraftSlots,
  buildPickLock,
  buildPickPayload,
  consecutiveTurnLabel,
  captainNickname,
  countdownState,
  countdownView,
  currentCaptainName,
  draftFingerprint,
  draftPollIntervalMs,
  draftStatusLabel,
  hintInfo,
  honorBadgeText,
  honorMapFingerprint,
  honorNamesFor,
  myDraftViewerStatus,
  pickErrorInfo,
  previousPickInfo,
  selectionModeLabel,
  serverOffset,
  sortPoolForDraft,
  sortTeams,
  teamDisplayName,
  validatePickLock,
} from "../draft-utils.js";

const TICK_MS = 500;
const HONORS_POLL_MS = 15000;
const HONOR_NOTE_TEXT = "荣誉标识来自最近一次正式结算。";

function kindSymbol(kind) {
  return kind === "bond" ? "∞" : "×";
}

function signedDelta(delta) {
  if (delta === null || delta === undefined) return "";
  return formatSignedDelta(delta);
}

function relationTitleLabel(code) {
  if (!code) return "";
  const info = hintInfo(code);
  const label = info.label || String(code);
  return label.replace(/\s*[+−-]?\s*\d+$/, "").trim() || String(code);
}

function compactPositions(positions) {
  const list = Array.isArray(positions)
    ? positions.map(Number).filter((n) => Number.isInteger(n) && n >= 1 && n <= 5)
    : [];
  return list.length ? list.sort((a, b) => a - b).join("、") : "—";
}

export async function renderDraft(view, ctx) {
  view.replaceChildren(skeletonView("draft"));
  let initial;
  try {
    initial = await api.get("/api/draft");
  } catch (err) {
    view.replaceChildren(loadErrorNode(err, () => ctx.reload()));
    return;
  }

  let initialPeriod = null;
  if (initial && initial.status === "idle" && initial.period_status === "boarding") {
    try {
      initialPeriod = await api.get("/api/period");
    } catch (_err) {
      initialPeriod = null;
    }
  }

  const rawMyId = ctx.session.player ? Number(ctx.session.player.player_id) : null;
  const myId = rawMyId !== null && Number.isFinite(rawMyId) ? rawMyId : null;
  let data = initial;
  let clockOffset = serverOffset(initial && initial.server_now_ms, Date.now());
  let lastKey = "";
  let pollError = "";
  let busyPick = false;
  let stopped = false;
  let pollTimer = null;
  let tickTimer = null;
  let pollSeq = 0;
  let inFlight = false;
  let lastExpiredKey = "";
  let swapNoticeText = "";
  let honorMap = new Map();
  let honorStatus = "";
  let honorKey = "";
  let honorLoaded = false;
  let honorSeq = 0;
  let honorTimer = null;
  let honorSignature = "";
  let periodState = initialPeriod;
  let periodKey = initialPeriod ? periodFingerprint(initialPeriod) : "";
  let periodSeq = 0;
  let periodBusy = false;
  let startPanelOpen = false;
  let startPanelToken = null;
  let startPanelNotice = "";
  let startDraftBusy = false;
  let poolSort = { key: "slot", dir: "asc" };
  let previewLockedId = null;
  let previewTransientId = null;
  let confirmLock = null;
  let confirmSubmitting = false;
  let pairDetail = null;
  let confirmOverlay = null;
  let confirmPanel = null;
  let confirmPrevOverflow = "";
  let confirmCloseTimer = null;

  const hub = hubNav(
    "period",
    "draft",
    periodHubStatuses(initial && initial.period_status, {
      picksMade:
        initial && initial.status === "done"
          ? 16
          : initial && initial.status === "running"
            ? Math.max(0, Number(initial.pick_no || 1) - 1)
            : null,
    }),
  );
  const heading = el(
    "div",
    { class: "draft-head" },
    el("h2", { class: "sr-only" }, "选人"),
    hub,
  );
  const msg = messageArea();
  const stickyHost = el("div", { class: "draft-sticky-host" });
  const statusHost = el("div");
  const layoutHost = el("div", { class: "draft-layout" });
  const teamsHost = el("div", { class: "draft-teams-host" });
  const poolHost = el("div", { class: "draft-pool-host" });
  const rulesHost = el(
    "details",
    { class: "rule-fold draft-rules" },
    el("summary", null, "规则说明"),
    el(
      "p",
      { class: "meta" },
      "4 位话事人按蛇形顺序共 16 手，每手 60 秒；当前话事人先点人查看，再点「选入」核对，确认后不能改。超时未确认会让出这一手。页面自动更新。",
    ),
  );
  const pollHost = el("div", { class: "poll-status", "aria-live": "polite" });
  layoutHost.append(teamsHost, poolHost);
  view.replaceChildren(heading, msg.node, statusHost, stickyHost, layoutHost, rulesHost, pollHost);

  let viewMode = "";
  function syncViewMode(status) {
    const mode = status === "running" ? "running" : "other";
    if (mode === viewMode) return;
    viewMode = mode;
    stickyHost.hidden = mode !== "running";
    if (mode === "running") {
      layoutHost.classList.add("draft-layout-running");
      layoutHost.replaceChildren(teamsHost, poolHost);
      view.replaceChildren(heading, stickyHost, layoutHost, statusHost, msg.node, rulesHost, pollHost);
    } else {
      layoutHost.classList.remove("draft-layout-running");
      layoutHost.replaceChildren(teamsHost, poolHost);
      view.replaceChildren(heading, msg.node, statusHost, stickyHost, layoutHost, rulesHost, pollHost);
    }
  }

  function isCurrentCaptainMe() {
    return Boolean(
      myId !== null &&
        data &&
        data.status === "running" &&
        data.current_captain_id !== null &&
        data.current_captain_id !== undefined &&
        Number(data.current_captain_id) === myId,
    );
  }

  function honorBadges(playerId) {
    const badges = [];
    for (const name of honorNamesFor(honorMap, playerId)) {
      const label = honorBadgeText(name);
      if (!label) continue;
      badges.push(
        el("span", { class: "badge badge-strong", "data-honor": name, title: "荣誉标识" }, label),
      );
    }
    return badges;
  }

  function honorNoteText() {
    if (honorLoaded && honorStatus !== "official") {
      return `${HONOR_NOTE_TEXT}（尚无已结算期次）`;
    }
    return HONOR_NOTE_TEXT;
  }

  function honorRefreshSignature(state) {
    if (!state || typeof state !== "object") return "";
    return [
      state.status ? state.status : "",
      state.period_no !== undefined && state.period_no !== null ? state.period_no : "",
      state.period_status ? state.period_status : "",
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
      honorLoaded = true;
      if (nextKey !== honorKey) {
        honorKey = nextKey;
        honorMap = nextMap;
        honorStatus = nextStatus;
        if (!confirmLock) {
          renderStatus();
          renderTeams();
          renderPool();
        }
        updateCountdownDom();
      } else {
        honorStatus = nextStatus;
      }
    } catch (_err) {
      // 荣誉数据失败不影响选人主流程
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
    honorTimer = setTimeout(() => {
      honorTimer = null;
      fetchHonors();
    }, HONORS_POLL_MS);
  }

  function currentCountdown() {
    if (!data || data.status !== "running") {
      return countdownState({ turnStartedAtMs: null, turnVoidAtMs: null });
    }
    return countdownState({
      nowLocalMs: Date.now(),
      offsetMs: clockOffset,
      turnStartedAtMs: data.turn_started_at_ms,
      turnVoidAtMs: data.turn_void_at_ms,
      graceMs: data.grace_ms,
    });
  }

  function poolHintText(cd) {
    if (!data || data.status !== "running") return "";
    const view = countdownView(cd);
    if (view.phase === "expired") return "本手已超时，等待更新…";
    if (data.can_pick) return "点人查看，再点「选入」确认；确认后不能改";
    if (isCurrentCaptainMe()) return "当前轮次是你，但选人已锁定";
    if (myId === null) return "围观选人 · 仅当前话事人可选";
    return "仅当前话事人可选";
  }

  function lastTeamPickLine(team) {
    const picks = [...((team && team.picks) || [])].sort(
      (a, b) => Number(a.pick_no) - Number(b.pick_no),
    );
    if (!picks.length) return "";
    const last = picks[picks.length - 1];
    const poolEntry = (data.pool || []).find(
      (p) => Number(p.player_id) === Number(last.player_id),
    );
    const pos = poolEntry ? compactPositions(poolEntry.positions) : "";
    const pairs = (team.pairs || []).filter(
      (p) => Number(p.player_b) === Number(last.player_id) && Number(p.formed_pick_no) === Number(last.pick_no),
    );
    const delta = pairs.reduce((sum, p) => sum + (Number(p.delta) || 0), 0);
    const name = last.nickname || `玩家 #${last.player_id}`;
    const bits = [`已选 ${name}`];
    if (pos && pos !== "—") bits.push(`${pos} 号位`);
    if (pairs.length) bits.push(`你 ${signedDelta(delta)}`);
    return bits.join(" · ");
  }

  function stickyContextText() {
    if (!data || data.status !== "running") return "";
    const viewer = myDraftViewerStatus(data, myId);
    if (viewer && viewer.state === "captain") {
      const line = lastTeamPickLine(viewer.team);
      const nextNo = Number(data.pick_no) + 1;
      const order = Array.isArray(data.pick_order) ? data.pick_order : [];
      const nextSeed = order[nextNo - 1];
      const nextTeam = sortTeams(data.teams || []).find(
        (t) => Number(t.seed_no) === Number(nextSeed),
      );
      const nextBit =
        nextTeam && Number(nextTeam.captain_id) === Number(myId)
          ? `下一手还是你（第 ${nextNo} 手）`
          : nextTeam
            ? `下一手：${teamDisplayName(nextTeam)}（第 ${nextNo} 手）`
            : "";
      return [line || "你的队伍还没选人", nextBit].filter(Boolean).join(" · ");
    }
    if (viewer && viewer.state === "picked") {
      return `${viewer.headline}`;
    }
    if (viewer && viewer.state === "waiting") return "等待被选";
    if (viewer && viewer.state === "not_in_pool") return "你这期没上车";
    const prev = previousPickInfo(data);
    if (prev) {
      return `上一手：第 ${prev.pick_no} 手 · ${prev.captain_name || prev.team_name}选了 ${prev.nickname || `玩家 #${prev.player_id}`}${
        prev.selection_mode === "auto_timeout" ? "（超时自动）" : ""
      }`;
    }
    return "";
  }

  function buildStickyBar() {
    const total =
      Array.isArray(data.pick_order) && data.pick_order.length ? data.pick_order.length : 16;
    const periodNo = data.period_no !== null && data.period_no !== undefined ? data.period_no : "—";
    const currentName = currentCaptainName(data) || "—";
    const isMine = isCurrentCaptainMe();
    const cd = currentCountdown();
    const view = countdownView(cd);
    const titleText = data.can_pick
      ? "轮到你选人"
      : isMine
        ? "当前轮次是你（已锁定）"
        : `轮到 ${currentName} 选人`;
    const context = stickyContextText();
    const streak = consecutiveTurnLabel(data);
    return el(
      "section",
      {
        class: `draft-banner${data.can_pick ? " is-mine" : ""}`,
        role: "region",
        "aria-label": "选人状态",
      },
      el(
        "div",
        { class: "draft-banner-info" },
        el(
          "p",
          { class: "draft-banner-kicker" },
          `第 ${periodNo} 期 · 第 ${data.pick_no ?? "?"}/${total} 手${data.round_no ? ` · 第 ${data.round_no} 轮` : ""}${streak ? ` · ${streak}` : ""}`,
        ),
        el("h3", { class: "draft-banner-title" }, titleText),
        el(
          "p",
          { class: "draft-banner-context", "data-sticky-context": "1" },
          context,
        ),
      ),
      el(
        "div",
        { class: `draft-banner-clock ${view.phaseClass}`.trim() },
        el(
          "div",
          { class: `draft-banner-time ${view.phaseClass}`.trim(), "data-sticky-cd": "1", role: "timer" },
          view.stickyText,
        ),
        el(
          "span",
          { class: "draft-banner-phase", "data-confirm-cd-label": "1" },
          view.phase === "normal" ? "" : view.statusText,
        ),
      ),
    );
  }

  function updatePollError() {
    pollHost.replaceChildren();
    if (pollError) {
      pollHost.append(
        el("span", null, `更新失败：${pollError}`),
        button("重试", {
          class: "btn btn-small btn-ghost",
          type: "button",
          onclick: () => fetchDraft(true),
        }),
      );
    }
  }

  function updateCountdownDom() {
    const cd = currentCountdown();
    const view = countdownView(cd);
    const stickyCd = stickyHost.querySelector("[data-sticky-cd]");
    if (stickyCd) {
      stickyCd.className = `draft-banner-time ${view.phaseClass}`.trim();
      stickyCd.textContent = view.stickyText;
      const clock = stickyCd.closest(".draft-banner-clock");
      if (clock) clock.className = `draft-banner-clock ${view.phaseClass}`.trim();
    }
    const phaseLabel = stickyHost.querySelector("[data-confirm-cd-label]");
    if (phaseLabel) phaseLabel.textContent = view.phase === "normal" ? "" : view.statusText;
    const hintNode = poolHost.querySelector("[data-draft-hint]");
    if (hintNode && data && data.status === "running") {
      hintNode.textContent = poolHintText(cd);
      hintNode.classList.toggle("is-mine", Boolean(data.can_pick));
    }
    if (confirmPanel) {
      const confirmCd = confirmPanel.querySelector("[data-confirm-cd]");
      if (confirmCd) confirmCd.textContent = view.confirmText;
      const confirmBtn = confirmPanel.querySelector("[data-confirm-pick]");
      if (confirmBtn && confirmLock && !confirmSubmitting) {
        confirmBtn.disabled = !view.canConfirm;
      }
      if (confirmLock && !view.canConfirm) {
        const warn = confirmPanel.querySelector("[data-confirm-warn]");
        if (warn) warn.textContent = "本手已超时，等待更新…";
      }
    }
    if (data && data.status === "running" && cd.phase === "expired" && !busyPick && !confirmSubmitting) {
      const key = `${data.pick_no}:${data.version}:${data.turn_void_at_ms}`;
      if (lastExpiredKey !== key) {
        lastExpiredKey = key;
        fetchDraft(true);
      }
    }
  }

  function tick() {
    if (stopped) return;
    if (typeof document !== "undefined" && document.hidden) return;
    updateCountdownDom();
  }

  function startTicker() {
    if (tickTimer !== null) return;
    if (typeof document !== "undefined" && document.hidden) return;
    tickTimer = setInterval(tick, TICK_MS);
  }

  function stopTicker() {
    if (tickTimer !== null) {
      clearInterval(tickTimer);
      tickTimer = null;
    }
  }

  function syncTicker() {
    if (stopped || (typeof document !== "undefined" && document.hidden)) {
      stopTicker();
      return;
    }
    if (data && data.status === "running") startTicker();
    else stopTicker();
  }

  // ---------- 状态卡 ----------
  function openStartPanel() {
    const period = periodState && periodState.period ? periodState.period : null;
    if (!period || period.status !== "boarding") return;
    startPanelToken = { periodId: period.id, draftEpoch: period.draft_epoch };
    startPanelOpen = true;
    startPanelNotice = "";
    renderStatus();
  }

  function closeStartPanel(noticeText = "") {
    startPanelOpen = false;
    startPanelToken = null;
    startPanelNotice = noticeText;
    renderStatus();
  }

  function renderStartDraftIdle(wrap) {
    const info = startDraftWaitingInfo(periodState);
    const period = periodState && periodState.period ? periodState.period : null;
    const start = period && period.actions ? period.actions.start_draft : null;
    if (!period || !start) {
      wrap.append(
        el("p", { class: "meta" }, "本期尚未发车，等待在任 4 位话事人核对名单并开始选人。"),
        el(
          "p",
          { class: "actions-row" },
          link("/period", "看本期名单", { class: "btn btn-primary" }),
        ),
      );
      return;
    }
    const pMy = periodState.my || null;
    const myCanConfirm = Boolean(pMy && pMy.can_click_actions);
    const panelData = buildStartDraftPanel(periodState);
    const rawCaptains = Array.isArray(start.captains) ? start.captains : [];
    const seatRow = el("div", { class: "draft-start-seats", role: "list", "aria-label": "话事人确认情况" });
    for (const cap of rawCaptains) {
      const clicked = Boolean(cap && cap.clicked);
      const mine = myId !== null && Number(cap.player_id) === myId;
      seatRow.append(
        el(
          "span",
          {
            class: `draft-start-seat${clicked ? " is-clicked" : ""}${mine ? " is-me" : ""}`,
            role: "listitem",
          },
          el("span", { class: "draft-seat-mark", "aria-hidden": "true" }, clicked ? "✓" : "○"),
          el("span", null, `${cap.nickname || `玩家 #${cap.player_id}`}${mine ? "（我）" : ""}`),
        ),
      );
    }
    wrap.append(seatRow);
    if (info) {
      wrap.append(el("p", { class: "draft-start-headline" }, info.headline));
      if (info.hint) wrap.append(el("p", { class: "meta" }, info.hint));
      if (info.myClicked) {
        wrap.append(
          el(
            "div",
            { class: "status-line" },
            el(
              "span",
              { class: "badge badge-mine" },
              info.missingNames.length
                ? `本版已确认 · 等${info.missingNames.join("、")}`
                : "本版已确认 · 等待进入选人",
            ),
          ),
        );
      } else if (myCanConfirm) {
        wrap.append(
          el(
            "div",
            { class: "status-line" },
            button("锁定名单并开始选人", {
              class: "btn btn-primary",
              type: "button",
              "data-action-btn": "start-draft",
              disabled: startDraftBusy,
              onclick: () => openStartPanel(),
            }),
          ),
        );
      } else {
        wrap.append(
          el(
            "p",
            { class: "actions-row" },
            link("/period", "看本期名单", { class: "btn btn-ghost" }),
          ),
        );
      }
    }
    if (startPanelNotice) {
      wrap.append(notice(startPanelNotice, startPanelNotice.includes("变") ? "warning" : "info"));
    }
    if (startPanelOpen && startPanelToken && panelData) {
      const stale =
        Number(panelData.periodId) !== Number(startPanelToken.periodId) ||
        Number(panelData.draftEpoch) !== Number(startPanelToken.draftEpoch) ||
        panelData.status !== "boarding";
      if (stale) {
        startPanelOpen = false;
        startPanelToken = null;
        startPanelNotice = "名单已变，请重新确认";
        wrap.append(notice(startPanelNotice, "warning"));
        msg.show(startPanelNotice, "info");
      } else {
        const panelWrap = card(`核对名单 · ${panelData.label}（${panelData.count}/${panelData.required}）`);
        panelWrap.classList.add("period-start-panel");
        panelWrap.setAttribute("data-start-draft-panel", "1");
        panelWrap.setAttribute("data-period-id", String(panelData.periodId));
        panelWrap.setAttribute("data-draft-epoch", String(panelData.draftEpoch));
        panelWrap.append(
          el(
            "p",
            { class: "meta" },
            `第 ${period.period_no} 期 · 名单版本 ${panelData.draftEpoch} · 仅确认打开面板时的这一版名单`,
          ),
          notice(
            "4 人确认后立即开始计时，不能再跳车或自动补位。请核对 4 位话事人、16 位宝可梦与单列排队者；取消不计票。",
            "warning",
          ),
        );
        if (!panelData.complete) {
          panelWrap.append(
            notice(
              `名单尚不完整：在任话事人 ${panelData.captains.length}/4、车上宝可梦 ${panelData.pokemon.length}/16。补齐后再确认。`,
              "warning",
            ),
          );
        }
        const capClick = new Map(
          ((start.captains) || []).map((c) => [Number(c.player_id), Boolean(c.clicked)]),
        );
        const capList = el("div", { class: "roster-block", "data-panel-list": "captains" });
        for (const seat of panelData.captains) {
          const clicked = Boolean(capClick.get(Number(seat.player_id)));
          capList.append(
            el(
              "div",
              { class: "list-item" },
              el(
                "div",
                { class: "player-head" },
                el("span", { class: "rank-badge" }, `#${seat.seed_no}`),
                el("span", { class: "player-name" }, `${seat.nickname || `玩家 #${seat.player_id}`}${seat.source === "acting" ? "（顶班）" : ""}`),
                clicked
                  ? el("span", { class: "badge badge-mine" }, "✓ 已确认本版")
                  : el("span", { class: "badge badge-muted" }, "待确认"),
              ),
            ),
          );
        }
        if (!panelData.captains.length) capList.append(el("p", { class: "muted" }, "暂无在任话事人。"));
        panelWrap.append(el("h4", { class: "subhead" }, `4 位在任话事人（${panelData.captains.length}/4）`), capList);

        const pokeList = el("div", { class: "roster-block", "data-panel-list": "pokemon" });
        for (const [idx, row] of panelData.pokemon.entries()) {
          pokeList.append(
            el(
              "div",
              { class: "list-item" },
              el(
                "div",
                { class: "player-head" },
                el("span", { class: "rank-badge" }, `第 ${row.slot_no ?? idx + 1} 位`),
                el("span", { class: "player-name" }, row.nickname || `玩家 #${row.player_id}`),
                row.mmr !== null && row.mmr !== undefined ? el("span", { class: "badge" }, `MMR ${row.mmr}`) : null,
              ),
            ),
          );
        }
        if (!panelData.pokemon.length) pokeList.append(el("p", { class: "muted" }, "暂无在车上的宝可梦。"));
        panelWrap.append(el("h4", { class: "subhead" }, `16 位宝可梦（${panelData.pokemon.length}/16）`), pokeList);

        const queueList = el("div", { class: "roster-block", "data-panel-list": "queue" });
        for (const [idx, row] of panelData.queue.entries()) {
          queueList.append(
            el(
              "div",
              { class: "list-item" },
              el(
                "div",
                { class: "player-head" },
                el("span", { class: "rank-badge" }, `排队第 ${idx + 1} 位`),
                el("span", { class: "player-name" }, row.nickname || `玩家 #${row.player_id}`),
              ),
            ),
          );
        }
        if (!panelData.queue.length) queueList.append(el("p", { class: "muted" }, "暂无排队者。"));
        panelWrap.append(el("h4", { class: "subhead" }, "排队者（单列，不计入锁定名单）"), queueList);

        const panelActions = el("div", { class: "status-line draft-start-confirm" });
        if (panelData.myClicked) {
          panelActions.append(el("span", { class: "badge badge-mine" }, "✓ 你已确认本版名单，等待其他话事人"));
        } else if (myCanConfirm) {
          panelActions.append(
            button(startDraftBusy ? "提交中…" : "确认锁定名单并开始选人", {
              class: "btn btn-primary",
              type: "button",
              "data-action-btn": "confirm-start-draft",
              disabled: startDraftBusy || !panelData.complete,
              onclick: () => submitStartDraft(),
            }),
          );
        } else {
          panelActions.append(el("span", { class: "meta" }, "仅当期在任话事人可确认"));
        }
        panelActions.append(
          button("取消", {
            class: "btn btn-ghost",
            type: "button",
            "data-action-btn": "cancel-start-draft",
            disabled: startDraftBusy,
            onclick: () => closeStartPanel("已取消，未计票。"),
          }),
        );
        panelWrap.append(panelActions);
        wrap.append(panelWrap);
        if (startPanelNotice) {
          wrap.append(notice(startPanelNotice, "info"));
        }
      }
    }
  }

  function renderStatus() {
    statusHost.replaceChildren();
    stickyHost.replaceChildren();
    if (!data) return;
    const status = data.status;
    syncViewMode(status);

    if (status === "idle") {
      const wrap = card("选人尚未开始");
      const bits = [];
      if (data.period_no !== null && data.period_no !== undefined) bits.push(`第 ${data.period_no} 期`);
      if (data.period_status) bits.push(`名单状态：${periodStatusLabel(data.period_status)}`);
      if (bits.length) wrap.append(el("p", { class: "meta" }, bits.join(" · ")));
      if (data.period_status === "boarding") {
        renderStartDraftIdle(wrap);
      } else if (data.period_status === "idle") {
        wrap.append(
          notice(
            `本期尚未开始选人（当前：${periodStatusLabel(data.period_status)}）：请先在名单页由话事人 4/4 发车，再核对名单并开始选人。`,
            "info",
          ),
          el(
            "p",
            { class: "actions-row" },
            link("/period", "看本期名单", { class: "btn btn-primary" }),
          ),
        );
      } else if (data.period_status === "settled") {
        wrap.append(notice("本期已结算，没有可查看的选人数据。", "info"));
      } else if (!data.period_status) {
        const step = stageNextStep(null, { isPlayer: myId !== null });
        wrap.append(
          notice("当前没有进行中的期次，等待运营开启下一期。", "info"),
          el(
            "p",
            { class: "actions-row" },
            link(step.href, step.label, { class: "btn btn-primary" }),
          ),
        );
      } else {
        wrap.append(
          notice("选人尚未开始。", "info"),
          el(
            "p",
            { class: "actions-row" },
            link("/period", "看本期名单", { class: "btn btn-primary" }),
          ),
        );
      }
      statusHost.append(wrap);
      return;
    }

    if (status === "done") {
      const total =
        Array.isArray(data.pick_order) && data.pick_order.length ? data.pick_order.length : 16;
      const viewer = myDraftViewerStatus(data, myId);
      const hasMyTeam = viewer && (viewer.state === "captain" || viewer.state === "picked");
      const line = el(
        "div",
        { class: "status-line" },
        el("span", { class: "badge status-drafted" }, "选人完成"),
        el("span", { class: "badge badge-strong" }, `${total}/${total} 手已完成`),
        data.period_no !== null && data.period_no !== undefined
          ? el("span", { class: "badge" }, `第 ${data.period_no} 期`)
          : null,
      );
      const bracketHref =
        data.period_no !== null && data.period_no !== undefined
          ? `/bracket?period=${data.period_no}`
          : "/bracket";
      const wrap = card(null);
      wrap.append(
        line,
        notice("选人完成：4 支队伍名单已确定。", "ok"),
        el(
          "p",
          { class: "actions-row" },
          link(bracketHref, hasMyTeam ? "看我队对阵" : "看对阵", { class: "btn btn-primary" }),
          link("/period", "看本期名单", { class: "btn btn-ghost" }),
        ),
      );
      if (viewer && viewer.headline) {
        wrap.append(el("p", { class: "meta" }, viewer.headline));
      }
      statusHost.append(wrap);
      return;
    }

    if (status === "running") {
      stickyHost.replaceChildren(buildStickyBar());
      if (swapNoticeText) {
        stickyHost.append(el("div", { class: "draft-swap-notice" }, notice(swapNoticeText, "warning")));
      }
      return;
    }

    const wrap = card(draftStatusLabel(status));
    wrap.append(
      notice(`当前选人状态：${status || "未知"}`, "info"),
      el("p", { class: "meta" }, `手次：${formatTurnProgress(data) || "—"}`),
    );
    if (data.period_no !== null && data.period_no !== undefined) {
      wrap.append(el("p", { class: "meta" }, `第 ${data.period_no} 期`));
    }
    statusHost.append(wrap);
  }

  // ---------- 四队 × 四格蛇形板 ----------
  function pairDetailLabel(team, playerId) {
    const pairs = Array.isArray(team.pairs) ? team.pairs : [];
    return pairs.filter(
      (p) => Number(p.player_a) === Number(playerId) || Number(p.player_b) === Number(playerId),
    );
  }

  function pairMarker(team, playerId) {
    const pairs = pairDetailLabel(team, playerId);
    if (!pairs.length) return null;
    const total = pairs.reduce((sum, p) => sum + (Number(p.delta) || 0), 0);
    const symbol = pairs.every((p) => p.kind === "bond") ? "∞" : pairs.every((p) => p.kind === "grudge") ? "×" : "×∞";
    const label = `${symbol} ${pairs.length > 1 ? `${pairs.length}对 ` : ""}${signedDelta(total)}`.trim();
    return button(label, {
      class: "draft-pair-mark",
      type: "button",
      title: pairs.map((p) => `${relationTitleLabel(p.title_code)} · ${signedDelta(p.delta)}`).join("；"),
      "aria-label": `${label}，查看关系详情`,
      onclick: (ev) => {
        ev.stopPropagation();
        const key = `${team.seed_no}:${playerId}`;
        pairDetail = pairDetail && pairDetail.key === key ? null : { key };
        renderTeams();
      },
    });
  }

  function renderPairDetail(team, playerId) {
    if (!pairDetail || pairDetail.key !== `${team.seed_no}:${playerId}`) return null;
    const pairs = pairDetailLabel(team, playerId);
    if (!pairs.length) return null;
    const allPlayers = new Map();
    for (const row of data.pool || []) {
      allPlayers.set(Number(row.player_id), row.nickname || `玩家 #${row.player_id}`);
    }
    allPlayers.set(Number(team.captain_id), captainNickname(team) || "话事人");
    const box = el("div", { class: "draft-pair-detail", role: "region", "aria-label": "关系详情" });
    for (const pair of pairs) {
      const a = allPlayers.get(Number(pair.player_a)) || `玩家 #${pair.player_a}`;
      const b = allPlayers.get(Number(pair.player_b)) || `玩家 #${pair.player_b}`;
      box.append(
        el(
          "p",
          { class: "meta" },
          `${kindSymbol(pair.kind)} ${a} 与 ${b} · ${relationTitleLabel(pair.title_code)} · ${teamDisplayName(team)} ${signedDelta(pair.delta)} · 第 ${pair.formed_pick_no} 手`,
        ),
      );
    }
    return box;
  }

  function renderTeams() {
    teamsHost.replaceChildren();
    if (!data) return;
    const teams = sortTeams(data.teams || []);
    if (!teams.length) {
      if (data.status !== "idle") {
        teamsHost.append(card("阵容", el("p", { class: "muted" }, "暂无队伍信息。")));
      }
      return;
    }
    const viewer = myDraftViewerStatus(data, myId);
    const mySeed =
      viewer && viewer.team
        ? Number(viewer.team.seed_no)
        : viewer && viewer.seed_no !== null && viewer.seed_no !== undefined
          ? Number(viewer.seed_no)
          : data.my_team_seed !== null && data.my_team_seed !== undefined
            ? Number(data.my_team_seed)
            : null;
    const board = buildDraftSlots(data, mySeed);
    const wrap = card(null);
    wrap.classList.add("draft-board-card");
    const headLine = el(
      "div",
      { class: "status-line draft-board-headline" },
      el("h3", { class: "draft-board-title" }, "阵容"),
      el(
        "span",
        { class: "meta" },
        `已选 ${teams.reduce((sum, t) => sum + (Array.isArray(t.picks) ? t.picks.length : 0), 0)} / ${board.total}`,
      ),
    );
    wrap.append(headLine);
    const boardNode = el("div", { class: "draft-board" });
    const headRow = el("div", { class: "draft-board-row draft-board-headrow" });
    headRow.append(el("span", { class: "draft-board-team" }, "队伍"));
    for (const round of board.rounds) {
      headRow.append(
        el(
          "span",
          { class: "draft-board-round" },
          `${["一", "二", "三", "四"][round.round_no - 1] ?? round.round_no} ${round.direction}`,
        ),
      );
    }
    boardNode.append(headRow);
    const poolById = new Map((data.pool || []).map((p) => [Number(p.player_id), p]));
    for (const row of board.rows) {
      const line = el("div", {
        class: `draft-board-row${row.is_mine ? " is-mine" : ""}`,
        "data-team-seed": String(row.seed_no),
      });
      const teamHead = el(
        "div",
        { class: "draft-board-team" },
        el("strong", null, row.name),
        row.is_mine ? el("span", { class: "badge badge-mine" }, "我") : null,
        pairMarker(row.team, row.captain_id),
      );
      line.append(teamHead);
      for (const cell of row.cells) {
        const pick = cell.pick;
        const cellNode = el("div", {
          class: `draft-board-cell${pick ? " is-filled" : " is-empty"}${cell.is_current ? " is-current" : ""}${cell.is_mine ? " is-mine" : ""}${cell.consecutive_next || cell.consecutive_prev ? " is-consecutive" : ""}`,
          "data-pick-no": cell.pick_no !== null ? String(cell.pick_no) : "",
        });
        if (pick) {
          const entry = poolById.get(Number(pick.player_id));
          const pos = entry ? compactPositions(entry.positions) : "";
          const name = pick.nickname || `玩家 #${pick.player_id}`;
          const mine = myId !== null && Number(pick.player_id) === myId;
          cellNode.append(
            ...[
              el("span", { class: "draft-cell-pickno" }, `${cell.pick_no}${cell.consecutive_next ? " →" : cell.consecutive_prev ? " ←" : ""}`),
              el("span", { class: "draft-cell-name" }, name),
              pos && pos !== "—" ? el("span", { class: "draft-cell-pos" }, pos) : null,
              mine ? el("span", { class: "draft-cell-me" }, "我") : null,
              pick.selection_mode === "auto_timeout"
                ? el("span", { class: "draft-cell-auto" }, "超时自动")
                : null,
              pairMarker(row.team, pick.player_id),
            ].filter(Boolean),
          );
        } else {
          cellNode.append(
            el("span", { class: "draft-cell-pickno" }, `${cell.pick_no ?? "—"}${cell.consecutive_next ? " →" : cell.consecutive_prev ? " ←" : ""}`),
            el("span", { class: "draft-cell-empty" }, "空位"),
          );
        }
        line.append(cellNode);
      }
      boardNode.append(line);
      const detailPlayer =
        pairDetail && pairDetail.key.startsWith(`${row.seed_no}:`)
          ? Number(pairDetail.key.split(":")[1])
          : null;
      if (detailPlayer !== null) {
        const detail = renderPairDetail(row.team, detailPlayer);
        if (detail) boardNode.append(detail);
        else pairDetail = null;
      }
    }
    wrap.append(boardNode);
    teamsHost.append(wrap);
  }

  // ---------- 待选单表 ----------
  function effectivePreviewId() {
    return previewTransientId ?? previewLockedId;
  }

  function relationSummary(entry, captainId, poolById) {
    const preview = Array.isArray(entry.preview) ? entry.preview : [];
    if (!preview.length) return [];
    const ready = preview.filter((item) => item.state === "ready");
    const waiting = preview.filter((item) => item.state === "waiting");
    const ordered = [...ready, ...waiting];
    return ordered.slice(0, 2).map((item) => {
      const other =
        captainId !== null && Number(item.other_player_id) === Number(captainId)
          ? "你"
          : (poolById.get(Number(item.other_player_id)) &&
              poolById.get(Number(item.other_player_id)).nickname) ||
            `玩家 #${item.other_player_id}`;
      const sym = kindSymbol(item.kind);
      const isWaiting = item.state === "waiting";
      const text = isWaiting
        ? `${sym} ${other}（待选）`
        : `${sym} ${other} ${signedDelta(item.delta)}`;
      const title = isWaiting
        ? `${other} 也待选；若以后同队成对会触发关系称号`
        : `${hintInfo(item.title_code).label || relationTitleLabel(item.title_code)} · ${other}`;
      return { text, title, kind: item.kind, waiting: isWaiting };
    });
  }

  function rowDetailNode(entry, captainId, poolById) {
    const preview = Array.isArray(entry.preview) ? entry.preview : [];
    const bits = [];
    bits.push(`常打位置：${formatPositions(entry.positions) || "未填写"}`);
    if (entry.intro) bits.push(`简介：${entry.intro}`);
    const honors = honorNamesFor(honorMap, entry.player_id);
    if (honors.length) bits.push(`荣誉：${honors.join("、")}`);
    const box = el("div", { class: "draft-row-extra" });
    for (const bit of bits) box.append(el("p", { class: "meta" }, bit));
    if (preview.length) {
      const list = el("div", { class: "draft-row-relations" });
      for (const item of preview) {
        const other =
          captainId !== null && Number(item.other_player_id) === Number(captainId)
            ? "你"
            : (poolById.get(Number(item.other_player_id)) &&
                poolById.get(Number(item.other_player_id)).nickname) ||
              `玩家 #${item.other_player_id}`;
        const isWaiting = item.state === "waiting";
        list.append(
          el(
            "span",
            { class: `badge draft-relation-detail${isWaiting ? " is-waiting" : ""}` },
            isWaiting
              ? `${kindSymbol(item.kind)} ${other}（另一个也待选）`
              : `${kindSymbol(item.kind)} ${other} · ${relationTitleLabel(item.title_code)} ${signedDelta(item.delta)}`,
          ),
        );
      }
      box.append(list);
    }
    return box;
  }

  function applyPreviewHighlight() {
    if (!poolHost) return;
    const targetId = effectivePreviewId();
    for (const row of poolHost.querySelectorAll(".draft-candidate-row")) {
      const pid = Number(row.getAttribute("data-player-id"));
      const selected = targetId !== null && pid === Number(targetId);
      row.classList.toggle("is-preview", selected);
      row.setAttribute("aria-selected", selected ? "true" : "false");
      const extra = row.querySelector(".draft-row-extra");
      if (extra) extra.hidden = !selected;
    }
  }

  function setTransientPreview(pid) {
    previewTransientId = pid;
    applyPreviewHighlight();
  }

  function renderPool() {
    poolHost.replaceChildren();
    if (!data || data.status === "idle") return;
    const running = data.status === "running";
    const allPool = Array.isArray(data.pool) ? data.pool : [];
    const pending = allPool.filter((entry) => !entry.picked);
    const poolById = new Map(allPool.map((entry) => [Number(entry.player_id), entry]));
    const canPick = Boolean(data.can_pick) && running;
    const captainId =
      data.current_captain_id !== null && data.current_captain_id !== undefined
        ? Number(data.current_captain_id)
        : null;
    if (previewLockedId !== null) {
      const existing = pending.find((p) => Number(p.player_id) === Number(previewLockedId));
      if (!existing) previewLockedId = null;
    }
    const pool = sortPoolForDraft(pending, { sortKey: poolSort.key, sortDir: poolSort.dir });
    const section = el("section", { class: "draft-pool-section" });
    const sortLabel = (key) => {
      if (poolSort.key !== key) return "";
      return poolSort.dir === "desc" ? " ↓" : " ↑";
    };
    section.append(
      el(
        "div",
        { class: "draft-pool-head" },
        el("h3", { class: "draft-pool-title" }, `待选 · ${pool.length} 人`),
        el(
          "span",
          {
            class: `draft-pool-hint${data.can_pick ? " is-mine" : ""}`,
            "data-draft-hint": "1",
          },
          poolHintText(currentCountdown()),
        ),
      ),
    );
    if (!pool.length) {
      section.append(el("p", { class: "muted" }, running ? "全部选完，等待更新。" : "全部选完。"));
      poolHost.append(section);
      return;
    }
    const table = el("div", { class: "draft-pool-table" });
    const header = el("div", { class: "draft-pool-header", role: "row" });
    header.append(
      el("span", { role: "columnheader" }, "昵称"),
      el(
        "button",
        {
          type: "button",
          class: "draft-sort-btn",
          "data-sort-mmr": "1",
          "aria-label": `按 MMR 排序${poolSort.key === "mmr" ? (poolSort.dir === "desc" ? "（当前降序）" : "（当前升序）") : ""}`,
          onclick: () => {
            if (poolSort.key !== "mmr") poolSort = { key: "mmr", dir: "desc" };
            else if (poolSort.dir === "desc") poolSort = { key: "mmr", dir: "asc" };
            else poolSort = { key: "slot", dir: "asc" };
            renderPool();
          },
        },
        `MMR${sortLabel("mmr")}`,
      ),
      el("span", { role: "columnheader" }, "号位"),
      el("span", { role: "columnheader" }, "与我队关系"),
      el("span", { role: "columnheader" }, "选入"),
    );
    table.append(header);
    const list = el("div", { class: "draft-pool-list", role: "listbox", "aria-label": "待选宝可梦" });
    for (const entry of pool) {
      const pid = Number(entry.player_id);
      const name = entry.nickname || `玩家 #${pid}`;
      const pendingBusy = Boolean(busyPick && previewLockedId === pid && confirmSubmitting);
      const row = el("div", {
        class: "draft-candidate-row",
        role: "option",
        "aria-selected": "false",
        "data-player-id": String(pid),
        onclick: (ev) => {
          if (ev.target && typeof ev.target.closest === "function" && ev.target.closest("button, a, input, textarea, select")) {
            return;
          }
          previewLockedId = pid;
          previewTransientId = null;
          applyPreviewHighlight();
        },
      });
      const nameCell = el(
        "span",
        { class: "draft-cell-name" },
        el("span", { class: "draft-row-name" }, name),
      );
      const mmrCell = el(
        "span",
        { class: "draft-cell-mmr" },
        entry.mmr !== null && entry.mmr !== undefined ? String(entry.mmr) : "—",
      );
      const posList = Array.isArray(entry.positions) ? entry.positions.map(Number) : [];
      const posCell = el(
        "span",
        { class: "draft-cell-pos", "aria-label": `常打位置 ${formatPositions(posList) || "未填写"}` },
        ...[1, 2, 3, 4, 5].map((n) =>
          el("span", { class: `draft-pos-dot${posList.includes(n) ? " is-on" : ""}` }, String(n)),
        ),
      );
      const relItems = relationSummary(entry, captainId, poolById);
      const relCell = el("span", { class: "draft-cell-relations" });
      if (relItems.length) {
        for (const item of relItems) {
          relCell.append(
            el(
              "span",
              {
                class: `draft-rel-chip${item.waiting ? " is-waiting" : ""}`,
                title: item.title,
              },
              item.text,
            ),
          );
        }
      } else {
        relCell.append(el("span", { class: "muted" }, "—"));
      }
      const pickCell = el("span", { class: "draft-cell-pick" });
      if (canPick) {
        const pickBtn = button(pendingBusy ? "提交中…" : "选入", {
          class: "btn btn-small btn-primary draft-pick-btn",
          type: "button",
          "data-pick-btn": "1",
          "data-player-id": String(pid),
          disabled: Boolean(busyPick) || confirmSubmitting,
          "aria-label": `选入 ${name}`,
          onclick: (ev) => {
            ev.stopPropagation();
            openConfirm(entry, pickBtn);
          },
        });
        pickBtn.addEventListener("mouseenter", () => {
          if (!confirmLock) setTransientPreview(pid);
        });
        pickBtn.addEventListener("mouseleave", () => {
          if (previewTransientId === pid) setTransientPreview(null);
        });
        pickBtn.addEventListener("focus", () => {
          if (!confirmLock) setTransientPreview(pid);
        });
        pickBtn.addEventListener("blur", () => {
          if (previewTransientId === pid) setTransientPreview(null);
        });
        pickCell.append(pickBtn);
      } else {
        pickCell.append(el("span", { class: "muted" }, "—"));
      }
      row.append(nameCell, mmrCell, posCell, relCell, pickCell);
      const extra = rowDetailNode(entry, captainId, poolById);
      extra.hidden = true;
      // 让 extra 跨整行显示：作为 row 的最后一个子节点，由 CSS grid-column: 1/-1。
      row.append(extra);
      list.append(row);
    }
    table.append(list);
    section.append(table);
    const notes = el(
      "details",
      { class: "rule-fold draft-pool-notes" },
      el("summary", null, "说明"),
      el("p", { class: "meta" }, "点人查看资料；关系提示只作参考，不阻止选入。"),
      el("p", { class: "meta honor-note" }, honorNoteText()),
    );
    section.append(notes);
    poolHost.append(section);
    applyPreviewHighlight();
  }

  // ---------- 确认面板（D3/D4） ----------
  function cleanupConfirmOverlay() {
    if (confirmCloseTimer !== null) {
      clearTimeout(confirmCloseTimer);
      confirmCloseTimer = null;
    }
    if (confirmOverlay && confirmOverlay.parentNode) {
      confirmOverlay.parentNode.removeChild(confirmOverlay);
    }
    confirmOverlay = null;
    confirmPanel = null;
    if (typeof document !== "undefined" && document.body) {
      document.body.style.overflow = confirmPrevOverflow;
    }
  }

  function openConfirmOverlay() {
    if (typeof document === "undefined" || !document.body) return;
    cleanupConfirmOverlay();
    confirmPrevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    confirmOverlay = el("div", {
      class: "draft-confirm-overlay",
      role: "presentation",
    });
    confirmPanel = el("div", {
      class: "draft-confirm-panel",
      role: "dialog",
      "aria-modal": "true",
      "aria-label": "确认选入",
      tabindex: "-1",
    });
    confirmOverlay.append(confirmPanel);
    document.body.append(confirmOverlay);
    confirmOverlay.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        ev.preventDefault();
        if (!confirmSubmitting) closeConfirm({ restoreFocus: true });
      }
      if (ev.key !== "Tab") return;
      const focusables = Array.from(
        confirmPanel.querySelectorAll('button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled])'),
      );
      if (!focusables.length) {
        ev.preventDefault();
        confirmPanel.focus({ preventScroll: true });
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const active = document.activeElement;
      if (ev.shiftKey && (active === first || active === confirmPanel)) {
        ev.preventDefault();
        last.focus({ preventScroll: true });
      } else if (!ev.shiftKey && active === last) {
        ev.preventDefault();
        first.focus({ preventScroll: true });
      }
    });
    renderConfirmPanel();
  }

  function previewEntriesFor(entry) {
    const poolById = new Map((data.pool || []).map((p) => [Number(p.player_id), p]));
    const captainId =
      data.current_captain_id !== null && data.current_captain_id !== undefined
        ? Number(data.current_captain_id)
        : null;
    return (Array.isArray(entry.preview) ? entry.preview : []).map((item) => {
      const other =
        captainId !== null && Number(item.other_player_id) === Number(captainId)
          ? "你"
          : (poolById.get(Number(item.other_player_id)) &&
              poolById.get(Number(item.other_player_id)).nickname) ||
            `玩家 #${item.other_player_id}`;
      return { ...item, otherName: other };
    });
  }

  function renderConfirmPanel() {
    if (!confirmPanel || !confirmLock) return;
    const entry = confirmLock.entry || {};
    const poolEntry =
      (data.pool || []).find((p) => Number(p.player_id) === Number(entry.player_id)) || entry;
    const name = poolEntry.nickname || entry.nickname || `玩家 #${entry.player_id}`;
    const cdView = countdownView(currentCountdown());
    const entries = previewEntriesFor(poolEntry);
    const ready = entries.filter((e) => e.state === "ready");
    const waiting = entries.filter((e) => e.state === "waiting");
    const total = ready.reduce((sum, e) => sum + (Number(e.delta) || 0), 0);
    confirmPanel.replaceChildren();
    confirmPanel.append(
      el("h3", { class: "draft-confirm-name" }, `确认选入 ${name}`),
      el(
        "p",
        { class: "draft-confirm-stats" },
        `MMR ${poolEntry.mmr ?? "—"} · 号位 ${compactPositions(poolEntry.positions)}`,
      ),
      el(
        "p",
        { class: "draft-confirm-time", "data-confirm-cd": "1" },
        cdView.confirmText,
      ),
    );
    if (ready.length) {
      const list = el("div", { class: "draft-confirm-relations" });
      for (const item of ready) {
        list.append(
          el(
            "p",
            { class: "meta" },
            `${kindSymbol(item.kind)} ${item.otherName} · ${relationTitleLabel(item.title_code)} ${signedDelta(item.delta)}`,
          ),
        );
      }
      confirmPanel.append(
        el("div", { class: "draft-confirm-box" }, el("strong", null, "本手触发"), list),
        el("p", { class: "draft-confirm-total" }, `合计：你 ${signedDelta(total)}`),
      );
    } else {
      confirmPanel.append(el("p", { class: "meta" }, "本手不会触发关系称号。"));
    }
    if (waiting.length) {
      confirmPanel.append(
        el(
          "p",
          { class: "meta draft-confirm-waiting" },
          `未来可能：${waiting.map((e) => `${kindSymbol(e.kind)} ${e.otherName}（另一个也待选）`).join("、")}`,
        ),
      );
    }
    confirmPanel.append(
      el("p", { class: "draft-confirm-warning", "data-confirm-warn": "1" }, "确认后不能改。"),
    );
    const actions = el("div", { class: "draft-confirm-actions" });
    const cancelBtn = button("取消", {
      class: "btn btn-ghost",
      type: "button",
      disabled: confirmSubmitting,
      onclick: () => {
        if (!confirmSubmitting) closeConfirm({ restoreFocus: true });
      },
    });
    const confirmBtn = button(confirmSubmitting ? "提交中…" : `确认选入 ${name}`, {
      class: "btn btn-primary",
      type: "button",
      "data-confirm-pick": "1",
      disabled: confirmSubmitting || !cdView.canConfirm,
      onclick: () => submitPick(),
    });
    actions.append(cancelBtn, confirmBtn);
    confirmPanel.append(actions);
    const focusTarget = confirmSubmitting ? null : confirmBtn;
    if (focusTarget && typeof focusTarget.focus === "function") {
      focusTarget.focus({ preventScroll: true });
    }
  }

  function updateConfirmPanel() {
    if (!confirmPanel || !confirmLock) return;
    const entry = confirmLock.entry;
    const poolEntry = (data.pool || []).find((p) => Number(p.player_id) === Number(entry.player_id));
    if (poolEntry && poolEntry.preview) confirmLock.entry = { ...entry, preview: poolEntry.preview };
    renderConfirmPanel();
  }

  function openConfirm(entry, triggerEl = null) {
    if (stopped || busyPick || confirmSubmitting) return;
    if (!data || data.status !== "running" || !data.can_pick) return;
    if (!entry || entry.picked) return;
    const lock = buildPickLock(data, entry);
    const view = countdownView(currentCountdown());
    if (!lock || !view.canConfirm || !validatePickLock(lock, data).valid) {
      msg.show("本手状态已变化，请重新选择。", "error");
      fetchDraft(true);
      return;
    }
    previewLockedId = Number(entry.player_id);
    previewTransientId = null;
    confirmLock = {
      lock,
      entry: { ...entry },
      triggerPid: Number(entry.player_id),
      triggerEl,
    };
    applyPreviewHighlight();
    openConfirmOverlay();
  }

  function closeConfirm({ restoreFocus = true, animate = true } = {}) {
    const triggerPid = confirmLock ? confirmLock.triggerPid : previewLockedId;
    const hadOverlay = Boolean(confirmOverlay);
    confirmLock = null;
    confirmSubmitting = false;
    if (hadOverlay && animate) {
      const overlay = confirmOverlay;
      overlay.classList.add("is-closing");
      if (confirmCloseTimer !== null) clearTimeout(confirmCloseTimer);
      confirmCloseTimer = setTimeout(() => {
        confirmCloseTimer = null;
        if (confirmOverlay === overlay) cleanupConfirmOverlay();
        else if (overlay.parentNode) overlay.parentNode.removeChild(overlay);
      }, 260);
      confirmOverlay = null;
      confirmPanel = null;
      if (typeof document !== "undefined" && document.body) {
        document.body.style.overflow = confirmPrevOverflow;
      }
    } else {
      cleanupConfirmOverlay();
    }
    applyPreviewHighlight();
    if (restoreFocus && triggerPid !== null && typeof document !== "undefined") {
      const btn = document.querySelector(
        `.draft-pick-btn[data-player-id="${triggerPid}"]`,
      );
      if (btn && typeof btn.focus === "function") btn.focus({ preventScroll: true });
    }
  }

  function invalidateConfirmIfNeeded() {
    if (!confirmLock) return;
    const cdView = countdownView(currentCountdown());
    const check = validatePickLock(confirmLock.lock, data, { expired: !cdView.canConfirm });
    if (!check.valid) {
      const reason = check.reason;
      closeConfirm({ restoreFocus: false });
      if (reason === "expired") {
        msg.show("本手已超时，等待更新…", "warning");
      } else if (reason === "stale") {
        msg.show("状态已更新，请重新选择。", "info");
      } else {
        msg.show("当前已不能选入这名选手。", "info");
      }
      return;
    }
    updateConfirmPanel();
  }

  async function submitPick() {
    if (stopped || !confirmLock || confirmSubmitting || busyPick) return;
    const lock = confirmLock.lock;
    const entry = confirmLock.entry;
    const name = entry.nickname || `玩家 #${entry.player_id}`;
    const cdView = countdownView(currentCountdown());
    const check = validatePickLock(lock, data, { expired: !cdView.canConfirm });
    if (!check.valid) {
      closeConfirm({ restoreFocus: false });
      msg.show(check.reason === "expired" ? "本手已超时，等待更新…" : "状态已更新，请重新选择。", "error");
      fetchDraft(true);
      return;
    }
    const payload = buildPickPayload(lock);
    if (!payload) return;
    confirmSubmitting = true;
    busyPick = true;
    msg.clear();
    pollSeq += 1;
    inFlight = false;
    if (pollTimer !== null) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
    renderConfirmPanel();
    try {
      const res = await api.post("/api/draft/pick", payload);
      if (stopped) return;
      busyPick = false;
      confirmSubmitting = false;
      closeConfirm({ restoreFocus: false, animate: true });
      pollError = "";
      previewLockedId = null;
      previewTransientId = null;
      applyState(res, { force: true });
      msg.show(`已选入 ${name}。`, "ok");
      showToast(`已选入 ${name}。`, "ok");
      schedule();
    } catch (err) {
      if (stopped) return;
      busyPick = false;
      confirmSubmitting = false;
      const info = pickErrorInfo(err);
      msg.show(info.message, "error");
      showToast(info.message, "error");
      closeConfirm({ restoreFocus: false });
      const status = Number(err && err.status) || 0;
      if (info.refresh || status === 0) {
        await fetchDraft(true);
      } else {
        schedule();
      }
    }
  }

  // ---------- 状态应用与轮询 ----------
  function applyState(fresh, { force = false } = {}) {
    if (fresh && typeof fresh === "object") {
      updateHubNav(
        hub,
        periodHubStatuses(fresh.period_status, {
          picksMade:
            fresh.status === "done"
              ? 16
              : fresh.status === "running"
                ? Math.max(0, Number(fresh.pick_no || 1) - 1)
                : null,
        }),
      );
    }
    const prev = data;
    if (
      fresh &&
      fresh.status === "running" &&
      prev &&
      prev.status === "running" &&
      Number(fresh.pick_no) === Number(prev.pick_no) &&
      fresh.current_captain_id !== prev.current_captain_id
    ) {
      const prevName = currentCaptainName(prev) || "上一话事人";
      const newName = currentCaptainName(fresh) || "当前话事人";
      if (prev.current_captain_id !== null && Number(prev.current_captain_id) === myId) {
        let nextMine = null;
        const myTeam = sortTeams(fresh.teams || []).find(
          (t) => Number(t.captain_id) === Number(myId),
        );
        const order = Array.isArray(fresh.pick_order) ? fresh.pick_order : [];
        if (myTeam) {
          for (let p = Number(fresh.pick_no); p <= order.length; p += 1) {
            if (Number(order[p - 1]) === Number(myTeam.seed_no)) {
              nextMine = p;
              break;
            }
          }
        }
        swapNoticeText = `你超时，改由${newName}选${nextMine ? ` · 你下一手是第 ${nextMine} 手` : ""}。`;
      } else {
        swapNoticeText = `${prevName} 超时，改由${newName}选（第 ${fresh.pick_no} 手重新计时）。`;
      }
    } else if (
      !fresh ||
      fresh.status !== "running" ||
      !prev ||
      fresh.status !== prev.status ||
      Number(fresh.pick_no) !== Number(prev.pick_no)
    ) {
      // 新选人完成后也保留一条简短上一手提示（不在同手换人时触发）。
      if (fresh && fresh.status === "running" && prev && prev.status === "running") {
        const prevPicks = new Set();
        for (const team of prev.teams || []) {
          for (const pick of team.picks || []) prevPicks.add(Number(pick.pick_no));
        }
        let newPick = null;
        for (const team of fresh.teams || []) {
          for (const pick of team.picks || []) {
            if (!prevPicks.has(Number(pick.pick_no))) newPick = { ...pick, team };
          }
        }
        if (newPick) {
          const who = captainNickname(newPick.team) || "话事人";
          const picked = newPick.nickname || `玩家 #${newPick.player_id}`;
          swapNoticeText =
            newPick.selection_mode === "auto_timeout"
              ? `系统已选 ${picked}（${teamDisplayName(newPick.team)}）`
              : `第 ${newPick.pick_no} 手 · ${who}选了 ${picked}`;
        } else {
          swapNoticeText = "";
        }
      } else {
        swapNoticeText = "";
      }
    }
    data = fresh;
    if (fresh && fresh.server_now_ms !== undefined && fresh.server_now_ms !== null) {
      clockOffset = serverOffset(fresh.server_now_ms, Date.now());
    }
    const key = draftFingerprint(fresh);
    const changed = key !== lastKey;
    lastKey = key;
    const sig = honorRefreshSignature(fresh);
    if (sig !== honorSignature) {
      honorSignature = sig;
      fetchHonors();
    }
    if (fresh && fresh.status !== "running") {
      previewLockedId = null;
      previewTransientId = null;
      pairDetail = null;
      if (confirmLock) closeConfirm({ restoreFocus: false, animate: false });
    } else if (previewLockedId !== null) {
      const exists = (fresh.pool || []).some(
        (p) => Number(p.player_id) === Number(previewLockedId) && !p.picked,
      );
      if (!exists) previewLockedId = null;
      if (pairDetail) {
        const still = (fresh.teams || []).some((t) =>
          pairDetailLabel(t, Number(String(pairDetail.key).split(":")[1])).length,
        );
        if (!still) pairDetail = null;
      }
    }
    if (changed || force) {
      renderStatus();
      renderTeams();
      renderPool();
    }
    invalidateConfirmIfNeeded();
    updatePollError();
    updateCountdownDom();
    syncTicker();
    return changed;
  }

  async function fetchDraft(manual = false) {
    if (stopped || busyPick || startDraftBusy) return;
    if (!manual && (inFlight || pollTimer !== null)) return;
    if (pollTimer !== null) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
    const seq = ++pollSeq;
    inFlight = true;
    try {
      const fresh = await api.get("/api/draft");
      if (stopped || seq !== pollSeq) return;
      if (busyPick || startDraftBusy) return;
      pollError = "";
      applyState(fresh);
      if (
        fresh &&
        fresh.status === "idle" &&
        fresh.period_status === "boarding" &&
        !busyPick &&
        !startDraftBusy
      ) {
        await refreshPeriodState();
      }
    } catch (err) {
      if (stopped || seq !== pollSeq) return;
      if (busyPick || startDraftBusy) return;
      pollError = errorMessage(err);
      updatePollError();
    } finally {
      if (!stopped && seq === pollSeq) {
        inFlight = false;
        updatePollError();
        schedule();
      }
    }
  }

  async function refreshPeriodState(forceRender = false) {
    if (stopped || periodBusy) return null;
    periodBusy = true;
    const seq = ++periodSeq;
    try {
      const fresh = await api.get("/api/period");
      if (stopped || seq !== periodSeq) return null;
      const nextKey = periodFingerprint(fresh);
      const changed = nextKey !== periodKey;
      periodState = fresh;
      periodKey = nextKey;
      if (startPanelOpen && startPanelToken && isStartDraftPanelStale(startPanelToken, fresh)) {
        startPanelOpen = false;
        startPanelToken = null;
        startPanelNotice = "名单已变，请重新确认";
        msg.show("名单已变，请重新确认", "info");
      }
      if (changed) {
        if (!data || data.status === "idle") renderStatus();
      } else if (forceRender && (!data || data.status === "idle")) {
        renderStatus();
      }
      if (
        fresh &&
        fresh.period &&
        fresh.period.status === "drafting" &&
        data &&
        data.status === "idle" &&
        !busyPick &&
        !startDraftBusy
      ) {
        setTimeout(() => {
          if (!stopped) fetchDraft(true);
        }, 0);
      }
      return fresh;
    } catch (_err) {
      return null;
    } finally {
      periodBusy = false;
    }
  }

  async function submitStartDraft() {
    if (stopped || startDraftBusy) return;
    const payload = startDraftPayload(startPanelToken);
    if (!payload) {
      startPanelOpen = false;
      startPanelToken = null;
      startPanelNotice = "请重新打开确认面板核对名单";
      renderStatus();
      return;
    }
    startDraftBusy = true;
    startPanelNotice = "";
    msg.clear();
    pollSeq += 1;
    inFlight = false;
    if (pollTimer !== null) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
    renderStatus();
    try {
      const res = await api.post("/api/period/start-draft", payload);
      if (stopped) return;
      startDraftBusy = false;
      startPanelOpen = false;
      startPanelToken = null;
      periodState = res;
      periodKey = periodFingerprint(res);
      const text = actionResultMessage("start_draft", res && res.changed !== false, res);
      msg.show(text, "ok");
      showToast(text, "ok");
      if (res && res.status === "drafting") {
        await fetchDraft(true);
      } else {
        renderStatus();
        await refreshPeriodState(true);
        schedule();
      }
    } catch (err) {
      if (stopped) return;
      startDraftBusy = false;
      startPanelOpen = false;
      startPanelToken = null;
      const stale =
        err && (err.code === "stale_version" || err.code === "state_conflict" || err.status === 409);
      const message = stale ? "名单已变，请重新确认" : errorMessage(err);
      startPanelNotice = message;
      msg.show(message, "error");
      showToast(message, "error");
      await refreshPeriodState(true);
      await fetchDraft(true);
      renderStatus();
      schedule();
    }
  }

  function schedule() {
    if (stopped) return;
    if (pollTimer !== null) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
    if (typeof document !== "undefined" && document.hidden) return;
    if (busyPick || startDraftBusy || inFlight) return;
    const interval = draftPollIntervalMs(data, myId);
    if (!interval) return;
    pollTimer = setTimeout(() => {
      pollTimer = null;
      fetchDraft(false);
    }, interval);
  }

  function onVisibilityChange() {
    if (stopped) return;
    if (typeof document !== "undefined" && document.hidden) {
      if (pollTimer !== null) {
        clearTimeout(pollTimer);
        pollTimer = null;
      }
      if (honorTimer !== null) {
        clearTimeout(honorTimer);
        honorTimer = null;
      }
      stopTicker();
      return;
    }
    syncTicker();
    fetchHonors();
    if (busyPick || startDraftBusy) {
      updateCountdownDom();
      return;
    }
    if (!draftPollIntervalMs(data, myId)) return;
    fetchDraft(true);
  }

  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", onVisibilityChange);
  }
  applyState(initial);
  schedule();
  if (initial && initial.status === "idle" && initial.period_status === "boarding") {
    void refreshPeriodState();
  }

  return () => {
    stopped = true;
    honorSeq += 1;
    periodSeq += 1;
    if (pollTimer !== null) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
    if (honorTimer !== null) {
      clearTimeout(honorTimer);
      honorTimer = null;
    }
    if (confirmCloseTimer !== null) {
      clearTimeout(confirmCloseTimer);
      confirmCloseTimer = null;
    }
    if (confirmOverlay && confirmOverlay.parentNode) {
      confirmOverlay.parentNode.removeChild(confirmOverlay);
    }
    if (typeof document !== "undefined" && document.body) {
      document.body.style.overflow = confirmPrevOverflow;
    }
    stopTicker();
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", onVisibilityChange);
    }
  };
}
