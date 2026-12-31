import test from "node:test";
import assert from "node:assert/strict";

import { buildHomeShowcase, buildSignupRoster, homeNextAction, homeScoreSubText, homeSignupFacts, lateSignupNotice, signupInviteUrl } from "./home-utils.js";

function season(status, extra = {}) {
  return {
    id: 1,
    name: "S1",
    status,
    periods_total: 2,
    registration_closed_at: null,
    score_lock_at: null,
    ended_at: null,
    ended_reason: null,
    ...extra,
  };
}

function payload(status, extra = {}) {
  return {
    season: season(status, extra.season),
    period: extra.period ?? null,
    signup_count: extra.signup_count ?? 0,
    signup_open: extra.signup_open ?? false,
    new_feedback_open: extra.new_feedback_open,
    settled_periods: extra.settled_periods ?? 0,
  };
}

const me = { player_id: 7, nickname: "测试选手", role: "player" };
const captainMe = { player_id: 8, nickname: "队长", role: "captain" };

test("no season and signup states", () => {
  assert.equal(homeNextAction({ season: null }, null).title, "等待运营初始化赛季");
  const guest = homeNextAction(payload("signup", { signup_open: true, signup_count: 3 }), null);
  assert.equal(guest.href, "/signup");
  assert.equal(guest.label, "立即报名");
  assert.match(guest.text, /已有 3 人报名/);
  const mine = homeNextAction(payload("signup", { signup_open: true }), me);
  assert.equal(mine.href, "/me");
  assert.equal(mine.label, "查看 / 修改我的报名");
});

test("score_public normal vs extended window copy", () => {
  const normal = homeNextAction(payload("score_public", { new_feedback_open: true }), null);
  assert.equal(normal.href, "/scoreboard");
  assert.match(normal.title, /核对公示分数/);
  assert.doesNotMatch(normal.text, /仅处理|已提交/);
  const extended = homeNextAction(payload("score_public", { new_feedback_open: false }), null);
  assert.equal(extended.href, "/scoreboard");
  assert.match(extended.title, /新建异议已截止/);
  assert.match(extended.title, /仅处理已提交的反馈/);
  assert.match(extended.text, /已提交的异议仍可申诉/);
});

test("home score subtitle shows extension-only notice", () => {
  const base = {
    season: season("score_public", { score_lock_at: "2026-12-24T12:00:00+00:00" }),
    score_lock_remaining_ms: 2 * 3600 * 1000 + 30 * 60 * 1000,
  };
  const open = homeScoreSubText({ ...base, new_feedback_open: true });
  assert.match(open, /^公示中 · 截止 2026年12月24日 20:00 · 剩余 约 2 小时 30 分钟$/);
  const extended = homeScoreSubText({ ...base, new_feedback_open: false });
  assert.match(extended, /^公示顺延中 · 仅处理已有反馈 · 截止 2026年12月24日 20:00/);
  assert.equal(homeScoreSubText({ season: season("ended_early") }), "赛季提前结束");
});

test("captain vote guest gets login CTA with view-results link", () => {
  const guest = homeNextAction(payload("captain_vote"), null);
  assert.equal(guest.href, "/login?next=/vote");
  assert.equal(guest.label, "登录投票");
  assert.deepEqual(guest.secondaryLinks, [{ href: "/vote", label: "看票数" }]);
  const mine = homeNextAction(payload("captain_vote"), me);
  assert.equal(mine.href, "/vote");
  assert.equal(mine.label, "去投票");
  assert.equal(mine.secondaryLinks, undefined);
});

test("captains_set without a period links to vote results instead of scoreboard", () => {
  const next = homeNextAction(payload("captains_set", { period: null }), me);
  assert.equal(next.href, "/vote");
  assert.equal(next.label, "查看话事人投票结果");
});

test("drafting and idle CTAs do not infer current-period rights from season role", () => {
  const draftPeriod = { period_no: 1, status: "drafting" };
  const asCaptain = homeNextAction(payload("ongoing", { period: draftPeriod }), captainMe);
  const asPlayer = homeNextAction(payload("ongoing", { period: draftPeriod }), me);
  assert.equal(asCaptain.href, "/draft");
  assert.equal(asCaptain.label, "进入选人");
  assert.equal(asCaptain.title, asPlayer.title);
  assert.equal(asCaptain.label, asPlayer.label);

  for (const pStatus of ["idle", "boarding"]) {
    const period = { period_no: 1, status: pStatus };
    const a = homeNextAction(payload("ongoing", { period }), captainMe);
    const b = homeNextAction(payload("ongoing", { period }), me);
    assert.equal(a.href, "/period");
    assert.equal(a.label, "看本期名单");
    assert.equal(a.title, b.title);
    assert.equal(a.label, b.label);
    assert.doesNotMatch(a.title, /点「来」/);
  }
});

