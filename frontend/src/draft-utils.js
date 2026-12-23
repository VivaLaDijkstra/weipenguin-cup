// 选人页 `/draft` 纯函数：状态/手次文案、服务端时钟偏移与倒计时（含宽限/超时）、
// 关系提示中文映射、队伍与候选池排序、轮询间隔、错误处理建议、状态指纹。
// 不依赖 DOM，可在 node --test 中直接导入。

// 荣誉标识 helper 与 /period 共用同一实现，保证两页标识口径一致。
export {
  buildHonorMap,
  honorBadgeText,
  honorMapFingerprint,
  honorNamesFor,
} from "./period-utils.js";

export const DRAFT_TOTAL_PICKS = 16;
export const DRAFT_TURN_MS = 60_000;
export const DRAFT_GRACE_DEFAULT_MS = 1500;

export const DRAFT_STATUS_LABELS = {
  idle: "选人尚未开始",
  running: "选人中",
  done: "选人完成",
};

export function draftStatusLabel(status) {
  if (!status) return "未知状态";
  return DRAFT_STATUS_LABELS[status] || String(status);
}

export const SELECTION_MODE_LABELS = {
  manual: "手动",
  auto_timeout: "超时自动",
};

export function selectionModeLabel(mode) {
  if (!mode) return "";
  return SELECTION_MODE_LABELS[mode] || String(mode);
}

/**
 * FR-5.4 / FR-8.6 选人称号提示 code → 中文标签与说明。
 * labels 按需求文案固定（− 为 U+2212 减号）。
 */
export const PICK_HINTS = Object.freeze({
  nuofu: { label: "懦夫 −3", desc: "选了宿敌" },
  mianzi: { label: "都给我个面子 −3", desc: "凑成宿敌对" },
  tuojiadaikou: { label: "拖家带口 +1", desc: "选了自己的战友" },
  baobanhunyin: { label: "包办婚姻 +3", desc: "凑成羁绊对" },
  dajiehe: { label: "世纪特么大和解 0", desc: "池里最后一张且是宿敌" },
});

export function hintInfo(code) {
  if (!code) return { label: "", desc: "" };
  const hit = PICK_HINTS[code];
  return hit ? { label: hit.label, desc: hit.desc } : { label: String(code), desc: "" };
}

export function hintLabels(codes) {
  const list = Array.isArray(codes) ? codes : [];
  return list.map((code) => hintInfo(code).label).filter(Boolean);
}

export function formatTurnProgress(data) {
  if (!data || typeof data !== "object") return "";
  if (data.status === "done") return `${DRAFT_TOTAL_PICKS}/${DRAFT_TOTAL_PICKS} 手已完成`;
  if (!data.pick_no) return "";
  const total = data.pick_order && data.pick_order.length ? data.pick_order.length : DRAFT_TOTAL_PICKS;
  const roundPart =
    data.round_no !== null && data.round_no !== undefined ? ` · 第 ${data.round_no} 轮` : "";
  return `第 ${data.pick_no}/${total} 手${roundPart}`;
}

function toFiniteOrNull(value) {
  if (value === null || value === undefined || value === "") return null;
  const num = Number(value);
  return Number.isFinite(num) ? num : null;
}

/** offset = server_now_ms - Date.now()（本地时钟偏差，单位 ms）。 */
export function serverOffset(serverNowMs, localNowMs = Date.now()) {
  const server = toFiniteOrNull(serverNowMs);
  const local = toFiniteOrNull(localNowMs);
  if (server === null || local === null) return 0;
  return server - local;
}

/**
 * 倒计时状态（只用服务端校准后的时间）。
 * - normal：开局 60 秒倒数（绿色），剩余秒数 = ceil(到 60s 的剩余)
 * - grace：60s 到 turn_void_at_ms 之间为宽限段，仍可点选
 * - expired：到达/超过 turn_void_at_ms，显示「超时，等待让位…」
 * - none：无有效轮次时间戳
 */
