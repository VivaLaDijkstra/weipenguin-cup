// 本期名单页 `/period` 纯函数：状态/动作文案、按钮可用性与条件提示、名单排序、
// 状态指纹与写操作反馈。不依赖 DOM，可在 node --test 中直接导入。

export const PERIOD_STATUS_LABELS = {
  idle: "未发车",
  boarding: "已发车",
  drafting: "选人中",
  drafted: "选人完成",
  settled: "已结算",
};

export function periodStatusLabel(status) {
  if (!status) return "未知状态";
  return PERIOD_STATUS_LABELS[status] || String(status);
}

/**
 * 三个可执行动作及其默认门槛（实际展示以后端 actions[key].required 为准）。
 * key 与后端 period_actions/actions payload 一致。
 */
export const ACTION_DEFS = Object.freeze([
  { key: "depart", label: "发车", required: 4 },
  { key: "clear", label: "清车", required: 2 },
  { key: "start_draft", label: "锁定名单并开始选人", required: 4 },
]);

export const ACTION_LABELS = Object.freeze(
  Object.fromEntries(ACTION_DEFS.map((def) => [def.key, def.label])),
);

export const ACTION_DEFAULT_REQUIRED = Object.freeze(
  Object.fromEntries(ACTION_DEFS.map((def) => [def.key, def.required])),
);

export const ACTION_ENDPOINTS = Object.freeze({
  board: "/api/period/board",
  leave: "/api/period/leave",
  jump: "/api/period/jump",
  depart: "/api/period/depart",
  undepart: "/api/period/undepart",
  clear: "/api/period/clear",
  start_draft: "/api/period/start-draft",
  "start-draft": "/api/period/start-draft",
});

export function periodActionEndpoint(action) {
  return ACTION_ENDPOINTS[action] || "";
}

export const PERIOD_ACTION_MESSAGES = Object.freeze({
  board: "已上车",
  leave: "已下车",
  jump: "已跳车",
  depart: "已记录发车",
  undepart: "已撤回",
  clear: "已清车",
  start_draft: "已锁定名单并开始选人",
  "start-draft": "已锁定名单并开始选人",
});

const COUNTED_ACTIONS = new Set(["depart", "clear", "start_draft"]);

/**
 * 写操作成功提示；changed=false 也给出无害提示（幂等重复点击）。
 * 传入最新 state 时，清车/锁定名单未达阈值会显示「已记录 xx（1/4）...」。
 */
export function actionResultMessage(action, changed = true, state = null) {
  if (changed === false) return "已记录（状态未变化）";
  const key = action === "start-draft" ? "start_draft" : action;
  const base = PERIOD_ACTION_MESSAGES[key] || PERIOD_ACTION_MESSAGES[action] || "操作成功";
  const status = state && (state.status || (state.period && state.period.status));
  if (key === "jump") {
    return "已跳车，空位已按顺序补位（在任话事人已自动重算）";
  }
  if (key === "undepart") {
    if (status === "boarding") return "已撤回顶班意愿，原车位保留";
    return "已撤回发车";
  }
  if (key === "depart") {
    if (!state) return "已记录发车";
    const info = (state.period && state.period.actions && state.period.actions.depart) || {};
    const count = Number.isFinite(Number(info.count)) ? Number(info.count) : 0;
    const required = Number.isFinite(Number(info.required)) ? Number(info.required) : 0;
    if (status === "boarding") {
      return "已记录发车，系统已重算在任 4 席";
    }
    if (required > 0 && count < required) {
      return `已记录发车（${count}/${required}），等待其他话事人`;
    }
    return "4/4 齐，已发车";
  }
  if (state && COUNTED_ACTIONS.has(key)) {
    const periodActions = (state.period && state.period.actions) || {};
    const info = periodActions[key] || {};
    const count = Number.isFinite(Number(info.count)) ? Number(info.count) : 0;
    const required = Number.isFinite(Number(info.required)) ? Number(info.required) : 0;
    const completedNow =
      (key === "clear" && status === "idle") ||
      (key === "start_draft" && status === "drafting") ||
      info.completed === true;
    if (completedNow) return base;
    if (required > 0) {
      return `已记录${actionLabel(key)}（${count}/${required}），等待其他话事人`;
    }
  }
  return base;
}

