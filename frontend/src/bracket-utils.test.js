import test from "node:test";
import assert from "node:assert/strict";

import {
  ARCHIVED_BRACKET_LABEL,
  BRACKET_POLL_MS,
  bracketApiPath,
  bracketFingerprint,
  bracketLeagueUrl,
  bracketPageUrl,
  bracketPeriodErrorMessage,
  bracketPeriodLabel,
  bracketPeriodOptions,
  bracketPollNote,
  bracketSelectedPeriodValue,
  effectiveChosenSchemeNo,
  emptyStateInfo,
  expectedInfo,
  findMyTeam,
  formatPairingPair,
  formatPairingPairs,
  hasBracketContent,
  isArchived,
  isBracketArchived,
  isBracketTerminal,
  isRandomLot,
  isSchemeChosen,
  latestBracketPeriod,
  matchAnchorId,
  matchDetailLines,
  matchInvolvesTeam,
  matchScoreText,
  matchSideLabel,
  matchStatusClass,
  matchStatusInfo,
  matchStatusLabel,
  matchSideForTeam,
  matchTitle,
  memberName,
  memberRoleLabel,
  myTeamCta,
  myTeamNextMatch,
  nextMatchText,
  normalizeBracketPeriod,
  orderedMatches,
  parseBracketQuery,
  periodOptions,
  randomLotLines,
  seedTeamLabel,
  shouldPollBracket,
  sortMatches,
  sortSchemes,
  sortTeams,
  teamCaptainName,
  teamSpInfo,
  winnerSide,
  winnerTeamLabel,
} from "./bracket-utils.js";

function makeTeam(seed, teamId, captainId, captainName, { teamSp = 100, memberSps = [20, 25, 25, 20], withSp = true } = {}) {
  return {
    team_id: teamId,
    seed_no: seed,
    captain: { player_id: captainId, nickname: captainName, sp: 10, positions: [1, 2] },
    team_sp: withSp ? teamSp : null,
    members: [
      {
        player_id: captainId,
        nickname: captainName,
        role: "captain",
        is_captain: true,
        sp: 10,
        positions: [1, 2],
      },
      ...memberSps.map((sp, idx) => ({
        player_id: 100 + seed * 10 + idx,
        nickname: `${seed} 号宝可梦 ${idx + 1}`,
        role: "pokemon",
        is_captain: false,
        sp,
        positions: [3, 4],
      })),
    ],
  };
}

function makeMatch(overrides = {}) {
  return {
    id: 1,
    period_id: 5,
    stage: "semi",
    slot: 1,
    team_a: 11,
    team_b: 12,
    team_a_info: { team_id: 11, seed_no: 1, captain: { player_id: 21, nickname: "话事人甲" }, team_sp: 100 },
    team_b_info: { team_id: 12, seed_no: 2, captain: { player_id: 22, nickname: "话事人乙" }, team_sp: 100 },
    status: "pending",
    winner_team: null,
    score_a: null,
    score_b: null,
    dota_match_id: null,
    note: null,
    recorded_by: null,
    recorded_at: null,
    played_at: null,
    ...overrides,
  };
}

test("BRACKET_POLL_MS 为 5 秒", () => {
  assert.equal(BRACKET_POLL_MS, 5000);
});

test("sortTeams 按 seed_no 升序且不改原数组", () => {
  const input = [
    { team_id: 13, seed_no: 3 },
    { team_id: 11, seed_no: 1 },
    { team_id: 14, seed_no: 4 },
    { team_id: 12, seed_no: 2 },
  ];
  const sorted = sortTeams(input);
  assert.deepEqual(sorted.map((t) => t.seed_no), [1, 2, 3, 4]);
  assert.deepEqual(sorted.map((t) => t.team_id), [11, 12, 13, 14]);
  assert.equal(input[0].seed_no, 3);
  assert.deepEqual(sortTeams(null), []);
});

test("sortSchemes 按 scheme_no 升序，sortMatches 按 semi slot1→slot2→final", () => {
  assert.deepEqual(
    sortSchemes([{ scheme_no: 3 }, { scheme_no: 1 }, { scheme_no: 2 }]).map((s) => s.scheme_no),
    [1, 2, 3],
  );
  const sorted = sortMatches([
    makeMatch({ id: 3, stage: "final", slot: 1 }),
    makeMatch({ id: 2, stage: "semi", slot: 2 }),
    makeMatch({ id: 1, stage: "semi", slot: 1 }),
  ]);
  assert.deepEqual(sorted.map((m) => m.id), [1, 2, 3]);
  assert.deepEqual(sorted.map((m) => matchTitle(m)), ["半决赛 A", "半决赛 B", "决赛"]);
});