export function countdownState({
  nowLocalMs = Date.now(),
  offsetMs = 0,
  turnStartedAtMs,
  turnVoidAtMs,
  graceMs = 0,
  turnMs = DRAFT_TURN_MS,
} = {}) {
  const started = toFiniteOrNull(turnStartedAtMs);
  const voidAt = toFiniteOrNull(turnVoidAtMs);
  const offset = Number(offsetMs) || 0;
  const grace = Math.max(0, Number(graceMs) || 0);
  const serverNowMs = Number(nowLocalMs) + offset;
  if (started === null || voidAt === null) {
    return {
      phase: "none",
      text: "",
      seconds: 0,
      serverNowMs,
      voidInMs: 0,
      remainingMs: 0,
      graceMs: grace,
    };
  }
  const voidInMs = voidAt - serverNowMs;
  if (serverNowMs > voidAt) {
    return {
      phase: "expired",
      text: "超时，等待让位…",
      seconds: 0,
      serverNowMs,
      voidInMs,
      remainingMs: 0,
      graceMs: grace,
    };
  }
  if (serverNowMs === voidAt) {
    // FR-5.6: now_ms == turn_void_at_ms 仍算按时；严格 > 才触发超时。
    return {
      phase: "deadline",
      text: "截止时刻 · 仍可点选",
      seconds: 0,
      serverNowMs,
      voidInMs: 0,
      remainingMs: 0,
      graceMs: grace,
    };
  }
  const normalEnd = started + turnMs;
  if (serverNowMs >= normalEnd && voidAt > normalEnd) {
    const seconds = Math.max(1, Math.ceil((voidAt - serverNowMs) / 1000));
    return {
      phase: "grace",
      text: "宽限中 · 仍可点选",
      seconds,
      serverNowMs,
      voidInMs,
      remainingMs: 0,
      graceMs: grace,
    };
  }
  const deadline = Math.min(normalEnd, voidAt);
  const remainingRaw = Math.max(0, deadline - serverNowMs);
  const remainingMs = Math.min(remainingRaw, turnMs);
  const seconds = Math.max(0, Math.ceil(remainingMs / 1000));
  return {
    phase: "normal",
    text: seconds > 0 ? `剩余 ${seconds} 秒` : "剩余 0 秒",
    seconds,
    serverNowMs,
    voidInMs,
    remainingMs,
    graceMs: grace,
  };
}

/**
 * 轮询间隔：当前话事人（can_pick 或 viewer 是 current_captain_id）1 秒，
 * 其他 2 秒；done 停止（0）；idle 且本期已结算也停止。
 */
export function draftPollIntervalMs(data, myId = null) {
  if (!data || typeof data !== "object") return 2000;
  if (data.status === "done") return 0;
  if (data.status === "idle") {
    if (data.period_status === "settled") return 0;
    return 2000;
  }
  if (data.status === "running") {
    const currentId =
      data.current_captain_id === null || data.current_captain_id === undefined
        ? null
        : Number(data.current_captain_id);
    const mine =
      myId !== null &&
      myId !== undefined &&
      currentId !== null &&
      Number(myId) === currentId;
    if (data.can_pick || mine) return 1000;
    return 2000;
  }
  return 2000;
}

/** 状态指纹：忽略服务端时钟与写响应附加字段，仅状态变化时重绘主体。 */
export function draftFingerprint(data) {
  if (!data || typeof data !== "object") return "";
  const {
    server_now_ms: _ignoredNow,
    ok: _ignoredOk,
    action: _ignoredAction,
    changed: _ignoredChanged,
    ...rest
  } = data;
  return JSON.stringify(rest);
}

export function sortTeams(teams) {
  const list = Array.isArray(teams) ? [...teams] : [];
  return list.sort((a, b) => Number((a && a.seed_no) || 0) - Number((b && b.seed_no) || 0));
}

export function sortPicks(picks) {
  const list = Array.isArray(picks) ? [...picks] : [];
  return list.sort((a, b) => Number((a && a.pick_no) || 0) - Number((b && b.pick_no) || 0));
}

