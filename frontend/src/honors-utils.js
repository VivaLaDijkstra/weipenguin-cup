// 荣誉与名人堂页 `/honors` 纯函数：期次筛选（API query、URL、选项）、
// honor 中文名/描述与排序、并列/跳位/名次文案、空态与名人堂状态文案、
// 状态指纹与轮询终态判断。不依赖 DOM，可在 node --test 中直接导入。

import { formatDateTime } from "./format.js";
import { periodStatusLabel } from "./period-utils.js";
import { normalizePeriod, periodFilterLabel } from "./standings-utils.js";

export { normalizePeriod, periodFilterLabel };

export const HONORS_POLL_MS = 5000;

export const HONOR_ORDER = Object.freeze([
  "leader_goose",
  "captain_king",
  "strongest_pokemon",
  "defending_champion",
  "period_mvp",
  "avenger",
]);

export const HONOR_DEFS = Object.freeze([
  {
    code: "leader_goose",
    name: "领头鹅",
    scope: "cumulative",
    scopeLabel: "截至本期累计",
    metric: "total",
    valueUnit: "分",
    description: "截至本期的赛季累计总榜总分最高",
  },
  {
    code: "captain_king",
    name: "话事之王",
    scope: "cumulative",
    scopeLabel: "截至本期累计",
    metric: "captain_track",
    valueUnit: "分",
    description: "截至本期的赛季累计话事人 track 最高",
  },
  {
    code: "strongest_pokemon",
    name: "最强宝可梦",
    scope: "cumulative",
    scopeLabel: "截至本期累计",
    metric: "pokemon_track",
    valueUnit: "分",
    description: "截至本期的赛季累计宝可梦 track 最高",
  },
  {
    code: "defending_champion",
    name: "卫冕冠军",
    scope: "period",
    scopeLabel: "本期",
    metric: "duoguan_count",
    valueUnit: "次",
    description: "本期获得「夺冠」称号的成员（含并列）",
  },
  {
    code: "period_mvp",
    name: "当期 MVP",
    scope: "period",
    scopeLabel: "本期分榜",
    metric: "period_total",
    valueUnit: "分",
    description: "本期分榜积分最高（含选人得分；一次性混填分 老六/错付 只进入累计榜，不算本期）",
  },
  {
    code: "avenger",
    name: "复仇者",
    scope: "period",
    scopeLabel: "本期分榜",
    metric: "shouren_count",
    valueUnit: "次",
    description: "本期分榜手刃次数最多（至少发生一次才颁发）",
  },
]);

export const HALL_OF_FAME_ORDER = Object.freeze([
  "legend_captain",
  "pokemon_master",
  "champion_harvester",
  "nemesis_finisher",
  "best_bond",
  "talent_scout",
]);

export const HALL_OF_FAME_DEFS = Object.freeze([
  {
    code: "legend_captain",
    name: "传奇话事人",
    scope: "season",
    scopeLabel: "赛季荣誉",
    metric: "captain_track",
    valueUnit: "分",
    description: "赛季累计话事人 track 第一",
  },
  {
    code: "pokemon_master",
    name: "宝可梦大师",
    scope: "season",
    scopeLabel: "赛季荣誉",
    metric: "pokemon_track",
    valueUnit: "分",
    description: "赛季累计宝可梦 track 第一",
  },
  {
    code: "champion_harvester",
    name: "冠军收割机",
    scope: "season",
    scopeLabel: "赛季荣誉",
    metric: "duoguan_count",
    valueUnit: "次",
    description: "分榜夺冠次数最高（至少发生一次才颁发）",
  },
  {
    code: "nemesis_finisher",
    name: "宿敌终结者",
    scope: "season",
    scopeLabel: "赛季荣誉",
    metric: "shouren_count",
    valueUnit: "次",
    description: "分榜手刃次数最高（至少发生一次才颁发）",
  },
  {
    code: "best_bond",
    name: "最强羁绊",
    scope: "season",
    scopeLabel: "赛季荣誉",
    metric: "bond_wins",
    valueUnit: "局",
    description: "共同获胜局数最多的羁绊组合，按双方与场次去重",
  },
  {
    code: "talent_scout",
    name: "伯乐",
    scope: "season",
    scopeLabel: "赛季荣誉",
    metric: "distinct_pokemon",
    valueUnit: "位",
    description: "带队获胜时共同出场的不同宝可梦人数最多，按话事人统计，同一人跨期只算一次，含替补",
  },
]);

