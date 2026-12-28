// 报名/资料/举报表单的客户端校验（纯函数），逐条镜像后端 app/services/players.py
// 与 app/routers/reviews.py 的校验规则与中文提示，提交前先拦掉明显错误。
// 错误对象统一为 { 字段名: "中文提示" }，空对象表示通过。

export const NICKNAME_MIN_LEN = 1;
export const NICKNAME_MAX_LEN = 32;
export const PASSWORD_MIN_LEN = 6;
export const PASSWORD_MAX_LEN = 32;
export const MMR_MIN = 1;
export const MMR_MAX = 20000;
export const STEAM_MIN_DIGITS = 5;
export const STEAM_MAX_DIGITS = 20;
export const MAX_RELATIONS_PER_KIND = 2;
export const INTRO_MAX_LEN = 120;
export const NOTE_MAX_LEN = 200;
export const MAX_IMAGE_BYTES = 2 * 1024 * 1024;
export const POSITION_VALUES = [1, 2, 3, 4, 5];
export const REPORT_KIND_VALUES = ["smurf", "impersonation", "other"];

/** Python 风格长度（按 Unicode 码点计数，emoji 算 1 个字符）。 */
export function charLength(value) {
  return Array.from(String(value)).length;
}

/** 去首尾空白并把连续空白压成一个空格（镜像后端 players.clean）。 */
export function clean(value) {
  if (typeof value !== "string") return "";
  return value.trim().split(/\s+/).filter(Boolean).join(" ");
}

function parseIntegerInput(value) {
  if (typeof value === "number") {
    return Number.isInteger(value) ? value : null;
  }
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (/^[0-9]+$/.test(trimmed)) return Number.parseInt(trimmed, 10);
  }
  return null;
}

export function validateNickname(value) {
  if (value === null || value === undefined || typeof value !== "string") {
    return { value: "", error: "请填写参赛昵称" };
  }
  const cleaned = clean(value);
  if (charLength(cleaned) < NICKNAME_MIN_LEN) return { value: "", error: "请填写参赛昵称" };
  if (charLength(cleaned) > NICKNAME_MAX_LEN) {
    return { value: cleaned, error: `参赛昵称最多 ${NICKNAME_MAX_LEN} 字` };
  }
  return { value: cleaned, error: "" };
}

export function validatePassword(value) {
  if (value === null || value === undefined || typeof value !== "string" || value === "") {
    return { value: "", error: "请填写登录密码" };
  }
  const len = charLength(value);
  if (len < PASSWORD_MIN_LEN) return { value, error: `登录密码至少 ${PASSWORD_MIN_LEN} 位` };
  if (len > PASSWORD_MAX_LEN) return { value, error: `登录密码最多 ${PASSWORD_MAX_LEN} 位` };
  if (!value.trim()) return { value, error: "登录密码不能全为空白" };
  return { value, error: "" };
}

export function validatePasswordConfirm(password, confirm) {
  if (confirm === null || confirm === undefined || confirm === "") {
    return "请填写确认本站登录密码";
  }
  if (typeof confirm !== "string") return "确认本站登录密码格式不正确";
  if (confirm !== password) return "两次输入的本站登录密码不一致";
  return "";
}

export function validateMmr(value) {
  if (value === null || value === undefined || (typeof value === "string" && !value.trim())) {
    return { value: null, error: "请填写天梯分（MMR）" };
  }
  const parsed = parseIntegerInput(value);
  if (parsed === null) return { value: null, error: "天梯分（MMR）必须是整数" };
  if (parsed < MMR_MIN || parsed > MMR_MAX) {
    return { value: null, error: `天梯分（MMR）需在 ${MMR_MIN}–${MMR_MAX} 之间` };
  }
  return { value: parsed, error: "" };
}

