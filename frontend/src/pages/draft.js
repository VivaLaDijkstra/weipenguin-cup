// 选人页 `/draft`：公开可看；当前轮次话事人点候选卡选人（不可反悔）。
// 倒计时用 server_now_ms 校准本机时钟；当前话事人 1 秒轮询、其他 2 秒，
// 后台暂停、切页清理；倒计时文本本地每秒更新，不整页重绘。

import { el } from "../dom.js";
import { hubPageHeader, hubNav, periodHubStatuses, updateHubNav } from "../hub-nav.js";
import { api, errorMessage } from "../api.js";
import {
  card,
  link,
  loadErrorNode,
  loadingView,
  messageArea,
  notice,
  pageHeading,
  showToast,
} from "../components.js";
import { formatPositions } from "../format.js";
import { periodStatusLabel } from "../period-utils.js";
import {
  buildHonorMap,
  captainNickname,
  countdownState,
  currentCaptainName,
  currentTeam,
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

function countdownClass(phase) {
  if (phase === "normal") return "draft-countdown countdown-normal";
  if (phase === "grace" || phase === "deadline") return "draft-countdown countdown-grace";
  if (phase === "expired") return "draft-countdown countdown-expired";
  return "draft-countdown";
}

function countdownHintText(cd, grace) {
  if (cd.phase === "grace") {
    return `处于宽限段（${grace} ms）：仍可点选，服务端按收到请求时刻判定是否按时。`;
  }
  if (cd.phase === "deadline") {
    return "已到截止时刻：到达时刻 <= 截止时刻仍算按时，仍可点选；确认是否超时以服务端收到请求时刻为准。";
  }
  if (cd.phase === "expired") {
    return "本手已超时，正在等待服务端让位并刷新最新轮次…";
  }
  return `60 秒内点卡即定；宽限 ${grace} ms 内仍可点选（到达截止时刻后超时让位）。`;
}

export async function renderDraft(view, ctx) {
  view.replaceChildren(loadingView("加载选人页…"));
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
  const heading = hubPageHeader({
    title: "选人页",
    subtitle: "蛇形选人 16 手 · 每手 60 秒 · 当前话事人点卡",
    rule: "4 位话事人按 1–2–3–4 / 4–3–2–1 蛇形顺序共 16 手，每手 60 秒；当前轮次话事人点候选卡即定、不可反悔。所有人可只读围观。",
    nav: hub,
  });
  const msg = messageArea();
  const statusHost = el("div");
  const teamsHost = el("div");
  const poolHost = el("div");
  const pollHost = el("div", { class: "poll-status", "aria-live": "polite" });
  view.replaceChildren(heading, msg.node, statusHost, teamsHost, poolHost, pollHost);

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
    const grace = Number(data && data.grace_ms) || 0;
    for (const node of statusHost.querySelectorAll("[data-countdown]")) {
      node.className = countdownClass(cd.phase);
      node.textContent = cd.text || "";
    }
    for (const node of statusHost.querySelectorAll("[data-countdown-hint]")) {
      node.textContent = countdownHintText(cd, grace);
      node.classList.toggle(
        "countdown-hint-warn",
        cd.phase === "grace" || cd.phase === "deadline" || cd.phase === "expired",
      );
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
    if (!data) return;
    const status = data.status;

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
      wrap.append(
        notice(text, "info"),
        el("p", { class: "actions-row" }, link("/period", "前往本期出勤 →", { class: "btn btn-primary" })),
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
      const total =
        Array.isArray(data.pick_order) && data.pick_order.length ? data.pick_order.length : 16;
      const wrap = card(null);
      const line = el(
        "div",
        { class: "status-line" },
        el("span", { class: "badge status-drafting" }, "选人中"),
        el("span", { class: "badge badge-strong" }, formatTurnProgress(data)),
        data.period_no !== null && data.period_no !== undefined
          ? el("span", { class: "badge" }, `第 ${data.period_no} 期`)
          : null,
      );
      wrap.append(line);

      const currentName = currentCaptainName(data);
      const currentIsMe =
        myId !== null &&
        data.current_captain_id !== null &&
        data.current_captain_id !== undefined &&
        Number(data.current_captain_id) === myId;
      const team = currentTeam(data);
      const currentCaptainId =
        data.current_captain_id !== null && data.current_captain_id !== undefined
          ? data.current_captain_id
          : team && team.captain_id !== undefined && team.captain_id !== null
            ? team.captain_id
            : null;
      const currentHonors = honorBadges(currentCaptainId);
      const turnLine = el("div", { class: "status-line turn-line" });
      if (data.can_pick || currentIsMe) {
        turnLine.append(
          el("span", { class: "badge badge-strong turn-mine" }, "轮到你"),
          el("strong", null, `当前轮到：${currentName || "你"}`),
          ...currentHonors,
        );
      } else {
        turnLine.append(
          el("span", null, "当前轮到："),
          el("strong", null, currentName || "—"),
          ...currentHonors,
        );
      }
      if (team) {
        turnLine.append(el("span", { class: "badge" }, teamDisplayName(team)));
      }
      wrap.append(turnLine);

      const cd = currentCountdown();
      const grace = Number(data.grace_ms) || 0;
      const countdownLine = el("div", { class: "status-line countdown-line" });
      countdownLine.append(
        el(
          "span",
          {
            class: countdownClass(cd.phase),
            "data-countdown": "1",
            role: "timer",
          },
          cd.text,
        ),
        el(
          "span",
          { class: "meta", "data-countdown-hint": "1" },
          countdownHintText(cd, grace),
        ),
      );
      wrap.append(countdownLine);

      if (data.can_pick) {
        wrap.append(notice("轮到你选人：点选下方候选卡即完成本手（点完即定，不可反悔）。", "ok"));
      } else if (currentIsMe) {
        wrap.append(notice("当前轮次是你，但选人已冻结（不可点选）。", "warning"));
      } else if (myId === null) {
        wrap.append(notice("你是游客，仅可只读围观；仅当前轮次话事人可点卡。", "info"));
      } else {
        wrap.append(notice("仅当前轮次话事人可点卡；你可只读围观，页面自动刷新。", "info"));
      }
      if (swapNoticeText) wrap.append(notice(swapNoticeText, "warning"));

      const pickedCount = (data.pool || []).filter((p) => p && p.picked).length;
      const intervalMs = draftPollIntervalMs(data, myId);
      wrap.append(
        el(
          "p",
          { class: "meta" },
          `已选 ${pickedCount}/${total} · 每 ${intervalMs ? intervalMs / 1000 : 0} 秒自动刷新 · 轮次、倒计时与超时以服务端为准。`,
        ),
      );
      statusHost.append(wrap);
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
    if (!data) return;
    const teams = sortTeams(data.teams || []);
    if (!teams.length) {
      if (data.status !== "idle") {
        teamsHost.append(card("四队面板", el("p", { class: "muted" }, "暂无队伍信息。")));
      }
      return;
    }
    const wrap = card("四队面板");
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
        if (cta) cta.textContent = "提交中…";
      } else {
        btn.classList.remove("pending");
        if (cta) cta.textContent = "点选";
      }
    }
  }

  function resetPoolBusyUI() {
    for (const btn of poolHost.querySelectorAll("button[data-pick-btn]")) {
      btn.disabled = false;
      btn.classList.remove("pending");
      const cta = btn.querySelector(".draft-pick-cta");
      if (cta) cta.textContent = "点选";
    }
  }

  function renderPool() {
    poolHost.replaceChildren();
    if (!data || data.status === "idle") return;
    const pool = sortPool(data.pool || []);
    const teams = sortTeams(data.teams || []);
    const wrap = card(`候选池（${pool.length} 位宝可梦）`);
    wrap.append(
      el(
        "p",
        { class: "meta" },
        "按冻结快照 slot 顺序展示；关系提示只作参考、不阻止点选，服务端判定为准。",
      ),
      el("p", { class: "meta honor-note" }, honorNoteText()),
    );
    if (!pool.length) {
      wrap.append(el("p", { class: "muted" }, "暂无候选池。"));
      poolHost.append(wrap);
      return;
    }
    const canPick = Boolean(data.can_pick) && data.status === "running";
    const list = el("div", { class: "draft-pool" });
    for (const entry of pool) {
      const pid = Number(entry.player_id);
      const pickable = canPick && !entry.picked;
      const hints = Array.isArray(entry.hints) ? entry.hints : [];
      const name = entry.nickname || `玩家 #${pid}`;
      const children = [];
      const head = el(
        "span",
        { class: "draft-card-head" },
        el("span", { class: "draft-card-name" }, name),
        ...honorBadges(pid),
        el("span", { class: "badge" }, `SP ${entry.sp ?? "—"}`),
        entry.slot_no !== null && entry.slot_no !== undefined
          ? el("span", { class: "badge badge-muted" }, `#${entry.slot_no}`)
          : null,
        canPick && !entry.picked
          ? el(
              "span",
              {
                class: `badge badge-strong draft-pick-cta${
                  busyPick && busyPlayerId === pid ? " pending" : ""
                }`,
              },
              busyPick && busyPlayerId === pid ? "提交中…" : "点选",
            )
          : null,
      );
      children.push(head);
      children.push(
        el("span", { class: "meta draft-card-meta" }, `位置 ${formatPositions(entry.positions)}`),
      );
      if (entry.intro) {
        children.push(el("span", { class: "intro draft-card-intro" }, entry.intro));
      }
      if (entry.picked) {
        children.push(
          el(
            "span",
            { class: "badge badge-muted draft-picked-badge" },
            pickedByLabel(entry, teams) || "已被选走",
          ),
        );
      } else if (hints.length) {
        const hintRow = el("span", { class: "draft-hints" });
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
        children.push(hintRow);
      }

      if (pickable) {
        list.append(
          el(
            "button",
            {
              type: "button",
              class: `draft-card pickable${entry.picked ? " picked" : ""}`,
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
        if (busyPick && busyPlayerId === pid) node.classList.add("pending");
        list.append(node);
      }
    }
    wrap.append(list);
    poolHost.append(wrap);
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
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", onVisibilityChange);
    }
  };
}
