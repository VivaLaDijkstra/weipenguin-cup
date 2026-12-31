// 首页 `/`：赛后首屏（决赛结果 / 本期焦点 / 赛季总榜）、报名进度、阶段化主行动。
// 赛后数据仅在期次已结算后按需读取 `/api/bracket`、`/api/honors`、`/api/standings`；
// 不跨刷新缓存（避免匿名化/扣分后旧昵称残留），停留期间每 30 秒与从后台返回时刷新；
// 读取失败或数据缺失时退回原行动入口。

import { el } from "../dom.js";
import { api } from "../api.js";
import {
  button,
  card,
  copyText,
  link,
  loadErrorNode,
  notice,
  showToast,
  skeletonView,
} from "../components.js";
import { formatDateTimeOr } from "../format.js";
import { formatPoints } from "../standings-utils.js";
import {
  lateSignupNotice,
  buildHomeShowcase,
  buildSignupRoster,
  homeNextAction,
  homeScoreSubText,
  homeSignupFacts,
  signupInviteUrl,
} from "../home-utils.js";

const SIGNUP_GOAL_PLAYERS = 20;
const SIGNUP_GOAL_CAPTAINS = 4;
const SHOWCASE_REFRESH_MS = 30000;
const LEGACY_SHOWCASE_STORAGE_PREFIX = "wpc:home-showcase:";

function showcaseKeyFor(data) {
  const season = data && data.season ? data.season : null;
  const period = data && data.period ? data.period : null;
  if (!season || !period) return "";
  if (period.status !== "settled") return "";
  if (season.status === "ended_early") return "";
  return [
    season.id !== undefined ? season.id : "s",
    season.status || "",
    period.id !== undefined ? period.id : "p",
    period.period_no !== undefined ? period.period_no : "",
    period.settled_at || "",
  ].join("|");
}

function clearLegacyShowcaseStorage() {
  // 旧版曾把赛后首屏（含昵称）写入 sessionStorage；新版不再落盘，并顺手清理历史残留。
  try {
    if (typeof sessionStorage === "undefined") return;
    const stale = [];
    for (let i = 0; i < sessionStorage.length; i += 1) {
      const key = sessionStorage.key(i);
      if (key && key.startsWith(LEGACY_SHOWCASE_STORAGE_PREFIX)) stale.push(key);
    }
    for (const key of stale) sessionStorage.removeItem(key);
  } catch (_err) {
    /* ignore storage errors */
  }
}

async function loadShowcaseFor(data) {
  const key = showcaseKeyFor(data);
  if (!key) return { key: "", showcase: null };
  const period = data.period;
  try {
    const [bracket, honors, standings] = await Promise.all([
      api.get(`/api/bracket?period=${encodeURIComponent(period.period_no)}`),
      api.get(`/api/honors?period=${encodeURIComponent(period.period_no)}`),
      api.get("/api/standings?period=all"),
    ]);
    const showcase = buildHomeShowcase({
      bracket,
      honors,
      standings,
      periodNo: period.period_no,
      season: data.season,
    });
    return { key, showcase };
  } catch (_err) {
    return { key, showcase: null };
  }
}

function rankTone(rank) {
  const n = Number(rank);
  if (n === 1) return "1";
  if (n === 2) return "2";
  if (n === 3) return "3";
  return "n";
}

function resultScoreLine(showcase) {
  if (!showcase.hasScore) {
    if (showcase.isForfeit) {
      return el(
        "p",
        { class: "home-result-outcome is-forfeit" },
        el("span", { class: "home-result-badge" }, "判负"),
        "对手判负，胜方按判负结果夺冠",
      );
    }
    return null;
  }
  const line = el(
    "div",
    { class: "home-result-scoreline" },
    el(
      "div",
      { class: "home-result-score", "aria-label": `比分 ${showcase.scoreWinner} 比 ${showcase.scoreLoser}` },
      el("span", { class: "score-win" }, String(showcase.scoreWinner)),
      el("span", { class: "score-colon" }, ":"),
      el("span", { class: "score-lose" }, String(showcase.scoreLoser)),
    ),
  );
  if (showcase.isForfeit) {
    line.append(
      el(
        "span",
        { class: "home-result-outcome is-forfeit" },
        el("span", { class: "home-result-badge" }, "判负"),
        showcase.hasOpponent ? `${showcase.loserLabel} 判负` : "对手判负",
      ),
    );
  } else if (showcase.hasOpponent) {
    line.append(el("span", { class: "home-result-vs" }, `战胜 ${showcase.loserLabel}`));
  }
  return line;
}

