import test from "node:test";
import assert from "node:assert/strict";

import {
  ACTION_DEFS,
  actionAvailability,
  actionProgressLabel,
  actionResultMessage,
  boardControls,
  buildActionSummaries,
  buildHonorMap,
  clickerLabel,
  departControls,
  honorBadgeText,
  honorMapFingerprint,
  honorNamesFor,
  isPeriodTerminal,
  myRoleSummary,
  normalizeActionClickers,
  periodActionEndpoint,
  periodMyActionInfo,
  periodFingerprint,
  periodStatusLabel,
  seasonBanner,
  sortBySeq,
  sortCaptains,
  sortFormalCaptains,
  sortOnBoard,
  sortRoster,
  sortSubstitutes,
  startDraftWaitingInfo,
} from "./period-utils.js";

function baseState(overrides = {}) {
  return {
    now_ms: 1_000_000,
    status: "idle",
    season: { id: 1, name: "S1", status: "ongoing", periods_total: 4 },
    period: {
      period_no: 1,
      status: "idle",
      captains: [],
      formal_captains: [],
      substitutes: [],
      boarding: { limit: 16, on_board_count: 0, on_board: [], queue: [], frozen: [] },
      roster: [],
      actions: {
        depart: { key: "depart", count: 0, required: 4, epoch: 0, completed: false, allowed: true, clicked_player_ids: [], captains: [] },
        close: { key: "close", count: 0, required: 4, epoch: 0, completed: false, allowed: false, clicked_player_ids: [], captains: [] },
        reopen: { key: "reopen", count: 0, required: 3, epoch: 0, completed: false, allowed: false, clicked_player_ids: [], captains: [] },
        clear: { key: "clear", count: 0, required: 2, epoch: 0, completed: false, allowed: false, clicked_player_ids: [], captains: [] },
        start_draft: { key: "start_draft", count: 0, required: 4, epoch: 0, completed: false, allowed: false, clicked_player_ids: [], captains: [] },
      },
    },
    my_actions: { depart: false, close: false, reopen: false, clear: false, start_draft: false },
    my_role: "player",
    my: null,
    ...overrides,
  };
}

function seatedMy(overrides = {}) {
  return {
    player_id: 11,
    nickname: "测试话事人",
    role: "captain",
    period_role: "captain",
    seated: true,
    present: false,
    seed_no: 1,
    source: "captain",
    is_formal_captain: true,
    is_substitute: false,
    is_seated_captain: true,
    on_board: false,
    queued: false,
    frozen: false,
    board_seq: null,
    can_board: false,
    can_leave: false,
    can_depart: true,
    can_undepart: false,
    can_click_actions: true,
    ...overrides,
  };
}

test("periodStatusLabel 覆盖六种状态并有兜底", () => {
  assert.equal(periodStatusLabel("idle"), "未发车");
  assert.equal(periodStatusLabel("boarding"), "已发车");
  assert.equal(periodStatusLabel("closed"), "已关车门");
  assert.equal(periodStatusLabel("drafting"), "选人中");
  assert.equal(periodStatusLabel("drafted"), "选人完成");
  assert.equal(periodStatusLabel("settled"), "已结算");
  assert.equal(periodStatusLabel("mystery"), "mystery");
  assert.equal(periodStatusLabel(null), "未知状态");
});

test("actionProgressLabel 使用后端 required，不硬编码门槛", () => {
  assert.equal(actionProgressLabel("depart", { count: 3, required: 4 }), "发车 3/4");
  assert.equal(actionProgressLabel("close", { count: 2, required: 5 }), "关车门 2/5");
  assert.equal(actionProgressLabel("reopen", { count: 1, required: 3 }), "重新开门 1/3");
  assert.equal(actionProgressLabel("clear", { count: 0, required: 2 }), "清车 0/2");
  assert.equal(actionProgressLabel("start_draft", { count: 0, required: 4 }), "开始选人 0/4");
  // 缺字段时回退默认门槛
  assert.equal(actionProgressLabel("reopen", {}), "重新开门 0/3");
  assert.equal(ACTION_DEFS.length, 5);
});