test("orderedMatches 合并独立的 final 字段并去重", () => {
  const finalMatch = makeMatch({ id: 3, stage: "final", slot: 1, team_a: null, team_b: null, team_a_info: null, team_b_info: null });
  const semis = [makeMatch({ id: 2, stage: "semi", slot: 2 }), makeMatch({ id: 1, stage: "semi", slot: 1 })];
  const merged = orderedMatches({ matches: semis, final: finalMatch });
  assert.deepEqual(merged.map((m) => m.id), [1, 2, 3]);
  const deduped = orderedMatches({ matches: [...semis, finalMatch], final: finalMatch });
  assert.deepEqual(deduped.map((m) => m.id), [1, 2, 3]);
  assert.deepEqual(orderedMatches(null), []);
});

test("memberName / memberRoleLabel / teamCaptainName", () => {
  assert.equal(memberName({ nickname: "小明", player_id: 1 }), "小明");
  assert.equal(memberName({ nickname: "", player_id: 7 }), "玩家 #7");
  assert.equal(memberName(null), "未知玩家");
  assert.equal(memberRoleLabel({ role: "captain", is_captain: true }), "话事人");
  assert.equal(memberRoleLabel({ role: "pokemon", is_captain: false }), "宝可梦");
  assert.equal(memberRoleLabel({ role: "pokemon", is_captain: true }), "话事人");
  assert.equal(memberRoleLabel(null), "");
  assert.equal(teamCaptainName({ captain: { player_id: 21, nickname: "甲" } }), "甲");
  assert.equal(teamCaptainName({ captain: { player_id: 21, nickname: "" } }), "玩家 #21");
  assert.equal(teamCaptainName(null), "");
});

test("teamSpInfo：总 SP 以服务端为准，明细一致时标注一致", () => {
  const team = makeTeam(1, 11, 21, "话事人甲", { teamSp: 100, memberSps: [20, 25, 25, 20] });
  const ok = teamSpInfo(team);
  assert.equal(ok.total, 100);
  assert.equal(ok.memberSum, 100);
  assert.equal(ok.allKnown, true);
  assert.equal(ok.consistent, true);
  assert.equal(ok.pending, false);

  // 不一致：服务端总 SP 不被硬算覆盖
  const mismatch = teamSpInfo({ ...team, team_sp: 90 });
  assert.equal(mismatch.total, 90);
  assert.equal(mismatch.memberSum, 100);
  assert.equal(mismatch.allKnown, true);
  assert.equal(mismatch.consistent, false);

  // 选人未完成（team_sp 为 null）
  const pending = teamSpInfo({ ...team, team_sp: null });
  assert.equal(pending.total, null);
  assert.equal(pending.pending, true);
  assert.equal(pending.consistent, false);

  // 成员 SP 缺失：不给出合计
  const partial = makeTeam(2, 12, 22, "话事人乙");
  partial.members[1].sp = null;
  const partialInfo = teamSpInfo(partial);
  assert.equal(partialInfo.allKnown, false);
  assert.equal(partialInfo.memberSum, null);
  assert.equal(partialInfo.knownMembers, 4);
  assert.equal(partialInfo.memberCount, 5);
  assert.equal(partialInfo.consistent, false);
});

test("seedTeamLabel / formatPairingPairs 把 seed 格式化为队名", () => {
  const teams = [
    makeTeam(1, 11, 21, "话事人甲"),
    makeTeam(2, 12, 22, "话事人乙"),
    makeTeam(3, 13, 23, "话事人丙"),
    makeTeam(4, 14, 24, "话事人丁"),
  ];
  assert.equal(seedTeamLabel(1), "1 号队");
  assert.equal(seedTeamLabel(1, teams), "话事人甲队");
  assert.equal(seedTeamLabel(null), "待定");
  assert.equal(formatPairingPair([1, 2], teams), "话事人甲队 vs 话事人乙队");
  assert.equal(
    formatPairingPairs([[1, 2], [3, 4]], teams),
    "话事人甲队 vs 话事人乙队 · 话事人丙队 vs 话事人丁队",
  );
  assert.equal(
    formatPairingPairs([[1, 2], [3, 4]]),
    "1 号队 vs 2 号队 · 3 号队 vs 4 号队",
  );
  assert.equal(formatPairingPairs([[1, null], [], null]), "1 号队 vs 待定");
  assert.equal(formatPairingPairs([[1]]), "");
  assert.equal(formatPairingPairs(null), "");
});

