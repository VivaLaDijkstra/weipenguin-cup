import test from "node:test";
import assert from "node:assert/strict";

import {
  STANDINGS_IDLE_MS,
  STANDINGS_POLL_MS,
  TRACK_OPTIONS,
  deltaClass,
  formatPoints,
  formatSignedDelta,
  honorLabel,
  isMyRow,
  isProvisionalStandings,
  isStandingsTerminal,
  normalizeHonors,
  normalizePeriod,
  normalizePlayerId,
  normalizeTitles,
  normalizeTrack,
  parseStandingsQuery,
  periodFilterLabel,
  periodOptions,
  rowHighlights,
  rowRankScore,
  standingsApiPath,
  standingsApiQuery,
  standingsEmptyInfo,
  standingsFingerprint,
  standingsMetaLines,
  standingsPageUrl,
  standingsStatusInfo,
  standingsTrackNote,
  titleChipText,
  trackLabel,
} from "./standings-utils.js";

function makeData(overrides = {}) {
  return {
    season: { id: 1, name: "S1", status: "ongoing", periods_total: 4 },
    period: null,
    latest_period: { id: 1, period_no: 1, status: "settled" },
    scope: "all",
    period_filter: "all",
    track: null,
    status: "official",
    has_provisional: false,
    settled_periods: 1,
    signup_count: 0,
    provisional_period_no: null,
    provisional_match_ids: [],
    provisional_events_count: 0,
    rows: [],
    generated_at: "2026-12-23T12:30:00Z",
    ...overrides,
  };
}

test("track 规范化与中文标签", () => {
  assert.equal(normalizeTrack("captain"), "captain");
  assert.equal(normalizeTrack("pokemon"), "pokemon");
  assert.equal(normalizeTrack(null), "");
  assert.equal(normalizeTrack("other"), "");
  assert.equal(trackLabel(null), "总分");
  assert.equal(trackLabel("captain"), "话事人");
  assert.equal(trackLabel("pokemon"), "宝可梦");
  assert.equal(TRACK_OPTIONS.length, 3);
  assert.deepEqual(
    TRACK_OPTIONS.map((item) => item.value),
    ["", "captain", "pokemon"],
  );
  assert.equal(STANDINGS_POLL_MS, 5000);
  assert.equal(STANDINGS_IDLE_MS, 8000);
});

test("期次规范化与中文标签", () => {
  assert.equal(normalizePeriod("all"), "all");
  assert.equal(normalizePeriod(null), "all");
  assert.equal(normalizePeriod(""), "all");
  assert.equal(normalizePeriod(0), "all");
  assert.equal(normalizePeriod(-1), "all");
  assert.equal(normalizePeriod("abc"), "all");
  assert.equal(normalizePeriod(true), "all");
  assert.equal(normalizePeriod("2"), 2);
  assert.equal(normalizePeriod(3), 3);
  assert.equal(normalizePeriod("02"), 2);
  assert.equal(periodFilterLabel("all"), "全部期次");
  assert.equal(periodFilterLabel(2), "第 2 期");
});

test("API query / path / 页面 URL", () => {
  assert.equal(standingsApiQuery("all", ""), "?period=all");
  assert.equal(standingsApiQuery("all", "captain"), "?period=all&track=captain");
  assert.equal(standingsApiQuery(2, "pokemon"), "?period=2&track=pokemon");
  assert.equal(standingsApiQuery("bad", "nope"), "?period=all");
  assert.equal(standingsApiPath(3, "captain"), "/api/standings?period=3&track=captain");
  assert.equal(standingsPageUrl("all", ""), "/standings");
  assert.equal(standingsPageUrl("all", "captain"), "/standings?track=captain");
  assert.equal(standingsPageUrl(2, ""), "/standings?period=2");
  assert.equal(standingsPageUrl(2, "pokemon"), "/standings?period=2&track=pokemon");
  assert.equal(standingsPageUrl("oops", "x"), "/standings");
});

