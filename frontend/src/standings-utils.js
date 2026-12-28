// 排行榜页 `/standings` 纯函数：期次/track 筛选（API query、URL、选项）、
// 分数与称号展示文案、状态/空态说明、状态指纹与轮询终态判断。
// 不依赖 DOM，可在 node --test 中直接导入。

import { formatDateTime } from "./format.js";
import { periodStatusLabel } from "./period-utils.js";

export const STANDINGS_POLL_MS = 5000;
export const STANDINGS_IDLE_MS = 8000;

export const TRACK_OPTIONS = Object.freeze([
  { value: "", label: "总分" },
  { value: "captain", label: "话事人" },
  { value: "pokemon", label: "宝可梦" },
]);

export const TRACK_LABELS = Object.freeze({
  captain: "话事人",
  pokemon: "宝可梦",
});

/** 规范化 track 筛选值：仅 captain / pokemon，其余一律视为总榜 ""。 */
export function normalizeTrack(track) {
  return track === "captain" || track === "pokemon" ? track : "";
}

export function trackLabel(track) {
  const key = normalizeTrack(track);
  return key ? TRACK_LABELS[key] : "总分";
}

/** 规范化期次筛选：正整数或 "all"。 */
export function normalizePeriod(period) {
  if (period === null || period === undefined || period === "" || period === "all") {
    return "all";
  }
  if (typeof period === "boolean") return "all";
  if (typeof period === "string" && !/^[0-9]+$/.test(period.trim())) return "all";
  const n = Number(period);
  return Number.isInteger(n) && n > 0 ? n : "all";
}

export function periodFilterLabel(period) {
  const p = normalizePeriod(period);
  return p === "all" ? "全部期次" : `第 ${p} 期`;
}

/** 后端 API query：`?period=all|N[&track=captain|pokemon]`。 */
export function standingsApiQuery(period, track) {
  const p = normalizePeriod(period);
  const t = normalizeTrack(track);
  const parts = [`period=${p === "all" ? "all" : p}`];
  if (t) parts.push(`track=${t}`);
  return `?${parts.join("&")}`;
}

export function standingsApiPath(period, track) {
  return `/api/standings${standingsApiQuery(period, track)}`;
}

/** 页面 URL（写入 history.replaceState；默认组合省略 query）。 */
export function standingsPageUrl(period, track) {
  const p = normalizePeriod(period);
  const t = normalizeTrack(track);
  const parts = [];
  if (p !== "all") parts.push(`period=${p}`);
  if (t) parts.push(`track=${t}`);
  return parts.length ? `/standings?${parts.join("&")}` : "/standings";
}

/** 解析页面 query（刷新/直达带 query 的链接）；非法值退回默认。 */
export function parseStandingsQuery(search) {
  const out = { period: "all", track: "" };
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
    else if (key === "track") out.track = normalizeTrack(value);
  }
  return out;
}

/**
 * 期次下拉选项：全部期次 + 第 1..N 期。
 * N 取 season.periods_total / latest_period.period_no / 当前筛选期次的最大值。
 */
export function periodOptions(data, currentPeriod = "all") {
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
  const options = [{ value: "all", label: periodFilterLabel("all") }];
  for (let n = 1; n <= maxPeriod; n += 1) {
    options.push({ value: String(n), label: `第 ${n} 期` });
  }
  return options;
}

/** 原始积分（总分/小计）：负分照实显示。 */
export function formatPoints(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return "—";
  const rounded = Math.round(n * 100) / 100;
  return String(rounded);
}

/** 增量文案：正数 +N、负数 -N、0 显示 0。 */
export function formatSignedDelta(value) {
  const n = Number(value);
  if (!Number.isFinite(n) || n === 0) return "0";
  const abs = Math.abs(n);
  const text = Number.isInteger(abs) ? String(abs) : String(Math.round(abs * 100) / 100);
  return n > 0 ? `+${text}` : `-${text}`;
}

export function deltaClass(value) {
  const n = Number(value);
  if (!Number.isFinite(n) || n === 0) return "delta-zero";
  return n > 0 ? "delta-pos" : "delta-neg";
}

/** 称号徽章文案：`称号名 ×次数（±delta）`（0 分称号同样展示）。 */
export function titleChipText(item) {
  if (!item || typeof item !== "object") return "";
  const name = item.name || item.title_name || item.code || item.title_code || "未知称号";
  const countRaw = Number(item.count);
  const deltaRaw = Number(item.delta);
  const count = Number.isFinite(countRaw) ? countRaw : 0;
  const delta = Number.isFinite(deltaRaw) ? deltaRaw : 0;
  return `${name} ×${count}（${formatSignedDelta(delta)}）`;
}

