// 运营台 `/ops` 纯函数：接口路径、表单校验与 payload 构建、时间转换、
// 状态标签/可用性判断、候选/候补派生、结算摘要与结果文案。
// 不依赖 DOM，可在 node --test 中直接导入。

import { parseDate } from "./format.js";
import {
  electedViaLabel,
  formatDateTime,
  resolutionActionLabel,
  seasonStatusLabel,
} from "./format.js";
import { matchScoreText, matchStatusLabel, matchTitle } from "./bracket-utils.js";

export const OPS_POLL_MS = 15000;
export const OPS_AUDIT_LIMIT = 100;

export const OPS_PASSWORD_MIN_LEN = 6;
export const OPS_PASSWORD_MAX_LEN = 32;
export const OPS_MMR_MIN = 1;
export const OPS_MMR_MAX = 20000;
export const OPS_TEXT_MAX_LEN = 500;
export const OPS_NOTE_MAX_LEN = 500;
export const OPS_SEASON_NAME_MAX_LEN = 64;
export const OPS_LEAGUE_URL_MAX_LEN = 500;
export const OPS_MAX_EXTEND_MINUTES = 10080;
export const OPS_DOTA_MATCH_ID_MAX_LEN = 64;

/** 运营台全部后端接口路径（集中在此，避免页面散落字面量）。 */
export const OPS_API = Object.freeze({
  login: "/api/ops/login",
  logout: "/api/ops/logout",
  logoutAll: "/api/ops/logout-all",
  state: "/api/ops/state",
  audit: (limit = OPS_AUDIT_LIMIT) => `/api/ops/audit?limit=${encodeURIComponent(limit)}`,
  seasonInit: "/api/ops/season/init",
  leagueUrl: "/api/ops/season/league-url",
  closeRegistration: "/api/ops/season/lock-initial-roster",
  reopenRegistration: "/api/ops/season/reopen-registration",
  lockScore: "/api/ops/season/lock-score",
  extendScoreLock: "/api/ops/season/extend-score-lock",
  scoreCorrect: "/api/ops/season/score-correct",
  voteOpen: "/api/ops/season/vote/open",
  voteClose: "/api/ops/season/vote/close",
  excludeCandidate: (playerId) =>
    `/api/ops/season/candidates/${encodeURIComponent(playerId)}/exclude`,
  withdrawCaptain: (playerId) =>
    `/api/ops/season/captains/${encodeURIComponent(playerId)}/withdraw`,
  declineCaptain: (playerId) =>
    `/api/ops/season/captains/${encodeURIComponent(playerId)}/decline`,
  endSeason: "/api/ops/season/end",
  periodsOpen: "/api/ops/periods/open",
  seedTitles: "/api/ops/seed-titles",
  playerDelete: (playerId) =>
    `/api/ops/players/${encodeURIComponent(playerId)}/delete`,
  resetPassword: (playerId) =>
    `/api/ops/players/${encodeURIComponent(playerId)}/reset-password`,
  matchResult: (matchId) =>
    `/api/ops/matches/${encodeURIComponent(matchId)}/result`,
  rosterChange: (periodId) =>
    `/api/ops/periods/${encodeURIComponent(periodId)}/roster-change`,
  noShow: (periodId) =>
    `/api/ops/periods/${encodeURIComponent(periodId)}/no-show`,
  settle: (periodId) =>
    `/api/ops/periods/${encodeURIComponent(periodId)}/settle`,
  disputes: (status = "all") =>
    `/api/ops/score-disputes?status=${encodeURIComponent(status)}`,
  resolveDispute: (disputeId) =>
    `/api/ops/score-disputes/${encodeURIComponent(disputeId)}/resolve`,
  disputeImage: (disputeId, kind = "original") =>
    `/api/ops/score-disputes/${encodeURIComponent(disputeId)}/image?kind=${encodeURIComponent(kind)}`,
  reports: (status = "all") =>
    `/api/ops/player-reports?status=${encodeURIComponent(status)}`,
  resolveReport: (reportId) =>
    `/api/ops/player-reports/${encodeURIComponent(reportId)}/resolve`,
  reportImage: (reportId, kind = "report") =>
    `/api/ops/player-reports/${encodeURIComponent(reportId)}/image?kind=${encodeURIComponent(kind)}`,
});

// ---------------------------------------------------------------------------
// Filter / option definitions
// ---------------------------------------------------------------------------

export const OPS_DISPUTE_FILTERS = Object.freeze([
  { value: "all", label: "全部" },
  { value: "pending_confirm", label: "待运营确认" },
  { value: "pending_manual", label: "待人工复核" },
  { value: "appealed", label: "已申诉 · 待人工复核" },
]);

export const OPS_REPORT_FILTERS = Object.freeze([
  { value: "all", label: "全部" },
  { value: "pending_manual", label: "待人工核实" },
  { value: "resolved_upheld", label: "举报成立" },
  { value: "resolved_dismissed", label: "已驳回" },
]);

export const OPS_MATCH_STATUS_OPTIONS = Object.freeze([
  { value: "done", label: "已完成（done）" },
  { value: "forfeit", label: "判负（forfeit）" },
  { value: "pending", label: "待录入（pending）" },
  { value: "void", label: "作废/重赛（void）" },
]);

export const OPS_ROSTER_KIND_OPTIONS = Object.freeze([
  { value: "substitute", label: "替补（换下 1 人、换上 1 人）" },
  { value: "less_one", label: "少打（只换下 1 人）" },
]);

export const OPS_REPORT_ACTION_OPTIONS = Object.freeze([
  { value: "none", label: "仅记录举报成立（无额外处置）" },
  { value: "correct_mmr", label: "更正 MMR" },
  { value: "anonymize", label: "匿名化" },
  { value: "delete", label: "删除（必要时自动转匿名化）" },
  { value: "exclude", label: "移出话事人候选" },
]);

export const OPS_DELETE_MODE_OPTIONS = Object.freeze([
  { value: "delete", label: "删除（仅报名期且无关联数据时物理删除，否则自动转匿名化）" },
  { value: "anonymize", label: "匿名化（保留记录，清除个人资料与登录）" },
]);

export const OPS_DISPUTE_DECISION_OPTIONS = Object.freeze([
  { value: "correct", label: "更正分数（correct）" },
  { value: "reject", label: "驳回异议（reject）" },
]);

export const OPS_REPORT_DECISION_OPTIONS = Object.freeze([
  { value: "uphold", label: "举报成立（uphold）" },
  { value: "dismiss", label: "驳回举报（dismiss）" },
]);

export const OPS_AUDIT_ACTION_LABELS = Object.freeze({
  "ops.login": "运营登录",
  "ops.login_failed": "运营登录失败",
  "ops.logout": "退出登录",
  "ops.logout_all": "全部登出",
  "season.init": "初始化赛季",
  "season.league_url": "更新联赛链接",
  "season.close_registration": "锁定首轮名单",
  "season.relock_initial_roster": "重新锁定首轮名单并重新公示",
  "season.reopen_registration": "重开报名（已退役）",
  "season.lock_score": "锁定公示分数",
  "season.extend_score_lock": "顺延公示期",
  "season.score_correct": "更正分数",
  "season.exclude_candidate": "移出候选",
  "season.end": "提前结束赛季",
  "vote.open": "开启投票",
  "vote.close": "关闭投票",
  "ops.captain_withdraw": "话事人弃权/退出",
  "ops.captain_decline": "候补拒绝接任",
  "ops.periods_open": "开启下一期",
  "ops.match_result": "录入赛果",
  "ops.roster_change": "登记名单变更",
  "ops.no_show": "登记放鸽子",
  "ops.settle": "结算期次",
  "ops.seed_titles": "写入/复核称号字典",
  "ops.player_delete": "删除玩家",
  "ops.player_anonymize": "匿名化玩家",
  "ops.player_reset_password": "重置玩家密码",
  "ops.score_dispute_resolve": "复核分数异议",
  "ops.player_report_resolve": "裁决玩家举报",
});

export function auditActionLabel(action) {
  if (!action) return "—";
  return OPS_AUDIT_ACTION_LABELS[action] || String(action);
}

// ---------------------------------------------------------------------------
// Small parsing helpers
// ---------------------------------------------------------------------------

function pad2(n) {
  return String(n).padStart(2, "0");
}

function parseIntegerValue(raw) {
  if (typeof raw === "number") {
    return Number.isInteger(raw) && Number.isSafeInteger(raw) ? raw : null;
  }
  if (typeof raw !== "string") return null;
  const text = raw.trim();
  if (!/^-?\d+$/.test(text)) return null;
  const value = Number(text);
  return Number.isSafeInteger(value) ? value : null;
}