test("drafted and settled non-terminal period states", () => {
  const drafted = homeNextAction(payload("ongoing", { period: { period_no: 1, status: "drafted" } }), me);
  assert.equal(drafted.href, "/bracket");
  assert.equal(drafted.label, "看对阵");
  const settled = homeNextAction(payload("ongoing", { period: { period_no: 1, status: "settled" } }), me);
  assert.equal(settled.href, "/standings");
  assert.equal(settled.label, "查看排行榜");
  assert.match(settled.text, /下一期由运营开启/);
});

test("terminal season status wins over any period status", () => {
  for (const pStatus of ["idle", "boarding", "drafting", "drafted", "settled"]) {
    const finished = homeNextAction(
      payload("finished", { period: { period_no: 2, status: pStatus }, settled_periods: 2 }),
      me,
    );
    assert.equal(finished.href, "/honors");
    assert.equal(finished.label, "查看荣誉与名人堂");
    assert.equal(finished.title, "查看最终荣誉、榜单与各期战报");
    assert.doesNotMatch(finished.text, /下一期|下一期由运营开启/);
    assert.doesNotMatch(finished.label, /选人|出勤/);

    const ended = homeNextAction(
      payload("ended_early", { period: { period_no: 2, status: pStatus }, settled_periods: 1 }),
      me,
    );
    assert.equal(ended.href, "/honors");
    assert.match(ended.title, /已结算期次/);
    assert.match(ended.text, /已结算 1 期/);
    assert.doesNotMatch(ended.title, /选人|发车/);
  }
});

test("ended_early distinguishes zero settled periods", () => {
  const none = homeNextAction(
    payload("ended_early", {
      period: { period_no: 1, status: "boarding" },
      settled_periods: 0,
    }),
    me,
  );
  assert.equal(none.href, "/honors");
  assert.equal(none.title, "赛季提前结束，尚无已结算期次");
  assert.doesNotMatch(none.text, /已保留各期|已结算 \d+ 期/);
  const some = homeNextAction(
    payload("ended_early", {
      period: { period_no: 2, status: "drafting" },
      settled_periods: 2,
    }),
    null,
  );
  assert.notEqual(some.title, none.title);
  assert.match(some.text, /已结算 2 期正式记录/);
});

test("赛后首屏：正常决赛比分、MVP 与总榜亮点", () => {
  const final = {
    id: 9,
    stage: "final",
    status: "done",
    team_a: 1,
    team_b: 3,
    team_a_info: { seed_no: 1, captain: { nickname: "甲" } },
    team_b_info: { seed_no: 3, captain: { nickname: "乙" } },
    winner_team: 1,
    score_a: 2,
    score_b: 1,
  };
  const showcase = buildHomeShowcase({
    bracket: { final, matches: [] },
    honors: {
      settled_periods: 1,
      honors: [
        {
          code: "period_mvp",
          vacant: false,
          tied: false,
          players: [{ nickname: "宝可梦01", rank: 1, value: 27, value_label: "本期积分 27 分" }],
        },
      ],
    },
    standings: {
      settled_periods: 1,
      rows: [
        {
          rank: 1,
          nickname: "宝可梦01",
          total: 27,
          track_captain: 0,
          track_pokemon: 27,
          honors: [{ code: "leader_goose", name: "领头鹅" }],
          titles: [{ code: "shouren", name: "手刃", count: 1, delta: 7 }],
        },
      ],
    },
    periodNo: 1,
    season: { periods_total: 2 },
  });
  assert.equal(showcase.periodNo, 1);
  assert.equal(showcase.championLabel, "甲队");
  assert.equal(showcase.loserLabel, "乙队");
  assert.equal(showcase.scoreWinner, 2);
  assert.equal(showcase.scoreLoser, 1);
  assert.equal(showcase.hasScore, true);
  assert.equal(showcase.isForfeit, false);
  assert.equal(showcase.reportHref, "/report/9");
  assert.equal(showcase.reportLabel, "看决赛战报");
  assert.equal(showcase.seasonFinished, false);
  assert.deepEqual(showcase.mvp.names, ["宝可梦01"]);
  assert.equal(showcase.mvp.value, 27);
  assert.deepEqual(showcase.standings.rows[0].highlights, ["领头鹅", "手刃 ×1"]);
  assert.equal(showcase.standings.settledPeriods, 1);
  assert.equal(showcase.standings.periodsTotal, 2);
});