test("parseStandingsQuery 解析刷新/直达链接并忽略非法值", () => {
  assert.deepEqual(parseStandingsQuery(""), { period: "all", track: "" });
  assert.deepEqual(parseStandingsQuery("?period=all"), { period: "all", track: "" });
  assert.deepEqual(parseStandingsQuery("?period=2&track=captain"), {
    period: 2,
    track: "captain",
  });
  assert.deepEqual(parseStandingsQuery("track=pokemon"), {
    period: "all",
    track: "pokemon",
  });
  assert.deepEqual(parseStandingsQuery("?period=0&track=foo"), {
    period: "all",
    track: "",
  });
  assert.deepEqual(parseStandingsQuery("?period=abc&track=captain&x=1"), {
    period: "all",
    track: "captain",
  });
  assert.deepEqual(parseStandingsQuery("?period="), { period: "all", track: "" });
});

test("periodOptions 生成全部期次 + 第 1..N 期选项", () => {
  const options = periodOptions(makeData(), "all");
  assert.deepEqual(
    options.map((o) => o.value),
    ["all", "1", "2", "3", "4"],
  );
  assert.equal(options[0].label, "全部期次");
  assert.equal(options[2].label, "第 2 期");

  // latest_period 超过 periods_total 或当前筛选期次更大时取最大值。
  const more = periodOptions(
    makeData({
      season: { periods_total: 4 },
      latest_period: { period_no: 6, status: "settled" },
    }),
    "all",
  );
  assert.equal(more.length, 7);
  const current = periodOptions(
    makeData({ season: { periods_total: 2 }, latest_period: null }),
    5,
  );
  assert.equal(current.length, 6);

  // 无赛季/无期次：仅「全部期次」。
  assert.deepEqual(periodOptions(null, "all").map((o) => o.value), ["all"]);
  assert.deepEqual(
    periodOptions(makeData({ season: null, latest_period: null }), "all").map((o) => o.value),
    ["all"],
  );
});

test("分数字符串：负分/0/正数与增量符号", () => {
  assert.equal(formatPoints(-4), "-4");
  assert.equal(formatPoints(0), "0");
  assert.equal(formatPoints(11), "11");
  assert.equal(formatPoints(null), "0");
  assert.equal(formatPoints(undefined), "—");
  assert.equal(formatPoints("abc"), "—");
  assert.equal(formatSignedDelta(5), "+5");
  assert.equal(formatSignedDelta(-7), "-7");
  assert.equal(formatSignedDelta(0), "0");
  assert.equal(formatSignedDelta(null), "0");
  assert.equal(deltaClass(3), "delta-pos");
  assert.equal(deltaClass(-3), "delta-neg");
  assert.equal(deltaClass(0), "delta-zero");
  assert.equal(deltaClass("x"), "delta-zero");
});

test("称号徽章文案包含次数与 ±delta（含 0 分称号）", () => {
  assert.equal(
    titleChipText({ code: "pozhen", name: "破阵", count: 5, delta: 15 }),
    "破阵 ×5（+15）",
  );
  assert.equal(
    titleChipText({ code: "yongqi", name: "拥泣", count: 1, delta: -5 }),
    "拥泣 ×1（-5）",
  );
  assert.equal(
    titleChipText({ code: "meiyingguo", name: "没赢过？", count: 1, delta: 0 }),
    "没赢过？ ×1（0）",
  );
  assert.equal(titleChipText({ code: "daozhen", count: 2, delta: 2 }), "daozhen ×2（+2）");
  assert.equal(titleChipText(null), "");
  assert.deepEqual(
    normalizeTitles([
      { code: "daozhen", name: "到阵", count: 1, delta: 1 },
      { title_code: "meiyingguo", name: "没赢过？", count: 1, delta: 0 },
      null,
      "x",
    ]),
    [
      { code: "daozhen", name: "到阵", count: 1, delta: 1 },
      { code: "meiyingguo", name: "没赢过？", count: 1, delta: 0 },
    ],
  );
  assert.deepEqual(normalizeTitles(null), []);
});