function toPositiveInt(value, fallback) {
  const num = Number(value);
  return Number.isFinite(num) && num > 0 ? Math.floor(num) : fallback;
}

function toNonNegInt(value, fallback = 0) {
  const num = Number(value);
  return Number.isFinite(num) && num >= 0 ? Math.floor(num) : fallback;
}

export function actionLabel(key) {
  return ACTION_LABELS[key] || String(key || "");
}

/** e.g. "发车 3/4" / "锁定名单并开始选人 0/4"；required 优先取后端 actions[key].required。 */
export function actionProgressLabel(actionKey, actionState) {
  const label = actionLabel(actionKey);
  const fallbackRequired = ACTION_DEFAULT_REQUIRED[actionKey] || 0;
  const required = toPositiveInt(actionState && actionState.required, fallbackRequired);
  const count = toNonNegInt(actionState && actionState.count, 0);
  return `${label} ${count}/${required}`;
}

function isTerminal(data) {
  const seasonStatus = data && data.season ? data.season.status : null;
  const periodStatus = data && data.period ? data.period.status : null;
  return (
    seasonStatus === "ended_early" ||
    seasonStatus === "finished" ||
    periodStatus === "settled"
  );
}

/** 页面轮询是否可停止：赛季结束或本期已结算后状态不再变化。 */
export function isPeriodTerminal(data) {
  return isTerminal(data);
}

/**
 * 话事人动作按钮是否可点 + 不满足条件时的中文提示。
 * 后端仍会再次校验，409 以服务端为准。
 */
export function actionAvailability(actionKey, data) {
  const period = data && data.period;
  if (!period) return { disabled: true, hint: "当前没有进行中的期次" };
  const status = period.status;
  if (isTerminal(data)) {
    const seasonStatus = data && data.season ? data.season.status : null;
    const hint =
      seasonStatus === "ended_early"
        ? "赛季已提前结束，不可操作"
        : seasonStatus === "finished"
          ? "赛季已结束，不可操作"
          : "本期已结算，不可操作";
    return { disabled: true, hint };
  }
  const my = data && data.my;
  if (!my) return { disabled: true, hint: "登录后由在任话事人操作" };
  if (!my.can_click_actions) {
    if (my.is_seated_captain && (status === "drafting" || status === "drafted")) {
      return { disabled: true, hint: "选人已开始，名单已锁定" };
    }
    return { disabled: true, hint: "仅当前在任话事人可操作" };
  }
  const actions = (period && period.actions) || {};
  const actionState = actions[actionKey] || {};
  if (actionState.completed) return { disabled: true, hint: "已完成" };
  if (data.my_actions && data.my_actions[actionKey]) {
    return { disabled: true, hint: "你已确认本版名单，等待其他话事人" };
  }
  if (actionKey === "clear") {
    if (status !== "boarding") {
      return {
        disabled: true,
        hint: "仅「已发车」可清车（2/4 话事人同意；选人开始后不可清车）",
      };
    }
  } else if (actionKey === "start_draft") {
    if (status !== "boarding") {
      return {
        disabled: true,
        hint: "需在任 4 位话事人在「已发车」阶段同版确认锁定名单",
      };
    }
    const boarding = period.boarding || {};
    const limit = toPositiveInt(boarding.limit, 16);
    const onBoard = toNonNegInt(boarding.on_board_count, 0);
    const seats = Array.isArray(period.captains) ? period.captains.length : 0;
    if (seats < 4 || onBoard < limit) {
      return {
        disabled: true,
        hint: `需在任 4 位话事人和 ${limit} 位宝可梦（当前 ${seats}/4 话事人、${onBoard}/${limit} 宝可梦）`,
      };
    }
  } else if (actionKey === "depart") {
    if (status !== "idle" && status !== "boarding") {
      return { disabled: true, hint: "当前阶段不可发车" };
    }
  }
  if (!actionState.allowed) {
    return { disabled: true, hint: "当前状态不可操作" };
  }
  return { disabled: false, hint: "" };
}

