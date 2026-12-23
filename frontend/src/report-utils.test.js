import test from "node:test";
import assert from "node:assert/strict";

import {
  REPORT_LINKS,
  REPORT_POLL_MS,
  boardLabel,
  extractReportMatchStatus,
  isForfeitReport,
  nextMatchInfo,
  parseMatchId,
  rankChangeBadge,
  rankChangeBadgeClass,
  rankChangeInfo,
  rankChangeSummary,
  rankMovementText,
  rankText,
  reportErrorInfo,
  reportEventDetailParts,
  reportEventName,
  reportEventTitle,
  reportEvents,
  reportFingerprint,
  reportForfeitNotice,
  reportHeadline,
  reportHref,
  reportMatchMetaLines,
  reportRankChanges,
  reportScoreText,
  reportSeasonLine,
  reportSideLabel,
  reportSides,
  reportStageLabel,
  reportStatusBadges,
  reportStatusNotice,
  reportTitleChips,
} from "./report-utils.js";

function makeReport(overrides = {}) {
  return {
    match_id: 12,
    season: { id: 1, name: "S1", status: "ongoing", periods_total: 4 },
    period: { id: 3, period_no: 2, status: "drafted" },
    stage: "semi",
    slot: 1,
    stage_label: "半决赛 A",
    label: "半决赛 A",
    match: {
      id: 12,
      stage: "semi",
      slot: 1,
      stage_label: "半决赛 A",
      team_a: 1,
      team_b: 2,
      team_a_info: { team_id: 1, seed_no: 1, captain_id: 10, captain_nickname: "甲话事人", team_sp: 101 },
      team_b_info: { team_id: 2, seed_no: 2, captain_id: 20, captain_nickname: "乙话事人", team_sp: 99 },
      status: "done",
      is_forfeit: false,
      winner_team: 2,
      loser_team: 1,
      score_a: 1,
      score_b: 2,
      dota_match_id: "7654321",
      note: "",
      played_at: "2026-12-23T12:30:00Z",
      recorded_at: "2026-12-23T13:00:00Z",
      members: {
        team_a: {
          members: [
            { player_id: 10, nickname: "甲话事人", role: "captain" },
            { player_id: 11, nickname: "甲宝可梦", role: "pokemon" },
          ],
        },
        team_b: {
          members: [
            { player_id: 20, nickname: "乙话事人", role: "captain" },
          ],
        },
      },
    },
    status: "provisional",
    official: false,
    provisional: true,
    is_forfeit: false,
    forfeit: false,
    winner_team: 2,
    loser_team: 1,
    events: [
      {
        title_code: "daozhen",
        title_name: "到阵",
        delta: 1,
        player_id: 10,
        nickname: "甲话事人",
        board: "captain",
        counterpart_id: null,
        counterpart_nickname: null,
        match_id: 12,
        pick_no: null,
        note: "半决赛 A首次出场",
      },
      {
        title_code: "shouren",
        title_name: "手刃",
        delta: 7,
        player_id: 20,
        nickname: "乙话事人",
        board: "captain",
        counterpart_id: 10,
        counterpart_nickname: "甲话事人",
        match_id: 12,
        pick_no: null,
        note: "半决赛 A手刃宿敌",
      },
      {
        title_code: "meiyingguo",
        title_name: "没赢过？",
        delta: 0,
        player_id: 11,
        nickname: "甲宝可梦",
        board: "pokemon",
        counterpart_id: null,
        counterpart_nickname: null,
        match_id: 12,
        pick_no: 3,
        note: null,
      },
    ],
    title_summary: [
      { title_code: "daozhen", name: "到阵", count: 1, delta: 1 },
      { title_code: "shouren", name: "手刃", count: 1, delta: 7 },
      { title_code: "meiyingguo", name: "没赢过？", count: 1, delta: 0 },
    ],
    rank_changes: [
      {
        player_id: 20,
        nickname: "乙话事人",
        delta: 8,
        total_before: 3,
        total_after: 11,
        rank_before: 2,
        rank_after: 1,
        rank_change: 1,
        is_new: false,
        is_comeback_top: true,
        badge: "反超登顶",
      },
      {
        player_id: 10,
        nickname: "甲话事人",
        delta: 1,
        total_before: 0,
        total_after: 1,
        rank_before: null,
        rank_after: 4,
        rank_change: null,
        is_new: true,
        is_comeback_top: false,
        badge: "新上榜",
      },
      {
        player_id: 11,
        nickname: "甲宝可梦",
        delta: 0,
        total_before: 0,
        total_after: 0,
        rank_before: 3,
        rank_after: 3,
        rank_change: 0,
        is_new: false,
        is_comeback_top: false,
        badge: null,
      },
    ],
    next_match: {
      id: 13,
      stage: "semi",
      slot: 2,
      stage_label: "半决赛 B",
      team_a: 3,
      team_b: 4,
      team_a_info: { team_id: 3, seed_no: 3, captain_id: 30, captain_nickname: "丙话事人", team_sp: 90 },
      team_b_info: { team_id: 4, seed_no: 4, captain_id: 40, captain_nickname: "丁话事人", team_sp: 88 },
      members: {
        team_a: { members: [{ player_id: 30, nickname: "丙话事人", role: "captain" }] },
        team_b: { members: [{ player_id: 40, nickname: "丁话事人", role: "captain" }] },
      },
    },
    as_of: {
      settled_periods: 1,
      official: false,
      provisional: true,
      period_status: "drafted",
      included_match_ids: [12],
      all_match_ids: [12, 13, 14],
      provisional_match_ids: [12, 13, 14],
    },
    ...overrides,
  };
}

