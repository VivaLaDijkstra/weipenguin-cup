import test from "node:test";
import assert from "node:assert/strict";

import {
  OPS_API,
  OPS_DISPUTE_FILTERS,
  OPS_REPORT_FILTERS,
  auditActionLabel,
  auditActorLabel,
  auditTargetLabel,
  buildDeclineCaptainPayload,
  buildDeletePlayerPayload,
  buildDisputeResolvePayload,
  buildEndSeasonPayload,
  buildExcludeCandidatePayload,
  buildExtendScoreLockPayload,
  buildLeagueUrlPayload,
  buildLoginPayload,
  buildMatchResultPayload,
  buildNoShowPayload,
  buildReportResolvePayload,
  buildResetPasswordPayload,
  buildRosterChangePayload,
  buildScoreCorrectPayload,
  buildSeasonInitPayload,
  buildSettleConfirmPayload,
  buildSettlePreviewPayload,
  buildSubstituteRows,
  buildWithdrawCaptainPayload,
  candidatePlayers,
  declineCaptainResultMessage,
  deletePlayerResultMessage,
  disputeResolveResultMessage,
  excludedCandidates,
  filterPlayers,
  formatAuditPayload,
  formatConfidence,
  formatExtracted,
  formatMmr,
  isOpsAuthError,
  matchResultMessage,
  noShowResultMessage,
  parsePlayedAtInput,
  periodControlsState,
  playerLabel,
  playerStatusLabel,
  reportResolveResultMessage,
  rosterChangeResultMessage,
  seasonControlsState,
  settlementResultMessage,
  sortedCaptains,
  sortAuditItems,
  substituteCandidateOptions,
  teamEverMembers,
  summarizeSettlementResult,
  teamLabel,
  teamMembers,
  toDatetimeLocalValue,
  validateLeagueUrl,
  validateNewPassword,
  withdrawCaptainResultMessage,
} from "./ops-utils.js";

test("OPS_API 路径与后端路由一致", () => {
  assert.equal(OPS_API.state, "/api/ops/state");
  assert.equal(OPS_API.login, "/api/ops/login");
  assert.equal(OPS_API.logoutAll, "/api/ops/logout-all");
  assert.equal(OPS_API.seasonInit, "/api/ops/season/init");
  assert.equal(OPS_API.excludeCandidate(12), "/api/ops/season/candidates/12/exclude");
  assert.equal(OPS_API.withdrawCaptain(7), "/api/ops/season/captains/7/withdraw");
  assert.equal(OPS_API.declineCaptain(8), "/api/ops/season/captains/8/decline");
  assert.equal(OPS_API.resetPassword(3), "/api/ops/players/3/reset-password");
  assert.equal(OPS_API.playerDelete(3), "/api/ops/players/3/delete");
  assert.equal(OPS_API.matchResult(5), "/api/ops/matches/5/result");
  assert.equal(OPS_API.rosterChange(2), "/api/ops/periods/2/roster-change");
  assert.equal(OPS_API.noShow(2), "/api/ops/periods/2/no-show");
  assert.equal(OPS_API.settle(2), "/api/ops/periods/2/settle");
  assert.equal(OPS_API.disputes("appealed"), "/api/ops/score-disputes?status=appealed");
  assert.equal(OPS_API.resolveDispute(9), "/api/ops/score-disputes/9/resolve");
  assert.equal(OPS_API.disputeImage(9, "appeal"), "/api/ops/score-disputes/9/image?kind=appeal");
  assert.equal(OPS_API.reports("pending_manual"), "/api/ops/player-reports?status=pending_manual");
  assert.equal(OPS_API.resolveReport(4), "/api/ops/player-reports/4/resolve");
  assert.equal(OPS_API.reportImage(4, "statement"), "/api/ops/player-reports/4/image?kind=statement");
  assert.equal(OPS_API.audit(100), "/api/ops/audit?limit=100");
  assert.deepEqual(buildSettlePreviewPayload(), {});
  assert.deepEqual(buildSettleConfirmPayload(), { confirm: true });
});

test("筛选与选项常量覆盖后端支持的枚举", () => {
  assert.deepEqual(
    OPS_DISPUTE_FILTERS.map((item) => item.value),
    ["all", "pending_confirm", "pending_manual", "appealed"],
  );
  assert.deepEqual(
    OPS_REPORT_FILTERS.map((item) => item.value),
    ["all", "pending_manual", "resolved_upheld", "resolved_dismissed"],
  );
});

test("登录 payload 不裁剪口令且拒绝空值", () => {
  assert.equal(buildLoginPayload("").ok, false);
  assert.equal(buildLoginPayload("   ").payload.password, "   ");
  const ok = buildLoginPayload("correct horse battery");
  assert.equal(ok.ok, true);
  assert.deepEqual(ok.payload, { password: "correct horse battery" });
});

test("联赛链接校验：仅 http(s)、无空白、≤500", () => {
  assert.equal(validateLeagueUrl("https://example.test/league").ok, true);
  assert.equal(validateLeagueUrl("http://example.test").value, "http://example.test");
  assert.equal(validateLeagueUrl("ftp://example.test").ok, false);
  assert.equal(validateLeagueUrl("javascript:alert(1)").ok, false);
  assert.equal(validateLeagueUrl("https://example.test/a b").ok, false);
  assert.equal(validateLeagueUrl(`https://example.test/${"a".repeat(500)}`).ok, false);
  assert.equal(validateLeagueUrl("", { required: true }).ok, false);
  assert.equal(validateLeagueUrl("", { required: false }).ok, true);
  assert.equal(buildLeagueUrlPayload("").ok, false);
  assert.deepEqual(buildLeagueUrlPayload(" https://example.test/x ").payload, {
    league_url: "https://example.test/x",
  });
});

test("初始化赛季 payload 校验名称/期数/可选链接", () => {
  const ok = buildSeasonInitPayload({
    name: " S1 ",
    periods_total: "4",
    league_url: "",
  });
  assert.equal(ok.ok, true);
  assert.deepEqual(ok.payload, { name: "S1", periods_total: 4 });

  const withUrl = buildSeasonInitPayload({
    name: "S1",
    periods_total: 4,
    league_url: "https://example.test/league",
  });
  assert.equal(withUrl.payload.league_url, "https://example.test/league");

  const bad = buildSeasonInitPayload({ name: "", periods_total: "0", league_url: "bad" });
  assert.equal(bad.ok, false);
  assert.ok(bad.errors.name);
  assert.ok(bad.errors.periods_total);
  assert.ok(bad.errors.league_url);
});