function buildShowcaseView(showcase) {
  const periodNo = showcase.periodNo;
  const honorsHref = periodNo !== null && periodNo !== undefined ? `/honors?period=${periodNo}` : "/honors";
  const hero = el(
    "section",
    { class: `home-result-hero${showcase.isForfeit ? " is-forfeit" : ""}` },
    el(
      "div",
      { class: "home-result-top" },
      el(
        "div",
        { class: "home-result-copy" },
        el(
          "p",
          { class: "home-result-kicker" },
          `${showcase.seasonFinished ? "赛季已结束 · " : ""}第 ${periodNo ?? "—"} 期 / ${
            showcase.isForfeit ? "决赛判负" : "决赛已结束"
          }`,
        ),
        el("h2", { class: "home-result-title" }, `${showcase.championLabel}夺冠`),
        resultScoreLine(showcase),
      ),
      el("img", {
        class: "home-result-trophy",
        src: "/trophy.png",
        alt: "",
        loading: "lazy",
      }),
    ),
    el(
      "div",
      { class: "home-result-actions" },
      link("/standings", "看总榜", { class: "btn btn-primary home-result-primary" }),
      showcase.seasonFinished
        ? link("/honors?section=hall", "赛季名人堂", { class: "btn home-hall-btn" })
        : null,
      link(
        showcase.reportHref,
        showcase.reportLabel || (showcase.hasScore || showcase.isForfeit ? "看决赛战报" : "看对阵"),
        { class: "home-result-report" },
      ),
    ),
  );

  const focusSection = el(
    "section",
    { class: "home-section home-focus-section" },
    el(
      "div",
      { class: "home-section-head" },
      el("h3", null, "本期焦点"),
      link(honorsHref, "全部荣誉 ›", { class: "home-section-more" }),
    ),
  );
  if (showcase.mvp) {
    const names = showcase.mvp.names.join("、");
    focusSection.append(
      el(
        "a",
        { class: "home-focus-card", href: honorsHref },
        el(
          "div",
          { class: "home-focus-main" },
          el(
            "span",
            { class: "home-focus-label" },
            showcase.mvp.tied ? "当期 MVP（并列）" : "当期 MVP",
          ),
          el("strong", { class: "home-focus-name" }, names),
        ),
        el(
          "div",
          { class: "home-focus-value" },
          el("span", { class: "home-focus-caption" }, "本期积分"),
          el(
            "strong",
            { class: "home-focus-number" },
            showcase.mvp.value !== null && showcase.mvp.value !== undefined
              ? formatPoints(showcase.mvp.value)
              : "—",
          ),
        ),
      ),
    );
  } else {
    focusSection.append(
      el(
        "a",
        { class: "home-focus-card home-focus-empty", href: honorsHref },
        el(
          "div",
          { class: "home-focus-main" },
          el("span", { class: "home-focus-label" }, "本期荣誉"),
          el("strong", { class: "home-focus-name" }, "查看本期荣誉与记录"),
        ),
        el("span", { class: "home-board-chev", "aria-hidden": "true" }, "›"),
      ),
    );
  }

  const board = showcase.standings;
  const boardSection = el(
    "section",
    { class: "home-section home-board-section" },
    el(
      "div",
      { class: "home-section-head" },
      el("h3", null, "赛季总榜"),
      el(
        "span",
        { class: "home-section-meta" },
        board.settledPeriods !== null && board.settledPeriods !== undefined
          ? `已结算 ${board.settledPeriods} / ${board.periodsTotal ?? "—"} 期`
          : `共 ${board.totalPlayers} 人`,
      ),
    ),
  );
  const list = el("div", { class: "home-board-list" });
  for (const row of board.rows) {
    list.append(
      el(
        "a",
        { class: "home-board-row", href: "/standings" },
        el(
          "span",
          { class: `home-board-rank rank-${rankTone(row.rank)}`, "aria-label": `第 ${row.rank} 名` },
          String(row.rank ?? "—"),
        ),
        el(
          "span",
          { class: "home-board-who" },
          el("strong", { class: "home-board-name" }, row.nickname || `玩家 #${row.player_id}`),
          row.highlights.length
            ? el("span", { class: "home-board-sub" }, row.highlights.join(" · "))
            : null,
        ),
        el("strong", { class: "home-board-score" }, formatPoints(row.total)),
        el("span", { class: "home-board-chev", "aria-hidden": "true" }, "›"),
      ),
    );
  }
  boardSection.append(list);
  return el(
    "div",
    { class: "home-showcase" },
    hero,
    focusSection,
    boardSection,
  );
}

