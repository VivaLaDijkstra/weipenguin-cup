// 微企鹅杯 S1 · 前端骨架（Vite + 原生 JS 单页，无框架）
// 页面模块、轮询与服务器时钟工具在后续阶段接入；这里先提供路由表与最小渲染。

export const APP_TITLE = "微企鹅杯";
export const FOOTER_NOTICE = "群友自己玩的，纯图个乐 · 不收费 · 不发奖";

// SPA 路由表：精确匹配；带 prefix: true 的条目匹配其子路径（如 /report/:id、/ops/*）。
export const ROUTES = {
  "/": { title: "赛事大厅" },
  "/signup": { title: "报名" },
  "/login": { title: "登录" },
  "/me": { title: "我的报名" },
  "/scoreboard": { title: "分数公示与异议" },
  "/vote": { title: "投票选话事人" },
  "/period": { title: "本期出勤" },
  "/draft": { title: "选人页" },
  "/bracket": { title: "分组与对阵" },
  "/standings": { title: "排行榜" },
  "/report": { title: "单局战报", prefix: true },
  "/grudges": { title: "恩怨板" },
  "/honors": { title: "荣誉与名人堂" },
  "/ops": { title: "运营台", prefix: true },
};

const NAV_ITEMS = [
  ["/", "大厅"],
  ["/vote", "投票"],
  ["/period", "本期"],
  ["/draft", "选人"],
  ["/bracket", "对阵"],
  ["/standings", "排行榜"],
  ["/grudges", "恩怨板"],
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

function makeLink(href, label) {
  const a = document.createElement("a");
  a.href = href;
  a.textContent = label;
  return a;
}

export function render(root, pathname) {
  const matched = matchRoute(pathname);
  root.replaceChildren();

  const header = document.createElement("header");
  const h1 = document.createElement("h1");
  h1.textContent = `${APP_TITLE} · S1`;
  header.append(h1);

  const nav = document.createElement("nav");
  for (const [href, label] of NAV_ITEMS) {
    nav.append(makeLink(href, label));
  }
  header.append(nav);

  const main = document.createElement("main");
  const h2 = document.createElement("h2");
  h2.textContent = matched ? matched.route.title : "页面不存在";
  main.append(h2);
  if (!matched) {
    main.append(makeLink("/", "返回赛事大厅"));
  } else {
    const p = document.createElement("p");
    p.textContent = "页面建设中。";
    main.append(p);
  }

  const footer = document.createElement("footer");
  footer.textContent = FOOTER_NOTICE;

  root.append(header, main, footer);
}

function boot() {
  const root = document.getElementById("app");
  if (root) render(root, window.location.pathname);
}

if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot, { once: true });
  } else {
    boot();
  }
  window.addEventListener("popstate", boot);
}