const HONOR_MAP = Object.fromEntries(HONOR_DEFS.map((item) => [item.code, item]));
const HALL_MAP = Object.fromEntries(HALL_OF_FAME_DEFS.map((item) => [item.code, item]));

// ---------------------------------------------------------------------------
// Metadata / ordering
// ---------------------------------------------------------------------------

export function honorMeta(code) {
  const key = String(code || "");
  return (
    HONOR_MAP[key] || {
      code: key,
      name: key || "荣誉",
      scope: "",
      scopeLabel: "",
      metric: "",
      valueUnit: "",
      description: "",
    }
  );
}

export function hallHonorMeta(code) {
  const key = String(code || "");
  return (
    HALL_MAP[key] || {
      code: key,
      name: key || "赛季荣誉",
      scope: "season",
      scopeLabel: "赛季荣誉",
      metric: "",
      valueUnit: "",
      description: "",
    }
  );
}

export function honorName(code, fallback = "") {
  const key = String(code || "");
  if (HONOR_MAP[key]) return HONOR_MAP[key].name;
  if (HALL_MAP[key]) return HALL_MAP[key].name;
  return fallback || key;
}

export function honorDescription(code, fallback = "") {
  const key = String(code || "");
  const meta = HONOR_MAP[key] || HALL_MAP[key];
  return (meta && meta.description) || fallback || "";
}

function orderIndex(order, code, fallbackIndex) {
  const index = order.indexOf(String(code || ""));
  return index === -1 ? order.length + fallbackIndex : index;
}

/** 按固定展示顺序排序；未知 code 保持原顺序排在末尾。 */
export function sortHonors(entries) {
  if (!Array.isArray(entries)) return [];
  return entries
    .map((entry, index) => ({ entry, index }))
    .sort((a, b) => {
      const ca = a.entry && typeof a.entry === "object" ? a.entry.code : "";
      const cb = b.entry && typeof b.entry === "object" ? b.entry.code : "";
      return orderIndex(HONOR_ORDER, ca, a.index) - orderIndex(HONOR_ORDER, cb, b.index);
    })
    .map((item) => item.entry);
}

export function sortHallEntries(entries) {
  if (!Array.isArray(entries)) return [];
  return entries
    .map((entry, index) => ({ entry, index }))
    .sort((a, b) => {
      const ca = a.entry && typeof a.entry === "object" ? a.entry.code : "";
      const cb = b.entry && typeof b.entry === "object" ? b.entry.code : "";
      return orderIndex(HALL_OF_FAME_ORDER, ca, a.index) - orderIndex(HALL_OF_FAME_ORDER, cb, b.index);
    })
    .map((item) => item.entry);
}

// ---------------------------------------------------------------------------
// Value formatting
// ---------------------------------------------------------------------------

export function formatHonorNumber(value) {
  if (value === null || value === undefined || value === "") return "—";
  const n = Number(value);
  if (!Number.isFinite(n)) return "—";
  return String(Math.round(n * 100) / 100);
}

export function honorValueText(code, value) {
  if (value === null || value === undefined || value === "") return "";
  const n = Number(value);
  if (!Number.isFinite(n)) return "";
  const v = formatHonorNumber(n);
  switch (String(code || "")) {
    case "leader_goose":
      return `总分 ${v} 分`;
    case "captain_king":
    case "legend_captain":
      return `话事人 track ${v} 分`;
    case "strongest_pokemon":
    case "pokemon_master":
      return `宝可梦 track ${v} 分`;
    case "period_mvp":
      return `本期积分 ${v} 分`;
    case "defending_champion":
      return `夺冠 ×${v}`;
    case "avenger":
    case "nemesis_finisher":
      return `手刃 ${v} 次`;
    case "champion_harvester":
      return `夺冠 ${v} 次`;
    case "best_bond":
      return `共同获胜 ${v} 局`;
    case "talent_scout":
      return `带出 ${v} 位不同宝可梦`;
    default:
      return `${v}`;
  }
}

