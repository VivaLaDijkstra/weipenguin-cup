// 分组与对阵页 `/bracket` 纯函数：队名、三套配对方案展示、期望值与抽签记录、
// 比赛状态/赛果/胜者文案、排序、空态、状态指纹与轮询终态判断。
// 不依赖 DOM，可在 node --test 中直接导入。

import { formatDateTime, safeHttpUrl } from "./format.js";
import { periodStatusLabel } from "./period-utils.js";

export const BRACKET_POLL_MS = 5000;
export const ARCHIVED_BRACKET_LABEL = "往期归档 · 只读";

const BRACKET_PERIOD_PATTERN = /^[0-9]+$/;

/**
 * 规范化期次参数：
 * - 省略 / null / "all"（大小写不敏感）→ "all"（当前最新期次）
 * - 正整数（整数或纯数字字符串）→ number
 * - 其他输入保留原始字符串，交给后端返回 400 校验错误（不静默改写）。
 */
export function normalizeBracketPeriod(period) {
  if (period === null || period === undefined) return "all";
  if (typeof period === "number") {
    return Number.isInteger(period) && period > 0 ? period : String(period);
  }
  if (typeof period === "string") {
    const trimmed = period.trim();
    if (trimmed.toLowerCase() === "all") return "all";
    if (BRACKET_PERIOD_PATTERN.test(trimmed)) {
      const n = Number(trimmed);
      if (Number.isSafeInteger(n) && n > 0) return n;
    }
    return period;
  }
  return String(period);
}

/** 解析页面 query（刷新/直达带 query 的链接）；非法值原样保留以便后端校验报错。 */
export function parseBracketQuery(search) {
  const out = { period: "all" };
  if (typeof search !== "string" || !search) return out;
  const raw = search.startsWith("?") ? search.slice(1) : search;
  for (const pair of raw.split("&")) {
    if (!pair) continue;
    const idx = pair.indexOf("=");
    const rawKey = idx === -1 ? pair : pair.slice(0, idx);
    const rawValue = idx === -1 ? "" : pair.slice(idx + 1);
    let key = rawKey;
    let value = rawValue;
    try {
      key = decodeURIComponent(rawKey.replace(/\+/g, " "));
      value = decodeURIComponent(rawValue.replace(/\+/g, " "));
    } catch (_err) {
      /* 保留原字符串 */
    }
    if (key === "period") out.period = normalizeBracketPeriod(value);
  }
  return out;
}

/** 后端 API 路径：默认/当前期省略 query，指定期次/非法值带 `?period=...`。 */
export function bracketApiPath(period) {
  const normalized = normalizeBracketPeriod(period);
  if (normalized === "all") return "/api/bracket";
  return `/api/bracket?period=${encodeURIComponent(String(normalized))}`;
}

/** 页面 URL（写入 history.replaceState；当前期省略 query）。 */
export function bracketPageUrl(period) {
  const normalized = normalizeBracketPeriod(period);
  if (normalized === "all") return "/bracket";
  return `/bracket?period=${encodeURIComponent(String(normalized))}`;
}

/** 期次选项文案：`第 N 期（已结算）`。 */
export function bracketPeriodLabel(period) {
  if (!period || typeof period !== "object") return "期次";
  const n = Number(period.period_no);
  const name = Number.isFinite(n) && n > 0 ? `第 ${Math.floor(n)} 期` : "期次";
  if (!period.status) return name;
  return `${name}（${periodStatusLabel(period.status)}）`;
}

/**
 * 期次下拉选项：当前期 + payload.periods 中各期（按 period_no 升序）。
 * 旧载荷缺 periods 时以当前 period 兜底；非法期次不进入选项。
 */
export function periodOptions(data, currentPeriod = "all") {
  const rawPeriods = data && Array.isArray(data.periods) ? data.periods : [];
  let periods = rawPeriods.filter((p) => p && typeof p === "object");
  if (!periods.length && data && data.period && typeof data.period === "object") {
    periods = [data.period];
  }
  const sorted = [...periods].sort((a, b) => {
    const na = Number(a && a.period_no);
    const nb = Number(b && b.period_no);
    if (Number.isFinite(na) && Number.isFinite(nb) && na !== nb) return na - nb;
    return Number((a && a.id) || 0) - Number((b && b.id) || 0);
  });
  const options = [{ value: "all", label: "当前期" }];
  const seen = new Set(["all"]);
  for (const period of sorted) {
    const no = Number(period.period_no);
    if (!Number.isFinite(no) || no <= 0) continue;
    const value = String(Math.floor(no));
    if (seen.has(value)) continue;
    seen.add(value);
    options.push({ value, label: bracketPeriodLabel(period) });
  }
  const current = normalizeBracketPeriod(currentPeriod);
  if (typeof current === "number" && !seen.has(String(current))) {
    options.push({ value: String(current), label: `第 ${current} 期` });
  }
  return options;
}

