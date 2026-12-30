import test from "node:test";
import assert from "node:assert/strict";

import {
  ACTION_DEFS,
  actionAvailability,
  actionProgressLabel,
  actionResultMessage,
  boardControls,
  buildActionSummaries,
  buildStartDraftPanel,
  clickerLabel,
  departControls,
  isPeriodTerminal,
  isStartDraftPanelStale,
  myRoleSummary,
  normalizeActionClickers,
  periodActionEndpoint,
  periodFingerprint,
  periodMyActionInfo,
  periodStatusLabel,
  seasonBanner,
  sortBySeq,
  sortCaptains,
  sortOnBoard,
  startDraftPayload,
  startDraftWaitingInfo,
} from "./period-utils.js";

function captain(id, seed) {
  return {
    player_id: id,
    nickname: `话事人${id}`,
    seed_no: seed,
    source: seed === 4 ? "acting" : "captain",
    replaced_player_id: seed === 4 ? 99 : null,
    replaced_nickname: seed === 4 ? "原话事人" : null,
    is_acting: seed === 4,
  };
}

function pokes(count = 16, offset = 0) {
  return Array.from({ length: count }, (_, idx) => ({
    player_id: 100 + offset + idx,
    nickname: `选手${offset + idx + 1}`,
    slot_no: idx + 1,
    seq: idx + 1,
    mmr: 4000 + idx * 10,
  }));
}

function baseState(overrides = {}) {
  const period = {
    id: 5,
    period_no: 1,
    status: "idle",
    draft_epoch: 1,
    captains: [],
    formal_captains: [],
    substitutes: [],
    boarding: { limit: 16, on_board_count: 0, on_board: [], queue: [], frozen: [] },
    roster: [],
    actions: {
      depart: { key: "depart", count: 0, required: 4, epoch: 1, completed: false, allowed: true, clicked_player_ids: [], captains: [] },
      clear: { key: "clear", count: 0, required: 2, epoch: 1, completed: false, allowed: false, clicked_player_ids: [], captains: [] },
      start_draft: { key: "start_draft", count: 0, required: 4, epoch: 1, completed: false, allowed: false, clicked_player_ids: [], captains: [] },
    },
    ...(overrides.period || {}),
  };
  return {
    now_ms: 1_000_000,
    status: period.status,
    season: { id: 1, name: "S1", status: "ongoing", periods_total: 4 },
    period,
    my_actions: { depart: false, clear: false, start_draft: false, ...(overrides.my_actions || {}) },
    my_role: overrides.my_role || "player",
    my: overrides.my !== undefined ? overrides.my : null,
    ...Object.fromEntries(Object.entries(overrides).filter(([k]) => !["period", "my_actions", "my_role", "my"].includes(k))),
  };
}

function seatedMy(overrides = {}) {
  return {
    player_id: 11,
    nickname: "测试话事人",
    role: "captain",
    period_role: "captain",
    seated: true,
    present: true,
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
    can_jump: true,
    can_depart: true,
    can_undepart: false,
    can_click_actions: true,
    ...overrides,
  };
}

function boardingState({ onBoard = 16, queue = 1, seats = 4, epoch = 3, startAllowed = true } = {}) {
  const captains = Array.from({ length: seats }, (_, i) => captain(11 + i, i + 1));
  const on = pokes(onBoard, 100);
  const queued = pokes(queue, 200);
  const startCaptains = captains.map((c, idx) => ({
    player_id: c.player_id,
    nickname: c.nickname,
    seed_no: c.seed_no,
    clicked: idx < 2,
  }));
  const period = {
    status: "boarding",
    draft_epoch: epoch,
    captains,
    boarding: {
      limit: 16,
      on_board_count: on.length,
      total_on_count: on.length + queued.length,
      on_board: on,
      queue: queued,
      frozen: [],
    },
    actions: {
      depart: {
        key: "depart", count: seats, required: 4, epoch: 1, completed: true, allowed: true,
        clicked_player_ids: captains.map((c) => c.player_id),
        captains: captains.map((c) => ({ player_id: c.player_id, nickname: c.nickname, present: true, clicked: true })),
      },
      clear: {
        key: "clear", count: 0, required: 2, epoch: 1, completed: false, allowed: true,
        clicked_player_ids: [],
        captains: captains.map((c) => ({ player_id: c.player_id, nickname: c.nickname, seed_no: c.seed_no, clicked: false })),
      },
      start_draft: {
        key: "start_draft", count: 2, required: 4, epoch, completed: false, allowed: startAllowed,
        clicked_player_ids: startCaptains.filter((c) => c.clicked).map((c) => c.player_id),
        captains: startCaptains,
      },
    },
  };
  return baseState({ period });
}