// ---------------------------------------------------------------------------
// Normalization
// ---------------------------------------------------------------------------

function toNullableNumber(value) {
  if (value === null || value === undefined || value === "") return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

function playerDisplayName(player) {
  if (!player || typeof player !== "object") return "";
  const nick = typeof player.nickname === "string" ? player.nickname.trim() : "";
  if (nick) return nick;
  if (player.player_id !== null && player.player_id !== undefined) {
    return `玩家 #${player.player_id}`;
  }
  return "未知玩家";
}

function normalizePlayer(raw, code, fallbackRank = 1) {
  if (!raw || typeof raw !== "object") return null;
  const rankRaw = Number(raw.rank);
  const rank = Number.isFinite(rankRaw) && rankRaw > 0 ? rankRaw : fallbackRank;
  const value = toNullableNumber(raw.value);
  const label =
    typeof raw.value_label === "string" && raw.value_label
      ? raw.value_label
      : value === null
        ? ""
        : honorValueText(code, value);
  const pokemon = Array.isArray(raw.pokemon)
    ? raw.pokemon
        .filter((item) => item && typeof item === "object" && item.player_id !== null && item.player_id !== undefined)
        .map((item) => ({
          player_id: Number(item.player_id),
          nickname: item.nickname === null || item.nickname === undefined ? "" : String(item.nickname),
        }))
    : [];
  const countRaw = toNullableNumber(raw.pokemon_count);
  return {
    player_id: toNullableNumber(raw.player_id),
    nickname: raw.nickname === null || raw.nickname === undefined ? "" : String(raw.nickname),
    rank,
    value,
    value_label: label,
    tied: Boolean(raw.tied),
    partner_id: toNullableNumber(raw.partner_id),
    partner_nickname:
      raw.partner_nickname === null || raw.partner_nickname === undefined
        ? ""
        : String(raw.partner_nickname),
    pokemon_count: countRaw === null ? pokemon.length : countRaw,
    pokemon,
    total: toNullableNumber(raw.total),
    track_captain: toNullableNumber(raw.track_captain),
    track_pokemon: toNullableNumber(raw.track_pokemon),
  };
}

function normalizePair(raw, code, fallbackRank = 1) {
  if (!raw || typeof raw !== "object") return null;
  const rankRaw = Number(raw.rank);
  const rank = Number.isFinite(rankRaw) && rankRaw > 0 ? rankRaw : fallbackRank;
  const value = toNullableNumber(raw.value);
  const valueLabel =
    typeof raw.value_label === "string" && raw.value_label
      ? raw.value_label
      : value === null
        ? ""
        : honorValueText(code, value);
  let players = Array.isArray(raw.players)
    ? raw.players.map((p) => normalizePlayer(p, code, rank)).filter(Boolean)
    : [];
  if (!players.length && Array.isArray(raw.player_ids)) {
    players = raw.player_ids
      .slice(0, 2)
      .map((pid) => normalizePlayer({ player_id: pid }, code, rank))
      .filter(Boolean);
  }
  const pairValue = value === null && players.length ? players[0].value : value;
  const label = valueLabel || (pairValue === null ? "" : honorValueText(code, pairValue));
  const tied = Boolean(raw.tied);
  const normalizedPlayers = players.map((player) => ({
    ...player,
    rank,
    value: pairValue === null ? player.value : pairValue,
    value_label: label,
    tied,
  }));
  return {
    rank,
    value: pairValue,
    value_label: label,
    tied,
    players: normalizedPlayers,
  };
}

function pairsFromPlayers(players, code) {
  const groups = [];
  const seen = new Set();
  for (const player of players) {
    if (player.partner_id === null || player.partner_id === undefined) {
      groups.push({
        rank: player.rank,
        value: player.value,
        value_label: player.value_label,
        tied: player.tied,
        players: [player],
      });
      continue;
    }
    const key = [player.player_id, player.partner_id]
      .map((value) => (value === null ? "?" : String(value)))
      .sort()
      .join("-");
    if (seen.has(key)) continue;
    seen.add(key);
    const partner = players.find((candidate) => candidate.player_id === player.partner_id);
    groups.push({
      rank: player.rank,
      value: player.value,
      value_label: player.value_label,
      tied: player.tied,
      players: partner ? [player, partner] : [player],
    });
  }
  return groups;
}

/**
 * Normalize one honor entry (flowing or hall) for rendering / assertions.
 * Accepts raw API objects or already-normalized entries; fills defaults from
 * the canonical honor metadata so unknown or partial payloads still render.
 */
export function normalizeHonorEntry(entry, { hall = false } = {}) {
  if (!entry || typeof entry !== "object") return null;
  const code = String(entry.code || "");
  const meta = hall ? hallHonorMeta(code) : honorMeta(code);
  const isPairCode = code === "best_bond";

  let players = (Array.isArray(entry.players) ? entry.players : [])
    .map((item) => normalizePlayer(item, code))
    .filter(Boolean);
  let pairs = (Array.isArray(entry.pairs) ? entry.pairs : [])
    .map((item) => normalizePair(item, code))
    .filter(Boolean);

  let ranking;
  if (isPairCode) {
    ranking = (Array.isArray(entry.ranking) ? entry.ranking : [])
      .map((item) => normalizePair(item, code))
      .filter(Boolean);
  } else {
    ranking = (Array.isArray(entry.ranking) ? entry.ranking : [])
      .map((item) => normalizePlayer(item, code))
      .filter(Boolean);
  }

  const isPair = isPairCode || pairs.length > 0;
  if (isPair) {
    if (!pairs.length && ranking.length) {
      const rank1 = ranking.filter((item) => item.rank === 1);
      pairs = rank1.length ? rank1 : ranking;
    }
    if (!pairs.length && players.some((p) => p.partner_id !== null)) {
      pairs = pairsFromPlayers(players, code);
    }
    if (pairs.length) {
      const topPairs = pairs.filter((pair) => pair.rank === 1);
      const winners = topPairs.length ? topPairs : pairs;
      if (!ranking.length) ranking = pairs;
      if (!players.length) players = winners.flatMap((pair) => pair.players);
      pairs = winners;
    }
  } else if (players.length) {
    const topPlayers = players.filter((player) => player.rank === 1);
    if (topPlayers.length) players = topPlayers;
    if (!ranking.length) ranking = players;
  } else if (ranking.length) {
    players = ranking.filter((item) => item.rank === 1);
  }

  const topCount = isPair ? pairs.length : players.length;
  const vacant = topCount === 0;
  const tied = vacant
    ? false
    : entry.tied !== undefined
      ? Boolean(entry.tied)
      : topCount > 1;
  const scope = entry.scope || meta.scope || (hall ? "season" : "");
  const scopeLabel =
    meta.scopeLabel ||
    (scope === "cumulative"
      ? "截至本期累计"
      : scope === "period"
        ? "本期"
        : scope === "season"
          ? "赛季荣誉"
          : "");
  const sharedRankRaw = toNullableNumber(entry.shared_rank);
  return {
    code,
    name: entry.name || meta.name || code,
    description: entry.description || meta.description || "",
    scope,
    scopeLabel,
    metric: entry.metric || meta.metric || "",
    value_unit: entry.value_unit || meta.valueUnit || "",
    period_no: toNullableNumber(entry.period_no),
    period_id: toNullableNumber(entry.period_id),
    vacant,
    tied,
    shared_rank: vacant ? null : sharedRankRaw === null ? 1 : sharedRankRaw,
    isPair,
    players,
    pairs: isPair ? pairs : [],
    ranking,
    note: typeof entry.note === "string" ? entry.note : "",
  };
}

export function normalizeHallEntry(entry) {
  return normalizeHonorEntry(entry, { hall: true });
}

// ---------------------------------------------------------------------------
// Tie / rank / winner text
// ---------------------------------------------------------------------------

/** 并列共享与跳位说明（含空榜文案）。 */
export function honorRankNote(entry) {
  const normalized = normalizeHonorEntry(entry);
  if (!normalized) return "";
  if (normalized.vacant) return "空缺（暂无记录）";
  const isPair = normalized.isPair;
  const topCount = isPair
    ? normalized.pairs.length || 1
    : normalized.players.length || 1;
  if (normalized.tied || topCount > 1) {
    const unit = isPair ? "组" : "人";
    return `并列共享第 1 名（${topCount} ${unit}并列，后续名次跳位，如 1、1、3）`;
  }
  return "独占第 1 名";
}

export const honorTieNote = honorRankNote;

/** 完整名次行（保留 1、1、3 的跳位展示）。 */
export function honorRankingLines(entry, { limit = 0 } = {}) {
  const normalized = normalizeHonorEntry(entry);
  if (!normalized) return [];
  let list = normalized.ranking;
  if (!list.length) list = normalized.isPair ? normalized.pairs : normalized.players;
  const lines = [];
  for (const item of list) {
    if (normalized.isPair || Array.isArray(item.players)) {
      const names = (item.players || [])
        .map(playerDisplayName)
        .filter(Boolean)
        .join(" 与 ");
      const label = item.value_label || honorValueText(normalized.code, item.value);
      lines.push(`#${item.rank ?? "?"} ${names || "未知组合"}${label ? ` · ${label}` : ""}`);
    } else {
      const label = item.value_label || honorValueText(normalized.code, item.value);
      lines.push(`#${item.rank ?? "?"} ${playerDisplayName(item)}${label ? ` · ${label}` : ""}`);
    }
    if (limit > 0 && lines.length >= limit) break;
  }
  return lines;
}

/** 获奖者昵称文本：单人用「、」，羁绊组合用「A 与 B」（多组用「；」）。 */
export function honorWinnerNames(entry) {
  const normalized = normalizeHonorEntry(entry);
  if (!normalized || normalized.vacant) return "";
  if (normalized.isPair) {
    const groups = normalized.pairs.length
      ? normalized.pairs
      : normalized.players.map((player) => ({ players: [player] }));
    return groups
      .map((group) => (group.players || []).map(playerDisplayName).filter(Boolean).join(" 与 "))
      .filter(Boolean)
      .join("；");
  }
  return normalized.players.map(playerDisplayName).filter(Boolean).join("、");
}

export function honorSummaryLine(entry) {
  const normalized = normalizeHonorEntry(entry);
  if (!normalized) return "";
  const names = honorWinnerNames(normalized);
  return `${normalized.name}：${names || "空缺"}`;
}

export function historyRecordSummary(record) {
  if (!record || typeof record !== "object") return [];
  return sortHonors(record.honors).map((honor) => honorSummaryLine(honor)).filter(Boolean);
}

// ---------------------------------------------------------------------------
// Filters: API query / page URL / options
// ---------------------------------------------------------------------------

export function honorsPeriodLabel(period) {
  const normalized = normalizePeriod(period);
  return normalized === "all" ? "当前（最新已结算期次）" : `第 ${normalized} 期`;
}

/** 后端 API query：`?period=all|N`。 */
export function honorsApiQuery(period) {
  const normalized = normalizePeriod(period);
  return `?period=${normalized === "all" ? "all" : normalized}`;
}

export function honorsApiPath(period) {
  return `/api/honors${honorsApiQuery(period)}`;
}

/** 页面 URL（写入 history.replaceState；默认 all 省略 query）。 */
export function honorsPageUrl(period) {
  const normalized = normalizePeriod(period);
  return normalized === "all" ? "/honors" : `/honors?period=${normalized}`;
}

/** 解析页面 query（刷新/直达带 query 的链接）；非法值退回 all。 */
export function parseHonorsQuery(search) {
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
    if (key === "period") out.period = normalizePeriod(value);
  }
  return out;
}

