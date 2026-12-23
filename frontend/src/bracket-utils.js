// 分组与对阵页 `/bracket` 纯函数：队名、三套配对方案展示、期望值与抽签记录、
// 比赛状态/赛果/胜者文案、排序、空态、状态指纹与轮询终态判断。
// 不依赖 DOM，可在 node --test 中直接导入。

import { formatDateTime, safeHttpUrl } from "./format.js";
import { periodStatusLabel } from "./period-utils.js";

export const BRACKET_POLL_MS = 5000;

function numOr(value, fallback) {
  if (value === null || value === undefined || value === "") return fallback;
  const n = Number(value);
  return Number.isFinite(n) ? n : fallback;
}

function nonNegativeIntOrNull(value) {
  if (value === null || value === undefined || value === "") return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

export function sortTeams(teams) {
  const list = Array.isArray(teams) ? [...teams] : [];
  return list.sort((a, b) => {
    const sa = numOr(a && a.seed_no, 999);
    const sb = numOr(b && b.seed_no, 999);
    if (sa !== sb) return sa - sb;
    return numOr(a && a.team_id, 0) - numOr(b && b.team_id, 0);
  });
}

export function sortSchemes(schemes) {
  const list = Array.isArray(schemes) ? [...schemes] : [];
  return list.sort((a, b) => {
    const sa = numOr(a && a.scheme_no, 999);
    const sb = numOr(b && b.scheme_no, 999);
    return sa - sb;
  });
}

function stageOrder(match) {
  if (!match) return 9;
  if (match.stage === "semi") return 0;
  if (match.stage === "final") return 1;
  return 2;
}

/** 比赛按 半决赛 slot1 → 半决赛 slot2 → 决赛 的固定顺序排序。 */
export function sortMatches(matches) {
  const list = Array.isArray(matches) ? [...matches] : [];
  return list.sort((a, b) => {
    const sa = stageOrder(a);
    const sb = stageOrder(b);
    if (sa !== sb) return sa - sb;
    const slota = numOr(a && a.slot, 0);
    const slotb = numOr(b && b.slot, 0);
    if (slota !== slotb) return slota - slotb;
    return numOr(a && a.id, 0) - numOr(b && b.id, 0);
  });
}

/** 合并 `matches` 与独立 `final` 字段（若 `matches` 里尚无决赛），再按固定顺序排序。 */
export function orderedMatches(data) {
  const matches = data && Array.isArray(data.matches) ? [...data.matches] : [];
  const finalMatch = data && data.final && typeof data.final === "object" ? data.final : null;
  if (finalMatch) {
    const finalId = finalMatch.id;
    const exists = matches.some((m) => {
      if (!m) return false;
      if (m.stage === "final") return true;
      return (
        finalId !== undefined &&
        finalId !== null &&
        m.id !== undefined &&
        m.id !== null &&
        Number(m.id) === Number(finalId)
      );
    });
    if (!exists) matches.push(finalMatch);
  }
  return sortMatches(matches);
}

export function memberName(member) {
  if (!member) return "未知玩家";
  if (member.nickname !== null && member.nickname !== undefined && String(member.nickname).trim()) {
    return String(member.nickname);
  }
  if (member.player_id !== null && member.player_id !== undefined) {
    return `玩家 #${member.player_id}`;
  }
  return "未知玩家";
}

export function memberRoleLabel(member) {
  if (!member) return "";
  if (member.role === "captain" || member.is_captain === true) return "话事人";
  if (member.role === "pokemon" || member.role === undefined || member.role === null) return "宝可梦";
  return String(member.role);
}

export function teamCaptainName(team) {
  if (!team) return "";
  const cap = team.captain && typeof team.captain === "object" ? team.captain : {};
  if (cap.nickname !== null && cap.nickname !== undefined && String(cap.nickname).trim()) {
    return String(cap.nickname);
  }
  if (cap.player_id !== null && cap.player_id !== undefined) return `玩家 #${cap.player_id}`;
  const firstCaptain = Array.isArray(team.members)
    ? team.members.find((m) => m && (m.role === "captain" || m.is_captain))
    : null;
  if (firstCaptain) return memberName(firstCaptain);
  return "";
}

/**
 * 队伍总 SP 与成员 SP 明细校验：服务端 team_sp 为唯一权威值，绝不硬算覆盖。
 * `allKnown` 仅在全部成员 SP 都有值时成立；`consistent` 表示明细合计恰等于 team_sp。
 */
export function teamSpInfo(team) {
  const total = nonNegativeIntOrNull(team ? team.team_sp : null);
  const members = team && Array.isArray(team.members) ? team.members : [];
  let known = 0;
  let sum = 0;
  for (const member of members) {
    const sp = nonNegativeIntOrNull(member ? member.sp : null);
    if (sp !== null) {
      known += 1;
      sum += sp;
    }
  }
  const allKnown = members.length > 0 && known === members.length;
  const memberSum = allKnown ? sum : null;
  return {
    total,
    memberSum,
    knownMembers: known,
    memberCount: members.length,
    allKnown,
    consistent: total !== null && memberSum !== null && total === memberSum,
    pending: total === null,
  };
}

/** 种子 → 队名；有队伍/话事人信息时附带话事人昵称。 */
export function seedTeamLabel(seedNo, teams = []) {
  if (seedNo === null || seedNo === undefined || seedNo === "") return "待定";
  const n = Number(seedNo);
  if (!Number.isFinite(n) || n <= 0) return `队 ${String(seedNo)}`;
  const team = (Array.isArray(teams) ? teams : []).find(
    (t) => t && Number(t.seed_no) === n,
  );
  const cap = team ? teamCaptainName(team) : "";
  return cap ? `${n} 号种子队（${cap}）` : `${n} 号种子队`;
}

export function formatPairingPair(pair, teams = []) {
  if (!Array.isArray(pair) || pair.length < 2) return "";
  return `${seedTeamLabel(pair[0], teams)} vs ${seedTeamLabel(pair[1], teams)}`;
}

/** 方案 pairs: [[1,2],[3,4]] → "1 号种子队（甲） vs 2 号种子队（乙） · 3 号种子队（丙） vs 4 号种子队（丁）"。 */
export function formatPairingPairs(pairs, teams = []) {
  const list = Array.isArray(pairs) ? pairs : [];
  return list
    .map((pair) => formatPairingPair(pair, teams))
    .filter(Boolean)
    .join(" · ");
}

/** 精确期望值 `a/b` 原样保留，同时给出三位小数近似。 */
export function expectedInfo(expected) {
  const raw = expected === null || expected === undefined ? "" : String(expected).trim();
  if (!raw) return { exact: "—", approx: "" };
  const hit = /^(-?\d+)\s*\/\s*(\d+)$/.exec(raw);
  if (hit) {
    const num = Number(hit[1]);
    const den = Number(hit[2]);
    if (Number.isFinite(num) && Number.isFinite(den) && den !== 0) {
      const value = num / den;
      let approx = "";
      if (Number.isFinite(value)) {
        approx = Number.isInteger(value)
          ? `≈${value}`
          : `≈${value.toFixed(3).replace(/0+$/, "").replace(/\.$/, "")}`;
      }
      return { exact: raw, approx };
    }
  }
  return { exact: raw, approx: "" };
}

/** 选中方案编号：优先 chosen_scheme_no，缺失时回退到 scheme.chosen 标记。 */
export function effectiveChosenSchemeNo(data) {
  const raw = data && data.chosen_scheme_no;
  if (raw !== null && raw !== undefined && raw !== "") {
    const n = Number(raw);
    if (Number.isFinite(n)) return n;
  }
  const schemes = data && Array.isArray(data.schemes) ? data.schemes : [];
  const chosen = schemes.find((s) => s && s.chosen === true);
  if (chosen && chosen.scheme_no !== undefined && chosen.scheme_no !== null) {
    const n = Number(chosen.scheme_no);
    if (Number.isFinite(n)) return n;
  }
  return null;
}

/** `chosen` 标亮与 chosen_scheme_no 保持一致（有编号时以编号为准）。 */
export function isSchemeChosen(scheme, chosenSchemeNo) {
  if (!scheme) return false;
  if (
    chosenSchemeNo !== null &&
    chosenSchemeNo !== undefined &&
    Number.isFinite(Number(chosenSchemeNo))
  ) {
    return Number(scheme.scheme_no) === Number(chosenSchemeNo);
  }
  return scheme.chosen === true;
}

export function isRandomLot(lot) {
  if (lot === null || lot === undefined) return false;
  if (typeof lot === "string") return lot.trim() !== "";
  if (Array.isArray(lot)) return lot.length > 0;
  if (typeof lot === "object") return Object.keys(lot).length > 0;
  return Boolean(lot);
}

function formatLotValue(value) {
  if (value === null || value === undefined) return "—";
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  try {
    return JSON.stringify(value);
  } catch (_err) {
    return String(value);
  }
}

/** 完全并列抽签的可复核信息（纯文本行，页面用 textContent 渲染）。 */
export function randomLotLines(lot) {
  if (!isRandomLot(lot)) return [];
  if (typeof lot === "string") {
    const trimmed = lot.trim();
    if (trimmed.startsWith("{") || trimmed.startsWith("[")) {
      try {
        const parsed = JSON.parse(trimmed);
        if (parsed && typeof parsed === "object") return randomLotLines(parsed);
      } catch (_err) {
        /* 按普通文本展示 */
      }
    }
    return [`抽签记录：${trimmed}`];
  }
  if (Array.isArray(lot)) return [`抽签记录：${formatLotValue(lot)}`];
  if (typeof lot !== "object") return [];

  const lines = [];
  if (lot.method !== undefined && lot.method !== null && lot.method !== "") {
    lines.push(`抽签方式：${lot.method === "lot" ? "随机抽签" : formatLotValue(lot.method)}`);
  }
  if (lot.rule !== undefined && lot.rule !== null && lot.rule !== "") {
    const ruleText =
      lot.rule === "min_lot"
        ? "取抽签值最小者（同值取方案编号较小者）"
        : formatLotValue(lot.rule);
    lines.push(`抽签规则：${ruleText}`);
  }
  if (Array.isArray(lot.tied_schemes) && lot.tied_schemes.length) {
    lines.push(
      `并列候选方案：${lot.tied_schemes.map((n) => `方案 ${formatLotValue(n)}`).join("、")}`,
    );
  }
  if (lot.lots && typeof lot.lots === "object" && !Array.isArray(lot.lots)) {
    const keys = Object.keys(lot.lots).sort((a, b) => {
      const na = Number(a);
      const nb = Number(b);
      if (Number.isFinite(na) && Number.isFinite(nb)) return na - nb;
      return a.localeCompare(b);
    });
    if (keys.length) {
      const parts = keys.map((key) => `方案 ${key} → ${formatLotValue(lot.lots[key])}`);
      lines.push(`各方抽签值：${parts.join("、")}`);
    }
  }
  if (
    lot.chosen_scheme_no !== undefined &&
    lot.chosen_scheme_no !== null &&
    lot.chosen_scheme_no !== ""
  ) {
    lines.push(`抽签选中：方案 ${formatLotValue(lot.chosen_scheme_no)}`);
  }
  if (!lines.length) lines.push(`抽签记录：${formatLotValue(lot)}`);
  return lines;
}

export const MATCH_STATUS_LABELS = Object.freeze({
  pending: "待进行",
  done: "已完成",
  forfeit: "判负",
  void: "重赛占位（不计分）",
});

export function matchStatusLabel(status) {
  if (!status) return "未知状态";
  return MATCH_STATUS_LABELS[status] || String(status);
}

export function matchStatusClass(status) {
  if (status === "pending") return "badge badge-muted match-status-pending";
  if (status === "done") return "badge badge-mine match-status-done";
  if (status === "forfeit") return "badge badge-warn match-status-forfeit";
  if (status === "void") return "badge match-status-void";
  return "badge badge-muted";
}

export function matchStatusInfo(status) {
  return {
    kind: status || "unknown",
    label: matchStatusLabel(status),
    className: matchStatusClass(status),
  };
}

export function matchTitle(match) {
  if (!match || typeof match !== "object") return "未知场次";
  if (match.stage === "final") return "决赛";
  if (match.stage === "semi") {
    const slot = Number(match.slot);
    if (slot === 1) return "半决赛 A";
    if (slot === 2) return "半决赛 B";
    return Number.isFinite(slot) ? `半决赛 ${slot}` : "半决赛";
  }
  if (match.stage) return String(match.stage);
  return "比赛";
}

function briefTeamLabel(info) {
  if (!info || typeof info !== "object") return "";
  const seedNo = nonNegativeIntOrNull(info.seed_no);
  const cap =
    info.captain && typeof info.captain === "object" && info.captain.nickname
      ? String(info.captain.nickname)
      : "";
  if (seedNo !== null) {
    return cap ? `${seedNo} 号种子队（${cap}）` : `${seedNo} 号种子队`;
  }
  if (cap) return cap;
  return "";
}

/** 对阵一方的展示名；决赛未回填时显示「待半决赛结果」。 */
export function matchSideLabel(match, side) {
  if (!match || typeof match !== "object") return "待定";
  if (side !== "a" && side !== "b") return "待定";
  const info = side === "a" ? match.team_a_info : match.team_b_info;
  const teamId = side === "a" ? match.team_a : match.team_b;
  const pendingText = match.stage === "final" ? "待半决赛结果" : "待定";
  const label = briefTeamLabel(info);
  if (label) return label;
  const rawId =
    teamId !== null && teamId !== undefined
      ? teamId
      : info && info.team_id !== undefined && info.team_id !== null
        ? info.team_id
        : null;
  if (rawId !== null) return `队 #${rawId}`;
  return pendingText;
}

/** 胜者所在侧："a" / "b" / null。 */
export function winnerSide(match) {
  if (!match) return null;
  const raw = match.winner_team;
  if (raw === null || raw === undefined || raw === "") return null;
  const winner = Number(raw);
  if (!Number.isFinite(winner)) return null;
  if (
    match.team_a !== null &&
    match.team_a !== undefined &&
    Number(match.team_a) === winner
  ) {
    return "a";
  }
  if (
    match.team_b !== null &&
    match.team_b !== undefined &&
    Number(match.team_b) === winner
  ) {
    return "b";
  }
  return null;
}

/** winner_team 对应队伍文案（含种子与话事人昵称）。 */
export function winnerTeamLabel(match, teams = []) {
  if (!match) return "";
  const raw = match.winner_team;
  if (raw === null || raw === undefined || raw === "") return "";
  const winner = Number(raw);
  if (!Number.isFinite(winner)) return `队 #${String(raw)}`;
  const side = winnerSide(match);
  if (side === "a" || side === "b") {
    const info = side === "a" ? match.team_a_info : match.team_b_info;
    const label = briefTeamLabel(info);
    if (label) return label;
  }
  const team = (Array.isArray(teams) ? teams : []).find(
    (t) => t && Number(t.team_id) === winner,
  );
  if (team) {
    const seedNo = nonNegativeIntOrNull(team.seed_no);
    const cap = teamCaptainName(team);
    if (seedNo !== null) {
      return cap ? `${seedNo} 号种子队（${cap}）` : `${seedNo} 号种子队`;
    }
    if (cap) return cap;
  }
  return `队 #${winner}`;
}

export function matchScoreText(match) {
  if (!match) return "";
  const a = match.score_a;
  const b = match.score_b;
  if ((a === null || a === undefined) && (b === null || b === undefined)) return "";
  const textA = a === null || a === undefined ? "—" : String(a);
  const textB = b === null || b === undefined ? "—" : String(b);
  return `${textA} : ${textB}`;
}

/** 比赛明细行（Dota 比赛 ID / 备注 / 时间等）；时间按 Asia/Shanghai 格式化。 */
export function matchDetailLines(match) {
  if (!match || typeof match !== "object") return [];
  const lines = [];
  if (match.status === "forfeit") {
    lines.push("判负记录：负方弃权/判负，胜方按判负结果晋级或夺冠。");
  }
  if (match.status === "void") {
    lines.push("重赛占位（不计分）：须改回已完成/判负后才能结算。");
  }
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
  if (!played && match.status === "pending") {
    lines.push("比赛时间：待定（以群内通知为准）");
  }
  return lines;
}

/** next_match 的「下一场已确定对阵」文案。 */
export function nextMatchText(match) {
  if (!match || typeof match !== "object") return "";
  return `${matchTitle(match)}：${matchSideLabel(match, "a")} vs ${matchSideLabel(match, "b")}`;
}

/** 仅接受 http/https 的联赛链接（安全渲染）。 */
export function bracketLeagueUrl(data) {
  if (!data || typeof data !== "object") return "";
  const raw = data.league_url || (data.season && data.season.league_url) || "";
  return safeHttpUrl(raw);
}

/** 状态指纹：仅数据变化时重绘主体（忽略可能存在的服务端时钟字段）。 */
export function bracketFingerprint(data) {
  if (!data || typeof data !== "object") return "";
  const { server_now_ms: _ignoredNow, ...rest } = data;
  return JSON.stringify(rest);
}

/** 终态：赛季提前结束/已结束，或本期已结算 → 停止轮询。 */
export function isBracketTerminal(data) {
  const seasonStatus = data && data.season ? data.season.status : null;
  const periodStatus = data && data.period ? data.period.status : null;
  return (
    seasonStatus === "ended_early" ||
    seasonStatus === "finished" ||
    periodStatus === "settled"
  );
}

export function hasBracketContent(data) {
  if (!data || typeof data !== "object") return false;
  const nonEmpty = (value) => Array.isArray(value) && value.length > 0;
  return (
    nonEmpty(data.teams) ||
    nonEmpty(data.schemes) ||
    nonEmpty(data.matches) ||
    Boolean(data.final)
  );
}

/** 空态（无赛季 / 无期次 / 选人未完成 / 无配对）说明与入口链接。 */
export function emptyStateInfo(data) {
  if (hasBracketContent(data)) return { empty: false, title: "", text: "", links: [] };
  const season = data && data.season ? data.season : null;
  const period = data && data.period ? data.period : null;
  const links = ["/period", "/draft"];
  if (!season) {
    return {
      empty: true,
      title: "赛事尚未开始",
      text: "赛季尚未初始化，请等待运营开放报名；选人完成后自动生成对阵。",
      links,
    };
  }
  if (!period) {
    return {
      empty: true,
      title: "暂无进行中的期次",
      text: "当前没有进行中的期次；开期并完成选人后自动生成对阵（三套配对方案 + 半决赛/决赛）。",
      links,
    };
  }
  const status = period.status;
  if (status !== "drafted" && status !== "settled") {
    const pno =
      period.period_no !== null && period.period_no !== undefined
        ? `第 ${period.period_no} 期`
        : "本期";
    return {
      empty: true,
      title: "选人完成后自动生成对阵",
      text: `${pno}当前状态：${periodStatusLabel(status)}。选人完成后自动生成对阵（三套配对方案 + 半决赛/决赛）。`,
      links,
    };
  }
  return {
    empty: true,
    title: "对阵尚未生成",
    text: "本期选人已完成，但配对方案与比赛对阵尚未生成；正常会在选人完成后自动生成，请稍后刷新。",
    links,
  };
}
