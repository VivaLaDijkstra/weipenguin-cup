import test from "node:test";
import assert from "node:assert/strict";

import {
  DRAFT_GRACE_DEFAULT_MS,
  DRAFT_TURN_MS,
  buildDraftSlots,
  buildHonorMap,
  buildPickLock,
  buildPickPayload,
  captainNickname,
  consecutiveTurnLabel,
  countdownState,
  countdownView,
  currentCaptainName,
  currentTeam,
  draftFingerprint,
  draftPollIntervalMs,
  draftStatusLabel,
  formatTurnProgress,
  hintInfo,
  hintLabels,
  honorBadgeText,
  honorMapFingerprint,
  honorNamesFor,
  myDraftViewerStatus,
  pickErrorInfo,
  previousPickInfo,
  pickedByLabel,
  selectionModeLabel,
  serverOffset,
  sortPicks,
  samePickLock,
  sortPool,
  sortPoolByMmr,
  sortPoolForDraft,
  sortTeams,
  teamDisplayName,
  validatePickLock,
} from "./draft-utils.js";

function sampleDraft(overrides = {}) {
  return {
    server_now_ms: 1_100_000,
    grace_ms: 1500,
    version: 3,
    status: "running",
    pick_no: 3,
    round_no: 1,
    current_captain_id: 21,
    turn_started_at_ms: 1_040_000,
    turn_void_at_ms: 1_101_500,
    pick_order: [1, 2, 3, 4, 4, 3, 2, 1, 1, 2, 3, 4, 4, 3, 2, 1],
    teams: [
      {
        team_id: 13,
        seed_no: 3,
        captain_id: 23,
        captain: { player_id: 23, nickname: "三号队长", sp: 42, intro: "" },
        team_sp: null,
        picks: [],
      },
      {
        team_id: 11,
        seed_no: 1,
        captain_id: 21,
        captain: { player_id: 21, nickname: "一号队长", sp: 30, intro: "" },
        team_sp: null,
        picks: [{ pick_no: 1, nickname: "宝可梦甲", sp: 50, selection_mode: "manual" }],
      },
    ],
    pool: [
      { player_id: 101, slot_no: 2, nickname: "宝可梦乙", sp: 48, positions: [1, 2], picked: false, picked_by: null, picked_by_seed: null, picked_at_pick_no: null, hints: ["nuofu"] },
      { player_id: 100, slot_no: 1, nickname: "宝可梦甲", sp: 50, positions: [3], picked: true, picked_by: 21, picked_by_seed: 1, picked_at_pick_no: 1, hints: [] },
    ],
    can_pick: true,
    my_team_seed: 1,
    period_status: "drafting",
    ...overrides,
  };
}

test("hintLabels 映射五种选人称号中文标签", () => {
  assert.deepEqual(hintLabels(["nuofu", "mianzi", "tuojiadaikou", "baobanhunyin", "dajiehe"]), [
    "懦夫 −3",
    "都给我个面子 −3",
    "拖家带口 +1",
    "包办婚姻 +3",
    "世纪特么大和解 0",
  ]);
  assert.equal(hintInfo("nuofu").desc, "选了宿敌");
  assert.equal(hintInfo("dajiehe").desc, "池里最后一张且是宿敌");
  assert.deepEqual(hintLabels([]), []);
  assert.deepEqual(hintLabels(null), []);
  assert.deepEqual(hintLabels(["unknown_code"]), ["unknown_code"]);
  assert.deepEqual(hintInfo(null), { label: "", desc: "" });
});

test("consecutiveTurnLabel：连选 1/2、2/2 与普通手次", () => {
  const snake = { pick_order: [1,2,3,4,4,3,2,1,1,2,3,4,4,3,2,1] };
  assert.equal(consecutiveTurnLabel({ ...snake, pick_no: 8 }), "连选 1/2");
  assert.equal(consecutiveTurnLabel({ ...snake, pick_no: 9 }), "连选 2/2");
  assert.equal(consecutiveTurnLabel({ ...snake, pick_no: 4 }), "连选 1/2");
  assert.equal(consecutiveTurnLabel({ ...snake, pick_no: 5 }), "连选 2/2");
  assert.equal(consecutiveTurnLabel({ ...snake, pick_no: 1 }), "");
  assert.equal(consecutiveTurnLabel({ ...snake, pick_no: 2 }), "");
  assert.equal(consecutiveTurnLabel(null), "");
});

