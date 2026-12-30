// 分组与对阵 `/bracket`：公开只读页。
// 4 队名单与 SP 明细、三套 BT 配对方案（精确期望 / 选中方案 / 完全并列抽签记录）、
// 半决赛 ×2 → 决赛与赛果、下一场已确定对阵、Steam 联赛页链接。
// 支持期次选择 `?period=N`：当前期（最新期次）每 5 秒串行轮询（后台暂停、
// visibilitychange 恢复、切页清理、终态停止）；往期归档只读且不自动刷新。
// 状态指纹变化才重绘主体，轮询错误仅在 poll-status 轻提示并保留旧数据。
// 赛果由运营在运营台录入/修改，本页不提供任何写操作按钮。

import { el } from "../dom.js";
import { hubPageHeader, hubNav, periodHubStatuses, updateHubNav } from "../hub-nav.js";
import { api, ApiError, errorMessage } from "../api.js";
import {
  card,
  link,
  loadErrorNode,
  skeletonView,
  notice,
  pageHeading,
} from "../components.js";
import { formatDateTimeOr, formatPositions, seasonStatusLabel } from "../format.js";
import { periodStatusLabel } from "../period-utils.js";
import { reportHref } from "../report-utils.js";
import { stageNextStep } from "../next-step.js";
import {
  ARCHIVED_BRACKET_LABEL,
  BRACKET_POLL_MS,
  bracketApiPath,
  bracketFingerprint,
  bracketLeagueUrl,
  bracketPageUrl,
  bracketPeriodErrorMessage,
  bracketPollNote,
  bracketSelectedPeriodValue,
  effectiveChosenSchemeNo,
  emptyStateInfo,
  expectedInfo,
  findMyTeam,
  formatPairingPairs,
  isBracketArchived,
  isMeRow,
  isRandomLot,
  matchAnchorId,
  matchInvolvesTeam,
  isSchemeChosen,
  matchDetailLines,
  matchScoreText,
  matchSideLabel,
  matchSideForTeam,
  matchStatusInfo,
  matchTitle,
  myTeamCta,
  myTeamNextMatch,
  memberName,
  memberRoleLabel,
  nextMatchText,
  normalizeBracketPeriod,
  orderedMatches,
  parseBracketQuery,
  periodOptions,
  randomLotLines,
  shouldPollBracket,
  sortSchemes,
  sortTeams,
  teamCaptainName,
  teamSpInfo,
  winnerSide,
  winnerTeamLabel,
} from "../bracket-utils.js";

function normalizeMyId(ctx) {
  const player = ctx && ctx.session ? ctx.session.player : null;
  if (!player || player.player_id === null || player.player_id === undefined) return null;
  const id = Number(player.player_id);
  return Number.isFinite(id) ? id : null;
}

function periodErrorCard(period, err) {
  const status = err && typeof err.status === "number" ? err.status : 0;
  const wrap = card("无法查看该期次");
  wrap.append(
    notice(
      bracketPeriodErrorMessage(period, status),
      status === 404 ? "warning" : "error",
    ),
  );
  wrap.append(
    el(
      "p",
      { class: "actions-row" },
      link("/bracket", "查看当前期", { class: "btn btn-primary" }),
    ),
  );
  return wrap;
}

