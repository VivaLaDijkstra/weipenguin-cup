// 一级导航（首页 / 本期 / 榜单 / 荣誉）下的二级任务页签。
// 路由保持不变，把同一用户任务下的页面串成上下文导航；页签带短标签与状态/数量。

import { el } from "./dom.js";
import { pageHeading } from "./components.js";

export const HUB_NAV = Object.freeze({
  period: {
    label: "本期",
    items: [
      { key: "period", href: "/period", label: "出勤" },
      { key: "draft", href: "/draft", label: "选人" },
      { key: "bracket", href: "/bracket", label: "对阵" },
    ],
  },
  standings: {
    label: "榜单",
    items: [
      { key: "scoreboard", href: "/scoreboard", label: "公示" },
      { key: "standings", href: "/standings", label: "排行榜" },
    ],
  },
  honors: {
    label: "荣誉",
    items: [
      { key: "honors", href: "/honors", label: "荣誉" },
      { key: "grudges", href: "/grudges", label: "恩怨" },
    ],
  },
});

export function hubNav(hub, active, statuses = {}) {
  const config = HUB_NAV[hub];
  if (!config) return null;
  const map = statuses && typeof statuses === "object" ? statuses : {};
  const nav = el("nav", {
    class: "hub-tabs",
    "aria-label": `${config.label}页面导航`,
  });
  for (const item of config.items) {
    const isActive = item.key === active;
    const link = el(
      "a",
      {
        href: item.href,
        class: `hub-tab${isActive ? " active" : ""}`,
        "aria-current": isActive ? "page" : undefined,
      },
      el("span", { class: "hub-tab-label" }, item.label),
    );
    const metaText = map[item.key] ? String(map[item.key]) : "";
    link.append(
      el(
        "span",
        { class: "hub-tab-meta", "data-hub-meta": item.key },
        metaText,
      ),
    );
    nav.append(link);
  }
  return nav;
}

export function updateHubNav(nav, statuses = {}) {
  if (!nav || !statuses || typeof statuses !== "object") return;
  for (const [key, value] of Object.entries(statuses)) {
    const node = nav.querySelector(`[data-hub-meta="${key}"]`);
    if (node) node.textContent = value ? String(value) : "";
  }
}

/** 本期三页签的状态/数量，全部由 period 状态推导（可选 info 提供人数）。 */
export function periodHubStatuses(periodStatus, info = {}) {
  const onBoard = info.onBoardCount;
  const roster = info.rosterCount;
  const picks =
    info.picksMade !== undefined && info.picksMade !== null
      ? Number(info.picksMade)
      : null;
  const matches =
    info.matchCount !== undefined && info.matchCount !== null
      ? Number(info.matchCount)
      : null;
  const attendance = {
    idle: "未发车",
    boarding:
      onBoard !== undefined && onBoard !== null
        ? `上车 ${onBoard}/16`
        : "已发车",
    closed:
      roster !== undefined && roster !== null
        ? `名单 ${roster}/20`
        : "已关车门",
    drafting: "已关车门",
    drafted: "已关车门",
    settled: "已结算",
  }[periodStatus] || "未开启";
  const draft = {
    idle: "未开始",
    boarding: "未开始",
    closed: "待开始",
    drafting:
      picks !== null && Number.isFinite(picks) ? `进行中 ${picks}/16` : "进行中",
    drafted: "已完成",
    settled: "已完成",
  }[periodStatus] || "未开始";
  const bracket = {
    drafted: matches !== null && Number.isFinite(matches) ? `${matches} 场` : "已生成",
    settled:
      matches !== null && Number.isFinite(matches)
        ? `${matches} 场 · 已结算`
        : "已结算",
  }[periodStatus] || "待生成";
  return { period: attendance, draft, bracket };
}

/** 榜单两页签的状态/数量。 */
export function standingsHubStatuses(seasonStatus, standingsData = null, fallbackCount = null) {
  const publicLabel =
    {
      signup: "报名中",
      score_public: "公示中",
      score_locked: "已锁定",
      captain_vote: "已锁定",
      captains_set: "已结束",
      ongoing: "已结束",
      finished: "已结束",
      ended_early: "已结束",
    }[seasonStatus] || "未开始";
  let rankLabel = "";
  if (standingsData && Array.isArray(standingsData.rows)) {
    const kind = standingsData.status === "provisional" ? "暂定榜" : "正式榜";
    rankLabel = `${kind} ${standingsData.rows.length} 人`;
  } else if (fallbackCount !== null && fallbackCount !== undefined) {
    rankLabel = `${fallbackCount} 人`;
  }
  return { scoreboard: publicLabel, standings: rankLabel };
}

/** 荣誉/恩怨两页签。 */
export function honorsHubStatuses(honorsData = null, grudgesData = null) {
  let honorsLabel = "暂无已结算";
  if (honorsData) {
    const settled = Number(honorsData.settled_periods || 0);
    honorsLabel = settled > 0 ? `已结算 ${settled} 期` : "暂无已结算";
  }
  let grudgesLabel = "";
  if (grudgesData) {
    const g = Array.isArray(grudgesData.grudges) ? grudgesData.grudges.length : 0;
    const b = Array.isArray(grudgesData.bonds) ? grudgesData.bonds.length : 0;
    grudgesLabel = `恩怨 ${g} · 羁绊 ${b}`;
  }
  return { honors: honorsLabel, grudges: grudgesLabel };
}

/** 统一页面头部：短标题 + 二级页签 + 折叠规则说明。 */
export function hubPageHeader({ title, subtitle = "", rule = "", nav = null }) {
  const wrap = el("div", { class: "hub-header" });
  wrap.append(pageHeading(title, subtitle));
  if (nav) wrap.append(nav);
  if (rule) {
    wrap.append(
      el(
        "details",
        { class: "rule-fold page-rule-fold" },
        el("summary", null, "查看规则与说明"),
        el("p", { class: "meta" }, rule),
      ),
    );
  }
  return wrap;
}