/** 期次下拉选项：最新/当前 + 第 1..N 期（N 取 periods_total / latest_period / 当前筛选的最大值）。 */
export function honorsPeriodOptions(data, currentPeriod = "all") {
  const season = data && data.season ? data.season : null;
  const latest = data && data.latest_period ? data.latest_period : null;
  const current = normalizePeriod(currentPeriod);
  let maxPeriod = 0;
  for (const raw of [
    season && season.periods_total,
    latest && latest.period_no,
    typeof current === "number" ? current : null,
  ]) {
    const n = Number(raw);
    if (Number.isFinite(n) && n > maxPeriod) maxPeriod = Math.floor(n);
  }
  const options = [{ value: "all", label: honorsPeriodLabel("all") }];
  for (let n = 1; n <= maxPeriod; n += 1) {
    options.push({ value: String(n), label: `第 ${n} 期` });
  }
  return options;
}

// ---------------------------------------------------------------------------
// Status / empty / hall state / fingerprint
// ---------------------------------------------------------------------------

export function honorsEmptyInfo(data) {
  const season = data && typeof data === "object" ? data.season : null;
  if (!season) {
    return {
      empty: true,
      title: "荣誉与名人堂尚未开放",
      text: "赛季尚未初始化；首期正式结算后，流动荣誉会显示在这里，正常完赛后生成赛季名人堂。",
    };
  }
  return { empty: false, title: "", text: "" };
}