export function normalizeTitles(titles) {
  if (!Array.isArray(titles)) return [];
  return titles
    .filter((item) => item && typeof item === "object")
    .map((item) => {
      const code = item.code || item.title_code || "";
      const countRaw = Number(item.count);
      const deltaRaw = Number(item.delta);
      return {
        code: String(code),
        name: String(item.name || item.title_name || code || "未知称号"),
        count: Number.isFinite(countRaw) ? countRaw : 0,
        delta: Number.isFinite(deltaRaw) ? deltaRaw : 0,
      };
    });
}

export function honorLabel(honor) {
  if (!honor) return "";
  if (typeof honor === "string") return honor.trim();
  if (typeof honor === "object") {
    return String(honor.name || honor.label || honor.title || honor.code || "").trim();
  }
  return String(honor).trim();
}

export function normalizeHonors(honors) {
  if (!Array.isArray(honors)) return [];
  return honors.map(honorLabel).filter(Boolean);
}

export function isProvisionalStandings(data) {
  return Boolean(data && (data.status === "provisional" || data.has_provisional));
}

export function standingsStatusInfo(data) {
  if (isProvisionalStandings(data)) {
    const periodNo = data ? data.provisional_period_no : null;
    const pnoText = periodNo !== null && periodNo !== undefined ? `第 ${periodNo} 期` : "当前期";
    const countRaw = Number(data ? data.provisional_events_count : 0);
    const count = Number.isFinite(countRaw) ? countRaw : 0;
    const matchIds = data && Array.isArray(data.provisional_match_ids) ? data.provisional_match_ids : [];
    return {
      kind: "provisional",
      label: "暂定榜",
      className: "badge badge-warn",
      notice: `暂定榜：含${pnoText}尚未结算的临时增量（${matchIds.length} 场对局 / ${count} 条事件），未写入正式流水；正式结算后自动转为正式榜。`,
    };
  }
  return {
    kind: "official",
    label: "正式榜",
    className: "badge badge-mine",
    notice: "正式榜：仅统计已结算期次的正式积分流水。",
  };
}

export function standingsMetaLines(data) {
  if (!data || typeof data !== "object") return [];
  const lines = [];
  const season = data.season || null;
  if (season) {
    lines.push(`赛季：${season.name || "S1"} · 已结算 ${Number(data.settled_periods || 0)} 期`);
  }
  if (data.period && data.period.period_no !== null && data.period.period_no !== undefined) {
    lines.push(`当前筛选期次：第 ${data.period.period_no} 期（${periodStatusLabel(data.period.status)}）`);
  }
  const updated = formatDateTime(data.generated_at);
  if (updated) lines.push(`数据生成时间：${updated}`);
  return lines;
}

export function standingsEmptyInfo(data) {
  const season = data && data.season ? data.season : null;
  if (!data || !season) {
    return {
      empty: true,
      title: "排行榜尚未开放",
      text: "赛季尚未初始化；开赛并完成选人或结算后，总榜与各 track 明细会显示在这里。",
    };
  }
  const rows = Array.isArray(data.rows) ? data.rows : [];
  if (rows.length) return { empty: false, title: "", text: "" };
  const periodValue = normalizePeriod(data.period_filter !== undefined ? data.period_filter : data.scope);
  const track = normalizeTrack(data.track);
  const signupCount = Math.max(0, Number(data.signup_count || 0));
  const signupNote =
    Number(data.settled_periods || 0) === 0 &&
    !isProvisionalStandings(data) &&
    signupCount > 0
      ? `已报名 ${signupCount} 人${season.status === "signup" ? "（当前仍在报名阶段）" : ""}；报名人数与榜单人数不同，榜单将在分数公示后开放，不是数据丢了。`
      : "";
  if (track) {
    return {
      empty: true,
      title: `暂无${trackLabel(track)}上榜选手`,
      text: `${periodFilterLabel(periodValue)} · ${trackLabel(track)}暂无上榜选手；可切回总分查看。${signupNote}`,
    };
  }
  if (periodValue !== "all") {
    return {
      empty: true,
      title: "该期暂无上榜数据",
      text: `${periodFilterLabel(periodValue)} 尚无已入账积分或临时增量；可查看全部期次（赛季累计）。${signupNote}`,
    };
  }
  if (Number(data.settled_periods || 0) === 0 && !isProvisionalStandings(data)) {
    if (signupCount > 0) {
      const stageNote = season.status === "signup" ? "（当前仍在报名阶段）" : "";
      return {
        empty: true,
        title: "暂无已结算数据",
        text: `已报名 ${signupCount} 人${stageNote}。报名人数与榜单人数不同，榜单将在分数公示后开放；首期完成选人、录赛果并结算后，上榜选手才会出现在这里，不是数据丢了。`,
      };
    }
    return {
      empty: true,
      title: "暂无已结算数据",
      text: "本赛季尚无已结算期次；完成首期结算或录入当前期赛果后会自动生成总榜。",
    };
  }
  return {
    empty: true,
    title: "暂无上榜选手",
    text: "当前筛选条件下还没有上榜选手；完成选人/出勤或结算后自动上榜。",
  };
}