export function validateSteamFriendCode(value) {
  if (value === null || value === undefined) {
    return { value: "", error: "请填写 Steam 好友代码" };
  }
  if (typeof value !== "string" && typeof value !== "number") {
    return {
      value: "",
      error: `Steam 好友代码需为 ${STEAM_MIN_DIGITS}–${STEAM_MAX_DIGITS} 位数字`,
    };
  }
  const code = String(value).trim();
  if (!/^[0-9]{5,20}$/.test(code)) {
    return {
      value: code,
      error: `Steam 好友代码需为 ${STEAM_MIN_DIGITS}–${STEAM_MAX_DIGITS} 位数字`,
    };
  }
  return { value: code, error: "" };
}

export function validatePositions(value) {
  if (value === null || value === undefined || !Array.isArray(value)) {
    return { value: [], error: "常打位置格式不正确" };
  }
  const positions = new Set();
  for (const item of value) {
    const pos = parseIntegerInput(item);
    if (pos === null || !POSITION_VALUES.includes(pos)) {
      return { value: [], error: "常打位置只能选择 1–5 号位" };
    }
    positions.add(pos);
  }
  if (!positions.size) return { value: [], error: "请至少选择 1 个常打位置" };
  return { value: [...positions].sort((a, b) => a - b), error: "" };
}

export function validateIntro(value) {
  if (value === null || value === undefined) return { value: "", error: "" };
  if (typeof value !== "string") return { value: "", error: "自我介绍格式不正确" };
  const intro = clean(value);
  if (charLength(intro) > INTRO_MAX_LEN) {
    return { value: intro, error: `自我介绍最多 ${INTRO_MAX_LEN} 字` };
  }
  return { value: intro, error: "" };
}

export function validateRelationSteamIds(
  raw,
  { kind, ownSteamCode = null, forbidden = [] } = {},
) {
  const label = kind === "ally" ? "战友" : "宿敌";
  if (raw === null || raw === undefined) return { value: [], error: "" };
  if (!Array.isArray(raw)) return { value: [], error: `${label}必须是 Steam 好友代码列表` };
  const forbiddenSet = new Set((forbidden || []).map((code) => String(code).trim()));
  const ownCode =
    ownSteamCode === null || ownSteamCode === undefined ? null : String(ownSteamCode).trim();
  const codes = [];
  const seen = new Set();
  for (const item of raw) {
    if (typeof item !== "string") return { value: codes, error: `${label} Steam 好友代码格式不正确` };
    const code = item.trim();
    if (!code) continue;
    if (!/^[0-9]{5,20}$/.test(code)) {
      return {
        value: codes,
        error: `${label} Steam 好友代码需为 ${STEAM_MIN_DIGITS}–${STEAM_MAX_DIGITS} 位数字`,
      };
    }
    if (ownCode && code === ownCode) {
      return { value: codes, error: "不能把自己填为战友或宿敌" };
    }
    if (seen.has(code)) return { value: codes, error: `${label}不能重复填写同一人` };
    if (forbiddenSet.has(code)) {
      return { value: codes, error: "同一人不能同时填为战友和宿敌" };
    }
    seen.add(code);
    codes.push(code);
  }
  if (codes.length > MAX_RELATIONS_PER_KIND) {
    return { value: codes, error: `${label}最多填写 ${MAX_RELATIONS_PER_KIND} 位` };
  }
  return { value: codes, error: "" };
}

const SIGNUP_FIELD_ORDER = [
  "nickname",
  "nickname_confirmed",
  "password",
  "password_confirm",
  "mmr",
  "steam_friend_code",
  "positions",
  "intro",
  "willing_captain",
  "allies",
  "rivals",
];

export function firstErrorMessage(errors) {
  if (!errors) return "";
  for (const key of SIGNUP_FIELD_ORDER) {
    if (errors[key]) return errors[key];
  }
  const keys = Object.keys(errors);
  return keys.length ? errors[keys[0]] : "";
}