test("periodStatusLabel covers P9.1 states and has fallback", () => {
  assert.equal(periodStatusLabel("idle"), "未发车");
  assert.equal(periodStatusLabel("boarding"), "已发车");
  assert.equal(periodStatusLabel("drafting"), "选人中");
  assert.equal(periodStatusLabel("drafted"), "选人完成");
  assert.equal(periodStatusLabel("settled"), "已结算");
  assert.equal(periodStatusLabel(""), "未知状态");
  assert.equal(periodStatusLabel("weird"), "weird");
});

test("ACTION_DEFS/endpoints/progress use P9.1 actions only", () => {
  assert.deepEqual(ACTION_DEFS.map((d) => d.key), ["depart", "clear", "start_draft"]);
  assert.equal(ACTION_DEFS.find((d) => d.key === "start_draft").label, "锁定名单并开始选人");
  assert.equal(actionProgressLabel("start_draft", { count: 2, required: 4 }), "锁定名单并开始选人 2/4");
  assert.equal(actionProgressLabel("clear", { count: 1, required: 2 }), "清车 1/2");
  assert.equal(actionProgressLabel("depart", {}), "发车 0/4");
  assert.equal(periodActionEndpoint("jump"), "/api/period/jump");
  assert.equal(periodActionEndpoint("start_draft"), "/api/period/start-draft");
  assert.equal(periodActionEndpoint("start-draft"), "/api/period/start-draft");
  assert.equal(periodActionEndpoint("close"), "");
  assert.equal(periodActionEndpoint("reopen"), "");
});

test("actionAvailability enforces P9.1 boarding/clear/start-draft rules", () => {
  const idle = baseState({ my: seatedMy({ present: false }) });
  assert.equal(actionAvailability("depart", idle).disabled, false);
  assert.equal(actionAvailability("clear", idle).disabled, true);
  assert.equal(actionAvailability("start_draft", idle).disabled, true);

  const boarding = boardingState({ onBoard: 15, seats: 4 });
  const state = baseState({ ...boarding, my: seatedMy() });
  assert.equal(actionAvailability("clear", state).disabled, false);
  const sd = actionAvailability("start_draft", state);
  assert.equal(sd.disabled, true);
  assert.match(sd.hint, /16/);

  const ready = baseState({ ...boardingState({ onBoard: 16 }), my: seatedMy() });
  assert.equal(actionAvailability("start_draft", ready).disabled, false);

  const voted = baseState({
    ...boardingState({ onBoard: 16 }),
    my: seatedMy(),
    my_actions: { start_draft: true },
  });
  assert.match(actionAvailability("start_draft", voted).hint, /已确认本版/);

  const drafting = baseState({ period: { status: "drafting", actions: { start_draft: { completed: true } } }, my: seatedMy() });
  assert.equal(actionAvailability("clear", drafting).disabled, true);
  assert.equal(isPeriodTerminal(drafting), false);

  const settled = baseState({ period: { status: "settled", actions: {} }, my: seatedMy() });
  assert.equal(actionAvailability("clear", settled).disabled, true);
  assert.equal(isPeriodTerminal(settled), true);
});