/** 候选池按快照 slot_no 升序（同 slot 再按 player_id），卡片位置稳定不跳动。 */
export function sortPool(pool) {
  const list = Array.isArray(pool) ? [...pool] : [];
  return list.sort((a, b) => {
    const sa = Number((a && a.slot_no) || 999);
    const sb = Number((b && b.slot_no) || 999);
    if (sa !== sb) return sa - sb;
    return Number((a && a.player_id) || 0) - Number((b && b.player_id) || 0);
  });
}

export function teamDisplayName(team) {
  if (!team) return "未知队伍";
  return `${team.seed_no} 号种子队`;
}

export function captainNickname(teamOrCaptain) {
  if (!teamOrCaptain) return "";
  const captain = teamOrCaptain.captain || teamOrCaptain;
  if (captain && captain.nickname) return String(captain.nickname);
  if (captain && captain.player_id !== undefined && captain.player_id !== null) {
    return `玩家 #${captain.player_id}`;
  }
  if (teamOrCaptain.captain_id !== undefined && teamOrCaptain.captain_id !== null) {
    return `玩家 #${teamOrCaptain.captain_id}`;
  }
  return "";
}

/** 当前轮次所属队伍（按 current_captain_id 匹配 teams）。 */
export function currentTeam(data) {
  if (!data || data.status !== "running") return null;
  const currentId = data.current_captain_id;
  if (currentId === null || currentId === undefined) return null;
  const teams = Array.isArray(data.teams) ? data.teams : [];
  return (
    teams.find((team) => Number(team.captain_id) === Number(currentId)) || null
  );
}

export function currentCaptainName(data) {
  const team = currentTeam(data);
  if (team) {
    const name = captainNickname(team);
    if (name) return name;
  }
  if (
    data &&
    data.current_captain_id !== null &&
    data.current_captain_id !== undefined
  ) {
    return `玩家 #${data.current_captain_id}`;
  }
  return "";
}

/** 已选走卡片的归属文案：已被 2 号种子队（昵称）· 第 5 手选走；未选走返回 ""。 */
export function pickedByLabel(entry, teams) {
  if (!entry || !entry.picked) return "";
  const list = sortTeams(teams);
  let team = null;
  if (entry.picked_by_seed !== null && entry.picked_by_seed !== undefined) {
    team = list.find((t) => Number(t.seed_no) === Number(entry.picked_by_seed)) || null;
  }
  if (!team && entry.picked_by !== null && entry.picked_by !== undefined) {
    team = list.find((t) => Number(t.captain_id) === Number(entry.picked_by)) || null;
  }
  const seed = team ? team.seed_no : entry.picked_by_seed;
  const name = team ? captainNickname(team) : "";
  const owner = seed !== null && seed !== undefined ? `${seed} 号种子队` : "其他队伍";
  const ownerText = name ? `${owner}（${name}）` : owner;
  const pickNo =
    entry.picked_at_pick_no !== null && entry.picked_at_pick_no !== undefined
      ? `第 ${entry.picked_at_pick_no} 手`
      : "";
  return `已被 ${ownerText}${pickNo ? ` · ${pickNo}选走` : "选走"}`;
}

/**
 * 选人失败后的提示与是否立即重新 GET：
 * - 409（stale_version/voided/state_conflict）：刷新并提示「状态已刷新，请重新选择」
 * - 429：防连点提示
 * - 403：提示非当前轮次
 */
export function pickErrorInfo(err) {
  const status = Number(err && err.status) || 0;
  const code = err && err.code ? String(err.code) : "";
  const raw = err && err.message ? String(err.message) : "操作失败，请稍后重试";
  if (status === 429 || code === "rate_limited") {
    return { message: "操作过于频繁，请稍后再试（请勿连点）", refresh: false };
  }
  if (status === 403) {
    return {
      message: raw.includes("轮次") ? raw : `${raw}（当前不是你的选人轮次）`,
      refresh: false,
    };
  }
  const refreshCodes = new Set(["stale_version", "voided", "state_conflict"]);
  if (refreshCodes.has(code) || status === 409) {
    return { message: `${raw}；状态已刷新，请重新选择`, refresh: true };
  }
  return { message: raw, refresh: false };
}