test("expectedInfo 保留精确分数并附小数近似", () => {
  assert.deepEqual(expectedInfo("2/9"), { exact: "2/9", approx: "≈0.222" });
  assert.deepEqual(expectedInfo("1/1"), { exact: "1/1", approx: "≈1" });
  assert.deepEqual(expectedInfo("1/4"), { exact: "1/4", approx: "≈0.25" });
  assert.deepEqual(expectedInfo("0/1"), { exact: "0/1", approx: "≈0" });
  assert.deepEqual(expectedInfo("1/3"), { exact: "1/3", approx: "≈0.333" });
  assert.deepEqual(expectedInfo("3/2"), { exact: "3/2", approx: "≈1.5" });
  assert.deepEqual(expectedInfo(null), { exact: "—", approx: "" });
  assert.deepEqual(expectedInfo("custom"), { exact: "custom", approx: "" });
});

test("effectiveChosenSchemeNo / isSchemeChosen 与 chosen_scheme_no 一致", () => {
  const data = {
    chosen_scheme_no: 2,
    schemes: [
      { scheme_no: 1, chosen: false },
      { scheme_no: 2, chosen: true },
      { scheme_no: 3, chosen: false },
    ],
  };
  const chosenNo = effectiveChosenSchemeNo(data);
  assert.equal(chosenNo, 2);
  assert.deepEqual(
    data.schemes.map((s) => isSchemeChosen(s, chosenNo)),
    [false, true, false],
  );
  // chosen_scheme_no 优先：即便 chosen 标记错位也只高亮编号对应项
  assert.equal(isSchemeChosen({ scheme_no: 1, chosen: true }, 2), false);
  assert.equal(isSchemeChosen({ scheme_no: 2, chosen: false }, 2), true);
  // 缺编号时回退到 chosen 标记
  assert.equal(effectiveChosenSchemeNo({ chosen_scheme_no: null, schemes: [{ scheme_no: 3, chosen: true }] }), 3);
  assert.equal(effectiveChosenSchemeNo({ chosen_scheme_no: null, schemes: [] }), null);
  assert.equal(isSchemeChosen({ scheme_no: 3, chosen: true }, null), true);
});

test("isRandomLot / randomLotLines：完全并列抽签记录可复核", () => {
  assert.equal(isRandomLot(null), false);
  assert.equal(isRandomLot(undefined), false);
  assert.equal(isRandomLot(""), false);
  assert.equal(isRandomLot({}), false);
  assert.equal(isRandomLot([]), false);
  assert.equal(isRandomLot({ method: "lot" }), true);
  assert.equal(isRandomLot("seed=42"), true);

  const lot = {
    method: "lot",
    rule: "min_lot",
    tied_schemes: [1, 2, 3],
    lots: { "3": 12, "1": 30, "2": 7 },
    chosen_scheme_no: 2,
  };
  assert.deepEqual(randomLotLines(lot), [
    "抽签方式：随机抽签",
    "抽签规则：取抽签值最小者（同值取方案编号较小者）",
    "并列候选方案：方案 1、方案 2、方案 3",
    "各方抽签值：方案 1 → 30、方案 2 → 7、方案 3 → 12",
    "抽签选中：方案 2",
  ]);
  assert.deepEqual(randomLotLines(JSON.stringify(lot)), randomLotLines(lot));
  assert.deepEqual(randomLotLines("seed=42"), ["抽签记录：seed=42"]);
  assert.deepEqual(randomLotLines(null), []);
  assert.deepEqual(randomLotLines({}), []);
});

test("matchStatusLabel / matchStatusClass / matchStatusInfo 四态文案与样式", () => {
  assert.equal(matchStatusLabel("pending"), "待进行");
  assert.equal(matchStatusLabel("done"), "已完成");
  assert.equal(matchStatusLabel("forfeit"), "判负");
  assert.equal(matchStatusLabel("void"), "本场作废 · 不计分");
  assert.equal(matchStatusLabel("weird"), "weird");
  assert.equal(matchStatusLabel(null), "未知状态");

  assert.ok(matchStatusClass("pending").includes("badge-muted"));
  assert.ok(matchStatusClass("pending").includes("match-status-pending"));
  assert.ok(matchStatusClass("done").includes("badge-mine"));
  assert.ok(matchStatusClass("done").includes("match-status-done"));
  assert.ok(matchStatusClass("forfeit").includes("badge-warn"));
  assert.ok(matchStatusClass("forfeit").includes("match-status-forfeit"));
  assert.ok(matchStatusClass("void").includes("match-status-void"));

  assert.deepEqual(matchStatusInfo("void"), {
    kind: "void",
    label: "本场作废 · 不计分",
    className: "badge match-status-void",
  });
  assert.equal(matchStatusInfo(null).kind, "unknown");
});