export function standingsTrackNote(track) {
  const t = normalizeTrack(track);
  if (!t) {
    return "总分 = 话事人分 + 宝可梦分；同分并列同名次，后续名次顺延。";
  }
  return `当前按「${trackLabel(t)}」分排序；右列为该列排名分，展开可见两项分与全部称号。`;
}

const HONOR_HIGHLIGHT_ORDER = [
  "leader_goose",
  "period_mvp",
  "captain_king",
  "strongest_pokemon",
  "defending_champion",
  "avenger",
];

function honorHighlightName(item) {
  if (!item) return "";
  if (typeof item === "string") return item.trim();
  if (typeof item === "object") {
    return String(item.name || item.label || item.code || "").trim();
  }
  return String(item).trim();
}

/**
 * 行首亮点（1–2 个）：优先流动荣誉，其次按称号贡献挑选；只做展示，不改名次/分数语义。
 * 返回字符串数组，供榜单与首页总榜复用。
 */
export function rowHighlights(row, limit = 2) {
  if (!row || typeof row !== "object" || limit <= 0) return [];
  const honorsRaw = Array.isArray(row.honors) ? row.honors : [];
  const rankedHonors = honorsRaw
    .map((item) => ({
      code: typeof item === "object" && item ? String(item.code || "") : "",
      name: honorHighlightName(item),
    }))
    .filter((item) => item.name)
    .sort((a, b) => {
      const ai = HONOR_HIGHLIGHT_ORDER.indexOf(a.code);
      const bi = HONOR_HIGHLIGHT_ORDER.indexOf(b.code);
      return (ai === -1 ? 999 : ai) - (bi === -1 ? 999 : bi);
    });
  const out = [];
  for (const honor of rankedHonors) {
    if (out.length >= limit) break;
    if (!out.includes(honor.name)) out.push(honor.name);
  }
  if (out.length >= limit) return out;
  const titles = normalizeTitles(row.titles)
    .filter((item) => item.count > 0)
    .map((item, index) => ({ ...item, index }))
    .sort((a, b) => {
      const az = a.delta === 0 ? 1 : 0;
      const bz = b.delta === 0 ? 1 : 0;
      if (az !== bz) return az - bz;
      const ad = Math.abs(a.delta);
      const bd = Math.abs(b.delta);
      if (bd !== ad) return bd - ad;
      if (b.count !== a.count) return b.count - a.count;
      return a.index - b.index;
    });
  for (const title of titles) {
    if (out.length >= limit) break;
    out.push(`${title.name} ×${title.count}`);
  }
  return out;
}

export function rowRankScore(row) {
  if (!row || typeof row !== "object") return 0;
  const score = Number(row.rank_score);
  if (Number.isFinite(score)) return score;
  const total = Number(row.total);
  return Number.isFinite(total) ? total : 0;
}

export function normalizePlayerId(player) {
  if (!player || player.player_id === null || player.player_id === undefined) return null;
  const id = Number(player.player_id);
  return Number.isFinite(id) ? id : null;
}

export function isMyRow(row, myId) {
  if (myId === null || myId === undefined || !row) return false;
  if (row.player_id === null || row.player_id === undefined) return false;
  return Number(row.player_id) === Number(myId);
}

/** 状态指纹：忽略每次请求都会变的 generated_at。 */
export function standingsFingerprint(data) {
  if (!data || typeof data !== "object") return "";
  const { generated_at: _ignored, ...rest } = data;
  return JSON.stringify(rest);
}

export function isStandingsTerminal(data) {
  const status = data && data.season ? data.season.status : null;
  return status === "finished" || status === "ended_early";
}