test("actionAvailability：游客/非在任话事人只读并给出登录或权限提示", () => {
  const state = baseState({ status: "boarding", my: null });
  const guest = actionAvailability("close", state);
  assert.equal(guest.disabled, true);
  assert.match(guest.hint, /登录/);

  const playerState = baseState({
    status: "boarding",
    my: { ...seatedMy(), role: "player", seated: false, is_seated_captain: false, can_click_actions: false },
  });
  const player = actionAvailability("close", playerState);
  assert.equal(player.disabled, true);
  assert.match(player.hint, /在任话事人/);
});

test("actionAvailability：关车门需 boarding 且车上满 16 人", () => {
  const boarding = baseState({
    status: "boarding",
    my: seatedMy(),
  });
  boarding.period.status = "boarding";
  boarding.period.actions.close.allowed = true;
  boarding.period.actions.clear.allowed = true;
  boarding.period.boarding.on_board_count = 15;
  const close15 = actionAvailability("close", boarding);
  assert.equal(close15.disabled, true);
  assert.match(close15.hint, /16/);
  assert.match(close15.hint, /15\/16/);

  boarding.period.boarding.on_board_count = 16;
  const close16 = actionAvailability("close", boarding);
  assert.equal(close16.disabled, false);
  assert.equal(close16.hint, "");

  const clear = actionAvailability("clear", boarding);
  assert.equal(clear.disabled, false);
  assert.equal(actionAvailability("reopen", boarding).disabled, true);
  assert.match(actionAvailability("reopen", boarding).hint, /已关车门/);
  assert.equal(actionAvailability("start_draft", boarding).disabled, true);
});

test("actionAvailability：closed 下 reopen/clear/start_draft 可点，close 已完成不可再点", () => {
  const state = baseState({ status: "closed", my: seatedMy() });
  state.period.status = "closed";
  state.period.actions.close = {
    ...state.period.actions.close,
    completed: true,
    allowed: false,
    count: 4,
    clicked_player_ids: [11, 12, 13, 14],
  };
  state.period.actions.reopen = { ...state.period.actions.reopen, allowed: true };
  state.period.actions.clear = { ...state.period.actions.clear, allowed: true };
  state.period.actions.start_draft = { ...state.period.actions.start_draft, allowed: true };

  assert.equal(actionAvailability("close", state).disabled, true);
  assert.equal(actionAvailability("close", state).hint, "已完成");
  assert.equal(actionAvailability("reopen", state).disabled, false);
  assert.equal(actionAvailability("clear", state).disabled, false);
  assert.equal(actionAvailability("start_draft", state).disabled, false);
});

test("actionAvailability：已点过展示已点提示，赛季终态/选人中锁定", () => {
  const state = baseState({ status: "boarding", my: seatedMy() });
  state.period.status = "boarding";
  state.period.actions.clear.allowed = true;
  state.my_actions.clear = true;
  const clicked = actionAvailability("clear", state);
  assert.equal(clicked.disabled, true);
  assert.match(clicked.hint, /已点过/);

  const ended = baseState({
    my: seatedMy(),
    season: { id: 1, status: "ended_early", periods_total: 4 },
  });
  assert.equal(actionAvailability("depart", ended).disabled, true);
  assert.match(actionAvailability("depart", ended).hint, /提前结束/);

  const drafting = baseState({ status: "drafting", my: seatedMy({ can_click_actions: false }) });
  drafting.period.status = "drafting";
  const frozen = actionAvailability("clear", drafting);
  assert.equal(frozen.disabled, true);
  assert.match(frozen.hint, /锁定/);
});

test("buildActionSummaries 汇总计数、已点击话事人与按钮文案", () => {
  const state = baseState({ status: "boarding", my: seatedMy() });
  state.period.status = "boarding";
  state.period.actions.close = {
    key: "close",
    count: 2,
    required: 4,
    epoch: 0,
    completed: false,
    allowed: true,
    clicked_player_ids: [11, 12],
    captains: [
      { player_id: 11, nickname: "甲", seed_no: 1, clicked: true },
      { player_id: 12, nickname: "乙", seed_no: 2, clicked: true },
      { player_id: 13, nickname: "丙", seed_no: 3, clicked: false },
    ],
  };
  state.period.boarding.on_board_count = 16;
  state.my_actions.close = true;

  const summaries = buildActionSummaries(state);
  assert.equal(summaries.length, 5);
  const close = summaries.find((item) => item.key === "close");
  assert.equal(close.progress, "关车门 2/4");
  assert.equal(close.buttonLabel, "关车门 2/4（已点）");
  assert.equal(close.myClicked, true);
  assert.equal(close.disabled, true);
  assert.equal(close.clickers.length, 3);
  assert.equal(close.clickers[0].clicked, true);
  assert.equal(close.clickers[2].clicked, false);
  assert.deepEqual(close.clickedIds, [11, 12]);

  const depart = summaries.find((item) => item.key === "depart");
  assert.equal(depart.progress, "发车 0/4");
});