test("matchTitle：半决赛 A/B 与决赛", () => {
  assert.equal(matchTitle(makeMatch({ stage: "semi", slot: 1 })), "半决赛 A");
  assert.equal(matchTitle(makeMatch({ stage: "semi", slot: 2 })), "半决赛 B");
  assert.equal(matchTitle(makeMatch({ stage: "semi", slot: 3 })), "半决赛 3");
  assert.equal(matchTitle(makeMatch({ stage: "final", slot: 1 })), "决赛");
  assert.equal(matchTitle(null), "未知场次");
});

test("matchSideLabel：已回填队伍 / 待半决赛结果 / 队 #id 兜底", () => {
  const semi = makeMatch();
  assert.equal(matchSideLabel(semi, "a"), "话事人甲队");
  assert.equal(matchSideLabel(semi, "b"), "话事人乙队");

  const semiPending = makeMatch({ team_a: null, team_a_info: null });
  assert.equal(matchSideLabel(semiPending, "a"), "待定");

  const finalPending = makeMatch({
    stage: "final",
    slot: 1,
    team_a: null,
    team_b: null,
    team_a_info: null,
    team_b_info: null,
  });
  assert.equal(matchSideLabel(finalPending, "a"), "待半决赛结果");
  assert.equal(matchSideLabel(finalPending, "b"), "待半决赛结果");

  const finalBackfilled = makeMatch({
    stage: "final",
    slot: 1,
    team_a_info: { team_id: 13, seed_no: 3, captain: { player_id: 23, nickname: "话事人丙" } },
    team_b: null,
    team_b_info: null,
  });
  assert.equal(matchSideLabel(finalBackfilled, "a"), "话事人丙队");
  assert.equal(matchSideLabel(finalBackfilled, "b"), "待半决赛结果");

  const idOnly = makeMatch({ team_a: 99, team_a_info: null });
  assert.equal(matchSideLabel(idOnly, "a"), "队 #99");
  assert.equal(matchSideLabel(null, "a"), "待定");
});

test("winnerSide / winnerTeamLabel 解析 winner_team 对应队", () => {
  const match = makeMatch({ status: "done", winner_team: 11, score_a: 2, score_b: 1 });
  assert.equal(winnerSide(match), "a");
  assert.equal(winnerTeamLabel(match), "话事人甲队");

  const matchB = makeMatch({ status: "forfeit", winner_team: 12 });
  assert.equal(winnerSide(matchB), "b");
  assert.equal(winnerTeamLabel(matchB), "话事人乙队");

  assert.equal(winnerSide(makeMatch({ winner_team: null })), null);
  assert.equal(winnerTeamLabel(makeMatch({ winner_team: null })), "");

  // 无 info 时从 teams 列表解析
  const noInfo = makeMatch({ team_a: 11, team_a_info: null, winner_team: 11 });
  assert.equal(winnerSide(noInfo), "a");
  assert.equal(winnerTeamLabel(noInfo, [makeTeam(1, 11, 21, "话事人甲")]), "话事人甲队");
  assert.equal(winnerTeamLabel(noInfo, []), "队 #11");

  // winner_team 不在双方 id 中时仍按 id 兜底
  const odd = makeMatch({ winner_team: 77 });
  assert.equal(winnerSide(odd), null);
  assert.equal(winnerTeamLabel(odd), "队 #77");
});

test("matchScoreText 与 matchDetailLines", () => {
  assert.equal(matchScoreText(makeMatch({ score_a: 2, score_b: 1 })), "2 : 1");
  assert.equal(matchScoreText(makeMatch({ score_a: 0, score_b: 0 })), "0 : 0");
  assert.equal(matchScoreText(makeMatch({ score_a: 2, score_b: null })), "2 : —");
  assert.equal(matchScoreText(makeMatch({ score_a: null, score_b: null })), "");
  assert.equal(matchScoreText(null), "");

  const done = makeMatch({
    status: "done",
    score_a: 2,
    score_b: 1,
    dota_match_id: "778899",
    note: "半决赛 A",
    played_at: "2026-12-18T13:50:00.000000+00:00",
    recorded_at: "2026-12-18T14:00:00+00:00",
  });
  assert.deepEqual(matchDetailLines(done), [
    "Dota 比赛 ID：778899",
    "备注：半决赛 A",
    "比赛时间：2026年12月18日 21:50",
    "录入时间：2026年12月18日 22:00",
  ]);

  const forfeit = matchDetailLines(makeMatch({ status: "forfeit", note: "弃权" }));
  assert.ok(forfeit.some((line) => line.includes("判负")));
  const voidLines = matchDetailLines(makeMatch({ status: "void" }));
  assert.ok(voidLines.some((line) => line.includes("本场作废 · 不计分")));
  assert.deepEqual(matchDetailLines(makeMatch({ status: "pending" })), [
    "比赛时间：待定（以群内通知为准）",
  ]);
  assert.deepEqual(matchDetailLines(null), []);
});

