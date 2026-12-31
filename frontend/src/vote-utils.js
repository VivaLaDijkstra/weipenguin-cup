// 投票页纯函数：选票勾选上限、整张选票比较、投票阶段判定、并列候选名。

export const MAX_BALLOT = 4;

function sortedIds(ids) {
  const list = ids && typeof ids !== "string" && typeof ids[Symbol.iterator] === "function" ? Array.from(ids) : ids || [];
  return [...new Set(list.map(Number).filter(Number.isFinite))].sort((a, b) => a - b);
}

/**
 * Toggle one candidate in a ballot of at most `max` distinct ids.
 * Returns {selected, error}; on error the previous selection is unchanged.
 */
export function toggleBallot(selectedIds, candidateId, max = MAX_BALLOT) {
  const selected = new Set(sortedIds(selectedIds));
  const id = Number(candidateId);
  if (!Number.isFinite(id)) {
    return { selected: [...selected].sort((a, b) => a - b), error: "候选人参数不合法" };
  }
  if (selected.has(id)) {
    selected.delete(id);
    return { selected: [...selected].sort((a, b) => a - b), error: "" };
  }
  if (selected.size >= max) {
    return { selected: [...selected].sort((a, b) => a - b), error: `最多投 ${max} 位候选人` };
  }
  selected.add(id);
  return { selected: [...selected].sort((a, b) => a - b), error: "" };
}

export function sameBallot(a, b) {
  const sa = new Set(sortedIds(a));
  const sb = new Set(sortedIds(b));
  if (sa.size !== sb.size) return false;
  for (const id of sa) {
    if (!sb.has(id)) return false;
  }
  return true;
}

/**
 * Map GET /api/vote payload to a UI phase:
 * empty | signup | pending | open | closed | terminated.
 * ended_early 只有在此前已关票（round_status=closed）时才显示最终名次；
 * 若投票进行中提前结束，round_status 仍为 open，显示 terminated（仅终止提示，不渲染名次）。
 */
export function votePhase(data) {
  if (!data || typeof data !== "object") return "empty";
  if (data.round_status === "closed") return "closed";
  if (data.round_status === "open") {
    if (data.status === "captain_vote") return "open";
    if (data.status === "ended_early") return "terminated";
    return "pending";
  }
  if (data.status === "ended_early") return "terminated";
  if (data.status === "signup") return "signup";
  if (data.status === "captains_set" || data.status === "ongoing" || data.status === "finished") {
    // 理论上关闭投票后 round_status 为 closed；兜底仍按已结束展示。
    return data.ranking && data.ranking.length ? "closed" : "pending";
  }
  return "pending";
}

/**
 * 投票状态是否必须立即应用（绕过 poll-defer 的延迟）：
 * 关闭/终止、阶段切换、或已收到失去投票资格（can_vote true→false）。
 */
export function isUrgentVoteUpdate(fresh, current) {
  const nextPhase = votePhase(fresh);
  const prevPhase = current ? votePhase(current) : null;
  if (nextPhase === "closed" || nextPhase === "terminated") return true;
  if (nextPhase !== prevPhase) return true;
  return Boolean(current && current.can_vote && fresh && !fresh.can_vote);
}

/**
 * 保存选票轮询刷新后的选区：未修改（dirty=false）时跟随服务端 my_votes；
 * 有未保存草稿（dirty=true）时保留草稿勾选，仅剔除已不在候选人里的 id。
 */
export function resolveBallotSelection(fresh, selected, dirty) {
  if (!dirty) return new Set(((fresh && fresh.my_votes) || []).map(Number));
  const candIds = new Set(((fresh && fresh.candidates) || []).map((c) => Number(c.player_id)));
  return new Set([...selected].map(Number).filter((id) => candIds.has(id)));
}

export function tiedCandidateNames(data) {
  if (!data) return [];
  const byId = new Map((data.candidates || []).map((c) => [Number(c.player_id), c.nickname]));
  return (data.tied_candidate_ids || []).map((rawId) => {
    const id = Number(rawId);
    return byId.get(id) || `玩家 #${id}`;
  });
}


/** 投票已结束/提前终止时的下一步直达入口。 */
export function voteNextStep(data) {
  if (!data || typeof data !== "object") return null;
  const phase = votePhase(data);
  if (phase !== "closed" && phase !== "terminated") return null;
  const status = data.status;
  if (status === "captains_set" || status === "ongoing") {
    return { href: "/period", label: "看本期名单" };
  }
  return { href: "/", label: "回首页" };
}

/**
 * Human eligibility hint for the voting page. No internal terms such as
 * "snapshot"; guests and logged-in-but-ineligible viewers get plain wording.
 */
export function voteEligibilityNotice({ canVote = false, loggedIn = false } = {}) {
  if (canVote) return "";
  if (!loggedIn) {
    return "只有首轮名单内的报名者可投票；后来报名的玩家可围观实时票数。";
  }
  return "你不在首轮名单内（首轮名单锁定后才报名，或报名身份已失效），不能参与本次话事人投票；可围观实时票数。";
}
