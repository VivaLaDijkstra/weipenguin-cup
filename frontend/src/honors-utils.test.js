import test from "node:test";
import assert from "node:assert/strict";

import {
  HALL_OF_FAME_DEFS,
  HALL_OF_FAME_ORDER,
  HONORS_POLL_MS,
  HONOR_DEFS,
  HONOR_ORDER,
  formatHonorNumber,
  hallHonorMeta,
  hallOfFameState,
  historyRecordSummary,
  honorDescription,
  honorMeta,
  honorName,
  honorsApiPath,
  honorsApiQuery,
  honorsEmptyInfo,
  honorsFingerprint,
  honorsMetaLines,
  honorsNoticeInfo,
  honorsPageUrl,
  honorsPeriodLabel,
  honorsPeriodOptions,
  honorRankNote,
  honorRankingLines,
  honorSummaryLine,
  honorValueText,
  honorWinnerNames,
  honorTieNote,
  isHonorsTerminal,
  normalizeHallEntry,
  normalizeHonorEntry,
  normalizePeriod,
  parseHonorsQuery,
  periodFilterLabel,
  sortHallEntries,
  sortHonors,
} from "./honors-utils.js";

function makeData(overrides = {}) {
  return {
    season: { id: 1, name: "S1", status: "ongoing", periods_total: 4 },
    period_filter: "all",
    scope: "all",
    period: null,
    latest_period: { id: 1, period_no: 1, status: "settled" },
    latest_settled_period: { id: 1, period_no: 1, status: "settled" },
    status: "official",
    has_settled: true,
    settled_periods: 1,
    honors: [],
    history: [],
    hall_of_fame: { available: false, ended_early: false, message: null, entries: [] },
    generated_at: "2026-12-23T12:30:00+00:00",
    ...overrides,
  };
}

function scalarHonor(overrides = {}) {
  return {
    code: "captain_king",
    name: "话事之王",
    description: "截至本期的赛季累计话事人 track 最高",
    scope: "cumulative",
    metric: "captain_track",
    value_unit: "分",
    period_no: 1,
    period_id: 7,
    vacant: false,
    tied: true,
    shared_rank: 1,
    players: [
      { player_id: 1, nickname: "甲", rank: 1, value: 11, value_label: "话事人 track 11 分", tied: true },
      { player_id: 2, nickname: "乙", rank: 1, value: 11, value_label: "话事人 track 11 分", tied: true },
    ],
    pairs: [],
    ranking: [
      { player_id: 1, nickname: "甲", rank: 1, value: 11, value_label: "话事人 track 11 分", tied: true },
      { player_id: 2, nickname: "乙", rank: 1, value: 11, value_label: "话事人 track 11 分", tied: true },
      { player_id: 3, nickname: "丙", rank: 3, value: 8, value_label: "话事人 track 8 分", tied: false },
    ],
    note: null,
    ...overrides,
  };
}

function pairHonor(overrides = {}) {
  return {
    code: "best_bond",
    name: "最强羁绊",
    description: "共同获胜局数最多的羁绊组合，按双方与场次去重",
    scope: "season",
    metric: "bond_wins",
    value_unit: "局",
    period_no: null,
    period_id: null,
    vacant: false,
    tied: false,
    shared_rank: 1,
    players: [
      { player_id: 1, nickname: "甲", rank: 1, value: 2, value_label: "共同获胜 2 局", tied: false, partner_id: 2, partner_nickname: "乙" },
      { player_id: 2, nickname: "乙", rank: 1, value: 2, value_label: "共同获胜 2 局", tied: false, partner_id: 1, partner_nickname: "甲" },
    ],
    pairs: [
      {
        rank: 1,
        value: 2,
        value_label: "共同获胜 2 局",
        tied: false,
        players: [
          { player_id: 1, nickname: "甲", rank: 1, value: 2, value_label: "共同获胜 2 局", tied: false, partner_id: 2, partner_nickname: "乙" },
          { player_id: 2, nickname: "乙", rank: 1, value: 2, value_label: "共同获胜 2 局", tied: false, partner_id: 1, partner_nickname: "甲" },
        ],
      },
    ],
    ranking: [
      {
        rank: 1,
        value: 2,
        value_label: "共同获胜 2 局",
        tied: false,
        players: [
          { player_id: 1, nickname: "甲", rank: 1, value: 2, value_label: "共同获胜 2 局", tied: false },
          { player_id: 2, nickname: "乙", rank: 1, value: 2, value_label: "共同获胜 2 局", tied: false },
        ],
      },
      {
        rank: 2,
        value: 1,
        value_label: "共同获胜 1 局",
        tied: false,
        players: [
          { player_id: 1, nickname: "甲", rank: 2, value: 1, value_label: "共同获胜 1 局", tied: false },
          { player_id: 3, nickname: "丙", rank: 2, value: 1, value_label: "共同获胜 1 局", tied: false },
        ],
      },
    ],
    note: null,
    ...overrides,
  };
}