test("draftStatusLabel / selectionModeLabel / formatTurnProgress", () => {
  assert.equal(draftStatusLabel("idle"), "选人尚未开始");
  assert.equal(draftStatusLabel("running"), "选人中");
  assert.equal(draftStatusLabel("done"), "选人完成");
  assert.equal(selectionModeLabel("manual"), "手动");
  assert.equal(selectionModeLabel("auto_timeout"), "超时自动");
  assert.equal(formatTurnProgress({ status: "running", pick_no: 3, round_no: 1, pick_order: new Array(16).fill(1) }), "第 3/16 手 · 第 1 轮");
  assert.equal(formatTurnProgress({ status: "done", pick_no: 17 }), "16/16 手已完成");
  assert.equal(formatTurnProgress({ status: "idle", pick_no: null }), "");
});

test("serverOffset 按 server_now_ms - Date.now() 计算", () => {
  assert.equal(serverOffset(1_000_000, 999_000), 1000);
  assert.equal(serverOffset(1_000_000, 1_001_000), -1000);
  assert.equal(serverOffset(null, 1000), 0);
  assert.equal(serverOffset("bad", 1000), 0);
});

test("countdownState：普通倒计时、宽限段、超时与 offset 校正", () => {
  const started = 1_000_000;
  const grace = DRAFT_GRACE_DEFAULT_MS;
  const voidAt = started + DRAFT_TURN_MS + grace;

  // 开局：60 秒
  const start = countdownState({
    nowLocalMs: 500_000,
    offsetMs: 500_000,
    turnStartedAtMs: started,
    turnVoidAtMs: voidAt,
    graceMs: grace,
  });
  assert.equal(start.phase, "normal");
  assert.equal(start.seconds, 60);
  assert.equal(start.text, "剩余 60 秒");

  // 中途：剩 30 秒（本地时钟 + offset 校准）
  const mid = countdownState({
    nowLocalMs: 1_030_000 - 500_000,
    offsetMs: 500_000,
    turnStartedAtMs: started,
    turnVoidAtMs: voidAt,
    graceMs: grace,
  });
  assert.equal(mid.phase, "normal");
  assert.equal(mid.seconds, 30);
  assert.equal(mid.text, "剩余 30 秒");
  assert.equal(mid.serverNowMs, 1_030_000);

  // 恰好 60s：进入宽限段，仍可点
  const graceStart = countdownState({
    nowLocalMs: 1_060_000,
    offsetMs: 0,
    turnStartedAtMs: started,
    turnVoidAtMs: voidAt,
    graceMs: grace,
  });
  assert.equal(graceStart.phase, "grace");
  assert.match(graceStart.text, /宽限/);
  assert.ok(graceStart.seconds >= 1);

  // 宽限最后 0.5 秒
  const graceEnd = countdownState({
    nowLocalMs: 1_061_000,
    offsetMs: 0,
    turnStartedAtMs: started,
    turnVoidAtMs: voidAt,
    graceMs: grace,
  });
  assert.equal(graceEnd.phase, "grace");
  assert.equal(graceEnd.seconds, 1);

  // 恰好等于 void_at：仍按时，显示截止时刻可点提示（strict > 才 expired）
  const atDeadline = countdownState({
    nowLocalMs: voidAt,
    offsetMs: 0,
    turnStartedAtMs: started,
    turnVoidAtMs: voidAt,
    graceMs: grace,
  });
  assert.equal(atDeadline.phase, "deadline");
  assert.match(atDeadline.text, /仍可确认/);
  assert.equal(atDeadline.seconds, 0);

  // 超过 void_at：超时
  const expired = countdownState({
    nowLocalMs: voidAt + 1,
    offsetMs: 0,
    turnStartedAtMs: started,
    turnVoidAtMs: voidAt,
    graceMs: grace,
  });
  assert.equal(expired.phase, "expired");
  assert.equal(expired.text, "超时，等待让位…");
  assert.equal(expired.seconds, 0);

  const expiredAfter = countdownState({
    nowLocalMs: voidAt + 5000,
    offsetMs: 0,
    turnStartedAtMs: started,
    turnVoidAtMs: voidAt,
    graceMs: grace,
  });
  assert.equal(expiredAfter.phase, "expired");

  // 无有效时间戳
  const none = countdownState({ turnStartedAtMs: null, turnVoidAtMs: null });
  assert.equal(none.phase, "none");
  assert.equal(none.text, "");
});

