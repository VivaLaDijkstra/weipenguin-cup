// 排行榜 `/standings`：公开只读页。
// 总榜 = 话事人分 + 宝可梦分；同排短筛选（全部期次 / 总分）与原地展开明细
// （两项分 + 全部称号次数，含 0 分与负分）；同分并列按后端名次。
// 每 5 秒串行轮询（后台暂停、visibilitychange 恢复、切页清理、终态停止）；
// 状态指纹变化才重绘主体，保留筛选项与已展开行；轮询错误仅在 poll-status 提示。

import { el } from "../dom.js";
import { hubNav } from "../hub-nav.js";
import { api, ApiError, errorMessage } from "../api.js";
import { createPollDeferral } from "../poll-defer.js";
import { stageNextStep } from "../next-step.js";
import {
  button,
  card,
  link,
  loadErrorNode,
  skeletonView,
  notice,
} from "../components.js";
import {
  STANDINGS_IDLE_MS,
  STANDINGS_POLL_MS,
  TRACK_OPTIONS,
  deltaClass,
  formatPoints,
  isMyRow,
  isProvisionalStandings,
  isStandingsTerminal,
  normalizePeriod,
  normalizePlayerId,
  normalizeTitles,
  normalizeTrack,
  parseStandingsQuery,
  periodOptions,
  rowHighlights,
  rowRankScore,
  standingsApiPath,
  standingsEmptyInfo,
  standingsFingerprint,
  standingsPageUrl,
  standingsStatusInfo,
  titleChipText,
} from "../standings-utils.js";

function rankTone(rank) {
  const n = Number(rank);
  if (n === 1) return "1";
  if (n === 2) return "2";
  if (n === 3) return "3";
  return "n";
}

function provisionalInlineText(data) {
  const periodNo = data ? data.provisional_period_no : null;
  const pnoText = periodNo !== null && periodNo !== undefined ? `第 ${periodNo} 期` : "当前期";
  const countRaw = Number(data ? data.provisional_events_count : 0);
  const count = Number.isFinite(countRaw) ? countRaw : 0;
  const matchIds = data && Array.isArray(data.provisional_match_ids) ? data.provisional_match_ids : [];
  return `暂定榜：含${pnoText}未结算临时增量（${matchIds.length} 场 / ${count} 条事件），正式结算后转为正式榜。`;
}