export function parsePositiveInt(raw) {
  const value = parseIntegerValue(raw);
  return value !== null && value > 0 ? value : null;
}

export function parseNonNegativeInt(raw) {
  const value = parseIntegerValue(raw);
  return value !== null && value >= 0 ? value : null;
}

function cleanText(raw) {
  return typeof raw === "string" ? raw.trim() : "";
}

function failResult(errors) {
  const first =
    Object.values(errors).find((message) => typeof message === "string" && message) ||
    "请检查输入项";
  return { ok: false, payload: null, errors, error: first };
}

function okResult(payload) {
  return { ok: true, payload, errors: {}, error: "" };
}

export function validateReason(raw, { label = "原因", required = true, max = OPS_TEXT_MAX_LEN } = {}) {
  if (raw !== null && raw !== undefined && typeof raw !== "string") {
    return { ok: false, value: "", error: `${label}格式不正确` };
  }
  const value = cleanText(raw);
  if (!value) {
    if (required) return { ok: false, value: "", error: `请填写${label}` };
    return { ok: true, value: "", error: "" };
  }
  if (value.length > max) {
    return { ok: false, value, error: `${label}最多 ${max} 字` };
  }
  return { ok: true, value, error: "" };
}

export function validateOptionalText(raw, { label = "备注", max = OPS_NOTE_MAX_LEN } = {}) {
  if (raw !== null && raw !== undefined && typeof raw !== "string") {
    return { ok: false, value: "", error: `${label}格式不正确` };
  }
  const value = cleanText(raw);
  if (value.length > max) {
    return { ok: false, value, error: `${label}最多 ${max} 字` };
  }
  return { ok: true, value, error: "" };
}

export function validateLeagueUrl(raw, { required = false } = {}) {
  if (raw !== null && raw !== undefined && typeof raw !== "string") {
    return { ok: false, value: null, error: "联赛链接格式不正确" };
  }
  const value = cleanText(raw);
  if (!value) {
    if (required) return { ok: false, value: null, error: "请填写联赛链接" };
    return { ok: true, value: null, error: "" };
  }
  if (value.length > OPS_LEAGUE_URL_MAX_LEN) {
    return {
      ok: false,
      value: null,
      error: `联赛链接最多 ${OPS_LEAGUE_URL_MAX_LEN} 字符`,
    };
  }
  if (/\s/.test(value)) {
    return { ok: false, value: null, error: "联赛链接不能包含空白字符" };
  }
  let valid = false;
  try {
    const parsed = new URL(value);
    valid =
      (parsed.protocol === "http:" || parsed.protocol === "https:") &&
      Boolean(parsed.hostname);
  } catch (_err) {
    valid = false;
  }
  if (!valid) {
    return {
      ok: false,
      value: null,
      error: "联赛链接仅支持 http:// 或 https:// 开头",
    };
  }
  return { ok: true, value, error: "" };
}

export function validateMmr(raw) {
  const value = parseIntegerValue(raw);
  if (value === null) {
    const empty = raw === null || raw === undefined || String(raw).trim() === "";
    return {
      ok: false,
      value: null,
      error: empty
        ? `请填写更正后的 MMR（${OPS_MMR_MIN}–${OPS_MMR_MAX}）`
        : "天梯分（MMR）必须是整数",
    };
  }
  if (value < OPS_MMR_MIN || value > OPS_MMR_MAX) {
    return {
      ok: false,
      value: null,
      error: `天梯分（MMR）需在 ${OPS_MMR_MIN}–${OPS_MMR_MAX} 之间`,
    };
  }
  return { ok: true, value, error: "" };
}

export function validateNewPassword(raw) {
  if (raw === null || raw === undefined || raw === "") {
    return { ok: false, value: "", error: "请填写新密码" };
  }
  if (typeof raw !== "string") {
    return { ok: false, value: "", error: "登录密码格式不正确" };
  }
  if (raw.length < OPS_PASSWORD_MIN_LEN) {
    return { ok: false, value: raw, error: `登录密码至少 ${OPS_PASSWORD_MIN_LEN} 位` };
  }
  if (raw.length > OPS_PASSWORD_MAX_LEN) {
    return { ok: false, value: raw, error: `登录密码最多 ${OPS_PASSWORD_MAX_LEN} 位` };
  }
  if (!raw.trim()) {
    return { ok: false, value: raw, error: "登录密码不能全为空白" };
  }
  return { ok: true, value: raw, error: "" };
}

// ---------------------------------------------------------------------------
// Form payload builders (client-side pre-validation; backend re-validates)
// ---------------------------------------------------------------------------

export function buildLoginPayload(password) {
  if (typeof password !== "string" || password === "") {
    return failResult({ password: "请输入运营口令" });
  }
  return okResult({ password });
}

export function buildSeasonInitPayload({ name, periods_total, league_url } = {}) {
  const errors = {};
  const seasonName = cleanText(name);
  if (!seasonName) {
    errors.name = "请填写赛季名称（1–64 字）";
  } else if (seasonName.length > OPS_SEASON_NAME_MAX_LEN) {
    errors.name = `赛季名称最多 ${OPS_SEASON_NAME_MAX_LEN} 字`;
  }
  const total = parseIntegerValue(periods_total);
  if (total === null || total < 1 || total > 100) {
    errors.periods_total = "期数必须是 1–100 的整数";
  }
  const urlRes = validateLeagueUrl(league_url, { required: false });
  if (!urlRes.ok) errors.league_url = urlRes.error;

  if (Object.keys(errors).length) return failResult(errors);
  const payload = { name: seasonName, periods_total: total };
  if (urlRes.value) payload.league_url = urlRes.value;
  return okResult(payload);
}

export function buildLeagueUrlPayload(raw) {
  const urlRes = validateLeagueUrl(raw, { required: true });
  if (!urlRes.ok) return failResult({ league_url: urlRes.error });
  return okResult({ league_url: urlRes.value });
}

export function buildExtendScoreLockPayload({ minutes, reason } = {}) {
  const errors = {};
  const parsedMinutes = parseIntegerValue(minutes);
  if (
    parsedMinutes === null ||
    parsedMinutes < 1 ||
    parsedMinutes > OPS_MAX_EXTEND_MINUTES
  ) {
    errors.minutes = `顺延分钟数需在 1–${OPS_MAX_EXTEND_MINUTES} 之间`;
  }
  const reasonRes = validateReason(reason, { label: "顺延原因", required: true });
  if (!reasonRes.ok) errors.reason = reasonRes.error;
  if (Object.keys(errors).length) return failResult(errors);
  return okResult({ minutes: parsedMinutes, reason: reasonRes.value });
}

export function buildScoreCorrectPayload({
  player_id,
  mmr,
  reason,
  evidence,
} = {}) {
  const errors = {};
  const playerId = parsePositiveInt(player_id);
  if (playerId === null) errors.player_id = "请选择或填写有效的玩家 ID";
  const mmrRes = validateMmr(mmr);
  if (!mmrRes.ok) errors.mmr = mmrRes.error;
  const reasonRes = validateReason(reason, { label: "更正原因", required: true });
  if (!reasonRes.ok) errors.reason = reasonRes.error;
  const evidenceRes = validateOptionalText(evidence, {
    label: "依据/证据",
    max: OPS_TEXT_MAX_LEN,
  });
  if (!evidenceRes.ok) errors.evidence = evidenceRes.error;
  if (Object.keys(errors).length) return failResult(errors);
  const payload = {
    player_id: playerId,
    mmr: mmrRes.value,
    reason: reasonRes.value,
  };
  if (evidenceRes.value) payload.evidence = evidenceRes.value;
  return okResult(payload);
}

export function buildExcludeCandidatePayload({ reason } = {}) {
  const reasonRes = validateReason(reason, { label: "移出候选原因", required: true });
  if (!reasonRes.ok) return failResult({ reason: reasonRes.error });
  return okResult({ reason: reasonRes.value });
}

export function buildWithdrawCaptainPayload({ reason } = {}) {
  const reasonRes = validateReason(reason, { label: "弃权/退出原因", required: true });
  if (!reasonRes.ok) return failResult({ reason: reasonRes.error });
  return okResult({ reason: reasonRes.value });
}

export function buildDeclineCaptainPayload({ reason } = {}) {
  const reasonRes = validateReason(reason, { label: "拒绝接任原因", required: true });
  if (!reasonRes.ok) return failResult({ reason: reasonRes.error });
  return okResult({ reason: reasonRes.value });
}

export function buildEndSeasonPayload({ reason } = {}) {
  const reasonRes = validateReason(reason, { label: "提前结束原因", required: true });
  if (!reasonRes.ok) return failResult({ reason: reasonRes.error });
  return okResult({ reason: reasonRes.value });
}

