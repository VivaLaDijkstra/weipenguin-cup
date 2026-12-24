// 荣誉与名人堂 `/honors`：公开只读页。
// 流动荣誉（领头鹅 / 话事之王 / 最强宝可梦 / 卫冕冠军 / 当期 MVP / 复仇者）、
// 期次筛选与各期历史记录、赛季名人堂（未结束待生成 / 提前结束大奖空缺 /
// 正常完赛展示六项）；并列共享与跳位说明、空榜显示「暂无」、负分照实。
// 每 5 秒串行轮询（后台暂停、visibilitychange 恢复、切页清理、终态停止）；
// 状态指纹变化才重绘主体，保留当前筛选状态；轮询错误仅在 poll-status 提示。
// 本页只读，不提供任何写操作。

import { el } from "../dom.js";
import { honorsHubStatuses, hubPageHeader, hubNav, updateHubNav } from "../hub-nav.js";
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
import { formatDateTimeOr, seasonStatusLabel } from "../format.js";
import { normalizePlayerId } from "../standings-utils.js";
import {
  buildPosterViewModel,
  createShareModal,
  posterTargetForHonors,
  renderSharePages,
} from "../share-image.js";
import {
  HALL_OF_FAME_DEFS,
  HONOR_DEFS,
  HONORS_POLL_MS,
  hallOfFameState,
  historyRecordSummary,
  honorRankNote,
  honorRankingLines,
  honorsApiPath,
  honorsEmptyInfo,
  honorsFingerprint,
  honorsMetaLines,
  honorsNoticeInfo,
  honorsPageUrl,
  honorsPeriodLabel,
  honorsPeriodOptions,
  honorValueText,
  isHonorsTerminal,
  normalizeHallEntry,
  normalizeHonorEntry,
  normalizePeriod,
  parseHonorsQuery,
  sortHallEntries,
} from "../honors-utils.js";

function displayName(player) {
  if (!player || typeof player !== "object") return "未知玩家";
  const nick = typeof player.nickname === "string" ? player.nickname.trim() : "";
  if (nick) return nick;
  if (player.player_id !== null && player.player_id !== undefined) {
    return `玩家 #${player.player_id}`;
  }
  return "未知玩家";
}

function isMyPlayer(player, myId) {
  if (myId === null || myId === undefined || !player) return false;
  if (player.player_id === null || player.player_id === undefined) return false;
  return Number(player.player_id) === Number(myId);
}

function playerNode(player, myId) {
  const wrap = el("span", { class: "honor-player" });
  wrap.append(el("span", { class: "honor-player-name" }, displayName(player)));
  if (isMyPlayer(player, myId)) {
    wrap.append(el("span", { class: "badge badge-mine" }, "我"));
  }
  return wrap;
}

