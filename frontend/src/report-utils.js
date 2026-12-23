// 单局战报页 `/report/:match_id` 纯函数：match_id 解析、状态/判负/void 文案、
// 对阵双方与成员、称号明细与事件展示、名次变化文案、下一场对阵、错误说明、
// 状态指纹。不依赖 DOM，可在 node --test 中直接导入。

import { formatDateTime } from "./format.js";
import { matchScoreText, matchTitle } from "./bracket-utils.js";
import { formatPoints, formatSignedDelta, normalizeTitles } from "./standings-utils.js";

export const REPORT_POLL_MS = 5000;

export const REPORT_LINKS = Object.freeze([
  { href: "/bracket", label: "返回分组与对阵" },
  { href: "/standings", label: "查看排行榜" },
  { href: "/honors", label: "查看荣誉与名人堂" },
]);

/** 解析 `/report/:match_id` 的 rest 段：仅接受正整数。 */
export function parseMatchId(raw) {
  if (typeof raw === "number") {
    return Number.isInteger(raw) && raw > 0 ? raw : null;
  }
  if (typeof raw !== "string") return null;
  const text = raw.trim();
  if (!/^[0-9]+$/.test(text)) return null;
  const n = Number(text);
  return Number.isSafeInteger(n) && n > 0 ? n : null;
}

export function reportHref(matchId) {
  const id = parseMatchId(matchId);
  return id === null ? "" : `/report/${id}`;
}

export function reportStageLabel(data) {
  if (!data || typeof data !== "object") return "未知场次";
  const brief = data.match && typeof data.match === "object" ? data.match : null;
  const raw =
    data.stage_label ||
    data.label ||
    (brief && (brief.stage_label || brief.label)) ||
    (brief ? matchTitle(brief) : "");
  return raw ? String(raw) : "未知场次";
}

export function reportHeadline(data) {
  if (!data || typeof data !== "object") return "单局战报";
  const parts = [];
  const pno = data.period && data.period.period_no;
  if (pno !== null && pno !== undefined) parts.push(`第 ${pno} 期`);
  parts.push(reportStageLabel(data));
  return parts.join(" · ");
}

export function reportSeasonLine(data) {
  if (!data || typeof data !== "object") return "";
  const parts = [];
  const season = data.season || null;
  if (season && season.name) parts.push(`赛季：${season.name}`);
  if (data.match_id !== null && data.match_id !== undefined) {
    parts.push(`场次编号 #${data.match_id}`);
  }
  if (data.as_of && Number.isFinite(Number(data.as_of.settled_periods))) {
    parts.push(`已结算 ${Number(data.as_of.settled_periods)} 期`);
  }
  return parts.join(" · ");
}

function isOfficialReport(data) {
  return Boolean(data && (data.status === "official" || data.official === true));
}

export function isForfeitReport(data) {
  if (!data || typeof data !== "object") return false;
  if (data.is_forfeit || data.forfeit) return true;
  const match = data.match && typeof data.match === "object" ? data.match : null;
  return Boolean(
    match &&
      (match.status === "forfeit" || match.is_forfeit === true || match.forfeit === true),
  );
}

export function reportStatusBadges(data) {
  const badges = [];
  if (!data || typeof data !== "object") return badges;
  if (isOfficialReport(data)) {
    badges.push({ label: "正式战报", className: "badge badge-mine" });
  } else {
    badges.push({ label: "暂定战报", className: "badge badge-warn" });
  }
  if (isForfeitReport(data)) {
    badges.push({ label: "判负", className: "badge badge-warn badge-forfeit" });
  }
  return badges;
}

export function reportStatusNotice(data) {
  if (isOfficialReport(data)) {
    return "正式战报：本期已结算，称号与名次变化来自正式积分流水。";
  }
  return "暂定战报：本期尚未结算，称号与名次变化为只读预览（未写入正式积分流水）；正式结算后自动转为正式战报。";
}

export function reportForfeitNotice(data) {
  if (!isForfeitReport(data)) return "";
  return "判负场次：本场按判负/弃权处理，胜方按判负结果晋级或夺冠；称号与积分照常计算。";
}

/**
 * 对阵一方展示名：`N 号种子队（话事人昵称）` / 昵称 / `队 #id` / 待定。
 */
