import test from "node:test";
import assert from "node:assert/strict";

import { MAX_BALLOT, isUrgentVoteUpdate, resolveBallotSelection, sameBallot, tiedCandidateNames, toggleBallot, voteNextStep, votePhase, voteEligibilityNotice } from "./vote-utils.js";

test("toggleBallot 勾选 / 取消 / 排序 / 上限 4", () => {
  assert.deepEqual(toggleBallot([], 3), { selected: [3], error: "" });
  assert.deepEqual(toggleBallot([3, 1], 2), { selected: [1, 2, 3], error: "" });
  assert.deepEqual(toggleBallot([1, 2, 3], 2), { selected: [1, 3], error: "" });
  assert.equal(MAX_BALLOT, 4);

  const full = toggleBallot([1, 2, 3, 4], 5);
  assert.deepEqual(full.selected, [1, 2, 3, 4]);
  assert.equal(full.error, "最多投 4 位候选人");

  const uncheckFromFull = toggleBallot([1, 2, 3, 4], 1);
  assert.deepEqual(uncheckFromFull.selected, [2, 3, 4]);
  assert.equal(uncheckFromFull.error, "");

  const uncheckOversized = toggleBallot([1, 2, 3, 4, 5], 5);
  assert.deepEqual(uncheckOversized.selected, [1, 2, 3, 4]);
  assert.equal(uncheckOversized.error, "");

  const oversizeAdd = toggleBallot([1, 2, 3, 4, 5], 6);
  assert.deepEqual(oversizeAdd.selected, [1, 2, 3, 4, 5]);
  assert.equal(oversizeAdd.error, "最多投 4 位候选人");

  assert.equal(toggleBallot([], "abc").error, "候选人参数不合法");
});

test("sameBallot 忽略顺序与重复", () => {
  assert.equal(sameBallot([2, 1], [1, 2]), true);
  assert.equal(sameBallot([], []), true);
  assert.equal(sameBallot([1], [1, 2]), false);
  assert.equal(sameBallot([1, 3], [1, 2]), false);
  assert.equal(sameBallot(null, []), true);
  assert.equal(sameBallot(new Set([2, 1]), [1, 2]), true);
  assert.deepEqual(toggleBallot(new Set([1, 2]), 3), { selected: [1, 2, 3], error: "" });
});

test("votePhase 判定阶段", () => {
  assert.equal(votePhase(null), "empty");
  assert.equal(votePhase({ status: "signup", round_status: null }), "signup");
  assert.equal(votePhase({ status: "score_public", round_status: null }), "pending");
  assert.equal(votePhase({ status: "score_locked", round_status: null }), "pending");
  assert.equal(votePhase({ status: "captain_vote", round_status: "open" }), "open");
  assert.equal(votePhase({ status: "captain_vote", round_status: "closed" }), "closed");
  assert.equal(votePhase({ status: "captains_set", round_status: "closed" }), "closed");
  assert.equal(votePhase({ status: "ongoing", round_status: "closed" }), "closed");
  assert.equal(votePhase({ status: "ended_early", round_status: null }), "terminated");
  assert.equal(votePhase({ status: "ended_early", round_status: "open" }), "terminated");
  assert.equal(votePhase({ status: "ended_early", round_status: "closed" }), "closed");
  assert.equal(votePhase({ status: "captains_set", round_status: null, ranking: [] }), "pending");
  assert.equal(
    votePhase({ status: "captains_set", round_status: null, ranking: [{ rank: 1 }] }),
    "closed",
  );
});

test("tiedCandidateNames 映射并列候选昵称", () => {
  const data = {
    tied_candidate_ids: [2, 5],
    candidates: [
      { player_id: 2, nickname: "甲" },
      { player_id: 5, nickname: "乙" },
    ],
  };
  assert.deepEqual(tiedCandidateNames(data), ["甲", "乙"]);
  assert.deepEqual(tiedCandidateNames({ tied_candidate_ids: [9], candidates: [] }), ["玩家 #9"]);
  assert.deepEqual(tiedCandidateNames(null), []);
});