test("normalizeActionClickers / clickerLabel 区分正式席位与候补", () => {
  const clickers = normalizeActionClickers({
    captains: [
      { player_id: 1, nickname: "甲", seed_no: 2, clicked: true },
      { player_id: 2, nickname: "乙", kind: "substitute", rank: 5, clicked: false },
      { player_id: 3, nickname: null, clicked: true },
    ],
  });
  assert.equal(clickers.length, 3);
  assert.equal(clickerLabel(clickers[0]), "甲（2 号）");
  assert.equal(clickerLabel(clickers[1]), "乙（候补第5）");
  assert.equal(clickerLabel(clickers[2]), "玩家 #3");
});

test("departControls：未来/已来的按钮文案、可用性与 closed 提示", () => {
  const notPresent = baseState({
    my: seatedMy({ present: false, can_depart: true, can_undepart: false }),
    my_actions: { depart: false, close: false, reopen: false, clear: false, start_draft: false },
  });
  const c1 = departControls(notPresent);
  assert.equal(c1.action, "depart");
  assert.equal(c1.label, "发车");
  assert.equal(c1.enabled, true);
  assert.equal(c1.canDepart, true);
  assert.equal(c1.canUndepart, false);
  assert.equal(c1.clicked, false);

  const present = baseState({
    my: seatedMy({ present: true, can_depart: true, can_undepart: true }),
    my_actions: { depart: true, close: false, reopen: false, clear: false, start_draft: false },
  });
  const c2 = departControls(present);
  assert.equal(c2.action, "undepart");
  assert.equal(c2.label, "这期不来");
  assert.equal(c2.enabled, true);
  assert.equal(c2.canDepart, true);
  assert.equal(c2.canUndepart, true);
  assert.equal(c2.clicked, true);

  present.period.status = "closed";
  const closed = departControls(present);
  assert.match(closed.hint, /重新开门/);

  const frozen = baseState({
    status: "drafting",
    my: seatedMy({ present: true, can_depart: false, can_undepart: false }),
  });
  frozen.period.status = "drafting";
  const c3 = departControls(frozen);
  assert.equal(c3.enabled, false);
  assert.match(c3.hint, /选人开始后/);

  assert.equal(departControls(baseState({ my: null })), null);
  const player = baseState({
    my: { ...seatedMy(), role: "player", seated: false, is_formal_captain: false, is_seated_captain: false },
  });
  assert.equal(departControls(player), null);
});

test("boardControls：上车/下车、排队、顶班原车位与状态提示", () => {
  const canBoard = baseState({
    status: "boarding",
    my: {
      ...seatedMy(),
      role: "player",
      seated: false,
      is_formal_captain: false,
      is_seated_captain: false,
      can_board: true,
      can_leave: false,
    },
  });
  canBoard.period.status = "boarding";
  const b1 = boardControls(canBoard);
  assert.equal(b1.canBoard, true);
  assert.equal(b1.canLeave, false);
  assert.equal(b1.stateLabel, "");

  const queued = baseState({
    status: "boarding",
    my: {
      ...seatedMy(),
      role: "player",
      seated: false,
      is_formal_captain: false,
      is_seated_captain: false,
      queued: true,
      board_seq: 17,
      can_board: false,
      can_leave: true,
    },
  });
  queued.period.status = "boarding";
  queued.period.boarding.queue = [{ player_id: 11, seq: 17 }];
  const b2 = boardControls(queued);
  assert.equal(b2.queued, true);
  assert.equal(b2.stateLabel, "排队第 1 位");
  assert.equal(b2.canLeave, true);

  const frozen = baseState({
    status: "boarding",
    my: {
      ...seatedMy(),
      role: "substitute",
      seated: false,
      frozen: true,
      board_seq: 3,
      can_board: false,
      can_leave: false,
    },
  });
  frozen.period.status = "boarding";
  const b3 = boardControls(frozen);
  assert.equal(b3.frozen, true);
  assert.equal(b3.stateLabel, "顶班中 · 原车位保留");
  assert.match(b3.hint, /原车位保留/);

  const idle = baseState({
    my: {
      ...seatedMy(),
      role: "player",
      seated: false,
      is_formal_captain: false,
      is_seated_captain: false,
      can_board: false,
      can_leave: false,
    },
  });
  assert.match(boardControls(idle).hint, /尚未发车/);

  // 正式话事人/在任话事人不显示上车按钮
  assert.equal(boardControls(baseState({ my: seatedMy() })), null);
  assert.equal(boardControls(baseState({ my: null })), null);
});