export function reportSideLabel(sideInfo, fallbackTeamId = null) {
  if (sideInfo && typeof sideInfo === "object") {
    const seedRaw = sideInfo.seed_no;
    const seedNo =
      seedRaw !== null && seedRaw !== undefined && seedRaw !== ""
        ? Number(seedRaw)
        : null;
    const cap =
      sideInfo.captain_nickname !== null && sideInfo.captain_nickname !== undefined
        ? String(sideInfo.captain_nickname).trim()
        : "";
    if (seedNo !== null && Number.isFinite(seedNo)) {
      return cap ? `${seedNo} 号种子队（${cap}）` : `${seedNo} 号种子队`;
    }
    if (cap) return cap;
  }
  if (fallbackTeamId !== null && fallbackTeamId !== undefined && fallbackTeamId !== "") {
    return `队 #${fallbackTeamId}`;
  }
  return "待定";
}

function packMembers(box) {
  if (!box || typeof box !== "object" || !Array.isArray(box.members)) return [];
  return box.members
    .filter((member) => member && typeof member === "object")
    .map((member) => {
      const pid =
        member.player_id !== null && member.player_id !== undefined
          ? Number(member.player_id)
          : null;
      const nickname =
        member.nickname !== null && member.nickname !== undefined && String(member.nickname).trim()
          ? String(member.nickname)
          : pid !== null
            ? `玩家 #${pid}`
            : "未知玩家";
      return {
        player_id: Number.isFinite(pid) ? pid : null,
        nickname,
        role: member.role || "pokemon",
        isCaptain: member.role === "captain",
      };
    });
}

/** 双方对阵信息（含胜/负标记与各场上场成员）。 */
export function reportSides(data) {
  const match = data && data.match && typeof data.match === "object" ? data.match : {};
  const pickId = (...values) => {
    for (const value of values) {
      if (value !== null && value !== undefined && value !== "") {
        const n = Number(value);
        if (Number.isFinite(n)) return n;
      }
    }
    return null;
  };
  const winnerId = pickId(data && data.winner_team, match.winner_team);
  const loserId = pickId(data && data.loser_team, match.loser_team);
  const memberBox =
    match.members && typeof match.members === "object" ? match.members : null;
  const build = (side) => {
    const info = side === "a" ? match.team_a_info : match.team_b_info;
    const teamId = pickId(
      side === "a" ? match.team_a : match.team_b,
      info && info.team_id,
    );
    const isWinner = teamId !== null && winnerId !== null && teamId === winnerId;
    const isLoser = teamId !== null && loserId !== null && teamId === loserId;
    const spRaw = info && info.team_sp;
    const sp = spRaw !== null && spRaw !== undefined && Number.isFinite(Number(spRaw)) ? Number(spRaw) : null;
    return {
      side,
      teamId,
      label: reportSideLabel(info, teamId),
      captainId: info && info.captain_id !== undefined ? info.captain_id : null,
      captainNickname: info ? info.captain_nickname || "" : "",
      seedNo: info && info.seed_no !== undefined ? info.seed_no : null,
      sp,
      isWinner,
      isLoser,
      members: packMembers(
        memberBox ? memberBox[side === "a" ? "team_a" : "team_b"] : null,
      ),
    };
  };
  return { a: build("a"), b: build("b"), winnerId, loserId };
}

export function reportScoreText(data) {
  const match = data && data.match && typeof data.match === "object" ? data.match : null;
  if (!match) return "";
  return matchScoreText(match);
}

export function reportMatchMetaLines(data) {
  const match = data && data.match && typeof data.match === "object" ? data.match : {};
  const lines = [];
  const dotaId = match.dota_match_id;
  if (dotaId !== null && dotaId !== undefined && String(dotaId).trim() !== "") {
    lines.push(`Dota 比赛 ID：${String(dotaId).trim()}`);
  }
  if (match.note !== null && match.note !== undefined && String(match.note).trim() !== "") {
    lines.push(`备注：${String(match.note)}`);
  }
  const played = formatDateTime(match.played_at);
  const recorded = formatDateTime(match.recorded_at);
  if (played) lines.push(`比赛时间：${played}`);
  if (recorded && recorded !== played) lines.push(`录入时间：${recorded}`);
  return lines;
}

export function boardLabel(board) {
  if (board === "captain") return "话事人";
  if (board === "pokemon") return "宝可梦";
  return "";
}

export function reportEventTitle(event) {
  if (!event || typeof event !== "object") return "未知称号";
  return String(event.title_name || event.title_code || "未知称号");
}

export function reportEventName(event) {
  if (!event || typeof event !== "object") return "未知玩家";
  if (event.nickname) return String(event.nickname);
  if (event.player_id !== null && event.player_id !== undefined) {
    return `玩家 #${event.player_id}`;
  }
  return "未知玩家";
}