export function buildResetPasswordPayload({ new_password } = {}) {
  const passwordRes = validateNewPassword(new_password);
  if (!passwordRes.ok) return failResult({ new_password: passwordRes.error });
  return okResult({ new_password: passwordRes.value });
}

export function buildDeletePlayerPayload({ mode, reason } = {}) {
  const errors = {};
  if (mode !== "delete" && mode !== "anonymize") {
    errors.mode = "mode 只能是 delete 或 anonymize";
  }
  const reasonRes = validateReason(reason, { label: "删除/匿名化原因", required: true });
  if (!reasonRes.ok) errors.reason = reasonRes.error;
  if (Object.keys(errors).length) return failResult(errors);
  return okResult({ mode, reason: reasonRes.value });
}

export function buildDisputeResolvePayload({ decision, mmr, reason } = {}) {
  const errors = {};
  if (decision !== "correct" && decision !== "reject") {
    errors.decision = "decision 只能是 correct 或 reject";
  }
  const reasonRes = validateReason(reason, { label: "复核原因", required: true });
  if (!reasonRes.ok) errors.reason = reasonRes.error;
  let mmrValue = null;
  if (decision === "correct") {
    const mmrRes = validateMmr(mmr);
    if (!mmrRes.ok) errors.mmr = mmrRes.error;
    else mmrValue = mmrRes.value;
  }
  if (Object.keys(errors).length) return failResult(errors);
  const payload = { decision, reason: reasonRes.value };
  if (decision === "correct") payload.mmr = mmrValue;
  return okResult(payload);
}

export function buildReportResolvePayload({ decision, action, mmr, reason } = {}) {
  const errors = {};
  if (decision !== "uphold" && decision !== "dismiss") {
    errors.decision = "decision 只能是 uphold 或 dismiss";
  }
  const reasonRes = validateReason(reason, { label: "裁决原因", required: true });
  if (!reasonRes.ok) errors.reason = reasonRes.error;

  let effectiveAction = "none";
  let mmrValue = null;
  if (decision === "dismiss") {
    effectiveAction = "none";
  } else if (decision === "uphold") {
    const allowed = ["none", "correct_mmr", "anonymize", "delete", "exclude"];
    effectiveAction = action === undefined || action === null || action === "" ? "none" : action;
    if (!allowed.includes(effectiveAction)) {
      errors.action = "处置动作不合法";
    } else if (effectiveAction === "correct_mmr") {
      const mmrRes = validateMmr(mmr);
      if (!mmrRes.ok) errors.mmr = mmrRes.error;
      else mmrValue = mmrRes.value;
    }
  }
  if (Object.keys(errors).length) return failResult(errors);
  const payload = { decision, action: effectiveAction, reason: reasonRes.value };
  if (decision === "uphold" && effectiveAction === "correct_mmr") {
    payload.mmr = mmrValue;
  }
  return okResult(payload);
}

/**
 * Parse a datetime-local value (browser local time) or a timezone-aware ISO
 * string into a timezone-aware UTC ISO string (`Z` suffix). Blank -> null.
 */
export function parsePlayedAtInput(raw) {
  if (raw === null || raw === undefined) return { ok: true, iso: null, error: "" };
  if (typeof raw === "number") {
    if (!Number.isFinite(raw) || raw < 0) {
      return { ok: false, iso: null, error: "played_at 格式不正确" };
    }
    return { ok: true, iso: new Date(raw).toISOString(), error: "" };
  }
  if (typeof raw !== "string") {
    return { ok: false, iso: null, error: "played_at 格式不正确" };
  }
  const text = raw.trim();
  if (!text) return { ok: true, iso: null, error: "" };

  // Already timezone-aware ISO8601 (Z or ±HH:MM / ±HHMM).
  if (
    /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})$/i.test(
      text,
    )
  ) {
    const date = new Date(text.replace(" ", "T"));
    if (Number.isNaN(date.getTime())) {
      return { ok: false, iso: null, error: "played_at 时间格式不正确" };
    }
    return { ok: true, iso: date.toISOString(), error: "" };
  }

  // datetime-local (interpreted as the browser/OS local timezone).
  const match = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,3}))?)?$/.exec(
    text,
  );
  if (match) {
    const year = Number(match[1]);
    const month = Number(match[2]);
    const day = Number(match[3]);
    const hour = Number(match[4]);
    const minute = Number(match[5]);
    const second = match[6] !== undefined ? Number(match[6]) : 0;
    const millis = match[7] !== undefined ? Number(match[7].padEnd(3, "0")) : 0;
    if (
      year < 1 ||
      month < 1 ||
      month > 12 ||
      day < 1 ||
      day > 31 ||
      hour > 23 ||
      minute > 59 ||
      second > 59
    ) {
      return { ok: false, iso: null, error: "played_at 时间格式不正确" };
    }
    const date = new Date(0);
    date.setFullYear(year, month - 1, day);
    date.setHours(hour, minute, second, millis);
    const valid =
      date.getFullYear() === year &&
      date.getMonth() === month - 1 &&
      date.getDate() === day &&
      date.getHours() === hour &&
      date.getMinutes() === minute &&
      date.getSeconds() === second;
    if (!valid) {
      return { ok: false, iso: null, error: "played_at 日期不存在" };
    }
    return { ok: true, iso: date.toISOString(), error: "" };
  }

  return {
    ok: false,
    iso: null,
    error: "played_at 必须是本地日期时间（datetime-local）或带时区的 ISO8601 时间",
  };
}

/** Existing backend timestamp -> value for `<input type="datetime-local" step="1">` (local time). */
export function toDatetimeLocalValue(value) {
  const date = parseDate(value);
  if (!date) return "";
  const year = date.getFullYear();
  return `${year}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}T${pad2(
    date.getHours(),
  )}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`;
}

export function buildMatchResultPayload({
  status,
  winner_team,
  score_a,
  score_b,
  dota_match_id,
  note,
  played_at,
} = {}) {
  const errors = {};
  const statusText = cleanText(status);
  if (!["done", "forfeit", "pending", "void"].includes(statusText)) {
    errors.status = "请选择比赛状态（done / forfeit / pending / void）";
  }
  const payload = { status: statusText };

  if (statusText === "done" || statusText === "forfeit") {
    const winnerId = parsePositiveInt(winner_team);
    if (winnerId === null) {
      errors.winner_team = "状态为 done/forfeit 时必须选择胜者队伍";
    } else {
      payload.winner_team = winnerId;
    }
    for (const [key, raw, label] of [
      ["score_a", score_a, "score_a"],
      ["score_b", score_b, "score_b"],
    ]) {
      if (raw === null || raw === undefined || String(raw).trim() === "") continue;
      const score = parseNonNegativeInt(raw);
      if (score === null) errors[key] = `${label} 必须是非负整数`;
      else payload[key] = score;
    }
    const playedRes = parsePlayedAtInput(played_at);
    if (!playedRes.ok) errors.played_at = playedRes.error;
    else if (playedRes.iso) payload.played_at = playedRes.iso;
  }

  const dotaRes = validateOptionalText(dota_match_id, {
    label: "dota_match_id",
    max: OPS_DOTA_MATCH_ID_MAX_LEN,
  });
  if (!dotaRes.ok) errors.dota_match_id = dotaRes.error;
  else if (dotaRes.value) payload.dota_match_id = dotaRes.value;

  const noteRes = validateOptionalText(note, { label: "备注", max: OPS_NOTE_MAX_LEN });
  if (!noteRes.ok) errors.note = noteRes.error;
  else if (noteRes.value) payload.note = noteRes.value;

  if (Object.keys(errors).length) return failResult(errors);
  return okResult(payload);
}

export function buildRosterChangePayload({
  team_id,
  kind,
  out_player_id,
  in_player_id,
  note,
} = {}) {
  const errors = {};
  const teamId = parsePositiveInt(team_id);
  if (teamId === null) errors.team_id = "请选择队伍";
  if (kind !== "substitute" && kind !== "less_one") {
    errors.kind = "kind 只能是 substitute 或 less_one";
  }
  const outId = parsePositiveInt(out_player_id);
  if (outId === null) errors.out_player_id = "请选择要换下的队伍成员";
  let inId = null;
  if (kind === "substitute") {
    inId = parsePositiveInt(in_player_id);
    if (inId === null) errors.in_player_id = "替补登记必须选择替补玩家";
    else if (outId !== null && inId === outId) {
      errors.in_player_id = "换下玩家与替补玩家不能是同一人";
    }
  }
  const noteRes = validateOptionalText(note, { label: "备注", max: OPS_NOTE_MAX_LEN });
  if (!noteRes.ok) errors.note = noteRes.error;
  if (Object.keys(errors).length) return failResult(errors);
  const payload = {
    team_id: teamId,
    kind,
    out_player_id: outId,
  };
  if (kind === "substitute") payload.in_player_id = inId;
  if (noteRes.value) payload.note = noteRes.value;
  return okResult(payload);
}

