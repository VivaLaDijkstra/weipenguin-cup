// 选人页 `/draft`：公开可看；当前轮次话事人点候选卡选人（不可反悔）。
// 倒计时用 server_now_ms 校准本机时钟；当前话事人 1 秒轮询、其他 2 秒，
// 后台暂停、切页清理；倒计时文本本地每秒更新，不整页重绘。

import { el } from "../dom.js";
import { hubNav, periodHubStatuses, updateHubNav } from "../hub-nav.js";
import { api, errorMessage } from "../api.js";
import {
  card,
  link,
  loadErrorNode,
  skeletonView,
  messageArea,
  notice,
  showToast,
} from "../components.js";
import { formatPositions } from "../format.js";
import { stageNextStep } from "../next-step.js";
import { periodStatusLabel } from "../period-utils.js";
import {
  buildHonorMap,
  captainNickname,
  countdownState,
  currentCaptainName,
  draftFingerprint,
  draftPollIntervalMs,
  draftStatusLabel,
  formatTurnProgress,
  hintInfo,
  honorBadgeText,
  honorMapFingerprint,
  honorNamesFor,
  pickErrorInfo,
  pickedByLabel,
  selectionModeLabel,
  serverOffset,
  sortPicks,
  sortPool,
  sortTeams,
  teamDisplayName,
} from "../draft-utils.js";

const TICK_MS = 500;
const HONORS_POLL_MS = 15000;
const HONOR_NOTE_TEXT = "荣誉标识来自最近一次正式结算；结算后自动更新。";

function countdownPhaseClass(phase) {
  if (phase === "normal") return "countdown-normal";
  if (phase === "grace" || phase === "deadline") return "countdown-grace";
  if (phase === "expired") return "countdown-expired";
  return "";
}

function countdownClass(phase) {
  const phaseClass = countdownPhaseClass(phase);
  return phaseClass ? `draft-countdown ${phaseClass}` : "draft-countdown";
}

