import test from "node:test";
import assert from "node:assert/strict";

import { POLL_IDLE_MS, createPollDeferral } from "./poll-defer.js";

function harness(options = {}) {
  let t = 1000;
  const timers = [];
  let timerSeq = 1;
  const setTimer = (fn, ms) => {
    const id = timerSeq++;
    timers.push({ id, at: t + ms, fn });
    return id;
  };
  const clearTimer = (id) => {
    const idx = timers.findIndex((item) => item.id === id);
    if (idx >= 0) timers.splice(idx, 1);
  };
  const advance = (ms) => {
    t += ms;
    for (;;) {
      const due = timers
        .filter((item) => item.at <= t)
        .sort((a, b) => a.at - b.at)[0];
      if (!due) break;
      timers.splice(timers.indexOf(due), 1);
      due.fn();
    }
  };
  const applied = [];
  const pendingLog = [];
  const gate = createPollDeferral({
    now: () => t,
    setTimer,
    clearTimer,
    onPending: (value) => pendingLog.push(value),
    onApply: (value) => applied.push(value),
    ...options,
  });
  return { gate, advance, applied, pendingLog, timers, setNow: (n) => { t = n; } };
}

test("空闲且无保护状态时立即应用", () => {
  const { gate, applied, pendingLog } = harness();
  assert.equal(gate.offer({ n: 1 }), true);
  assert.deepEqual(applied, [{ n: 1 }]);
  assert.deepEqual(pendingLog, [null]);
  assert.equal(gate.hasPending(), false);
});

test("展开/操作中先提示有更新，空闲窗口后自动应用最新数据", () => {
  const h = harness({ hasProtectedState: () => true });
  assert.equal(h.gate.offer({ n: 1 }), false);
  assert.equal(h.gate.hasPending(), true);
  assert.deepEqual(h.pendingLog, [{ n: 1 }]);
  assert.equal(h.timers[0].at, 1000 + POLL_IDLE_MS);

  // 窗口未到不应用
  h.advance(POLL_IDLE_MS - 1);
  assert.deepEqual(h.applied, []);

  // 第二次数据更新替换待应用值
  assert.equal(h.gate.offer({ n: 2 }), false);
  assert.deepEqual(h.gate.peekPending(), { n: 2 });

  h.advance(1);
  assert.deepEqual(h.applied, [{ n: 2 }]);
  assert.equal(h.gate.hasPending(), false);
  assert.equal(h.pendingLog.at(-1), null);
});

test("用户继续操作会重新计时，不会无限期停住也不会提前重绘", () => {
  const h = harness({ hasProtectedState: () => true });
  h.gate.offer({ n: 1 });
  h.advance(5000);
  h.gate.touch();
  assert.equal(h.timers[0].at, 6000 + POLL_IDLE_MS);
  h.advance(7999);
  assert.deepEqual(h.applied, []);
  h.advance(1);
  assert.deepEqual(h.applied, [{ n: 1 }]);
});

test("立即刷新按钮可绕过空闲窗口", () => {
  const h = harness({ hasProtectedState: () => true });
  h.gate.offer({ n: 1 });
  assert.equal(h.gate.applyNow(), true);
  assert.deepEqual(h.applied, [{ n: 1 }]);
  assert.equal(h.gate.hasPending(), false);
  assert.equal(h.gate.applyNow(), false);
});

test("忙碌（提交中）时延迟应用，结束后再按空闲窗口处理", () => {
  let busy = true;
  const h = harness({ isBusy: () => busy });
  h.gate.offer({ n: 1 });
  h.advance(POLL_IDLE_MS + 100);
  assert.deepEqual(h.applied, []);
  busy = false;
  h.gate.applyNow();
  assert.deepEqual(h.applied, [{ n: 1 }]);
});

test("clearPending / dispose 取消挂起刷新", () => {
  const h = harness({ hasProtectedState: () => true });
  h.gate.offer({ n: 1 });
  h.gate.clearPending();
  assert.equal(h.gate.hasPending(), false);
  h.advance(POLL_IDLE_MS + 1000);
  assert.deepEqual(h.applied, []);

  const h2 = harness({ hasProtectedState: () => true });
  h2.gate.offer({ n: 2 });
  h2.gate.dispose();
  h2.advance(POLL_IDLE_MS + 1000);
  assert.deepEqual(h2.applied, []);
  assert.equal(h2.gate.offer({ n: 3 }), false);
});