export const bracketPeriodOptions = periodOptions;

/** 赛季最新期次（period_no 最大；同号取 id 较大者）。 */
export function latestBracketPeriod(data) {
  const periods =
    data && Array.isArray(data.periods)
      ? data.periods.filter((p) => p && typeof p === "object")
      : [];
  if (!periods.length) {
    return data && data.period && typeof data.period === "object" ? data.period : null;
  }
  return periods.reduce((best, period) => {
    if (!best) return period;
    const bestNo = Number(best.period_no);
    const no = Number(period.period_no);
    if (Number.isFinite(no) && (!Number.isFinite(bestNo) || no > bestNo)) return period;
    if (no === bestNo && Number(period.id || 0) > Number(best.id || 0)) return period;
    return best;
  }, null);
}

/** 是否为往期归档（非最新期次）；优先信任后端 archived/is_current 标记。 */
export function isBracketArchived(data) {
  if (!data || typeof data !== "object") return false;
  if (typeof data.archived === "boolean") return data.archived;
  if (typeof data.is_current === "boolean") {
    return Boolean(data.period) && data.is_current === false;
  }
  const period = data.period && typeof data.period === "object" ? data.period : null;
  const latest = latestBracketPeriod(data);
  if (!period || !latest) return false;
  if (
    period.id !== null &&
    period.id !== undefined &&
    latest.id !== null &&
    latest.id !== undefined
  ) {
    return Number(period.id) !== Number(latest.id);
  }
  return Number(period.period_no) !== Number(latest.period_no);
}

export const isArchivedBracket = isBracketArchived;
export const isArchived = isBracketArchived;

/** 下拉框当前选中值：当前期（默认/`all`）显示为 "all"，指定期号显示为对应期号。 */
export function bracketSelectedPeriodValue(data, period) {
  void data;
  const normalized = normalizeBracketPeriod(period);
  if (normalized === "all") return "all";
  return String(normalized);
}

/** 非法/不存在期次的友好错误文案。 */
export function bracketPeriodErrorMessage(period, status = 0) {
  const normalized = normalizeBracketPeriod(period);
  const raw =
    typeof normalized === "number" ? `第 ${normalized} 期` : String(normalized || "");
  if (status === 404) {
    return `${raw || "该期次"}不存在或尚未创建；请选择其他期次，或查看当前期。`;
  }
  if (status === 400) {
    return `期次参数不合法（${raw || "空值"}）；请检查链接，或查看当前期。`;
  }
  return "加载该期次失败；请稍后重试，或查看当前期。";
}

/** 页面底部轮询说明（归档期次不自动刷新）。 */
export function bracketPollNote(_data) {
  return "本页只读：赛果由运营录入/修改。";
}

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

/** 种子 → 队名；优先话事人昵称队名（如「铅笔队」），无昵称时退回序号。 */
export function seedTeamLabel(seedNo, teams = []) {
  if (seedNo === null || seedNo === undefined || seedNo === "") return "待定";
  const n = Number(seedNo);
  if (!Number.isFinite(n) || n <= 0) return `队 ${String(seedNo)}`;
  const team = (Array.isArray(teams) ? teams : []).find(
    (t) => t && Number(t.seed_no) === n,
  );
  const cap = team ? teamCaptainName(team) : "";
  return cap ? `${cap}队` : `${n} 号队`;
}

export function formatPairingPair(pair, teams = []) {
  if (!Array.isArray(pair) || pair.length < 2) return "";
  return `${seedTeamLabel(pair[0], teams)} vs ${seedTeamLabel(pair[1], teams)}`;
}

/** 方案 pairs: [[1,2],[3,4]] → "甲队 vs 乙队 · 丙队 vs 丁队"。 */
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
  void: "本场作废 · 不计分",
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
  if (cap) return `${cap}队`;
  if (seedNo !== null) return `${seedNo} 号队`;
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
    if (cap) return `${cap}队`;
    if (seedNo !== null) return `${seedNo} 号队`;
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
    lines.push("本场作废 · 不计分。");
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