function stickyTimeText(cd) {
  if (!cd || cd.phase === "none") return "--:--";
  if (cd.phase === "expired") return "超时";
  if (cd.phase === "deadline") return "00:00";
  const sec = Math.max(0, Number(cd.seconds) || 0);
  const mm = String(Math.floor(sec / 60)).padStart(2, "0");
  const ss = String(sec % 60).padStart(2, "0");
  return `${mm}:${ss}`;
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

  const rawMyId = ctx.session.player ? Number(ctx.session.player.player_id) : null;
  const myId = rawMyId !== null && Number.isFinite(rawMyId) ? rawMyId : null;
  let data = initial;
  let clockOffset = serverOffset(initial && initial.server_now_ms, Date.now());
  let lastKey = "";
  let pollError = "";
  let busyPick = false;
  let busyPlayerId = null;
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

  const hub = hubNav("period", "draft", periodHubStatuses(initial && initial.period_status, {
    picksMade:
      initial && initial.status === "done"
        ? 16
        : initial && initial.status === "running"
          ? Math.max(0, Number(initial.pick_no || 1) - 1)
          : null,
  }));
  const graceMsInit = Number(initial && initial.grace_ms) || 0;
  const graceRule =
    graceMsInit > 0
      ? `宽限 ${graceMsInit} ms 内仍可点选（服务端按收到请求时刻判定是否按时）；`
      : "";
  const heading = el(
    "div",
    { class: "draft-head" },
    el("h2", { class: "sr-only" }, "选人页"),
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
      `4 位话事人按 1–2–3–4 / 4–3–2–1 蛇形顺序共 16 手，每手 60 秒；当前轮次话事人点候选卡即定、不可反悔；${graceRule}页面自动刷新：当前轮次话事人每 1 秒、其他人每 2 秒；轮次、倒计时与超时以服务端为准。所有人可只读围观。`,
    ),
  );
  const pollHost = el("div", { class: "poll-status", "aria-live": "polite" });
  layoutHost.append(teamsHost, poolHost);
  view.replaceChildren(heading, msg.node, statusHost, stickyHost, layoutHost, rulesHost, pollHost);

  // 桌面端候选池与四队并排；手机端四队摘要默认折叠，候选池优先。
  const desktopMq =
    typeof window !== "undefined" && typeof window.matchMedia === "function"
      ? window.matchMedia("(min-width: 900px)")
      : null;
  let teamsOpen = Boolean(desktopMq && desktopMq.matches);
  let teamsDetails = null;
  function onDesktopMqChange(ev) {
    teamsOpen = Boolean(ev.matches);
    if (teamsDetails) teamsDetails.open = teamsOpen;
  }
  if (desktopMq) {
    if (typeof desktopMq.addEventListener === "function") {
      desktopMq.addEventListener("change", onDesktopMqChange);
    } else if (typeof desktopMq.addListener === "function") {
      desktopMq.addListener(onDesktopMqChange);
    }
  }

  let viewMode = "";
  function syncViewMode(status) {
    const mode = status === "running" ? "running" : "other";
    if (mode === viewMode) return;
    viewMode = mode;
    stickyHost.hidden = mode !== "running";
    if (mode === "running") {
      layoutHost.classList.add("draft-layout-running");
      layoutHost.replaceChildren(teamsHost, poolHost);
      // 进行中：吸顶状态条 + 四队摘要/候选池优先；状态区、消息区和轮询错误放到下方，
      // 避免 can_pick 翻转或提示出现时把候选卡往下挤造成误点。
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

  function poolHintText(cd) {
    if (!data || data.status !== "running") return "";
    if (cd && cd.phase === "expired") return "本手已超时，等待服务端让位…";
    if (data.can_pick) return "点击即选定，无法撤回";
    if (isCurrentCaptainMe()) return "当前轮次是你，但选人已冻结";
    if (myId === null) return "游客只读围观 · 仅当前话事人可选";
    return "只读围观 · 仅当前话事人可选";
  }

  function buildStickyBar() {
    const total =
      Array.isArray(data.pick_order) && data.pick_order.length ? data.pick_order.length : 16;
    const periodNo = data.period_no !== null && data.period_no !== undefined ? data.period_no : "—";
    const currentName = currentCaptainName(data) || "—";
    const isMine = isCurrentCaptainMe();
    const cd = currentCountdown();
    const phaseClass = countdownPhaseClass(cd.phase);
    const titleText = data.can_pick
      ? "轮到你选人"
      : isMine
        ? "当前轮次是你（已冻结）"
        : `轮到 ${currentName} 选人`;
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
          `第 ${periodNo} 期 / 第 ${data.pick_no ?? "?"} 手，共 ${total} 手`,
        ),
        el("h3", { class: "draft-banner-title" }, titleText),
      ),
      el(
        "div",
        {
          class: phaseClass ? `draft-banner-time ${phaseClass}` : "draft-banner-time",
          "data-sticky-cd": "1",
          role: "timer",
        },
        stickyTimeText(cd),
      ),
    );
  }

  function updatePollError() {
    pollHost.textContent = pollError ? `状态刷新失败：${pollError}（正在自动重试）` : "";
  }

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
    if (honorLoaded && honorStatus !== "official") {
      return `${HONOR_NOTE_TEXT}（尚无已结算期次，暂无荣誉标识）`;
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
        renderStatus();
        renderTeams();
        renderPool();
        updateCountdownDom();
      } else {
        honorStatus = nextStatus;
      }
    } catch (_err) {
      if (stopped || seq !== honorSeq) return;
      // 荣誉数据失败不影响选人主流程；下一次定时轮询自动重试。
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

  function updateCountdownDom() {
    const cd = currentCountdown();
    for (const node of statusHost.querySelectorAll("[data-countdown]")) {
      node.className = countdownClass(cd.phase);
      node.textContent = cd.text || "";
    }
    const stickyCd = stickyHost.querySelector("[data-sticky-cd]");
    if (stickyCd) {
      const phaseClass = countdownPhaseClass(cd.phase);
      stickyCd.className = phaseClass
        ? `draft-banner-time ${phaseClass}`
        : "draft-banner-time";
      stickyCd.textContent = stickyTimeText(cd);
    }
    const hintNode = poolHost.querySelector("[data-draft-hint]");
    if (hintNode && data && data.status === "running") {
      hintNode.textContent = poolHintText(cd);
      hintNode.classList.toggle("is-mine", Boolean(data.can_pick));
    }
    if (data && data.status === "running" && cd.phase === "expired" && !busyPick) {
      const key = `${data.pick_no}:${data.version}:${data.turn_void_at_ms}`;
      if (lastExpiredKey !== key) {
        lastExpiredKey = key;
        // 到达/超过 turn_void_at_ms：立即 GET 一次（服务端 GET 快路径会惰性推进超时让位）。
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
      if (data.period_status) bits.push(`本期状态：${periodStatusLabel(data.period_status)}`);
      if (bits.length) wrap.append(el("p", { class: "meta" }, bits.join(" · ")));
      let text;
      if (data.period_status === "closed") {
        text = "本期已关车门，等待在任 4 位话事人 4/4 点「开始选人」；选人开始后本页会自动刷新。";
      } else if (data.period_status === "idle" || data.period_status === "boarding") {
        text = `本期尚未开始选人（当前：${periodStatusLabel(data.period_status)}）：请先在「本期出勤」完成发车与 4/4 关车门，再 4/4 开始选人。`;
      } else if (data.period_status === "settled") {
        text = "本期已结算，没有可查看的选人数据。";
      } else if (!data.period_status) {
        text = "当前没有进行中的期次，等待运营开启下一期并完成出勤流程。";
      } else {
        text = "选人尚未开始。需先在本期出勤完成：4/4 发车 → 4/4 关车门 → 4/4 开始选人。";
      }
      const step = data.period_status
        ? { href: "/period", label: "前往本期出勤" }
        : stageNextStep(null, { isPlayer: myId !== null });
      wrap.append(
        notice(text, "info"),
        el(
          "p",
          { class: "actions-row" },
          link(step.href, step.label, { class: "btn btn-primary" }),
        ),
      );
      statusHost.append(wrap);
      return;
    }

    if (status === "done") {
      const total =
        Array.isArray(data.pick_order) && data.pick_order.length ? data.pick_order.length : 16;
      const line = el(
        "div",
        { class: "status-line" },
        el("span", { class: "badge status-drafted" }, "选人完成"),
        el("span", { class: "badge badge-strong" }, `${total}/${total} 手已完成`),
        data.period_no !== null && data.period_no !== undefined
          ? el("span", { class: "badge" }, `第 ${data.period_no} 期`)
          : null,
      );
      const wrap = card(null);
      wrap.append(
        line,
        notice("选人完成：4 队名单与队伍总 SP 已写入；选人称号已在完成时入账。", "ok"),
        el(
          "p",
          { class: "actions-row" },
          link("/period", "返回本期出勤", { class: "btn btn-primary" }),
        ),
      );
      if (data.my_team_seed !== null && data.my_team_seed !== undefined) {
        wrap.append(el("p", { class: "meta" }, `你的队伍：${data.my_team_seed} 号种子队`));
      }
      statusHost.append(wrap);
      return;
    }

    if (status === "running") {
      stickyHost.replaceChildren(buildStickyBar());
      if (swapNoticeText) statusHost.append(notice(swapNoticeText, "warning"));
      return;
    }

    // 其它状态兜底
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

  // ---------- 四队面板 ----------
  function renderTeams() {
    teamsHost.replaceChildren();
    teamsDetails = null;
    if (!data) return;
    const teams = sortTeams(data.teams || []);
    if (!teams.length) {
      if (data.status !== "idle") {
        teamsHost.append(card("四队面板", el("p", { class: "muted" }, "暂无队伍信息。")));
      }
      return;
    }
    const grid = el("div", { class: "draft-teams" });
    const currentId =
      data.status === "running" && data.current_captain_id !== null && data.current_captain_id !== undefined
        ? Number(data.current_captain_id)
        : null;
    for (const team of teams) {
      const isCurrent = currentId !== null && Number(team.captain_id) === currentId;
      const isMine =
        data.my_team_seed !== null &&
        data.my_team_seed !== undefined &&
        Number(data.my_team_seed) === Number(team.seed_no);
      const cardNode = el("div", {
        class: `draft-team${isCurrent ? " current" : ""}`,
        "data-team-seed": String(team.seed_no),
      });
      const head = el(
        "div",
        { class: "status-line" },
        el("strong", null, teamDisplayName(team)),
        isCurrent ? el("span", { class: "badge badge-strong" }, "当前轮到") : null,
        isMine ? el("span", { class: "badge badge-mine" }, "我的队") : null,
      );
      cardNode.append(head);

      const cap = team.captain || {};
      const capName = captainNickname(team) || "—";
      const capLine = el("p", { class: "meta" }, `话事人：${capName}`);
      const capPlayerId =
        cap.player_id !== null && cap.player_id !== undefined ? cap.player_id : team.captain_id;
      for (const badge of honorBadges(capPlayerId)) capLine.append(" ", badge);
      if (cap.sp !== null && cap.sp !== undefined) capLine.append(` · SP ${cap.sp}`);
      if (cap.mmr !== null && cap.mmr !== undefined) capLine.append(` · MMR ${cap.mmr}`);
      cardNode.append(capLine);
      if (Array.isArray(cap.positions) && cap.positions.length) {
        cardNode.append(el("p", { class: "meta" }, `位置 ${formatPositions(cap.positions)}`));
      }
      cardNode.append(
        el(
          "p",
          { class: "draft-team-sp" },
          team.team_sp !== null && team.team_sp !== undefined
            ? `队伍总 SP：${team.team_sp}`
            : "队伍总 SP：选人完成后计算",
        ),
      );

      const picks = sortPicks(team.picks || []);
      if (!picks.length) {
        cardNode.append(el("p", { class: "muted" }, "尚未选人"));
      } else {
        const list = el("ul", { class: "draft-pick-list" });
        for (const pick of picks) {
          const mode = selectionModeLabel(pick.selection_mode);
          list.append(
            el(
              "li",
              null,
              el("span", { class: "rank-badge" }, `第 ${pick.pick_no} 手`),
              el("span", { class: "draft-pick-name" }, pick.nickname || `玩家 #${pick.player_id}`),
              ...honorBadges(pick.player_id),
              pick.sp !== null && pick.sp !== undefined
                ? el("span", { class: "meta" }, `SP ${pick.sp}`)
                : null,
              mode
                ? el(
                    "span",
                    {
                      class: `badge${pick.selection_mode === "auto_timeout" ? " badge-warn" : ""}`,
                    },
                    mode,
                  )
                : null,
            ),
          );
        }
        cardNode.append(list);
      }
      grid.append(cardNode);
    }
    if (data.status === "running") {
      const pickedTotal = teams.reduce(
        (sum, team) => sum + (Array.isArray(team.picks) ? team.picks.length : 0),
        0,
      );
      const total =
        Array.isArray(data.pick_order) && data.pick_order.length ? data.pick_order.length : 16;
      const details = el(
        "details",
        { class: "card draft-teams-fold" },
        el(
          "summary",
          { class: "draft-teams-summary" },
          el("strong", null, "四队阵容"),
          el("span", { class: "meta" }, `已选 ${pickedTotal} / ${total}`),
        ),
        grid,
      );
      details.open = teamsOpen;
      details.addEventListener("toggle", () => {
        teamsOpen = details.open;
      });
      teamsDetails = details;
      teamsHost.append(details);
      return;
    }
    const wrap = card("四队面板");
    wrap.append(grid);
    teamsHost.append(wrap);
  }

  // ---------- 候选池 ----------
  function setPoolBusyUI() {
    for (const btn of poolHost.querySelectorAll("button[data-pick-btn]")) {
      btn.disabled = true;
      const cta = btn.querySelector(".draft-pick-cta");
      if (Number(btn.getAttribute("data-player-id")) === busyPlayerId) {
        btn.classList.add("pending");
        if (cta) cta.textContent = "提交中";
      } else {
        btn.classList.remove("pending");
        if (cta) cta.textContent = "选择";
      }
    }
  }

  function resetPoolBusyUI() {
    for (const btn of poolHost.querySelectorAll("button[data-pick-btn]")) {
      btn.disabled = false;
      btn.classList.remove("pending");
      const cta = btn.querySelector(".draft-pick-cta");
      if (cta) cta.textContent = "选择";
    }
  }

  function renderPool() {
    poolHost.replaceChildren();
    if (!data || data.status === "idle") return;
    const running = data.status === "running";
    const pool = sortPool(data.pool || []);
    const teams = sortTeams(data.teams || []);
    const canPick = Boolean(data.can_pick) && running;
    const section = running
      ? el("section", { class: "draft-pool-section" })
      : card(`候选池（${pool.length} 位宝可梦）`);

    const notes = [
      "按冻结快照 slot 顺序展示；关系提示只作参考、不阻止点选，服务端判定为准。",
      honorNoteText(),
    ];
    if (running) {
      section.append(
        el(
          "div",
          { class: "draft-pool-head" },
          el("h3", { class: "draft-pool-title" }, "候选池"),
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
    } else {
      section.append(
        el("p", { class: "meta" }, notes[0]),
        el("p", { class: "meta honor-note" }, notes[1]),
      );
    }

    if (!pool.length) {
      section.append(el("p", { class: "muted" }, "暂无候选池。"));
      poolHost.append(section);
      return;
    }

    const list = el("div", { class: "draft-pool" });
    for (const entry of pool) {
      const pid = Number(entry.player_id);
      const pickable = canPick && !entry.picked;
      const hints = Array.isArray(entry.hints) ? entry.hints : [];
      const name = entry.nickname || `玩家 #${pid}`;
      const pending = Boolean(busyPick && busyPlayerId === pid);
      const children = [];
      const honors = honorBadges(pid);
      const head = el(
        "span",
        { class: "draft-card-head" },
        el("span", { class: "draft-card-name" }, name),
        el(
          "span",
          { class: `draft-pick-cta${pending ? " pending" : ""}` },
          pending ? "提交中" : "选择",
        ),
      );
      children.push(head);
      if (honors.length) {
        children.push(el("span", { class: "draft-card-honors" }, ...honors));
      }
      const stats = el(
        "span",
        { class: "draft-card-stats" },
        el("strong", { class: "draft-card-sp" }, `SP ${entry.sp ?? "—"}`),
        entry.mmr !== null && entry.mmr !== undefined
          ? el("span", { class: "draft-card-mmr" }, `${entry.mmr} MMR`)
          : null,
      );
      children.push(stats);
      const metaBits = [];
      if (entry.slot_no !== null && entry.slot_no !== undefined) metaBits.push(`#${entry.slot_no}`);
      metaBits.push(`位置 ${formatPositions(entry.positions)}`);
      children.push(el("span", { class: "meta draft-card-meta" }, metaBits.join(" · ")));
      if (entry.intro) {
        children.push(el("span", { class: "intro draft-card-intro" }, entry.intro));
      }

      let hintRow = null;
      if (!entry.picked && hints.length) {
        hintRow = el("span", { class: "draft-hints" });
        for (const code of hints) {
          const info = hintInfo(code);
          hintRow.append(
            el(
              "span",
              {
                class: "badge badge-warn draft-hint",
                title: `${info.desc || info.label}（仅提示，服务端判定为准）`,
              },
              `⚠ ${info.label}`,
            ),
          );
        }
      }
      const pickedLabel = entry.picked ? pickedByLabel(entry, teams) || "已被选走" : "";
      const pickedBadge = entry.picked
        ? el(
            "span",
            { class: "badge badge-muted draft-picked-badge", title: pickedLabel },
            pickedLabel,
          )
        : null;
      if (running) {
        // 固定高度底栏：未选/有提示/已选走都占同一行高，换手或选走卡片不推动下方候选位。
        const footer = el("span", { class: "draft-card-footer" });
        if (pickedBadge) footer.append(pickedBadge);
        else if (hintRow) footer.append(hintRow);
        children.push(footer);
      } else if (pickedBadge) {
        children.push(pickedBadge);
      } else if (hintRow) {
        children.push(hintRow);
      }

      if (pickable) {
        list.append(
          el(
            "button",
            {
              type: "button",
              class: `draft-card pickable`,
              "data-player-id": String(pid),
              "data-pick-btn": "1",
              disabled: Boolean(busyPick),
              "aria-label": `选择 ${name}`,
              onclick: () => onPick(entry),
            },
            ...children,
          ),
        );
      } else {
        const node = el(
          "div",
          {
            class: `draft-card${entry.picked ? " picked" : ""}${canPick ? " unpicked-readonly" : ""}`,
            "data-player-id": String(pid),
          },
          ...children,
        );
        if (pending) node.classList.add("pending");
        list.append(node);
      }
    }
    section.append(list);
    if (running) {
      section.append(
        el(
          "details",
          { class: "rule-fold draft-pool-notes" },
          el("summary", null, "候选池说明与荣誉标识"),
          el("p", { class: "meta" }, notes[0]),
          el("p", { class: "meta honor-note" }, notes[1]),
        ),
      );
    }
    poolHost.append(section);
  }

  // ---------- 点选 ----------
  async function onPick(entry) {
    if (stopped || busyPick) return;
    if (!data || data.status !== "running" || !data.can_pick) return;
    if (!entry || entry.picked) return;
    const pickNo = data.pick_no;
    const version = data.version;
    if (pickNo === null || pickNo === undefined || version === null || version === undefined) {
      return;
    }
    const pid = Number(entry.player_id);
    const name = entry.nickname || `玩家 #${pid}`;
    busyPick = true;
    busyPlayerId = pid;
    msg.clear();
    // 作废在途轮询并暂停轮询；POST 返回状态后直接重绘并续排。
    pollSeq += 1;
    inFlight = false;
    if (pollTimer !== null) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
    setPoolBusyUI();
    try {
      const res = await api.post("/api/draft/pick", {
        pick_no: pickNo,
        player_id: pid,
        version,
      });
      if (stopped) return;
      busyPick = false;
      busyPlayerId = null;
      pollError = "";
      applyState(res, { force: true });
      msg.show(`已选择 ${name}。`, "ok");
      showToast(`已选择 ${name}。`, "ok");
      schedule();
    } catch (err) {
      if (stopped) return;
      busyPick = false;
      busyPlayerId = null;
      const info = pickErrorInfo(err);
      msg.show(info.message, "error");
      showToast(info.message, "error");
      if (info.refresh) {
        // 立即重新 GET（409 stale_version / voided / state_conflict）
        await fetchDraft(true);
      } else {
        resetPoolBusyUI();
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
      swapNoticeText = `${prevName} 超时，顺位已让给 ${newName}（第 ${fresh.pick_no} 手重新计时）。`;
    } else if (
      !fresh ||
      fresh.status !== "running" ||
      !prev ||
      fresh.status !== prev.status ||
      Number(fresh.pick_no) !== Number(prev.pick_no)
    ) {
      swapNoticeText = "";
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
    if (changed || force) {
      renderStatus();
      renderTeams();
      renderPool();
    }
    updatePollError();
    updateCountdownDom();
    syncTicker();
    return changed;
  }

  async function fetchDraft(manual = false) {
    if (stopped || busyPick) return;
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
      if (busyPick) return;
      pollError = "";
      applyState(fresh);
    } catch (err) {
      if (stopped || seq !== pollSeq) return;
      if (busyPick) return;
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

  function schedule() {
    if (stopped) return;
    if (pollTimer !== null) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
    if (typeof document !== "undefined" && document.hidden) return;
    if (busyPick || inFlight) return;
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
    if (busyPick) {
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

  return () => {
    stopped = true;
    honorSeq += 1;
    if (pollTimer !== null) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
    if (honorTimer !== null) {
      clearTimeout(honorTimer);
      honorTimer = null;
    }
    stopTicker();
    if (desktopMq) {
      if (typeof desktopMq.removeEventListener === "function") {
        desktopMq.removeEventListener("change", onDesktopMqChange);
      } else if (typeof desktopMq.removeListener === "function") {
        desktopMq.removeListener(onDesktopMqChange);
      }
    }
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", onVisibilityChange);
    }
  };
}
