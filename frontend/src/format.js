// 展示格式化工具（纯函数）：时间一律按 Asia/Shanghai（UTC+8）展示，
// 不依赖运行环境本地时区，便于在 node --test 中做确定性断言。

const SHANGHAI_OFFSET_MS = 8 * 60 * 60 * 1000;

function pad2(n) {
  return String(n).padStart(2, "0");
}

export function parseDate(value) {
  if (value instanceof Date) return Number.isNaN(value.getTime()) ? null : value;
  if (typeof value === "number" && Number.isFinite(value)) return new Date(value);
  if (typeof value !== "string" || !value.trim()) return null;
  let raw = value.trim().replace(" ", "T");
  // JS 规范只保证 3 位毫秒；SQLite/Python 产出 6 位微秒时截到 3 位。
  raw = raw.replace(/(\.\d{3})\d+/, "$1");
  // 没有时区后缀的 ISO 字符串按 UTC 处理（后端存储统一 UTC）。
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(raw)) raw += "Z";
  const d = new Date(raw);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** e.g. 2026年12月23日 20:30（Asia/Shanghai）；非法输入返回 ""。 */
export function formatDateTime(value) {
  const d = parseDate(value);
  if (!d) return "";
  const local = new Date(d.getTime() + SHANGHAI_OFFSET_MS);
  const y = local.getUTCFullYear();
  const m = local.getUTCMonth() + 1;
  const day = local.getUTCDate();
  const hh = pad2(local.getUTCHours());
  const mm = pad2(local.getUTCMinutes());
  return `${y}年${m}月${day}日 ${hh}:${mm}`;
}

export function formatDateTimeOr(value, fallback = "—") {
  return formatDateTime(value) || fallback;
}

/** e.g. "约 23 小时 59 分钟" / "不到 1 分钟" / "已结束"。 */
export function formatRemaining(ms) {
  if (ms === null || ms === undefined || ms === "") return "";
  const num = Number(ms);
  if (!Number.isFinite(num)) return "";
  const totalSeconds = Math.floor(num / 1000);
  if (totalSeconds <= 0) return "已结束";
  if (totalSeconds < 60) return "不到 1 分钟";
  const days = Math.floor(totalSeconds / 86400);
  const hours = Math.floor((totalSeconds % 86400) / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const parts = [];
  if (days > 0) parts.push(`${days} 天`);
  if (hours > 0) parts.push(`${hours} 小时`);
  if (days === 0 && minutes > 0) parts.push(`${minutes} 分钟`);
  if (!parts.length) return "不到 1 分钟";
  return `约 ${parts.join(" ")}`;
}

/** SP = (MMR + 50) // 100（half-up），与后端 app/services/scoring.sp 一致。 */
export function spFromMmr(mmr) {
  const num = Number(mmr);
  if (!Number.isFinite(num) || !Number.isInteger(num) || num < 0) return null;
  return Math.floor((num + 50) / 100);
}

/** [1,3] / "1,3" -> "1、3 号位"；空 -> "未填写"。 */
export function formatPositions(positions) {
  let list = positions;
  if (typeof list === "string") {
    list = list
      .split(",")
      .map((part) => part.trim())
      .filter(Boolean)
      .map(Number);
  }
  if (!Array.isArray(list)) return "未填写";
  const nums = [...new Set(list.map(Number).filter((n) => Number.isInteger(n) && n >= 1 && n <= 5))].sort(
    (a, b) => a - b,
  );
  if (!nums.length) return "未填写";
  return `${nums.join("、")} 号位`;
}

export const SEASON_STATUS_LABELS = {
  signup: "报名中",
  score_public: "分数公示中",
  score_locked: "分数已锁定",
  captain_vote: "话事人投票中",
  captains_set: "话事人已产生",
  ongoing: "比赛进行中",
  finished: "赛季已结束",
  ended_early: "赛季提前结束",
};

export function seasonStatusLabel(status) {
  if (!status) return "尚未开始";
  return SEASON_STATUS_LABELS[status] || String(status);
}

export function roleLabel(role, willingCaptain = false) {
  if (role === "captain") return "话事人（队长）";
  if (willingCaptain) return "宝可梦（队员）· 愿意当话事人（队长）";
  return "宝可梦（队员）";
}

export const REPORT_KINDS = [
  { value: "smurf", label: "疑似小号 / 借号" },
  { value: "impersonation", label: "冒充他人" },
  { value: "other", label: "其他违规" },
];

export function reportKindLabel(kind) {
  const hit = REPORT_KINDS.find((item) => item.value === kind);
  return hit ? hit.label : kind ? String(kind) : "其他违规";
}

export const REPORT_STATUS_LABELS = {
  pending_manual: "待人工核实",
  resolved_upheld: "举报成立",
  resolved_dismissed: "已驳回",
};

export function reportStatusLabel(status) {
  return REPORT_STATUS_LABELS[status] || (status ? String(status) : "—");
}

export const DISPUTE_STATUS_LABELS = {
  pending_confirm: "待运营确认",
  pending_manual: "待人工复核",
  auto_rejected: "已自动驳回（分数一致）",
  appealed: "已申诉 · 待人工复核",
  resolved_correct: "已更正分数",
  resolved_reject: "已驳回",
};

export function disputeStatusLabel(status) {
  return DISPUTE_STATUS_LABELS[status] || (status ? String(status) : "—");
}

export const RESOLUTION_ACTION_LABELS = {
  none: "无",
  correct_mmr: "更正 MMR",
  anonymize: "匿名化",
  delete: "删除",
  exclude: "移出候选",
};

export function resolutionActionLabel(action) {
  if (!action) return "";
  return RESOLUTION_ACTION_LABELS[action] || String(action);
}

export const ELECTED_VIA_LABELS = {
  main: "按票数当选",
  grudge: "恩怨数决胜",
  bond: "羁绊数决胜",
  lot: "抽签决胜",
  substitute: "候补递补",
};

export function electedViaLabel(via) {
  if (!via) return "";
  return ELECTED_VIA_LABELS[via] || String(via);
}

/** Only allow http(s) links from API data (e.g. public Steam league page). */
export function safeHttpUrl(value) {
  if (typeof value !== "string") return "";
  const trimmed = value.trim();
  return /^https?:\/\/\S+$/i.test(trimmed) ? trimmed : "";
}
