import test from "node:test";
import assert from "node:assert/strict";

import { ApiError, defaultCodeForStatus, defaultDetailForStatus, errorMessage, parseErrorBody } from "./api.js";

test("parseErrorBody 解析扁平与嵌套错误体", () => {
  assert.deepEqual(parseErrorBody({ detail: "昵称或密码错误", code: "unauthorized" }, 401), {
    detail: "昵称或密码错误",
    code: "unauthorized",
  });
  assert.deepEqual(
    parseErrorBody({ detail: { detail: "该昵称已被使用，请换一个", code: "state_conflict" } }, 409),
    { detail: "该昵称已被使用，请换一个", code: "state_conflict" },
  );
  assert.deepEqual(parseErrorBody({ detail: "仅报名者可投票" }, 401), {
    detail: "仅报名者可投票",
    code: "unauthorized",
  });
  assert.deepEqual(parseErrorBody("纯文本错误", 400), { detail: "纯文本错误", code: "bad_request" });
  assert.deepEqual(parseErrorBody("<html>502 Bad Gateway</html>", 502), {
    detail: "请求失败",
    code: "error",
  });
  assert.deepEqual(parseErrorBody(null, 429), {
    detail: "请求过于频繁，请稍后再试",
    code: "rate_limited",
  });
  assert.deepEqual(parseErrorBody({ detail: [{ msg: "Field required" }] }, 400), {
    detail: "请求参数不合法：Field required",
    code: "bad_request",
  });
});

test("默认错误文案与 code 与后端一致", () => {
  assert.equal(defaultDetailForStatus(401), "未登录或未报名");
  assert.equal(defaultDetailForStatus(409), "状态冲突，请刷新后重试");
  assert.equal(defaultDetailForStatus(413), "内容过大");
  assert.equal(defaultDetailForStatus(999), "请求失败");
  assert.equal(defaultCodeForStatus(409), "state_conflict");
  assert.equal(defaultCodeForStatus(429), "rate_limited");
  assert.equal(defaultCodeForStatus(999), "error");
});

test("errorMessage 提取 ApiError 或兜底", () => {
  assert.equal(errorMessage(new ApiError("请填写参赛昵称", { status: 400, code: "validation_error" })), "请填写参赛昵称");
  assert.equal(errorMessage(new Error("boom")), "boom");
  assert.equal(errorMessage(null), "操作失败，请稍后重试");
});