test("nextMatchText 展示下一场已确定对阵", () => {
  const semi = makeMatch({ stage: "semi", slot: 1 });
  assert.equal(
    nextMatchText(semi),
    "半决赛 A：话事人甲队 vs 话事人乙队",
  );
  const finalMatch = makeMatch({
    stage: "final",
    slot: 1,
    team_a: 13,
    team_b: 14,
    team_a_info: { team_id: 13, seed_no: 3, captain: { player_id: 23, nickname: "话事人丙" } },
    team_b_info: { team_id: 14, seed_no: 4, captain: { player_id: 24, nickname: "话事人丁" } },
  });
  assert.equal(
    nextMatchText(finalMatch),
    "决赛：话事人丙队 vs 话事人丁队",
  );
  assert.equal(nextMatchText(null), "");
});

test("bracketLeagueUrl 仅接受 http/https 链接", () => {
  assert.equal(bracketLeagueUrl({ league_url: "https://league.example.invalid/s1" }), "https://league.example.invalid/s1");
  assert.equal(bracketLeagueUrl({ league_url: "http://league.example.invalid/s1" }), "http://league.example.invalid/s1");
  assert.equal(bracketLeagueUrl({ league_url: "javascript:alert(1)" }), "");
  assert.equal(bracketLeagueUrl({ league_url: "data:text/html,hi" }), "");
  assert.equal(bracketLeagueUrl({ league_url: "" }), "");
  assert.equal(
    bracketLeagueUrl({ league_url: null, season: { league_url: "https://season.example.invalid/x" } }),
    "https://season.example.invalid/x",
  );
  assert.equal(bracketLeagueUrl(null), "");
});

test("bracketFingerprint 忽略服务端时钟，数据变化时变化", () => {
  const base = { season: { status: "ongoing" }, teams: [], matches: [] };
  assert.equal(
    bracketFingerprint({ ...base, server_now_ms: 1000 }),
    bracketFingerprint({ ...base, server_now_ms: 2000 }),
  );
  assert.notEqual(
    bracketFingerprint(base),
    bracketFingerprint({ ...base, chosen_scheme_no: 2 }),
  );
  assert.equal(bracketFingerprint(null), "");
});

test("isBracketTerminal：赛季结束或本期结算后停止轮询", () => {
  assert.equal(isBracketTerminal({ season: { status: "ended_early" }, period: null }), true);
  assert.equal(isBracketTerminal({ season: { status: "finished" }, period: null }), true);
  assert.equal(isBracketTerminal({ season: { status: "ongoing" }, period: { status: "settled" } }), true);
  assert.equal(isBracketTerminal({ season: { status: "ongoing" }, period: { status: "drafted" } }), false);
  assert.equal(isBracketTerminal({ season: null, period: null }), false);
  assert.equal(isBracketTerminal(null), false);
});