test("赛后首屏：无比分只写胜者；判负照实标识；胜者在 b 侧按胜方比分展示", () => {
  const base = {
    id: 10,
    stage: "final",
    team_a: 2,
    team_b: 4,
    team_a_info: { seed_no: 2 },
    team_b_info: { seed_no: 4 },
    winner_team: 4,
  };
  const standings = { rows: [{ rank: 1, nickname: "甲", total: 3, honors: [], titles: [] }] };
  const noScore = buildHomeShowcase({
    bracket: { final: { ...base, status: "done", score_a: null, score_b: null } },
    honors: {},
    standings,
    periodNo: 2,
  });
  assert.equal(noScore.championLabel, "4 号队");
  assert.equal(noScore.hasScore, false);
  assert.equal(noScore.hasOpponent, true);
  assert.equal(noScore.reportHref, "/report/10");
  assert.equal(noScore.reportLabel, "看决赛战报");
  assert.equal(noScore.mvp, null);

  const forfeit = buildHomeShowcase({
    bracket: { final: { ...base, status: "forfeit", score_a: null, score_b: null } },
    honors: {},
    standings,
    periodNo: 2,
  });
  assert.equal(forfeit.isForfeit, true);
  assert.equal(forfeit.championLabel, "4 号队");

  const bWinner = buildHomeShowcase({
    bracket: { final: { ...base, status: "done", score_a: 1, score_b: 2 } },
    honors: {},
    standings,
    periodNo: 2,
  });
  assert.equal(bWinner.scoreWinner, 2);
  assert.equal(bWinner.scoreLoser, 1);
  assert.equal(bWinner.loserLabel, "2 号队");

  const noId = buildHomeShowcase({
    bracket: { final: { ...base, id: null, status: "done", score_a: null, score_b: null } },
    honors: {},
    standings,
    periodNo: 2,
  });
  assert.equal(noId.reportHref, "/bracket?period=2");
  assert.equal(noId.reportLabel, "看对阵");
});

test("赛后首屏：并列 MVP 保留多人；最终/总榜缺失退回 null", () => {
  const final = {
    id: 11,
    stage: "final",
    status: "done",
    team_a: 1,
    team_b: 2,
    team_a_info: { seed_no: 1 },
    team_b_info: { seed_no: 2 },
    winner_team: 1,
    score_a: 1,
    score_b: 0,
  };
  const tiedMvp = buildHomeShowcase({
    bracket: { final },
    honors: {
      honors: [
        {
          code: "period_mvp",
          vacant: false,
          tied: true,
          players: [
            { nickname: "甲", rank: 1, value: 12, value_label: "本期积分 12 分" },
            { nickname: "乙", rank: 1, value: 12, value_label: "本期积分 12 分" },
            { nickname: "丙", rank: 3, value: 5, value_label: "本期积分 5 分" },
          ],
        },
      ],
    },
    standings: { rows: [{ rank: 1, nickname: "甲", total: 12, honors: [], titles: [] }] },
    periodNo: 1,
  });
  assert.deepEqual(tiedMvp.mvp.names, ["甲", "乙"]);
  assert.equal(tiedMvp.mvp.tied, true);

  assert.equal(
    buildHomeShowcase({
      bracket: { final: { ...final, status: "pending", winner_team: null } },
      honors: {},
      standings: { rows: [{ nickname: "甲" }] },
    }),
    null,
  );
  assert.equal(
    buildHomeShowcase({
      bracket: { final },
      honors: {},
      standings: { rows: [] },
    }),
    null,
  );
});