test("buildActionSummaries and clicker labels", () => {
  const state = baseState({ ...boardingState({ onBoard: 16 }), my: seatedMy() });
  const summaries = buildActionSummaries(state);
  assert.equal(summaries.length, 3);
  const start = summaries.find((s) => s.key === "start_draft");
  assert.equal(start.progress, "锁定名单并开始选人 2/4");
  assert.deepEqual(start.clickedIds, [11, 12]);
  const clickers = normalizeActionClickers(state.period.actions.start_draft);
  assert.equal(clickerLabel(clickers[0]), "话事人11（1 号）");
});

test("departControls: idle withdraw, boarding seated jump, non-seated substitute withdraw keeps slot", () => {
  const idle = baseState({ my: seatedMy({ present: true, seated: true, can_undepart: true }) });
  let dc = departControls(idle);
  assert.equal(dc.action, "undepart");
  assert.equal(dc.label, "撤回发车");
  assert.equal(dc.enabled, true);

  const boardingSeated = baseState({ ...boardingState(), my: seatedMy({ can_jump: true }) });
  dc = departControls(boardingSeated);
  assert.equal(dc.action, "jump");
  assert.equal(dc.label, "跳车");
  assert.equal(dc.enabled, true);
  assert.match(dc.hint, /重算在任 4 席/);

  const sub = baseState({
    ...boardingState(),
    my: seatedMy({
      player_id: 16, role: "substitute", is_substitute: true, is_formal_captain: false,
      seated: false, can_jump: false, can_undepart: true,
    }),
  });
  dc = departControls(sub);
  assert.equal(dc.action, "undepart");
  assert.equal(dc.label, "撤回顶班意愿");
  assert.equal(dc.present, true);

  const absent = baseState({ ...boardingState(), my: seatedMy({ present: false, seated: false, can_depart: true, can_jump: false, can_undepart: false }) });
  dc = departControls(absent);
  assert.equal(dc.action, "depart");
  assert.equal(dc.label, "发车");
});

test("boardControls: on_board jump, queued leave, can_board, locked", () => {
  const boarding = boardingState();
  const onBoard = boarding.period.boarding.on_board[0];
  const state = baseState({
    ...boarding,
    my: {
      ...seatedMy(),
      player_id: onBoard.player_id,
      role: "player",
      is_formal_captain: false,
      seated: false,
      is_seated_captain: false,
      on_board: true,
      can_jump: true,
      can_leave: false,
      can_board: false,
      can_click_actions: false,
    },
  });
  const bc = boardControls(state);
  assert.equal(bc.onBoard, true);
  assert.equal(bc.canJump, true);
  assert.equal(bc.canLeave, false);
  assert.equal(bc.jumpLabel, "跳车");

  const queued = boarding.period.boarding.queue[0];
  const qState = baseState({
    ...boarding,
    my: { ...state.my, player_id: queued.player_id, on_board: false, queued: true, can_jump: false, can_leave: true },
  });
  const qc = boardControls(qState);
  assert.equal(qc.queued, true);
  assert.equal(qc.canLeave, true);
  assert.equal(qc.leaveLabel, "下车");

  const newbie = baseState({
    ...boarding,
    my: { ...state.my, player_id: 999, on_board: false, queued: false, can_board: true, can_jump: false, can_leave: false },
  });
  assert.equal(boardControls(newbie).canBoard, true);
  const locked = baseState({ period: { ...boarding.period, status: "drafting" }, my: state.my });
  assert.match(boardControls(locked).hint, /名单已锁定/);
});

test("myRoleSummary uses P9.1 terminology", () => {
  const state = boardingState();
  assert.match(myRoleSummary(baseState({ ...state, my: seatedMy() })), /在任话事人/);
  assert.equal(
    myRoleSummary(
      baseState({
        period: {
          ...state.period,
          captains: [
            {
              ...state.period.captains[0],
              source: "acting",
              is_acting: true,
              replaced_player_id: 99,
              replaced_nickname: "原话事人",
            },
          ],
        },
        my: seatedMy({ present: false, seated: true, role: "substitute", is_substitute: true, source: "acting" }),
      }),
    ),
    "顶班话事人 · 1 号种子（顶替 原话事人）",
  );
  assert.equal(
    myRoleSummary(baseState({ ...state, my: seatedMy({ present: false, seated: false, role: "captain" }) })),
    "正式话事人 · 未发车",
  );
  assert.equal(
    myRoleSummary(baseState({ ...state, my: seatedMy({ present: false, seated: false, role: "substitute", is_substitute: true }) })),
    "候补话事人 · 未发车",
  );
});