test("hasBracketContent / emptyStateInfo 空态说明与入口链接", () => {
  const emptyPayload = {
    season: null,
    league_url: null,
    period: null,
    teams: [],
    schemes: [],
    chosen_scheme_no: null,
    matches: [],
    final: null,
    next_match: null,
  };
  assert.equal(hasBracketContent(emptyPayload), false);
  assert.equal(hasBracketContent({ teams: [{ seed_no: 1 }] }), true);
  assert.equal(hasBracketContent({ final: { id: 3 } }), true);

  const noSeason = emptyStateInfo(emptyPayload);
  assert.equal(noSeason.empty, true);
  assert.ok(noSeason.text.includes("选人完成后自动生成对阵"));
  assert.ok(noSeason.links.includes("/period"));
  assert.ok(noSeason.links.includes("/draft"));

  const noPeriod = emptyStateInfo({
    ...emptyPayload,
    season: { id: 1, name: "S1", status: "ongoing" },
  });
  assert.equal(noPeriod.empty, true);
  assert.ok(noPeriod.text.includes("自动生成对阵"));
  assert.deepEqual(noPeriod.links, ["/period", "/draft"]);

  const drafting = emptyStateInfo({
    ...emptyPayload,
    season: { id: 1, name: "S1", status: "ongoing" },
    period: { id: 2, period_no: 1, status: "drafting" },
  });
  assert.equal(drafting.empty, true);
  assert.equal(drafting.title, "选人完成后自动生成对阵");
  assert.ok(drafting.text.includes("选人中"));
  assert.ok(drafting.text.includes("选人完成后自动生成对阵"));

  const draftedNoPairings = emptyStateInfo({
    ...emptyPayload,
    season: { id: 1, name: "S1", status: "ongoing" },
    period: { id: 2, period_no: 1, status: "drafted" },
  });
  assert.equal(draftedNoPairings.empty, true);
  assert.ok(draftedNoPairings.text.includes("自动生成"));

  const withContent = emptyStateInfo({
    ...emptyPayload,
    season: { id: 1, name: "S1", status: "ongoing" },
    period: { id: 2, period_no: 1, status: "drafted" },
    teams: [{ seed_no: 1 }],
  });
  assert.deepEqual(withContent, { empty: false, title: "", text: "", links: [] });
});

test("normalizeBracketPeriod / parseBracketQuery 解析期次 query", () => {
  assert.equal(normalizeBracketPeriod(null), "all");
  assert.equal(normalizeBracketPeriod(undefined), "all");
  assert.equal(normalizeBracketPeriod(""), "");
  assert.equal(normalizeBracketPeriod("all"), "all");
  assert.equal(normalizeBracketPeriod("ALL"), "all");
  assert.equal(normalizeBracketPeriod(" 1 "), 1);
  assert.equal(normalizeBracketPeriod("01"), 1);
  assert.equal(normalizeBracketPeriod(2), 2);
  assert.equal(normalizeBracketPeriod("0"), "0");
  assert.equal(normalizeBracketPeriod(0), "0");
  assert.equal(normalizeBracketPeriod("-1"), "-1");
  assert.equal(normalizeBracketPeriod(-1), "-1");
  assert.equal(normalizeBracketPeriod("1.5"), "1.5");
  assert.equal(normalizeBracketPeriod("abc"), "abc");

  assert.deepEqual(parseBracketQuery(""), { period: "all" });
  assert.deepEqual(parseBracketQuery("?period=1"), { period: 1 });
  assert.deepEqual(parseBracketQuery("?period=all"), { period: "all" });
  assert.deepEqual(parseBracketQuery("?period=ALL"), { period: "all" });
  assert.deepEqual(parseBracketQuery("period=2&x=3"), { period: 2 });
  assert.deepEqual(parseBracketQuery("?x=3&period=1&y=4"), { period: 1 });
  assert.deepEqual(parseBracketQuery("?period=abc"), { period: "abc" });
  assert.deepEqual(parseBracketQuery("?period=-1"), { period: "-1" });
  assert.deepEqual(parseBracketQuery("?period=0"), { period: "0" });
  assert.deepEqual(parseBracketQuery("?period="), { period: "" });
  assert.deepEqual(parseBracketQuery("?period"), { period: "" });
});

test("bracketApiPath / bracketPageUrl 生成 API 与页面 URL", () => {
  assert.equal(bracketApiPath("all"), "/api/bracket");
  assert.equal(bracketApiPath(null), "/api/bracket");
  assert.equal(bracketApiPath(1), "/api/bracket?period=1");
  assert.equal(bracketApiPath("2"), "/api/bracket?period=2");
  assert.equal(bracketApiPath("abc"), "/api/bracket?period=abc");
  assert.equal(bracketApiPath(""), "/api/bracket?period=");
  assert.equal(bracketApiPath("a b"), "/api/bracket?period=a%20b");

  assert.equal(bracketPageUrl("all"), "/bracket");
  assert.equal(bracketPageUrl(1), "/bracket?period=1");
  assert.equal(bracketPageUrl("abc"), "/bracket?period=abc");
  assert.equal(bracketPageUrl(""), "/bracket?period=");
});