function validateRelationsPair(rawAllies, rawRivals, ownSteamCode) {
  const errors = {};
  const alliesRes = validateRelationSteamIds(rawAllies, { kind: "ally", ownSteamCode });
  if (alliesRes.error) errors.allies = alliesRes.error;
  const rivalsRes = validateRelationSteamIds(rawRivals, {
    kind: "rival",
    ownSteamCode,
    forbidden: alliesRes.value,
  });
  if (rivalsRes.error) errors.rivals = rivalsRes.error;
  return { allies: alliesRes.value, rivals: rivalsRes.value, errors };
}

function relationOwnSteamCode(rawSteamCode, steamRes, fallback = "") {
  if (!steamRes.error) return steamRes.value;
  if (typeof fallback === "string" && fallback.trim()) return fallback.trim();
  return typeof rawSteamCode === "string" ? rawSteamCode.trim() : "";
}

export function validateSignupForm(raw = {}) {
  const errors = {};
  const nicknameRes = validateNickname(raw.nickname);
  if (nicknameRes.error) errors.nickname = nicknameRes.error;
  else if (raw.nicknameConfirmed !== true) {
    errors.nickname_confirmed = "请勾选确认参赛昵称无误，提交后不可修改";
  }

  const passwordRes = validatePassword(raw.password);
  if (passwordRes.error) errors.password = passwordRes.error;
  else {
    const confirmError = validatePasswordConfirm(passwordRes.value, raw.password_confirm);
    if (confirmError) errors.password_confirm = confirmError;
  }

  const mmrRes = validateMmr(raw.mmr);
  if (mmrRes.error) errors.mmr = mmrRes.error;

  const steamRes = validateSteamFriendCode(raw.steam_friend_code);
  if (steamRes.error) errors.steam_friend_code = steamRes.error;

  const positionsRes = validatePositions(raw.positions);
  if (positionsRes.error) errors.positions = positionsRes.error;

  const introRes = validateIntro(raw.intro);
  if (introRes.error) errors.intro = introRes.error;

  const relations = validateRelationsPair(
    raw.allies,
    raw.rivals,
    relationOwnSteamCode(raw.steam_friend_code, steamRes),
  );
  Object.assign(errors, relations.errors);

  return {
    ok: Object.keys(errors).length === 0,
    errors,
    payload: {
      nickname: nicknameRes.value,
      password: passwordRes.value,
      mmr: mmrRes.value,
      steam_friend_code: steamRes.value,
      positions: positionsRes.value,
      intro: introRes.value,
      willing_captain: Boolean(raw.willing_captain),
      allies: relations.allies,
      rivals: relations.rivals,
    },
  };
}

export function validateMeForm(raw = {}, { ownSteamCode = "" } = {}) {
  const errors = {};
  const mmrRes = validateMmr(raw.mmr);
  if (mmrRes.error) errors.mmr = mmrRes.error;

  const steamRes = validateSteamFriendCode(raw.steam_friend_code);
  if (steamRes.error) errors.steam_friend_code = steamRes.error;

  const positionsRes = validatePositions(raw.positions);
  if (positionsRes.error) errors.positions = positionsRes.error;

  const introRes = validateIntro(raw.intro);
  if (introRes.error) errors.intro = introRes.error;

  let passwordValue;
  const rawConfirm = raw.password_confirm;
  if (raw.password !== null && raw.password !== undefined && raw.password !== "") {
    const passwordRes = validatePassword(raw.password);
    if (passwordRes.error) errors.password = passwordRes.error;
    else {
      const confirmError = validatePasswordConfirm(passwordRes.value, rawConfirm);
      if (confirmError) errors.password_confirm = confirmError;
      else passwordValue = passwordRes.value;
    }
  } else if (rawConfirm !== null && rawConfirm !== undefined && rawConfirm !== "") {
    errors.password = "请填写新的登录密码";
  }

  const relations = validateRelationsPair(
    raw.allies,
    raw.rivals,
    relationOwnSteamCode(raw.steam_friend_code, steamRes, ownSteamCode),
  );
  Object.assign(errors, relations.errors);

  const payload = {
    mmr: mmrRes.value,
    steam_friend_code: steamRes.value,
    positions: positionsRes.value,
    intro: introRes.value,
    willing_captain: Boolean(raw.willing_captain),
    allies: relations.allies,
    rivals: relations.rivals,
  };
  if (passwordValue !== undefined) payload.password = passwordValue;

  return { ok: Object.keys(errors).length === 0, errors, payload };
}