test("parseMatchId 只接受正整数，reportHref 生成战报链接", () => {
  assert.equal(parseMatchId("12"), 12);
  assert.equal(parseMatchId(" 7 "), 7);
  assert.equal(parseMatchId(12), 12);
  assert.equal(parseMatchId("0"), null);
  assert.equal(parseMatchId(0), null);
  assert.equal(parseMatchId("-1"), null);
  assert.equal(parseMatchId("1.5"), null);
  assert.equal(parseMatchId("abc"), null);
  assert.equal(parseMatchId("12/extra"), null);
  assert.equal(parseMatchId(""), null);
  assert.equal(parseMatchId(null), null);
  assert.equal(parseMatchId(undefined), null);
  assert.equal(reportHref(12), "/report/12");
  assert.equal(reportHref("7"), "/report/7");
  assert.equal(reportHref(0), "");
  assert.equal(reportHref("abc"), "");
  assert.equal(REPORT_POLL_MS, 5000);
  assert.deepEqual(
    REPORT_LINKS.map((item) => item.href),
    ["/bracket", "/standings", "/honors"],
  );
});

test("阶段名、标题与赛季/期次说明", () => {
  const data = makeReport();
  assert.equal(reportStageLabel(data), "半决赛 A");
  assert.equal(reportHeadline(data), "第 2 期 · 半决赛 A");
  assert.equal(reportSeasonLine(data), "赛季：S1 · 场次编号 #12 · 已结算 1 期");

  // 缺失 stage_label 时从 match 推断。
  const fallback = makeReport({
    stage_label: null,
    label: null,
    match: { stage: "final", slot: 1 },
  });
  assert.equal(reportStageLabel(fallback), "决赛");
  assert.equal(reportStageLabel({ match: { stage: "semi", slot: 2 } }), "半决赛 B");
  assert.equal(reportStageLabel(null), "未知场次");
  assert.equal(reportHeadline({ period: { period_no: 1 }, stage_label: "决赛" }), "第 1 期 · 决赛");
});

test("状态徽章/提示与判负标识", () => {
  const provisional = makeReport();
  assert.deepEqual(reportStatusBadges(provisional), [
    { label: "暂定战报", className: "badge badge-warn" },
  ]);
  assert.ok(reportStatusNotice(provisional).includes("暂定战报"));
  assert.equal(reportForfeitNotice(provisional), "");
  assert.equal(isForfeitReport(provisional), false);

  const official = makeReport({
    status: "official",
    official: true,
    provisional: false,
    is_forfeit: true,
    forfeit: true,
    match: { ...makeReport().match, status: "forfeit", is_forfeit: true },
  });
  assert.deepEqual(reportStatusBadges(official), [
    { label: "正式战报", className: "badge badge-mine" },
    { label: "判负", className: "badge badge-warn badge-forfeit" },
  ]);
  assert.ok(reportStatusNotice(official).includes("正式战报"));
  assert.ok(reportForfeitNotice(official).includes("判负"));
  assert.equal(isForfeitReport(official), true);
  // match 层判负也能识别。
  assert.equal(isForfeitReport({ match: { status: "forfeit" } }), true);
});

