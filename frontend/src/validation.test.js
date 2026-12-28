import test from "node:test";
import assert from "node:assert/strict";

import {
  charLength,
  clean,
  firstErrorMessage,
  validateDisputeForm,
  validateImageFile,
  validateIntro,
  validateLoginForm,
  validateMeForm,
  validateMmr,
  validateNickname,
  validateOptionalAttachmentForm,
  validateOptionalNote,
  validatePassword,
  validatePositions,
  validateRelationSteamIds,
  validateReportForm,
  validateReportNote,
  validateSignupForm,
  validateSteamFriendCode,
} from "./validation.js";

test("clean 去首尾空白并压缩连续空白；charLength 按码点计数", () => {
  assert.equal(clean("  小明   大  剑 "), "小明 大 剑");
  assert.equal(clean(null), "");
  assert.equal(charLength("微企鹅"), 3);
  assert.equal(charLength("😀"), 1);
});

test("参赛昵称校验", () => {
  assert.equal(validateNickname("").error, "请填写参赛昵称");
  assert.equal(validateNickname("   ").error, "请填写参赛昵称");
  assert.equal(validateNickname(null).error, "请填写参赛昵称");
  assert.equal(validateNickname("  小 明 ").value, "小 明");
  assert.equal(validateNickname("a".repeat(32)).error, "");
  assert.equal(validateNickname("a".repeat(33)).error, "参赛昵称最多 32 字");
});

test("登录密码校验（镜像后端 6–32 位、不许全空白）", () => {
  assert.equal(validatePassword("").error, "请填写登录密码");
  assert.equal(validatePassword(undefined).error, "请填写登录密码");
  assert.equal(validatePassword("12345").error, "登录密码至少 6 位");
  assert.equal(validatePassword("123456").error, "");
  assert.equal(validatePassword("      ").error, "登录密码不能全为空白");
  assert.equal(validatePassword("a".repeat(32)).error, "");
  assert.equal(validatePassword("a".repeat(33)).error, "登录密码最多 32 位");
});

test("MMR 校验", () => {
  assert.equal(validateMmr("").error, "请填写天梯分（MMR）");
  assert.equal(validateMmr(null).error, "请填写天梯分（MMR）");
  assert.equal(validateMmr("abc").error, "天梯分（MMR）必须是整数");
  assert.equal(validateMmr("4850.5").error, "天梯分（MMR）必须是整数");
  assert.equal(validateMmr("-5").error, "天梯分（MMR）必须是整数");
  assert.equal(validateMmr(0).error, "天梯分（MMR）需在 1–20000 之间");
  assert.equal(validateMmr(20001).error, "天梯分（MMR）需在 1–20000 之间");
  assert.deepEqual(validateMmr(" 4850 "), { value: 4850, error: "" });
  assert.deepEqual(validateMmr(4850), { value: 4850, error: "" });
});

test("Steam 好友代码校验", () => {
  assert.equal(validateSteamFriendCode(null).error, "请填写 Steam 好友代码");
  assert.equal(validateSteamFriendCode("").error, "Steam 好友代码需为 5–20 位数字");
  assert.equal(validateSteamFriendCode("1234").error, "Steam 好友代码需为 5–20 位数字");
  assert.equal(validateSteamFriendCode("abcde").error, "Steam 好友代码需为 5–20 位数字");
  assert.equal(validateSteamFriendCode("1".repeat(21)).error, "Steam 好友代码需为 5–20 位数字");
  assert.equal(validateSteamFriendCode("12345").error, "");
  assert.equal(validateSteamFriendCode(" 1234567890 ").value, "1234567890");
});

test("常打位置校验", () => {
  assert.equal(validatePositions([]).error, "请至少选择 1 个常打位置");
  assert.equal(validatePositions(null).error, "常打位置格式不正确");
  assert.equal(validatePositions([0]).error, "常打位置只能选择 1–5 号位");
  assert.equal(validatePositions([6]).error, "常打位置只能选择 1–5 号位");
  assert.deepEqual(validatePositions(["3", 1, 3]), { value: [1, 3], error: "" });
});

test("自我介绍校验", () => {
  assert.equal(validateIntro("  hello   world ").value, "hello world");
  assert.equal(validateIntro(null).value, "");
  assert.equal(validateIntro("字".repeat(120)).error, "");
  assert.equal(validateIntro("字".repeat(121)).error, "自我介绍最多 120 字");
});