/** 事件明细片段：track、对手、手选次、备注（仅保留有值的部分）。 */
export function reportEventDetailParts(event) {
  if (!event || typeof event !== "object") return [];
  const parts = [];
  const board = boardLabel(event.board);
  if (board) parts.push(`${board} track`);
  if (event.counterpart_nickname) {
    parts.push(`对手：${event.counterpart_nickname}`);
  } else if (event.counterpart_id !== null && event.counterpart_id !== undefined) {
    parts.push(`对手：#${event.counterpart_id}`);
  }
  if (event.pick_no !== null && event.pick_no !== undefined) {
    parts.push(`第 ${event.pick_no} 手`);
  }
  if (event.note !== null && event.note !== undefined && String(event.note).trim()) {
    parts.push(String(event.note).trim());
  }
  return parts;
}

export function reportEvents(data) {
  if (!data || !Array.isArray(data.events)) return [];
  return data.events.filter((event) => event && typeof event === "object");
}

export function reportRankChanges(data) {
  if (!data || !Array.isArray(data.rank_changes)) return [];
  return data.rank_changes.filter((change) => change && typeof change === "object");
}

/** 称号汇总：优先 title_summary；缺失时从 events 聚合（含 0 分称号）。 */
export function reportTitleChips(data) {
  const summary = data && Array.isArray(data.title_summary) ? data.title_summary : [];
  if (summary.length) return normalizeTitles(summary);
  const events = reportEvents(data);
  if (!events.length) return [];
  const map = new Map();
  for (const event of events) {
    const code = String(event.title_code || "");
    const key = code || String(event.title_name || "unknown");
    const deltaRaw = Number(event.delta);
    const delta = Number.isFinite(deltaRaw) ? deltaRaw : 0;
    const current = map.get(key) || {
      code,
      name: String(event.title_name || code || "未知称号"),
      count: 0,
      delta: 0,
    };
    current.count += 1;
    current.delta += delta;
    map.set(key, current);
  }
  return [...map.values()];
}

export function rankText(rank) {
  if (rank === null || rank === undefined || rank === "") return "未上榜";
  const n = Number(rank);
  if (!Number.isFinite(n)) return "未上榜";
  return `第 ${n} 名`;
}

export function rankMovementText(change) {
  if (!change || typeof change !== "object") return "";
  // 新上榜者的 rank_before 来自「全员 0 分并列第 1」的快照，不具名次意义。
  if (change.is_new) return "";
  const before = change.rank_before;
  const after = change.rank_after;
  if (before === null || before === undefined || after === null || after === undefined) {
    return "";
  }
  const b = Number(before);
  const a = Number(after);
  if (!Number.isFinite(a) || !Number.isFinite(b)) return "";
  const diff = b - a;
  if (diff > 0) return `上升 ${diff} 位`;
  if (diff < 0) return `下降 ${-diff} 位`;
  return "名次不变";
}

export function rankChangeBadge(change) {
  if (!change || typeof change !== "object") return "";
  if (change.badge) return String(change.badge);
  if (change.is_comeback_top) return "反超登顶";
  if (change.is_new) return "新上榜";
  return "";
}

export function rankChangeBadgeClass(change) {
  const badge = rankChangeBadge(change);
  if (badge === "反超登顶") return "badge badge-warn";
  if (badge === "新上榜") return "badge badge-mine";
  return "badge badge-muted";
}

export function rankChangeInfo(change) {
  if (!change || typeof change !== "object") return null;
  const deltaRaw = Number(change.delta);
  const delta = Number.isFinite(deltaRaw) ? deltaRaw : 0;
  const pidRaw = change.player_id;
  const playerId =
    pidRaw !== null && pidRaw !== undefined && Number.isFinite(Number(pidRaw))
      ? Number(pidRaw)
      : null;
  const nickname = change.nickname || (playerId !== null ? `玩家 #${playerId}` : "未知玩家");
  const isNew = Boolean(change.is_new);
  const beforeRank = isNew ? null : change.rank_before;
  return {
    playerId,
    nickname: String(nickname),
    delta,
    deltaText: formatSignedDelta(delta),
    totalText: `总分 ${formatPoints(change.total_before)} → ${formatPoints(change.total_after)}`,
    rankBeforeText: rankText(beforeRank),
    rankAfterText: rankText(change.rank_after),
    rankText: `名次 ${rankText(beforeRank)} → ${rankText(change.rank_after)}`,
    movementText: isNew ? "" : rankMovementText(change),
    badge: rankChangeBadge(change),
    badgeClass: rankChangeBadgeClass(change),
    isNew,
    isComebackTop: Boolean(change.is_comeback_top),
  };
}

export function rankChangeSummary(change) {
  const info = rankChangeInfo(change);
  if (!info) return "";
  const bits = [`${info.nickname} ${info.deltaText}`, info.totalText, info.rankText];
  if (info.movementText) bits.push(info.movementText);
  if (info.badge) bits.push(info.badge);
  return bits.join(" · ");
}