test("顺延公示 payload 校验分钟数与原因", () => {
  const ok = buildExtendScoreLockPayload({ minutes: "30", reason: " 等待申诉 " });
  assert.equal(ok.ok, true);
  assert.deepEqual(ok.payload, { minutes: 30, reason: "等待申诉" });
  assert.equal(buildExtendScoreLockPayload({ minutes: "0", reason: "x" }).ok, false);
  assert.equal(buildExtendScoreLockPayload({ minutes: "10081", reason: "x" }).ok, false);
  assert.equal(buildExtendScoreLockPayload({ minutes: "1.5", reason: "x" }).ok, false);
  assert.equal(buildExtendScoreLockPayload({ minutes: 10, reason: "" }).ok, false);
});

test("更正分数 payload 支持字符串 ID、可选 evidence", () => {
  const ok = buildScoreCorrectPayload({
    player_id: "12",
    mmr: "5200",
    reason: "截图复核",
    evidence: " 截图 #1 ",
  });
  assert.equal(ok.ok, true);
  assert.deepEqual(ok.payload, {
    player_id: 12,
    mmr: 5200,
    reason: "截图复核",
    evidence: "截图 #1",
  });
  const noEvidence = buildScoreCorrectPayload({
    player_id: 12,
    mmr: 5200,
    reason: "截图复核",
    evidence: "",
  });
  assert.equal("evidence" in noEvidence.payload, false);
  assert.equal(buildScoreCorrectPayload({ player_id: 0, mmr: 1, reason: "x" }).ok, false);
  assert.equal(buildScoreCorrectPayload({ player_id: 1, mmr: 0, reason: "x" }).ok, false);
  assert.equal(buildScoreCorrectPayload({ player_id: 1, mmr: 20001, reason: "x" }).ok, false);
  assert.equal(buildScoreCorrectPayload({ player_id: 1, mmr: 5000, reason: "" }).ok, false);
});

test("原因类 payload 必填并限制长度", () => {
  assert.equal(buildExcludeCandidatePayload({ reason: "" }).ok, false);
  assert.deepEqual(buildExcludeCandidatePayload({ reason: " 违规 " }).payload, {
    reason: "违规",
  });
  assert.equal(buildWithdrawCaptainPayload({ reason: "" }).ok, false);
  assert.equal(buildDeclineCaptainPayload({ reason: "   " }).ok, false);
  assert.equal(buildEndSeasonPayload({ reason: "" }).ok, false);
  const long = "x".repeat(501);
  assert.equal(buildEndSeasonPayload({ reason: long }).ok, false);
  assert.equal(buildDeclineCaptainPayload({ reason: " 不接 " }).payload.reason, "不接");
  assert.equal(buildWithdrawCaptainPayload({ reason: " 退出 " }).payload.reason, "退出");
});

test("重置密码校验 6–32 位且不能全空白", () => {
  assert.equal(validateNewPassword("").ok, false);
  assert.equal(validateNewPassword("12345").ok, false);
  assert.equal(validateNewPassword("      ").ok, false);
  assert.equal(validateNewPassword("a".repeat(33)).ok, false);
  assert.deepEqual(buildResetPasswordPayload({ new_password: " abc123 " }).payload, {
    new_password: " abc123 ",
  });
  assert.equal(buildResetPasswordPayload({}).ok, false);
});

test("删除/匿名化 payload 校验 mode 与原因", () => {
  assert.deepEqual(buildDeletePlayerPayload({ mode: "anonymize", reason: "申请" }).payload, {
    mode: "anonymize",
    reason: "申请",
  });
  assert.equal(buildDeletePlayerPayload({ mode: "delete", reason: "" }).ok, false);
  assert.equal(buildDeletePlayerPayload({ mode: "drop", reason: "x" }).ok, false);
});

test("分数异议复核 payload：correct 必填 MMR，reject 不带 MMR", () => {
  const correct = buildDisputeResolvePayload({
    decision: "correct",
    mmr: "5300",
    reason: "截图正确",
  });
  assert.equal(correct.ok, true);
  assert.deepEqual(correct.payload, { decision: "correct", mmr: 5300, reason: "截图正确" });

  const missingMmr = buildDisputeResolvePayload({
    decision: "correct",
    mmr: "",
    reason: "截图正确",
  });
  assert.equal(missingMmr.ok, false);
  assert.ok(missingMmr.errors.mmr);

  const reject = buildDisputeResolvePayload({
    decision: "reject",
    mmr: "bad",
    reason: "分数一致",
  });
  assert.equal(reject.ok, true);
  assert.deepEqual(reject.payload, { decision: "reject", reason: "分数一致" });

  assert.equal(
    buildDisputeResolvePayload({ decision: "maybe", mmr: 1, reason: "x" }).ok,
    false,
  );
  assert.equal(
    buildDisputeResolvePayload({ decision: "reject", reason: "" }).ok,
    false,
  );
});

test("举报裁决 payload：dismiss 强制 none，uphold+correct_mmr 校验 MMR", () => {
  const dismiss = buildReportResolvePayload({
    decision: "dismiss",
    action: "delete",
    mmr: "999",
    reason: "证据不足",
  });
  assert.equal(dismiss.ok, true);
  assert.deepEqual(dismiss.payload, {
    decision: "dismiss",
    action: "none",
    reason: "证据不足",
  });

  const upholdNone = buildReportResolvePayload({
    decision: "uphold",
    action: "",
    reason: "违规",
  });
  assert.deepEqual(upholdNone.payload, {
    decision: "uphold",
    action: "none",
    reason: "违规",
  });

  const correct = buildReportResolvePayload({
    decision: "uphold",
    action: "correct_mmr",
    mmr: 4800,
    reason: "小号",
  });
  assert.deepEqual(correct.payload, {
    decision: "uphold",
    action: "correct_mmr",
    mmr: 4800,
    reason: "小号",
  });
  assert.equal(
    buildReportResolvePayload({
      decision: "uphold",
      action: "correct_mmr",
      mmr: "",
      reason: "小号",
    }).ok,
    false,
  );
  const exclude = buildReportResolvePayload({
    decision: "uphold",
    action: "exclude",
    mmr: "",
    reason: "违规",
  });
  assert.equal(exclude.ok, true);
  assert.equal("mmr" in exclude.payload, false);
  assert.equal(
    buildReportResolvePayload({ decision: "uphold", action: "ban", reason: "x" }).ok,
    false,
  );
});

