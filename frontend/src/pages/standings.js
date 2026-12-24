// 排行榜 `/standings`：公开只读页。
// 总榜 = 话事人 track + 宝可梦 track，支持按期筛选（赛季累计 / 单期）与
// track 子榜（总榜 / 话事人 / 宝可梦）；暂定榜与正式榜状态提示、称号明细
// （含 0 分称号与负分）、同分并列按后端名次。
// 每 5 秒串行轮询（后台暂停、visibilitychange 恢复、切页清理、终态停止）；
// 状态指纹变化才重绘主体，保留当前筛选状态；轮询错误仅在 poll-status 提示。

import { el } from "../dom.js";
import { hubPageHeader, hubNav, standingsHubStatuses, updateHubNav } from "../hub-nav.js";
import { api, ApiError, errorMessage } from "../api.js";
import {
  button,
  card,
  link,
  loadErrorNode,
  loadingView,
  notice,
  pageHeading,
} from "../components.js";
import {
  STANDINGS_POLL_MS,
  TRACK_OPTIONS,
  deltaClass,
  formatPoints,
  isMyRow,
  isStandingsTerminal,
  normalizeHonors,
  normalizePeriod,
  normalizePlayerId,
  normalizeTitles,
  normalizeTrack,
  parseStandingsQuery,
  periodFilterLabel,
  periodOptions,
  rowRankScore,
  standingsApiPath,
  standingsEmptyInfo,
  standingsFingerprint,
  standingsMetaLines,
  standingsPageUrl,
  standingsStatusInfo,
  standingsTrackNote,
  titleChipText,
  trackLabel,
} from "../standings-utils.js";

