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

/** D2：「连选 1/2」/「连选 2/2」；当前手与前后手同队时显示连选进度。 */
export function consecutiveTurnLabel(data) {
  if (!data || typeof data !== "object") return "";
  const order = Array.isArray(data.pick_order) ? data.pick_order.map(Number) : [];
  const pickNo = Number(data.pick_no);
  if (!Number.isFinite(pickNo) || pickNo < 1 || pickNo > order.length) return "";
  const seed = order[pickNo - 1];
  if (!Number.isFinite(seed)) return "";
  let start = pickNo;
  while (start > 1 && order[start - 2] === seed) start -= 1;
  let end = pickNo;
  while (end < order.length && order[end] === seed) end += 1;
  const total = end - start + 1;
  if (total <= 1) return "";
  return `连选 ${pickNo - start + 1}/${total}`;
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
      text: "截止时刻 · 仍可确认",
      seconds: 0,
      serverNowMs,
      voidInMs: 0,
      remainingMs: 0,
      graceMs: grace,
      graceRemainingMs: 0,
    };
  }
  const normalEnd = started + turnMs;
  if (serverNowMs >= normalEnd && voidAt > normalEnd) {
    const seconds = Math.max(1, Math.ceil((voidAt - serverNowMs) / 1000));
    return {
      phase: "grace",
      text: "宽限 · 仍可确认",
      seconds,
      serverNowMs,
      voidInMs,
      remainingMs: 0,
      graceMs: grace,
      graceRemainingMs: Math.max(0, voidAt - serverNowMs),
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
  const name = captainNickname(team);
  if (name) return `${name}队`;
  return `${team.seed_no ?? "—"} 号队`;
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
  const owner =
    name
      ? `${name}队`
      : seed !== null && seed !== undefined
        ? `${seed} 号队`
        : "其他队伍";
  const ownerText = owner;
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


// ---------------------------------------------------------------------------
// D1-D8: table sort, snake slots, confirm lock, countdown presentation, viewer state
// ---------------------------------------------------------------------------

/** 待选名单按 MMR 排序（同分按 slot_no 再 player_id）；默认降序。 */
export function sortPoolByMmr(pool, order = "desc") {
  const list = Array.isArray(pool) ? [...pool] : [];
  const dir = order === "asc" ? 1 : -1;
  return list.sort((a, b) => {
    const ma = Number(a && a.mmr);
    const mb = Number(b && b.mmr);
    const na = Number.isFinite(ma) ? ma : -Infinity;
    const nb = Number.isFinite(mb) ? mb : -Infinity;
    if (na !== nb) return (na - nb) * dir;
    const sa = Number((a && a.slot_no) || 999);
    const sb = Number((b && b.slot_no) || 999);
    if (sa !== sb) return sa - sb;
    return Number((a && a.player_id) || 0) - Number((b && b.player_id) || 0);
  });
}

export function sortPoolForDraft(pool, { sortKey = "slot", sortDir = "asc" } = {}) {
  if (sortKey === "mmr") return sortPoolByMmr(pool, sortDir);
  return sortPool(pool);
}

/** 纯函数：轮次时间对应的展示文案（严格 > 截止才超时）。 */
export function countdownView(cd) {
  if (!cd || cd.phase === "none") {
    return {
      phase: "none",
      phaseClass: "",
      stickyText: "--:--",
      statusText: "",
      confirmText: "",
      canConfirm: false,
    };
  }
  if (cd.phase === "expired") {
    return {
      phase: "expired",
      phaseClass: "countdown-expired",
      stickyText: "超时",
      statusText: "超时，等待让位…",
      confirmText: "已超时，不能确认",
      canConfirm: false,
    };
  }
  if (cd.phase === "deadline") {
    return {
      phase: "deadline",
      phaseClass: "countdown-grace",
      stickyText: "00:00",
      statusText: "截止时刻 · 仍可确认",
      confirmText: "宽限剩余 0.0s · 仍可确认",
      canConfirm: true,
    };
  }
  if (cd.phase === "grace") {
    const remainMs =
      cd.graceRemainingMs !== undefined && cd.graceRemainingMs !== null
        ? Math.max(0, Number(cd.graceRemainingMs) || 0)
        : Math.max(0, Number(cd.voidInMs) || 0);
    const sec = (remainMs / 1000).toFixed(1);
    return {
      phase: "grace",
      phaseClass: "countdown-grace",
      stickyText: `${sec}s`,
      statusText: "宽限 · 仍可确认",
      confirmText: `宽限剩余 ${sec}s · 仍可确认`,
      canConfirm: true,
    };
  }
  const sec = Math.max(0, Number(cd.seconds) || 0);
  const mm = String(Math.floor(sec / 60)).padStart(2, "0");
  const ss = String(sec % 60).padStart(2, "0");
  return {
    phase: "normal",
    phaseClass: "countdown-normal",
    stickyText: `${mm}:${ss}`,
    statusText: `剩余 ${sec} 秒`,
    confirmText: `本手剩余 ${sec} 秒`,
    canConfirm: true,
  };
}

/**
 * 四队 × 四格蛇形板：遍历 pick_order，某 seed 第 n 次出现填入该队第 n 格。
 * 每格带 pick_no / round_no / pick / 当前手 / 我队 / 连续手标记。
 */
export function buildDraftSlots(data, myTeamSeed = null) {
  const teams = sortTeams(data && data.teams ? data.teams : []);
  const order = Array.isArray(data && data.pick_order)
    ? data.pick_order.map((x) => Number(x)).filter((x) => Number.isFinite(x))
    : [];
  const pickNoNow =
    data && data.status === "running" && data.pick_no !== null && data.pick_no !== undefined
      ? Number(data.pick_no)
      : null;
  const mySeed =
    myTeamSeed !== null && myTeamSeed !== undefined
      ? Number(myTeamSeed)
      : data && data.my_team_seed !== null && data.my_team_seed !== undefined
        ? Number(data.my_team_seed)
        : null;
  const occurrences = new Map();
  const bySeed = new Map();
  for (let i = 0; i < order.length; i += 1) {
    const seed = order[i];
    const pickNo = i + 1;
    const roundNo = Math.ceil(pickNo / 4);
    const occ = (occurrences.get(seed) || 0) + 1;
    occurrences.set(seed, occ);
    const team = teams.find((t) => Number(t.seed_no) === seed) || null;
    const pick =
      team && Array.isArray(team.picks)
        ? team.picks.find((p) => Number(p.pick_no) === pickNo) || null
        : null;
    const prevSame = i > 0 && order[i - 1] === seed;
    const nextSame = i + 1 < order.length && order[i + 1] === seed;
    const cell = {
      slot_no: occ,
      pick_no: pickNo,
      round_no: roundNo,
      seed_no: seed,
      pick: pick || null,
      filled: Boolean(pick),
      is_current: pickNoNow !== null && pickNo === pickNoNow,
      is_mine: mySeed !== null && Number(seed) === mySeed,
      consecutive_prev: prevSame,
      consecutive_next: nextSame,
    };
    if (!bySeed.has(seed)) bySeed.set(seed, []);
    bySeed.get(seed).push(cell);
  }
  const rows = teams.map((team) => {
    const seed = Number(team.seed_no);
    const cells = bySeed.get(seed) || [];
    for (let i = cells.length; i < 4; i += 1) {
      cells.push({
        slot_no: i + 1,
        pick_no: null,
        round_no: i + 1,
        seed_no: seed,
        pick: null,
        filled: false,
        is_current: false,
        is_mine: mySeed !== null && seed === mySeed,
        consecutive_prev: false,
        consecutive_next: false,
      });
    }
    return {
      team,
      seed_no: seed,
      captain_id: Number(team.captain_id),
      name: teamDisplayName(team),
      is_mine: mySeed !== null && seed === mySeed,
      cells,
    };
  });
  const rounds = [1, 2, 3, 4].map((roundNo) => {
    const slice = order.slice((roundNo - 1) * 4, roundNo * 4);
    let direction = "";
    if (slice.length >= 2) {
      if (slice[0] < slice[slice.length - 1]) direction = "↓";
      else if (slice[0] > slice[slice.length - 1]) direction = "↑";
    }
    return { round_no: roundNo, direction };
  });
  return { rows, rounds, total: order.length || 16 };
}

/** 打开确认面板时锁定的字段（服务端仍按 {pick_no, person_id, version} 校验）。 */
export function buildPickLock(data, entry) {
  if (!data || !entry) return null;
  const pid = Number(entry.player_id);
  if (!Number.isFinite(pid)) return null;
  return {
    period_id: data.period_id !== undefined ? data.period_id : null,
    pick_no: data.pick_no !== undefined ? data.pick_no : null,
    version: data.version !== undefined ? data.version : null,
    player_id: pid,
    current_captain_id:
      data.current_captain_id !== undefined ? data.current_captain_id : null,
  };
}

export function samePickLock(a, b) {
  if (!a || !b) return false;
  return (
    String(a.period_id) === String(b.period_id) &&
    String(a.pick_no) === String(b.pick_no) &&
    String(a.version) === String(b.version) &&
    String(a.player_id) === String(b.player_id) &&
    String(a.current_captain_id) === String(b.current_captain_id)
  );
}

export function validatePickLock(lock, data, { expired = false } = {}) {
  if (!lock || !data) return { valid: false, reason: "stale" };
  if (expired) return { valid: false, reason: "expired" };
  if (data.status !== "running" || !data.can_pick) {
    return { valid: false, reason: "not_allowed" };
  }
  if (
    String(lock.period_id) !== String(data.period_id) ||
    String(lock.pick_no) !== String(data.pick_no) ||
    String(lock.version) !== String(data.version) ||
    String(lock.current_captain_id) !== String(data.current_captain_id)
  ) {
    return { valid: false, reason: "stale" };
  }
  const pool = Array.isArray(data.pool) ? data.pool : [];
  const entry = pool.find((p) => Number(p.player_id) === Number(lock.player_id));
  if (!entry || entry.picked) return { valid: false, reason: "unavailable" };
  return { valid: true, reason: "" };
}

export function buildPickPayload(lock) {
  if (!lock) return null;
  return {
    pick_no: lock.pick_no,
    player_id: lock.player_id,
    version: lock.version,
  };
}

/** 当前登录者在选人页的个人视角（队长 / 已被选 / 待选 / 未上车 / 游客）。 */
export function myDraftViewerStatus(data, myId) {
  if (!data) return null;
  if (myId === null || myId === undefined) {
    return { state: "guest", headline: "围观选人", detail: "" };
  }
  const mid = Number(myId);
  const teams = sortTeams(data.teams || []);
  for (const team of teams) {
    const capId = Number(team.captain_id ?? (team.captain && team.captain.player_id));
    if (capId === mid) {
      return {
        state: "captain",
        team,
        seed_no: team.seed_no,
        headline: `你的队伍：${teamDisplayName(team)}`,
        detail: "",
      };
    }
  }
  for (const team of teams) {
    const pick = (team.picks || []).find((p) => Number(p.player_id) === mid);
    if (pick) {
      return {
        state: "picked",
        team,
        pick,
        seed_no: team.seed_no,
        headline: `${teamDisplayName(team)}在第 ${pick.pick_no} 手选了你`,
        detail:
          pick.selection_mode === "auto_timeout"
            ? "超时自动归队"
            : `第 ${pick.pick_no} 手 · ${teamDisplayName(team)}`,
      };
    }
  }
  const pool = Array.isArray(data.pool) ? data.pool : [];
  const mine = pool.find((p) => Number(p.player_id) === mid);
  if (mine) {
    if (mine.picked) {
      return {
        state: "picked",
        team: null,
        pick: null,
        headline: "已被选走",
        detail: "",
      };
    }
    return {
      state: "waiting",
      headline: data.status === "running" ? "等待被选" : "本期未入选",
      detail: data.status === "running" ? "你还在待选名单中" : "",
    };
  }
  return {
    state: "not_in_pool",
    headline: "你这期没上车",
    detail: data.status === "running" ? "可只读围观选人" : "",
  };
}

/** 上一手（最大已完成 pick_no）摘要；无抓手时返回 null。 */
export function previousPickInfo(data) {
  if (!data) return null;
  const teams = sortTeams(data.teams || []);
  const picks = [];
  for (const team of teams) {
    for (const pick of team.picks || []) {
      if (!pick || pick.pick_no === null || pick.pick_no === undefined) continue;
      picks.push({
        ...pick,
        team_seed: team.seed_no,
        team_name: teamDisplayName(team),
        captain_name: captainNickname(team),
      });
    }
  }
  if (!picks.length) return null;
  picks.sort((a, b) => Number(a.pick_no) - Number(b.pick_no));
  return picks[picks.length - 1];
}