test("bracketPeriodLabel / periodOptions / bracketSelectedPeriodValue", () => {
  assert.equal(bracketPeriodLabel({ period_no: 1, status: "settled" }), "第 1 期（已结算）");
  assert.equal(bracketPeriodLabel({ period_no: 2, status: "drafted" }), "第 2 期（选人完成）");
  assert.equal(bracketPeriodLabel({ period_no: 3, status: "idle" }), "第 3 期（未发车）");
  assert.equal(bracketPeriodLabel({ period_no: 1 }), "第 1 期");
  assert.equal(bracketPeriodLabel(null), "期次");

  const data = {
    period: { id: 12, period_no: 2, status: "drafted" },
    periods: [
      { id: 12, period_no: 2, status: "drafted" },
      { id: 11, period_no: 1, status: "settled" },
    ],
  };
  assert.deepEqual(periodOptions(data), [
    { value: "all", label: "当前期" },
    { value: "1", label: "第 1 期（已结算）" },
    { value: "2", label: "第 2 期（选人完成）" },
  ]);
  assert.deepEqual(bracketPeriodOptions(data), periodOptions(data));

  // 旧载荷缺 periods 时以当前 period 兜底；未匹配的当前期追加为选项。
  assert.deepEqual(periodOptions({ period: { period_no: 2, status: "drafted" } }), [
    { value: "all", label: "当前期" },
    { value: "2", label: "第 2 期（选人完成）" },
  ]);
  assert.deepEqual(periodOptions(data, "9"), [
    { value: "all", label: "当前期" },
    { value: "1", label: "第 1 期（已结算）" },
    { value: "2", label: "第 2 期（选人完成）" },
    { value: "9", label: "第 9 期" },
  ]);
  assert.deepEqual(periodOptions({}), [{ value: "all", label: "当前期" }]);

  assert.equal(bracketSelectedPeriodValue(data, "all"), "all");
  assert.equal(bracketSelectedPeriodValue(data, null), "all");
  assert.equal(bracketSelectedPeriodValue(data, 1), "1");
  assert.equal(bracketSelectedPeriodValue(data, "2"), "2");
  assert.equal(bracketSelectedPeriodValue(data, "abc"), "abc");
});

test("latestBracketPeriod 取 period_no 最大（同号取 id 较大）", () => {
  const periods = [
    { id: 11, period_no: 1, status: "settled" },
    { id: 12, period_no: 2, status: "idle" },
    { id: 13, period_no: 2, status: "drafted" },
  ];
  assert.deepEqual(latestBracketPeriod({ periods }), periods[2]);
  assert.deepEqual(latestBracketPeriod({ periods: [periods[0], periods[1]] }), periods[1]);
  assert.deepEqual(
    latestBracketPeriod({ period: { id: 5, period_no: 1, status: "drafted" } }),
    { id: 5, period_no: 1, status: "drafted" },
  );
  assert.equal(latestBracketPeriod(null), null);
  assert.equal(latestBracketPeriod({}), null);
});

test("isBracketArchived / shouldPollBracket / bracketPollNote 归档判定与轮询", () => {
  assert.equal(ARCHIVED_BRACKET_LABEL, "往期归档 · 只读");
  assert.equal(isArchived, isBracketArchived);

  assert.equal(isBracketArchived(null), false);
  assert.equal(isBracketArchived({ archived: false, period: { period_no: 1 } }), false);
  assert.equal(isBracketArchived({ archived: true, period: { period_no: 1 } }), true);
  assert.equal(
    isBracketArchived({ is_current: false, period: { id: 1, period_no: 1 } }),
    true,
  );
  assert.equal(
    isBracketArchived({ is_current: true, period: { id: 2, period_no: 2 } }),
    false,
  );
  // 无后端标记时按 periods 最新期次兜底。
  assert.equal(
    isBracketArchived({
      period: { id: 1, period_no: 1 },
      periods: [
        { id: 1, period_no: 1 },
        { id: 2, period_no: 2 },
      ],
    }),
    true,
  );
  assert.equal(
    isBracketArchived({
      period: { id: 2, period_no: 2 },
      periods: [
        { id: 1, period_no: 1 },
        { id: 2, period_no: 2 },
      ],
    }),
    false,
  );

  const currentDrafted = {
    season: { status: "ongoing" },
    period: { period_no: 2, status: "drafted" },
    archived: false,
  };
  const archivedDrafted = {
    season: { status: "ongoing" },
    period: { period_no: 1, status: "drafted" },
    archived: true,
  };
  assert.equal(shouldPollBracket(currentDrafted), true);
  assert.equal(shouldPollBracket(archivedDrafted), false);
  assert.equal(
    shouldPollBracket({
      season: { status: "ongoing" },
      period: { period_no: 2, status: "settled" },
      archived: false,
    }),
    false,
  );
  assert.equal(
    shouldPollBracket({ season: { status: "finished" }, period: null, archived: false }),
    false,
  );

  assert.ok(bracketPollNote(archivedDrafted).includes("本页只读"));
  assert.ok(bracketPollNote(archivedDrafted).includes("本页只读"));
  assert.ok(
    bracketPollNote({
      season: { status: "ongoing" },
      period: { status: "settled" },
      archived: false,
    }).includes("本页只读"),
  );
  assert.ok(bracketPollNote(currentDrafted).includes("本页只读"));
});