test("关系 Steam 好友代码校验（≤2、不重复、不自指、不跨类）", () => {
  assert.deepEqual(validateRelationSteamIds(["", "  "], { kind: "ally" }), { value: [], error: "" });
  assert.equal(
    validateRelationSteamIds(["11111", "11111"], { kind: "ally" }).error,
    "战友不能重复填写同一人",
  );
  assert.equal(
    validateRelationSteamIds(["12345"], { kind: "ally", ownSteamCode: "12345" }).error,
    "不能把自己填为战友或宿敌",
  );
  assert.equal(
    validateRelationSteamIds(["67890"], { kind: "rival", forbidden: ["67890"] }).error,
    "同一人不能同时填为战友和宿敌",
  );
  assert.equal(
    validateRelationSteamIds(["11111", "22222", "33333"], { kind: "rival" }).error,
    "宿敌最多填写 2 位",
  );
  assert.equal(
    validateRelationSteamIds(["1234"], { kind: "ally" }).error,
    "战友 Steam 好友代码需为 5–20 位数字",
  );
  assert.equal(
    validateRelationSteamIds(["abcde"], { kind: "rival" }).error,
    "宿敌 Steam 好友代码需为 5–20 位数字",
  );
  assert.equal(
    validateRelationSteamIds([12345], { kind: "ally" }).error,
    "战友 Steam 好友代码格式不正确",
  );
  assert.equal(
    validateRelationSteamIds("11111", { kind: "ally" }).error,
    "战友必须是 Steam 好友代码列表",
  );
  assert.deepEqual(validateRelationSteamIds([" 11111 ", "22222"], { kind: "rival" }), {
    value: ["11111", "22222"],
    error: "",
  });
});

test("validateSignupForm 完整校验与 payload 归一化", () => {
  const ok = validateSignupForm({
    nickname: "  小 明 ",
    password: "secret1",
    password_confirm: "secret1",
    nicknameConfirmed: true,
    mmr: "4850",
    steam_friend_code: "123456789",
    positions: [1, 3],
    allies: [" 11111222223 ", ""],
    rivals: ["22222333334", "33333444445"],
    intro: "  你好   世界 ",
    willing_captain: true,
  });
  assert.equal(ok.ok, true);
  assert.deepEqual(ok.errors, {});
  assert.deepEqual(ok.payload, {
    nickname: "小 明",
    password: "secret1",
    mmr: 4850,
    steam_friend_code: "123456789",
    positions: [1, 3],
    intro: "你好 世界",
    willing_captain: true,
    allies: ["11111222223"],
    rivals: ["22222333334", "33333444445"],
  });

  const bad = validateSignupForm({
    nickname: "",
    password: "123",
    password_confirm: "123",
    nicknameConfirmed: true,
    mmr: "",
    steam_friend_code: "",
    positions: [],
    allies: ["11111222223", "11111222223"],
    rivals: ["11111222223"],
    intro: "字".repeat(121),
    willing_captain: false,
  });
  assert.equal(bad.ok, false);
  assert.equal(bad.errors.nickname, "请填写参赛昵称");
  assert.equal(bad.errors.password, "登录密码至少 6 位");
  assert.equal(bad.errors.mmr, "请填写天梯分（MMR）");
  assert.equal(bad.errors.steam_friend_code, "Steam 好友代码需为 5–20 位数字");
  assert.equal(bad.errors.positions, "请至少选择 1 个常打位置");
  assert.equal(bad.errors.intro, "自我介绍最多 120 字");
  assert.equal(bad.errors.allies, "战友不能重复填写同一人");
  assert.equal(firstErrorMessage(bad.errors), "请填写参赛昵称");
  assert.equal(bad.payload.willing_captain, false);

  const cross = validateSignupForm({
    nickname: "小明",
    password: "secret1",
    password_confirm: "secret1",
    nicknameConfirmed: true,
    mmr: 4000,
    steam_friend_code: "12345",
    positions: [2],
    allies: ["22222333334"],
    rivals: ["22222333334"],
  });
  assert.equal(cross.errors.rivals, "同一人不能同时填为战友和宿敌");

  const self = validateSignupForm({
    nickname: "小明",
    password: "secret1",
    password_confirm: "secret1",
    nicknameConfirmed: true,
    mmr: 4000,
    steam_friend_code: "12345",
    positions: [2],
    allies: [" 12345 "],
    rivals: [],
  });
  assert.equal(self.errors.allies, "不能把自己填为战友或宿敌");

  const invalid = validateSignupForm({
    nickname: "小明",
    password: "secret1",
    password_confirm: "secret1",
    nicknameConfirmed: true,
    mmr: 4000,
    steam_friend_code: "12345",
    positions: [2],
    allies: ["1234"],
    rivals: [],
  });
  assert.equal(invalid.errors.allies, "战友 Steam 好友代码需为 5–20 位数字");
});