test("honors 为空不展示，非空兼容对象/字符串", () => {
  assert.deepEqual(normalizeHonors([]), []);
  assert.deepEqual(normalizeHonors(null), []);
  assert.deepEqual(normalizeHonors(["领头鹅", { name: "卫冕冠军" }, { label: "" }, null]), [
    "领头鹅",
    "卫冕冠军",
  ]);
  assert.equal(honorLabel({ code: "mvp" }), "mvp");
});

test("榜状态：暂定榜/正式榜提示文案", () => {
  const official = standingsStatusInfo(makeData());
  assert.equal(official.kind, "official");
  assert.equal(official.label, "正式榜");
  assert.ok(official.notice.includes("正式积分流水"));
  assert.equal(isProvisionalStandings(makeData()), false);

  const provData = makeData({
    status: "provisional",
    has_provisional: true,
    provisional_period_no: 2,
    provisional_match_ids: [11, 12],
    provisional_events_count: 17,
  });
  const prov = standingsStatusInfo(provData);
  assert.equal(prov.kind, "provisional");
  assert.equal(prov.label, "暂定榜");
  assert.ok(prov.notice.includes("第 2 期"));
  assert.ok(prov.notice.includes("2 场对局"));
  assert.ok(prov.notice.includes("17 条事件"));
  assert.equal(isProvisionalStandings(provData), true);
  assert.equal(isProvisionalStandings(makeData({ has_provisional: true })), true);
});

test("榜摘要行：赛季/范围/视角/期次状态/生成时间", () => {
  const lines = standingsMetaLines(
    makeData({
      period: { id: 1, period_no: 1, status: "settled" },
    }),
  );
  assert.equal(lines.length, 3);
  assert.equal(lines[0], "赛季：S1 · 已结算 1 期");
  assert.equal(lines[1], "当前筛选期次：第 1 期（已结算）");
  assert.equal(lines[2], "数据生成时间：2026年12月23日 20:30");
  assert.deepEqual(standingsMetaLines(null), []);
});

test("空态：无赛季/报名/筛选/终态/非空", () => {
  const noSeason = standingsEmptyInfo(makeData({ season: null, rows: [] }));
  assert.equal(noSeason.empty, true);
  assert.equal(noSeason.title, "排行榜尚未开放");
  assert.match(noSeason.text, /话事人当选、队员被选中后会陆续上榜/);

  const noEntrants = standingsEmptyInfo(
    makeData({ settled_periods: 0, status: "official", has_provisional: false, signup_count: 0 }),
  );
  assert.equal(noEntrants.empty, true);
  assert.equal(noEntrants.title, "暂无上榜选手");
  assert.match(noEntrants.text, /话事人当选、队员被选中后陆续上榜/);

  const signupEmpty = standingsEmptyInfo(
    makeData({
      season: { id: 1, name: "S1", status: "signup", periods_total: 4 },
      settled_periods: 0,
      status: "official",
      has_provisional: false,
      signup_count: 19,
    }),
  );
  assert.equal(signupEmpty.empty, true);
  assert.equal(signupEmpty.title, "暂无上榜选手");
  assert.equal(signupEmpty.text, "已报名 19 人。话事人当选、队员被选中后陆续上榜。");

  // 筛选空态只说明当前筛选，不再提报名人数或分数公示。
  const signupFilteredEmpty = standingsEmptyInfo(
    makeData({
      season: { id: 1, name: "S1", status: "signup", periods_total: 4 },
      settled_periods: 0,
      status: "official",
      has_provisional: false,
      signup_count: 19,
      track: "captain",
    }),
  );
  assert.equal(signupFilteredEmpty.title, "暂无话事人上榜选手");
  assert.match(signupFilteredEmpty.text, /话事人暂无上榜选手/);
  assert.doesNotMatch(signupFilteredEmpty.text, /已报名|分数公示/);

  const endedEarly = standingsEmptyInfo(
    makeData({
      season: { id: 1, name: "S1", status: "ended_early", periods_total: 4 },
      settled_periods: 0,
      signup_count: 19,
    }),
  );
  assert.equal(endedEarly.title, "赛季已提前结束");
  assert.equal(endedEarly.text, "赛季已提前结束，暂无上榜选手。");

  const finished = standingsEmptyInfo(
    makeData({
      season: { id: 1, name: "S1", status: "finished", periods_total: 4 },
      settled_periods: 1,
      signup_count: 19,
    }),
  );
  assert.equal(finished.title, "赛季已结束");

  const provisionalEmpty = standingsEmptyInfo(
    makeData({ settled_periods: 0, status: "provisional", has_provisional: true }),
  );
  assert.equal(provisionalEmpty.title, "暂无上榜选手");

  const periodEmpty = standingsEmptyInfo(
    makeData({ period_filter: 2, scope: 2, rows: [] }),
  );
  assert.equal(periodEmpty.title, "该期暂无上榜数据");
  assert.ok(periodEmpty.text.includes("第 2 期"));
  assert.doesNotMatch(periodEmpty.text, /已报名|分数公示|已入账/);

  const trackEmpty = standingsEmptyInfo(
    makeData({ track: "captain", rows: [] }),
  );
  assert.equal(trackEmpty.title, "暂无话事人上榜选手");
  assert.ok(trackEmpty.text.includes("话事人"));

  const nonEmpty = standingsEmptyInfo(makeData({ rows: [{ player_id: 1 }] }));
  assert.equal(nonEmpty.empty, false);
});