test("myRoleSummary 展示在任/顶班/候补/在车上身份", () => {
  const acting = baseState({ my: seatedMy({ source: "acting", seed_no: 3 }) });
  acting.period.captains = [
    { player_id: 11, nickname: "测试话事人", seed_no: 3, source: "acting", replaced_player_id: 9, replaced_nickname: "缺席者" },
  ];
  assert.equal(myRoleSummary(acting), "顶班话事人 · 3 号种子（顶替 缺席者）");

  const formal = baseState({ my: seatedMy() });
  formal.period.captains = [
    { player_id: 11, nickname: "测试话事人", seed_no: 1, source: "captain" },
  ];
  assert.equal(myRoleSummary(formal), "在任话事人 · 1 号种子");

  const sub = baseState({
    my: seatedMy({ role: "substitute", seated: false, source: null, seed_no: null, present: false }),
  });
  assert.equal(myRoleSummary(sub), "候补话事人 · 这期不顶班");

  const onBoard = baseState({
    my: {
      ...seatedMy(),
      role: "player",
      seated: false,
      is_formal_captain: false,
      is_seated_captain: false,
      on_board: true,
      board_seq: 5,
    },
  });
  assert.equal(myRoleSummary(onBoard), "宝可梦 · 在车上");
});

test("actionResultMessage 映射成功文案与幂等提示，endpoint 映射正确", () => {
  assert.equal(actionResultMessage("depart"), "已选发车");
  assert.equal(actionResultMessage("undepart"), "已记录「这期不来」");
  assert.equal(actionResultMessage("close"), "已关车门");
  assert.equal(actionResultMessage("reopen"), "已重新开门");
  assert.equal(actionResultMessage("clear"), "已清车");
  assert.equal(actionResultMessage("start_draft"), "已开始选人");
  assert.equal(actionResultMessage("board"), "已上车");
  assert.equal(actionResultMessage("leave"), "已下车");
  assert.equal(actionResultMessage("close", false), "已记录（状态未变化）");
  assert.equal(actionResultMessage("unknown"), "操作成功");

  assert.equal(periodActionEndpoint("start_draft"), "/api/period/start-draft");
  assert.equal(periodActionEndpoint("start-draft"), "/api/period/start-draft");
  assert.equal(periodActionEndpoint("board"), "/api/period/board");
  assert.equal(periodActionEndpoint("leave"), "/api/period/leave");
  assert.equal(periodActionEndpoint("depart"), "/api/period/depart");
  assert.equal(periodActionEndpoint("undepart"), "/api/period/undepart");
  assert.equal(periodActionEndpoint("close"), "/api/period/close");
  assert.equal(periodActionEndpoint("reopen"), "/api/period/reopen");
  assert.equal(periodActionEndpoint("clear"), "/api/period/clear");
  assert.equal(periodActionEndpoint("nope"), "");
});

test("seasonBanner 与 isPeriodTerminal", () => {
  assert.equal(seasonBanner(null), null);
  assert.equal(seasonBanner({ status: "ongoing" }), null);
  assert.deepEqual(seasonBanner({ status: "ended_early", ended_reason: "候补用尽" }), {
    kind: "warning",
    text: "赛季已提前结束：候补用尽",
  });
  assert.equal(seasonBanner({ status: "finished" }).kind, "ok");
  assert.equal(isPeriodTerminal(baseState()), false);
  const settled = baseState({ status: "settled" });
  settled.period.status = "settled";
  assert.equal(isPeriodTerminal(settled), true);
  assert.equal(isPeriodTerminal(baseState({ season: { status: "finished" } })), true);
});