test("validateSignupForm：昵称确认与密码确认只在前端校验、不进 payload", () => {
  const base = {
    nickname: "小明",
    password: "secret1",
    password_confirm: "secret1",
    nicknameConfirmed: true,
    mmr: 4000,
    steam_friend_code: "12345",
    positions: [2],
    allies: [],
    rivals: [],
    intro: "",
    willing_captain: false,
  };
  const noNickConfirm = validateSignupForm({ ...base, nicknameConfirmed: false });
  assert.equal(noNickConfirm.ok, false);
  assert.equal(noNickConfirm.errors.nickname_confirmed, "请勾选确认参赛昵称无误，提交后不可修改");
  assert.equal(firstErrorMessage(noNickConfirm.errors), "请勾选确认参赛昵称无误，提交后不可修改");

  const noPwConfirm = validateSignupForm({ ...base, password_confirm: "" });
  assert.equal(noPwConfirm.errors.password_confirm, "请填写确认本站登录密码");

  const mismatch = validateSignupForm({ ...base, password_confirm: "secret2" });
  assert.equal(mismatch.errors.password_confirm, "两次输入的本站登录密码不一致");
  assert.equal("password_confirm" in mismatch.payload, false);
  assert.equal("nicknameConfirmed" in mismatch.payload, false);
  assert.equal("nickname_confirmed" in mismatch.payload, false);
});

test("validateMeForm：昵称不改、密码留空不改、其余字段必填", () => {
  const ok = validateMeForm(
    {
      password: "",
      password_confirm: "",
      mmr: 5000,
      steam_friend_code: "123456",
      positions: [4, 5],
      allies: ["11111222223"],
      rivals: [],
      intro: "hi",
      willing_captain: false,
    },
    { ownSteamCode: "123456" },
  );
  assert.equal(ok.ok, true);
  assert.equal("password" in ok.payload, false);
  assert.deepEqual(ok.payload.positions, [4, 5]);
  assert.equal(ok.payload.mmr, 5000);
  assert.deepEqual(ok.payload.allies, ["11111222223"]);

  const withPw = validateMeForm(
    {
      password: "newpass1",
      password_confirm: "newpass1",
      mmr: 5000,
      steam_friend_code: "123456",
      positions: [1],
      allies: [],
      rivals: [],
      intro: "",
      willing_captain: true,
    },
    { ownSteamCode: "123456" },
  );
  assert.equal(withPw.ok, true);
  assert.equal(withPw.payload.password, "newpass1");
  assert.equal(withPw.payload.willing_captain, true);

  const bad = validateMeForm(
    {
      password: "123",
      password_confirm: "123",
      mmr: 0,
      steam_friend_code: "12",
      positions: [],
      allies: ["123456"],
      rivals: [],
      intro: "",
      willing_captain: false,
    },
    { ownSteamCode: "123456" },
  );
  assert.equal(bad.errors.password, "登录密码至少 6 位");
  assert.equal(bad.errors.mmr, "天梯分（MMR）需在 1–20000 之间");
  assert.equal(bad.errors.steam_friend_code, "Steam 好友代码需为 5–20 位数字");
  assert.equal(bad.errors.positions, "请至少选择 1 个常打位置");
  assert.equal(bad.errors.allies, "不能把自己填为战友或宿敌");

  // Changing the Steam code to match a relation entry is rejected by code.
  const selfSteam = validateMeForm(
    {
      password: "",
      password_confirm: "",
      mmr: 5000,
      steam_friend_code: "22222333334",
      positions: [1],
      allies: ["22222333334"],
      rivals: [],
      intro: "",
      willing_captain: false,
    },
    { ownSteamCode: "123456" },
  );
  assert.equal(selfSteam.errors.allies, "不能把自己填为战友或宿敌");
});