export async function renderHonors(view, ctx) {
  const initialSearch =
    typeof window !== "undefined" && window.location ? window.location.search : "";
  let period = parseHonorsQuery(initialSearch).period;
  const myId = normalizePlayerId(ctx && ctx.session ? ctx.session.player : null);

  view.replaceChildren(loadingView("加载荣誉与名人堂…"));
  let initial = null;
  let fallbackNotice = "";
  try {
    initial = await api.get(honorsApiPath(period));
  } catch (err) {
    if (err instanceof ApiError && err.status === 404 && normalizePeriod(period) !== "all") {
      fallbackNotice = `第 ${period} 期不存在或尚未创建，已切换为当前（最新已结算期次）。`;
      period = "all";
      try {
        initial = await api.get(honorsApiPath(period));
      } catch (err2) {
        view.replaceChildren(loadErrorNode(err2, () => ctx.reload()));
        return;
      }
    } else {
      view.replaceChildren(loadErrorNode(err, () => ctx.reload()));
      return;
    }
  }

  let grudgesSummary = null;
  try {
    grudgesSummary = await api.get("/api/grudges");
  } catch (_err) {
    grudgesSummary = null;
  }
  let data = initial;
  let lastKey = honorsFingerprint(initial);
  let pollError = "";
  let loading = false;
  let filterMissing = null;
  let filterErrorShown = false;
  let pendingNotice = fallbackNotice;
  let stopped = false;
  let timer = null;
  let inFlight = false;
  let requestSeq = 0;
  let posterBusy = false;
  let posterModal = null;
  let posterSeq = 0;
  let posterTarget = { available: false, period: null, label: "", reason: "加载中…" };

  const hub = hubNav("honors", "honors", honorsHubStatuses(initial, grudgesSummary));
  const heading = hubPageHeader({
    title: "荣誉与名人堂",
    subtitle: "流动荣誉 · 各期记录 · 赛季名人堂",
    rule: "流动荣誉每期正式结算后更新并保留各期记录，第一期开始时为空；积分相同共享名次、后续跳位（如 1、1、3）；空榜空缺，允许负分登顶；次数类纪录至少发生一次才颁发。正常完赛后生成赛季名人堂；提前结束时保留已确认各期记录，赛季大奖空缺。",
    nav: hub,
  });

  const periodSelect = el("select", { "aria-label": "期次筛选" });
  const posterBtn = button("生成当期海报", {
    class: "btn-primary",
    disabled: true,
    onclick: () => generatePoster(),
  });
  const posterHint = el("p", { class: "meta share-post-hint" }, "加载中…");
  const posterMsg = el("div");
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
    ),
    el("div", { class: "share-actions" }, posterBtn, posterHint),
    posterMsg,
  );

  const feedbackHost = el("div");
  const summaryHost = el("div");
  const honorsHost = el("div");
  const historyHost = el("div");
  const hallHost = el("div");
  const linksHost = el("div");
  const footnote = el("p", { class: "footnote" });
  const pollHost = el("div", { class: "poll-status", "aria-live": "polite" });

  linksHost.append(
    el(
      "p",
      { class: "actions-row" },
      link("/standings", "查看排行榜 →", { class: "btn btn-ghost" }),
      link("/bracket", "查看分组与对阵 →", { class: "btn btn-ghost" }),
    ),
  );

  view.replaceChildren(
    heading,
    controlsCard,
    feedbackHost,
    summaryHost,
    honorsHost,
    historyHost,
    hallHost,
    linksHost,
    footnote,
    pollHost,
  );

  function syncControls() {
    const season = data && data.season ? data.season : null;
    const options = honorsPeriodOptions(data, period);
    const values = options.map((option) => option.value);
    const existing = Array.from(periodSelect.options).map((option) => option.value);
    if (existing.join("|") !== values.join("|")) {
      periodSelect.replaceChildren(
        ...options.map((option) => el("option", { value: option.value }, option.label)),
      );
    }
    const current = String(period);
    periodSelect.value = values.includes(current) ? current : "all";
    periodSelect.disabled = loading || !season;
    updatePosterButton();
  }

  // ---------- 分享海报（FR-13.5） ----------
  function updatePosterButton() {
    if (filterMissing !== null) {
      posterTarget = {
        available: false,
        period: null,
        label: "",
        reason: `第 ${filterMissing} 期不存在或尚未创建，暂不能生成海报。`,
      };
    } else if (loading || !data) {
      posterTarget = { available: false, period: null, label: "", reason: "加载中…" };
    } else {
      posterTarget = posterTargetForHonors(data, period);
    }
    posterBtn.disabled = !posterTarget.available || posterBusy || loading;
    posterBtn.textContent = posterBusy ? "生成中…" : "生成当期海报";
    if (posterTarget.available) {
      posterHint.textContent = `将生成${posterTarget.label}正式海报并弹出预览；长按图片即可保存。`;
    } else {
      posterHint.textContent = posterTarget.reason || "暂无可生成海报的已结算期次。";
    }
  }

  function ensurePosterModal() {
    if (!posterModal) {
      posterModal = createShareModal({
        title: "当期海报",
        onRegenerate: () => {
          generatePoster();
        },
        onClose: () => {
          posterModal = null;
          updatePosterButton();
        },
      });
    }
    return posterModal;
  }

  async function generatePoster() {
    if (stopped || posterBusy) return;
    updatePosterButton();
    const target = posterTarget;
    if (!target || !target.available || target.period === null || target.period === undefined) {
      posterMsg.replaceChildren(
        notice(target && target.reason ? target.reason : "暂无可生成海报的已结算期次。", "info"),
      );
      return;
    }
    posterBusy = true;
    posterMsg.replaceChildren();
    updatePosterButton();
    const modal = ensurePosterModal();
    modal.open({ subtitle: target.label || `第 ${target.period} 期` });
    modal.setLoading("正在生成当期海报…");
    const seq = ++posterSeq;
    try {
      const payload = await api.get(`/api/share/poster?period=${target.period}`);
      if (stopped || seq !== posterSeq) return;
      if (!payload || payload.available === false) {
        const detail =
          payload && typeof payload.detail === "string" && payload.detail
            ? payload.detail
            : "该期次暂无可生成的正式海报";
        throw new Error(detail);
      }
      const model = buildPosterViewModel(payload, { now: new Date() });
      const images = renderSharePages(model);
      if (stopped || seq !== posterSeq) return;
      modal.setImages(images, { subtitle: `${model.meta.subtitle} · ${model.meta.statusLabel}` });
    } catch (err) {
      if (stopped || seq !== posterSeq) return;
      const text = errorMessage(err) || "图片生成失败，请重试";
      modal.setError(text);
      posterMsg.replaceChildren(
        el(
          "div",
          { class: "share-msg" },
          notice(`海报生成失败：${text}`, "error"),
          button("重试", { class: "btn-small", onclick: () => generatePoster() }),
        ),
      );
    } finally {
      posterBusy = false;
      updatePosterButton();
    }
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
      window.history.replaceState({}, "", honorsPageUrl(period));
    } catch (_err) {
      /* ignore */
    }
  }

  function updatePollNote() {
    footnote.textContent = isHonorsTerminal(data)
      ? "本页只读；赛季已结束，不再自动刷新。"
      : `本页只读 · 每 ${Math.round(HONORS_POLL_MS / 1000)} 秒自动刷新（后台暂停）。`;
  }

  function updatePollError() {
    pollHost.textContent = pollError
      ? `状态刷新中…（网络异常，将自动重试：${pollError}）`
      : "";
  }

  // ---------- 赛季与统计摘要 ----------
  function renderSummary() {
    summaryHost.replaceChildren();
    if (!data || !data.season) return;
    const season = data.season;
    const wrap = card("荣誉状态");
    wrap.classList.add("season-accent-card");
    const line = el("div", { class: "status-line" });
    line.append(
      el(
        "span",
        { class: `badge status-${season.status || "none"}` },
        seasonStatusLabel(season.status),
      ),
      el("span", { class: "badge badge-strong" }, `已结算 ${Number(data.settled_periods || 0)} 期`),
      el(
        "span",
        { class: "badge" },
        `期次：${honorsPeriodLabel(
          data.period_filter !== undefined ? data.period_filter : data.scope,
        )}`,
      ),
    );
    wrap.append(line);
    for (const metaLine of honorsMetaLines(data)) {
      wrap.append(el("p", { class: "meta" }, metaLine));
    }
    summaryHost.append(wrap);
  }

  // ---------- 单个荣誉卡片 ----------
  function renderHonorCard(rawEntry, { hall = false } = {}) {
    const entry = hall ? normalizeHallEntry(rawEntry) : normalizeHonorEntry(rawEntry);
    if (!entry) return null;
    const node = el("article", {
      class: `honor-card${entry.vacant ? " is-vacant" : ""}${entry.tied ? " is-tied" : ""}`,
      "data-honor-code": entry.code,
    });
    const head = el("div", { class: "honor-head" });
    head.append(el("strong", { class: "honor-name" }, entry.name));
    if (entry.scopeLabel) {
      head.append(el("span", { class: "badge badge-muted" }, entry.scopeLabel));
    }
    if (!hall && entry.period_no !== null && entry.period_no !== undefined) {
      head.append(el("span", { class: "badge" }, `第 ${entry.period_no} 期`));
    }
    node.append(head);
    if (entry.description) {
      node.append(el("p", { class: "meta honor-desc" }, entry.description));
    }

    if (entry.vacant) {
      node.append(el("p", { class: "honor-vacant" }, "暂无"));
      if (entry.note) node.append(el("p", { class: "meta" }, entry.note));
      return node;
    }

    const winners = el("div", { class: "honor-winners" });
    if (entry.isPair) {
      const groups = entry.pairs.length
        ? entry.pairs
        : entry.players.map((player) => ({
            players: [player],
            value: player.value,
            value_label: player.value_label,
          }));
      for (const group of groups) {
        const line = el("div", { class: "honor-winner is-pair" });
        const members = Array.isArray(group.players) ? group.players : [];
        members.forEach((member, index) => {
          if (index > 0) line.append(el("span", { class: "honor-pair-sep" }, " 与 "));
          line.append(playerNode(member, myId));
        });
        const label = group.value_label || honorValueText(entry.code, group.value);
        if (label) line.append(el("span", { class: "badge badge-strong honor-value" }, label));
        winners.append(line);
      }
    } else {
      for (const player of entry.players) {
        const line = el("div", { class: "honor-winner" });
        line.append(playerNode(player, myId));
        const label = player.value_label || honorValueText(entry.code, player.value);
        if (label) line.append(el("span", { class: "badge badge-strong honor-value" }, label));
        winners.append(line);
      }
      if (entry.code === "talent_scout") {
        for (const player of entry.players) {
          if (Array.isArray(player.pokemon) && player.pokemon.length) {
            const names = player.pokemon.map(displayName).filter(Boolean).join("、");
            winners.append(
              el(
                "p",
                { class: "meta honor-scout-pokemon" },
                `${displayName(player)} 带出的宝可梦：${names}`,
              ),
            );
          }
        }
      }
    }
    node.append(winners);

    const rankNote = honorRankNote(entry);
    if (rankNote) {
      node.append(
        el(
          "p",
          { class: `honor-rank-note${entry.tied ? " is-tied" : ""}` },
          rankNote,
        ),
      );
    }

    const rankingLines = honorRankingLines(entry);
    const winnerCount = entry.isPair ? entry.pairs.length : entry.players.length;
    if (rankingLines.length > 1 && entry.ranking.length > winnerCount) {
      const details = el("details", { class: "honor-ranking" });
      details.append(
        el(
          "summary",
          null,
          `查看完整排名（${rankingLines.length}${entry.isPair ? " 组" : " 人"}）`,
        ),
      );
      const list = el("ul", { class: "honor-ranking-list" });
      for (const line of rankingLines) list.append(el("li", null, line));
      details.append(list);
      node.append(details);
    }
    return node;
  }

  // ---------- 流动荣誉 ----------
  function renderFlowingHonors() {
    honorsHost.replaceChildren();
    const emptyInfo = honorsEmptyInfo(data);
    if (emptyInfo.empty) {
      const wrap = card(emptyInfo.title);
      wrap.append(notice(emptyInfo.text, "info"));
      honorsHost.append(wrap);
      return;
    }
    const noticeInfo = honorsNoticeInfo(data);
    if (noticeInfo) feedbackHost.append(notice(noticeInfo.text, noticeInfo.kind));

    const rawHonors = Array.isArray(data.honors) ? data.honors : [];
    const byCode = new Map();
    for (const item of rawHonors) {
      if (item && typeof item === "object" && item.code) byCode.set(String(item.code), item);
    }
    const fallbackPeriodNo =
      data.period && data.period.period_no !== null && data.period.period_no !== undefined
        ? data.period.period_no
        : typeof data.period_filter === "number"
          ? data.period_filter
          : null;
    const ordered = HONOR_DEFS.map((def) =>
      byCode.get(def.code) || {
        code: def.code,
        name: def.name,
        description: def.description,
        scope: def.scope,
        vacant: true,
        players: [],
        ranking: [],
        period_no: fallbackPeriodNo,
        note: "暂无记录",
      },
    );
    const wrap = card("流动荣誉");
    wrap.append(
      el(
        "p",
        { class: "meta" },
        "每期正式结算后更新并保留各期记录；积分相同共享名次、后续跳位（如 1、1、3）；空榜空缺，允许负分登顶；次数类纪录至少发生一次才颁发。",
      ),
    );
    const grid = el("div", { class: "honors-grid" });
    for (const entry of ordered) {
      const node = renderHonorCard(entry);
      if (node) grid.append(node);
    }
    wrap.append(grid);
    honorsHost.append(wrap);
  }

  // ---------- 各期荣誉记录 ----------
  function renderHistory() {
    historyHost.replaceChildren();
    const season = data && data.season ? data.season : null;
    if (!season) return;
    const history = Array.isArray(data.history) ? sortHonorsHistory(data.history) : [];
    const wrap = card("各期荣誉记录");
    if (!history.length) {
      wrap.append(
        notice("尚无已确认的各期荣誉记录；每期正式结算后生成并保留。", "info"),
      );
      historyHost.append(wrap);
      return;
    }
    wrap.append(
      el(
        "p",
        { class: "meta" },
        "已结算期次的流动荣誉记录；后续期次打破并列时，历史记录仍保留当时的共享结果。",
      ),
    );
    const list = el("div", { class: "honor-history-list" });
    const selected = normalizePeriod(period);
    for (const record of history) {
      if (!record || typeof record !== "object") continue;
      const current = selected !== "all" && Number(selected) === Number(record.period_no);
      const item = el("div", {
        class: `honor-history-item${current ? " is-current" : ""}`,
        "data-period-no": String(record.period_no ?? ""),
      });
      const head = el("div", { class: "status-line" });
      head.append(el("strong", null, `第 ${record.period_no} 期`));
      if (record.settled_at) {
        head.append(
          el("span", { class: "meta" }, `结算时间：${formatDateTimeOr(record.settled_at)}`),
        );
      }
      if (!current) {
        head.append(
          button("查看该期", {
            class: "btn btn-small btn-ghost",
            "aria-label": `查看第 ${record.period_no} 期荣誉`,
            onclick: () => applyFilters(record.period_no),
          }),
        );
      }
      head.append(
        link(
          `/bracket?period=${encodeURIComponent(record.period_no)}`,
          "查看该期对阵/战报 →",
          { class: "btn btn-small btn-ghost", "aria-label": `查看第 ${record.period_no} 期对阵与战报` },
        ),
      );
      item.append(head);
      const lines = historyRecordSummary(record);
      if (lines.length) {
        const ul = el("ul", { class: "honor-history-summary" });
        for (const line of lines) ul.append(el("li", null, line));
        item.append(ul);
      }
      list.append(item);
    }
    wrap.append(list);
    historyHost.append(wrap);
  }

  function sortHonorsHistory(history) {
    return history
      .filter((item) => item && typeof item === "object")
      .slice()
      .sort((a, b) => Number(a.period_no || 0) - Number(b.period_no || 0));
  }

  // ---------- 赛季名人堂 ----------
  function renderHall() {
    hallHost.replaceChildren();
    const state = hallOfFameState(data && data.hall_of_fame);
    const wrap = card("赛季名人堂");
    const head = el("div", { class: "status-line" });
    head.append(el("span", { class: state.badgeClass }, state.badge));
    wrap.append(head);
    wrap.append(notice(state.notice, state.noticeKind));
    if (!state.showEntries) {
      if (state.kind === "ended_early" && data && data.season) {
        wrap.append(
          el(
            "p",
            { class: "meta" },
            "已确认的各期流动荣誉与记录保留在上方，赛季大奖空缺。",
          ),
        );
      }
      hallHost.append(wrap);
      return;
    }
    const byCode = new Map();
    for (const entry of sortHallEntries(state.entries)) {
      if (entry && typeof entry === "object" && entry.code) byCode.set(String(entry.code), entry);
    }
    const ordered = HALL_OF_FAME_DEFS.map((def) =>
      byCode.get(def.code) || {
        code: def.code,
        name: def.name,
        description: def.description,
        scope: "season",
        vacant: true,
        players: [],
        pairs: [],
        ranking: [],
        note: "空缺（未满足条件）",
      },
    );
    const grid = el("div", { class: "honors-grid" });
    for (const entry of ordered) {
      const node = renderHonorCard(entry, { hall: true });
      if (node) grid.append(node);
    }
    wrap.append(grid);
    hallHost.append(wrap);
  }

  // ---------- 主重绘 ----------
  function paint() {
    updateHubNav(hub, honorsHubStatuses(data, grudgesSummary));
    syncControls();
    feedbackHost.replaceChildren();
    filterErrorShown = false;
    if (pendingNotice) {
      feedbackHost.append(notice(pendingNotice, "info"));
      pendingNotice = "";
    }
    renderSummary();
    if (filterMissing !== null) {
      honorsHost.replaceChildren();
      historyHost.replaceChildren();
      hallHost.replaceChildren();
      const wrap = card(`第 ${filterMissing} 期`);
      wrap.append(
        notice(
          `第 ${filterMissing} 期尚不存在或尚未创建；请选择其他期次，或查看当前（最新已结算期次）。`,
          "warning",
        ),
      );
      wrap.append(
        el(
          "p",
          { class: "actions-row" },
          button("查看当前（最新已结算期次）", {
            class: "btn-primary",
            onclick: () => applyFilters("all"),
          }),
        ),
      );
      honorsHost.append(wrap);
      updatePollNote();
      updatePollError();
      return;
    }
    renderFlowingHonors();
    renderHistory();
    renderHall();
    updatePollNote();
    updatePollError();
  }

  // ---------- 筛选切换 ----------
  async function applyFilters(nextPeriod) {
    if (stopped) return;
    const wantPeriod = normalizePeriod(nextPeriod);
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
      const fresh = await api.get(honorsApiPath(wantPeriod));
      if (stopped || seq !== requestSeq) return;
      period = wantPeriod;
      data = fresh;
      lastKey = honorsFingerprint(fresh);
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
            onclick: () => applyFilters(period),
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

  // ---------- 轮询（5 秒，串行，后台暂停，切页清理，终态停止） ----------
  async function pollOnce() {
    if (stopped || inFlight) return;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    const seq = ++requestSeq;
    inFlight = true;
    try {
      const fresh = await api.get(honorsApiPath(period));
      if (stopped || seq !== requestSeq) return;
      pollError = "";
      const wasMissing = filterMissing !== null;
      filterMissing = null;
      if (filterErrorShown) {
        filterErrorShown = false;
        feedbackHost.replaceChildren();
      }
      const key = honorsFingerprint(fresh);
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

  function schedule() {
    if (stopped) return;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    if (typeof document !== "undefined" && document.hidden) return;
    if (inFlight || loading) return;
    if (isHonorsTerminal(data)) return;
    timer = setTimeout(() => {
      timer = null;
      pollOnce();
    }, HONORS_POLL_MS);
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
    if (isHonorsTerminal(data)) return;
    if (inFlight || loading) return;
    pollOnce();
  }

  periodSelect.addEventListener("change", () => {
    const raw = periodSelect.value;
    applyFilters(raw === "all" ? "all" : raw);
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
    posterSeq += 1;
    if (posterModal) {
      const modal = posterModal;
      posterModal = null;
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
