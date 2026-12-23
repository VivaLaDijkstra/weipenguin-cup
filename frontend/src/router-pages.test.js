import test from "node:test";
import assert from "node:assert/strict";

import { NAV_ITEMS, ROUTES } from "./router.js";
import { PAGES } from "./pages/index.js";

test("顶部导航包含首页 / 报名 / 公示 / 投票 / 我的", () => {
  assert.deepEqual(NAV_ITEMS, [
    ["/", "首页"],
    ["/signup", "报名"],
    ["/scoreboard", "公示"],
    ["/vote", "投票"],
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

test("未实现的 P2+ 路由仍保留标题且不会误指向 P1 页面", () => {
  for (const path of ["/period", "/draft", "/bracket", "/standings", "/grudges", "/honors", "/ops", "/report"]) {
    assert.ok(ROUTES[path], `缺少路由 ${path}`);
    assert.ok(!ROUTES[path].page, `${path} 不应绑定到 P1 页面`);
  }
});
