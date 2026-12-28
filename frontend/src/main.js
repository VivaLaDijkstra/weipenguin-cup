// 微企鹅杯 S1 · 前端单页（Vite + 原生 JS，无框架、无外部依赖）
// 路由表在 router.js；页面渲染器在 pages/；这里负责外壳（导航/页脚/login 状态）、
// 会话刷新、SPA 导航与页面清理（轮询定时器等）。

import {
  APP_TITLE,
  FOOTER_NOTICE,
  NAV_ITEMS,
  ROUTES,
  matchRoute,
  normalizePath,
} from "./router.js";
import { el } from "./dom.js";
import { api, ApiError, errorMessage } from "./api.js";
import { loadErrorNode } from "./components.js";
import { PAGES } from "./pages/index.js";

export { APP_TITLE, FOOTER_NOTICE, ROUTES, matchRoute, normalizePath };

// 当前玩家会话（GET /api/me 的响应；未登录为 null）。nav 与页面共享。
export const session = { player: null };

let appRoot = null;
let activeCleanup = null;
let pendingFlash = null;
let renderToken = 0;

export async function refreshSession() {
  try {
    const me = await api.get("/api/me");
    session.player = me && typeof me === "object" ? me : null;
    return session.player;
  } catch (err) {
    if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
      session.player = null;
      return null;
    }
    throw err;
  }
}

export function flash(message, kind = "ok") {
  pendingFlash = { message, kind };
}

/** 保留 query 的站内导航目标（去 hash；路径部分仍归一化）。 */
export function navigationTarget(path) {
  const raw = String(path === undefined || path === null ? "/" : path);
  const noHash = raw.split("#")[0];
  const qIndex = noHash.indexOf("?");
  const pathPart = qIndex >= 0 ? noHash.slice(0, qIndex) : noHash;
  const search = qIndex >= 0 ? noHash.slice(qIndex + 1) : "";
  const normalized = normalizePath(pathPart);
  return search ? `${normalized}?${search}` : normalized;
}

export function navigate(path, { replace = false } = {}) {
  if (typeof window === "undefined") return Promise.resolve();
  const target = navigationTarget(path);
  if (replace) window.history.replaceState({}, "", target);
  else window.history.pushState({}, "", target);
  return render(appRoot, target);
}

export function reload() {
  const target =
    typeof window !== "undefined"
      ? navigationTarget(`${window.location.pathname}${window.location.search}`)
      : "/";
  return render(appRoot, target);
}

async function handleLogout() {
  if (
    typeof window !== "undefined" &&
    typeof window.confirm === "function" &&
    !window.confirm("确定退出登录吗？")
  ) {
    return;
  }
  try {
    await api.post("/api/logout");
  } catch (err) {
    if (!(err instanceof ApiError && err.status === 401)) {
      flash(errorMessage(err), "error");
      await navigate("/");
      return;
    }
  }
  session.player = null;
  flash("已退出登录。", "ok");
  await navigate("/", { replace: true });
}

function buildAuth(path) {
  const box = el("div", { class: "header-auth" });
  if (session.player) {
    const nickname = session.player.nickname || "我的";
    box.append(
      el(
        "a",
        {
          href: "/me",
          class: `header-user${path === "/me" ? " active" : ""}`,
          title: "我的报名",
          "aria-current": path === "/me" ? "page" : undefined,
        },
        el("span", { class: "header-user-label" }, "我的"),
        el("strong", { class: "header-user-name" }, nickname),
      ),
      el(
        "button",
        { type: "button", class: "btn btn-ghost btn-small header-logout", onclick: handleLogout },
        "退出",
      ),
    );
  } else {
    const active = path === "/login";
    box.append(
      el(
        "a",
        {
          href: "/login",
          class: "btn btn-primary btn-small header-login",
          "aria-current": active ? "page" : undefined,
        },
        "登录",
      ),
    );
  }
  return box;
}

/** 顶部「本期」优先落点：选人中直达选人，选人完成/赛后直达对阵与战报，其余回出勤页。 */
export function periodNavHref(seasonState) {
  const seasonStatus = seasonState ? seasonState.status : null;
  if (seasonStatus === "finished" || seasonStatus === "ended_early") return "/bracket";
  const periodStatus =
    seasonState && seasonState.period ? seasonState.period.status : null;
  if (periodStatus === "drafting") return "/draft";
  if (periodStatus === "drafted" || periodStatus === "settled") return "/bracket";
  return "/period";
}

