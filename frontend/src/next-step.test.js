import test from "node:test";
import assert from "node:assert/strict";

import { DEFAULT_NEXT_STEP, stageNextStep } from "./next-step.js";

test("stageNextStep：按阶段落到报名/公示/投票/本期/回首页", () => {
  assert.deepEqual(stageNextStep({ status: "signup" }), { href: "/signup", label: "去报名" });
  assert.deepEqual(stageNextStep({ status: "signup" }, { isPlayer: true }), {
    href: "/me",
    label: "查看我的报名",
  });
  assert.deepEqual(stageNextStep("score_public"), { href: "/scoreboard", label: "查看分数公示" });
  assert.deepEqual(stageNextStep({ status: "score_locked" }), { href: "/scoreboard", label: "查看分数公示" });
  assert.deepEqual(stageNextStep({ status: "captain_vote" }), { href: "/vote", label: "去投票选话事人" });
  assert.deepEqual(stageNextStep({ status: "captains_set" }), { href: "/vote", label: "查看投票结果" });
  assert.deepEqual(stageNextStep({ status: "ongoing" }), { href: "/period", label: "查看本期出勤" });
  assert.deepEqual(stageNextStep({ status: "finished" }), DEFAULT_NEXT_STEP);
  assert.deepEqual(stageNextStep({ status: "ended_early" }), DEFAULT_NEXT_STEP);
  assert.deepEqual(stageNextStep(null), DEFAULT_NEXT_STEP);
  assert.deepEqual(
    stageNextStep({ status: "ongoing" }, { fallback: { href: "/period", label: "前往本期出勤" } }),
    { href: "/period", label: "查看本期出勤" },
  );
  assert.deepEqual(
    stageNextStep(null, { fallback: { href: "/period", label: "前往本期出勤" } }),
    { href: "/period", label: "前往本期出勤" },
  );
});