test("countdownState：grace_ms=0 时到 60 秒即超时", () => {
  const started = 2_000_000;
  const voidAt = started + DRAFT_TURN_MS;
  const justBefore = countdownState({
    nowLocalMs: voidAt - 1,
    offsetMs: 0,
    turnStartedAtMs: started,
    turnVoidAtMs: voidAt,
    graceMs: 0,
  });
  assert.equal(justBefore.phase, "normal");
  assert.equal(justBefore.seconds, 1);

  const atVoid = countdownState({
    nowLocalMs: voidAt,
    offsetMs: 0,
    turnStartedAtMs: started,
    turnVoidAtMs: voidAt,
    graceMs: 0,
  });
  assert.equal(atVoid.phase, "deadline");
  const afterVoid = countdownState({
    nowLocalMs: voidAt + 1,
    offsetMs: 0,
    turnStartedAtMs: started,
    turnVoidAtMs: voidAt,
    graceMs: 0,
  });
  assert.equal(afterVoid.phase, "expired");
});

test("countdownState：本机时钟偏差由 offset 抵消", () => {
  const started = 1_000_000;
  const voidAt = started + DRAFT_TURN_MS + 1500;
  // 本机慢 10 秒：本地 500_000 实际服务端 1_010_000，应剩 50 秒
  const state = countdownState({
    nowLocalMs: 500_000,
    offsetMs: 510_000,
    turnStartedAtMs: started,
    turnVoidAtMs: voidAt,
    graceMs: 1500,
  });
  assert.equal(state.phase, "normal");
  assert.equal(state.seconds, 50);
});

test("draftPollIntervalMs：当前话事人 1s、其他 2s、done 停止", () => {
  const running = sampleDraft();
  assert.equal(draftPollIntervalMs(running, 21), 1000); // can_pick true
  const otherView = sampleDraft({ can_pick: false });
  assert.equal(draftPollIntervalMs(otherView, 21), 1000); // viewer 是 current_captain_id
  assert.equal(draftPollIntervalMs(otherView, 22), 2000);
  assert.equal(draftPollIntervalMs(otherView, null), 2000);
  assert.equal(draftPollIntervalMs({ status: "done" }, 21), 0);
  assert.equal(draftPollIntervalMs({ status: "idle", period_status: "boarding" }, 21), 2000);
  assert.equal(draftPollIntervalMs({ status: "idle", period_status: "settled" }, 21), 0);
});

test("排序：队伍按 seed_no、候选池按 slot_no、picks 按 pick_no，不改原数组", () => {
  const draft = sampleDraft();
  const teams = sortTeams(draft.teams);
  assert.deepEqual(teams.map((t) => t.seed_no), [1, 3]);
  assert.deepEqual(draft.teams.map((t) => t.seed_no), [3, 1]);

  const pool = sortPool(draft.pool);
  assert.deepEqual(pool.map((p) => p.slot_no), [1, 2]);
  assert.deepEqual(draft.pool.map((p) => p.slot_no), [2, 1]);

  assert.deepEqual(
    sortPicks([
      { pick_no: 8 },
      { pick_no: 2 },
      { pick_no: 5 },
    ]).map((p) => p.pick_no),
    [2, 5, 8],
  );
});

test("currentTeam / currentCaptainName / teamDisplayName / captainNickname", () => {
  const draft = sampleDraft();
  const team = currentTeam(draft);
  assert.equal(team.seed_no, 1);
  assert.equal(currentCaptainName(draft), "一号队长");
  assert.equal(teamDisplayName(team), "一号队长队");
  assert.equal(captainNickname({ captain_id: 99, captain: null }), "玩家 #99");

  const idle = { status: "idle", current_captain_id: null, teams: [] };
  assert.equal(currentTeam(idle), null);
  assert.equal(currentCaptainName(idle), "");
});