test("排序纯函数不修改原数组", () => {
  const captains = [{ seed_no: 3 }, { seed_no: 1 }, { seed_no: 2 }];
  const sortedCaptains = sortCaptains(captains);
  assert.deepEqual(sortedCaptains.map((c) => c.seed_no), [1, 2, 3]);
  assert.deepEqual(captains.map((c) => c.seed_no), [3, 1, 2]);

  assert.deepEqual(
    sortFormalCaptains([{ base_seed_no: 2 }, { base_seed_no: 1 }]).map((c) => c.base_seed_no),
    [1, 2],
  );
  assert.deepEqual(
    sortSubstitutes([{ rank: 6 }, { rank: 5 }]).map((c) => c.rank),
    [5, 6],
  );
  assert.deepEqual(
    sortOnBoard([{ slot_no: 2 }, { slot_no: 1 }]).map((r) => r.slot_no),
    [1, 2],
  );
  assert.deepEqual(
    sortBySeq([{ seq: 9 }, { seq: 2 }]).map((r) => r.seq),
    [2, 9],
  );
  const roster = sortRoster([
    { role: "pokemon", slot_no: 2 },
    { role: "captain", slot_no: 4 },
    { role: "pokemon", slot_no: 1 },
    { role: "captain", slot_no: 1 },
  ]);
  assert.deepEqual(
    roster.map((r) => `${r.role}:${r.slot_no}`),
    ["captain:1", "captain:4", "pokemon:1", "pokemon:2"],
  );
});

test("periodFingerprint 忽略 now_ms 与写响应附加字段，状态变化则变化", () => {
  const a = baseState();
  const b = { ...baseState(), now_ms: 2_000_000, ok: true, action: "close", changed: true };
  assert.equal(periodFingerprint(a), periodFingerprint(b));

  const c = baseState();
  c.status = "boarding";
  assert.notEqual(periodFingerprint(a), periodFingerprint(c));
  assert.equal(periodFingerprint(null), "");
});

test("actionResultMessage 中间态与完成态区分（state 传入）", () => {
  const midClose = {
    status: "boarding",
    period: { actions: { close: { count: 1, required: 4, completed: false } } },
  };
  assert.equal(
    actionResultMessage("close", true, midClose),
    "已记录关车门（1/4），等待其他话事人",
  );
  const doneClose = {
    status: "closed",
    period: { actions: { close: { count: 4, required: 4, completed: true } } },
  };
  assert.equal(actionResultMessage("close", true, doneClose), "已关车门");
  const midStart = {
    status: "closed",
    period: { actions: { start_draft: { count: 2, required: 4, completed: false } } },
  };
  assert.equal(
    actionResultMessage("start_draft", true, midStart),
    "已记录开始选人（2/4），等待其他话事人",
  );
  const midReopen = {
    status: "closed",
    period: { actions: { reopen: { count: 1, required: 3, completed: false } } },
  };
  assert.equal(
    actionResultMessage("reopen", true, midReopen),
    "已记录重新开门（1/3），等待其他话事人",
  );
  const closedDepart = {
    status: "closed",
    period: { actions: { depart: { count: 4, required: 4, completed: false } } },
  };
  assert.match(actionResultMessage("depart", true, closedDepart), /重新开门/);
});