export function honorsNoticeInfo(data) {
  if (!data || typeof data !== "object" || !data.season) return null;
  if (data.status === "pending") {
    if (data.period && data.period.period_no !== null && data.period.period_no !== undefined) {
      return {
        kind: "info",
        text: `第 ${data.period.period_no} 期尚未结算：流动荣誉在每期正式结算后更新，以下仅展示已确认的各期记录。`,
      };
    }
    return {
      kind: "info",
      text: "尚无已结算期次：第一期开始时荣誉为空，每期正式结算后更新流动荣誉并保留各期记录。",
    };
  }
  const honors = Array.isArray(data.honors) ? data.honors : [];
  if (honors.length && honors.every((honor) => honor && honor.vacant === true)) {
    const pno = honors[0].period_no;
    const label =
      pno !== null && pno !== undefined
        ? `第 ${pno} 期`
        : data.period && data.period.period_no !== null && data.period.period_no !== undefined
          ? `第 ${data.period.period_no} 期`
          : "当前";
    return {
      kind: "info",
      text: `${label}已结算，但暂无满足条件的荣誉记录（空榜空缺）；次数类纪录至少发生一次才颁发。`,
    };
  }
  return null;
}

export function honorsMetaLines(data) {
  if (!data || typeof data !== "object") return [];
  const lines = [];
  const season = data.season || null;
  if (season) {
    lines.push(`赛季：${season.name || "S1"} · 已结算 ${Number(data.settled_periods || 0)} 期`);
  }
  const filter = normalizePeriod(
    data.period_filter !== undefined ? data.period_filter : data.scope,
  );
  const period = data.period || null;
  if (period && period.period_no !== null && period.period_no !== undefined) {
    lines.push(`当前筛选期次：第 ${period.period_no} 期（${periodStatusLabel(period.status)}）`);
  } else {
    lines.push(`当前筛选：${honorsPeriodLabel(filter)}`);
  }
  const updated = formatDateTime(data.generated_at);
  if (updated) lines.push(`数据生成时间：${updated}`);
  return lines;
}