test("双方展示名、胜/负标记与成员列表", () => {
  assert.equal(reportSideLabel({ seed_no: 1, captain_nickname: "甲" }, 1), "1 号种子队（甲）");
  assert.equal(reportSideLabel({ seed_no: 2, captain_nickname: null }, 2), "2 号种子队");
  assert.equal(reportSideLabel({ seed_no: null, captain_nickname: "甲" }, 1), "甲");
  assert.equal(reportSideLabel(null, 5), "队 #5");
  assert.equal(reportSideLabel(null, null), "待定");

  const sides = reportSides(makeReport());
  assert.equal(sides.a.label, "1 号种子队（甲话事人）");
  assert.equal(sides.b.label, "2 号种子队（乙话事人）");
  assert.equal(sides.a.isWinner, false);
  assert.equal(sides.b.isWinner, true);
  assert.equal(sides.a.isLoser, true);
  assert.equal(sides.b.isLoser, false);
  assert.deepEqual(
    sides.a.members.map((m) => [m.nickname, m.isCaptain]),
    [
      ["甲话事人", true],
      ["甲宝可梦", false],
    ],
  );
  assert.equal(sides.b.members.length, 1);
  assert.equal(reportScoreText(makeReport()), "1 : 2");
  assert.equal(reportScoreText({ match: { score_a: null, score_b: null } }), "");
});

test("比赛时间/备注/Dota ID 明细行（Asia/Shanghai）", () => {
  const lines = reportMatchMetaLines(makeReport());
  assert.deepEqual(lines, [
    "Dota 比赛 ID：7654321",
    "比赛时间：2026年12月23日 20:30",
    "录入时间：2026年12月23日 21:00",
  ]);
  const same = reportMatchMetaLines(
    makeReport({
      match: {
        ...makeReport().match,
        dota_match_id: null,
        note: "重赛",
        played_at: "2026-12-23T12:30:00Z",
        recorded_at: "2026-12-23T12:30:00Z",
      },
    }),
  );
  assert.deepEqual(same, ["备注：重赛", "比赛时间：2026年12月23日 20:30"]);
});

test("称号汇总与事件明细片段（含 0 分与对手/手选次）", () => {
  const data = makeReport();
  const chips = reportTitleChips(data);
  assert.deepEqual(
    chips.map((item) => [item.name, item.count, item.delta]),
    [
      ["到阵", 1, 1],
      ["手刃", 1, 7],
      ["没赢过？", 1, 0],
    ],
  );
  // 缺失 title_summary 时从 events 聚合。
  const derived = reportTitleChips({ ...data, title_summary: undefined });
  assert.deepEqual(
    derived.map((item) => [item.name, item.count, item.delta]),
    [
      ["到阵", 1, 1],
      ["手刃", 1, 7],
      ["没赢过？", 1, 0],
    ],
  );
  assert.deepEqual(reportTitleChips({ events: [] }), []);

  const [arrive, stab, zero] = reportEvents(data);
  assert.equal(reportEventTitle(arrive), "到阵");
  assert.equal(reportEventName(stab), "乙话事人");
  assert.deepEqual(reportEventDetailParts(arrive), ["话事人 track", "半决赛 A首次出场"]);
  assert.deepEqual(reportEventDetailParts(stab), [
    "话事人 track",
    "对手：甲话事人",
    "半决赛 A手刃宿敌",
  ]);
  assert.deepEqual(reportEventDetailParts(zero), ["宝可梦 track", "第 3 手"]);
  assert.deepEqual(reportEventDetailParts({ counterpart_id: 9, board: "pokemon", note: "  " }), [
    "宝可梦 track",
    "对手：#9",
  ]);
  assert.equal(boardLabel("captain"), "话事人");
  assert.equal(boardLabel("pokemon"), "宝可梦");
  assert.equal(boardLabel(null), "");
  assert.equal(reportEventName({ player_id: 5 }), "玩家 #5");
  assert.equal(reportEventName(null), "未知玩家");
  assert.equal(reportEventTitle(null), "未知称号");
  assert.deepEqual(reportEvents(null), []);
  assert.equal(reportRankChanges(data).length, 3);
  assert.deepEqual(reportRankChanges(null), []);
});

