// 恩怨板页 `/grudges` 纯函数：origin/填法中文标签、交手状态文案、
// 交手记录展示、统计/空态、状态指纹与轮询终态判断。
// 不依赖 DOM，可在 node --test 中直接导入。

import { seasonStatusLabel } from "./format.js";

export const GRUDGES_POLL_MS = 5000;

export const ORIGIN_LABELS = Object.freeze({
  mutual_rival: "互填宿敌",
  mixed: "混填（按宿敌）",
  mutual_ally: "互填战友",
});

export function originLabel(origin) {
  if (!origin) return "未知来源";
  return ORIGIN_LABELS[origin] || String(origin);
}

export function fillLabel(fill) {
  if (fill === "ally") return "战友";
  if (fill === "rival") return "宿敌";
  return fill ? String(fill) : "";
}

export function playerName(player) {
  if (!player || typeof player !== "object") return "未知玩家";
  const nick = player.nickname;
  if (nick !== null && nick !== undefined && String(nick).trim()) return String(nick);
  if (player.player_id !== null && player.player_id !== undefined) {
    return `玩家 #${player.player_id}`;
  }
  return "未知玩家";
}

export function grudgeOriginBadge(item) {
  const origin = item && typeof item === "object" ? item.origin : null;
  if (origin === "mixed") {
    return { label: originLabel(origin), className: "badge badge-warn" };
  }
  if (origin === "mutual_rival") {
    return { label: originLabel(origin), className: "badge badge-strong" };
  }
  if (origin === "mutual_ally") {
    return { label: originLabel(origin), className: "badge badge-mine" };
  }
  return { label: originLabel(origin), className: "badge badge-muted" };
}

/** 混填说明（仅 origin='mixed' 返回，其余返回 ""）。 */
export function mixedFillDetail(grudge) {
  if (!grudge || typeof grudge !== "object" || grudge.origin !== "mixed") return "";
  const a = playerName(grudge.player_a);
  const b = playerName(grudge.player_b);
  const parts = [];
  const aFill = fillLabel(grudge.a_fill);
  const bFill = fillLabel(grudge.b_fill);
  if (aFill) parts.push(`${a} 填${aFill}`);
  if (bFill) parts.push(`${b} 填${bFill}`);
  if (!parts.length) return "";
  return `混填说明：${parts.join("，")}；按宿敌关系成立。`;
}

function playerIdOf(player) {
  if (!player || typeof player !== "object") return null;
  if (player.player_id === null || player.player_id === undefined) return null;
  const id = Number(player.player_id);
  return Number.isFinite(id) ? id : null;
}

function playerNameById(playerId, grudge) {
  if (playerId === null || playerId === undefined) return "";
  const id = Number(playerId);
  if (!Number.isFinite(id)) return "";
  const aId = grudge ? playerIdOf(grudge.player_a) : null;
  const bId = grudge ? playerIdOf(grudge.player_b) : null;
  if (aId !== null && id === aId) return playerName(grudge.player_a);
  if (bId !== null && id === bId) return playerName(grudge.player_b);
  return `玩家 #${playerId}`;
}

/** 交手状态：`未交手（已 N 期）` / `已交手（第 N 期，某某胜，已交手 k 次）`。 */
export function grudgeStatusText(grudge) {
  if (!grudge || typeof grudge !== "object") return "";
  if (!grudge.met) {
    const waitingRaw = Number(grudge.waiting_periods);
    const waiting = Number.isFinite(waitingRaw) ? waitingRaw : 0;
    return `未交手（已 ${waiting} 期）`;
  }
  const periodNo =
    grudge.last_period_no !== null && grudge.last_period_no !== undefined
      ? grudge.last_period_no
      : "?";
  const winner =
    grudge.last_winner_nickname ||
    playerNameById(grudge.last_winner_player_id, grudge) ||
    "未知";
  const countRaw = Number(grudge.encounter_count);
  const count = Number.isFinite(countRaw) ? countRaw : 0;
  return `已交手（第 ${periodNo} 期，${winner} 胜，已交手 ${count} 次）`;
}

export function grudgeStatusKind(grudge) {
  return grudge && grudge.met ? "met" : "waiting";
}

export function grudgeStatusClass(grudge) {
  return grudge && grudge.met ? "badge badge-mine" : "badge badge-muted";
}

export function encounterWinnerName(encounter, grudge) {
  if (!encounter || typeof encounter !== "object") return "未知玩家";
  if (encounter.winner_nickname) return String(encounter.winner_nickname);
  return playerNameById(encounter.winner_player_id, grudge) || "未知玩家";
}

export function encounterLoserName(encounter, grudge) {
  if (!encounter || typeof encounter !== "object") return "未知玩家";
  return playerNameById(encounter.loser_player_id, grudge) || "未知玩家";
}

/** 交手记录单行：`第 N 期 · 胜者：A · 负者：B`。 */
export function encounterText(encounter, grudge) {
  if (!encounter || typeof encounter !== "object") return "";
  const periodNo =
    encounter.period_no !== null && encounter.period_no !== undefined
      ? encounter.period_no
      : "?";
  return `第 ${periodNo} 期 · 胜者：${encounterWinnerName(encounter, grudge)} · 负者：${encounterLoserName(encounter, grudge)}`;
}

export function grudgeCounts(data) {
  const grudges = Array.isArray(data && data.grudges) ? data.grudges : [];
  const bonds = Array.isArray(data && data.bonds) ? data.bonds : [];
  const met = grudges.filter((item) => item && item.met).length;
  const settledRaw = Number(data && data.settled_periods);
  return {
    grudges: grudges.length,
    bonds: bonds.length,
    met,
    waiting: grudges.length - met,
    settledPeriods: Number.isFinite(settledRaw) ? settledRaw : 0,
  };
}

export function grudgesSummaryText(data) {
  if (!data || data.status === null || data.status === undefined) return "";
  const counts = grudgeCounts(data);
  return [
    `赛季状态：${seasonStatusLabel(data.status)}`,
    `已结算 ${counts.settledPeriods} 期`,
    `恩怨局 ${counts.grudges} 组（已交手 ${counts.met} / 未交手 ${counts.waiting}）`,
    `羁绊 ${counts.bonds} 组`,
  ].join(" · ");
}

export function grudgesEmptyInfo(data) {
  if (!data || data.status === null || data.status === undefined) {
    return {
      empty: true,
      title: "赛事尚未开始",
      text: "赛季尚未初始化；报名截止并解析关系后，成立的恩怨局与羁绊会显示在这里。",
    };
  }
  const counts = grudgeCounts(data);
  if (counts.grudges === 0 && counts.bonds === 0) {
    return {
      empty: true,
      title: "尚无成立关系",
      text: "只有双方都填写的关系才会公开（互填宿敌 / 互填战友，混填按宿敌算）；单向填写仅存档、不公开。",
    };
  }
  return { empty: false, title: "", text: "" };
}

export function grudgesFingerprint(data) {
  if (!data || typeof data !== "object") return "";
  return JSON.stringify(data);
}

export function isGrudgesTerminal(data) {
  const status = data && typeof data === "object" ? data.status : null;
  return status === "finished" || status === "ended_early";
}