export async function renderStandings(view, ctx) {
  const initialSearch =
    typeof window !== "undefined" && window.location ? window.location.search : "";
  const initialQuery = parseStandingsQuery(initialSearch);
  let period = initialQuery.period;
  let track = initialQuery.track;
  const myId = normalizePlayerId(ctx && ctx.session ? ctx.session.player : null);

  view.replaceChildren(skeletonView("list"));
  let initial = null;
  let fallbackNotice = "";
  try {
    initial = await api.get(standingsApiPath(period, track));
  } catch (err) {
    if (err instanceof ApiError && err.status === 404 && normalizePeriod(period) !== "all") {
      fallbackNotice = `第 ${period} 期不存在或尚未创建，已切换为全部期次（赛季累计）。`;
      period = "all";
      try {
        initial = await api.get(standingsApiPath(period, track));
      } catch (err2) {
        view.replaceChildren(loadErrorNode(err2, () => ctx.reload()));
        return;
      }
    } else {
      view.replaceChildren(loadErrorNode(err, () => ctx.reload()));
      return;
    }
  }

  let data = initial;
  let lastKey = standingsFingerprint(initial);
  let pollError = "";
  let loading = false;
  let filterMissing = null;
  let filterErrorShown = false;
  let pendingNotice = fallbackNotice;
  let stopped = false;
  let timer = null;
  let inFlight = false;
  let requestSeq = 0;
  let isScrolling = false;
  let scrollEndTimer = null;
  let suppressScrollUntil = 0;
  let refreshGate = null;
  const expandedRows = new Set();

  const hub = hubNav("standings", "standings", {});
  const titleNode = el("h2", { class: "std-title" }, "赛季总榜");
  const statusInline = el("span", { class: "std-status-inline" });
  const headerRow = el(
    "div",
    { class: "std-head" },
    titleNode,
    statusInline,
  );
  const inlineNoticeHost = el("div", { class: "std-inline-notice-host" });
  const pendingHost = el("div", { class: "std-pending-host" });

  const periodSelect = el("select", { "aria-label": "期次筛选" });
  const trackSelect = el("select", { "aria-label": "排序筛选" });
  for (const option of TRACK_OPTIONS) {
    trackSelect.append(el("option", { value: option.value }, option.label));
  }
  const filterRow = el(
    "div",
    { class: "std-filters" },
    el("label", { class: "std-filter" }, periodSelect),
    el("label", { class: "std-filter" }, trackSelect),
  );

  const feedbackHost = el("div");
  const rowsHost = el("div");
  const rulesHost = el(
    "details",
    { class: "rule-fold std-rules" },
    el("summary", null, "规则说明"),
    el(
      "p",
      { class: "meta" },
      "总分 = 话事人分 + 宝可梦分（含替补与候补话事人）；默认赛季累计，可按期筛选。同分并列同名次、后续名次顺延；点选手可展开两项分与全部称号次数（含 0 分与负分）。",
    ),
  );
  const footerActions = el(
    "p",
    { class: "actions-row std-footer-links" },
    link("/honors", "荣誉与名人堂 →", { class: "btn btn-ghost btn-small" }),
    link("/grudges", "恩怨板 →", { class: "btn btn-ghost btn-small" }),
    link("/bracket", "分组与对阵 →", { class: "btn btn-ghost btn-small" }),
  );
  const footnote = el("p", { class: "footnote" });
  const pollHost = el("div", { class: "poll-status", "aria-live": "polite" });
  view.replaceChildren(
    hub,
    headerRow,
    inlineNoticeHost,
    pendingHost,
    feedbackHost,
    filterRow,
    rowsHost,
    rulesHost,
    footerActions,
    footnote,
    pollHost,
  );

  function hasProtectedState() {
    if (isScrolling) return true;
    if (
      rowsHost &&
      typeof rowsHost.querySelector === "function" &&
      rowsHost.querySelector("details[open]")
    ) {
      return true;
    }
    try {
      if (typeof window !== "undefined" && typeof window.getSelection === "function") {
        const sel = window.getSelection();
        if (
          sel &&
          !sel.isCollapsed &&
          sel.anchorNode &&
          typeof view.contains === "function" &&
          view.contains(sel.anchorNode)
        ) {
          return true;
        }
      }
    } catch (_err) {
      /* ignore selection errors */
    }
    if (typeof document !== "undefined") {
      const active = document.activeElement;
      if (
        active &&
        active !== document.body &&
        typeof view.contains === "function" &&
        view.contains(active) &&
        !(pendingHost && typeof pendingHost.contains === "function" && pendingHost.contains(active))
      ) {
        return true;
      }
    }
    return false;
  }

  function captureFocusKey() {
    if (typeof document === "undefined") return null;
    const active = document.activeElement;
    if (!active || typeof rowsHost.contains !== "function" || !rowsHost.contains(active)) {
      return null;
    }
    const row = typeof active.closest === "function" ? active.closest("li[data-player-id]") : null;
    if (!row) return null;
    return {
      playerId: row.getAttribute("data-player-id"),
      tag: active.tagName,
    };
  }

  function restoreFocusKey(key) {
    if (!key || !key.playerId || typeof document === "undefined") return;
    const rows = rowsHost.querySelectorAll("li[data-player-id]");
    for (const row of rows) {
      if (row.getAttribute("data-player-id") !== key.playerId) continue;
      const target =
        key.tag === "SUMMARY"
          ? row.querySelector("summary")
          : row.querySelector("summary, button, a");
      if (target && typeof target.focus === "function") {
        target.focus({ preventScroll: true });
      }
      return;
    }
  }

  function restoreScroll(savedY) {
    if (savedY === null || typeof window === "undefined" || typeof window.scrollTo !== "function") {
      return;
    }
    suppressScrollUntil = Date.now() + 150;
    window.scrollTo(0, savedY);
  }

  function applyFreshData(fresh) {
    const savedY =
      typeof window !== "undefined" && typeof window.scrollY === "number" ? window.scrollY : null;
    const focusKey = captureFocusKey();
    data = fresh;
    lastKey = standingsFingerprint(fresh);
    renderHeader();
    syncControls();
    if (filterErrorShown) {
      filterErrorShown = false;
      feedbackHost.replaceChildren();
    }
    renderRows();
    updatePollNote();
    updatePollError();
    restoreFocusKey(focusKey);
    restoreScroll(savedY);
  }

  function renderPendingHint() {
    pendingHost.replaceChildren();
    if (!refreshGate || !refreshGate.hasPending()) return;
    pendingHost.append(
      el(
        "div",
        { class: "std-pending-notice" },
        el(
          "span",
          null,
          `榜单有更新；已保留当前筛选、展开与滚动位置，操作结束约 ${Math.round(STANDINGS_IDLE_MS / 1000)} 秒后自动刷新。`,
        ),
        button("立即刷新", {
          class: "btn btn-small btn-primary",
          onclick: () => refreshGate.applyNow(),
        }),
      ),
    );
  }

  function clearPendingRefresh() {
    const hadPending = Boolean(refreshGate && refreshGate.hasPending());
    if (refreshGate) refreshGate.clearPending();
    pendingHost.replaceChildren();
    if (hadPending && data) lastKey = standingsFingerprint(data);
    if (hadPending) updatePollNote();
  }

  function handleInteraction() {
    if (refreshGate) refreshGate.touch();
  }

  function handleScroll() {
    if (Date.now() < suppressScrollUntil) return;
    isScrolling = true;
    if (refreshGate) refreshGate.touch();
    if (scrollEndTimer !== null) clearTimeout(scrollEndTimer);
    scrollEndTimer = setTimeout(() => {
      isScrolling = false;
      scrollEndTimer = null;
    }, 350);
  }

  refreshGate = createPollDeferral({
    idleMs: STANDINGS_IDLE_MS,
    isBusy: () => loading,
    hasProtectedState,
    onPending: () => {
      renderPendingHint();
      updatePollNote();
      updatePollError();
    },
    onApply: (fresh) => applyFreshData(fresh),
  });

  const interactionEvents = ["pointerdown", "keydown", "input", "change", "focusin"];
  for (const eventName of interactionEvents) {
    view.addEventListener(eventName, handleInteraction, true);
  }
  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    window.addEventListener("scroll", handleScroll, { passive: true });
  }

  function syncControls() {
    const options = periodOptions(data, period);
    const values = options.map((option) => option.value);
    const existing = Array.from(periodSelect.options).map((option) => option.value);
    if (existing.join("|") !== values.join("|")) {
      periodSelect.replaceChildren(
        ...options.map((option) => el("option", { value: option.value }, option.label)),
      );
    }
    const current = String(period);
    periodSelect.value = values.includes(current) ? current : "all";
    trackSelect.value = normalizeTrack(track);
    periodSelect.disabled = loading;
    trackSelect.disabled = loading;
  }

  function updateUrl() {
    if (
      typeof window === "undefined" ||
      !window.history ||
      typeof window.history.replaceState !== "function"
    ) {
      return;
    }
    try {
      window.history.replaceState({}, "", standingsPageUrl(period, track));
    } catch (_err) {
      /* ignore */
    }
  }

  function updatePollNote() {
    if (refreshGate && refreshGate.hasPending()) {
      footnote.textContent = `本页只读 · 榜单有更新；已保留当前操作，操作结束约 ${Math.round(STANDINGS_IDLE_MS / 1000)} 秒后自动刷新，或点「立即刷新」。`;
      return;
    }
    footnote.textContent = isStandingsTerminal(data)
      ? "本页只读；赛季已结束，不再自动刷新。"
      : `本页只读 · 每 ${Math.round(STANDINGS_POLL_MS / 1000)} 秒自动刷新（后台暂停）。`;
  }

  function updatePollError() {
    pollHost.textContent = pollError
      ? `状态刷新中…（网络异常，将自动重试：${pollError}）`
      : "";
  }

  function renderHeader() {
    const rows = data && Array.isArray(data.rows) ? data.rows : [];
    titleNode.textContent =
      normalizePeriod(period) === "all" ? "赛季总榜" : `第 ${normalizePeriod(period)} 期榜单`;
    if (data && data.season) {
      const status = standingsStatusInfo(data);
      statusInline.textContent = `${status.label} · ${rows.length} 人`;
      statusInline.className = `std-status-inline is-${status.kind}`;
    } else {
      statusInline.textContent = "";
      statusInline.className = "std-status-inline";
    }
    inlineNoticeHost.replaceChildren();
    if (filterMissing !== null) return;
    let line = "";
    if (data && data.season && data.season.status === "ended_early") {
      line = "赛季提前结束：仅展示已结算期次的正式记录。";
    } else if (isProvisionalStandings(data)) {
      line = provisionalInlineText(data);
    }
    if (line) inlineNoticeHost.append(el("p", { class: "std-inline-notice" }, line));
  }

  function renderDetail(row, trackView) {
    const detail = el("div", { class: "std-detail" });
    const tracks = el("div", { class: "std-detail-tracks" });
    tracks.append(
      el(
        "span",
        { class: `std-track-pill${trackView === "captain" ? " is-active" : ""}` },
        `话事人分 ${formatPoints(row.track_captain)}`,
      ),
      el(
        "span",
        { class: `std-track-pill${trackView === "pokemon" ? " is-active" : ""}` },
        `宝可梦分 ${formatPoints(row.track_pokemon)}`,
      ),
    );
    detail.append(tracks);
    const titles = normalizeTitles(row.titles);
    if (titles.length) {
      const titleRow = el("div", { class: "std-detail-titles" });
      for (const item of titles) {
        const label = titleChipText(item);
        titleRow.append(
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
      detail.append(titleRow);
    } else {
      detail.append(el("p", { class: "meta" }, "暂无称号记录"));
    }
    return detail;
  }

  function renderRow(row, dataValue, myIdValue) {
    const trackView = normalizeTrack(dataValue.track);
    const mine = isMyRow(row, myIdValue);
    const pid = row.player_id !== null && row.player_id !== undefined ? String(row.player_id) : "";
    const details = el("details", { class: "std-row-details" });
    if (pid && expandedRows.has(pid)) details.open = true;
    details.addEventListener("toggle", () => {
      if (!pid) return;
      if (details.open) expandedRows.add(pid);
      else expandedRows.delete(pid);
    });
    const highlights = rowHighlights(row, 2);
    const who = el("span", { class: "std-who" });
    const nameLine = el("span", { class: "std-name-line" });
    nameLine.append(
      el("strong", { class: "std-name" }, row.nickname || `玩家 #${row.player_id}`),
    );
    if (mine) nameLine.append(el("span", { class: "badge badge-mine" }, "我"));
    who.append(nameLine);
    if (highlights.length) {
      who.append(el("span", { class: "std-sub" }, highlights.join(" · ")));
    }
    const summary = el(
      "summary",
      { class: "std-row-summary" },
      el(
        "span",
        { class: `std-rank rank-${rankTone(row.rank)}`, "aria-label": `第 ${row.rank} 名` },
        String(row.rank ?? "—"),
      ),
      who,
      el("strong", { class: "std-score" }, formatPoints(rowRankScore(row))),
      el("span", { class: "std-chev", "aria-hidden": "true" }, "›"),
    );
    details.append(summary, renderDetail(row, trackView));
    return el(
      "li",
      {
        class: `std-row${mine ? " is-mine" : ""}`,
        "data-player-id": pid,
        "data-rank": row.rank !== null && row.rank !== undefined ? String(row.rank) : "",
      },
      details,
    );
  }

  function renderRows() {
    rowsHost.replaceChildren();
    if (filterMissing !== null) {
      const wrap = card(`第 ${filterMissing} 期`);
      wrap.append(
        notice(
          `第 ${filterMissing} 期尚不存在或尚未创建；请选择其他期次，或查看全部期次（赛季累计）。`,
          "warning",
        ),
      );
      wrap.append(
        el(
          "p",
          { class: "actions-row" },
          button("查看全部期次", {
            class: "btn-primary",
            onclick: () => applyFilters("all", track),
          }),
        ),
      );
      rowsHost.append(wrap);
      return;
    }

    const info = standingsEmptyInfo(data);
    if (info.empty) {
      const wrap = card(info.title);
      wrap.append(notice(info.text, "info"));
      const step = stageNextStep(data && data.season ? data.season : null, {
        isPlayer: myId !== null,
      });
      const actions = el(
        "p",
        { class: "actions-row" },
        link(step.href, step.label, { class: "btn btn-primary" }),
      );
      if (normalizePeriod(period) !== "all") {
        actions.append(
          button("查看全部期次", {
            class: "btn-ghost",
            onclick: () => applyFilters("all", track),
          }),
        );
      }
      if (normalizeTrack(track)) {
        actions.append(
          button("查看总分", {
            class: "btn-ghost",
            onclick: () => applyFilters(period, ""),
          }),
        );
      }
      wrap.append(actions);
      rowsHost.append(wrap);
      return;
    }

    const rows = Array.isArray(data.rows) ? data.rows : [];
    const table = el("div", { class: "std-table" });
    table.append(
      el(
        "div",
        { class: "std-columns", "aria-hidden": "true" },
        el("span", null, "名次"),
        el("span", null, "选手"),
        el("span", null, "积分"),
        el("span", null, ""),
      ),
    );
    const list = el("ol", { class: "std-list" });
    for (const row of rows) {
      if (row && typeof row === "object") list.append(renderRow(row, data, myId));
    }
    table.append(list);
    rowsHost.append(table);
  }

  function paint() {
    renderHeader();
    syncControls();
    feedbackHost.replaceChildren();
    filterErrorShown = false;
    if (pendingNotice) {
      feedbackHost.append(notice(pendingNotice, "info"));
      pendingNotice = "";
    }
    renderRows();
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
    if (inFlight || loading) return;
    if (isStandingsTerminal(data)) return;
    timer = setTimeout(() => {
      timer = null;
      pollOnce();
    }, STANDINGS_POLL_MS);
  }

  async function applyFilters(nextPeriod, nextTrack) {
    if (stopped) return;
    const wantPeriod = normalizePeriod(nextPeriod);
    const wantTrack = normalizeTrack(nextTrack);
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    clearPendingRefresh();
    const seq = ++requestSeq;
    loading = true;
    pollError = "";
    filterMissing = null;
    syncControls();
    inFlight = true;
    try {
      const fresh = await api.get(standingsApiPath(wantPeriod, wantTrack));
      if (stopped || seq !== requestSeq) return;
      period = wantPeriod;
      track = wantTrack;
      data = fresh;
      lastKey = standingsFingerprint(fresh);
      loading = false;
      pollError = "";
      filterMissing = null;
      filterErrorShown = false;
      updateUrl();
      paint();
    } catch (err) {
      if (stopped || seq !== requestSeq) return;
      loading = false;
      if (err instanceof ApiError && err.status === 404 && wantPeriod !== "all") {
        period = wantPeriod;
        track = wantTrack;
        filterMissing = wantPeriod;
        pollError = "";
        updateUrl();
        paint();
      } else {
        syncControls();
        filterErrorShown = true;
        feedbackHost.replaceChildren(
          notice(`加载失败：${errorMessage(err)}`, "error"),
          button("重试", {
            class: "btn-primary",
            onclick: () => applyFilters(period, track),
          }),
        );
      }
    } finally {
      if (!stopped && seq === requestSeq) {
        inFlight = false;
        syncControls();
        schedule();
      }
    }
  }

  async function pollOnce() {
    if (stopped || inFlight) return;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    const seq = ++requestSeq;
    inFlight = true;
    try {
      const fresh = await api.get(standingsApiPath(period, track));
      if (stopped || seq !== requestSeq) return;
      pollError = "";
      const wasMissing = filterMissing !== null;
      filterMissing = null;
      if (filterErrorShown) {
        filterErrorShown = false;
        feedbackHost.replaceChildren();
      }
      const key = standingsFingerprint(fresh);
      if (wasMissing || key !== lastKey) {
        lastKey = key;
        refreshGate.offer(fresh);
      } else {
        updatePollError();
        updatePollNote();
      }
    } catch (err) {
      if (stopped || seq !== requestSeq) return;
      if (err instanceof ApiError && err.status === 404 && normalizePeriod(period) !== "all") {
        pollError = "";
        if (filterMissing === null) {
          clearPendingRefresh();
          filterMissing = normalizePeriod(period);
          paint();
        } else {
          updatePollError();
        }
      } else {
        pollError = errorMessage(err);
        updatePollError();
      }
    } finally {
      if (!stopped && seq === requestSeq) {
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
    if (isStandingsTerminal(data)) return;
    if (inFlight || loading) return;
    pollOnce();
  }

  periodSelect.addEventListener("change", () => {
    const raw = periodSelect.value;
    applyFilters(raw === "all" ? "all" : raw, track);
  });
  trackSelect.addEventListener("change", () => {
    applyFilters(period, trackSelect.value);
  });
  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", onVisibilityChange);
  }
  updateUrl();
  paint();
  schedule();

  return () => {
    stopped = true;
    requestSeq += 1;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    if (scrollEndTimer !== null) {
      clearTimeout(scrollEndTimer);
      scrollEndTimer = null;
    }
    if (refreshGate) {
      refreshGate.dispose();
      refreshGate = null;
    }
    for (const eventName of interactionEvents) {
      view.removeEventListener(eventName, handleInteraction, true);
    }
    if (typeof window !== "undefined" && typeof window.removeEventListener === "function") {
      window.removeEventListener("scroll", handleScroll, { passive: true });
    }
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", onVisibilityChange);
    }
  };
}