test("honor 元数据与固定展示顺序", () => {
  assert.equal(HONORS_POLL_MS, 5000);
  assert.deepEqual(
    HONOR_DEFS.map((item) => item.code),
    HONOR_ORDER,
  );
  assert.deepEqual(
    HONOR_DEFS.map((item) => item.name),
    ["领头鹅", "话事之王", "最强宝可梦", "卫冕冠军", "当期 MVP", "复仇者"],
  );
  assert.deepEqual(
    HALL_OF_FAME_DEFS.map((item) => item.code),
    HALL_OF_FAME_ORDER,
  );
  assert.deepEqual(
    HALL_OF_FAME_DEFS.map((item) => item.name),
    ["传奇话事人", "宝可梦大师", "冠军收割机", "宿敌终结者", "最强羁绊", "伯乐"],
  );
  assert.equal(honorMeta("leader_goose").name, "领头鹅");
  assert.ok(honorMeta("leader_goose").description.includes("总榜"));
  assert.ok(honorMeta("period_mvp").description.includes("老六"));
  assert.equal(hallHonorMeta("talent_scout").name, "伯乐");
  assert.equal(hallHonorMeta("best_bond").valueUnit, "局");
  assert.equal(honorMeta("unknown").name, "unknown");
  assert.equal(hallHonorMeta("unknown").name, "unknown");
  assert.equal(honorName("avenger"), "复仇者");
  assert.equal(honorName("legend_captain"), "传奇话事人");
  assert.equal(honorName("xxx", "回退名"), "回退名");
  assert.ok(honorDescription("best_bond").includes("去重"));
});

test("荣誉排序：固定顺序优先、未知项保持原序排在末尾", () => {
  const sorted = sortHonors([
    { code: "avenger" },
    { code: "custom_a" },
    { code: "leader_goose" },
    { code: "period_mvp" },
    { code: "custom_b" },
  ]);
  assert.deepEqual(
    sorted.map((item) => item.code),
    ["leader_goose", "period_mvp", "avenger", "custom_a", "custom_b"],
  );
  assert.deepEqual(sortHonors(null), []);
  const hallSorted = sortHallEntries([
    { code: "talent_scout" },
    { code: "legend_captain" },
    { code: "other" },
  ]);
  assert.deepEqual(
    hallSorted.map((item) => item.code),
    ["legend_captain", "talent_scout", "other"],
  );
});

test("数值格式化与各 honor 中文值文案（负分照实）", () => {
  assert.equal(formatHonorNumber(-5), "-5");
  assert.equal(formatHonorNumber(11), "11");
  assert.equal(formatHonorNumber(1.234), "1.23");
  assert.equal(formatHonorNumber(null), "—");
  assert.equal(formatHonorNumber(undefined), "—");
  assert.equal(formatHonorNumber("abc"), "—");
  assert.equal(honorValueText("leader_goose", 16), "总分 16 分");
  assert.equal(honorValueText("leader_goose", -5), "总分 -5 分");
  assert.equal(honorValueText("captain_king", 11), "话事人 track 11 分");
  assert.equal(honorValueText("strongest_pokemon", 13), "宝可梦 track 13 分");
  assert.equal(honorValueText("defending_champion", 1), "夺冠 ×1");
  assert.equal(honorValueText("period_mvp", 4), "本期积分 4 分");
  assert.equal(honorValueText("avenger", 2), "手刃 2 次");
  assert.equal(honorValueText("legend_captain", 16), "话事人 track 16 分");
  assert.equal(honorValueText("pokemon_master", 15), "宝可梦 track 15 分");
  assert.equal(honorValueText("champion_harvester", 2), "夺冠 2 次");
  assert.equal(honorValueText("nemesis_finisher", 2), "手刃 2 次");
  assert.equal(honorValueText("best_bond", 2), "共同获胜 2 局");
  assert.equal(honorValueText("talent_scout", 5), "带出 5 位不同宝可梦");
  assert.equal(honorValueText("leader_goose", null), "");
  assert.equal(honorValueText("other", 3), "3");
});