/** 下一场已确定对阵：`标题：A vs B` + 双方已确定成员。 */
export function nextMatchInfo(next) {
  if (!next || typeof next !== "object") return null;
  const title = String(next.stage_label || next.label || matchTitle(next) || "下一场");
  const teamAId =
    next.team_a !== null && next.team_a !== undefined && next.team_a !== ""
      ? Number(next.team_a)
      : null;
  const teamBId =
    next.team_b !== null && next.team_b !== undefined && next.team_b !== ""
      ? Number(next.team_b)
      : null;
  const sideA = reportSideLabel(next.team_a_info, Number.isFinite(teamAId) ? teamAId : null);
  const sideB = reportSideLabel(next.team_b_info, Number.isFinite(teamBId) ? teamBId : null);
  const members = next.members && typeof next.members === "object" ? next.members : {};
  const status = typeof next.status === "string" ? next.status : "";
  const winnerRaw = next.winner_team;
  const winnerTeam = winnerRaw !== null && winnerRaw !== undefined && winnerRaw !== "" ? Number(winnerRaw) : null;
  let winnerLabel = "";
  if (winnerTeam !== null && Number.isFinite(winnerTeam)) {
    if (winnerTeam === teamAId) winnerLabel = sideA;
    else if (winnerTeam === teamBId) winnerLabel = sideB;
  }
  const finished = status === "done" || status === "forfeit";
  return {
    title,
    sideA,
    sideB,
    text: `${title}：${sideA} vs ${sideB}`,
    membersA: packMembers(members.team_a),
    membersB: packMembers(members.team_b),
    status,
    isForfeit: status === "forfeit",
    finished,
    winnerLabel,
    score: matchScoreText(next),
    matchId:
      next.id !== null && next.id !== undefined && Number.isFinite(Number(next.id))
        ? Number(next.id)
        : null,
  };
}

/** 从 ApiError 中提取后端附带的 match_status（嵌套 detail 或 message 兜底）。 */
export function extractReportMatchStatus(err) {
  if (!err || typeof err !== "object") return "";
  const body = err.body && typeof err.body === "object" ? err.body : null;
  const detail = body && body.detail && typeof body.detail === "object" ? body.detail : null;
  for (const candidate of [
    detail ? detail.match_status : null,
    body ? body.match_status : null,
  ]) {
    if (typeof candidate === "string" && candidate.trim()) return candidate.trim();
  }
  const message =
    typeof err.detail === "string"
      ? err.detail
      : typeof err.message === "string"
        ? err.message
        : "";
  if (message.includes("void") || message.includes("作废")) return "void";
  if (message.includes("尚未录入")) return "pending";
  return "";
}

/** 战报错误文案：invalid / pending / void / incomplete / not_found / error。 */
export function reportErrorInfo(err) {
  const status = err && typeof err.status === "number" ? err.status : 0;
  const message = err && typeof err.message === "string" ? err.message : "";
  if (status === 400) {
    return {
      kind: "invalid",
      title: "场次编号不合法",
      text: "战报链接中的场次编号不合法，请从分组与对阵页重新进入。",
      detail: message,
      canPoll: false,
    };
  }
  if (status === 404) {
    const matchStatus = extractReportMatchStatus(err);
    if (matchStatus === "void") {
      return {
        kind: "void",
        title: "该场已作废（void）",
        text: "该场已作废（void），暂无战报；作废/重赛占位场次不计分，也不会生成战报。",
        detail: message,
        canPoll: true,
      };
    }
    if (matchStatus === "pending") {
      return {
        kind: "pending",
        title: "该场尚未录入结果",
        text: "该场尚未录入结果，暂无战报；运营录入赛果后本页会自动刷新为暂定战报。",
        detail: message,
        canPoll: true,
      };
    }
    if (message.includes("不完整")) {
      return {
        kind: "incomplete",
        title: "该场结果数据不完整",
        text: "该场结果数据不完整，暂无战报；请等待运营修正结果。",
        detail: message,
        canPoll: true,
      };
    }
    return {
      kind: "not_found",
      title: "暂无战报",
      text: "该场尚未录入结果或已作废，暂无战报；请返回分组与对阵页查看最新赛果。",
      detail: message,
      canPoll: true,
    };
  }
  return {
    kind: "error",
    title: "加载失败",
    text: message || "加载单局战报失败，请稍后重试。",
    detail: message,
    canPoll: false,
  };
}

/** 状态指纹：数据变化时重绘。 */
export function reportFingerprint(data) {
  if (!data || typeof data !== "object") return "";
  return JSON.stringify(data);
}