/** 把 actions[key].captains 归一化为渲染友好的结构（含本人勾选状态）。 */
export function normalizeActionClickers(actionState) {
  const list = actionState && Array.isArray(actionState.captains) ? actionState.captains : [];
  return list.map((item) => ({
    playerId: Number(item && item.player_id),
    nickname: (item && item.nickname) || `玩家 #${item && item.player_id}`,
    clicked: Boolean(item && item.clicked),
    seedNo:
      item && item.seed_no !== null && item.seed_no !== undefined
        ? Number(item.seed_no)
        : null,
    kind: (item && item.kind) || null,
    rank: item && item.rank !== null && item.rank !== undefined ? Number(item.rank) : null,
  }));
}

export function clickerLabel(clicker) {
  const name = clicker.nickname || `玩家 #${clicker.playerId}`;
  if (clicker.kind === "substitute") {
    return `${name}（候补${clicker.rank ? `第${clicker.rank}` : ""}）`;
  }
  if (clicker.seedNo !== null && clicker.seedNo !== undefined) {
    return `${name}（${clicker.seedNo} 号）`;
  }
  return name;
}

/**
 * 汇总五个动作的展示数据：计数/门槛（来自后端）、已点击话事人、本人是否已点、
 * 按钮可用性与条件提示、按钮文案。
 */
export function buildActionSummaries(data) {
  const period = data && data.period;
  const actions = (period && period.actions) || {};
  const myActions = (data && data.my_actions) || {};
  return ACTION_DEFS.map((def) => {
    const state = actions[def.key] || {};
    const label = actionLabel(def.key);
    const required = toPositiveInt(state.required, def.required);
    const count = toNonNegInt(state.count, 0);
    const progress = `${label} ${count}/${required}`;
    const completed = Boolean(state.completed);
    const myClicked = Boolean(myActions[def.key]);
    const { disabled, hint } = actionAvailability(def.key, data);
    const buttonLabel =
      myClicked && !completed ? `${progress}（已点）` : progress;
    return {
      key: def.key,
      label,
      count,
      required,
      progress,
      allowed: Boolean(state.allowed),
      completed,
      clickedIds: Array.isArray(state.clicked_player_ids)
        ? state.clicked_player_ids.map(Number)
        : [],
      clickers: normalizeActionClickers(state),
      myClicked,
      disabled,
      hint,
      buttonLabel,
    };
  });
}

/**
 * 话事人/候补的「发车 / 撤回发车 / 撤回顶班意愿 / 跳车」按钮状态。
 * 非话事人/候补返回 null。
 */
export function departControls(data) {
  const my = data && data.my;
  if (!my) return null;
  if (my.role !== "captain" && my.role !== "substitute") return null;
  const status = data && data.period ? data.period.status : null;
  const seasonStatus = data && data.season ? data.season.status : null;
  const present = Boolean(my.present);
  const seated = Boolean(my.seated);
  let action;
  let label;
  let enabled;
  let hint = "";
  if (status === "boarding" && seated) {
    action = "jump";
    label = "跳车";
    enabled = Boolean(my.can_jump);
    if (!enabled) {
      hint =
        seasonStatus === "ended_early" || seasonStatus === "finished"
          ? "赛季已结束，不可操作"
          : status === "settled"
            ? "本期已结算，不可操作"
            : "当前状态不可操作";
    } else {
      hint = "跳车会记录主动放鸽子，并立即按正式优先、候补顺位重算在任 4 席。";
    }
  } else if (present) {
    action = "undepart";
    label = status === "boarding" ? "撤回顶班意愿" : "撤回发车";
    enabled = Boolean(my.can_undepart);
    if (enabled) hint = "";
  } else {
    action = "depart";
    label = "发车";
    enabled = Boolean(my.can_depart);
  }
  if (!enabled) {
    if (seasonStatus === "ended_early" || seasonStatus === "finished") {
      hint = "赛季已结束，不可操作";
    } else if (status === "settled") {
      hint = "本期已结算，不可操作";
    } else if (status === "drafting" || status === "drafted") {
      hint = "选人开始后名单已冻结，不能再跳车或改名单";
    } else if (!hint) {
      hint = "当前状态不可操作";
    }
  }
  return {
    action,
    label,
    withdrawLabel: label,
    enabled,
    canDepart: Boolean(my.can_depart),
    canUndepart: Boolean(my.can_undepart),
    canJump: Boolean(my.can_jump),
    present,
    clicked: Boolean(data && data.my_actions && data.my_actions.depart),
    seated,
    hint,
  };
}