test("名次变化文案：新上榜 / 反超登顶 / 负数 / 零分 / 未上榜", () => {
  assert.equal(rankText(null), "未上榜");
  assert.equal(rankText(3), "第 3 名");
  assert.equal(rankMovementText({ rank_before: 2, rank_after: 1 }), "上升 1 位");
  assert.equal(rankMovementText({ rank_before: 1, rank_after: 3 }), "下降 2 位");
  assert.equal(rankMovementText({ rank_before: 2, rank_after: 2 }), "名次不变");
  assert.equal(rankMovementText({ rank_before: null, rank_after: 4 }), "");
  assert.equal(rankMovementText({ is_new: true, rank_before: 1, rank_after: 2 }), "");
  assert.equal(rankMovementText(null), "");

  const comeback = rankChangeInfo(makeReport().rank_changes[0]);
  assert.equal(comeback.nickname, "乙话事人");
  assert.equal(comeback.deltaText, "+8");
  assert.equal(comeback.totalText, "总分 3 → 11");
  assert.equal(comeback.rankText, "名次 第 2 名 → 第 1 名");
  assert.equal(comeback.movementText, "上升 1 位");
  assert.equal(comeback.badge, "反超登顶");
  assert.equal(comeback.badgeClass, "badge badge-warn");
  assert.equal(comeback.isComebackTop, true);

  const fresh = rankChangeInfo(makeReport().rank_changes[1]);
  assert.equal(fresh.rankText, "名次 未上榜 → 第 4 名");
  assert.equal(fresh.badge, "新上榜");
  assert.equal(fresh.badgeClass, "badge badge-mine");
  assert.equal(fresh.movementText, "");
  assert.equal(rankChangeSummary(makeReport().rank_changes[1]), "甲话事人 +1 · 总分 0 → 1 · 名次 未上榜 → 第 4 名 · 新上榜");

  // 后端对首次得分者也会给出 rank_before（全员 0 分并列第 1），展示上按未上榜处理。
  const freshWithBackendRank = rankChangeInfo({
    player_id: 12,
    nickname: "首次得分",
    delta: 4,
    total_before: 0,
    total_after: 4,
    rank_before: 1,
    rank_after: 2,
    rank_change: -1,
    is_new: true,
    is_comeback_top: false,
    badge: "新上榜",
  });
  assert.equal(freshWithBackendRank.rankText, "名次 未上榜 → 第 2 名");
  assert.equal(freshWithBackendRank.movementText, "");
  assert.equal(freshWithBackendRank.rankBeforeText, "未上榜");

  const flat = rankChangeInfo(makeReport().rank_changes[2]);
  assert.equal(flat.deltaText, "0");
  assert.equal(flat.badge, "");
  assert.equal(flat.movementText, "名次不变");

  const negative = rankChangeInfo({
    player_id: 9,
    nickname: "负分选手",
    delta: -7,
    total_before: 5,
    total_after: -2,
    rank_before: 4,
    rank_after: 12,
    badge: null,
    is_new: false,
    is_comeback_top: false,
  });
  assert.equal(negative.deltaText, "-7");
  assert.equal(negative.totalText, "总分 5 → -2");
  assert.equal(negative.movementText, "下降 8 位");
  assert.equal(negative.badge, "");

  // badge 缺失时按 is_new / is_comeback_top 兜底。
  assert.equal(rankChangeBadge({ is_comeback_top: true }), "反超登顶");
  assert.equal(rankChangeBadge({ is_new: true }), "新上榜");
  assert.equal(rankChangeBadgeClass({ badge: null, is_new: true }), "badge badge-mine");
  assert.equal(rankChangeInfo(null), null);
  assert.equal(rankChangeSummary(null), "");
});

