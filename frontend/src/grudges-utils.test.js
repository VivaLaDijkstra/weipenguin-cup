import test from "node:test";
import assert from "node:assert/strict";

import {
  GRUDGES_POLL_MS,
  encounterLoserName,
  encounterText,
  encounterWinnerName,
  fillLabel,
  grudgeCounts,
  grudgeOriginBadge,
  grudgeStatusClass,
  grudgeStatusKind,
  grudgeStatusText,
  grudgesEmptyInfo,
  grudgesFingerprint,
  grudgesSummaryText,
  isGrudgesTerminal,
  mixedFillDetail,
  originLabel,
  playerName,
} from "./grudges-utils.js";

const PLAYER_A = { player_id: 1, nickname: "甲选手" };
const PLAYER_B = { player_id: 2, nickname: "乙选手" };

function makeGrudge(overrides = {}) {
  return {
    relation_id: 10,
    player_a: PLAYER_A,
    player_b: PLAYER_B,
    origin: "mutual_rival",
    a_fill: "rival",
    b_fill: "rival",
    met: false,
    encounter_count: 0,
    periods_met: 0,
    waiting_periods: 2,
    last_period_no: null,
    last_winner_player_id: null,
    last_winner_nickname: null,
    encounters: [],
    ...overrides,
  };
}

test("origin 中文标签与填法标签", () => {
  assert.equal(originLabel("mutual_rival"), "互填宿敌");
  assert.equal(originLabel("mixed"), "混填（按宿敌）");
  assert.equal(originLabel("mutual_ally"), "互填战友");
  assert.equal(originLabel("other"), "other");
  assert.equal(originLabel(null), "未知来源");
  assert.equal(fillLabel("ally"), "战友");
  assert.equal(fillLabel("rival"), "宿敌");
  assert.equal(fillLabel(""), "");
  assert.equal(GRUDGES_POLL_MS, 5000);
});

test("playerName 昵称兜底与 origin 徽章样式", () => {
  assert.equal(playerName(PLAYER_A), "甲选手");
  assert.equal(playerName({ player_id: 5, nickname: "  " }), "玩家 #5");
  assert.equal(playerName(null), "未知玩家");
  assert.deepEqual(grudgeOriginBadge({ origin: "mutual_rival" }), {
    label: "互填宿敌",
    className: "badge badge-strong",
  });
  assert.deepEqual(grudgeOriginBadge({ origin: "mixed" }), {
    label: "混填（按宿敌）",
    className: "badge badge-warn",
  });
  assert.deepEqual(grudgeOriginBadge({ origin: "mutual_ally" }), {
    label: "互填战友",
    className: "badge badge-mine",
  });
  assert.equal(grudgeOriginBadge({ origin: "weird" }).label, "weird");
});

test("混填说明仅对 mixed 返回", () => {
  const mixed = makeGrudge({ origin: "mixed", a_fill: "rival", b_fill: "ally" });
  assert.equal(
    mixedFillDetail(mixed),
    "混填说明：甲选手 填宿敌，乙选手 填战友；按宿敌关系成立。",
  );
  assert.equal(mixedFillDetail(makeGrudge()), "");
  assert.equal(mixedFillDetail(null), "");
});

test("恩怨交手状态文案：未交手已 N 期 / 已交手第 N 期胜者次数", () => {
  assert.equal(grudgeStatusText(makeGrudge({ waiting_periods: 0 })), "未交手（已 0 期）");
  assert.equal(grudgeStatusText(makeGrudge({ waiting_periods: 2 })), "未交手（已 2 期）");
  const met = makeGrudge({
    met: true,
    encounter_count: 3,
    periods_met: 2,
    waiting_periods: 0,
    last_period_no: 3,
    last_winner_player_id: 1,
    last_winner_nickname: "甲选手",
  });
  assert.equal(grudgeStatusText(met), "已交手（第 3 期，甲选手 胜，已交手 3 次）");
  const metNoNick = makeGrudge({
    met: true,
    encounter_count: 1,
    last_period_no: 1,
    last_winner_player_id: 2,
    last_winner_nickname: null,
  });
  assert.equal(grudgeStatusText(metNoNick), "已交手（第 1 期，乙选手 胜，已交手 1 次）");
  assert.equal(grudgeStatusKind(met), "met");
  assert.equal(grudgeStatusKind(makeGrudge()), "waiting");
  assert.equal(grudgeStatusClass(met), "badge badge-mine");
  assert.equal(grudgeStatusClass(makeGrudge()), "badge badge-muted");
});