export function buildNoShowPayload({ team_id, player_id, note } = {}) {
  const errors = {};
  const teamId = parsePositiveInt(team_id);
  if (teamId === null) errors.team_id = "请选择队伍";
  const playerId = parsePositiveInt(player_id);
  if (playerId === null) errors.player_id = "请选择放鸽子的队伍成员";
  const noteRes = validateOptionalText(note, { label: "备注", max: OPS_NOTE_MAX_LEN });
  if (!noteRes.ok) errors.note = noteRes.error;
  if (Object.keys(errors).length) return failResult(errors);
  const payload = { team_id: teamId, player_id: playerId };
  if (noteRes.value) payload.note = noteRes.value;
  return okResult(payload);
}

export function buildSettlePreviewPayload() {
  return {};
}

export function buildSettleConfirmPayload() {
  return { confirm: true };
}

// ---------------------------------------------------------------------------
// Error helpers / labels / formatting
// ---------------------------------------------------------------------------

/** 401 (no cookie) or 403 with an ops-session-expired message -> back to login. */
export function isOpsAuthError(err) {
  if (!err || typeof err !== "object") return false;
  const status = Number(err.status);
  if (status === 401) return true;
  if (status === 403) {
    const message = typeof err.message === "string" ? err.message : "";
    const code = typeof err.code === "string" ? err.code : "";
    return code === "unauthorized" || /登录/.test(message);
  }
  return false;
}

export const PLAYER_STATUS_LABELS = Object.freeze({
  registered: "已报名",
  active: "有效",
  withdrawn: "已退出",
  banned: "已封禁",
});

export function playerStatusLabel(status) {
  if (!status) return "—";
  return PLAYER_STATUS_LABELS[status] || String(status);
}

export function playerName(player) {
  if (!player || typeof player !== "object") return "未知玩家";
  const nick = typeof player.nickname === "string" ? player.nickname.trim() : "";
  if (nick) return nick;
  const id = player.player_id !== undefined ? player.player_id : player.id;
  return id !== undefined && id !== null ? `玩家 #${id}` : "未知玩家";
}

export function playerLabel(player) {
  if (!player || typeof player !== "object") return "未知玩家";
  const id = player.player_id !== undefined ? player.player_id : player.id;
  const name = playerName(player);
  const idPart = id !== undefined && id !== null ? `#${id} ` : "";
  if (player.mmr !== undefined && player.mmr !== null) {
    return `${idPart}${name}（MMR ${player.mmr}）`;
  }
  return `${idPart}${name}`;
}

export function filterPlayers(players, query) {
  const list = Array.isArray(players) ? players : [];
  const q = typeof query === "string" ? query.trim().toLowerCase() : "";
  if (!q) return list.slice();
  const numeric = /^#?\d+$/.test(q) ? q.replace(/^#/, "") : null;
  return list.filter((player) => {
    if (!player || typeof player !== "object") return false;
    const nick = player.nickname ? String(player.nickname).toLowerCase() : "";
    if (nick.includes(q)) return true;
    if (numeric !== null) {
      const id = player.player_id !== undefined ? player.player_id : player.id;
      if (id !== undefined && id !== null && String(id) === numeric) return true;
    }
    return false;
  });
}

export function candidatePlayers(state) {
  const players = state && Array.isArray(state.players) ? state.players : [];
  return players.filter((player) => {
    if (!player) return false;
    if (player.candidate !== undefined && player.candidate !== null) {
      return Boolean(player.candidate);
    }
    return Boolean(player.willing_captain) && !player.excluded;
  });
}

export function excludedCandidates(state) {
  const players = state && Array.isArray(state.players) ? state.players : [];
  return players.filter(
    (player) => player && Boolean(player.willing_captain) && Boolean(player.excluded),
  );
}

export function sortedCaptains(captains) {
  const list = Array.isArray(captains) ? captains.filter(Boolean) : [];
  return list.slice().sort((a, b) => {
    const aActive = a.status === "active" ? 0 : 1;
    const bActive = b.status === "active" ? 0 : 1;
    if (aActive !== bActive) return aActive - bActive;
    const aSeed = Number.isFinite(Number(a.seed_no)) ? Number(a.seed_no) : 999;
    const bSeed = Number.isFinite(Number(b.seed_no)) ? Number(b.seed_no) : 999;
    if (aSeed !== bSeed) return aSeed - bSeed;
    return Number(a.player_id || 0) - Number(b.player_id || 0);
  });
}

export function activeCaptains(state) {
  const list = state && Array.isArray(state.captains) ? state.captains : [];
  return sortedCaptains(list).filter((c) => c.status === "active");
}

/**
 * Derive substitute rows (ranks 5/6) from public vote ranking + season captains
 * + captain_declines. Status: "waiting" | "active" | "declined".
 */
export function buildSubstituteRows(state, vote) {
  const captains = state && Array.isArray(state.captains) ? state.captains : [];
  const declines = state && Array.isArray(state.captain_declines) ? state.captain_declines : [];
  const declinedById = new Map();
  for (const item of declines) {
    if (item && item.player_id !== undefined && item.player_id !== null) {
      declinedById.set(Number(item.player_id), item);
    }
  }
  const captainById = new Map();
  for (const c of captains) {
    if (c && c.player_id !== undefined && c.player_id !== null) {
      captainById.set(Number(c.player_id), c);
    }
  }
  const hasPlayers = Array.isArray(state && state.players);
  const playerById = new Map();
  if (hasPlayers) {
    for (const p of state.players) {
      if (p && p.player_id !== undefined && p.player_id !== null) {
        playerById.set(Number(p.player_id), p);
      }
    }
  }
  const rows = new Map();
  const ensureRow = (playerId, seed = {}) => {
    const pid = Number(playerId);
    if (!Number.isFinite(pid) || pid <= 0) return null;
    if (!rows.has(pid)) {
      rows.set(pid, {
        player_id: pid,
        nickname: "",
        rank: null,
        mmr: null,
        ...seed,
      });
    }
    return rows.get(pid);
  };

  const ranking = vote && Array.isArray(vote.ranking) ? vote.ranking : [];
  for (const item of ranking) {
    if (!item || item.player_id === undefined || item.player_id === null) continue;
    const rankRaw = item.rank === undefined || item.rank === null ? null : Number(item.rank);
    const isSubstitute =
      item.substitute === true ||
      (item.elected !== true && (rankRaw === 5 || rankRaw === 6));
    if (!isSubstitute || item.elected === true) continue;
    const row = ensureRow(item.player_id, {
      nickname: item.nickname || "",
      rank: rankRaw,
      mmr: item.mmr !== undefined && item.mmr !== null ? Number(item.mmr) : null,
    });
    if (!row) continue;
    if (!row.nickname && item.nickname) row.nickname = item.nickname;
    if (row.rank === null && rankRaw !== null) row.rank = rankRaw;
  }

  for (const c of captains) {
    if (!c || c.player_id === undefined || c.player_id === null) continue;
    if (c.elected_via !== "substitute") continue;
    const row = ensureRow(c.player_id, {
      nickname: c.nickname || "",
      rank: null,
      mmr: null,
    });
    if (!row) continue;
    if (!row.nickname && c.nickname) row.nickname = c.nickname;
  }

  for (const [pid, decline] of declinedById.entries()) {
    const row = ensureRow(pid, {
      nickname: decline.nickname || "",
      rank: null,
      mmr: null,
    });
    if (!row) continue;
    if (!row.nickname && decline.nickname) row.nickname = decline.nickname;
  }

  const out = [];
  for (const [pid, row] of rows.entries()) {
    const cap = captainById.get(pid) || null;
    const decline = declinedById.get(pid) || null;
    const isActive = Boolean(cap && cap.status === "active");
    const isDeclined = Boolean(decline);
    const isRetired = Boolean(cap && cap.status !== "active" && !isDeclined);
    const isUnavailable = hasPlayers && !playerById.has(pid);
    let status = "waiting";
    if (isDeclined) status = "declined";
    else if (isRetired) status = "withdrawn";
    else if (isUnavailable) status = "unavailable";
    else if (isActive) status = "active";
    out.push({
      player_id: pid,
      nickname: row.nickname || (cap && cap.nickname) || (decline && decline.nickname) || "",
      rank: row.rank,
      mmr: row.mmr,
      status,
      active: isActive && !isDeclined && !isUnavailable,
      declined: isDeclined,
      retired: isRetired,
      unavailable: isUnavailable,
      canDecline: !isDeclined && !isRetired && !isUnavailable,
      elected_via: cap ? cap.elected_via : null,
      decline_reason: decline ? decline.reason || "" : "",
    });
  }
  out.sort((a, b) => {
    const aRank = a.rank === null ? 999 : a.rank;
    const bRank = b.rank === null ? 999 : b.rank;
    if (aRank !== bRank) return aRank - bRank;
    return a.player_id - b.player_id;
  });
  return out;
}

