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
import { periodStatusLabel } from "../period-utils.js";

/** 首页阶段化「下一步」主行动：只突出当前最该做的一件事。 */
export function homeNextAction(payload, my) {
  const season = payload && payload.season ? payload.season : null;
  const status = season ? season.status : null;
  if (!season) {
    return {
      eyebrow: "赛季尚未开始",
      title: "等待运营初始化赛季",
      text: "运营初始化并开放报名后，这里会直接告诉你下一步。",
      href: "",
      label: "",
    };
  }
  const period = payload.period || null;
  const pno = period && period.period_no ? `第 ${period.period_no} 期` : "本期";
  if (status === "signup") {
    if (!my) {
      return {
        eyebrow: "现在 · 报名进行中",
        title: "先完成报名，才能参加投票、发车和选人",
        text: `已有 ${Number(payload.signup_count || 0)} 人报名；报名截止前可随时修改资料。`,
        href: "/signup",
        label: "立即报名",
      };
    }
    return {
      eyebrow: "现在 · 报名进行中",
      title: `已报名成功：${my.nickname || "选手"}`,
      text: "报名截止前可以修改资料；也可以拉群友一起报名凑满开赛门槛。",
      href: "/me",
      label: "查看 / 修改我的报名",
    };
  }
  if (status === "score_public") {
    return {
      eyebrow: "现在 · 分数公示期（24 小时）",
      title: "核对公示分数；有异议要趁公示期提",
      text: "公示截止前可查看名单、提交分数异议或举报；到期后分数自动锁定。",
      href: "/scoreboard",
      label: "查看分数公示",
    };
  }
  if (status === "score_locked") {
    return {
      eyebrow: "现在 · 分数已锁定",
      title: "等待运营开启话事人投票",
      text: "分数和候选名单已锁定；投票开启后就能在这里投票。",
      href: "/vote",
      label: "查看投票页",
    };
  }
  if (status === "captain_vote") {
    return my
      ? {
          eyebrow: "现在 · 投票进行中",
          title: "投出你的一票，选出 4 位话事人",
          text: "每人最多投 4 位不同候选；截止前可随时改票。",
          href: "/vote",
          label: "去投票",
        }
      : {
          eyebrow: "现在 · 投票进行中",
          title: "话事人投票进行中，登录后参与投票",
          text: "登录报名账号后可投给最多 4 位候选；游客可查看实时排名。",
          href: "/vote",
          label: "去投票",
        };
  }
  const pStatus = period ? period.status : null;
  if (pStatus === "drafting") {
    const isCaptain = my && my.role === "captain";
    return {
      eyebrow: `现在 · ${pno}选人中`,
      title: isCaptain ? "轮到你时点卡选人，60 秒别超时" : "选人进行中，围观四队抢人",
      text: "只有当前轮次话事人能点卡；超时会自动顺位让位。",
      href: "/draft",
      label: isCaptain ? "进入选人页" : "围观选人",
    };
  }
  if (pStatus === "closed") {
    return {
      eyebrow: `现在 · ${pno}已关车门`,
      title: "名单已冻结，等待 4/4 话事人开始选人",
      text: "选人开始前可在本期出勤页查看已冻结的 20 人名单。",
      href: "/period",
      label: "查看本期出勤",
    };
  }
  if (pStatus === "idle" || pStatus === "boarding") {
    if (my && my.role === "captain") {
      return {
        eyebrow: `现在 · ${pno}${pStatus === "boarding" ? "已发车" : "未发车"}`,
        title: "点「来」发车，凑齐 4 位在任话事人",
        text: "发车后让宝可梦们上车，凑满 16 人关车门再开始选人。",
        href: "/period",
        label: "去本期出勤",
      };
    }
    return {
      eyebrow: `现在 · ${pno}${pStatus === "boarding" ? "已发车" : "未发车"}`,
      title: my ? "上车上车，排队等发车/关车门" : "查看本期出勤与发车进度",
      text: "发车后先上车的前 16 位进入本期名单；满 16 人后由话事人关车门。",
      href: "/period",
      label: "进入本期出勤",
    };
  }
  if (pStatus === "drafted") {
    return {
      eyebrow: `现在 · ${pno}选人完成`,
      title: "查看对阵与赛果；未结算前可看暂定榜",
      text: "三套配对方案已生成，赛果录入后自动出单局战报。",
      href: "/bracket",
      label: "查看分组与对阵",
    };
  }
  if (pStatus === "settled") {
    return {
      eyebrow: `现在 · ${pno}已结算`,
      title: "查看正式排行榜、荣誉与分享海报",
      text: "本期称号与积分已入账；下一期由运营开启。",
      href: "/standings",
      label: "查看排行榜",
    };
  }
  if (status === "finished" || status === "ended_early") {
    return {
      eyebrow: status === "finished" ? "赛季已结束" : "赛季提前结束",
      title: "查看最终荣誉、榜单与各期战报",
      text: "各期正式记录与名人堂状态已保留。",
      href: "/honors",
      label: "查看荣誉与名人堂",
    };
  }
  return {
    eyebrow: "现在",
    title: "查看当前赛季状态",
    text: "选择下方入口继续。",
    href: "/scoreboard",
    label: "查看分数公示",
  };
}