test("normalizeHonorEntry：补齐元数据、名次、并列与空榜", () => {
  const normalized = normalizeHonorEntry(scalarHonor());
  assert.equal(normalized.code, "captain_king");
  assert.equal(normalized.name, "话事之王");
  assert.equal(normalized.scopeLabel, "截至本期累计");
  assert.equal(normalized.isPair, false);
  assert.equal(normalized.vacant, false);
  assert.equal(normalized.tied, true);
  assert.equal(normalized.shared_rank, 1);
  assert.equal(normalized.period_no, 1);
  assert.equal(normalized.players.length, 2);
  assert.equal(normalized.ranking.length, 3);
  assert.equal(normalized.ranking[2].rank, 3);

  const vacant = normalizeHonorEntry({
    code: "avenger",
    vacant: true,
    players: [],
    ranking: [],
    note: "本期尚无手刃记录（至少发生一次才颁发）",
    period_no: 2,
  });
  assert.equal(vacant.vacant, true);
  assert.equal(vacant.tied, false);
  assert.equal(vacant.shared_rank, null);
  assert.equal(vacant.name, "复仇者");
  assert.equal(vacant.scopeLabel, "本期分榜");
  assert.equal(vacant.note, "本期尚无手刃记录（至少发生一次才颁发）");
  assert.deepEqual(vacant.players, []);

  // Raw payload without ranking/players but with players only: ranking derived.
  const partial = normalizeHonorEntry({
    code: "leader_goose",
    players: [{ player_id: 9, nickname: "丁", value: 7 }],
  });
  assert.equal(partial.ranking.length, 1);
  assert.equal(partial.players[0].value_label, "总分 7 分");
  assert.equal(partial.tied, false);

  assert.equal(normalizeHonorEntry(null), null);
});

test("normalizeHonorEntry：最强羁绊 pairs 归一化与 partner 回退", () => {
  const raw = pairHonor();
  const normalized = normalizeHonorEntry(raw, { hall: true });
  assert.equal(normalized.isPair, true);
  assert.equal(normalized.name, "最强羁绊");
  assert.equal(normalized.scopeLabel, "赛季荣誉");
  assert.equal(normalized.pairs.length, 1);
  assert.equal(normalized.pairs[0].players.length, 2);
  assert.equal(normalized.players.length, 2);
  assert.equal(normalized.ranking.length, 2);
  assert.equal(normalized.ranking[1].rank, 2);
  assert.equal(normalized.ranking[1].players[0].value_label, "共同获胜 1 局");

  // No pairs array: derive from flat players carrying partner_id.
  const derived = normalizeHallEntry({
    code: "best_bond",
    players: raw.players,
    ranking: [],
  });
  assert.equal(derived.isPair, true);
  assert.equal(derived.pairs.length, 1);
  assert.deepEqual(
    derived.pairs[0].players.map((p) => p.player_id),
    [1, 2],
  );
  assert.equal(derived.vacant, false);

  // Vacant best_bond.
  const vacantPair = normalizeHallEntry({
    code: "best_bond",
    vacant: true,
    players: [],
    pairs: [],
    ranking: [],
    note: "赛季无共同获胜的羁绊组合",
  });
  assert.equal(vacantPair.vacant, true);
  assert.equal(vacantPair.isPair, true);
  assert.equal(vacantPair.tied, false);
});

test("并列共享与跳位文案（honorRankNote / honorTieNote）", () => {
  const tied = normalizeHonorEntry(scalarHonor());
  const note = honorRankNote(tied);
  assert.ok(note.includes("并列共享第 1 名"));
  assert.ok(note.includes("2 人并列"));
  assert.ok(note.includes("1、1、3"));
  assert.equal(honorTieNote(tied), note);

  const solo = normalizeHonorEntry(
    scalarHonor({
      tied: false,
      players: [scalarHonor().players[0]],
      ranking: [scalarHonor().ranking[0]],
    }),
  );
  assert.equal(honorRankNote(solo), "独占第 1 名");

  const champion = normalizeHonorEntry({
    code: "defending_champion",
    tied: true,
    players: Array.from({ length: 5 }, (_, i) => ({
      player_id: i + 1,
      nickname: `队员${i + 1}`,
      value: 1,
      rank: 1,
    })),
    ranking: [],
  });
  assert.ok(honorRankNote(champion).includes("5 人并列"));

  const pairTied = normalizeHallEntry(
    pairHonor({
      tied: true,
      pairs: [
        pairHonor().pairs[0],
        {
          ...pairHonor().pairs[0],
          players: [
            { player_id: 3, nickname: "丙", rank: 1, value: 2, value_label: "共同获胜 2 局" },
            { player_id: 4, nickname: "丁", rank: 1, value: 2, value_label: "共同获胜 2 局" },
          ],
        },
      ],
    }),
  );
  assert.ok(honorRankNote(pairTied).includes("2 组并列"));

  const vacant = normalizeHonorEntry({ code: "avenger", vacant: true });
  assert.equal(honorRankNote(vacant), "空缺（暂无记录）");
});