test("resolveBallotSelection：轮询刷新保留未保存草稿", () => {
  const fresh = {
    my_votes: [1],
    candidates: [
      { player_id: 1, votes: 2 },
      { player_id: 3, votes: 0 },
    ],
  };
  // dirty=true 保留草稿 {3}，不被服务端 my_votes {1} 覆盖
  assert.deepEqual([...resolveBallotSelection(fresh, [3], true)], [3]);
  // 草稿里已不在候选人的 id 被剔除
  assert.deepEqual([...resolveBallotSelection(fresh, [3, 99], true)], [3]);
  // dirty=false 跟随最新 my_votes
  assert.deepEqual([...resolveBallotSelection(fresh, [3], false)], [1]);
  assert.deepEqual([...resolveBallotSelection(null, [3], false)], []);
  assert.deepEqual([...resolveBallotSelection(null, [3], true)], []);
});

test("isUrgentVoteUpdate：关闭/终止/失格立即应用，普通票数变化可延迟", () => {
  const open = { status: "captain_vote", round_status: "open", can_vote: true };
  const openOther = { status: "captain_vote", round_status: "open", can_vote: true, votes: 9 };
  assert.equal(isUrgentVoteUpdate(openOther, open), false);
  assert.equal(isUrgentVoteUpdate({ ...open, round_status: "closed" }, open), true);
  assert.equal(isUrgentVoteUpdate({ ...open, status: "ended_early" }, open), true);
  assert.equal(isUrgentVoteUpdate({ ...open, can_vote: false }, open), true);
  assert.equal(isUrgentVoteUpdate({ status: "captain_vote", round_status: "open", can_vote: false }, open), true);
  assert.equal(isUrgentVoteUpdate({ status: "signup", round_status: null, can_vote: false }, open), true);
});

test("快速勾选 1/3/4/5 与 1/2/3/4 逐步归约无丢票；第 5 位报上限", () => {
  const seq = (ids) =>
    ids.reduce((state, id) => {
      const res = toggleBallot(state, id, 4);
      assert.equal(res.error, "");
      return res.selected;
    }, []);
  assert.deepEqual(seq([1, 3, 4, 5]), [1, 3, 4, 5]);
  assert.deepEqual(seq([1, 2, 3, 4]), [1, 2, 3, 4]);
  const fifth = toggleBallot([1, 2, 3, 4], 5, 4);
  assert.equal(fifth.error, "最多投 4 位候选人");
  assert.deepEqual(fifth.selected, [1, 2, 3, 4]);
});

test("voteNextStep：关闭/终止给下一步，进行中无入口", () => {
  assert.equal(voteNextStep({ status: "captain_vote", round_status: "open" }), null);
  assert.deepEqual(
    voteNextStep({ status: "ongoing", round_status: "closed", ranking: [{ rank: 1 }] }),
    { href: "/period", label: "看本期名单" },
  );
  assert.deepEqual(
    voteNextStep({ status: "captains_set", round_status: "closed", ranking: [{ rank: 1 }] }),
    { href: "/period", label: "看本期名单" },
  );
  assert.deepEqual(
    voteNextStep({ status: "ended_early", round_status: "open" }),
    { href: "/", label: "回首页" },
  );
  assert.deepEqual(
    voteNextStep({ status: "finished", round_status: "closed", ranking: [] }),
    { href: "/", label: "回首页" },
  );
});

test("voteEligibilityNotice 用人话说明投票资格，不含快照术语", () => {
  assert.equal(voteEligibilityNotice({ canVote: true, loggedIn: true }), "");
  const guest = voteEligibilityNotice({ canVote: false, loggedIn: false });
  assert.match(guest, /首轮名单/);
  assert.match(guest, /后来报名/);
  assert.ok(!guest.includes("快照"));
  const late = voteEligibilityNotice({ canVote: false, loggedIn: true });
  assert.match(late, /不在首轮名单内/);
  assert.match(late, /锁定后才报名/);
  assert.match(late, /围观/);
  assert.ok(!late.includes("快照"));
});