test("played_at：本地 datetime-local 转成带时区 ISO，空值返回 null", () => {
  assert.deepEqual(parsePlayedAtInput(""), { ok: true, iso: null, error: "" });
  const local = parsePlayedAtInput("2026-12-23T20:30");
  const expected = new Date(2026, 11, 23, 20, 30, 0, 0).toISOString();
  assert.equal(local.ok, true);
  assert.equal(local.iso, expected);
  assert.ok(local.iso.endsWith("Z"));

  const withSeconds = parsePlayedAtInput("2026-12-23T20:30:45");
  assert.equal(withSeconds.iso, new Date(2026, 11, 23, 20, 30, 45, 0).toISOString());

  const tz = parsePlayedAtInput("2026-12-23T20:30:00+08:00");
  assert.deepEqual(tz, { ok: true, iso: "2026-12-23T12:30:00.000Z", error: "" });

  const invalid = parsePlayedAtInput("2026-02-30T10:00");
  assert.equal(invalid.ok, false);
  assert.equal(parsePlayedAtInput("not-a-date").ok, false);
  assert.equal(parsePlayedAtInput("2026-12-23T25:00").ok, false);
});

test("toDatetimeLocalValue 与 parsePlayedAtInput 往返保持同一时刻", () => {
  const source = "2026-12-23T12:30:45.000+00:00";
  const localValue = toDatetimeLocalValue(source);
  assert.match(localValue, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$/);
  const parsed = parsePlayedAtInput(localValue);
  assert.equal(parsed.ok, true);
  assert.equal(parsed.iso, "2026-12-23T12:30:45.000Z");
  assert.equal(toDatetimeLocalValue(""), "");
  assert.equal(toDatetimeLocalValue("bogus"), "");
});

test("赛果 payload：done/forfeit 必填胜者，pending/void 忽略胜者与时间", () => {
  const done = buildMatchResultPayload({
    status: "done",
    winner_team: "3",
    score_a: "2",
    score_b: "1",
    dota_match_id: " 123456 ",
    note: " 第一局 ",
    played_at: "2026-12-23T20:30",
  });
  assert.equal(done.ok, true);
  assert.equal(done.payload.status, "done");
  assert.equal(done.payload.winner_team, 3);
  assert.equal(done.payload.score_a, 2);
  assert.equal(done.payload.score_b, 1);
  assert.equal(done.payload.dota_match_id, "123456");
  assert.equal(done.payload.note, "第一局");
  assert.equal(done.payload.played_at, new Date(2026, 11, 23, 20, 30).toISOString());

  const missingWinner = buildMatchResultPayload({ status: "forfeit" });
  assert.equal(missingWinner.ok, false);
  assert.ok(missingWinner.errors.winner_team);
  assert.equal(missingWinner.payload, null);

  const negativeScore = buildMatchResultPayload({
    status: "done",
    winner_team: 1,
    score_a: "-1",
  });
  assert.equal(negativeScore.ok, false);
  assert.ok(negativeScore.errors.score_a);

  const pending = buildMatchResultPayload({
    status: "pending",
    winner_team: 3,
    score_a: "2",
    score_b: "1",
    played_at: "2026-12-23T20:30",
    note: "重赛",
  });
  assert.equal(pending.ok, true);
  assert.deepEqual(pending.payload, { status: "pending", note: "重赛" });

  const voidMatch = buildMatchResultPayload({ status: "void", winner_team: 1 });
  assert.deepEqual(voidMatch.payload, { status: "void" });

  assert.equal(buildMatchResultPayload({ status: "unknown" }).ok, false);
  assert.equal(
    buildMatchResultPayload({ status: "done", winner_team: 1, note: "x".repeat(501) }).ok,
    false,
  );
  assert.equal(
    buildMatchResultPayload({
      status: "done",
      winner_team: 1,
      dota_match_id: "x".repeat(65),
    }).ok,
    false,
  );
});

test("名单变更 payload：substitute 必填且不能同人，less_one 忽略 in_player_id", () => {
  const sub = buildRosterChangePayload({
    team_id: "1",
    kind: "substitute",
    out_player_id: "5",
    in_player_id: "9",
    note: "请假",
  });
  assert.equal(sub.ok, true);
  assert.deepEqual(sub.payload, {
    team_id: 1,
    kind: "substitute",
    out_player_id: 5,
    in_player_id: 9,
    note: "请假",
  });
  assert.equal(
    buildRosterChangePayload({
      team_id: 1,
      kind: "substitute",
      out_player_id: 5,
      in_player_id: 5,
    }).ok,
    false,
  );
  assert.equal(
    buildRosterChangePayload({
      team_id: 1,
      kind: "substitute",
      out_player_id: 5,
      in_player_id: "",
    }).ok,
    false,
  );
  const less = buildRosterChangePayload({
    team_id: 1,
    kind: "less_one",
    out_player_id: 5,
    in_player_id: 9,
  });
  assert.equal(less.ok, true);
  assert.deepEqual(less.payload, { team_id: 1, kind: "less_one", out_player_id: 5 });
  assert.equal(
    buildRosterChangePayload({ team_id: "", kind: "less_one", out_player_id: 5 }).ok,
    false,
  );
});

test("放鸽子 payload 校验队伍和玩家", () => {
  assert.deepEqual(buildNoShowPayload({ team_id: 2, player_id: 4, note: "未到" }).payload, {
    team_id: 2,
    player_id: 4,
    note: "未到",
  });
  assert.equal(buildNoShowPayload({ team_id: 0, player_id: 4 }).ok, false);
  assert.equal(buildNoShowPayload({ team_id: 2, player_id: null }).ok, false);
});

test("玩家搜索按昵称/ID 过滤，空查询返回全部", () => {
  const players = [
    { player_id: 1, nickname: "Alice" },
    { player_id: 12, nickname: "Bob" },
    { player_id: 3, nickname: "alice2" },
  ];
  assert.equal(filterPlayers(players, "").length, 3);
  assert.deepEqual(
    filterPlayers(players, "ALI").map((p) => p.player_id),
    [1, 3],
  );
  assert.deepEqual(
    filterPlayers(players, "#12").map((p) => p.player_id),
    [12],
  );
  assert.deepEqual(
    filterPlayers(players, "12").map((p) => p.player_id),
    [12],
  );
  assert.deepEqual(filterPlayers(players, "zzz"), []);
});

test("候选/排除候选派生与 captS 排序", () => {
  const state = {
    players: [
      { player_id: 1, willing_captain: true, excluded: false, candidate: true },
      { player_id: 2, willing_captain: true, excluded: true, candidate: false },
      { player_id: 3, willing_captain: false, excluded: false, candidate: false },
      // Late willing signup: backend marks candidate=false; UI must not treat
      // willing_captain alone as candidate.
      { player_id: 4, willing_captain: true, excluded: false, candidate: false },
    ],
  };
  assert.deepEqual(
    candidatePlayers(state).map((p) => p.player_id),
    [1],
  );
  assert.deepEqual(
    excludedCandidates(state).map((p) => p.player_id),
    [2],
  );
  const sorted = sortedCaptains([
    { player_id: 2, status: "withdrawn", seed_no: 1 },
    { player_id: 3, status: "active", seed_no: 2 },
    { player_id: 1, status: "active", seed_no: 1 },
  ]);
  assert.deepEqual(
    sorted.map((c) => c.player_id),
    [1, 3, 2],
  );
});