test("完整名次行与获奖者文本", () => {
  const tied = normalizeHonorEntry(scalarHonor());
  assert.deepEqual(honorRankingLines(tied), [
    "#1 甲 · 话事人 track 11 分",
    "#1 乙 · 话事人 track 11 分",
    "#3 丙 · 话事人 track 8 分",
  ]);
  assert.deepEqual(honorRankingLines(tied, { limit: 2 }), [
    "#1 甲 · 话事人 track 11 分",
    "#1 乙 · 话事人 track 11 分",
  ]);
  assert.equal(honorWinnerNames(tied), "甲、乙");
  assert.equal(honorSummaryLine(tied), "话事之王：甲、乙");

  const pair = normalizeHallEntry(pairHonor());
  assert.deepEqual(honorRankingLines(pair), [
    "#1 甲 与 乙 · 共同获胜 2 局",
    "#2 甲 与 丙 · 共同获胜 1 局",
  ]);
  assert.equal(honorWinnerNames(pair), "甲 与 乙");
  assert.equal(honorSummaryLine(pair), "最强羁绊：甲 与 乙");

  const vacant = normalizeHonorEntry({ code: "avenger", vacant: true });
  assert.equal(honorWinnerNames(vacant), "");
  assert.equal(honorSummaryLine(vacant), "复仇者：空缺");
  assert.deepEqual(honorRankingLines(vacant), []);

  const record = {
    period_no: 1,
    honors: [
      { code: "avenger", name: "复仇者", vacant: true, players: [], ranking: [] },
      scalarHonor(),
    ],
  };
  assert.deepEqual(historyRecordSummary(record), [
    "话事之王：甲、乙",
    "复仇者：空缺",
  ]);
  assert.deepEqual(historyRecordSummary(null), []);
});

test("期次筛选：API query / 页面 URL / 解析 / 选项", () => {
  assert.equal(normalizePeriod("bad"), "all");
  assert.equal(periodFilterLabel(2), "第 2 期");
  assert.equal(honorsPeriodLabel("all"), "当前（最新已结算期次）");
  assert.equal(honorsPeriodLabel(2), "第 2 期");
  assert.equal(honorsApiQuery("all"), "?period=all");
  assert.equal(honorsApiQuery(3), "?period=3");
  assert.equal(honorsApiQuery("oops"), "?period=all");
  assert.equal(honorsApiPath(2), "/api/honors?period=2");
  assert.equal(honorsApiPath("all"), "/api/honors?period=all");
  assert.equal(honorsPageUrl("all"), "/honors");
  assert.equal(honorsPageUrl(2), "/honors?period=2");
  assert.equal(honorsPageUrl("x"), "/honors");

  assert.deepEqual(parseHonorsQuery(""), { period: "all" });
  assert.deepEqual(parseHonorsQuery("?period=2"), { period: 2 });
  assert.deepEqual(parseHonorsQuery("period=all"), { period: "all" });
  assert.deepEqual(parseHonorsQuery("?period=0"), { period: "all" });
  assert.deepEqual(parseHonorsQuery("?period=abc&x=1"), { period: "all" });
  assert.deepEqual(parseHonorsQuery("?period=02"), { period: 2 });

  const options = honorsPeriodOptions(makeData(), "all");
  assert.deepEqual(
    options.map((o) => o.value),
    ["all", "1", "2", "3", "4"],
  );
  assert.equal(options[0].label, "当前（最新已结算期次）");
  assert.equal(options[2].label, "第 2 期");
  assert.equal(honorsPeriodOptions(null, "all").length, 1);
  const more = honorsPeriodOptions(
    makeData({ season: { periods_total: 2 }, latest_period: { period_no: 5 } }),
    "all",
  );
  assert.equal(more.length, 6);
  const current = honorsPeriodOptions(
    makeData({ season: { periods_total: 2 }, latest_period: null }),
    6,
  );
  assert.equal(current.length, 7);
});