function buildHeader(path, preferredPeriodHref = "/period") {
  const header = el("header");
  const inner = el("div", { class: "header-inner" });
  inner.append(
    el(
      "h1",
      { class: "brand" },
      el(
        "a",
        { href: "/" },
        el("img", { class: "brand-logo", src: "/penguin.png", alt: "" }),
        el("span", { class: "brand-name" }, APP_TITLE),
        el("span", { class: "brand-season" }, "S1"),
      ),
    ),
  );
  // 登录/账号放在顶部右侧主操作区，优先于导航（不再是导航最后一项）
  inner.append(buildAuth(path));

  const nav = el("nav", { "aria-label": "主导航" });
  // 一级导航按用户任务分组：本期承载出勤/选人/对阵/战报，榜单承载公示/排行，荣誉承载荣誉/恩怨。
  const navActiveFor = (href) => {
    if (href === "/") return path === "/";
    if (href === "/period") {
      return (
        path === "/period" ||
        path === "/draft" ||
        path === "/bracket" ||
        path.startsWith("/report/")
      );
    }
    if (href === "/standings") {
      return path === "/standings" || path === "/scoreboard";
    }
    if (href === "/honors") {
      return path === "/honors" || path === "/grudges";
    }
    return path === href || (href !== "/" && path.startsWith(`${href}/`));
  };
  for (const [navHref, label] of NAV_ITEMS) {
    const href = navHref === "/period" ? preferredPeriodHref : navHref;
    const active = navActiveFor(navHref);
    nav.append(
      el(
        "a",
        {
          href,
          class: active ? "active" : undefined,
          "aria-current": active ? "page" : undefined,
        },
        label,
      ),
    );
  }
  inner.append(nav);
  header.append(inner);
  return header;
}

function showNotFound(view) {
  view.replaceChildren(
    el("h2", null, "页面不存在"),
    el("p", null, "你访问的页面不存在。"),
    el("p", null, el("a", { href: "/" }, "返回赛事大厅")),
  );
}

function showPlaceholder(view, title) {
  view.replaceChildren(
    el("h2", null, title),
    el("p", { class: "loading" }, "页面建设中，请稍后再来。"),
    el("p", null, el("a", { href: "/" }, "返回赛事大厅")),
  );
}

/**
 * Render a full page for `pathname` into `root`.
 * Stops the previous page's cleanup (poll timers / listeners) first.
 */
export async function render(root, pathname) {
  if (!root) return;
  appRoot = root;
  const token = ++renderToken;

  if (activeCleanup) {
    const cleanup = activeCleanup;
    activeCleanup = null;
    try {
      cleanup();
    } catch (_err) {
      /* ignore cleanup errors */
    }
  }

  const target = String(pathname === undefined || pathname === null ? "/" : pathname);
  const queryIndex = target.indexOf("?");
  const search = queryIndex >= 0 ? target.slice(queryIndex).split("#")[0] : "";
  const path = normalizePath(target);
  const [, seasonState] = await Promise.all([
    refreshSession().catch(() => {}),
    api.get("/api/season").catch(() => null),
  ]);
  if (token !== renderToken) return;

  // SPA 路由切换回到页面顶部，避免沿用上一页滚动位置（成功横幅/标题被卷走）。
  if (typeof window !== "undefined" && typeof window.scrollTo === "function") {
    window.scrollTo(0, 0);
  }

  const matched = matchRoute(path);
  const header = buildHeader(path, periodNavHref(seasonState));
  const main = el("main");

  if (pendingFlash) {
    const { message, kind } = pendingFlash;
    pendingFlash = null;
    main.append(
      el(
        "div",
        { class: `notice notice-${kind}`, role: kind === "error" ? "alert" : "status" },
        message,
      ),
    );
  }

  const view = el("div", { class: `page${matched && matched.route.page ? ` page-${matched.route.page}` : ""}` });
  main.append(view);
  const footer = el("footer", null, el("p", { class: "footer-notice" }, FOOTER_NOTICE));
  root.replaceChildren(header, main, footer);

  if (typeof document !== "undefined") {
    document.title = matched
      ? `${matched.route.title} · ${APP_TITLE} · S1`
      : `页面不存在 · ${APP_TITLE} · S1`;
  }

  if (!matched) {
    showNotFound(view);
    return;
  }
  const renderer = matched.route.page ? PAGES[matched.route.page] : null;
  if (!renderer) {
    showPlaceholder(view, matched.route.title);
    return;
  }

  const ctx = {
    pathname: path,
    search,
    params: matched.params,
    session,
    navigate,
    reload,
    flash,
    refreshSession,
  };

  let result;
  try {
    result = renderer(view, ctx);
  } catch (err) {
    view.replaceChildren(loadErrorNode(err, () => reload()));
    return;
  }

  Promise.resolve(result)
    .then((cleanup) => {
      if (typeof cleanup !== "function") return;
      if (token !== renderToken) {
        try {
          cleanup();
        } catch (_err) {
          /* ignore */
        }
      } else {
        activeCleanup = cleanup;
      }
    })
    .catch((err) => {
      if (token === renderToken) {
        view.replaceChildren(loadErrorNode(err, () => reload()));
      }
    });
}

function onLinkClick(ev) {
  if (ev.defaultPrevented || ev.button !== 0) return;
  if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
  const target = ev.target;
  const anchor = target && typeof target.closest === "function" ? target.closest("a[href]") : null;
  if (!anchor) return;
  if (anchor.target && anchor.target !== "_self") return;
  if (anchor.hasAttribute("download")) return;
  const href = anchor.getAttribute("href");
  if (!href || !href.startsWith("/") || href.startsWith("//")) return;
  ev.preventDefault();
  navigate(href);
}

function boot() {
  const root = document.getElementById("app");
  if (!root) return;
  appRoot = root;
  root.addEventListener("click", onLinkClick);
  window.addEventListener("popstate", () => {
    render(
      root,
      navigationTarget(`${window.location.pathname}${window.location.search}`),
    );
  });
  render(
    root,
    navigationTarget(`${window.location.pathname}${window.location.search}`),
  );
}

if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot, { once: true });
  } else {
    boot();
  }
}
