// 公示页辅助纯函数。

export const APPEALABLE_DISPUTE_STATUSES = ["pending_confirm", "pending_manual"];

/**
 * Normalize the viewer's "disputes against me" list from GET /api/scoreboard.
 *
 * Backend shape (app/services/season.py get_scoreboard):
 * `score_disputes_against_me: [{dispute_id, status, note, created_at,
 *   appealed, can_appeal, resolved_at, resolution_reason}]`.
 * Older/alternate key `disputes_against_me` is accepted as a fallback.
 */
export function normalizeDisputesAgainstMe(payload) {
  let raw = [];
  if (payload && Array.isArray(payload.score_disputes_against_me)) {
    raw = payload.score_disputes_against_me;
  } else if (payload && Array.isArray(payload.disputes_against_me)) {
    raw = payload.disputes_against_me;
  }
  const out = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const rawId = item.dispute_id !== undefined && item.dispute_id !== null ? item.dispute_id : item.id;
    const id = Number(rawId);
    if (!Number.isFinite(id) || id <= 0) continue;
    const status = typeof item.status === "string" && item.status ? item.status : "pending_confirm";
    const appealed = Boolean(item.appealed || item.appealed_at || status === "appealed");
    const appealable =
      typeof item.can_appeal === "boolean"
        ? Boolean(item.can_appeal) && !appealed
        : !appealed && APPEALABLE_DISPUTE_STATUSES.includes(status);
    out.push({
      id,
      status,
      appealed,
      appealable,
      note: typeof item.note === "string" ? item.note : null,
      created_at: item.created_at || null,
      resolved_at: item.resolved_at || null,
      resolution_reason: item.resolution_reason || null,
    });
  }
  return out;
}

export function disputeResultMessage(status) {
  switch (status) {
    case "pending_confirm":
      return "已提交：截图分数与公示不一致，待运营人工确认（不会自动更改 MMR）。";
    case "auto_rejected":
      return "已提交：截图分数与公示一致，已自动驳回。";
    case "pending_manual":
      return "已提交：截图已转运营人工复核。";
    default:
      return "已提交，等待运营处理。";
  }
}

/** Human-readable summary of vision extraction ({nickname, mmr, confidence}) or "". */
export function extractedSummary(extracted) {
  if (!extracted || typeof extracted !== "object") return "";
  const parts = [];
  if (typeof extracted.nickname === "string" && extracted.nickname) {
    parts.push(`昵称 ${extracted.nickname}`);
  }
  if (extracted.mmr !== undefined && extracted.mmr !== null) {
    parts.push(`天梯分 ${extracted.mmr}`);
  }
  if (typeof extracted.confidence === "number" && Number.isFinite(extracted.confidence)) {
    parts.push(`置信度 ${Math.round(extracted.confidence * 100)}%`);
  }
  return parts.join("，");
}