/**
 * 报名者（非正式话事人、非在任话事人）的上车/下车/跳车控制与状态文案。
 * 在任话事人/正式话事人无需上车，返回 null。
 */
export function boardControls(data) {
  const my = data && data.my;
  if (!my) return null;
  if (my.role === "captain" || my.seated) return null;
  const status = data && data.period ? data.period.status : null;
  const seasonStatus = data && data.season ? data.season.status : null;
  const myPid = Number(my.player_id);
  const boarding = (data && data.period && data.period.boarding) || {};
  const onBoard = sortOnBoard(boarding.on_board || []);
  const queue = sortBySeq(boarding.queue || []);
  const boardIdx = onBoard.findIndex((row) => row && Number(row.player_id) === myPid);
  const queueIdx = queue.findIndex((row) => row && Number(row.player_id) === myPid);
  let stateLabel = "";
  if (my.frozen) {
    stateLabel = "顶班中 · 原车位保留";
  } else if (my.on_board) {
    stateLabel =
      boardIdx >= 0
        ? `你在第 ${onBoard[boardIdx].slot_no ?? boardIdx + 1} 位`
        : "在车上";
  } else if (my.queued) {
    stateLabel = queueIdx >= 0 ? `排队第 ${queueIdx + 1} 位` : "排队中";
  }
  const bookingOpen = status === "boarding";
  const canBoard = bookingOpen && Boolean(my.can_board);
  const canLeave = bookingOpen && Boolean(my.can_leave);
  const canJump = bookingOpen && Boolean(my.can_jump);
  const leaveLabel = "下车";
  const jumpLabel = "跳车";
  let hint = "";
  if (!canBoard && !canLeave && !canJump) {
    if (seasonStatus === "ended_early" || seasonStatus === "finished") {
      hint = "赛季已结束";
    } else if (status === "settled") {
      hint = "本期已结算";
    } else if (status === "idle") {
      hint = "尚未发车";
    } else if (status === "drafting" || status === "drafted") {
      hint = "名单已锁定";
    } else if (my.frozen) {
      hint = "顶班中 · 原车位保留，暂不能上下车";
    } else if (my.on_board || my.queued) {
      hint = "当前阶段不可上下车";
    }
  }
  return {
    canBoard,
    canLeave,
    canJump,
    leaveLabel,
    jumpLabel,
    onBoard: Boolean(my.on_board),
    queued: Boolean(my.queued),
    frozen: Boolean(my.frozen),
    seq: my.board_seq !== null && my.board_seq !== undefined ? Number(my.board_seq) : null,
    stateLabel,
    hint,
  };
}

export function captainSourceLabel(source) {
  return source === "acting" ? "顶班" : "正式";
}

/** 我的身份摘要（在任/顶班/正式未在任/候补/宝可梦车上状态）。 */
export function myRoleSummary(data) {
  const my = data && data.my;
  if (!my) return "";
  const period = data && data.period;
  const seats = (period && Array.isArray(period.captains) ? period.captains : []) || [];
  const seat = seats.find((item) => Number(item.player_id) === Number(my.player_id)) || null;
  if (my.seated) {
    const acting =
      my.source === "acting" || (seat && seat.source === "acting") || Boolean(seat && seat.is_acting);
    const seed = my.seed_no ?? (seat ? seat.seed_no : null);
    if (acting) {
      const replaced =
        seat && (seat.replaced_nickname || (seat.replaced_player_id ? `玩家 #${seat.replaced_player_id}` : ""));
      return `顶班话事人${seed ? ` · ${seed} 号种子` : ""}${replaced ? `（顶替 ${replaced}）` : ""}`;
    }
    return `在任话事人${seed ? ` · ${seed} 号种子` : ""}`;
  }
  if (my.role === "captain") {
    return my.present ? "正式话事人 · 已发车（未在任）" : "正式话事人 · 未发车";
  }
  if (my.role === "substitute") {
    return my.present ? "候补话事人 · 已发车（未顶班）" : "候补话事人 · 未发车";
  }
  if (my.frozen) return "宝可梦 · 顶班中 · 原车位保留";
  if (my.on_board) return "宝可梦 · 在车上";
  if (my.queued) return "宝可梦 · 排队中";
  return "宝可梦";
}