/** Availability flags for the season lifecycle controls. */
export function seasonControlsState(state) {
  const season = state && state.season ? state.season : null;
  const status = state && state.status ? state.status : null;
  const thresholds = state && state.thresholds ? state.thresholds : {};
  const relock = state && state.relock ? state.relock : null;
  const period = state && state.current_period ? state.current_period : null;
  const needPlayers = Number(thresholds.need_players) || 0;
  const needCandidates = Number(thresholds.need_candidates) || 0;
  const met = thresholds.met === true;
  const periodsTotal =
    season && season.periods_total !== null && season.periods_total !== undefined
      ? Number(season.periods_total)
      : null;
  const periodNo =
    period && period.period_no !== null && period.period_no !== undefined
      ? Number(period.period_no)
      : null;
  const hasUnsettledPeriod = Boolean(period && period.status !== "settled");
  const terminal = status === "finished" || status === "ended_early";
  const statusLabel = seasonStatusLabel(status);

  const parts = [];
  if (needPlayers > 0) parts.push(`还差 ${needPlayers} 名有效报名者`);
  if (needCandidates > 0) parts.push(`还差 ${needCandidates} 位愿意当话事人的候选`);

  const relockStage = status === "score_public" || status === "score_locked";
  const relockMet = relock ? relock.met === true : met;
  const relockNeeded = relock ? relock.needed === true : !met;
  const relockRegistered = Number(
    relock && relock.registered_count !== undefined
      ? relock.registered_count
      : state && state.season_signup_count !== undefined
        ? state.season_signup_count
        : state && state.signup_count !== undefined
          ? state.signup_count
          : 0,
  );
  const relockCandidates = Number(
    relock && relock.candidate_count !== undefined
      ? relock.candidate_count
      : state && state.current_candidate_count !== undefined
        ? state.current_candidate_count
        : 0,
  );
  const relockNeedPlayers = Number(
    relock && relock.need_players !== undefined
      ? relock.need_players
      : thresholds.min_registered_players !== undefined
        ? Math.max(0, Number(thresholds.min_registered_players) - relockRegistered)
        : 0,
  );
  const relockNeedCandidates = Number(
    relock && relock.need_candidates !== undefined
      ? relock.need_candidates
      : thresholds.min_candidates !== undefined
        ? Math.max(0, Number(thresholds.min_candidates) - relockCandidates)
        : 0,
  );
  let relockHint = "";
  if (!relockStage) {
    relockHint = `仅首轮名单锁定后且投票开启前可用（当前：${statusLabel}）。`;
  } else if (!relockMet) {
    const rparts = [];
    if (relockNeedPlayers > 0) rparts.push(`还差 ${relockNeedPlayers} 名报名者`);
    if (relockNeedCandidates > 0) {
      rparts.push(`还差 ${relockNeedCandidates} 位愿意当话事人的报名者`);
    }
    relockHint = `当前人数不足（有效报名 ${relockRegistered}、愿意当话事人 ${relockCandidates}），补齐后可重新锁定首轮名单并重新公示 24 小时${
      rparts.length ? `（${rparts.join("；")}）` : ""
    }。`;
  } else if (relockNeeded) {
    relockHint =
      "首轮名单内有效报名或候选不足：可按当前有效报名者/候选重新锁定首轮名单，并重新公示 24 小时（保留报名、原始关系与历史审核审计）。";
  } else {
    relockHint =
      "按当前有效报名者/候选重新生成首轮名单并重新公示 24 小时；保留报名、原始关系与历史审核审计，投票开启后不可重锁。";
  }

  return {
    hasSeason: Boolean(season),
    status,
    terminal,
    canInit: !season,
    canUpdateLeague: Boolean(season),
    canCloseRegistration: status === "signup" && met,
    closeRegistrationBlocked: status === "signup" && !met,
    closeRegistrationHint:
      status === "signup"
        ? met
          ? "门槛已满足，可锁定首轮名单并进入分数公示（赛季报名继续开放）。"
          : `门槛未满足：${parts.join("；")}`
        : relockStage
          ? relockHint
          : `仅报名期或首轮名单锁定后（投票前）可用（当前：${statusLabel}）。`,
    canRelockInitialRoster: relockStage && relockMet,
    relockStage,
    relockMet,
    relockNeeded,
    relockHint,
    canReopenRegistration: false,
    canLockScore: status === "score_public",
    canExtendScoreLock: status === "score_public",
    canScoreCorrect: status === "score_public",
    canOpenVote: status === "score_locked" && met,
    canCloseVote: status === "captain_vote",
    canExcludeCandidates:
      Boolean(season) && ["signup", "score_public", "score_locked"].includes(status),
    canWithdrawCaptain: ["captains_set", "ongoing"].includes(status),
    canDeclineCaptain: ["captains_set", "ongoing"].includes(status),
    canEndSeason: Boolean(season) && !terminal,
    canSeedTitles: !period && !["ongoing", "finished", "ended_early"].includes(status),
    canOpenNextPeriod:
      ["captains_set", "ongoing"].includes(status) &&
      !hasUnsettledPeriod &&
      (periodsTotal === null || periodNo === null || periodNo < periodsTotal),
    hasUnsettledPeriod,
  };
}

/** Teams for period ops: prefer ops/state replayed teams, fallback to bracket. */
export function periodTeams(state, bracketData) {
  const cp = state && state.current_period ? state.current_period : null;
  if (cp && Array.isArray(cp.teams) && cp.teams.length) return cp.teams;
  return bracketData && Array.isArray(bracketData.teams) ? bracketData.teams : [];
}

/** Registered roster_changes (incl. no_show) for current period from ops state. */
export function periodRosterChanges(state) {
  const cp = state && state.current_period ? state.current_period : null;
  return cp && Array.isArray(cp.roster_changes) ? cp.roster_changes : [];
}

/** Players ever associated with a team (base + substitutes in), for no-show. */
export function teamEverMembers(team) {
  if (!team || typeof team !== "object") return [];
  if (Array.isArray(team.ever_members) && team.ever_members.length) {
    return team.ever_members
      .filter((member) => member && typeof member === "object" && member.player_id != null)
      .map((member) => ({
        player_id: Number(member.player_id),
        nickname: member.nickname || "",
        role: member.role || (member.is_captain ? "captain" : "pokemon"),
      }));
  }
  return teamMembers(team);
}

/** Availability flags for the period ops section. */
export function periodControlsState(state, periodData, bracketData) {
  const seasonStatus = state && state.status ? state.status : null;
  const terminal = seasonStatus === "finished" || seasonStatus === "ended_early";
  const currentPeriod = state && state.current_period ? state.current_period : null;
  const period = (periodData && periodData.period) || currentPeriod || null;
  const status = period ? period.status : null;
  const teams = periodTeams(state, bracketData);
  return {
    hasPeriod: Boolean(period),
    periodId: period && period.id !== undefined && period.id !== null ? period.id : null,
    periodStatus: status,
    terminal,
    teams,
    hasTeams: teams.length > 0,
    canEditMatch: Boolean(period) && status === "drafted" && !terminal,
    canRosterChange: Boolean(period) && status === "drafted" && !terminal,
    canNoShow:
      Boolean(period) &&
      ["drafting", "drafted"].includes(status) &&
      !terminal,
    canPreviewSettle: Boolean(period),
    canConfirmSettle: Boolean(period) && status === "drafted" && !terminal,
  };
}