test("空态/提示/摘要行", () => {
  const noSeason = honorsEmptyInfo(makeData({ season: null }));
  assert.equal(noSeason.empty, true);
  assert.equal(noSeason.title, "荣誉与名人堂尚未开放");
  assert.equal(honorsEmptyInfo(makeData()).empty, false);

  assert.equal(honorsNoticeInfo(makeData({ season: null })), null);
  assert.equal(honorsNoticeInfo(makeData()), null);

  const pendingPeriod = honorsNoticeInfo(
    makeData({
      status: "pending",
      period: { id: 2, period_no: 2, status: "drafted" },
      honors: [{ code: "leader_goose", vacant: true }],
    }),
  );
  assert.equal(pendingPeriod.kind, "info");
  assert.ok(pendingPeriod.text.includes("第 2 期尚未结算"));

  const pendingAll = honorsNoticeInfo(
    makeData({ status: "pending", settled_periods: 0, honors: [] }),
  );
  assert.ok(pendingAll.text.includes("第一期开始时荣誉为空"));

  const emptyBoard = honorsNoticeInfo(
    makeData({
      status: "official",
      honors: [{ code: "leader_goose", vacant: true, period_no: 1 }],
    }),
  );
  assert.ok(emptyBoard.text.includes("第 1 期已结算"));
  assert.ok(emptyBoard.text.includes("空榜空缺"));

  const withWinners = honorsNoticeInfo(
    makeData({
      honors: [{ code: "leader_goose", vacant: false, players: [{ player_id: 1 }] }],
    }),
  );
  assert.equal(withWinners, null);

  const lines = honorsMetaLines(
    makeData({
      period: { id: 2, period_no: 2, status: "settled" },
      period_filter: 2,
      generated_at: "2026-12-23T12:30:00+00:00",
    }),
  );
  assert.equal(lines[0], "赛季：S1 · 已结算 1 期");
  assert.equal(lines[1], "当前筛选期次：第 2 期（已结算）");
  assert.equal(lines[2], "数据生成时间：2026年12月23日 20:30");
  const allLines = honorsMetaLines(
    makeData({ generated_at: "2026-12-23T12:30:00+00:00" }),
  );
  assert.equal(allLines[1], "当前筛选：当前（最新已结算期次）");
  assert.deepEqual(honorsMetaLines(null), []);
});

test("名人堂状态文案：已生成 / 提前结束 / 待生成", () => {
  const available = hallOfFameState({
    available: true,
    ended_early: false,
    entries: [{ code: "legend_captain" }],
  });
  assert.equal(available.kind, "available");
  assert.equal(available.showEntries, true);
  assert.equal(available.entries.length, 1);
  assert.ok(available.notice.includes("正常完赛"));

  const ended = hallOfFameState({
    available: false,
    ended_early: true,
    message: "赛季提前结束，已确认各期荣誉保留，赛季大奖空缺。",
    entries: [],
  });
  assert.equal(ended.kind, "ended_early");
  assert.equal(ended.showEntries, false);
  assert.ok(ended.notice.includes("提前结束"));
  assert.ok(ended.notice.includes("空缺"));
  assert.equal(ended.noticeKind, "warning");

  const pending = hallOfFameState({
    available: false,
    ended_early: false,
    message: "赛季尚未结束，名人堂待完赛后生成。",
    entries: [],
  });
  assert.equal(pending.kind, "pending");
  assert.equal(pending.showEntries, false);
  assert.ok(pending.notice.includes("尚未结束"));

  const fallback = hallOfFameState(null);
  assert.equal(fallback.kind, "pending");
  assert.ok(fallback.notice.includes("待完赛"));
});

test("状态指纹忽略 generated_at；终态判断", () => {
  const a = makeData();
  const b = makeData({ generated_at: "2027-01-01T00:00:00+00:00" });
  assert.equal(honorsFingerprint(a), honorsFingerprint(b));
  const c = makeData({ honors: [scalarHonor()] });
  assert.notEqual(honorsFingerprint(a), honorsFingerprint(c));
  assert.equal(honorsFingerprint(null), "");

  assert.equal(isHonorsTerminal(makeData()), false);
  assert.equal(isHonorsTerminal(makeData({ season: { status: "finished" } })), true);
  assert.equal(isHonorsTerminal(makeData({ season: { status: "ended_early" } })), true);
  assert.equal(isHonorsTerminal(null), false);
});