/** 是否继续轮询：仅当前最新期次且未到终态才自动刷新；往期归档不轮询。 */
export function shouldPollBracket(data) {
  return !isBracketTerminal(data) && !isBracketArchived(data);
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
  if (isBracketArchived(data)) {
    const pno =
      period.period_no !== null && period.period_no !== undefined
        ? `第 ${period.period_no} 期`
        : "该往期期次";
    if (period.status === "drafted" || period.status === "settled") {
      return {
        empty: true,
        title: "该期暂无对阵记录",
        text: `${pno}已选人但尚未生成配对方案或比赛对阵（往期归档仅展示已生成内容）。`,
        links: [],
      };
    }
    return {
      empty: true,
      title: "该期尚无对阵数据",
      text: `${pno}当前状态：${periodStatusLabel(period.status)}；往期归档仅展示已生成的配对与赛果。`,
      links: [],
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

/** 行级 "我" 判定（bracket.js 复用，避免各页重复实现）。 */
export function isMeRow(row, myId) {
  return (
    myId !== null &&
    myId !== undefined &&
    row &&
    row.player_id !== undefined &&
    row.player_id !== null &&
    Number(row.player_id) === Number(myId)
  );
}

/** 从公开 bracket payload 的队伍/成员中定位当前登录者的队伍。 */
export function findMyTeam(data, myId) {
  if (!data || myId === null || myId === undefined) return null;
  const mid = Number(myId);
  if (!Number.isFinite(mid)) return null;
  const teams = Array.isArray(data.teams) ? data.teams : [];
  for (const team of teams) {
    if (!team || typeof team !== "object") continue;
    const cap = team.captain && typeof team.captain === "object" ? team.captain : null;
    const capId = cap && cap.player_id !== undefined && cap.player_id !== null
      ? Number(cap.player_id)
      : team.captain_id !== undefined && team.captain_id !== null
        ? Number(team.captain_id)
        : null;
    if (capId === mid) {
      return {
        team,
        team_id: team.team_id ?? team.id ?? null,
        seed_no: team.seed_no ?? null,
        role: "captain",
        member: cap,
      };
    }
    const members = Array.isArray(team.members) ? team.members : [];
    for (const member of members) {
      if (!member || typeof member !== "object") continue;
      if (Number(member.player_id) !== mid) continue;
      const captain = member.role === "captain" || member.is_captain === true;
      return {
        team,
        team_id: team.team_id ?? team.id ?? null,
        seed_no: team.seed_no ?? null,
        role: captain ? "captain" : "member",
        member,
      };
    }
  }
  return null;
}

/** 某场比赛是否包含指定队伍（team_id 优先，缺失时用 seed_no 兜底）。 */
export function matchInvolvesTeam(match, myTeam) {
  if (!match || !myTeam) return false;
  const tid = myTeam.team_id;
  const seed = myTeam.seed_no;
  for (const side of ["a", "b"]) {
    const direct = side === "a" ? match.team_a : match.team_b;
    if (tid !== null && tid !== undefined && direct !== null && direct !== undefined) {
      if (Number(direct) === Number(tid)) return true;
    }
    const info = side === "a" ? match.team_a_info : match.team_b_info;
    if (
      info &&
      seed !== null &&
      seed !== undefined &&
      info.seed_no !== null &&
      info.seed_no !== undefined &&
      Number(info.seed_no) === Number(seed)
    ) {
      return true;
    }
  }
  return false;
}

export function matchSideForTeam(match, myTeam) {
  if (!match || !myTeam) return null;
  const tid = myTeam.team_id;
  const seed = myTeam.seed_no;
  for (const side of ["a", "b"]) {
    const direct = side === "a" ? match.team_a : match.team_b;
    if (tid !== null && tid !== undefined && direct !== null && direct !== undefined) {
      if (Number(direct) === Number(tid)) return side;
    }
    const info = side === "a" ? match.team_a_info : match.team_b_info;
    if (
      info &&
      seed !== null &&
      seed !== undefined &&
      info.seed_no !== null &&
      info.seed_no !== undefined &&
      Number(info.seed_no) === Number(seed)
    ) {
      return side;
    }
  }
  return null;
}

/** 我队下一场待进行比赛（可能不同于全局 next_match）。 */
export function myTeamNextMatch(data, myId) {
  const myTeam = findMyTeam(data, myId);
  if (!myTeam) return null;
  const matches = orderedMatches(data);
  return (
    matches.find(
      (m) => m && m.status === "pending" && matchInvolvesTeam(m, myTeam),
    ) || null
  );
}

export function matchAnchorId(match) {
  if (!match) return "bracket-matches";
  if (match.id !== null && match.id !== undefined) return `match-${match.id}`;
  if (match.stage && match.slot !== null && match.slot !== undefined) {
    return `match-${match.stage}-${match.slot}`;
  }
  if (match.stage) return `match-${match.stage}`;
  return "bracket-matches";
}

/**
 * 对阵页主入口文案：有我队下一场 → 看我队对阵（定位到该场）；否则按实
 * 显示「看对阵」。游客 / 未入队 / 已淘汰均回落到全局赛程。
 */
export function myTeamCta(data, myId) {
  const next = myTeamNextMatch(data, myId);
  if (next) {
    return {
      label: "看我队对阵",
      target: "match",
      matchId: next.id ?? null,
      anchor: matchAnchorId(next),
    };
  }
  return {
    label: "看对阵",
    target: "matches",
    matchId: null,
    anchor: "bracket-matches",
  };
}