test("赛后首屏：正常 finished 标记赛季已结束，保留决赛与比分", () => {
  const showcase = buildHomeShowcase({
    bracket: {
      final: {
        id: 12,
        stage: "final",
        status: "done",
        team_a: 1,
        team_b: 2,
        team_a_info: { seed_no: 1 },
        team_b_info: { seed_no: 2 },
        winner_team: 1,
        score_a: 2,
        score_b: 1,
      },
    },
    honors: {},
    standings: { rows: [{ rank: 1, nickname: "甲", total: 9, honors: [], titles: [] }] },
    periodNo: 2,
    season: { status: "finished", periods_total: 2 },
  });
  assert.equal(showcase.seasonFinished, true);
  assert.equal(showcase.seasonStatus, "finished");
  assert.equal(showcase.championLabel, "1 号队");
  assert.equal(showcase.hasScore, true);
  assert.equal(showcase.scoreWinner, 2);
  assert.equal(showcase.scoreLoser, 1);
});

test("homeSignupFacts：未确定时间不填假日期，已有真实时间才显示", () => {
  assert.deepEqual(homeSignupFacts({}), {
    deadlineText: "待群内商定",
    startText: "待定，群内通知",
  });
  assert.deepEqual(homeSignupFacts(null), {
    deadlineText: "待群内商定",
    startText: "待定，群内通知",
  });
  const known = homeSignupFacts({
    registration_closed_at: "2026-12-18T12:00:00+00:00",
    start_at: "2026-12-20T12:00:00+00:00",
  });
  assert.equal(known.deadlineText, "2026年12月18日 20:00");
  assert.equal(known.startText, "2026年12月20日 20:00");
  const invalid = homeSignupFacts({
    registration_closed_at: "not-a-date",
    started_at: "bad",
  });
  assert.equal(invalid.deadlineText, "待群内商定");
  assert.equal(invalid.startText, "待定，群内通知");
});

test("signupInviteUrl：使用当前站内 origin", () => {
  assert.equal(signupInviteUrl("https://example.test"), "https://example.test/signup");
  assert.equal(signupInviteUrl("http://127.0.0.1:8000/"), "http://127.0.0.1:8000/signup");
  assert.equal(signupInviteUrl(""), "/signup");
  assert.equal(signupInviteUrl(null), "/signup");
});

test("buildSignupRoster：话事人候选排前，20 人内全展示、超出折叠", () => {
  const empty = buildSignupRoster([]);
  assert.deepEqual(
    { total: empty.total, captainCount: empty.captainCount, visible: empty.visible, rest: empty.rest, hasMore: empty.hasMore },
    { total: 0, captainCount: 0, visible: [], rest: [], hasMore: false },
  );
  assert.deepEqual(buildSignupRoster(null).total, 0);

  const few = buildSignupRoster([
    { nickname: "路人甲", willing_captain: false },
    { nickname: "队长乙", willing_captain: true },
    { nickname: "路人丙", willing_captain: false },
    { nickname: "队长丁", willing_captain: true },
  ]);
  assert.equal(few.total, 4);
  assert.equal(few.captainCount, 2);
  assert.deepEqual(
    few.visible.map((p) => p.nickname),
    ["队长乙", "队长丁", "路人甲", "路人丙"],
  );
  assert.equal(few.hasMore, false);
  assert.deepEqual(few.rest, []);

  const many = buildSignupRoster(
    Array.from({ length: 25 }, (_, i) => ({
      nickname: `选手${i + 1}`,
      willing_captain: i % 5 === 0,
    })),
  );
  assert.equal(many.total, 25);
  assert.equal(many.captainCount, 5);
  assert.equal(many.visible.length, 20);
  assert.equal(many.rest.length, 5);
  assert.equal(many.hasMore, true);
  // 5 位话事人候选全部在前 5 位，且组内保持原始报名顺序
  assert.deepEqual(
    many.visible.slice(0, 5).map((p) => p.nickname),
    ["选手1", "选手6", "选手11", "选手16", "选手21"],
  );
  assert.ok(many.rest.every((p) => !p.willing_captain));
  assert.equal(buildSignupRoster(Array.from({ length: 20 }, (_, i) => ({ nickname: `x${i}` }))).hasMore, false);
  assert.equal(buildSignupRoster(Array.from({ length: 21 }, (_, i) => ({ nickname: `x${i}` }))).hasMore, true);
});

test("lateSignupNotice uses plain human wording without snapshot jargon", () => {
  assert.equal(lateSignupNotice(null), "");
  assert.equal(lateSignupNotice({ in_initial_roster: true }), "");
  const text = lateSignupNotice({ in_initial_roster: false });
  assert.match(text, /首轮名单锁定后报名/);
  assert.match(text, /正常参赛和上车/);
  assert.match(text, /不参加本轮话事人投票/);
  assert.ok(!text.includes("快照"));
});
