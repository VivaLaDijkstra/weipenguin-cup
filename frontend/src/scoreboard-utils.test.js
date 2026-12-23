import test from "node:test";
import assert from "node:assert/strict";

import {
  disputeResultMessage,
  extractedSummary,
  normalizeDisputesAgainstMe,
} from "./scoreboard-utils.js";

test("normalizeDisputesAgainstMe 读取后端 score_disputes_against_me 形状", () => {
  const items = normalizeDisputesAgainstMe({
    score_disputes_against_me: [
      {
        dispute_id: 3,
        status: "pending_confirm",
        note: "截图不同",
        created_at: "2026-12-23T00:00:00+00:00",
        appealed: false,
        can_appeal: true,
      },
      {
        dispute_id: 4,
        status: "pending_manual",
        appealed: false,
        can_appeal: false,
      },
      {
        dispute_id: 5,
        status: "appealed",
        appealed: true,
        can_appeal: false,
      },
      {
        dispute_id: 6,
        status: "resolved_correct",
        appealed: false,
        can_appeal: false,
        resolved_at: "2026-12-23T02:00:00+00:00",
        resolution_reason: "已更正",
      },
      null,
      { dispute_id: "bad" },
    ],
  });
  assert.equal(items.length, 4);
  assert.deepEqual(items[0], {
    id: 3,
    status: "pending_confirm",
    appealed: false,
    appealable: true,
    note: "截图不同",
    created_at: "2026-12-23T00:00:00+00:00",
    resolved_at: null,
    resolution_reason: null,
  });
  assert.equal(items[1].appealable, false, "can_appeal=false respected");
  assert.equal(items[2].appealed, true);
  assert.equal(items[2].appealable, false);
  assert.equal(items[3].status, "resolved_correct");
  assert.equal(items[3].resolved_at, "2026-12-23T02:00:00+00:00");
  assert.equal(items[3].resolution_reason, "已更正");
  assert.equal(items[3].appealable, false);
});

test("normalizeDisputesAgainstMe 兼容缺失字段 / 旧字段 / 无 can_appeal", () => {
  assert.deepEqual(normalizeDisputesAgainstMe(null), []);
  assert.deepEqual(normalizeDisputesAgainstMe({ published: true }), []);
  assert.deepEqual(normalizeDisputesAgainstMe({ score_disputes_against_me: "oops" }), []);

  const legacy = normalizeDisputesAgainstMe({
    disputes_against_me: [
      { dispute_id: 1, status: "pending_confirm", created_at: "2026-12-23T00:00:00+00:00" },
      { id: 2, status: "pending_manual", appealed_at: "2026-12-23T01:00:00+00:00" },
      { id: 3, status: "resolved_reject" },
    ],
  });
  assert.equal(legacy.length, 3);
  assert.equal(legacy[0].appealable, true);
  assert.equal(legacy[1].appealed, true);
  assert.equal(legacy[1].appealable, false);
  assert.equal(legacy[2].appealable, false);
  // new key wins over legacy key
  assert.equal(
    normalizeDisputesAgainstMe({ score_disputes_against_me: [], disputes_against_me: [{ id: 9 }] }).length,
    0,
  );
});

test("disputeResultMessage 对三种初审结果给中文说明", () => {
  assert.match(disputeResultMessage("pending_confirm"), /待运营人工确认/);
  assert.match(disputeResultMessage("auto_rejected"), /已自动驳回/);
  assert.match(disputeResultMessage("pending_manual"), /人工复核/);
  assert.equal(typeof disputeResultMessage("other"), "string");
});

test("extractedSummary 格式化识别结果", () => {
  assert.equal(
    extractedSummary({ nickname: "小明", mmr: 4850, confidence: 0.923 }),
    "昵称 小明，天梯分 4850，置信度 92%",
  );
  assert.equal(extractedSummary({ nickname: "小明", mmr: 4850 }), "昵称 小明，天梯分 4850");
  assert.equal(extractedSummary(null), "");
  assert.equal(extractedSummary({}), "");
});