/** 赛季终态提示（ended_early / finished）；其他返回 null。 */
export function seasonBanner(season) {
  if (!season) return null;
  if (season.status === "ended_early") {
    return {
      kind: "warning",
      text: `赛季已提前结束${season.ended_reason ? `：${season.ended_reason}` : ""}`,
    };
  }
  if (season.status === "finished") {
    return { kind: "ok", text: "赛季已结束，感谢参与。" };
  }
  return null;
}

export function sortCaptains(captains) {
  const list = Array.isArray(captains) ? [...captains] : [];
  return list.sort((a, b) => {
    const sa = a && a.seed_no !== null && a.seed_no !== undefined ? Number(a.seed_no) : 999;
    const sb = b && b.seed_no !== null && b.seed_no !== undefined ? Number(b.seed_no) : 999;
    return sa - sb;
  });
}

export function sortFormalCaptains(formal) {
  const list = Array.isArray(formal) ? [...formal] : [];
  return list.sort((a, b) => {
    const sa = a && a.base_seed_no !== null && a.base_seed_no !== undefined ? Number(a.base_seed_no) : 999;
    const sb = b && b.base_seed_no !== null && b.base_seed_no !== undefined ? Number(b.base_seed_no) : 999;
    return sa - sb;
  });
}

export function sortSubstitutes(subs) {
  const list = Array.isArray(subs) ? [...subs] : [];
  return list.sort((a, b) => Number((a && a.rank) || 999) - Number((b && b.rank) || 999));
}

/** 车上 16 人按 slot_no 升序（用 payload 的 slot_no，不自行重排）。 */
export function sortOnBoard(rows) {
  const list = Array.isArray(rows) ? [...rows] : [];
  return list.sort((a, b) => Number((a && a.slot_no) || 999) - Number((b && b.slot_no) || 999));
}

/** 排队/冻结车位按 seq 升序。 */
export function sortBySeq(rows) {
  const list = Array.isArray(rows) ? [...rows] : [];
  return list.sort((a, b) => Number((a && a.seq) || 0) - Number((b && b.seq) || 0));
}

/** 20 人快照：话事人（slot 1–4）在前，宝可梦（slot 1–16）在后。 */
export function sortRoster(roster) {
  const list = Array.isArray(roster) ? [...roster] : [];
  return list.sort((a, b) => {
    const ra = a && a.role === "captain" ? 0 : 1;
    const rb = b && b.role === "captain" ? 0 : 1;
    if (ra !== rb) return ra - rb;
    return Number((a && a.slot_no) || 0) - Number((b && b.slot_no) || 0);
  });
}

// ---------------------------------------------------------------------------
// 荣誉标识（/period、/draft 复用；来源 `GET /api/honors?period=all`）
// ---------------------------------------------------------------------------

function normalizePlayerId(value) {
  if (value === null || value === undefined) return null;
  if (typeof value === "string" && value.trim() === "") return null;
  const id = Number(value);
  return Number.isFinite(id) ? id : null;
}

/**
 * 把 `GET /api/honors?period=all` payload 归一化为 player_id -> 荣誉名数组。
 * - 仅接受正式（status === "official"）且非空缺（vacant !== true）的荣誉；
 *   pending / empty / 异常 payload 返回空 Map（页面不显示标识、不报错）。
 * - 按 honors 顺序保留荣誉名，同一玩家同一荣誉去重。
 */
