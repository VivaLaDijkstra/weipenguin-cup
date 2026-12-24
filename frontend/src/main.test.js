import test from "node:test";
import assert from "node:assert/strict";

import { FOOTER_NOTICE, ROUTES, matchRoute, navigationTarget, normalizePath } from "./main.js";

test("normalizePath 去掉查询串、锚点与结尾斜杠", () => {
  assert.equal(normalizePath(""), "/");
  assert.equal(normalizePath("/vote/?x=1#top"), "/vote");
  assert.equal(normalizePath("/period/"), "/period");
  assert.equal(normalizePath("/"), "/");
});

test("matchRoute 精确匹配路由表", () => {
  const matched = matchRoute("/standings");
  assert.equal(matched.pattern, "/standings");
  assert.equal(matched.route.title, "排行榜");
});

test("matchRoute 支持前缀路由", () => {
  const report = matchRoute("/report/12");
  assert.equal(report.pattern, "/report");
  assert.equal(report.route.title, "单局战报");
  assert.equal(report.params.rest, "12");

  const ops = matchRoute("/ops/season");
  assert.equal(ops.pattern, "/ops");
});

test("matchRoute 未知路径返回 null", () => {
  assert.equal(matchRoute("/no-such-page"), null);
});

test("路由表覆盖 SPA 全部入口且声明固定文案", () => {
  const paths = [
    "/",
    "/signup",
    "/login",
    "/me",
    "/scoreboard",
    "/vote",
    "/period",
    "/draft",
    "/bracket",
    "/standings",
    "/grudges",
    "/honors",
    "/ops",
  ];
  for (const path of paths) {
    assert.ok(ROUTES[path], `缺少路由 ${path}`);
  }
  assert.equal(FOOTER_NOTICE, "群友自己玩的，纯图个乐 · 不收费 · 不发奖");
});


test("navigationTarget 保留 query 并去掉 hash/尾斜杠", () => {
  assert.equal(navigationTarget("/standings?period=1&track=captain"), "/standings?period=1&track=captain");
  assert.equal(navigationTarget("/standings/?period=2#top"), "/standings?period=2");
  assert.equal(navigationTarget("/vote/"), "/vote");
  assert.equal(navigationTarget(""), "/");
});

test("顶部「本期」落点随当前期次状态优先到选人/对阵，其余回出勤", () => {
  // 动态导入避免与 shell 测试重复初始化。
  return import("./main.js").then(({ periodNavHref }) => {
    assert.equal(periodNavHref(null), "/period");
    assert.equal(periodNavHref({ status: "signup", period: null }), "/period");
    assert.equal(periodNavHref({ status: "ongoing", period: { status: "boarding" } }), "/period");
    assert.equal(periodNavHref({ status: "ongoing", period: { status: "drafting" } }), "/draft");
    assert.equal(periodNavHref({ status: "ongoing", period: { status: "drafted" } }), "/bracket");
    assert.equal(periodNavHref({ status: "ongoing", period: { status: "settled" } }), "/bracket");
    assert.equal(periodNavHref({ status: "finished", period: { status: "settled" } }), "/bracket");
    assert.equal(periodNavHref({ status: "ended_early", period: null }), "/bracket");
    assert.equal(periodNavHref({ status: "ended_early", period: { status: "drafting" } }), "/bracket");
  });
});