export async function renderHome(view, ctx) {
  view.replaceChildren(loadingView("加载赛事大厅…"));
  let data;
  try {
    data = await api.get("/api/home");
  } catch (err) {
    view.replaceChildren(loadErrorNode(err, () => ctx.reload()));
    return;
  }

  let scoreSubEl = null;

  function scoreSubText(payload) {
    const season = payload.season || null;
    const status = season ? season.status : null;
    if (status === "signup") return "报名截止后开启（公示 24 小时）";
    if (status === "score_public") {
      const remaining = formatRemaining(payload.score_lock_remaining_ms);
      return `公示中 · 截止 ${formatDateTimeOr(season.score_lock_at)}${remaining ? ` · 剩余 ${remaining}` : ""}`;
    }
    if (status === "score_locked") return "分数已锁定 · 查看公示名单";
    if (status === "ended_early") return "赛季提前结束";
    return "查看公示名单";
  }

  function homeKey(payload) {
    if (!payload || typeof payload !== "object") return JSON.stringify(payload);
    const { score_lock_remaining_ms: _volatile, ...rest } = payload;
    return JSON.stringify(rest);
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

    // ---- 阶段化主行动（首屏只突出当前最该做的一件事）----
    const next = homeNextAction(data, my);
    const heroCard = el(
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
            next.href === "/standings"
              ? link("/bracket", "查看本期对阵", { class: "btn btn-ghost btn-small" })
              : null,
            my
              ? link("/me", "我的报名", { class: "btn btn-ghost btn-small" })
              : null,
          )
        : null,
    );
    nodes.push(heroCard);

    // ---- 状态卡（次要信息与时间线）----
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
    if (!signupOpen && status === "signup") {
      statusCard.append(notice("报名已截止，后续阶段请查看页面状态。", "info"));
    }
    statusCard.append(
      el(
        "details",
        { class: "rule-fold" },
        el("summary", null, "查看赛制与报名门槛"),
        el(
          "p",
          { class: "meta" },
          "赛制：4 位话事人 + 16 位宝可梦，4 期单败淘汰；SP = (MMR + 50) // 100。开赛门槛：有效报名者 ≥ 20 人，且愿意当话事人 ≥ 4 位；达标后由运营关闭报名并进入 24 小时分数公示。",
        ),
      ),
    );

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
    // ---- 快速入口（收进折叠区，避免与主 CTA 同等权重）----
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

    // 公示入口（倒计时文案随轮询原位更新，不整页重绘）
    const scoreSubNode = el("span", null, scoreSubText(data));
    scoreSubEl = scoreSubNode;
    quickGrid.append(
      el(
        "a",
        { class: "quick-link", href: "/scoreboard" },
        el("strong", null, "分数公示与异议"),
        scoreSubNode,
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

    // 本期出勤入口（未开启也可进入查看空态）
    const period = data.period || null;
    let periodSub;
    if (period) {
      const pno = period.period_no ? `第 ${period.period_no} 期` : "本期";
      if (period.status === "idle") {
        periodSub = `${pno} · 未发车 · 话事人来 ${Number(period.captains_present || 0)} 人`;
      } else if (period.status === "boarding") {
        periodSub = `${pno} · 已发车 · 已上车 ${Number(period.boarding_count || 0)} 人`;
      } else if (period.status === "closed") {
        periodSub = `${pno} · 已关车门 · 名单 ${Number(period.roster_count || 0)}/20`;
      } else if (period.status === "drafting") {
        periodSub = `${pno} · 选人中 · 查看实时状态`;
      } else if (period.status === "drafted") {
        periodSub = `${pno} · 选人完成 · 等待录入赛果`;
      } else if (period.status === "settled") {
        periodSub = `${pno} · 已结算`;
      } else {
        periodSub = `${pno} · ${periodStatusLabel(period.status)}`;
      }
    } else if (status === "ongoing" || status === "captains_set") {
      periodSub = "当前没有进行中的期次 · 等待运营开启下一期";
    } else if (status === "ended_early" || status === "finished") {
      periodSub = "赛季已结束 · 查看空态";
    } else {
      periodSub = "尚未开启 · 可先查看空态";
    }
    quickGrid.append(
      el(
        "a",
        { class: "quick-link", href: "/period" },
        el("strong", null, "本期出勤"),
        el("span", null, periodSub),
      ),
    );

    // 选人页入口（未开始也可进入查看空态）
    let draftSub;
    if (period && period.status === "drafting") {
      draftSub = "选人进行中 · 实时倒计时与候选池";
    } else if (period && (period.status === "drafted" || period.status === "settled")) {
      draftSub = "选人完成 · 查看四队名单";
    } else if (period && period.status === "closed") {
      draftSub = "已关车门 · 等待 4/4 开始选人";
    } else {
      draftSub = "选人尚未开始 · 可先查看空态";
    }
    quickGrid.append(
      el(
        "a",
        { class: "quick-link", href: "/draft" },
        el("strong", null, "选人页"),
        el("span", null, draftSub),
      ),
    );

    // 对阵页入口（未生成对阵也可进入查看空态）
    let bracketSub;
    if (period && period.status === "settled") {
      bracketSub = "本期已结算 · 查看分组、三套方案与赛果";
    } else if (period && period.status === "drafted") {
      bracketSub = "选人完成 · 查看三套配对方案与半决赛/决赛";
    } else if (period && period.status === "drafting") {
      bracketSub = "选人中 · 选人完成后自动生成对阵";
    } else if (status === "ended_early" || status === "finished") {
      bracketSub = "赛季已结束 · 查看空态";
    } else {
      bracketSub = "选人完成后自动生成对阵 · 可先查看空态";
    }
    quickGrid.append(
      el(
        "a",
        { class: "quick-link", href: "/bracket" },
        el("strong", null, "分组与对阵"),
        el("span", null, bracketSub),
      ),
    );

    // 排行榜入口（未结算也可进入查看空态/暂定榜）
    let standingsSub;
    if (status === "ended_early" || status === "finished") {
      standingsSub = "赛季已结束 · 查看最终排行榜";
    } else if (period && period.status === "settled") {
      standingsSub = "正式榜 · 总榜与称号明细";
    } else if (period && period.status === "drafted") {
      standingsSub = "暂定榜 · 含本期未结算临时增量";
    } else {
      standingsSub = "总榜（话事人 + 宝可梦 track）与称号明细";
    }
    quickGrid.append(
      el(
        "a",
        { class: "quick-link", href: "/standings" },
        el("strong", null, "排行榜"),
        el("span", null, standingsSub),
      ),
    );

    // 荣誉与名人堂入口（流动荣誉 / 各期记录 / 赛季名人堂）
    let honorsSub;
    if (status === "ended_early") {
      honorsSub = "赛季提前结束 · 已确认各期荣誉保留，赛季大奖空缺";
    } else if (status === "finished") {
      honorsSub = "查看赛季名人堂与最终荣誉";
    } else if (period && period.status === "settled") {
      honorsSub = "流动荣誉与各期记录 · 名人堂待完赛";
    } else {
      honorsSub = "流动荣誉、各期记录与赛季名人堂";
    }
    quickGrid.append(
      el(
        "a",
        { class: "quick-link", href: "/honors" },
        el("strong", null, "荣誉与名人堂"),
        el("span", null, honorsSub),
      ),
    );

    // 恩怨板入口（仅成立关系；单向不公开）
    quickGrid.append(
      el(
        "a",
        { class: "quick-link", href: "/grudges" },
        el("strong", null, "恩怨板"),
        el("span", null, "成立恩怨局交手状态与羁绊（单向不公开）"),
      ),
    );

    nodes.push(statusCard);

    // 阶段补充入口（顶部导航和主 CTA 已覆盖的核心页面不重复铺开）
    const supplementary = [];
    if (signupOpen && next.href !== "/signup") {
      supplementary.push({
        href: "/signup",
        label: "报名参赛",
        sub: signupOpen ? "报名开放中 · 填写资料与关系" : "报名已截止",
      });
    }
    if (next.href !== "/scoreboard" && (status === "score_public" || status === "score_locked" || status === "signup")) {
      const subNode = el("span", null, scoreSubText(data));
      if (next.href !== "/scoreboard") scoreSubEl = subNode;
      supplementary.push({ href: "/scoreboard", label: "分数公示与异议", subNode });
    }
    if (next.href !== "/vote" && status === "captain_vote") {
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

    // ---- 我的身份 ----
    let meCard = card("我的身份");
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
              : "你已勾选「愿意当话事人」；报名已截止。",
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
      // 游客不再重复放登录/报名卡片：顶部账号区 + 主 CTA 已覆盖。
      meCard = null;
    }
    if (meCard) nodes.push(meCard);

    nodes.push(el("p", { class: "footnote" }, "不收费、不发奖，图个乐；任何页面不会索要 Steam 密码或验证码。"));

    view.replaceChildren(...nodes);
  }


  paintHome(data);

  // 可见时每 5 秒同步大厅状态（停止于后台标签页；切页清理）。
  let stopped = false;
  let timer = null;
  let inFlight = false;
  let lastKey = homeKey(data);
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
      const key = homeKey(fresh);
      if (!stopped && key !== lastKey) {
        lastKey = key;
        paintHome(fresh);
      } else if (
        !stopped &&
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