/** Display label for bracket team / match team brief / settlement brief. */
export function teamLabel(team) {
  if (!team || typeof team !== "object") return "待定";
  const rawSeed = team.seed_no;
  const seedNo =
    rawSeed !== null && rawSeed !== undefined && rawSeed !== ""
      ? Number(rawSeed)
      : null;
  let captainName = "";
  if (team.captain && typeof team.captain === "object" && team.captain.nickname) {
    captainName = String(team.captain.nickname).trim();
  } else if (typeof team.captain_nickname === "string" && team.captain_nickname.trim()) {
    captainName = team.captain_nickname.trim();
  } else if (Array.isArray(team.members)) {
    const captain = team.members.find(
      (member) => member && (member.role === "captain" || member.is_captain === true),
    );
    if (captain && captain.nickname) captainName = String(captain.nickname).trim();
  }
  if (seedNo !== null && Number.isFinite(seedNo)) {
    return captainName ? `${seedNo} 号种子队（${captainName}）` : `${seedNo} 号种子队`;
  }
  if (captainName) return captainName;
  const id = team.team_id !== undefined && team.team_id !== null ? team.team_id : team.id;
  if (id !== undefined && id !== null) return `队 #${id}`;
  return "待定";
}

export function teamMembers(team) {
  if (!team || typeof team !== "object") return [];
  if (!Array.isArray(team.members)) return [];
  return team.members
    .filter((member) => member && typeof member === "object" && member.player_id != null)
    .map((member) => ({
      player_id: Number(member.player_id),
      nickname: member.nickname || "",
      role: member.role || (member.is_captain ? "captain" : "pokemon"),
      sp: member.sp !== undefined ? member.sp : null,
    }));
}

/**
 * Eligible substitute candidates for a selected team: from state.players,
 * excluding active captains and players already in any team's base roster.
 * (Being excluded from the captain candidate pool does NOT remove a player
 * from the effective registrant pool, so they remain substitute-eligible.)
 * Backend performs the full validation (previous substitutions, etc.).
 */
export function substituteCandidateOptions(state, bracketData, teamId) {
  const players = state && Array.isArray(state.players) ? state.players : [];
  const teams = periodTeams(state, bracketData);
  const cp = state && state.current_period && typeof state.current_period === "object"
    ? state.current_period
    : {};
  const captainIds = new Set();
  const identity =
    cp.captain_identity && typeof cp.captain_identity === "object"
      ? cp.captain_identity
      : null;
  if (identity) {
    // Current-period launch identity + seats only; a player promoted to active
    // season_captains for the NEXT period remains substitute-eligible here.
    for (const id of Array.isArray(identity.formal_ids) ? identity.formal_ids : []) {
      captainIds.add(Number(id));
    }
    for (const id of Array.isArray(identity.seated_ids) ? identity.seated_ids : []) {
      captainIds.add(Number(id));
    }
  } else {
    for (const c of state && Array.isArray(state.captains) ? state.captains : []) {
      if (c && c.status === "active") captainIds.add(Number(c.player_id));
    }
    for (const c of Array.isArray(cp.captains) ? cp.captains : []) {
      if (c && c.player_id !== null && c.player_id !== undefined) {
        captainIds.add(Number(c.player_id));
      }
    }
  }
  const assignedIds = new Set();
  for (const team of teams) {
    if (Array.isArray(team.base_member_ids)) {
      for (const id of team.base_member_ids) assignedIds.add(Number(id));
    }
    if (Array.isArray(team.member_ids)) {
      for (const id of team.member_ids) assignedIds.add(Number(id));
    }
    if (Array.isArray(team.substitute_in_ids)) {
      for (const id of team.substitute_in_ids) assignedIds.add(Number(id));
    }
    for (const member of teamMembers(team)) assignedIds.add(member.player_id);
  }
  // Global per-period substitute/out history (backend duplicate checks).
  for (const change of periodRosterChanges(state)) {
    if (!change || typeof change !== "object") continue;
    if (change.kind === "substitute" || change.kind === "less_one") {
      if (change.out_player_id !== null && change.out_player_id !== undefined) {
        assignedIds.add(Number(change.out_player_id));
      }
      if (change.in_player_id !== null && change.in_player_id !== undefined) {
        assignedIds.add(Number(change.in_player_id));
      }
    }
  }
  const selected = teams.find((team) => Number(team.team_id) === Number(teamId));
  if (selected) {
    if (Array.isArray(selected.base_member_ids)) {
      for (const id of selected.base_member_ids) assignedIds.add(Number(id));
    }
    if (Array.isArray(selected.ever_member_ids)) {
      for (const id of selected.ever_member_ids) assignedIds.add(Number(id));
    }
    for (const member of teamMembers(selected)) assignedIds.add(member.player_id);
  }
  return players.filter((player) => {
    if (!player || player.player_id === null || player.player_id === undefined) return false;
    const pid = Number(player.player_id);
    if (!Number.isFinite(pid) || pid <= 0) return false;
    if (player.status && !["registered", "active"].includes(player.status)) return false;
    if (captainIds.has(pid)) return false;
    if (assignedIds.has(pid)) return false;
    return true;
  });
}

export function formatMmr(mmr) {
  if (mmr === null || mmr === undefined || mmr === "") return "—";
  return String(mmr);
}

export function formatConfidence(value) {
  if (value === null || value === undefined || value === "") return "—";
  const num = Number(value);
  if (!Number.isFinite(num)) return "—";
  const pct = num >= 0 && num <= 1 ? Math.round(num * 100) : Math.round(num);
  return `${pct}%`;
}

export function formatExtracted(extracted) {
  if (extracted === null || extracted === undefined || extracted === "") return "";
  if (typeof extracted !== "object" || Array.isArray(extracted)) {
    return typeof extracted === "string" ? extracted : JSON.stringify(extracted);
  }
  const parts = [];
  if (extracted.nickname !== undefined && extracted.nickname !== null && extracted.nickname !== "") {
    parts.push(`昵称：${extracted.nickname}`);
  }
  if (extracted.mmr !== undefined && extracted.mmr !== null && extracted.mmr !== "") {
    parts.push(`识别 MMR：${extracted.mmr}`);
  }
  if (extracted.confidence !== undefined && extracted.confidence !== null) {
    parts.push(`置信度：${formatConfidence(extracted.confidence)}`);
  }
  for (const [key, value] of Object.entries(extracted)) {
    if (key === "nickname" || key === "mmr" || key === "confidence") continue;
    if (value === null || value === undefined || value === "") continue;
    const text = typeof value === "object" ? JSON.stringify(value) : String(value);
    parts.push(`${key}：${text}`);
  }
  return parts.join(" · ");
}

export function formatAuditPayload(payload) {
  if (payload === null || payload === undefined || payload === "") return "（无 payload）";
  if (typeof payload === "string") {
    try {
      const parsed = JSON.parse(payload);
      return JSON.stringify(parsed, null, 2);
    } catch (_err) {
      return payload;
    }
  }
  try {
    return JSON.stringify(payload, null, 2);
  } catch (_err) {
    return String(payload);
  }
}

export function auditActorLabel(item) {
  if (!item || typeof item !== "object") return "—";
  const type = item.actor_type || item.actorType || "";
  const id = item.actor_id !== undefined ? item.actor_id : item.actorId;
  if (type === "ops") return "运营";
  if (type === "player") return id !== null && id !== undefined ? `玩家 #${id}` : "玩家";
  if (type === "system") return "系统";
  if (type) return id !== null && id !== undefined ? `${type} #${id}` : String(type);
  return id !== null && id !== undefined ? `#${id}` : "—";
}

const AUDIT_TARGET_TYPE_LABELS = {
  season: "赛季",
  period: "期次",
  player: "玩家",
  team: "队伍",
  match: "比赛",
  period_match: "比赛",
  score_dispute: "分数异议",
  player_report: "举报",
  roster_change: "名单变更",
  title_defs: "称号字典",
  ops_session: "运营会话",
};

export function auditTargetLabel(item) {
  if (!item || typeof item !== "object") return "—";
  const type = item.target_type || item.targetType || "";
  const id = item.target_id !== undefined ? item.target_id : item.targetId;
  const hasType = Boolean(type);
  const hasId = id !== null && id !== undefined && id !== "";
  if (!hasType && !hasId) return "—";
  const typeLabel = hasType ? AUDIT_TARGET_TYPE_LABELS[String(type)] || String(type) : "";
  if (!hasId) return typeLabel;
  return typeLabel ? `${typeLabel} #${id}` : `#${id}`;
}

export function sortAuditItems(items) {
  const list = Array.isArray(items) ? items.filter(Boolean) : [];
  return list.slice().sort((a, b) => {
    const aId = Number(a.id);
    const bId = Number(b.id);
    if (Number.isFinite(aId) && Number.isFinite(bId) && aId !== bId) return bId - aId;
    return String(b.created_at || "").localeCompare(String(a.created_at || ""));
  });
}

// ---------------------------------------------------------------------------
// Result message helpers
// ---------------------------------------------------------------------------

function fallbackReasonLabel(reason) {
  if (reason === "stage_not_signup") return "当前不在报名期";
  if (reason === "dependencies") return "存在关联数据";
  return reason ? String(reason) : "服务端规则限制";
}