test("下一场已确定对阵：标题、双方与成员", () => {
  const info = nextMatchInfo(makeReport().next_match);
  assert.equal(info.title, "半决赛 B");
  assert.equal(info.sideA, "3 号种子队（丙话事人）");
  assert.equal(info.sideB, "4 号种子队（丁话事人）");
  assert.equal(info.text, "半决赛 B：3 号种子队（丙话事人） vs 4 号种子队（丁话事人）");
  assert.deepEqual(info.membersA.map((m) => m.nickname), ["丙话事人"]);
  assert.deepEqual(info.membersB.map((m) => m.nickname), ["丁话事人"]);
  assert.equal(info.matchId, 13);
  assert.equal(nextMatchInfo(null), null);
  const final = nextMatchInfo({ id: 14, stage: "final", slot: 1, team_a: 2, team_b: 3 });
  assert.equal(final.title, "决赛");
  assert.equal(final.sideA, "队 #2");
  assert.equal(final.text, "决赛：队 #2 vs 队 #3");
});

test("战报错误：404 pending/void/incomplete/not_found、400、网络错误", () => {
  const pendingErr = {
    status: 404,
    code: "not_found",
    message: "该场尚未录入结果，暂无战报",
    body: { detail: { detail: "该场尚未录入结果，暂无战报", code: "not_found", match_status: "pending" } },
  };
  assert.equal(extractReportMatchStatus(pendingErr), "pending");
  const pending = reportErrorInfo(pendingErr);
  assert.equal(pending.kind, "pending");
  assert.equal(pending.canPoll, true);
  assert.ok(pending.title.includes("尚未录入"));
  assert.ok(pending.text.includes("自动刷新"));

  const voidErr = {
    status: 404,
    message: "该场已作废（void），暂无战报",
    body: { detail: { detail: "该场已作废（void），暂无战报", code: "not_found", match_status: "void" } },
  };
  const voidInfo = reportErrorInfo(voidErr);
  assert.equal(voidInfo.kind, "void");
  assert.equal(voidInfo.canPoll, true);
  assert.ok(voidInfo.title.includes("作废"));
  assert.ok(voidInfo.text.includes("void"));

  // body 缺失时从 message 推断。
  assert.equal(extractReportMatchStatus({ status: 404, message: "该场已作废（void），暂无战报" }), "void");
  assert.equal(extractReportMatchStatus({ status: 404, message: "该场尚未录入结果，暂无战报" }), "pending");

  const incomplete = reportErrorInfo({ status: 404, message: "该场结果数据不完整，暂无战报" });
  assert.equal(incomplete.kind, "incomplete");
  assert.ok(incomplete.title.includes("不完整"));

  const missing = reportErrorInfo({ status: 404, message: "战报不存在" });
  assert.equal(missing.kind, "not_found");
  assert.equal(missing.canPoll, true);
  assert.ok(missing.text.includes("尚未录入结果或已作废"));

  const invalid = reportErrorInfo({ status: 400, message: "bad" });
  assert.equal(invalid.kind, "invalid");
  assert.equal(invalid.canPoll, false);

  const net = reportErrorInfo({ status: 0, message: "网络异常，请检查网络后重试" });
  assert.equal(net.kind, "error");
  assert.equal(net.canPoll, false);
  assert.equal(net.text, "网络异常，请检查网络后重试");
});

test("状态指纹随 payload 变化", () => {
  const a = makeReport();
  const b = makeReport();
  assert.equal(reportFingerprint(a), reportFingerprint(b));
  const c = makeReport({ status: "official", official: true, provisional: false });
  assert.notEqual(reportFingerprint(a), reportFingerprint(c));
  assert.equal(reportFingerprint(null), "");
});

test("nextMatchInfo 对已结束的下一场给胜者/比分/判负信息", () => {
  const info = nextMatchInfo({
    id: 3,
    stage: "final",
    slot: 1,
    stage_label: "决赛",
    team_a: 1,
    team_b: 4,
    team_a_info: { seed_no: 1, captain_nickname: "正式01" },
    team_b_info: { seed_no: 4, captain_nickname: "正式04" },
    status: "forfeit",
    winner_team: 1,
    score_a: null,
    score_b: null,
  });
  assert.equal(info.finished, true);
  assert.equal(info.isForfeit, true);
  assert.equal(info.winnerLabel, "1 号种子队（正式01）");
  assert.equal(info.matchId, 3);
  const pending = nextMatchInfo({
    id: 3, stage: "final", team_a: 1, team_b: 4, status: "pending",
    team_a_info: { seed_no: 1 }, team_b_info: { seed_no: 4 },
  });
  assert.equal(pending.finished, false);
});
