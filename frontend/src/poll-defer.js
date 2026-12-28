// 自动刷新延迟器：数据变化时若用户正在筛选/展开/滚动/编辑/提交，先保留当前内容
// 并提示有更新；用户点击“立即刷新”或停止操作超过空闲窗口后自动应用最新数据。
// 计时器与时钟可注入，便于 node --test 确定性测试。

export const POLL_IDLE_MS = 8000;

export function createPollDeferral({
  idleMs = POLL_IDLE_MS,
  now = () => Date.now(),
  setTimer = (fn, ms) => setTimeout(fn, ms),
  clearTimer = (id) => clearTimeout(id),
  isBusy = () => false,
  hasProtectedState = () => false,
  onPending = () => {},
  onApply = () => {},
} = {}) {
  let pending = null;
  let timerId = null;
  let lastInteractionAt = null;
  let disposed = false;

  function clearTimerOnly() {
    if (timerId !== null) {
      clearTimer(timerId);
      timerId = null;
    }
  }

  function remainingIdle() {
    if (lastInteractionAt === null) return idleMs;
    return Math.max(0, idleMs - (now() - lastInteractionAt));
  }

  function schedule() {
    clearTimerOnly();
    if (disposed || pending === null) return;
    timerId = setTimer(() => {
      timerId = null;
      flush();
    }, remainingIdle());
  }

  function applyValue(value) {
    pending = null;
    clearTimerOnly();
    onPending(null);
    onApply(value);
  }

  function flush() {
    if (disposed || pending === null) return;
    if (isBusy()) {
      lastInteractionAt = now();
      schedule();
      return;
    }
    if (remainingIdle() > 0) {
      schedule();
      return;
    }
    applyValue(pending);
  }

  return {
    /** 尝试立即应用；受保护/忙碌时暂存并返回 false。 */
    offer(value) {
      if (disposed) return false;
      if (!isBusy() && !hasProtectedState()) {
        applyValue(value);
        return true;
      }
      const wasPending = pending !== null;
      pending = value;
      if (lastInteractionAt === null) lastInteractionAt = now();
      if (!wasPending) onPending(value);
      schedule();
      return false;
    },
    /** 记录用户操作；若有待刷新数据则重新计算空闲窗口。 */
    touch() {
      if (disposed) return;
      lastInteractionAt = now();
      if (pending !== null) schedule();
    },
    applyNow() {
      if (disposed || pending === null) return false;
      applyValue(pending);
      return true;
    },
    clearPending() {
      pending = null;
      clearTimerOnly();
    },
    hasPending() {
      return pending !== null;
    },
    peekPending() {
      return pending;
    },
    dispose() {
      disposed = true;
      pending = null;
      clearTimerOnly();
    },
  };
}