export async function renderStandings(view, ctx) {
  const initialSearch =
    typeof window !== "undefined" && window.location ? window.location.search : "";
  const initialQuery = parseStandingsQuery(initialSearch);
  let period = initialQuery.period;
  let track = initialQuery.track;
  const myId = normalizePlayerId(ctx && ctx.session ? ctx.session.player : null);

  view.replaceChildren(loadingView("加载排行榜…"));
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

  const hub = hubNav(
    "standings",
    "standings",
    standingsHubStatuses(data && data.season ? data.season.status : null, data),
  );
  const heading = hubPageHeader({
    title: "排行榜",
    subtitle: "话事人 track + 宝可梦 track · 同分并列 · 可按期查看",
    nav: hub,
  });

  const periodSelect = el("select", { "aria-label": "期次筛选" });
  const trackSelect = el("select", { "aria-label": "track 筛选" });
  for (const option of TRACK_OPTIONS) {
    trackSelect.append(el("option", { value: option.value }, option.label));
  }
  const controlsCard = card(
    null,
    el(
      "div",
      { class: "filter-bar" },
      el(
        "label",
        { class: "filter-group" },
        el("span", { class: "field-label" }, "期次"),
        periodSelect,
      ),
      el(
        "label",
        { class: "filter-group" },
        el("span", { class: "field-label" }, "视角（track）"),
        trackSelect,
      ),
    ),
    el(
      "details",
      { class: "rule-fold standings-rule-fold" },
      el("summary", null, "查看规则与说明"),
      el(
        "p",
        { class: "meta" },
        "总榜 = 话事人 track + 宝可梦 track（含替补与候补话事人）；默认赛季累计，可按期筛选。称号明细含 0 分称号，负分照实显示，同分并列同名次。",
      ),
    ),
  );

  const feedbackHost = el("div");
  const summaryHost = el("div");
  const rowsHost = el("div");
  const footerActions = el(
    "p",
    { class: "actions-row" },
    link("/honors", "查看荣誉与名人堂 →", { class: "btn btn-ghost" }),
    link("/grudges", "查看恩怨板 →", { class: "btn btn-ghost" }),
    link("/bracket", "查看分组与对阵 →", { class: "btn btn-ghost" }),
  );
  const footnote = el("p", { class: "footnote" });
  const pollHost = el("div", { class: "poll-status", "aria-live": "polite" });
  view.replaceChildren(
    heading,
    controlsCard,
    feedbackHost,
    summaryHost,
    rowsHost,
    footerActions,
    footnote,
    pollHost,
  );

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
    footnote.textContent = isStandingsTerminal(data)
      ? "本页只读；赛季已结束，不再自动刷新。"
      : `本页只读 · 每 ${Math.round(STANDINGS_POLL_MS / 1000)} 秒自动刷新（后台暂停）。`;
  }

  function updatePollError() {
    pollHost.textContent = pollError
      ? `状态刷新中…（网络异常，将自动重试：${pollError}）`
      : "";
  }

  function renderSummary() {
    summaryHost.replaceChildren();
    if (filterMissing !== null) return;
    if (!data || !data.season) return;
    const status = standingsStatusInfo(data);
    const wrap = card("榜单状态");
    const periodName = periodFilterLabel(
      data.period_filter !== undefined ? data.period_filter : data.scope,
    );
    wrap.append(
      el(
        "div",
        { class: "status-line" },
        el("span", { class: status.className }, status.label),
        el(
          "span",
          { class: "badge" },
          `${periodName} · ${trackLabel(data.track)}`,
        ),
      ),
    );
    wrap.append(notice(status.notice, status.kind === "provisional" ? "warning" : "info"));
    for (const line of standingsMetaLines(data)) {
      wrap.append(el("p", { class: "meta" }, line));
    }
    summaryHost.append(wrap);
  }

  function renderRow(row, data, myIdValue) {
    const mine = isMyRow(row, myIdValue);
    const trackView = normalizeTrack(data.track);
    const node = el("li", {
      class: `standings-row${mine ? " is-mine" : ""}`,
      "data-player-id": row.player_id !== null && row.player_id !== undefined ? String(row.player_id) : "",
      "data-rank": row.rank !== null && row.rank !== undefined ? String(row.rank) : "",
    });
    const rankCell = el(
      "div",
      { class: "standings-rank", "aria-label": `第 ${row.rank} 名` },
      `#${row.rank}`,
    );
    const main = el("div", { class: "standings-main" });

    const nameLine = el("div", { class: "standings-name-line" });
    nameLine.append(
      el(
        "strong",
        { class: "standings-name" },
        row.nickname || `玩家 #${row.player_id}`,
      ),
    );
    if (mine) nameLine.append(el("span", { class: "badge badge-mine" }, "我"));
    for (const honor of normalizeHonors(row.honors)) {
      nameLine.append(
        el("span", { class: "badge honor-chip", "data-honor": honor, title: `流动荣誉：${honor}` }, honor),
      );
    }
    main.append(nameLine);

    const scores = el("div", { class: "standings-scores" });
    scores.append(
      el("span", { class: "badge badge-strong standings-total" }, `总分 ${formatPoints(row.total)}`),
    );
    const capActive = trackView === "captain";
    const pokeActive = trackView === "pokemon";
    scores.append(
      el(
        "span",
        { class: `standings-track-text${capActive ? " track-active" : ""}` },
        `话事人 ${formatPoints(row.track_captain)}`,
      ),
    );
    scores.append(
      el(
        "span",
        { class: `standings-track-text${pokeActive ? " track-active" : ""}` },
        `宝可梦 ${formatPoints(row.track_pokemon)}`,
      ),
    );
    if (trackView) {
      scores.append(
        el(
          "span",
          { class: "meta standings-rank-score" },
          `排名分 ${formatPoints(rowRankScore(row))}`,
        ),
      );
    }
    main.append(scores);

    const titles = normalizeTitles(row.titles);
    if (titles.length) {
      const titleRow = el("div", { class: "standings-titles" });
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
      main.append(titleRow);
    } else {
      main.append(el("p", { class: "meta" }, "暂无称号记录"));
    }

    node.append(rankCell, main);
    return node;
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
      if (data && data.season) {
        const actions = el("p", { class: "actions-row" });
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
            button("查看总榜", {
              class: "btn-ghost",
              onclick: () => applyFilters(period, ""),
            }),
          );
        }
        if (actions.childNodes.length) wrap.append(actions);
      }
      rowsHost.append(wrap);
      return;
    }

    const rows = Array.isArray(data.rows) ? data.rows : [];
    const wrap = card(`上榜选手（${rows.length} 人）`);
    wrap.append(el("p", { class: "meta" }, standingsTrackNote(data.track)));
    const list = el("ol", { class: "standings-list" });
    for (const row of rows) {
      if (row && typeof row === "object") list.append(renderRow(row, data, myId));
    }
    wrap.append(list);
    rowsHost.append(wrap);
  }

  function paint() {
    updateHubNav(hub, standingsHubStatuses(data && data.season ? data.season.status : null, data));
    syncControls();
    feedbackHost.replaceChildren();
    filterErrorShown = false;
    if (pendingNotice) {
      feedbackHost.append(notice(pendingNotice, "info"));
      pendingNotice = "";
    }
    renderSummary();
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
        data = fresh;
        paint();
      } else {
        updatePollError();
        updatePollNote();
      }
    } catch (err) {
      if (stopped || seq !== requestSeq) return;
      if (err instanceof ApiError && err.status === 404 && normalizePeriod(period) !== "all") {
        pollError = "";
        if (filterMissing === null) {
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
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", onVisibilityChange);
    }
  };
}