test("actionResultMessage maps P9.1 actions and mid-state counts", () => {
  assert.equal(actionResultMessage("board"), "已上车");
  assert.equal(actionResultMessage("leave"), "已下车");
  assert.match(actionResultMessage("jump"), /已跳车/);
  assert.equal(actionResultMessage("undepart", true, { status: "idle" }), "已撤回发车");
  assert.match(actionResultMessage("undepart", true, { status: "boarding" }), /撤回顶班意愿/);
  assert.equal(actionResultMessage("depart", true, { status: "boarding" }), "已记录发车，系统已重算在任 4 席");
  assert.equal(actionResultMessage("depart", true, { status: "idle", period: { actions: { depart: { count: 2, required: 4 } } } }), "已记录发车（2/4），等待其他话事人");
  assert.equal(actionResultMessage("clear"), "已清车");
  const partial = { status: "boarding", period: { actions: { start_draft: { count: 1, required: 4 } } } };
  assert.equal(actionResultMessage("start_draft", true, partial), "已记录锁定名单并开始选人（1/4），等待其他话事人");
  const done = { status: "drafting", period: { actions: { start_draft: { count: 4, required: 4, completed: true } } } };
  assert.equal(actionResultMessage("start_draft", true, done), "已锁定名单并开始选人");
  const cleared = { status: "idle", period: { actions: { clear: { count: 2, required: 2, completed: true } } } };
  assert.equal(actionResultMessage("clear", true, cleared), "已清车");
  assert.equal(actionResultMessage("start_draft", false), "已记录（状态未变化）");
});

test("periodMyActionInfo for boarding onboard/queued/can_board and captain jump", () => {
  const boarding = boardingState({ onBoard: 16, queue: 1 });
  const on = boarding.period.boarding.on_board[0];
  const onState = baseState({
    ...boarding,
    my: {
      ...seatedMy(),
      player_id: on.player_id, role: "player", is_formal_captain: false, seated: false,
      is_seated_captain: false, on_board: true, can_jump: true, can_leave: false, can_click_actions: false,
    },
  });
  let info = periodMyActionInfo(onState);
  assert.equal(info.board.state, "on_board");
  assert.equal(info.board.canJump, true);
  assert.equal(info.board.jumpLabel, "跳车");

  const q = boarding.period.boarding.queue[0];
  const qState = baseState({
    ...boarding,
    my: { ...onState.my, player_id: q.player_id, on_board: false, queued: true, can_jump: false, can_leave: true },
  });
  info = periodMyActionInfo(qState);
  assert.equal(info.board.state, "queued");
  assert.equal(info.board.canLeave, true);
  assert.equal(info.board.leaveLabel, "下车");

  const emptyState = baseState({
    ...boarding,
    period: {
      ...boarding.period,
      boarding: { ...boarding.period.boarding, on_board_count: 15, on_board: pokes(15) },
    },
    my: { ...onState.my, on_board: false, queued: false, can_jump: false, can_board: true },
  });
  info = periodMyActionInfo(emptyState);
  assert.equal(info.board.state, "can_board");
  assert.equal(info.board.primaryLabel, "上车");

  const seatedState = baseState({ ...boarding, my: seatedMy() });
  const seatedInfo = periodMyActionInfo(seatedState);
  assert.equal(seatedInfo.depart.action, "jump");
  assert.equal(seatedInfo.depart.cancelLabel, "跳车");
});

