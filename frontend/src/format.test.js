import test from "node:test";
import assert from "node:assert/strict";

import {
  disputeStatusLabel,
  electedViaLabel,
  formatDateTime,
  formatDateTimeOr,
  formatPositions,
  formatRemaining,
  reportKindLabel,
  reportStatusLabel,
  resolutionActionLabel,
  roleLabel,
  safeHttpUrl,
  seasonStatusLabel,
  spFromMmr,
} from "./format.js";

test("formatDateTime 按 Asia/Shanghai 展示，兼容微秒与无时区时间", () => {
  assert.equal(formatDateTime("2026-12-23T12:00:00.000000+00:00"), "2026年12月23日 20:00");
  assert.equal(formatDateTime("2026-12-23T16:30:00Z"), "2026年12月24日 00:30");
  assert.equal(formatDateTime("2026-12-23 04:05:06"), "2026年12月23日 12:05");
  assert.equal(formatDateTime(""), "");
  assert.equal(formatDateTime("not-a-date"), "");
  assert.equal(formatDateTimeOr(null), "—");
  assert.equal(formatDateTimeOr("2026-01-01T00:00:00+00:00"), "2026年1月1日 08:00");
});

test("formatRemaining 输出中文剩余时间", () => {
  assert.equal(formatRemaining(24 * 60 * 60 * 1000), "约 1 天");
  assert.equal(formatRemaining((23 * 60 + 59) * 60 * 1000), "约 23 小时 59 分钟");
  assert.equal(formatRemaining((2 * 86400 + 3 * 3600) * 1000), "约 2 天 3 小时");
  assert.equal(formatRemaining(60 * 1000), "约 1 分钟");
  assert.equal(formatRemaining(30 * 1000), "不到 1 分钟");
  assert.equal(formatRemaining(0), "已结束");
  assert.equal(formatRemaining(-5), "已结束");
  assert.equal(formatRemaining(null), "");
  assert.equal(formatRemaining(undefined), "");
});

test("spFromMmr 与后端 half-up 规则一致", () => {
  assert.equal(spFromMmr(4850), 49);
  assert.equal(spFromMmr(4849), 48);
  assert.equal(spFromMmr(5000), 50);
  assert.equal(spFromMmr(0), 0);
  assert.equal(spFromMmr(1), 0);
  assert.equal(spFromMmr(50), 1);
  assert.equal(spFromMmr(4850.5), null);
  assert.equal(spFromMmr("4850"), 49);
  assert.equal(spFromMmr("abc"), null);
});

test("formatPositions 展示常打位置", () => {
  assert.equal(formatPositions([3, 1, 1]), "1、3 号位");
  assert.equal(formatPositions("2,4"), "2、4 号位");
  assert.equal(formatPositions([]), "未填写");
  assert.equal(formatPositions(null), "未填写");
  assert.equal(formatPositions([0, 9]), "未填写");
});

test("中文标签映射", () => {
  assert.equal(seasonStatusLabel("signup"), "报名中");
  assert.equal(seasonStatusLabel("score_public"), "分数公示中");
  assert.equal(seasonStatusLabel("score_locked"), "分数已锁定");
  assert.equal(seasonStatusLabel("captain_vote"), "话事人投票中");
  assert.equal(seasonStatusLabel("captains_set"), "话事人已产生");
  assert.equal(seasonStatusLabel("ongoing"), "比赛进行中");
  assert.equal(seasonStatusLabel("finished"), "赛季已结束");
  assert.equal(seasonStatusLabel("ended_early"), "赛季提前结束");
  assert.equal(seasonStatusLabel(null), "尚未开始");
  assert.equal(seasonStatusLabel("custom"), "custom");

  assert.equal(roleLabel("captain"), "话事人（队长）");
  assert.equal(roleLabel("player"), "宝可梦（队员）");
  assert.equal(roleLabel("player", true), "宝可梦（队员）· 愿意当话事人（队长）");

  assert.equal(reportKindLabel("smurf"), "疑似小号 / 借号");
  assert.equal(reportKindLabel("impersonation"), "冒充他人");
  assert.equal(reportKindLabel("other"), "其他违规");
  assert.equal(reportStatusLabel("pending_manual"), "待人工核实");
  assert.equal(reportStatusLabel("resolved_upheld"), "举报成立");
  assert.equal(reportStatusLabel("resolved_dismissed"), "已驳回");
  assert.equal(disputeStatusLabel("pending_confirm"), "待运营确认");
  assert.equal(disputeStatusLabel("auto_rejected"), "已自动驳回（分数一致）");
  assert.equal(disputeStatusLabel("appealed"), "已申诉 · 待人工复核");
  assert.equal(resolutionActionLabel("correct_mmr"), "更正 MMR");
  assert.equal(electedViaLabel("grudge"), "恩怨数决胜");
  assert.equal(electedViaLabel("substitute"), "候补递补");
});

test("safeHttpUrl 只放行 http(s) 链接", () => {
  assert.equal(safeHttpUrl("https://example.test/league"), "https://example.test/league");
  assert.equal(safeHttpUrl("http://example.test"), "http://example.test");
  assert.equal(safeHttpUrl("javascript:alert(1)"), "");
  assert.equal(safeHttpUrl("data:text/html,x"), "");
  assert.equal(safeHttpUrl(""), "");
  assert.equal(safeHttpUrl(null), "");
});