test("候补派生：投票排名 5/6 + 在任候补 + 已拒绝", () => {
  const state = {
    captains: [
      { player_id: 10, nickname: "甲", status: "active", elected_via: "main", seed_no: 1 },
      { player_id: 11, nickname: "戊", status: "active", elected_via: "substitute", seed_no: 4 },
      { player_id: 12, nickname: "己", status: "withdrawn", elected_via: "substitute" },
    ],
    captain_declines: [
      { player_id: 12, nickname: "己", reason: "临时有事", created_at: "2026-12-23T00:00:00Z" },
    ],
  };
  const vote = {
    ranking: [
      { rank: 1, player_id: 10, nickname: "甲", elected: true, substitute: false },
      { rank: 5, player_id: 11, nickname: "戊", elected: false, substitute: true },
      { rank: 6, player_id: 12, nickname: "己", elected: false, substitute: true },
    ],
  };
  const rows = buildSubstituteRows(state, vote);
  assert.equal(rows.length, 2);
  assert.deepEqual(
    rows.map((r) => [r.player_id, r.rank, r.status]),
    [
      [11, 5, "active"],
      [12, 6, "declined"],
    ],
  );
  assert.equal(rows[0].declined, false);
  assert.equal(rows[1].declined, true);
  assert.equal(rows[1].decline_reason, "临时有事");

  // 无 vote 数据时也能从 captains/declines 推导
  const fallback = buildSubstituteRows(state, null);
  assert.deepEqual(
    fallback.map((r) => r.player_id),
    [11, 12],
  );
});

test("seasonControlsState 按阶段给出可用性", () => {
  const base = {
    season: { id: 1, status: "signup", periods_total: 4 },
    status: "signup",
    thresholds: { need_players: 2, need_candidates: 0, met: false },
    current_period: null,
  };
  const signupBlocked = seasonControlsState(base);
  assert.equal(signupBlocked.canInit, false);
  assert.equal(signupBlocked.canCloseRegistration, false);
  assert.equal(signupBlocked.closeRegistrationBlocked, true);
  assert.match(signupBlocked.closeRegistrationHint, /还差 2 名有效报名者/);
  assert.equal(signupBlocked.canSeedTitles, true);

  const signupMet = seasonControlsState({
    ...base,
    thresholds: { need_players: 0, need_candidates: 0, met: true },
  });
  assert.equal(signupMet.canCloseRegistration, true);

  const noSeason = seasonControlsState({ status: null, season: null });
  assert.equal(noSeason.canInit, true);
  assert.equal(noSeason.hasSeason, false);

  const publicPhase = seasonControlsState({
    season: { id: 1, status: "score_public", periods_total: 4 },
    status: "score_public",
    thresholds: { met: true, need_players: 0, need_candidates: 0 },
    current_period: null,
  });
  assert.equal(publicPhase.canCloseRegistration, false);
  assert.equal(publicPhase.canReopenRegistration, false);
  assert.equal(publicPhase.canRelockInitialRoster, true);
  assert.equal(publicPhase.relockStage, true);
  assert.equal(publicPhase.canLockScore, true);
  assert.equal(publicPhase.canScoreCorrect, true);
  assert.equal(publicPhase.canOpenVote, false);

  const locked = seasonControlsState({
    season: { id: 1, status: "score_locked", periods_total: 4 },
    status: "score_locked",
    thresholds: { met: true },
    current_period: null,
  });
  assert.equal(locked.canReopenRegistration, false);
  assert.equal(locked.canRelockInitialRoster, true);
  assert.equal(locked.canOpenVote, true);
  assert.equal(locked.canScoreCorrect, false);

  const relockBlocked = seasonControlsState({
    season: { id: 1, status: "score_public", periods_total: 4 },
    status: "score_public",
    thresholds: { met: false, need_players: 1, need_candidates: 1 },
    relock: {
      allowed_stage: true,
      needed: true,
      met: false,
      registered_count: 19,
      candidate_count: 3,
      need_players: 1,
      need_candidates: 1,
    },
    current_period: null,
  });
  assert.equal(relockBlocked.canRelockInitialRoster, false);
  assert.match(relockBlocked.closeRegistrationHint, /当前人数不足/);
  assert.match(relockBlocked.closeRegistrationHint, /还差 1 名报名者/);
  assert.match(relockBlocked.closeRegistrationHint, /还差 1 位愿意当话事人的报名者/);

  const vote = seasonControlsState({
    season: { id: 1, status: "captain_vote", periods_total: 4 },
    status: "captain_vote",
    thresholds: { met: true },
    current_period: null,
  });
  assert.equal(vote.canCloseVote, true);
  assert.equal(vote.canExcludeCandidates, false);

  const captainsSet = seasonControlsState({
    season: { id: 1, status: "captains_set", periods_total: 4 },
    status: "captains_set",
    thresholds: { met: true },
    current_period: null,
  });
  assert.equal(captainsSet.canWithdrawCaptain, true);
  assert.equal(captainsSet.canDeclineCaptain, true);
  assert.equal(captainsSet.canOpenNextPeriod, true);
  assert.equal(captainsSet.canSeedTitles, true);

  const ongoingUnsettled = seasonControlsState({
    season: { id: 1, status: "ongoing", periods_total: 4 },
    status: "ongoing",
    thresholds: { met: true },
    current_period: { id: 3, period_no: 1, status: "drafted" },
  });
  assert.equal(ongoingUnsettled.canOpenNextPeriod, false);
  assert.equal(ongoingUnsettled.hasUnsettledPeriod, true);

  const ongoingSettledLast = seasonControlsState({
    season: { id: 1, status: "ongoing", periods_total: 1 },
    status: "ongoing",
    thresholds: { met: true },
    current_period: { id: 3, period_no: 1, status: "settled" },
  });
  assert.equal(ongoingSettledLast.canOpenNextPeriod, false);

  const ended = seasonControlsState({
    season: { id: 1, status: "ended_early", periods_total: 4 },
    status: "ended_early",
    thresholds: { met: true },
    current_period: { id: 1, period_no: 1, status: "drafting" },
  });
  assert.equal(ended.canEndSeason, false);
  assert.equal(ended.canWithdrawCaptain, false);
  assert.equal(ended.canConfirmSettle, undefined);
});