test("startDraftWaitingInfo supports boarding 3/4, confirmed and incomplete states", () => {
  const state = boardingState({ onBoard: 16, epoch: 4 });
  state.period.actions.start_draft.count = 3;
  state.period.actions.start_draft.clicked_player_ids = [11, 12, 13];
  state.period.actions.start_draft.captains = state.period.actions.start_draft.captains.map((c) => ({
    ...c,
    clicked: c.player_id !== 14,
  }));
  state.my = seatedMy({ player_id: 14, seed_no: 4 });
  state.my_actions.start_draft = false;
  let info = startDraftWaitingInfo(state);
  assert.equal(info.canClick, true);
  assert.match(info.headline, /还差你/);
  assert.match(info.hint, /名单锁定/);

  state.my_actions.start_draft = true;
  state.my = seatedMy({ player_id: 11, seed_no: 1 });
  info = startDraftWaitingInfo(state);
  assert.equal(info.myClicked, true);
  assert.equal(info.canClick, false);
  assert.match(info.headline, /锁定名单并开始选人 3\/4/);

  const incomplete = boardingState({ onBoard: 15 });
  const incInfo = startDraftWaitingInfo(baseState({ ...incomplete, my: seatedMy() }));
  assert.equal(incInfo.canClick, false);
  assert.match(incInfo.hint, /16/);

  const completed = baseState({ period: { status: "drafting", actions: { start_draft: { count: 4, required: 4, completed: true, captains: [] } } } });
  assert.equal(startDraftWaitingInfo(completed).completed, true);
});

test("buildStartDraftPanel captures 4 captains, 16 pokemon, separate queue and version token", () => {
  const state = baseState({
    ...boardingState({ onBoard: 16, queue: 2, epoch: 7 }),
    my: seatedMy(),
    my_actions: { start_draft: false },
  });
  state.period.actions.start_draft.captains[0].clicked = true;
  const panel = buildStartDraftPanel(state);
  assert.equal(panel.periodId, 5);
  assert.equal(panel.draftEpoch, 7);
  assert.equal(panel.captains.length, 4);
  assert.equal(panel.pokemon.length, 16);
  assert.equal(panel.queue.length, 2);
  assert.equal(panel.complete, true);
  assert.equal(panel.canConfirm, true);
  assert.equal(panel.myClicked, false);
  assert.deepEqual(startDraftPayload(panel), { period_id: 5, draft_epoch: 7 });
  assert.equal(startDraftPayload(null), null);

  const staleFresh = baseState({ period: { ...state.period, draft_epoch: 8 } });
  assert.equal(isStartDraftPanelStale(panel, staleFresh), true);
  assert.equal(isStartDraftPanelStale(panel, baseState({ period: { ...state.period } })), false);
  assert.equal(isStartDraftPanelStale(panel, baseState({ period: { ...state.period, status: "drafting" } })), true);
  assert.equal(isStartDraftPanelStale(panel, baseState({ period: { ...state.period, id: 9 } })), true);

  const incomplete = buildStartDraftPanel(
    baseState({ ...boardingState({ onBoard: 15 }), my: seatedMy() }),
  );
  assert.equal(incomplete.complete, false);
  assert.equal(incomplete.canConfirm, false);

  state.my_actions.start_draft = true;
  assert.equal(buildStartDraftPanel(state).canConfirm, false);
});

test("sorting, fingerprint, terminal and banner helpers remain stable", () => {
  const seats = sortCaptains([captain(2, 2), captain(1, 1), captain(3, 3)]);
  assert.deepEqual(seats.map((s) => s.seed_no), [1, 2, 3]);
  const on = sortOnBoard([{ slot_no: 2, player_id: 2 }, { slot_no: 1, player_id: 1 }]);
  assert.deepEqual(on.map((r) => r.player_id), [1, 2]);
  const q = sortBySeq([{ seq: 3, player_id: 3 }, { seq: 1, player_id: 1 }]);
  assert.deepEqual(q.map((r) => r.player_id), [1, 3]);
  assert.equal(periodFingerprint({ now_ms: 1, period: { id: 1 } }), periodFingerprint({ now_ms: 2, period: { id: 1 } }));
  assert.notEqual(periodFingerprint({ period: { draft_epoch: 1 } }), periodFingerprint({ period: { draft_epoch: 2 } }));
  assert.match(seasonBanner({ status: "finished" }).text, /赛季已结束/);
  assert.equal(seasonBanner({ status: "ongoing" }), null);
});
