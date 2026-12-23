// 首页 `/`：赛季阶段、报名人数、快速入口（报名 / 公示 / 投票）、我的身份与待办。

import { el } from "../dom.js";
import { api } from "../api.js";
import { card, notice, pageHeading, link, loadingView, loadErrorNode } from "../components.js";
import {
  formatDateTimeOr,
  formatRemaining,
  seasonStatusLabel,
  roleLabel,
  safeHttpUrl,
} from "../format.js";

// 待办里只展示 P1 已上线的页面入口，避免指向尚未完成的模块。
const P1_TODO_HREFS = new Set(["/signup", "/login", "/me", "/scoreboard", "/vote"]);

export async function renderHome(view, ctx) {
  view.replaceChildren(loadingView("加载赛事大厅…"));
  let data;
  try {
    data = await api.get("/api/home");
  } catch (err) {
    view.replaceChildren(loadErrorNode(err, () => ctx.reload()));
    return;
  }

  function paintHome(data) {
    const season = data.season || null;
    const status = season ? season.status : null;
    const signupOpen = Boolean(data.signup_open);
    const my = data.my || null;
    const signupCount = Number(data.signup_count || 0);

    const nodes = [
      pageHeading("赛事大厅", `${data.tournament_name || "微企鹅杯"} S1 · 4 位话事人 + 16 位宝可梦 · 4 期单败淘汰`),
    ];

    if (!season) {
      nodes.push(
        card(
          "赛事尚未开始",
          notice("赛季尚未初始化，请等待运营开放报名。", "info"),
        ),
      );
      if (ctx.session.player) {
        nodes.push(card("我的身份", el("p", null, `${ctx.session.player.nickname} · ${roleLabel(ctx.session.player.role, ctx.session.player.willing_captain)}`), el("p", null, link("/me", "进入我的报名"))));
      }
      view.replaceChildren(...nodes);
      return;
    }

    // ---- 状态卡 ----
    const statusCard = card("赛季状态");
    const statusLine = el(
      "div",
      { class: "status-line" },
      el("span", { class: `badge status-${status || "none"}` }, seasonStatusLabel(status)),
      el("span", { class: "signup-count" }, `已报名 ${signupCount} 人`),
    );
    statusCard.append(statusLine, el("p", { class: "meta" }, `赛季：${season.name || "S1"}`));

    if (status === "ended_early") {
      statusCard.append(
        notice(
          `赛季已提前结束${season.ended_reason ? `：${season.ended_reason}` : ""}（${formatDateTimeOr(season.ended_at)}）`,
          "warning",
        ),
      );
    }
    if (status === "finished") {
      statusCard.append(notice("赛季已正常结束，感谢参与。", "ok"));
    }
    if (signupOpen) {
      statusCard.append(
        el(
          "p",
          { class: "meta" },
          "开赛门槛：有效报名者 ≥ 20 人，且愿意当话事人 ≥ 4 位；达标后由运营关闭报名并进入 24 小时分数公示。",
        ),
      );
    } else if (status === "signup") {
      statusCard.append(notice("报名已截止，后续阶段请查看页面状态。", "info"));
    }

    const timeline = [];
    if (season.registration_closed_at) {
      timeline.push(`报名截止：${formatDateTimeOr(season.registration_closed_at)}`);
    }
    if (season.score_lock_at) {
      timeline.push(`分数公示截止：${formatDateTimeOr(season.score_lock_at)}`);
    }
    if (season.ended_at) {
      timeline.push(`结束时间：${formatDateTimeOr(season.ended_at)}`);
    }
    if (timeline.length) {
      statusCard.append(el("p", { class: "meta" }, timeline.join(" · ")));
    } else if (status === "signup") {
      statusCard.append(el("p", { class: "meta" }, "报名截止时间由运营关闭报名后确定。"));
    }

    const leagueUrl = safeHttpUrl(data.league_url || season.league_url);
    if (leagueUrl) {
      statusCard.append(
        el(
          "p",
          { class: "meta" },
          "Steam 联赛页：",
          el("a", { href: leagueUrl, target: "_blank", rel: "noopener noreferrer" }, "打开链接"),
        ),
      );
    }
    nodes.push(statusCard);

    // ---- 快速入口：报名 / 公示 / 投票 ----
    const quickGrid = el("div", { class: "quick-links" });

    // 报名入口（报名截止后不再可点，明确显示「报名已截止」）
    if (signupOpen && !my) {
      quickGrid.append(
        el(
          "a",
          { class: "quick-link", href: "/signup" },
          el("strong", null, "报名参赛"),
          el("span", null, "报名开放中 · 填写资料与关系"),
        ),
      );
    } else if (signupOpen && my) {
      quickGrid.append(
        el(
          "a",
          { class: "quick-link", href: "/me" },
          el("strong", null, "修改报名资料"),
          el("span", null, "报名开放中 · 截止前可改"),
        ),
      );
    } else {
      quickGrid.append(
        el(
          "div",
          { class: "quick-link disabled", "aria-disabled": "true" },
          el("strong", null, "报名已截止"),
          el("span", null, my ? "资料已锁定，仅公示期运营可更正 MMR" : "当前不在报名期"),
        ),
      );
    }

    // 公示入口
    let scoreSub;
    if (status === "signup") scoreSub = "报名截止后开启（公示 24 小时）";
    else if (status === "score_public") {
      const remaining = formatRemaining(data.score_lock_remaining_ms);
      scoreSub = `公示中 · 截止 ${formatDateTimeOr(season.score_lock_at)}${remaining ? ` · 剩余 ${remaining}` : ""}`;
    } else if (status === "score_locked") scoreSub = "分数已锁定 · 查看公示名单";
    else if (status === "ended_early") scoreSub = "赛季提前结束";
    else scoreSub = "查看公示名单";
    quickGrid.append(
      el(
        "a",
        { class: "quick-link", href: "/scoreboard" },
        el("strong", null, "分数公示与异议"),
        el("span", null, scoreSub),
      ),
    );

    // 投票入口
    let voteSub;
    if (status === "captain_vote") voteSub = "投票进行中 · 每人最多 4 票";
    else if (status === "signup" || status === "score_public" || status === "score_locked") voteSub = "尚未开启";
    else if (status === "ended_early") voteSub = "查看状态";
    else voteSub = "投票已结束 · 查看结果";
    quickGrid.append(
      el(
        "a",
        { class: "quick-link", href: "/vote" },
        el("strong", null, "投票选话事人"),
        el("span", null, voteSub),
      ),
    );

    nodes.push(el("div", { class: "section-gap" }), quickGrid);

    // ---- 我的身份 ----
    const meCard = card("我的身份");
    if (my) {
      meCard.append(
        el(
          "div",
          { class: "status-line" },
          el("strong", null, my.nickname),
          el("span", { class: "badge" }, roleLabel(my.role, my.willing_captain)),
        ),
      );
      if (my.willing_captain) {
        meCard.append(
          el(
            "p",
            { class: "meta" },
            my.can_edit
              ? "你已勾选「愿意当话事人」，报名截止前可修改。"
              : "你已勾选「愿意当话事人」；报名已截止，仍进入候选池。",
          ),
        );
      }
      meCard.append(
        el(
          "p",
          { class: "meta" },
          my.can_edit ? "报名资料当前可修改（截止前）。" : "报名已截止，报名资料已锁定。",
        ),
        el("p", null, link("/me", "进入我的报名")),
      );
    } else {
      meCard.append(
        notice(
          signupOpen
            ? "你当前是游客（未报名）。报名后可投票、上车参赛并进入总榜。"
            : "你当前是游客（未报名）。报名已截止；已有账号请登录查看资料。",
          "info",
        ),
        el(
          "p",
          { class: "actions-row" },
          signupOpen ? link("/signup", "去报名") : null,
          link("/login", "已有账号？登录"),
        ),
      );
    }
    nodes.push(meCard);

    // ---- 待办（仅展示 P1 已上线入口）----
    const todos = Array.isArray(data.todos) ? data.todos.filter((t) => t && P1_TODO_HREFS.has(t.href)) : [];
    if (todos.length) {
      const todoCard = card("建议操作");
      const list = el("ul", { class: "todo-list" });
      for (const item of todos) {
        list.append(el("li", null, link(item.href, item.label || item.href)));
      }
      todoCard.append(list);
      nodes.push(todoCard);
    }

    nodes.push(el("p", { class: "footnote" }, "不收费、不发奖，图个乐；任何页面不会索要 Steam 密码或验证码。"));

    view.replaceChildren(...nodes);
  }


  paintHome(data);

  // 可见时每 5 秒同步大厅状态（停止于后台标签页；切页清理）。
  let stopped = false;
  let timer = null;
  let inFlight = false;
  let lastKey = JSON.stringify(data);
  function schedule() {
    if (stopped || typeof document === "undefined" || document.hidden) return;
    if (timer !== null) clearTimeout(timer);
    timer = setTimeout(() => {
      timer = null;
      pollOnce();
    }, 5000);
  }
  async function pollOnce() {
    if (stopped || inFlight) return;
    inFlight = true;
    try {
      const fresh = await api.get("/api/home");
      const key = JSON.stringify(fresh);
      if (!stopped && key !== lastKey) {
        lastKey = key;
        paintHome(fresh);
      }
    } catch (_err) {
      /* 下一轮重试 */
    } finally {
      inFlight = false;
      if (!stopped) schedule();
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
    pollOnce();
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