export async function renderBracket(view, ctx) {
  const initialSearch =
    typeof window !== "undefined" && window.location ? window.location.search : "";
  let period = parseBracketQuery(initialSearch).period;

  const hub = hubNav("period", "bracket");
  const heading = hubPageHeader({
    title: "对阵",
    subtitle: "4 队单败 · 半决赛 ×2 → 决赛 · 点击场次看单局战报",
    rule: "4 队单败：半决赛 ×2 → 决赛；配对按宿敌相遇的期望次数取最大，完全并列时随机抽签并公示。开打前公示三套方案。",
    nav: hub,
  });

  view.replaceChildren(skeletonView("cards"));
  let initial;
  try {
    initial = await api.get(bracketApiPath(period));
  } catch (err) {
    if (
      normalizeBracketPeriod(period) !== "all" &&
      err instanceof ApiError &&
      (err.status === 400 || err.status === 404)
    ) {
      view.replaceChildren(heading, periodErrorCard(period, err));
      return;
    }
    view.replaceChildren(loadErrorNode(err, () => ctx.reload()));
    return;
  }

  const myId = normalizeMyId(ctx);

  let data = initial;
  function updateBracketHub(payload) {
    const pp = payload && payload.period ? payload.period : null;
    const matches = payload && Array.isArray(payload.matches) ? payload.matches.length : null;
    updateHubNav(hub, periodHubStatuses(pp ? pp.status : null, { matchCount: matches }));
  }
  updateBracketHub(data);
  let lastKey = bracketFingerprint(initial);
  let pollError = "";
  let stopped = false;
  let timer = null;
  let inFlight = false;
  let pollSeq = 0;
  let loading = false;
  let periodError = null;

  const periodSelect = el("select", { "aria-label": "期次选择" });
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
  );
  const archivedHost = el("div");
  const statusHost = el("div");
  const periodErrorHost = el("div");
  const emptyHost = el("div");
  const nextHost = el("div");
  const teamsHost = el("div");
  const schemesHost = el("div");
  const matchesHost = el("div");
  const footerActions = el(
    "p",
    { class: "actions-row" },
    link("/standings", "查看排行榜 →", { class: "btn btn-ghost" }),
    link("/honors", "查看荣誉与名人堂 →", { class: "btn btn-ghost" }),
    link("/grudges", "查看恩怨板 →", { class: "btn btn-ghost" }),
  );
  const footnote = el("p", { class: "footnote" });
  const pollHost = el("div", { class: "poll-status", "aria-live": "polite" });
  view.replaceChildren(
    heading,
    controlsCard,
    archivedHost,
    statusHost,
    periodErrorHost,
    emptyHost,
    nextHost,
    teamsHost,
    schemesHost,
    matchesHost,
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
    const selected = bracketSelectedPeriodValue(data, period);
    periodSelect.value = values.includes(selected) ? selected : "all";
    periodSelect.disabled = loading;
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
      window.history.replaceState({}, "", bracketPageUrl(period));
    } catch (_err) {
      /* ignore */
    }
  }

  function updatePollError() {
    pollHost.textContent = pollError
      ? "更新失败 · 重试"
      : "";
  }

  function updatePollNote() {
    footnote.textContent = periodError
      ? "本页只读：赛果由运营录入/修改；当前所选期次无法加载，请查看当前期。"
      : bracketPollNote(data);
  }

  // ---------- 往期归档提示 ----------
  function renderArchived() {
    archivedHost.replaceChildren();
    if (!isBracketArchived(data)) return;
    const wrap = card("往期归档");
    const line = el("div", { class: "status-line" });
    line.append(el("span", { class: "badge badge-warn" }, ARCHIVED_BRACKET_LABEL));
    if (data && data.period && data.period.period_no !== null && data.period.period_no !== undefined) {
      line.append(el("span", { class: "badge" }, `第 ${data.period.period_no} 期`));
    }
    wrap.append(line);
    wrap.append(
      notice(
        `${ARCHIVED_BRACKET_LABEL}：当前查看的是历史期次，内容只读；可在上方期次下拉框切回「当前期」。`,
        "info",
      ),
    );
    archivedHost.append(wrap);
  }

  // ---------- 赛季与期次（含联赛链接） ----------
  function renderStatus() {
    statusHost.replaceChildren();
    const season = data && data.season ? data.season : null;
    const period = data && data.period ? data.period : null;
    if (!season && !period) return;
    const wrap = card("赛季与期次");
    const line = el("div", { class: "status-line" });
    if (season) {
      line.append(
        el("span", { class: `badge status-${season.status || "none"}` }, seasonStatusLabel(season.status)),
        el("span", null, `赛季：${season.name || "S1"}`),
      );
    }
    if (period) {
      line.append(
        el("span", { class: "badge badge-strong" }, `第 ${period.period_no} 期`),
        el("span", { class: `badge status-${period.status || "none"}` }, periodStatusLabel(period.status)),
      );
    }
    if (line.childNodes.length) wrap.append(line);

    const times = [];
    if (period && period.drafted_at) times.push(`选人完成：${formatDateTimeOr(period.drafted_at)}`);
    if (period && period.settled_at) times.push(`结算：${formatDateTimeOr(period.settled_at)}`);
    if (times.length) wrap.append(el("p", { class: "meta" }, times.join(" · ")));

    const league = bracketLeagueUrl(data);
    if (league) {
      wrap.append(
        el(
          "p",
          { class: "meta" },
          "Steam 联赛页：",
          el(
            "a",
            { href: league, target: "_blank", rel: "noopener noreferrer" },
            "打开链接",
          ),
        ),
      );
    }
    statusHost.append(wrap);
  }

  // ---------- 空态 ----------
  function renderEmpty(info) {
    const season = data && data.season ? data.season : null;
    const period = data && data.period ? data.period : null;
    let step = stageNextStep(season, { isPlayer: myId !== null });
    if (period && (period.status === "closed" || period.status === "drafting")) {
      step = { href: "/draft", label: "看选人" };
    } else if (period && (period.status === "idle" || period.status === "boarding")) {
      step = { href: "/period", label: "看本期名单" };
    }
    const wrap = card(info.title || "暂无对阵");
    wrap.append(
      notice(info.text || "选人完成后自动生成对阵。", "info"),
      el(
        "p",
        { class: "actions-row" },
        link(step.href, step.label, { class: "btn btn-primary" }),
      ),
    );
    emptyHost.append(wrap);
  }

  // ---------- 下一场已确定对阵 ----------
  function renderNext() {
    nextHost.replaceChildren();
    const globalNext = data && data.next_match ? data.next_match : null;
    const myNext = myTeamNextMatch(data, myId);
    const next = myNext || globalNext;
    if (!next) return;
    const mine = Boolean(myNext && next === myNext);
    const wrap = card(mine ? "我队的下一场" : "下一场已确定对阵");
    if (mine) wrap.classList.add("bracket-next-mine");
    wrap.append(el("p", { class: "bracket-next" }, nextMatchText(next)));
    if (mine && globalNext && globalNext.id !== myNext.id) {
      wrap.append(el("p", { class: "meta" }, `全局下一场：${nextMatchText(globalNext)}`));
    }
    wrap.append(
      el(
        "p",
        { class: "meta" },
        mine
          ? "你所在队伍的下一个待进行场次；比赛时间待定（以群内通知为准）。"
          : "已确定双方的下一个待进行场次；半决赛胜者会自动回填到决赛。比赛时间待定（以群内通知为准）。",
      ),
    );
    if (mine) {
      wrap.append(
        el(
          "p",
          { class: "actions-row" },
          link(`#${matchAnchorId(next)}`, "看我队对阵", { class: "btn btn-primary btn-small" }),
        ),
      );
    }
    nextHost.append(wrap);
  }

  // ---------- 四队阵容 ----------
  function renderTeams() {
    teamsHost.replaceChildren();
    const teams = sortTeams(data && data.teams);
    if (!teams.length) {
      teamsHost.append(card("四队阵容", el("p", { class: "muted" }, "暂无阵容。")));
      return;
    }
    const wrap = card("四队阵容");
    const grid = el("div", { class: "bracket-teams" });
    const myTeam = findMyTeam(data, myId);
    for (const team of teams) {
      const seedNo = team && team.seed_no !== null && team.seed_no !== undefined ? team.seed_no : "?";
      const teamNode = el("div", {
        class: "bracket-team",
        "data-team-seed": String(seedNo),
      });
      const capName = teamCaptainName(team);
      const teamIsMine = Boolean(myTeam && myTeam.team === team);
      teamNode.append(
        el(
          "div",
          { class: `status-line${teamIsMine ? " is-my-team" : ""}` },
          el("strong", null, capName ? `${capName}队` : `${seedNo} 号队`),
          teamIsMine ? el("span", { class: "badge badge-mine" }, "我") : null,
          capName ? el("span", { class: "meta" }, `话事人：${capName}`) : null,
        ),
      );

      const members = team && Array.isArray(team.members) ? team.members : [];
      if (!members.length) {
        teamNode.append(el("p", { class: "muted" }, "成员待选人完成。"));
      } else {
        const list = el("ul", { class: "bracket-member-list" });
        for (const member of members) {
          const mine = isMeRow(member, myId);
          const isCaptain = Boolean(member && (member.role === "captain" || member.is_captain));
          const mmr = member && member.mmr !== null && member.mmr !== undefined ? String(member.mmr) : "—";
          const row = el(
            "li",
            { class: `bracket-member${mine ? " is-mine" : ""}` },
            el(
              "span",
              { class: `badge ${isCaptain ? "badge-strong" : "badge-muted"}` },
              memberRoleLabel(member),
            ),
            el("span", { class: "bracket-member-name" }, memberName(member)),
            mine ? el("span", { class: "badge badge-mine" }, "我") : null,
            el("span", { class: "meta" }, `MMR ${mmr}`),
            el("span", { class: "meta" }, `位置 ${formatPositions(member ? member.positions : null)}`),
          );
          list.append(row);
        }
        teamNode.append(list);
      }
      grid.append(teamNode);
    }
    wrap.append(grid);
    teamsHost.append(wrap);
  }

  // ---------- 三套配对方案对比 ----------
  function renderSchemes() {
    schemesHost.replaceChildren();
    const schemes = sortSchemes(data && data.schemes);
    if (!schemes.length) {
      const hasOther =
        (Array.isArray(data && data.teams) && data.teams.length > 0) ||
        orderedMatches(data).length > 0;
      if (hasOther) {
        schemesHost.append(
          card("三套配对方案对比", el("p", { class: "muted" }, "配对方案尚未生成。")),
        );
      }
      return;
    }
    const chosenNo = effectiveChosenSchemeNo(data);
    const wrap = card("三套配对方案对比");
    wrap.append(
      el(
        "p",
        { class: "meta" },
        "按成立恩怨期望手刃次数取最大；期望值为精确分数（括号内为小数近似）。",
      ),
    );
    if (chosenNo !== null) {
      const chosenScheme = schemes.find((s) => isSchemeChosen(s, chosenNo));
      const chosenLot = chosenScheme ? chosenScheme.random_lot : null;
      wrap.append(
        el(
          "p",
          { class: "meta" },
          `已选中：方案 ${chosenNo}（开打前公示）。${
            isRandomLot(chosenLot)
              ? ""
              : "未触发抽签：选中方案期望严格最大（其余方案也有唯一最大时直接选中；仅完全并列才抽签）。"
          }`,
        ),
      );
    }
    const list = el("div", { class: "bracket-schemes" });
    for (const scheme of schemes) {
      const chosen = isSchemeChosen(scheme, chosenNo);
      const exp = expectedInfo(scheme.expected);
      const pairText = formatPairingPairs(scheme.pairs, data && data.teams);
      const box = el("div", {
        class: `bracket-scheme${chosen ? " chosen" : ""}`,
        "data-scheme-no": String(scheme.scheme_no),
      });
      box.append(
        el(
          "div",
          { class: "status-line" },
          el("strong", null, `方案 ${scheme.scheme_no}`),
          chosen ? el("span", { class: "badge badge-mine" }, "已选中") : null,
          el(
            "span",
            { class: "badge" },
            `期望 ${exp.exact}${exp.approx ? `（${exp.approx}）` : ""}`,
          ),
        ),
      );
      box.append(el("p", { class: "bracket-scheme-pairs" }, pairText || "配对数据缺失"));

      if (isRandomLot(scheme.random_lot)) {
        const lotBox = el("div", { class: "bracket-lot" });
        lotBox.append(el("p", { class: "bracket-lot-title" }, "完全并列 · 抽签结果"));
        const lotList = el("ul", { class: "bracket-lot-list" });
        for (const line of randomLotLines(scheme.random_lot)) {
          lotList.append(el("li", null, line));
        }
        lotBox.append(lotList);
        box.append(lotBox);
      }
      list.append(box);
    }
    wrap.append(list);
    schemesHost.append(wrap);
  }

  // ---------- 半决赛与决赛 ----------
  function sideRow(match, side, winSide, myTeam = null) {
    const isWinner = winSide === side;
    const isForfeitLoser =
      match && match.status === "forfeit" && winSide !== null && !isWinner;
    const isMySide = Boolean(myTeam && matchSideForTeam(match, myTeam) === side);
    return el(
      "div",
      {
        class: `bracket-side${isWinner ? " winner" : ""}${isMySide ? " is-my-side" : ""}`,
        "data-side": side,
      },
      el("span", { class: "bracket-side-label" }, matchSideLabel(match, side)),
      isWinner ? el("span", { class: "badge badge-mine" }, "胜者") : null,
      isForfeitLoser ? el("span", { class: "badge badge-warn" }, "负方（判负/弃权）") : null,
    );
  }

  function renderMatchNode(match, myTeam = null) {
    const status = match ? match.status : null;
    const st = matchStatusInfo(status);
    const isMine = Boolean(myTeam && matchInvolvesTeam(match, myTeam));
    const node = el("div", {
      id: matchAnchorId(match),
      class: `bracket-match match-status-${status || "unknown"}${isMine ? " is-mine" : ""}`,
      "data-match-id": String(match && match.id !== undefined && match.id !== null ? match.id : ""),
      "data-match-stage": String(match && match.stage ? match.stage : ""),
      "data-match-slot": String(
        match && match.slot !== undefined && match.slot !== null ? match.slot : "",
      ),
    });
    node.append(
      el(
        "div",
        { class: "status-line" },
        el("strong", null, matchTitle(match)),
        el("span", { class: st.className }, st.label),
      ),
    );
    const winSide = winnerSide(match);
    node.append(
      el(
        "div",
        { class: "bracket-match-board" },
        sideRow(match, "a", winSide, myTeam),
        sideRow(match, "b", winSide, myTeam),
      ),
    );
    const score = matchScoreText(match);
    const winner = winnerTeamLabel(match, data && data.teams);
    if (score || winner) {
      const bits = [];
      if (score) bits.push(`比分：${score}`);
      if (winner) bits.push(`胜者：${winner}`);
      node.append(el("p", { class: "bracket-match-result" }, bits.join(" · ")));
    }
    for (const line of matchDetailLines(match)) {
      node.append(el("p", { class: "meta" }, line));
    }
    const href = match ? reportHref(match.id) : "";
    if (href) {
      node.append(el("p", { class: "bracket-match-report" }, link(href, "查看单局战报 →")));
    }
    return node;
  }

  function renderMatches() {
    matchesHost.replaceChildren();
    const matches = orderedMatches(data);
    const wrap = card("半决赛与决赛");
    wrap.id = "bracket-matches";
    if (!matches.length) {
      wrap.append(notice("比赛对阵尚未生成。", "info"));
      matchesHost.append(wrap);
      return;
    }
    wrap.append(
      el(
        "p",
        { class: "meta" },
        "4 队单败：半决赛 BO1 ×2 → 决赛 BO1；半决赛胜者自动进入决赛；判负/弃权按记录结果处理，作废场次不计分。",
      ),
    );
    const list = el("div", { class: "bracket-matches" });
    const myTeam = findMyTeam(data, myId);
    for (const match of matches) list.append(renderMatchNode(match, myTeam));
    wrap.append(list);
    matchesHost.append(wrap);
  }

  function paint() {
    updateBracketHub(data);
    syncControls();
    if (periodError) {
      archivedHost.replaceChildren();
      statusHost.replaceChildren();
      emptyHost.replaceChildren();
      nextHost.replaceChildren();
      teamsHost.replaceChildren();
      schemesHost.replaceChildren();
      matchesHost.replaceChildren();
      periodErrorHost.replaceChildren(
        periodErrorCard(periodError.period, periodError.err),
      );
      updatePollNote();
      updatePollError();
      return;
    }
    periodErrorHost.replaceChildren();
    renderArchived();
    renderStatus();
    const info = emptyStateInfo(data);
    if (info.empty) {
      nextHost.replaceChildren();
      teamsHost.replaceChildren();
      schemesHost.replaceChildren();
      matchesHost.replaceChildren();
      emptyHost.replaceChildren();
      renderEmpty(info);
    } else {
      emptyHost.replaceChildren();
      renderNext();
      renderTeams();
      renderSchemes();
      renderMatches();
    }
    updatePollNote();
    updatePollError();
  }

  // ---------- 期次切换（更新 URL + 重新加载；不整页刷新） ----------
  async function applyPeriod(nextPeriod) {
    if (stopped) return;
    const want = normalizeBracketPeriod(nextPeriod);
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    const seq = ++pollSeq;
    loading = true;
    inFlight = true;
    pollError = "";
    periodError = null;
    syncControls();
    try {
      const fresh = await api.get(bracketApiPath(want));
      if (stopped || seq !== pollSeq) return;
      period = want;
      data = fresh;
      lastKey = bracketFingerprint(fresh);
      loading = false;
      periodError = null;
      pollError = "";
      updateUrl();
      paint();
    } catch (err) {
      if (stopped || seq !== pollSeq) return;
      loading = false;
      if (
        want !== "all" &&
        err instanceof ApiError &&
        (err.status === 400 || err.status === 404)
      ) {
        period = want;
        periodError = { period: want, err };
        pollError = "";
        updateUrl();
        paint();
      } else {
        pollError = errorMessage(err);
        syncControls();
        updatePollError();
      }
    } finally {
      if (!stopped && seq === pollSeq) {
        inFlight = false;
        syncControls();
        if (!periodError) schedule();
      }
    }
  }

  // ---------- 轮询（5 秒，串行，后台暂停，切页清理，终态/归档停止） ----------
  async function fetchBracket() {
    if (stopped || inFlight || periodError) return;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    const seq = ++pollSeq;
    inFlight = true;
    try {
      const fresh = await api.get(bracketApiPath(period));
      if (stopped || seq !== pollSeq) return;
      pollError = "";
      const key = bracketFingerprint(fresh);
      const changed = key !== lastKey;
      data = fresh;
      lastKey = key;
      if (changed) paint();
      else {
        updatePollError();
        updatePollNote();
      }
    } catch (err) {
      if (stopped || seq !== pollSeq) return;
      if (
        normalizeBracketPeriod(period) !== "all" &&
        err instanceof ApiError &&
        (err.status === 400 || err.status === 404)
      ) {
        periodError = { period, err };
        pollError = "";
        paint();
      } else {
        pollError = errorMessage(err);
        updatePollError();
      }
    } finally {
      if (!stopped && seq === pollSeq) {
        inFlight = false;
        updatePollError();
        if (!periodError) schedule();
      }
    }
  }

  function schedule() {
    if (stopped || periodError) return;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    if (typeof document !== "undefined" && document.hidden) return;
    if (inFlight || loading) return;
    if (!shouldPollBracket(data)) return;
    timer = setTimeout(() => {
      timer = null;
      fetchBracket();
    }, BRACKET_POLL_MS);
  }

  function onVisibilityChange() {
    if (stopped || periodError) return;
    if (typeof document !== "undefined" && document.hidden) {
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
      return;
    }
    if (!shouldPollBracket(data)) return;
    if (inFlight || loading) return;
    fetchBracket();
  }

  periodSelect.addEventListener("change", () => {
    const raw = periodSelect.value;
    applyPeriod(raw === "all" ? "all" : raw);
  });
  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", onVisibilityChange);
  }
  updateUrl();
  paint();
  schedule();

  return () => {
    stopped = true;
    pollSeq += 1;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", onVisibilityChange);
    }
  };
}
