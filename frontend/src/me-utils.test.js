import test from "node:test";
import assert from "node:assert/strict";

import { accountSuccessMessage } from "./me-utils.js";

test("accountSuccessMessage：报名成功 / 保存成功 / 无状态", () => {
  const welcome = accountSuccessMessage("?welcome=1", "小明");
  assert.match(welcome, /^报名成功！/);
  assert.match(welcome, /「小明」/);
  assert.match(welcome, /参赛昵称提交后不可修改/);

  const welcomeNoName = accountSuccessMessage("welcome=1");
  assert.match(welcomeNoName, /^报名成功！/);
  assert.doesNotMatch(welcomeNoName, /「」/);

  assert.equal(accountSuccessMessage("?saved=1", "小明"), "资料已保存。");
  assert.equal(accountSuccessMessage("", "小明"), "");
  assert.equal(accountSuccessMessage("?foo=1", "小明"), "");
  assert.equal(accountSuccessMessage("?welcome=0", "小明"), "");
  assert.equal(accountSuccessMessage(null, "小明"), "");
});