export function hallOfFameState(hall) {
  const raw = hall && typeof hall === "object" ? hall : {};
  if (raw.available === true) {
    return {
      kind: "available",
      badge: "已生成",
      badgeClass: "badge badge-mine",
      notice: "赛季正常完赛，赛季名人堂已生成；并列者共享荣誉。",
      noticeKind: "ok",
      showEntries: true,
      entries: Array.isArray(raw.entries) ? raw.entries : [],
    };
  }
  if (raw.ended_early === true) {
    return {
      kind: "ended_early",
      badge: "提前结束",
      badgeClass: "badge status-ended_early",
      notice: raw.message || "赛季提前结束，已确认各期荣誉保留，赛季大奖空缺。",
      noticeKind: "warning",
      showEntries: false,
      entries: [],
    };
  }
  return {
    kind: "pending",
    badge: "待生成",
    badgeClass: "badge badge-muted",
    notice: raw.message || "赛季尚未结束，名人堂待完赛后生成。",
    noticeKind: "info",
    showEntries: false,
    entries: [],
  };
}

/** 状态指纹：忽略每次请求都会变的 generated_at。 */
export function honorsFingerprint(data) {
  if (!data || typeof data !== "object") return "";
  const { generated_at: _ignored, ...rest } = data;
  return JSON.stringify(rest);
}

export function isHonorsTerminal(data) {
  const status = data && data.season ? data.season.status : null;
  return status === "finished" || status === "ended_early";
}