export function deletePlayerResultMessage(result) {
  if (!result || typeof result !== "object") return "操作完成";
  const name = result.nickname || `玩家 #${result.player_id}`;
  const id = result.player_id !== undefined ? result.player_id : "—";
  if (result.deleted || result.actual_mode === "delete") {
    return `已删除玩家 #${id}（${name}）。`;
  }
  if (result.fallback) {
    return `已匿名化玩家 #${id}（请求删除，但${fallbackReasonLabel(result.fallback_reason)}，已自动转为匿名化；新昵称：${name}）。`;
  }
  return `已匿名化玩家 #${id}（新昵称：${name}）。`;
}

export function withdrawCaptainResultMessage(result) {
  if (!result || typeof result !== "object") return "操作完成";
  const name = result.nickname || `玩家 #${result.player_id}`;
  if (result.already_withdrawn) {
    return `${name} 此前已登记弃权/退出（幂等，未重复记账）。`;
  }
  const parts = [`已登记 ${name} 弃权/退出`];
  const penalty = result.penalty;
  if (penalty) {
    parts.push(
      penalty.already_exists
        ? "临阵脱逃 -7 此前已记（未重复记账）"
        : `记临阵脱逃 ${penalty.delta ?? -7}（${penalty.board === "captain" ? "话事人 track" : "宝可梦 track"}）`,
    );
  }
  if (result.substitute) {
    const sub = result.substitute;
    const subName = sub.nickname || `玩家 #${sub.player_id}`;
    parts.push(
      `候补 ${subName}${sub.rank !== undefined && sub.rank !== null ? `（第 ${sub.rank} 名）` : ""}递补并重排种子`,
    );
  } else if (result.ended_early) {
    parts.push("候补已用尽，赛季提前结束");
  }
  if (result.current_period_effect === "deferred_to_next_period") {
    parts.push("当前期非 idle，席位调整顺延到下一期");
  } else if (result.current_period_effect === "applied") {
    parts.push("当前 idle 期席位已同步更新");
  }
  return `${parts.join("；")}。`;
}

export function declineCaptainResultMessage(result) {
  if (!result || typeof result !== "object") return "操作完成";
  const name = result.nickname || `玩家 #${result.player_id}`;
  if (result.already_declined) {
    return `${name} 此前已登记拒绝接任（幂等，未重复记账）。`;
  }
  const parts = [`已登记 ${name} 拒绝接任`];
  if (result.removed_active) parts.push("已移除其在任候补席位");
  const penalty = result.penalty;
  if (penalty) {
    parts.push(
      penalty.already_exists
        ? "临阵脱逃 -7 此前已记（未重复记账）"
        : `记临阵脱逃 ${penalty.delta ?? -7}`,
    );
  }
  if (result.substitute) {
    const sub = result.substitute;
    const subName = sub.nickname || `玩家 #${sub.player_id}`;
    parts.push(
      `候补 ${subName}${sub.rank !== undefined && sub.rank !== null ? `（第 ${sub.rank} 名）` : ""}递补并重排种子`,
    );
  } else if (result.ended_early) {
    parts.push("候补已用尽，赛季提前结束");
  } else if (result.vacancy_open === false) {
    parts.push("四席仍满，无候补递补");
  }
  if (result.current_period_effect === "deferred_to_next_period") {
    parts.push("当前期非 idle，席位调整顺延到下一期");
  }
  return `${parts.join("；")}。`;
}

export function noShowResultMessage(result, playerNameText = "") {
  if (!result || typeof result !== "object") return "操作完成";
  const name = playerNameText || `玩家 #${result.player_id ?? result.out_player_id ?? "—"}`;
  if (result.changed === false) {
    return `${name} 在该队此前已登记放鸽子（幂等，未重复记录）。`;
  }
  const parts = [`已登记放鸽子：${name}`];
  if (result.captain) {
    const penalty = result.linzhentaotao;
    if (penalty && penalty.inserted) {
      parts.push("在任话事人，记临阵脱逃 -7");
    } else if (penalty && penalty.already_exists) {
      parts.push("在任话事人，临阵脱逃 -7 此前已记（未重复）");
    } else {
      parts.push("在任话事人（尚未开始选人，未记 -7）");
    }
  } else {
    parts.push("不改变比赛成员名单");
  }
  return `${parts.join("；")}。`;
}

export function disputeResolveResultMessage(result) {
  if (!result || typeof result !== "object") return "操作完成";
  const name = result.target_nickname || `玩家 #${result.target_player_id ?? "—"}`;
  if (result.decision === "correct") {
    return `已更正 ${name} 的 MMR：${result.old_mmr ?? "—"} → ${result.new_mmr ?? "—"}（SP ${result.old_sp ?? "—"} → ${result.new_sp ?? "—"}）。`;
  }
  return `已驳回 ${name} 的分数异议。`;
}

export function reportResolveResultMessage(result) {
  if (!result || typeof result !== "object") return "操作完成";
  const name = result.target_nickname || `玩家 #${result.target_player_id ?? "—"}`;
  if (result.decision === "dismiss") {
    return `已驳回对 ${name} 的举报。`;
  }
  const actionLabel = resolutionActionLabel(result.action) || "无";
  const parts = [`举报对 ${name} 成立（处置：${actionLabel}）`];
  if (result.action === "correct_mmr") {
    parts.push(
      `MMR ${result.old_mmr ?? "—"} → ${result.new_mmr ?? "—"}（SP ${result.old_sp ?? "—"} → ${result.new_sp ?? "—"}）`,
    );
  }
  const player = result.player;
  if (player && typeof player === "object") {
    if (result.requested_action === "delete" && player.actual_mode === "anonymize") {
      parts.push(`因${fallbackReasonLabel(player.fallback_reason)}，已自动转为匿名化`);
    } else if (player.actual_mode === "delete") {
      parts.push("已物理删除该玩家");
    } else if (player.actual_mode === "anonymize") {
      parts.push("已匿名化并清理个人资料");
    } else if (result.action === "exclude" && player.candidate_count !== undefined) {
      parts.push(`剩余有效候选 ${player.candidate_count} 位`);
    }
  }
  return `${parts.join("；")}。`;
}