test("pickedByLabel 显示归属队伍与手次", () => {
  const teams = sampleDraft().teams;
  const picked = sampleDraft().pool[1];
  assert.equal(pickedByLabel(picked, teams), "已被 一号队长队 · 第 1 手选走");
  assert.equal(pickedByLabel(sampleDraft().pool[0], teams), "");
  const fallback = pickedByLabel(
    { picked: true, picked_by: 23, picked_by_seed: null, picked_at_pick_no: 7 },
    teams,
  );
  assert.equal(fallback, "已被 三号队长队 · 第 7 手选走");
});

test("pickErrorInfo：409 需刷新、429 防连点、403 提示轮次", () => {
  const stale = pickErrorInfo({ status: 409, code: "stale_version", message: "选人状态已更新，请刷新后重试" });
  assert.equal(stale.refresh, true);
  assert.match(stale.message, /状态已刷新，请重新选择/);

  for (const code of ["voided", "state_conflict"]) {
    const info = pickErrorInfo({ status: 409, code, message: "冲突" });
    assert.equal(info.refresh, true);
    assert.match(info.message, /状态已刷新，请重新选择/);
  }

  const limited = pickErrorInfo({ status: 429, code: "rate_limited", message: "操作过于频繁，请稍后再试" });
  assert.equal(limited.refresh, false);
  assert.match(limited.message, /请勿连点/);

  const forbidden = pickErrorInfo({ status: 403, code: "forbidden", message: "当前不是你的选人轮次" });
  assert.equal(forbidden.refresh, false);
  assert.match(forbidden.message, /轮次/);

  const forbiddenOther = pickErrorInfo({ status: 403, code: "forbidden", message: "无权限" });
  assert.match(forbiddenOther.message, /轮次/);

  const already = pickErrorInfo({ status: 400, code: "already_picked", message: "该宝可梦已被选走" });
  assert.equal(already.refresh, false);
  assert.equal(already.message, "该宝可梦已被选走");
});

test("draftFingerprint 忽略 server_now_ms 与写响应附加字段", () => {
  const a = sampleDraft();
  const b = { ...sampleDraft(), server_now_ms: 9_999_999, ok: true, action: "pick", changed: true };
  assert.equal(draftFingerprint(a), draftFingerprint(b));

  const c = sampleDraft({ version: 4 });
  assert.notEqual(draftFingerprint(a), draftFingerprint(c));
  assert.equal(draftFingerprint(null), "");
});

test("draft-utils 复用荣誉标识 helper（与 /period 同口径）", () => {
  const payload = {
    status: "official",
    honors: [
      { name: "领头鹅", vacant: false, players: [{ player_id: 101 }, { player_id: 102 }] },
      { name: "当期 MVP", vacant: false, players: [{ player_id: 101 }] },
      { name: "复仇者", vacant: true, players: [{ player_id: 102 }] },
    ],
  };
  const map = buildHonorMap(payload);
  assert.deepEqual(honorNamesFor(map, 101), ["领头鹅", "当期 MVP"]);
  assert.deepEqual(honorNamesFor(map, 102), ["领头鹅"]);
  assert.equal(honorBadgeText("领头鹅"), "荣誉 · 领头鹅");
  assert.equal(honorMapFingerprint(map), "101:领头鹅/当期 MVP|102:领头鹅");

  assert.equal(buildHonorMap({ status: "pending", honors: [{ name: "领头鹅", vacant: false, players: [{ player_id: 101 }] }] }).size, 0);
  assert.equal(buildHonorMap(null).size, 0);
});

test("sortPoolByMmr / sortPoolForDraft：MMR 排序、同分 slot 兜底、默认稳定", () => {
  const pool = [
    { player_id: 1, slot_no: 2, mmr: 5000 },
    { player_id: 2, slot_no: 1, mmr: 5200 },
    { player_id: 3, slot_no: 3, mmr: 5000 },
    { player_id: 4, slot_no: 4 },
  ];
  assert.deepEqual(sortPoolByMmr(pool, "desc").map((p) => p.player_id), [2, 1, 3, 4]);
  assert.deepEqual(sortPoolByMmr(pool, "asc").map((p) => p.player_id), [4, 1, 3, 2]);
  assert.deepEqual(sortPoolForDraft(pool).map((p) => p.player_id), [2, 1, 3, 4]);
  assert.deepEqual(sortPoolForDraft(pool, { sortKey: "mmr", sortDir: "desc" }).map((p) => p.player_id), [2, 1, 3, 4]);
  assert.deepEqual(pool.map((p) => p.player_id), [1, 2, 3, 4]);
});