test("validateMeForm：修改密码必须二次确认，留空不改", () => {
  const base = {
    mmr: 5000,
    steam_friend_code: "123456",
    positions: [1],
    allies: [],
    rivals: [],
    intro: "",
    willing_captain: false,
  };
  const missing = validateMeForm(
    { ...base, password: "newpass1", password_confirm: "" },
    { ownSteamCode: "123456" },
  );
  assert.equal(missing.ok, false);
  assert.equal(missing.errors.password_confirm, "请填写确认本站登录密码");

  const mismatch = validateMeForm(
    { ...base, password: "newpass1", password_confirm: "other-pass" },
    { ownSteamCode: "123456" },
  );
  assert.equal(mismatch.ok, false);
  assert.equal(mismatch.errors.password_confirm, "两次输入的本站登录密码不一致");
  assert.equal("password" in mismatch.payload, false);

  const confirmOnly = validateMeForm(
    { ...base, password: "", password_confirm: "newpass1" },
    { ownSteamCode: "123456" },
  );
  assert.equal(confirmOnly.ok, false);
  assert.equal(confirmOnly.errors.password, "请填写新的登录密码");

  const unchanged = validateMeForm(
    { ...base, password: "", password_confirm: "" },
    { ownSteamCode: "123456" },
  );
  assert.equal(unchanged.ok, true);
  assert.equal("password" in unchanged.payload, false);
});

test("validateLoginForm", () => {
  assert.equal(validateLoginForm({ nickname: "", password: "" }).ok, false);
  assert.equal(validateLoginForm({ nickname: "  ", password: "x" }).errors.form, "请填写参赛昵称和本站登录密码");
  assert.equal(validateLoginForm({ nickname: "小明", password: "" }).errors.form, "请填写参赛昵称和本站登录密码");
  const ok = validateLoginForm({ nickname: "  小明 ", password: "secret1" });
  assert.equal(ok.ok, true);
  assert.deepEqual(ok.payload, { nickname: "小明", password: "secret1" });
});

test("备注 / 举报说明 / 图片 / 表单校验", () => {
  assert.equal(validateOptionalNote("", "备注"), "");
  assert.equal(validateOptionalNote("字".repeat(200), "备注"), "");
  assert.equal(validateOptionalNote("字".repeat(201), "备注"), "备注最多 200 字");
  assert.equal(validateOptionalNote("字".repeat(201), "申诉说明"), "申诉说明最多 200 字");
  assert.equal(validateReportNote("   "), "请填写举报说明");
  assert.equal(validateReportNote("字".repeat(201)), "举报说明最多 200 字");
  assert.equal(validateReportNote("说明内容"), "");

  assert.equal(validateImageFile(null, { required: false }), "");
  assert.equal(validateImageFile(null, { required: true, requiredMessage: "请上传天梯分截图" }), "请上传天梯分截图");
  assert.equal(validateImageFile({ size: 0, type: "image/png", name: "a.png" }), "图片不能为空");
  assert.equal(validateImageFile({ size: 2 * 1024 * 1024 + 1, type: "image/png", name: "a.png" }), "图片不能超过 2MB");
  assert.equal(validateImageFile({ size: 100, type: "image/jpeg", name: "a.jpg" }), "");
  assert.equal(validateImageFile({ size: 100, type: "image/png", name: "a.png" }), "");
  assert.equal(validateImageFile({ size: 100, type: "text/plain", name: "a.txt" }), "仅支持 jpg/png 图片");
  assert.equal(validateImageFile({ size: 100, type: "", name: "a.png" }), "");
  assert.equal(validateImageFile({ size: 100, type: "", name: "a.txt" }), "仅支持 jpg/png 图片");

  const disputeErrors = validateDisputeForm({ target_player_id: "", image: null, note: "" });
  assert.equal(disputeErrors.target_player_id, "请选择要异议的玩家");
  assert.equal(disputeErrors.image, "请上传天梯分截图");
  assert.deepEqual(
    validateDisputeForm({ target_player_id: "5", image: { size: 10, type: "image/png", name: "x.png" }, note: "ok" }),
    {},
  );

  const reportErrors = validateReportForm({ target_player_id: "", kind: "", note: "", image: null });
  assert.equal(reportErrors.target_player_id, "请选择要举报的玩家");
  assert.equal(reportErrors.kind, "请选择举报类型");
  assert.equal(reportErrors.note, "请填写举报说明");
  assert.deepEqual(
    validateReportForm({ target_player_id: 7, kind: "smurf", note: "疑似小号", image: null }),
    {},
  );

  assert.deepEqual(validateOptionalAttachmentForm({ note: "", image: null }, "说明"), {});
  assert.equal(
    validateOptionalAttachmentForm({ note: "字".repeat(201), image: null }, "申诉说明").note,
    "申诉说明最多 200 字",
  );
});