test("归档期次空态与期次错误文案", () => {
  const base = {
    season: { id: 1, name: "S1", status: "ongoing" },
    teams: [],
    schemes: [],
    matches: [],
    final: null,
    next_match: null,
  };
  const archivedIdle = emptyStateInfo({
    ...base,
    period: { period_no: 2, status: "idle" },
    archived: true,
  });
  assert.equal(archivedIdle.empty, true);
  assert.equal(archivedIdle.title, "该期尚无对阵数据");
  assert.ok(archivedIdle.text.includes("第 2 期"));
  assert.ok(archivedIdle.text.includes("未发车"));
  assert.deepEqual(archivedIdle.links, []);

  const archivedDrafted = emptyStateInfo({
    ...base,
    period: { period_no: 1, status: "drafted" },
    archived: true,
  });
  assert.equal(archivedDrafted.empty, true);
  assert.equal(archivedDrafted.title, "该期暂无对阵记录");
  assert.ok(archivedDrafted.text.includes("第 1 期"));
  assert.deepEqual(archivedDrafted.links, []);

  assert.ok(bracketPeriodErrorMessage(99, 404).includes("第 99 期不存在"));
  assert.ok(bracketPeriodErrorMessage("abc", 400).includes("不合法"));
  assert.ok(bracketPeriodErrorMessage("abc", 400).includes("abc"));
  assert.ok(bracketPeriodErrorMessage("", 400).includes("空值"));
  assert.ok(bracketPeriodErrorMessage(1, 500).includes("查看当前期"));
});

test("findMyTeam / matchHighlight / myTeamCta：我队、对手与游客回落", () => {
  const data = {
    teams: [
      {
        team_id: 10,
        seed_no: 1,
        captain: { player_id: 1, nickname: "铅笔" },
        members: [
          { player_id: 1, nickname: "铅笔", role: "captain" },
          { player_id: 21, nickname: "阿树", role: "pokemon" },
        ],
      },
      {
        team_id: 11,
        seed_no: 2,
        captain: { player_id: 2, nickname: "蓝胖" },
        members: [{ player_id: 2, nickname: "蓝胖", role: "captain" }],
      },
    ],
    matches: [
      { id: 31, stage: "semi", slot: 1, status: "done", team_a: 10, team_b: 11, winner_team: 10 },
      { id: 32, stage: "semi", slot: 2, status: "done", team_a: 12, team_b: 13, winner_team: 12 },
      { id: 33, stage: "final", slot: 1, status: "pending", team_a: 12, team_b: 10 },
    ],
    next_match: { id: 33, stage: "final", slot: 1, status: "pending", team_a: 12, team_b: 10 },
  };
  assert.equal(findMyTeam(data, 21).seed_no, 1);
  assert.equal(findMyTeam(data, 21).role, "member");
  assert.equal(findMyTeam(data, 2).role, "captain");
  assert.equal(findMyTeam(data, null), null);
  assert.equal(findMyTeam(data, 99), null);

  const myTeam = findMyTeam(data, 21);
  assert.equal(matchInvolvesTeam(data.matches[2], myTeam), true);
  assert.equal(matchSideForTeam(data.matches[2], myTeam), "b");
  assert.equal(matchInvolvesTeam(data.matches[1], myTeam), false);
  assert.equal(myTeamNextMatch(data, 21).id, 33);
  assert.equal(myTeamNextMatch(data, 99), null);
  assert.equal(matchAnchorId(data.matches[2]), "match-33");

  const mine = myTeamCta(data, 21);
  assert.equal(mine.label, "看我队对阵");
  assert.equal(mine.anchor, "match-33");
  const guest = myTeamCta(data, null);
  assert.equal(guest.label, "看对阵");
  assert.equal(guest.target, "matches");

  const other = {
    ...data,
    next_match: { id: 32, stage: "semi", slot: 2, status: "pending", team_a: 12, team_b: 13 },
  };
  // 全局 next_match 是另一场，但我队下一场仍定位到决赛
  assert.equal(myTeamNextMatch(other, 21).id, 33);
});