export function buildHonorMap(honorsPayload) {
  const map = new Map();
  if (!honorsPayload || typeof honorsPayload !== "object") return map;
  const status = honorsPayload.status;
  if (status !== undefined && status !== null && status !== "" && status !== "official") {
    return map;
  }
  const honors = Array.isArray(honorsPayload.honors) ? honorsPayload.honors : [];
  for (const honor of honors) {
    if (!honor || typeof honor !== "object" || honor.vacant === true) continue;
    const name = typeof honor.name === "string" ? honor.name.trim() : "";
    if (!name) continue;
    const players = Array.isArray(honor.players) ? honor.players : [];
    for (const player of players) {
      if (!player || typeof player !== "object") continue;
      const id = normalizePlayerId(player.player_id);
      if (id === null) continue;
      const names = map.get(id) || [];
      if (!names.includes(name)) names.push(name);
      map.set(id, names);
    }
  }
  return map;
}

/** 取某玩家的荣誉名数组（按荣誉顺序）；无标识/非法入参返回空数组。 */
export function honorNamesFor(map, playerId) {
  if (!map || typeof map.get !== "function") return [];
  const id = normalizePlayerId(playerId);
  if (id === null) return [];
  const names = map.get(id);
  return Array.isArray(names) ? [...names] : [];
}

/** 荣誉徽章文案：`荣誉 · 领头鹅`。 */
export function honorBadgeText(name) {
  const text = typeof name === "string" ? name.trim() : "";
  return text ? `荣誉 · ${text}` : "";
}

/** 荣誉映射指纹：仅玩家/荣誉内容变化时变化（用于判断是否需要重绘）。 */
export function honorMapFingerprint(map) {
  if (!map || typeof map.entries !== "function") return "";
  return Array.from(map.entries())
    .sort((a, b) => Number(a[0]) - Number(b[0]))
    .map(([id, names]) => `${id}:${Array.isArray(names) ? names.join("/") : ""}`)
    .join("|");
}

/**
 * 状态指纹：忽略服务端时钟与写响应附加字段，仅状态变化时重绘 DOM。
 */
export function periodFingerprint(data) {
  if (!data || typeof data !== "object") return "";
  const { now_ms: _ignoredNow, ok: _ignoredOk, action: _ignoredAction, changed: _ignoredChanged, ...rest } = data;
  return JSON.stringify(rest);
}

/**
 * 当前关注动作摘要（A1 首屏）：根据服务端 payload 计算本人最该做的一件事。
 * 不写入状态；只用于渲染 headline / 主按钮类型。
 */