test("track 说明与行辅助函数", () => {
  assert.ok(standingsTrackNote("").includes("同分并列"));
  assert.ok(standingsTrackNote("pokemon").includes("宝可梦"));
  assert.equal(rowRankScore({ rank_score: -3, total: 0 }), -3);
  assert.equal(rowRankScore({ total: 8 }), 8);
  assert.equal(rowRankScore(null), 0);
  assert.equal(normalizePlayerId({ player_id: "7" }), 7);
  assert.equal(normalizePlayerId(null), null);
  assert.equal(isMyRow({ player_id: 7 }, 7), true);
  assert.equal(isMyRow({ player_id: 8 }, 7), false);
  assert.equal(isMyRow({ player_id: 7 }, null), false);
});

test("状态指纹忽略 generated_at；终态判断", () => {
  const a = makeData();
  const b = makeData({ generated_at: "2027-01-01T00:00:00Z" });
  assert.equal(standingsFingerprint(a), standingsFingerprint(b));
  const c = makeData({ rows: [{ player_id: 1, total: 1 }] });
  assert.notEqual(standingsFingerprint(a), standingsFingerprint(c));
  assert.equal(isStandingsTerminal(makeData()), false);
  assert.equal(
    isStandingsTerminal(makeData({ season: { status: "finished" } })),
    true,
  );
  assert.equal(
    isStandingsTerminal(makeData({ season: { status: "ended_early" } })),
    true,
  );
});

test("行首亮点：优先荣誉，最近称号补足，最多 2 个", () => {
  assert.deepEqual(
    rowHighlights({
      honors: [
        { code: "defending_champion", name: "卫冕冠军" },
        { code: "leader_goose", name: "领头鹅" },
        { code: "period_mvp", name: "当期 MVP" },
      ],
      titles: [{ code: "shouren", name: "手刃", count: 1, delta: 7 }],
    }),
    ["领头鹅", "当期 MVP"],
  );
  assert.deepEqual(
    rowHighlights({
      honors: [{ code: "defending_champion", name: "卫冕冠军" }],
      titles: [
        { code: "daozhen", name: "到阵", count: 1, delta: 1 },
        { code: "pozhen", name: "破阵", count: 2, delta: 6 },
        { code: "qiguxiangdang", name: "旗鼓相当的对手", count: 2, delta: 2 },
      ],
    }),
    ["卫冕冠军", "破阵 ×2"],
  );
  assert.deepEqual(
    rowHighlights({
      honors: [],
      titles: [{ code: "meiyingguo", name: "没赢过？", count: 1, delta: 0 }],
    }),
    ["没赢过？ ×1"],
  );
  assert.deepEqual(rowHighlights({ honors: [], titles: [] }), []);
  assert.deepEqual(rowHighlights(null), []);
});