test("periodControlsState 根据期次/赛季状态控制操作", () => {
  const drafted = periodControlsState(
    { status: "ongoing", current_period: { id: 5, period_no: 1, status: "drafted" } },
    { period: { id: 5, period_no: 1, status: "drafted" } },
    { teams: [{ team_id: 1 }], matches: [] },
  );
  assert.equal(drafted.hasPeriod, true);
  assert.equal(drafted.hasTeams, true);
  assert.equal(drafted.canEditMatch, true);
  assert.equal(drafted.canRosterChange, true);
  assert.equal(drafted.canNoShow, true);
  assert.equal(drafted.canConfirmSettle, true);

  const closed = periodControlsState(
    { status: "ongoing", current_period: { id: 5, status: "boarding" } },
    { period: { id: 5, status: "boarding" } },
    { teams: [] },
  );
  assert.equal(closed.canEditMatch, false);
  assert.equal(closed.canNoShow, false);
  assert.equal(closed.canConfirmSettle, false);

  const drafting = periodControlsState(
    { status: "ongoing", current_period: { id: 5, status: "drafting" } },
    { period: { id: 5, status: "drafting" } },
    { teams: [] },
  );
  assert.equal(drafting.canNoShow, true);
  assert.equal(drafting.canRosterChange, false);

  const settled = periodControlsState(
    { status: "ongoing", current_period: { id: 5, status: "settled" } },
    { period: { id: 5, status: "settled" } },
    { teams: [], matches: [] },
  );
  assert.equal(settled.canEditMatch, false);
  assert.equal(settled.canNoShow, false);
  assert.equal(settled.canPreviewSettle, true);
  assert.equal(settled.canConfirmSettle, false);

  const ended = periodControlsState(
    { status: "ended_early", current_period: { id: 5, status: "drafted" } },
    { period: { id: 5, status: "drafted" } },
    { teams: [{ team_id: 1 }] },
  );
  assert.equal(ended.canEditMatch, false);
  assert.equal(ended.canConfirmSettle, false);
});

test("teamLabel / teamMembers 兼容 bracket 队伍与赛果 brief", () => {
  const bracketTeam = {
    team_id: 4,
    seed_no: 2,
    captain: { player_id: 9, nickname: "阿明" },
    members: [
      { player_id: 9, nickname: "阿明", role: "captain", is_captain: true, sp: 55 },
      { player_id: 21, nickname: "小乙", role: "pokemon", sp: 50 },
    ],
  };
  assert.equal(teamLabel(bracketTeam), "2 号种子队（阿明）");
  assert.equal(teamLabel({ team_id: 4, seed_no: 2, captain_nickname: "阿明" }), "2 号种子队（阿明）");
  assert.equal(teamLabel({ team_id: 4, seed_no: 2, captain_nickname: null }), "2 号种子队");
  assert.equal(teamLabel({ team_id: 7 }), "队 #7");
  assert.equal(teamLabel(null), "待定");
  assert.deepEqual(
    teamMembers(bracketTeam).map((m) => [m.player_id, m.role]),
    [
      [9, "captain"],
      [21, "pokemon"],
    ],
  );
});

test("substituteCandidateOptions 排除在任话事人及四队成员，但不排除候选移出者", () => {
  const state = {
    players: [
      { player_id: 1, nickname: "队长", excluded: false },
      { player_id: 2, nickname: "队员", excluded: false },
      { player_id: 3, nickname: "被排除候选", excluded: true },
      { player_id: 4, nickname: "自由人", excluded: false },
      { player_id: 5, nickname: "在任队长", excluded: false },
    ],
    captains: [{ player_id: 5, status: "active" }],
  };
  const bracket = {
    teams: [
      {
        team_id: 1,
        members: [
          { player_id: 1, nickname: "队长", role: "captain" },
          { player_id: 2, nickname: "队员", role: "pokemon" },
        ],
      },
    ],
  };
  assert.deepEqual(
    substituteCandidateOptions(state, bracket, 1).map((p) => p.player_id),
    [3, 4],
  );
});

test("识别摘要 / 置信度 / MMR 格式化", () => {
  assert.equal(formatConfidence(0.92), "92%");
  assert.equal(formatConfidence(1), "100%");
  assert.equal(formatConfidence(85), "85%");
  assert.equal(formatConfidence(null), "—");
  assert.equal(
    formatExtracted({ nickname: "甲", mmr: 5000, confidence: 0.9, raw: "x" }),
    "昵称：甲 · 识别 MMR：5000 · 置信度：90% · raw：x",
  );
  assert.equal(formatExtracted(null), "");
  assert.equal(formatExtracted("plain"), "plain");
  assert.equal(formatMmr(5000), "5000");
  assert.equal(formatMmr(null), "—");
  assert.equal(playerLabel({ player_id: 3, nickname: "甲", mmr: 5000 }), "#3 甲（MMR 5000）");
  assert.equal(playerLabel({ id: 4, nickname: "" }), "#4 玩家 #4");
  assert.equal(playerStatusLabel("registered"), "已报名");
  assert.equal(playerStatusLabel("active"), "有效");
  assert.equal(playerStatusLabel("weird"), "weird");
  assert.equal(playerStatusLabel(null), "—");
});

test("审计日志格式化与排序", () => {
  assert.equal(auditActorLabel({ actor_type: "ops" }), "运营");
  assert.equal(auditActorLabel({ actor_type: "player", actor_id: 9 }), "玩家 #9");
  assert.equal(auditActorLabel({ actor_type: "system" }), "系统");
  assert.equal(auditActorLabel(null), "—");
  assert.equal(
    auditTargetLabel({ target_type: "period_match", target_id: 3 }),
    "比赛 #3",
  );
  assert.equal(auditTargetLabel({ target_type: "title_defs", target_id: null }), "称号字典");
  assert.equal(auditTargetLabel({}), "—");
  assert.equal(auditActionLabel("ops.match_result"), "录入赛果");
  assert.equal(auditActionLabel("custom.action"), "custom.action");
  assert.equal(auditActionLabel(""), "—");
  assert.equal(formatAuditPayload({ a: 1 }), '{\n  "a": 1\n}');
  assert.equal(formatAuditPayload('{"b":2}'), '{\n  "b": 2\n}');
  assert.equal(formatAuditPayload(null), "（无 payload）");
  const sorted = sortAuditItems([
    { id: 1, created_at: "2026-01-01T00:00:00Z" },
    { id: 3, created_at: "2026-01-01T00:02:00Z" },
    { id: 2, created_at: "2026-01-01T00:01:00Z" },
  ]);
  assert.deepEqual(
    sorted.map((item) => item.id),
    [3, 2, 1],
  );
});