function signupRosterView(data, rosterState) {
  const roster = buildSignupRoster(data.signup_players || []);
  const wrap = el("div", {
    class: "signup-roster",
    role: "region",
    "aria-label": "已报名选手",
  });
  wrap.append(
    el(
      "div",
      { class: "signup-roster-head" },
      el("strong", { class: "signup-roster-title" }, "已报名选手"),
      el(
        "span",
        { class: "signup-roster-meta" },
        roster.captainCount > 0
          ? `${roster.total} 人 · ★ 话事人候选 ${roster.captainCount} 人`
          : `${roster.total} 人`,
      ),
    ),
  );
  if (!roster.total) {
    wrap.append(el("p", { class: "signup-roster-empty" }, "还没有人报名，快来当第一个。"));
    return wrap;
  }
  const list = el("div", {
    class: "signup-roster-list",
    id: "signup-roster-list",
    role: "list",
  });
  let toggle = null;
  const chipFor = (player) =>
    el(
      "span",
      {
        class: `signup-roster-chip${player.willing_captain ? " is-captain" : ""}`,
        role: "listitem",
        "aria-label": player.willing_captain
          ? `${player.nickname}，话事人候选`
          : player.nickname,
      },
      player.willing_captain
        ? el("span", { class: "signup-roster-star", "aria-hidden": "true" }, "★")
        : null,
      el("span", { class: "signup-roster-name" }, player.nickname),
      player.willing_captain
        ? el("span", { class: "signup-roster-tag" }, "话事人候选")
        : null,
    );
  const renderList = () => {
    const expanded = Boolean(rosterState.expanded && roster.hasMore);
    const players = expanded ? roster.sorted : roster.visible;
    list.replaceChildren(...players.map(chipFor));
    list.classList.toggle("is-scroll", expanded && roster.hasMore);
    if (toggle) {
      toggle.textContent = expanded ? "收起名单" : `展开其余 ${roster.rest.length} 人`;
      toggle.setAttribute("aria-expanded", expanded ? "true" : "false");
    }
  };
  wrap.append(list);
  if (roster.hasMore) {
    toggle = button("", {
      class: "btn btn-ghost btn-small signup-roster-toggle",
      type: "button",
      "aria-controls": "signup-roster-list",
    });
    toggle.addEventListener("click", () => {
      rosterState.expanded = !rosterState.expanded;
      renderList();
    });
    wrap.append(toggle);
  }
  renderList();
  return wrap;
}