export function matchResultMessage(result) {
  if (!result || typeof result !== "object") return "操作完成";
  if (!result.changed && !result.final_slot_changed) return "赛果未发生变化。";
  const title = matchTitle(result) || "比赛";
  const parts = [`已保存 ${title} 赛果：${matchStatusLabel(result.status)}`];
  if (result.winner_team !== null && result.winner_team !== undefined) {
    const info =
      Number(result.winner_team) === Number(result.team_a)
        ? result.team_a_info
        : result.team_b_info;
    const label = teamLabel(info);
    parts.push(`胜者 ${label === "待定" ? `队 #${result.winner_team}` : label}`);
  }
  if (result.final_slot_changed) parts.push("已同步更新决赛队伍");
  return `${parts.join("；")}。`;
}

export function rosterChangeResultMessage(result) {
  if (!result || typeof result !== "object") return "操作完成";
  const kindLabel = result.kind === "substitute" ? "替补" : "少打";
  const outId = result.out_player_id ?? "—";
  const inPart =
    result.in_player_id !== null && result.in_player_id !== undefined
      ? `，换上玩家 #${result.in_player_id}`
      : "";
  const memberCount = Array.isArray(result.members)
    ? result.members.length
    : result.members !== undefined && result.members !== null
      ? result.members
      : "—";
  return `已登记${kindLabel}（序号 #${result.seq ?? "—"}）：换下玩家 #${outId}${inPart}；该队当前成员 ${memberCount} 人。`;
}

// ---------------------------------------------------------------------------
// Settlement summary (preview / confirmed / already-settled snapshot)
// ---------------------------------------------------------------------------

function signedNumber(delta) {
  const num = Number(delta);
  if (!Number.isFinite(num)) return String(delta ?? "");
  return num > 0 ? `+${num}` : String(num);
}

export function settlementTeamBriefLabel(info) {
  if (!info || typeof info !== "object") return "待定";
  return teamLabel(info);
}

export function settlementMatchRows(result) {
  const resultMatches =
    result && Array.isArray(result.matches) && result.matches.length
      ? result.matches
      : null;
  const summaryMatches =
    result && result.summary && Array.isArray(result.summary.matches)
      ? result.summary.matches
      : [];
  const source = resultMatches || summaryMatches;
  return source.map((match) => {
    const sideA = match.team_a_info
      ? match.team_a_info
      : match.team_a !== null && match.team_a !== undefined
        ? { team_id: match.team_a }
        : null;
    const sideB = match.team_b_info
      ? match.team_b_info
      : match.team_b !== null && match.team_b !== undefined
        ? { team_id: match.team_b }
        : null;
    const winnerId = match.winner_team ?? null;
    let winnerLabel = "";
    if (winnerId !== null && winnerId !== undefined) {
      const winnerInfo =
        Number(winnerId) === Number(match.team_a) ? match.team_a_info : match.team_b_info;
      const label = teamLabel(winnerInfo);
      winnerLabel = label === "待定" ? `队 #${winnerId}` : label;
    }
    return {
      id: match.id ?? null,
      title: match.stage_label || match.label || matchTitle(match),
      sideA: sideA ? teamLabel(sideA) : "待定",
      sideB: sideB ? teamLabel(sideB) : "待定",
      status: match.status || "",
      statusLabel: match.status ? matchStatusLabel(match.status) : "—",
      winnerLabel,
      score: matchScoreText(match),
    };
  });
}

export function summarizeSettlementResult(result) {
  const data = result && typeof result === "object" ? result : {};
  const summary = data.summary && typeof data.summary === "object" ? data.summary : {};
  const isPreview = Boolean(data.preview && !data.confirmed);
  const alreadySettled = Boolean(data.already_settled);
  const kind = isPreview ? "preview" : alreadySettled ? "settled_snapshot" : "settled";
  const title = isPreview ? "结算预演" : alreadySettled ? "已结算快照" : "结算完成";

  const matches = settlementMatchRows(data);
  const finalTeams =
    data.final_teams && typeof data.final_teams === "object"
      ? data.final_teams
      : summary.final_teams && typeof summary.final_teams === "object"
        ? summary.final_teams
        : {};
  const finalMatch = data.final || summary.final || null;
  let championLabel = "";
  if (finalTeams.winner) {
    championLabel = teamLabel(finalTeams.winner);
  } else if (finalMatch && finalMatch.winner_team !== null && finalMatch.winner_team !== undefined) {
    const winnerInfo =
      Number(finalMatch.winner_team) === Number(finalMatch.team_a)
        ? finalMatch.team_a_info
        : finalMatch.team_b_info;
    const label = teamLabel(winnerInfo);
    championLabel = label === "待定" ? `队 #${finalMatch.winner_team}` : label;
  } else if (finalTeams.team_a && finalTeams.team_b) {
    const fallen = finalMatch && finalMatch.status === "void" ? "作废" : "待定";
    championLabel = fallen === "作废" ? "决赛作废，无冠军" : "";
  }

  const rawMembers =
    Array.isArray(data.members_by_match) && data.members_by_match.length
      ? data.members_by_match
      : Array.isArray(summary.members_by_match)
        ? summary.members_by_match
        : [];
  const members = rawMembers.map((entry) => {
    const teams = [];
    for (const key of ["team_a", "team_b"]) {
      const team = entry && entry[key];
      if (!team || typeof team !== "object") continue;
      const list = Array.isArray(team.members) ? team.members : [];
      const names = list
        .map((member) => {
          if (!member || typeof member !== "object") return "";
          if (member.nickname) return String(member.nickname);
          if (member.player_id !== undefined && member.player_id !== null) {
            return `玩家 #${member.player_id}`;
          }
          return "";
        })
        .filter(Boolean);
      const countRaw = team.member_count;
      const count = Number.isFinite(Number(countRaw)) ? Number(countRaw) : names.length;
      teams.push({
        label: teamLabel(team),
        count,
        names,
      });
    }
    return {
      matchId: entry && entry.match_id !== undefined ? entry.match_id : null,
      title:
        (entry && (entry.stage_label || entry.label)) ||
        matchTitle(entry || {}) ||
        "比赛",
      teams,
    };
  });

  const rawTitles =
    Array.isArray(data.events_by_title) && data.events_by_title.length
      ? data.events_by_title
      : Array.isArray(summary.by_title)
        ? summary.by_title
        : [];
  const titles = rawTitles.map((item) => ({
    code: item.title_code || item.code || "",
    name: item.name || item.title_name || item.title_code || "称号",
    count: Number(item.count) || 0,
    delta: Number(item.delta) || 0,
    deltaLabel: signedNumber(item.delta),
  }));

  const onceMixed =
    data.once_mixed && typeof data.once_mixed === "object" ? data.once_mixed : {};
  const ledger = data.ledger && typeof data.ledger === "object" ? data.ledger : {};
  const encounters =
    data.encounters && typeof data.encounters === "object" ? data.encounters : {};

  const counts = [];
  const pushCount = (label, value) => {
    if (value === undefined || value === null || value === "") return;
    counts.push({ label, value: String(value) });
  };
  pushCount(
    "对局数",
    summary.match_count !== undefined ? summary.match_count : matches.length,
  );
  pushCount(
    "称号事件",
    data.events_count !== undefined && data.events_count !== null
      ? data.events_count
      : summary.event_count,
  );
  pushCount("选人事件", summary.draft_event_count);
  pushCount("对局事件", summary.match_event_count);
  pushCount(
    "一次性事件（老六/错付）",
    summary.once_mixed_event_count !== undefined
      ? summary.once_mixed_event_count
      : onceMixed.event_count,
  );
  pushCount(
    "积分流水写入",
    ledger.original_inserted !== undefined ? ledger.original_inserted : ledger.inserted,
  );
  pushCount("积分流水跳过", ledger.skipped);
  pushCount(
    "遭遇写入",
    encounters.inserted !== undefined && !alreadySettled
      ? encounters.inserted
      : encounters.planned,
  );
  pushCount("遭遇跳过", encounters.skipped);
  pushCount("老六/错付写入", onceMixed.inserted);
  pushCount("老六/错付跳过", onceMixed.skipped);
  pushCount("快照编号", data.snapshot_id !== undefined && data.snapshot_id !== null ? `#${data.snapshot_id}` : "");

  const warnings = [];
  if (isPreview) {
    warnings.push("以上为预演结果（未写入任何数据）；确认无误后点击「确认结算并落库」。");
  }
  if (alreadySettled) {
    warnings.push("本期已结算，返回已保存的结算快照（幂等，未重复写入）。");
  }
  if (data.season_finished) {
    warnings.push("本期为最后一期，结算后赛季状态为「赛季已结束」。");
  }
  if (data.snapshot_missing || (data.snapshot && data.snapshot.snapshot_missing)) {
    warnings.push("未找到历史结算快照内容，仅显示当前账本摘要。");
  }

  return {
    kind,
    title,
    isPreview,
    alreadySettled,
    confirmed: Boolean(data.confirmed),
    canSettle: data.can_settle !== false,
    periodId: data.period_id ?? null,
    periodNo: data.period_no ?? null,
    status: data.status || null,
    seasonStatus: data.season_status || null,
    seasonFinished: Boolean(data.season_finished),
    settledAt: data.settled_at || null,
    confirmedBy: data.confirmed_by || null,
    counts,
    matches,
    championLabel,
    finalTeamA:
      finalTeams.team_a || (finalMatch && finalMatch.team_a_info) || null,
    finalTeamB:
      finalTeams.team_b || (finalMatch && finalMatch.team_b_info) || null,
    members,
    titles,
    onceMixed: {
      qualified: Boolean(onceMixed.qualified),
      eventCount:
        onceMixed.event_count !== undefined
          ? Number(onceMixed.event_count) || 0
          : 0,
      inserted:
        onceMixed.inserted !== undefined ? Number(onceMixed.inserted) || 0 : null,
    },
    warnings,
  };
}

export function settlementResultMessage(result) {
  if (!result || typeof result !== "object") return "操作完成";
  if (result.already_settled) {
    return "本期此前已结算（幂等），已返回已保存的结算快照。";
  }
  const ledger = result.ledger && typeof result.ledger === "object" ? result.ledger : {};
  const encounters =
    result.encounters && typeof result.encounters === "object" ? result.encounters : {};
  const inserted = ledger.inserted ?? 0;
  const skipped = ledger.skipped ?? 0;
  const parts = [
    `本期结算完成：写入积分流水 ${inserted} 条（跳过 ${skipped} 条）${skipped > 0 ? "，跳过项为选人阶段已入账的幂等流水" : ""}`,
    `遭遇 ${encounters.inserted ?? 0} 条`,
  ];
  if (result.snapshot_id !== undefined && result.snapshot_id !== null) {
    parts.push(`结算快照 #${result.snapshot_id}`);
  }
  if (result.season_finished) parts.push("赛季已结束");
  return `${parts.join("；")}。`;
}

export function electedViaText(via) {
  return electedViaLabel(via) || "—";
}

export function formatTime(value, fallback = "—") {
  return formatDateTime(value) || fallback;
}