export function periodMyActionInfo(data) {
  const period = data && data.period;
  const my = data && data.my;
  if (!period || !my) return null;
  const status = period.status;
  const boarding = period.boarding || {};
  const limit = toPositiveInt(boarding.limit, 16);
  const onBoard = sortOnBoard(boarding.on_board || []);
  const queue = sortBySeq(boarding.queue || []);
  const onBoardCount = toNonNegInt(boarding.on_board_count, onBoard.length);
  const queueCount = queue.length;
  const frozenCount = Array.isArray(boarding.frozen) ? boarding.frozen.length : 0;
  const myPid = Number(my.player_id);
  const myOnIndex = onBoard.findIndex(
    (row) => row && (row.is_me || Number(row.player_id) === myPid),
  );
  const myQueueIndex = queue.findIndex(
    (row) => row && (row.is_me || Number(row.player_id) === myPid),
  );
  const seated = Boolean(my.seated);
  const isSubstitute = my.role === "substitute";
  let board = null;
  if (my.role !== "captain" && !seated) {
    if (my.frozen) {
      board = {
        state: "frozen",
        headline: "顶班中 · 原车位保留",
        detail: "原车位保留，暂不占 16 个名额；被挤出后按原位置恢复。",
        primary: null,
        canLeave: false,
        canJump: false,
        leaveLabel: "下车",
        jumpLabel: "跳车",
      };
    } else if (status === "boarding") {
      if (myOnIndex >= 0) {
        const slot = onBoard[myOnIndex].slot_no ?? myOnIndex + 1;
        board = {
          state: "on_board",
          headline: `你在第 ${slot} 位`,
          detail: `车上 ${onBoardCount}/${limit} · 前 ${limit} 位占席，已占席离开为跳车`,
          primary: null,
          canLeave: Boolean(my.can_leave),
          canJump: Boolean(my.can_jump),
          leaveLabel: "下车",
          jumpLabel: "跳车",
        };
      } else if (myQueueIndex >= 0) {
        board = {
          state: "queued",
          headline: `排队第 ${myQueueIndex + 1} 位`,
          detail: `车上 ${onBoardCount}/${limit} · 排队 ${queueCount} 人`,
          primary: null,
          canLeave: Boolean(my.can_leave),
          canJump: false,
          leaveLabel: "下车",
          jumpLabel: "跳车",
        };
      } else if (onBoardCount < limit) {
        board = {
          state: "can_board",
          headline: `还剩 ${limit - onBoardCount} 席 · 你未上车`,
          detail: `车上 ${onBoardCount}/${limit} · 前 ${limit} 位在车上`,
          primary: "board",
          primaryLabel: "上车",
          canLeave: false,
          canJump: false,
          leaveLabel: "下车",
          jumpLabel: "跳车",
        };
      } else {
        board = {
          state: "can_queue",
          headline: `已满 ${onBoardCount}/${limit} · 排队 ${queueCount} 人`,
          detail: "你未上车；加入排队，有人跳车/下车后按顺序前移。",
          primary: "board",
          primaryLabel: "加入排队",
          canLeave: false,
          canJump: false,
          leaveLabel: "下车",
          jumpLabel: "跳车",
        };
      }
    } else if (status === "idle") {
      board = {
        state: "waiting",
        headline: "尚未发车 · 等话事人发车",
        detail: "发车后可上车，前 16 位在车上，满员后排队。",
        primary: null,
        canLeave: false,
        canJump: false,
        leaveLabel: "下车",
        jumpLabel: "跳车",
      };
    } else {
      board = {
        state: "locked",
        headline: "名单已锁定",
        detail: "选人已开始，名单不可再改。",
        primary: null,
        canLeave: false,
        canJump: false,
        leaveLabel: "下车",
        jumpLabel: "跳车",
      };
    }
  }
  let depart = null;
  if (my.role === "captain" || isSubstitute) {
    const present = Boolean(my.present);
    const jumpSeated = status === "boarding" && seated;
    depart = {
      present,
      canDepart: Boolean(my.can_depart),
      canUndepart: Boolean(my.can_undepart),
      canJump: Boolean(my.can_jump),
      action: jumpSeated ? "jump" : present ? "undepart" : "depart",
      label: "发车",
      cancelLabel: jumpSeated
        ? "跳车"
        : status === "boarding"
          ? "撤回顶班意愿"
          : "撤回发车",
    };
  }
  return {
    status,
    limit,
    onBoardCount,
    queueCount,
    frozenCount,
    board,
    depart,
    seated,
    isSubstitute,
    myOnIndex,
    myQueueIndex,
  };
}