test("auth 错误判定：401 或无 cookie 过期 403 才回登录页", () => {
  assert.equal(isOpsAuthError({ status: 401, message: "请先登录运营台" }), true);
  assert.equal(isOpsAuthError({ status: 403, message: "运营登录已失效，请重新登录" }), true);
  assert.equal(isOpsAuthError({ status: 403, message: "跨站请求被拒绝" }), false);
  assert.equal(isOpsAuthError({ status: 409, message: "状态冲突" }), false);
  assert.equal(isOpsAuthError(null), false);
});

test("操作结果文案：删除/匿名化回退", () => {
  assert.match(
    deletePlayerResultMessage({
      player_id: 3,
      nickname: "甲",
      mode: "delete",
      actual_mode: "delete",
      deleted: true,
    }),
    /已删除玩家 #3（甲）/,
  );
  const fallback = deletePlayerResultMessage({
    player_id: 3,
    nickname: "已删除-3",
    mode: "anonymize",
    actual_mode: "anonymize",
    anonymized: true,
    fallback: true,
    fallback_reason: "stage_not_signup",
  });
  assert.match(fallback, /已匿名化玩家 #3/);
  assert.match(fallback, /当前不在报名期/);
  const explicit = deletePlayerResultMessage({
    player_id: 3,
    nickname: "已删除-3",
    actual_mode: "anonymize",
    fallback: false,
  });
  assert.match(explicit, /已匿名化玩家 #3/);
});

test("操作结果文案：话事人弃权/候补拒绝/放鸽子", () => {
  const withdraw = withdrawCaptainResultMessage({
    player_id: 9,
    nickname: "甲",
    already_withdrawn: false,
    penalty: { delta: -7, board: "pokemon", already_exists: false },
    substitute: { player_id: 11, nickname: "乙", rank: 5 },
    ended_early: false,
    current_period_effect: "applied",
  });
  assert.match(withdraw, /已登记 甲 弃权\/退出/);
  assert.match(withdraw, /临阵脱逃 -7/);
  assert.match(withdraw, /候补 乙（第 5 名）递补并重排种子/);
  assert.match(withdraw, /当前 idle 期席位已同步更新/);
  assert.match(
    withdrawCaptainResultMessage({ player_id: 9, nickname: "甲", already_withdrawn: true }),
    /幂等/,
  );
  const withdrawEnded = withdrawCaptainResultMessage({
    player_id: 9,
    nickname: "甲",
    penalty: { delta: -7, already_exists: true },
    substitute: null,
    ended_early: true,
    current_period_effect: "frozen",
  });
  assert.match(withdrawEnded, /赛季提前结束/);
  assert.match(withdrawEnded, /此前已记/);

  const decline = declineCaptainResultMessage({
    player_id: 12,
    nickname: "己",
    already_declined: false,
    removed_active: false,
    penalty: { delta: -7, already_exists: false },
    substitute: { player_id: 13, nickname: "庚", rank: 6 },
    vacancy_open: true,
  });
  assert.match(decline, /已登记 己 拒绝接任/);
  assert.match(decline, /记临阵脱逃 -7/);
  assert.match(decline, /庚（第 6 名）递补/);
  assert.match(
    declineCaptainResultMessage({ player_id: 12, nickname: "己", already_declined: true }),
    /幂等/,
  );
  const declineNoVacancy = declineCaptainResultMessage({
    player_id: 12,
    nickname: "己",
    penalty: { delta: -7, already_exists: false },
    substitute: null,
    vacancy_open: false,
  });
  assert.match(declineNoVacancy, /四席仍满/);

  assert.match(
    noShowResultMessage({ changed: false, player_id: 3 }, "甲"),
    /甲 在该队此前已登记放鸽子/,
  );
  const noShowCaptain = noShowResultMessage(
    {
      changed: true,
      captain: true,
      linhentaotao: null,
      linzhentaotao: { inserted: true, already_exists: false },
    },
    "甲",
  );
  assert.match(noShowCaptain, /记临阵脱逃 -7/);
  const noShowNoPenalty = noShowResultMessage(
    { changed: true, captain: true, linzhentaotao: null },
    "甲",
  );
  assert.match(noShowNoPenalty, /尚未开始选人，未记 -7/);
  const noShowNormal = noShowResultMessage({ changed: true, captain: false }, "乙");
  assert.match(noShowNormal, /不改变比赛成员名单/);
});

test("操作结果文案：异议/举报/赛果/名单变更", () => {
  assert.match(
    disputeResolveResultMessage({
      decision: "correct",
      target_nickname: "甲",
      old_mmr: 5000,
      new_mmr: 5200,
      old_sp: 50,
      new_sp: 52,
    }),
    /已更正 甲 的 MMR：5000 → 5200（SP 50 → 52）/,
  );
  assert.match(
    disputeResolveResultMessage({ decision: "reject", target_nickname: "甲" }),
    /已驳回 甲 的分数异议/,
  );

  assert.match(
    reportResolveResultMessage({ decision: "dismiss", target_nickname: "甲" }),
    /已驳回对 甲 的举报/,
  );
  const reportCorrect = reportResolveResultMessage({
    decision: "uphold",
    action: "correct_mmr",
    target_nickname: "甲",
    old_mmr: 5000,
    new_mmr: 4800,
    old_sp: 50,
    new_sp: 48,
  });
  assert.match(reportCorrect, /举报对 甲 成立（处置：更正 MMR）/);
  assert.match(reportCorrect, /MMR 5000 → 4800/);
  const reportFallback = reportResolveResultMessage({
    decision: "uphold",
    action: "anonymize",
    requested_action: "delete",
    target_nickname: "甲",
    player: {
      actual_mode: "anonymize",
      fallback: true,
      fallback_reason: "dependencies",
    },
  });
  assert.match(reportFallback, /存在关联数据/);
  assert.match(reportFallback, /自动转为匿名化/);
  const reportExclude = reportResolveResultMessage({
    decision: "uphold",
    action: "exclude",
    target_nickname: "甲",
    player: { actual_mode: "exclude", candidate_count: 5 },
  });
  assert.match(reportExclude, /剩余有效候选 5 位/);

  const matchMsg = matchResultMessage({
    changed: true,
    stage: "semi",
    slot: 1,
    status: "done",
    winner_team: 3,
    team_a: 3,
    team_a_info: { team_id: 3, seed_no: 1, captain_nickname: "甲" },
    team_b_info: { team_id: 4, seed_no: 2, captain_nickname: "乙" },
    final_slot_changed: true,
  });
  assert.match(matchMsg, /已保存 半决赛 A 赛果：已完成/);
  assert.match(matchMsg, /胜者 1 号种子队（甲）/);
  assert.match(matchMsg, /已同步更新决赛队伍/);
  assert.equal(matchResultMessage({ changed: false, final_slot_changed: false }), "赛果未发生变化。");

  assert.match(
    rosterChangeResultMessage({
      kind: "substitute",
      seq: 2,
      out_player_id: 5,
      in_player_id: 9,
      members: [1, 2, 3, 9, 10],
    }),
    /已登记替补（序号 #2）：换下玩家 #5，换上玩家 #9；该队当前成员 5 人/,
  );
  assert.match(
    rosterChangeResultMessage({
      kind: "less_one",
      seq: 1,
      out_player_id: 5,
      in_player_id: null,
      members: [1, 2, 3, 4],
    }),
    /已登记少打（序号 #1）：换下玩家 #5；该队当前成员 4 人/,
  );
});

test("结算摘要：预演结果渲染比赛/决赛/成员/称号/计数", () => {
  const preview = {
    ok: true,
    preview: true,
    confirmed: false,
    can_settle: true,
    period_id: 7,
    period_no: 1,
    status: "drafted",
    season_status: "ongoing",
    season_finished: false,
    summary: {
      match_count: 3,
      matches: [
        {
          id: 11,
          stage: "semi",
          slot: 1,
          stage_label: "半决赛 A",
          team_a: 1,
          team_b: 2,
          team_a_info: { team_id: 1, seed_no: 1, captain_nickname: "甲", team_sp: 100 },
          team_b_info: { team_id: 2, seed_no: 4, captain_nickname: "丁", team_sp: 95 },
          status: "done",
          winner_team: 1,
          score_a: 2,
          score_b: 0,
        },
        {
          id: 12,
          stage: "final",
          slot: 1,
          stage_label: "决赛",
          team_a: 1,
          team_b: 3,
          team_a_info: { team_id: 1, seed_no: 1, captain_nickname: "甲" },
          team_b_info: { team_id: 3, seed_no: 2, captain_nickname: "乙" },
          status: "forfeit",
          winner_team: 3,
          score_a: null,
          score_b: null,
        },
      ],
      final_teams: {
        team_a: { team_id: 1, seed_no: 1, captain_nickname: "甲" },
        team_b: { team_id: 3, seed_no: 2, captain_nickname: "乙" },
        winner: { team_id: 3, seed_no: 2, captain_nickname: "乙" },
      },
      event_count: 12,
      draft_event_count: 2,
      match_event_count: 10,
      once_mixed_event_count: 1,
      by_title: [
        { title_code: "pozhen", name: "破阵", count: 4, delta: 12 },
        { title_code: "yongqi", name: "拥泣", count: 1, delta: -5 },
      ],
      ledger_inserted: 0,
      ledger_skipped: 0,
      encounters_inserted: 0,
      encounters_skipped: 0,
    },
    matches: [],
    final: null,
    final_teams: null,
    members_by_match: [
      {
        match_id: 11,
        stage_label: "半决赛 A",
        team_a: {
          team_id: 1,
          seed_no: 1,
          captain_nickname: "甲",
          member_count: 2,
          members: [
            { player_id: 1, nickname: "甲", role: "captain" },
            { player_id: 2, nickname: "乙", role: "pokemon" },
          ],
        },
        team_b: {
          team_id: 2,
          seed_no: 4,
          captain_nickname: "丁",
          member_count: 1,
          members: [{ player_id: 4, nickname: "丁", role: "captain" }],
        },
      },
    ],
    events_by_title: [],
    events_count: 12,
    once_mixed: { qualified: true, event_count: 1 },
    ledger: { inserted: 0, skipped: 0 },
    encounters: { inserted: 0, skipped: 0, planned: 2 },
  };
  const summary = summarizeSettlementResult(preview);
  assert.equal(summary.kind, "preview");
  assert.equal(summary.title, "结算预演");
  assert.equal(summary.isPreview, true);
  assert.equal(summary.periodNo, 1);
  assert.equal(summary.championLabel, "2 号种子队（乙）");
  assert.equal(summary.matches.length, 2);
  assert.equal(summary.matches[0].title, "半决赛 A");
  assert.equal(summary.matches[0].sideA, "1 号种子队（甲）");
  assert.equal(summary.matches[0].statusLabel, "已完成");
  assert.equal(summary.matches[0].score, "2 : 0");
  assert.equal(summary.matches[1].statusLabel, "判负");
  assert.equal(summary.matches[1].winnerLabel, "2 号种子队（乙）");
  assert.equal(summary.members.length, 1);
  assert.equal(summary.members[0].teams[0].label, "1 号种子队（甲）");
  assert.deepEqual(summary.members[0].teams[0].names, ["甲", "乙"]);
  assert.equal(summary.titles[0].name, "破阵");
  assert.equal(summary.titles[0].deltaLabel, "+12");
  assert.equal(summary.titles[1].deltaLabel, "-5");
  const countsMap = Object.fromEntries(summary.counts.map((c) => [c.label, c.value]));
  assert.equal(countsMap["对局数"], "3");
  assert.equal(countsMap["称号事件"], "12");
  assert.equal(countsMap["一次性事件（老六/错付）"], "1");
  assert.ok(summary.warnings.some((w) => /预演/.test(w)));
  assert.equal(summary.onceMixed.qualified, true);
});

test("结算摘要：已结算快照与幂等文案", () => {
  const snapshot = {
    ok: true,
    preview: false,
    confirmed: true,
    already_settled: true,
    period_id: 7,
    period_no: 2,
    status: "settled",
    season_status: "finished",
    season_finished: true,
    settled_at: "2026-12-23T12:00:00+00:00",
    confirmed_by: "ops",
    summary: {},
    matches: [],
    events_by_title: [],
    events_count: 0,
    once_mixed: { qualified: false, event_count: 0 },
    ledger: { inserted: 0, skipped: 0, original_inserted: 5 },
    encounters: { inserted: 0, skipped: 0, planned: 3 },
    snapshot: { snapshot_missing: true },
  };
  const summary = summarizeSettlementResult(snapshot);
  assert.equal(summary.kind, "settled_snapshot");
  assert.equal(summary.title, "已结算快照");
  assert.equal(summary.alreadySettled, true);
  assert.equal(summary.seasonFinished, true);
  assert.ok(summary.warnings.some((w) => /幂等/.test(w)));
  assert.ok(summary.warnings.some((w) => /赛季状态/.test(w)));
  assert.ok(summary.warnings.some((w) => /未找到历史结算快照/.test(w)));
  const countsMap = Object.fromEntries(summary.counts.map((c) => [c.label, c.value]));
  assert.equal(countsMap["积分流水写入"], "5");
  assert.equal(countsMap["遭遇写入"], "3");
  assert.equal(
    settlementResultMessage({ already_settled: true }),
    "本期此前已结算（幂等），已返回已保存的结算快照。",
  );
  const confirmed = settlementResultMessage({
    ledger: { inserted: 8, skipped: 2 },
    encounters: { inserted: 3, skipped: 0 },
    snapshot_id: 4,
    season_finished: false,
  });
  assert.match(confirmed, /写入积分流水 8 条（跳过 2 条）/);
  assert.match(confirmed, /结算快照 #4/);
});

test("结算摘要：缺失字段时安全降级", () => {
  const summary = summarizeSettlementResult({});
  assert.equal(summary.kind, "settled");
  assert.equal(summary.title, "结算完成");
  assert.deepEqual(summary.matches, []);
  assert.deepEqual(summary.members, []);
  assert.deepEqual(summary.titles, []);
  assert.equal(summary.championLabel, "");
  assert.equal(summarizeSettlementResult(null).kind, "settled");
});

test("候补派生：已退出/已匿名化的候补不可再拒绝接任", () => {
  const state = {
    players: [
      { player_id: 11, nickname: "戊", status: "active" },
      { player_id: 13, nickname: "庚", status: "active" },
    ],
    captains: [
      { player_id: 10, nickname: "甲", status: "active", elected_via: "main", seed_no: 1 },
      { player_id: 11, nickname: "戊", status: "active", elected_via: "substitute", seed_no: 4 },
      { player_id: 12, nickname: "己", status: "withdrawn", elected_via: "substitute" },
    ],
    captain_declines: [],
  };
  const vote = {
    ranking: [
      { rank: 1, player_id: 10, nickname: "甲", elected: true, substitute: false },
      { rank: 5, player_id: 11, nickname: "戊", elected: false, substitute: true },
      { rank: 6, player_id: 12, nickname: "己", elected: false, substitute: true },
    ],
  };
  const rows = buildSubstituteRows(state, vote);
  const byId = new Map(rows.map((r) => [r.player_id, r]));
  assert.equal(byId.get(11).status, "active");
  assert.equal(byId.get(11).canDecline, true);
  assert.equal(byId.get(12).status, "withdrawn");
  assert.equal(byId.get(12).retired, true);
  assert.equal(byId.get(12).canDecline, false);

  // Ranking entry no longer in eligible players (e.g. anonymized) is unavailable.
  const state2 = {
    ...state,
    players: [{ player_id: 11, nickname: "戊", status: "active" }],
    captains: [state.captains[1]],
  };
  const rows2 = buildSubstituteRows(state2, vote);
  const row13 = rows2.find((r) => r.player_id === 12);
  assert.equal(row13.status, "unavailable");
  assert.equal(row13.unavailable, true);
  assert.equal(row13.canDecline, false);
});

test("本期队伍回放：substituteCandidateOptions 排除已换入/换出并支持 drafting", () => {
  const state = {
    players: [
      { player_id: 1, nickname: "甲", status: "active" },
      { player_id: 2, nickname: "乙", status: "active" },
      { player_id: 20, nickname: "戊", status: "active" },
      { player_id: 21, nickname: "路人01", status: "active" },
      { player_id: 22, nickname: "路人02", status: "active" },
      { player_id: 23, nickname: "路人03", status: "active" },
    ],
    captains: [],
    current_period: {
      id: 7,
      status: "drafting",
      captains: [{ player_id: 1, seed_no: 1 }],
      teams: [
        {
          team_id: 11,
          seed_no: 1,
          base_member_ids: [1, 2],
          member_ids: [1, 2, 21],
          members: [
            { player_id: 1, nickname: "甲", role: "captain", is_captain: true },
            { player_id: 2, nickname: "乙", role: "pokemon" },
            { player_id: 21, nickname: "路人01", role: "pokemon" },
          ],
          substitute_in_ids: [21],
          ever_member_ids: [1, 2, 21],
          ever_members: [
            { player_id: 1, nickname: "甲", role: "captain", is_captain: true },
            { player_id: 2, nickname: "乙", role: "pokemon" },
            { player_id: 21, nickname: "路人01", role: "pokemon" },
          ],
        },
      ],
      roster_changes: [
        { id: 1, team_id: 11, kind: "substitute", seq: 1, out_player_id: 20, in_player_id: 21 },
      ],
    },
  };
  const controls = periodControlsState(state, { period: { id: 7, status: "drafting" } }, { teams: [] });
  assert.equal(controls.hasTeams, true);
  assert.equal(controls.teams.length, 1);
  assert.equal(controls.canNoShow, true);
  assert.equal(controls.canRosterChange, false);

  const options = substituteCandidateOptions(state, { teams: [] }, 11);
  assert.deepEqual(options.map((p) => p.player_id), [22, 23]);
  assert.deepEqual(
    teamEverMembers(state.current_period.teams[0]).map((m) => m.player_id),
    [1, 2, 21],
  );
});

test("本期替补候选：按下期才递补的 active 不排除本期替补资格", () => {
  const state = {
    players: [
      { player_id: 1, nickname: "A", status: "active" },
      { player_id: 5, nickname: "戊", status: "active" },
      { player_id: 21, nickname: "候补5", status: "active" },
    ],
    // 下期 active 已包含 21（A 退出递补），但本期正式仍是 1/2/3/4。
    captains: [
      { player_id: 2, status: "active", elected_via: "main" },
      { player_id: 3, status: "active", elected_via: "main" },
      { player_id: 4, status: "active", elected_via: "main" },
      { player_id: 21, status: "active", elected_via: "substitute" },
    ],
    current_period: {
      id: 9,
      status: "drafted",
      captain_identity: {
        formal_ids: [1, 2, 3, 4],
        substitute_ids: [21],
        seated_ids: [1, 2, 3, 4],
      },
      captains: [{ player_id: 1 }, { player_id: 2 }, { player_id: 3 }, { player_id: 4 }],
      teams: [
        {
          team_id: 30,
          base_member_ids: [1, 5],
          member_ids: [1, 5],
          members: [
            { player_id: 1, nickname: "A", role: "captain", is_captain: true },
            { player_id: 5, nickname: "戊", role: "pokemon" },
          ],
          substitute_in_ids: [],
          ever_member_ids: [1, 5],
        },
      ],
      roster_changes: [],
    },
  };
  const options = substituteCandidateOptions(state, null, 30);
  assert.deepEqual(options.map((p) => p.player_id), [21]);
});
