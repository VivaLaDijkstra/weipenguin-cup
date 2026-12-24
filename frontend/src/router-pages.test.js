import test from "node:test";
import assert from "node:assert/strict";

import { NAV_ITEMS, NAV_MORE_ITEMS, ROUTES, matchRoute } from "./router.js";
import { PAGES } from "./pages/index.js";

test("顶部主导航收敛为大盘入口，阶段流程入口收进更多", () => {
  assert.deepEqual(NAV_ITEMS, [
    ["/", "首页"],
    ["/standings", "排行榜"],
    ["/honors", "荣誉与名人堂"],
    ["/grudges", "恩怨板"],
  ]);
  assert.deepEqual(NAV_MORE_ITEMS, [
    ["/signup", "报名"],
    ["/scoreboard", "分数公示"],
    ["/vote", "投票选话事人"],
    ["/period", "本期出勤"],
    ["/draft", "选人页"],
    ["/bracket", "分组与对阵"],
  ]);
});

test("P1 路由都注册了页面渲染器", () => {
  const p1Paths = ["/", "/signup", "/login", "/me", "/scoreboard", "/vote"];
  for (const path of p1Paths) {
    const pageKey = ROUTES[path].page;
    assert.ok(pageKey, `${path} 缺少 page 字段`);
    assert.equal(typeof PAGES[pageKey], "function", `${path} 的页面渲染器未实现`);
  }
});

test("P2 路由 /period 与 /draft 注册了页面渲染器", () => {
  assert.equal(ROUTES["/period"].title, "本期出勤");
  assert.equal(ROUTES["/period"].page, "period");
  assert.equal(typeof PAGES.period, "function", "/period 的页面渲染器未实现");
  assert.equal(ROUTES["/draft"].title, "选人页");
  assert.equal(ROUTES["/draft"].page, "draft");
  assert.equal(typeof PAGES.draft, "function", "/draft 的页面渲染器未实现");
});

test("P3 路由 /bracket 注册了页面渲染器", () => {
  assert.equal(ROUTES["/bracket"].title, "分组与对阵");
  assert.equal(ROUTES["/bracket"].page, "bracket");
  assert.equal(typeof PAGES.bracket, "function", "/bracket 的页面渲染器未实现");
});

test("P4 路由 /standings /grudges /report 注册了页面渲染器", () => {
  assert.equal(ROUTES["/standings"].title, "排行榜");
  assert.equal(ROUTES["/standings"].page, "standings");
  assert.equal(typeof PAGES.standings, "function", "/standings 的页面渲染器未实现");
  assert.equal(ROUTES["/grudges"].title, "恩怨板");
  assert.equal(ROUTES["/grudges"].page, "grudges");
  assert.equal(typeof PAGES.grudges, "function", "/grudges 的页面渲染器未实现");
  assert.equal(ROUTES["/report"].title, "单局战报");
  assert.equal(ROUTES["/report"].prefix, true);
  assert.equal(ROUTES["/report"].page, "report");
  assert.equal(typeof PAGES.report, "function", "/report 的页面渲染器未实现");

  const matched = matchRoute("/report/42");
  assert.equal(matched.pattern, "/report");
  assert.equal(matched.params.rest, "42");
  assert.equal(matched.route.page, "report");
});

test("P5 路由 /honors 与 /ops 注册了页面渲染器", () => {
  assert.equal(ROUTES["/honors"].title, "荣誉与名人堂");
  assert.equal(ROUTES["/honors"].page, "honors");
  assert.equal(typeof PAGES.honors, "function", "/honors 的页面渲染器未实现");

  assert.equal(ROUTES["/ops"].title, "运营台");
  assert.equal(ROUTES["/ops"].prefix, true);
  assert.equal(ROUTES["/ops"].page, "ops");
  assert.equal(typeof PAGES.ops, "function", "/ops 的页面渲染器未实现");
  const opsMatched = matchRoute("/ops/season");
  assert.equal(opsMatched.pattern, "/ops");
  assert.equal(opsMatched.route.page, "ops");
});

test("全部已声明路由都绑定到已实现的页面渲染器", () => {
  for (const [path, route] of Object.entries(ROUTES)) {
    assert.ok(route.page, `${path} 缺少 page 字段`);
    assert.equal(typeof PAGES[route.page], "function", `${path} 的页面渲染器未实现`);
  }
});