/** 开始选人/锁定名单等待状态（period.js 与 draft.js 空态复用）。 */
export function startDraftWaitingInfo(data) {
  const period = data && data.period;
  const actions = (period && period.actions) || {};
  const action = actions.start_draft;
  if (!period || !action) return null;
  const required = toPositiveInt(action.required, 4);
  const count = toNonNegInt(action.count, 0);
  const captains = normalizeActionClickers(action);
  const clicked = captains.filter((c) => c.clicked);
  const missing = captains.filter((c) => !c.clicked);
  const my = data && data.my;
  const myClicked = Boolean(data && data.my_actions && data.my_actions.start_draft);
  const completed = Boolean(action.completed) || period.status === "drafting";
  const boarding = period.boarding || {};
  const limit = toPositiveInt(boarding.limit, 16);
  const onBoardCount = toNonNegInt(boarding.on_board_count, 0);
  const seats = Array.isArray(period.captains) ? period.captains.length : 0;
  const listComplete = seats >= 4 && onBoardCount >= limit;
  const canClick = Boolean(
    my &&
      my.can_click_actions &&
      action.allowed &&
      !completed &&
      !myClicked &&
      period.status === "boarding" &&
      listComplete,
  );
  const label = actionLabel("start_draft");
  let headline = `${label} ${count}/${required}`;
  let hint = "";
  if (completed) {
    headline = "已进入选人";
  } else if (myClicked) {
    const waitingNames = missing.map((c) => c.nickname);
    headline = waitingNames.length
      ? `${label} ${count}/${required} · 等${waitingNames.join("、")}`
      : `${label} ${count}/${required} · 等待进入选人`;
  } else if (canClick && count === required - 1) {
    headline = `还差你 · ${label} ${count}/${required}`;
    hint = "确认后进入选人，名单锁定、不能再改。";
  } else if (canClick) {
    headline = `还差 ${Math.max(0, required - count)} 位 · ${label} ${count}/${required}`;
    hint = missing.length
      ? `等${missing.map((c) => c.nickname).join("、")}`
      : "";
  } else if (period.status === "boarding") {
    hint = !listComplete
      ? `需在任 4 位话事人和 ${limit} 位宝可梦（当前 ${seats}/4、${onBoardCount}/${limit}）`
      : missing.length
        ? `等${missing.map((c) => c.nickname).join("、")}`
        : "";
  }
  return {
    count,
    required,
    completed,
    allowed: Boolean(action.allowed),
    myClicked,
    canClick,
    clicked,
    missing,
    clickedNames: clicked.map((c) => c.nickname),
    missingNames: missing.map((c) => c.nickname),
    headline,
    hint,
  };
}

/**
 * P9.1 same-version confirmation panel data.
 * Captures the exact proposed list displayed to the captain: 4 seat captains
 * (seed order), 16 pokemon (boarding order), and the separate queue.
 */
export function buildStartDraftPanel(data) {
  const period = data && data.period;
  if (!period) return null;
  const boarding = period.boarding || {};
  const captains = sortCaptains(period.captains || []).slice(0, 4);
  const pokemon = sortOnBoard(boarding.on_board || []).slice(0, 16);
  const queue = sortBySeq(boarding.queue || []);
  const frozen = sortBySeq(boarding.frozen || []);
  const action = (period.actions && period.actions.start_draft) || {};
  const required = toPositiveInt(action.required, 4);
  const count = toNonNegInt(action.count, 0);
  const my = data && data.my;
  const myClicked = Boolean(data && data.my_actions && data.my_actions.start_draft);
  const periodId = Number(period.id);
  const draftEpoch = Number(period.draft_epoch);
  const validVersion = Number.isInteger(periodId) && periodId > 0 && Number.isInteger(draftEpoch) && draftEpoch >= 0;
  return {
    periodId: Number.isFinite(periodId) ? periodId : null,
    draftEpoch: Number.isFinite(draftEpoch) ? draftEpoch : null,
    status: period.status,
    captains,
    pokemon,
    queue,
    frozen,
    count,
    required,
    myClicked,
    canConfirm: Boolean(
      validVersion &&
        my &&
        my.can_click_actions &&
        !myClicked &&
        period.status === "boarding" &&
        action.allowed &&
        captains.length === 4 &&
        pokemon.length === 16,
    ),
    complete: captains.length === 4 && pokemon.length === 16,
    label: actionLabel("start_draft"),
  };
}

/** Extract the version-bound POST body for start-draft from a panel. */
export function startDraftPayload(panel) {
  if (!panel) return null;
  const periodId = Number(panel.periodId);
  const draftEpoch = Number(panel.draftEpoch);
  if (!Number.isInteger(periodId) || !Number.isInteger(draftEpoch)) return null;
  return { period_id: periodId, draft_epoch: draftEpoch };
}

/** True when a previously opened panel no longer matches the fresh state. */
export function isStartDraftPanelStale(panel, fresh) {
  if (!panel) return false;
  const period = fresh && fresh.period;
  if (!period) return true;
  if (period.status !== "boarding") return true;
  return (
    Number(period.id) !== Number(panel.periodId) ||
    Number(period.draft_epoch) !== Number(panel.draftEpoch)
  );
}