test("交手记录：胜者/负者补全与单行文案", () => {
  const grudge = makeGrudge({ met: true });
  const enc = {
    period_no: 2,
    match_id: 33,
    winner_player_id: 1,
    winner_nickname: "甲选手",
    loser_player_id: 2,
  };
  assert.equal(encounterWinnerName(enc, grudge), "甲选手");
  assert.equal(encounterLoserName(enc, grudge), "乙选手");
  assert.equal(encounterText(enc, grudge), "第 2 期 · 胜者：甲选手 · 负者：乙选手");
  const encNoWinnerNick = { ...enc, winner_nickname: null };
  assert.equal(encounterWinnerName(encNoWinnerNick, grudge), "甲选手");
  const encOutsider = { ...enc, loser_player_id: 99 };
  assert.equal(encounterLoserName(encOutsider, grudge), "玩家 #99");
});

test("统计计数与摘要文案", () => {
  const data = {
    status: "ongoing",
    settled_periods: 2,
    grudges: [
      makeGrudge({ met: true, last_period_no: 1, last_winner_nickname: "甲选手", encounter_count: 1 }),
      makeGrudge({ waiting_periods: 2 }),
    ],
    bonds: [{ relation_id: 11, player_a: PLAYER_A, player_b: PLAYER_B, origin: "mutual_ally" }],
  };
  assert.deepEqual(grudgeCounts(data), {
    grudges: 2,
    bonds: 1,
    met: 1,
    waiting: 1,
    settledPeriods: 2,
  });
  const summary = grudgesSummaryText(data);
  assert.ok(summary.includes("比赛进行中"));
  assert.ok(summary.includes("已结算 2 期"));
  assert.ok(summary.includes("恩怨局 2 组（已交手 1 / 未交手 1）"));
  assert.ok(summary.includes("羁绊 1 组"));
  assert.equal(grudgesSummaryText({ status: null, grudges: [], bonds: [] }), "");
});

test("空态：无赛季 / 有赛季但无成立关系 / 非空", () => {
  const noSeason = grudgesEmptyInfo({ status: null, settled_periods: 0, grudges: [], bonds: [] });
  assert.equal(noSeason.empty, true);
  assert.equal(noSeason.title, "赛事尚未开始");

  const noRelations = grudgesEmptyInfo({
    status: "ongoing",
    settled_periods: 1,
    grudges: [],
    bonds: [],
  });
  assert.equal(noRelations.empty, true);
  assert.equal(noRelations.title, "尚无成立关系");
  assert.ok(noRelations.text.includes("单向"));

  const onlyBonds = grudgesEmptyInfo({
    status: "ongoing",
    settled_periods: 0,
    grudges: [],
    bonds: [{ relation_id: 1 }],
  });
  assert.equal(onlyBonds.empty, false);
});

test("状态指纹与终态判断", () => {
  const a = { status: "ongoing", settled_periods: 1, grudges: [], bonds: [] };
  assert.equal(grudgesFingerprint(a), JSON.stringify(a));
  assert.notEqual(
    grudgesFingerprint(a),
    grudgesFingerprint({ ...a, settled_periods: 2 }),
  );
  assert.equal(isGrudgesTerminal(a), false);
  assert.equal(isGrudgesTerminal({ status: "finished" }), true);
  assert.equal(isGrudgesTerminal({ status: "ended_early" }), true);
  assert.equal(isGrudgesTerminal({ status: null }), false);
});
