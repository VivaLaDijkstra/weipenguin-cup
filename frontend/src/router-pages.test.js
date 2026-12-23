import test from "node:test";
import assert from "node:assert/strict";

import { NAV_ITEMS, ROUTES, matchRoute } from "./router.js";
import { PAGES } from "./pages/index.js";

test("顶部导航包含首页 / 报名 / 公示 / 投票 / 本期 / 选人 / 对阵 / 我的", () => {
  assert.deepEqual(NAV_ITEMS, [
    ["/", "首页"],
    ["/signup", "报名"],
    ["/scoreboard", "公示"],
    ["/vote", "投票"],
    ["/period", "本期"],
    ["/draft", "选人"],
    ["/bracket", "对阵"],
    ["/me", "我的"],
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

test("P5 路由 /honors 注册了页面渲染器", () => {
  assert.equal(ROUTES["/honors"].title, "荣誉与名人堂");
  assert.equal(ROUTES["/honors"].page, "honors");
  assert.equal(typeof PAGES.honors, "function", "/honors 的页面渲染器未实现");
});

test("未实现的 P5+ 路由仍保留标题且不会误指向已实现页面", () => {
  for (const path of ["/ops"]) {
    assert.ok(ROUTES[path], `缺少路由 ${path}`);
    assert.ok(!ROUTES[path].page, `${path} 不应绑定到已实现页面`);
  }
});