export function validateLoginForm(raw = {}) {
  const nickname = clean(typeof raw.nickname === "string" ? raw.nickname : "");
  const password = typeof raw.password === "string" ? raw.password : "";
  if (!nickname || password === "") {
    return { ok: false, errors: { form: "请填写参赛昵称和本站登录密码" }, payload: { nickname, password } };
  }
  return { ok: true, errors: {}, payload: { nickname, password } };
}

export function validateOptionalNote(note, label = "备注") {
  if (note === null || note === undefined) return "";
  if (typeof note !== "string") return `${label}格式不正确`;
  const cleaned = clean(note);
  if (charLength(cleaned) > NOTE_MAX_LEN) return `${label}最多 ${NOTE_MAX_LEN} 字`;
  return "";
}

export function validateReportNote(note) {
  if (note === null || note === undefined || typeof note !== "string") return "请填写举报说明";
  const cleaned = clean(note);
  if (!cleaned) return "请填写举报说明";
  if (charLength(cleaned) > NOTE_MAX_LEN) return `举报说明最多 ${NOTE_MAX_LEN} 字`;
  return "";
}

/** Validate an uploaded image File (client-side pre-check; backend checks magic bytes). */
export function validateImageFile(file, { required = false, requiredMessage = "请上传图片" } = {}) {
  if (!file) return required ? requiredMessage : "";
  const size = typeof file.size === "number" ? file.size : 0;
  if (size === 0) return "图片不能为空";
  if (size > MAX_IMAGE_BYTES) return "图片不能超过 2MB";
  const type = typeof file.type === "string" ? file.type.toLowerCase() : "";
  const name = typeof file.name === "string" ? file.name.toLowerCase() : "";
  const extOk = /\.(jpe?g|png)$/.test(name);
  if (type) {
    if (type !== "image/jpeg" && type !== "image/png" && !(type === "application/octet-stream" && extOk)) {
      return "仅支持 jpg/png 图片";
    }
  } else if (!extOk) {
    return "仅支持 jpg/png 图片";
  }
  return "";
}

export function validateDisputeForm({ target_player_id, image, note } = {}) {
  const errors = {};
  const target = parseIntegerInput(target_player_id);
  if (target === null || target <= 0) errors.target_player_id = "请选择要异议的玩家";
  const imageError = validateImageFile(image, { required: true, requiredMessage: "请上传天梯分截图" });
  if (imageError) errors.image = imageError;
  const noteError = validateOptionalNote(note, "备注");
  if (noteError) errors.note = noteError;
  return errors;
}

export function validateReportForm({ target_player_id, kind, note, image } = {}) {
  const errors = {};
  const target = parseIntegerInput(target_player_id);
  if (target === null || target <= 0) errors.target_player_id = "请选择要举报的玩家";
  if (!REPORT_KIND_VALUES.includes(kind)) errors.kind = "请选择举报类型";
  const noteError = validateReportNote(note);
  if (noteError) errors.note = noteError;
  const imageError = validateImageFile(image, { required: false });
  if (imageError) errors.image = imageError;
  return errors;
}

export function validateOptionalAttachmentForm({ note, image } = {}, label = "说明") {
  const errors = {};
  const noteError = validateOptionalNote(note, label);
  if (noteError) errors.note = noteError;
  const imageError = validateImageFile(image, { required: false });
  if (imageError) errors.image = imageError;
  return errors;
}