test("countdownView：普通/宽限/截止/超时展示并与 canConfirm 一致", () => {
  const started = 1_000_000;
  const voidAt = started + DRAFT_TURN_MS + 1500;
  const normal = countdownView(
    countdownState({ nowLocalMs: started + 12_000, turnStartedAtMs: started, turnVoidAtMs: voidAt, graceMs: 1500 }),
  );
  assert.equal(normal.phase, "normal");
  assert.equal(normal.stickyText, "00:48");
  assert.equal(normal.canConfirm, true);
  assert.equal(countdownView(countdownState({ turnStartedAtMs: null, turnVoidAtMs: null })).canConfirm, false);

  const grace = countdownView(
    countdownState({ nowLocalMs: started + 61_000, turnStartedAtMs: started, turnVoidAtMs: voidAt, graceMs: 1500 }),
  );
  assert.equal(grace.phase, "grace");
  assert.equal(grace.stickyText, "0.5s");
  assert.equal(grace.statusText, "宽限 · 仍可确认");
  assert.equal(grace.canConfirm, true);

  const deadline = countdownView(
    countdownState({ nowLocalMs: voidAt, turnStartedAtMs: started, turnVoidAtMs: voidAt, graceMs: 1500 }),
  );
  assert.equal(deadline.phase, "deadline");
  assert.equal(deadline.stickyText, "00:00");
  assert.equal(deadline.canConfirm, true);

  const expired = countdownView(
    countdownState({ nowLocalMs: voidAt + 1, turnStartedAtMs: started, turnVoidAtMs: voidAt, graceMs: 1500 }),
  );
  assert.equal(expired.phase, "expired");
  assert.equal(expired.canConfirm, false);
  assert.equal(expired.stickyText, "超时");
});

test("buildDraftSlots：16 空位/蛇形映射/让位后重算/每队恰好4格", () => {
  const SNAKE = [1, 2, 3, 4, 4, 3, 2, 1, 1, 2, 3, 4, 4, 3, 2, 1];
  const teams = [1, 2, 3, 4].map((seed) => ({
    seed_no: seed,
    captain_id: seed * 10,
    captain: { player_id: seed * 10, nickname: `队${seed}` },
    picks: [],
  }));
  const opening = buildDraftSlots({ status: "running", pick_no: 1, pick_order: SNAKE, teams, pool: [] }, 1);
  assert.equal(opening.rows.length, 4);
  assert.equal(opening.rows.every((r) => r.cells.length === 4), true);
  assert.equal(opening.rows.flatMap((r) => r.cells).filter((c) => c.filled).length, 0);
  assert.equal(opening.rows.flatMap((r) => r.cells).filter((c) => c.pick_no !== null).length, 16);
  assert.deepEqual(opening.rounds.map((r) => r.direction), ["↓", "↑", "↓", "↑"]);
  // pick 8/9 both seed 1; consecutive marker on pick 8 next and pick 9 prev
  const seed1Cells = opening.rows.find((r) => r.seed_no === 1).cells;
  assert.equal(seed1Cells[1].pick_no, 8);
  assert.equal(seed1Cells[1].consecutive_next, true);
  assert.equal(seed1Cells[2].pick_no, 9);
  assert.equal(seed1Cells[2].consecutive_prev, true);

  // Swap order at 4: seed 3 takes pick4 and seed 4 moves to pick6
  const swapped = [1, 2, 3, 3, 4, 4, 2, 1, 1, 2, 3, 4, 4, 3, 2, 1];
  const picks = [
    { pick_no: 1, player_id: 101, nickname: "阿树" },
    { pick_no: 2, player_id: 102, nickname: "骑鹅" },
    { pick_no: 3, player_id: 103, nickname: "睡觉" },
    { pick_no: 4, player_id: 104, nickname: "可乐" },
  ];
  const after = buildDraftSlots(
    {
      status: "running",
      pick_no: 4,
      pick_order: swapped,
      teams: teams.map((t) => ({ ...t, picks: picks.filter((p) => Math.ceil(p.pick_no / 4) === 1) })),
      pool: [],
    },
    2,
  );
  const seed3 = after.rows.find((r) => r.seed_no === 3);
  const seed4 = after.rows.find((r) => r.seed_no === 4);
  // seed3 got picks 3 and 4; seed4's next hands are picks 5 and 6
  assert.deepEqual(seed3.cells.filter((c) => c.filled).map((c) => c.pick_no), [3, 4]);
  assert.equal(seed3.cells.some((c) => c.pick_no === 4 && c.is_current), true);
  assert.deepEqual(seed4.cells.slice(0, 2).map((c) => c.pick_no), [5, 6]);
  assert.equal(after.rows.find((r) => r.seed_no === 2).is_mine, true);
});