function signupHero(data, next, my, rosterState = { expanded: false }) {
  const signupCount = Math.max(0, Number(data.signup_count || 0));
  const willingCount = Math.max(0, Number(data.willing_captain_count || 0));
  const playersLeft = Math.max(0, SIGNUP_GOAL_PLAYERS - signupCount);
  const captainsLeft = Math.max(0, SIGNUP_GOAL_CAPTAINS - willingCount);
  const playersDone = playersLeft === 0;
  const captainsDone = captainsLeft === 0;
  const progressPct = Math.min(100, Math.round((signupCount / SIGNUP_GOAL_PLAYERS) * 100));
  const facts = homeSignupFacts(data.season || {});
  const origin = typeof window !== "undefined" && window.location ? window.location.origin : "";
  const inviteUrl = signupInviteUrl(origin);
  const copyInviteBtn = button("复制报名链接 / 邀请群友", {
    class: "btn btn-ghost hero-cta-btn",
    type: "button",
    "aria-label": "复制报名链接，邀请群友报名",
    onclick: async () => {
      const ok = await copyText(inviteUrl);
      showToast(
        ok ? "报名链接已复制，可以发到群里了" : "复制失败，请手动复制地址栏链接",
        ok ? "ok" : "error",
      );
    },
  });
  return el(
    "section",
    { class: "hero-cta signup-hero" },
    el("span", { class: "hero-eyebrow" }, next.eyebrow),
    el("h2", { class: "hero-title" }, my ? next.title : "报名参赛"),
    el(
      "div",
      { class: "signup-stats" },
      el(
        "div",
        { class: "signup-stat-main" },
        el("span", { class: "signup-stat-label" }, "已报名"),
        el(
          "div",
          { class: "signup-stat-line" },
          el("strong", { class: "signup-stat-number" }, String(signupCount)),
          el("span", { class: "signup-stat-goal" }, `/ ${SIGNUP_GOAL_PLAYERS} 人`),
        ),
      ),
      el(
        "div",
        { class: "signup-stat-side" },
        el(
          "p",
          { class: `signup-threshold${playersDone ? " is-done" : ""}` },
          playersDone ? "有效报名已达标" : `有效报名还差 ${playersLeft} 人`,
        ),
        el(
          "p",
          { class: `signup-threshold${captainsDone ? " is-done" : ""}` },
          captainsDone
            ? `愿意当话事人 ${willingCount}/${SIGNUP_GOAL_CAPTAINS} 已达标`
            : `愿意当话事人 ${willingCount}/${SIGNUP_GOAL_CAPTAINS}，还差 ${captainsLeft} 位`,
        ),
      ),
    ),
    el(
      "div",
      { class: "signup-progress", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": String(SIGNUP_GOAL_PLAYERS), "aria-valuenow": String(Math.min(signupCount, SIGNUP_GOAL_PLAYERS)) },
      el("span", { class: "signup-progress-fill", style: `width:${progressPct}%` }),
    ),
    signupRosterView(data, rosterState),
    el(
      "p",
      { class: "hero-text signup-hero-text" },
      my
        ? "报名截止前可随时修改资料；也欢迎拉群友一起报名。"
        : "开赛门槛：有效报名 ≥ 20 人，且愿意当话事人 ≥ 4 位；达标后先公示 24 小时、再投票选话事人。",
    ),
    el(
      "div",
      { class: "signup-facts" },
      el(
        "p",
        { class: "signup-fact" },
        el("strong", null, "报名截止："),
        facts.deadlineText,
      ),
      el(
        "p",
        { class: "signup-fact" },
        el("strong", null, "开赛时间："),
        facts.startText,
      ),
    ),
    el(
      "div",
      { class: "hero-actions" },
      link(next.href, next.label, { class: "btn btn-primary hero-cta-btn" }),
      copyInviteBtn,
    ),
  );
}

function genericHero(next, my) {
  return el(
    "section",
    { class: "hero-cta" },
    el("span", { class: "hero-eyebrow" }, next.eyebrow),
    el("h2", { class: "hero-title" }, next.title),
    el("p", { class: "hero-text" }, next.text),
    next.href
      ? el(
          "div",
          { class: "hero-actions" },
          link(next.href, next.label, { class: "btn btn-primary hero-cta-btn" }),
          ...(Array.isArray(next.secondaryLinks) ? next.secondaryLinks : []).map((item) =>
            link(item.href, item.label, { class: "home-secondary-link" }),
          ),
          next.href === "/standings"
            ? link("/bracket", "查看本期对阵", { class: "btn btn-ghost btn-small" })
            : null,
          my && next.href !== "/me"
            ? link("/me", "我的报名", { class: "btn btn-ghost btn-small" })
            : null,
        )
      : null,
  );
}

export async function renderHome(view, ctx) {
  clearLegacyShowcaseStorage();
  view.replaceChildren(skeletonView("home"));
  let data;
  try {
    data = await api.get("/api/home");
  } catch (err) {
    view.replaceChildren(loadErrorNode(err, () => ctx.reload()));
    return;
  }

  let currentShowcaseKey = showcaseKeyFor(data);
  let showcase = null;
  let showcaseFetchedAt = 0;
  if (currentShowcaseKey) {
    const loaded = await loadShowcaseFor(data);
    showcase = loaded.showcase;
    showcaseFetchedAt = Date.now();
  }

  let scoreSubEl = null;
  const rosterState = { expanded: false };

  function scoreSubText(payload) {
    return homeScoreSubText(payload);
  }

  function homeKey(payload) {
    if (!payload || typeof payload !== "object") return JSON.stringify(payload);
    const { score_lock_remaining_ms: _volatile, ...rest } = payload;
    return JSON.stringify(rest);
  }

  function paintHome(payload, showcaseData) {
    const season = payload.season || null;
    const status = season ? season.status : null;
    const signupOpen = Boolean(payload.signup_open);
    const my = payload.my || null;
    const periodsTotal = Number(season && season.periods_total) > 0 ? Number(season.periods_total) : 4;
    const nodes = [el("h2", { class: "sr-only" }, "首页")];

    if (!season) {
      nodes.push(
        card(
          "赛事尚未开始",
          notice("赛季尚未初始化，请等待运营开放报名。", "info"),
        ),
      );
      if (ctx.session.player) {
        nodes.push(
          card(
            "我的身份",
            el(
              "p",
              null,
              `${ctx.session.player.nickname} · ${ctx.session.player.willing_captain ? "愿意当话事人" : "参赛选手"}`,
            ),
            el("p", null, link("/me", "进入我的报名")),
          ),
        );
      }
      view.replaceChildren(...nodes);
      return;
    }

    const next = homeNextAction(payload, my);
    if (showcaseData) {
      nodes.push(buildShowcaseView(showcaseData));
    } else if (status === "signup") {
      nodes.push(signupHero(payload, next, my, rosterState));
      if (!signupOpen) {
        nodes.push(notice("报名已截止，后续阶段请查看页面状态。", "info"));
      }
    } else {
      nodes.push(genericHero(next, my));
      if (status === "ended_early") {
        nodes.push(
          notice(
            `赛季已提前结束${season.ended_reason ? `：${season.ended_reason}` : ""}（${formatDateTimeOr(season.ended_at)}）`,
            "warning",
          ),
        );
      }
      if (status === "finished") {
        nodes.push(notice("赛季已正常结束，感谢参与。", "ok"));
      }
    }
    const lateHint = lateSignupNotice(my);
    if (lateHint) nodes.push(notice(lateHint, "info"));

    // 阶段补充入口：只放当前阶段真正需要、且未被主 CTA /顶部导航覆盖的入口。
    const supplementary = [];
    if (signupOpen && !my && next.href !== "/signup" && !showcaseData) {
      supplementary.push({
        href: "/signup",
        label: "报名参赛",
        sub: "报名开放中 · 填写资料与关系",
      });
    }
    if (
      !showcaseData &&
      next.href !== "/scoreboard" &&
      (status === "score_public" || status === "score_locked")
    ) {
      const subNode = el("span", null, scoreSubText(payload));
      scoreSubEl = subNode;
      supplementary.push({ href: "/scoreboard", label: "分数公示与异议", subNode });
    }
    const hasVoteSecondary =
      Array.isArray(next.secondaryLinks) &&
      next.secondaryLinks.some((item) => item && item.href === "/vote");
    if (
      !showcaseData &&
      next.href !== "/vote" &&
      !hasVoteSecondary &&
      status === "captain_vote"
    ) {
      supplementary.push({
        href: "/vote",
        label: "投票选话事人",
        sub: "投票进行中 · 查看进度 / 去投票",
      });
    }
    if (supplementary.length) {
      const list = el("div", { class: "supplement-links" });
      for (const item of supplementary) {
        list.append(
          el(
            "a",
            { class: "supplement-link", href: item.href },
            el("strong", null, item.label),
            typeof item.sub === "string" ? el("span", null, item.sub) : item.sub,
          ),
        );
      }
      nodes.push(
        el(
          "details",
          { class: "home-all-links" },
          el("summary", null, "更多阶段入口"),
          el("div", { class: "home-all-links-body" }, list),
        ),
      );
    }

    const leagueUrl = payload.league_url || season.league_url;
    if (leagueUrl && /^https?:\/\//i.test(String(leagueUrl))) {
      nodes.push(
        el(
          "p",
          { class: "meta home-league" },
          "Steam 联赛页：",
          el(
            "a",
            { href: String(leagueUrl), target: "_blank", rel: "noopener noreferrer" },
            "打开链接",
          ),
        ),
      );
    }

    nodes.push(
      el(
        "details",
        { class: "rule-fold home-rules" },
        el("summary", null, "查看赛制与报名门槛"),
        el(
          "p",
          { class: "meta" },
          `赛制：4 位话事人 + 16 位宝可梦，${periodsTotal} 期单败淘汰。开赛门槛：报名 ≥ 20 人，且愿意当话事人 ≥ 4 位；达标后由运营锁定首轮名单并进入 24 小时分数公示（赛季报名仍持续开放）。`,
        ),
      ),
    );
    nodes.push(el("p", { class: "footnote" }, "不收费、不发奖，图个乐；任何页面不会索要 Steam 密码或验证码。"));

    view.replaceChildren(...nodes);
  }

  paintHome(data, showcase);

  // 可见时每 5 秒同步大厅状态（停止于后台标签页；切页清理）。
  // 赛后首屏数据同页停留期间每 30 秒、从后台返回时复读，避免匿名化/扣分后仍显示旧昵称；
  // 全部请求串行执行 + 排队标记，防止慢请求乱序覆盖新结果。
  let stopped = false;
  let timer = null;
  let inFlight = false;
  let pendingRefresh = false;
  let lastKey = homeKey(data);
  function schedule() {
    if (stopped || typeof document === "undefined" || document.hidden) return;
    if (timer !== null) clearTimeout(timer);
    timer = setTimeout(() => {
      timer = null;
      pollOnce(false);
    }, 5000);
  }
  async function pollOnce(forceShowcase = false) {
    if (stopped) return;
    if (inFlight) {
      if (forceShowcase) pendingRefresh = true;
      return;
    }
    inFlight = true;
    try {
      const fresh = await api.get("/api/home");
      if (stopped) return;
      const key = homeKey(fresh);
      const keyChanged = key !== lastKey;
      if (keyChanged) lastKey = key;
      const nextKey = showcaseKeyFor(fresh);
      const now = Date.now();
      let nextShowcase = showcase;
      let showcaseChanged = false;
      if (nextKey !== currentShowcaseKey) {
        showcaseChanged = true;
        currentShowcaseKey = nextKey;
        if (!nextKey) {
          nextShowcase = null;
          showcaseFetchedAt = now;
        }
      }
      const needsShowcase =
        Boolean(nextKey) &&
        (nextKey !== currentShowcaseKey ||
          showcaseChanged ||
          forceShowcase ||
          now - showcaseFetchedAt >= SHOWCASE_REFRESH_MS);
      if (needsShowcase) {
        const loaded = await loadShowcaseFor(fresh);
        if (stopped) return;
        nextShowcase = loaded.showcase;
        showcaseFetchedAt = Date.now();
        showcaseChanged = true;
      }
      if (keyChanged || showcaseChanged) {
        showcase = nextShowcase;
        paintHome(fresh, showcase);
      } else if (
        scoreSubEl &&
        typeof document !== "undefined" &&
        typeof document.contains === "function" &&
        document.contains(scoreSubEl)
      ) {
        scoreSubEl.textContent = scoreSubText(fresh);
      }
    } catch (_err) {
      /* 下一轮重试 */
    } finally {
      inFlight = false;
      if (!stopped) {
        const hidden = typeof document !== "undefined" && document.hidden;
        if (pendingRefresh && !hidden) {
          pendingRefresh = false;
          pollOnce(true);
        } else {
          pendingRefresh = false;
          schedule();
        }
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
    if (inFlight) {
      pendingRefresh = true;
      return;
    }
    pollOnce(true);
  }
  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", onVisibilityChange);
  }
  schedule();

  return () => {
    stopped = true;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", onVisibilityChange);
    }
  };
}
