// 路由表与路径工具（纯函数，无 DOM 依赖，可在 node --test 中直接导入）。

export const APP_TITLE = "微企鹅杯";
export const FOOTER_NOTICE = "群友自己玩的，纯图个乐 · 不收费 · 不发奖";

// SPA 路由表：精确匹配；带 prefix: true 的条目匹配其子路径（如 /report/:id、/ops/*）。
// page 字段对应 src/pages/index.js 中的页面渲染器；未实现的页面渲染「页面建设中」。
export const ROUTES = {
  "/": { title: "赛事大厅", page: "home" },
  "/signup": { title: "报名", page: "signup" },
  "/login": { title: "登录", page: "login" },
  "/me": { title: "我的报名", page: "me" },
  "/scoreboard": { title: "分数公示与异议", page: "scoreboard" },
  "/vote": { title: "投票选话事人", page: "vote" },
  "/period": { title: "本期出勤", page: "period" },
  "/draft": { title: "选人页", page: "draft" },
  "/bracket": { title: "分组与对阵", page: "bracket" },
  "/standings": { title: "排行榜", page: "standings" },
  "/report": { title: "单局战报", prefix: true, page: "report" },
  "/grudges": { title: "恩怨板", page: "grudges" },
  "/honors": { title: "荣誉与名人堂", page: "honors" },
  "/ops": { title: "运营台", prefix: true, page: "ops" },
};

// 顶部导航：玩家侧入口（登录/退出由 main.js 按会话状态追加）。
export const NAV_ITEMS = [
  ["/", "首页"],
  ["/standings", "排行榜"],
  ["/honors", "荣誉与名人堂"],
  ["/grudges", "恩怨板"],
];

// 次级流程入口收进「更多」，避免顶部导航把每个阶段页面平铺成同等权重。
export const NAV_MORE_ITEMS = [
  ["/signup", "报名"],
  ["/scoreboard", "分数公示"],
  ["/vote", "投票选话事人"],
  ["/period", "本期出勤"],
  ["/draft", "选人页"],
  ["/bracket", "分组与对阵"],
];

export function normalizePath(pathname) {
  if (!pathname) return "/";
  const raw = String(pathname).split("?")[0].split("#")[0];
  const trimmed = raw.replace(/\/+$/, "");
  return trimmed === "" ? "/" : trimmed;
}

export function matchRoute(pathname, table = ROUTES) {
  const path = normalizePath(pathname);
  if (Object.prototype.hasOwnProperty.call(table, path)) {
    return { pattern: path, route: table[path], params: {} };
  }
  let best = null;
  for (const [pattern, route] of Object.entries(table)) {
    if (route.prefix && path.startsWith(`${pattern}/`)) {
      if (!best || pattern.length > best.pattern.length) {
        best = { pattern, route, params: { rest: path.slice(pattern.length + 1) } };
      }
    }
  }
  return best;
}