test("buildPickLock / validatePickLock / buildPickPayload：锁与失效原因", () => {
  const data = {
    period_id: 7,
    pick_no: 8,
    version: 5,
    current_captain_id: 21,
    status: "running",
    can_pick: true,
    pool: [{ player_id: 101, picked: false }],
  };
  const entry = data.pool[0];
  const lock = buildPickLock(data, entry);
  assert.deepEqual(lock, {
    period_id: 7,
    pick_no: 8,
    version: 5,
    player_id: 101,
    current_captain_id: 21,
  });
  assert.equal(samePickLock(lock, buildPickLock({ ...data }, entry)), true);
  assert.deepEqual(validatePickLock(lock, data), { valid: true, reason: "" });
  assert.equal(validatePickLock(lock, data, { expired: true }).reason, "expired");
  assert.equal(validatePickLock(lock, { ...data, version: 6 }).reason, "stale");
  assert.equal(validatePickLock(lock, { ...data, can_pick: false }).reason, "not_allowed");
  assert.equal(validatePickLock(lock, { ...data, pool: [{ player_id: 101, picked: true }] }).reason, "unavailable");
  assert.deepEqual(buildPickPayload(lock), { pick_no: 8, player_id: 101, version: 5 });
});

test("myDraftViewerStatus / previousPickInfo：队长/被选/待选/未上车/游客与上一手", () => {
  const teams = [
    {
      seed_no: 1,
      captain_id: 21,
      captain: { player_id: 21, nickname: "铅笔" },
      picks: [{ pick_no: 1, player_id: 101, nickname: "阿树", selection_mode: "manual", sp: 30 }],
    },
    {
      seed_no: 2,
      captain_id: 22,
      captain: { player_id: 22, nickname: "蓝胖" },
      picks: [{ pick_no: 2, player_id: 102, nickname: "小熊猫", selection_mode: "auto_timeout", sp: 40 }],
    },
  ];
  const data = {
    status: "running",
    my_team_seed: 1,
    teams,
    pool: [
      { player_id: 101, nickname: "阿树", picked: true },
      { player_id: 103, nickname: "路人", picked: false },
    ],
  };
  assert.equal(myDraftViewerStatus(data, null).state, "guest");
  assert.equal(myDraftViewerStatus(data, 21).state, "captain");
  assert.equal(myDraftViewerStatus(data, 21).headline, "你的队伍：铅笔队");
  assert.equal(myDraftViewerStatus(data, 101).state, "picked");
  assert.match(myDraftViewerStatus(data, 101).headline, /铅笔队在第 1 手选了你/);
  assert.equal(myDraftViewerStatus(data, 103).state, "waiting");
  assert.equal(myDraftViewerStatus(data, 999).state, "not_in_pool");
  assert.equal(myDraftViewerStatus(data, 999).headline, "你这期没上车");

  const prev = previousPickInfo(data);
  assert.equal(prev.pick_no, 2);
  assert.equal(prev.nickname, "小熊猫");
  assert.equal(prev.captain_name, "蓝胖");
  assert.equal(previousPickInfo({ teams: [] }), null);
});