test("buildHonorMap 从正式 payload 建立 player_id -> 荣誉名映射（保序去重、跳过空缺）", () => {
  const payload = {
    status: "official",
    honors: [
      {
        code: "leader_goose",
        name: "领头鹅",
        vacant: false,
        players: [
          { player_id: 11, nickname: "甲" },
          { player_id: 12, nickname: "乙" },
          { player_id: 11, nickname: "甲重复" },
        ],
      },
      {
        code: "captain_king",
        name: "话事之王",
        vacant: false,
        players: [{ player_id: 11, nickname: "甲" }],
      },
      {
        code: "period_mvp",
        name: "当期 MVP",
        vacant: true,
        players: [{ player_id: 11, nickname: "不应计入空缺" }],
      },
      {
        code: "avenger",
        name: "复仇者",
        vacant: false,
        players: [{ player_id: "12" }, { player_id: null }, { player_id: " " }, {}],
      },
      { code: "broken", name: "", vacant: false, players: [{ player_id: 13 }] },
    ],
  };
  const map = buildHonorMap(payload);
  assert.deepEqual(honorNamesFor(map, 11), ["领头鹅", "话事之王"]);
  assert.deepEqual(honorNamesFor(map, 12), ["领头鹅", "复仇者"]);
  assert.deepEqual(honorNamesFor(map, "12"), ["领头鹅", "复仇者"]);
  assert.deepEqual(honorNamesFor(map, 13), []);
  assert.deepEqual(honorNamesFor(map, 99), []);
  // 返回副本，不给调用方改坏 map 内部数组。
  const names = honorNamesFor(map, 11);
  names.push("篡改");
  assert.deepEqual(honorNamesFor(map, 11), ["领头鹅", "话事之王"]);
});

test("buildHonorMap 对 pending / 空 / 异常 payload 返回空 Map", () => {
  assert.equal(buildHonorMap({ status: "pending", honors: [{ name: "领头鹅", vacant: false, players: [{ player_id: 1 }] }] }).size, 0);
  assert.equal(buildHonorMap({ status: "empty", honors: [] }).size, 0);
  assert.equal(buildHonorMap(null).size, 0);
  assert.equal(buildHonorMap(undefined).size, 0);
  assert.equal(buildHonorMap("oops").size, 0);
  assert.equal(buildHonorMap({ honors: "not-array" }).size, 0);
  assert.deepEqual(honorNamesFor(null, 1), []);
  assert.deepEqual(honorNamesFor(new Map(), null), []);
  assert.deepEqual(honorNamesFor(new Map(), ""), []);
  assert.deepEqual(honorNamesFor(new Map(), "abc"), []);
});

test("honorBadgeText 与 honorMapFingerprint", () => {
  assert.equal(honorBadgeText("领头鹅"), "荣誉 · 领头鹅");
  assert.equal(honorBadgeText("  "), "");
  assert.equal(honorBadgeText(null), "");

  const map = buildHonorMap({
    status: "official",
    honors: [
      { name: "领头鹅", vacant: false, players: [{ player_id: 12 }, { player_id: 11 }] },
      { name: "话事之王", vacant: false, players: [{ player_id: 11 }] },
    ],
  });
  const fp = honorMapFingerprint(map);
  assert.equal(fp, "11:领头鹅/话事之王|12:领头鹅");
  assert.equal(honorMapFingerprint(new Map()), "");
  assert.equal(honorMapFingerprint(null), "");

  const changed = buildHonorMap({
    status: "official",
    honors: [{ name: "领头鹅", vacant: false, players: [{ player_id: 12 }] }],
  });
  assert.notEqual(honorMapFingerprint(changed), fp);
});

test("periodMyActionInfo：首屏动作（余位/上车/排队/在车/顶班冻结/话事人）", () => {
  const boarding = (my, extra = {}) =>
    baseState({
      status: "boarding",
      period: {
        status: "boarding",
        boarding: {
          limit: 16,
          on_board_count: 15,
          total_on_count: 16,
          on_board: Array.from({ length: 15 }, (_, i) => ({
            player_id: i + 10,
            nickname: `队员${i + 1}`,
            slot_no: i + 1,
            seq: i + 1,
          })),
          queue: [],
          frozen: [],
          ...extra,
        },
      },
      my: {
        player_id: 99,
        nickname: "我",
        role: "player",
        seated: false,
        on_board: false,
        queued: false,
        frozen: false,
        can_board: true,
        can_leave: false,
        ...my,
      },
    });
  const spare = periodMyActionInfo(boarding({}));
  assert.equal(spare.board.state, "can_board");
  assert.equal(spare.board.headline, "还剩 1 席 · 你未上车");
  assert.equal(spare.board.primaryLabel, "上车");

  const full = periodMyActionInfo(
    boarding({}, { on_board_count: 16, on_board: Array.from({ length: 16 }, (_, i) => ({ player_id: i + 10, slot_no: i + 1, seq: i + 1 })), queue: [{ player_id: 50, seq: 17 }] }),
  );
  assert.equal(full.board.state, "can_queue");
  assert.match(full.board.headline, /已满 16\/16 · 排队 1 人/);
  assert.equal(full.board.primaryLabel, "加入排队");

  const onBoard = periodMyActionInfo(
    boarding({ player_id: 10, on_board: true, can_board: false, can_leave: true }),
  );
  assert.equal(onBoard.board.state, "on_board");
  assert.equal(onBoard.board.headline, "你在第 1 位");
  assert.equal(onBoard.board.canLeave, true);

  const queued = periodMyActionInfo(
    boarding({ on_board: false, queued: true, can_board: false, can_leave: true }, {
      on_board_count: 16,
      on_board: Array.from({ length: 16 }, (_, i) => ({ player_id: i + 10, slot_no: i + 1, seq: i + 1 })),
      queue: [{ player_id: 50, seq: 17 }, { player_id: 99, seq: 18 }],
    }),
  );
  assert.equal(queued.board.state, "queued");
  assert.equal(queued.board.headline, "排队第 2 位");

  const frozen = periodMyActionInfo(boarding({ frozen: true, on_board: false, queued: false }));
  assert.equal(frozen.board.state, "frozen");
  assert.equal(frozen.board.headline, "顶班中 · 原车位保留");

  const captain = periodMyActionInfo(
    baseState({
      period: { status: "boarding", boarding: { limit: 16, on_board_count: 15, on_board: [], queue: [], frozen: [] } },
      my: { player_id: 1, nickname: "队长", role: "captain", seated: true, present: false, can_depart: true, can_board: false },
      my_actions: { depart: false },
    }),
  );
  assert.equal(captain.board, null);
  assert.equal(captain.depart.label, "发车");
  assert.equal(captain.depart.cancelLabel, "这期不来");
  assert.equal(captain.depart.present, false);
});

test("startDraftWaitingInfo：3/4 最后一票还差你、已点等待、游客只读", () => {
  const closed = (my, extra = {}) =>
    baseState({
      status: "closed",
      period: {
        status: "closed",
        actions: {
          start_draft: {
            key: "start_draft",
            allowed: true,
            completed: false,
            count: 3,
            required: 4,
            captains: [
              { player_id: 1, nickname: "铅笔", clicked: true },
              { player_id: 2, nickname: "阿树", clicked: true },
              { player_id: 3, nickname: "三点", clicked: true },
              { player_id: 4, nickname: "蓝胖", clicked: false },
            ],
            ...extra,
          },
        },
      },
      my,
      my_actions: { start_draft: false, ...(my && my._my_actions ? my._my_actions : {}) },
    });
  const last = startDraftWaitingInfo(
    closed({ player_id: 4, nickname: "蓝胖", seated: true, can_click_actions: true }),
  );
  assert.equal(last.canClick, true);
  assert.equal(last.headline, "还差你 · 开始选人 3/4");
  assert.equal(last.missingNames.includes("蓝胖"), true);

  const clicked = startDraftWaitingInfo(
    closed(
      { player_id: 1, nickname: "铅笔", seated: true, can_click_actions: true },
    ),
  );
  assert.equal(clicked.myClicked, false);
  // mark my_actions true via override
  const clickedState = closed({ player_id: 1, nickname: "铅笔", seated: true, can_click_actions: true });
  clickedState.my_actions.start_draft = true;
  const clickedInfo = startDraftWaitingInfo(clickedState);
  assert.equal(clickedInfo.myClicked, true);
  assert.equal(clickedInfo.headline, "开始选人 3/4 · 等蓝胖");
  assert.equal(clickedInfo.hint, "");

  const guest = startDraftWaitingInfo(closed(null));
  assert.equal(guest.canClick, false);
  assert.equal(guest.headline, "开始选人 3/4");

  const doneState = closed({ player_id: 4, nickname: "蓝胖", seated: true, can_click_actions: true }, { completed: true });
  doneState.period.status = "drafting";
  const done = startDraftWaitingInfo(doneState);
  assert.equal(done.completed, true);
  assert.equal(done.canClick, false);
});
