// 运营台 `/ops`：运营登录 → 概览 / 赛季流转 / 玩家名册 / 分数异议复核 /
// 玩家举报裁决 / 本期赛务（赛果、名单变更、放鸽子、结算）/ 审计日志。
// 所有文本通过 el()/textContent 渲染；运营 cookie 独立于玩家会话。
// 每 15 秒串行轮询（后台暂停、可见时恢复）；每次写操作成功后全量刷新。

import { el } from "../dom.js";
import { api, errorMessage } from "../api.js";
import {
  button,
  card,
  clearFieldError,
  field,
  link,
  loadErrorNode,
  loadingView,
  messageArea,
  notice,
  pageHeading,
  passwordControl,
  setFieldError,
  showToast,
} from "../components.js";
import {
  disputeStatusLabel,
  formatDateTimeOr,
  formatPositions,
  reportKindLabel,
  reportStatusLabel,
  resolutionActionLabel,
  safeHttpUrl,
  seasonStatusLabel,
  spFromMmr,
} from "../format.js";
import { periodStatusLabel } from "../period-utils.js";
import {
  matchScoreText,
  matchSideLabel,
  matchStatusInfo,
  matchTitle,
  orderedMatches,
} from "../bracket-utils.js";
import {
  buildPosterViewModel,
  buildReportViewModel,
  createShareModal,
  renderSharePages,
} from "../share-image.js";
import {
  OPS_API,
  OPS_AUDIT_LIMIT,
  OPS_DELETE_MODE_OPTIONS,
  OPS_DISPUTE_DECISION_OPTIONS,
  OPS_DISPUTE_FILTERS,
  OPS_MATCH_STATUS_OPTIONS,
  OPS_POLL_MS,
  OPS_REPORT_ACTION_OPTIONS,
  OPS_REPORT_DECISION_OPTIONS,
  OPS_REPORT_FILTERS,
  OPS_ROSTER_KIND_OPTIONS,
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
  electedViaText,
  excludedCandidates,
  filterPlayers,
  formatAuditPayload,
  formatConfidence,
  formatExtracted,
  formatMmr,
  isOpsAuthError,
  matchResultMessage,
  noShowResultMessage,
  parsePositiveInt,
  periodControlsState,
  periodRosterChanges,
  periodTeams,
  playerLabel,
  playerName,
  playerStatusLabel,
  reportResolveResultMessage,
  rosterChangeResultMessage,
  seasonControlsState,
  settlementResultMessage,
  sortAuditItems,
  sortedCaptains,
  substituteCandidateOptions,
  summarizeSettlementResult,
  teamEverMembers,
  teamLabel,
  teamMembers,
  toDatetimeLocalValue,
  withdrawCaptainResultMessage,
} from "../ops-utils.js";

const TODO_ANCHORS = {
  init_season: "#ops-season",
  close_registration: "#ops-season",
  relock_initial_roster: "#ops-season",
  lock_score: "#ops-season",
  open_vote: "#ops-season",
  close_vote: "#ops-season",
  open_next_period: "#ops-season",
  review_disputes: "#ops-disputes",
  review_reports: "#ops-reports",
  anonymize_players: "#ops-players",
};

function sectionHeading(title, subtitle) {
  return el(
    "div",
    { class: "ops-section-head" },
    el("h3", { class: "ops-section-title" }, title),
    subtitle ? el("p", { class: "meta" }, subtitle) : null,
  );
}

function fillSelect(select, options, preferred) {
  const want = preferred !== undefined ? preferred : select.value;
  select.replaceChildren(
    ...options.map((opt) =>
      el(
        "option",
        { value: opt.value === null || opt.value === undefined ? "" : String(opt.value) },
        opt.label,
      ),
    ),
  );
  const values = options.map((opt) =>
    opt.value === null || opt.value === undefined ? "" : String(opt.value),
  );
  const target = want === null || want === undefined ? "" : String(want);
  select.value = values.includes(target) ? target : values[0] ?? "";
  return select.value;
}

function applyFieldErrors(fieldsMap, errors) {
  let first = null;
  for (const [key, node] of Object.entries(fieldsMap)) {
    const message = (errors && errors[key]) || "";
    setFieldError(node, message);
    if (message && !first) first = node;
  }
  return first;
}

function clearFieldErrors(fieldsMap) {
  for (const node of Object.values(fieldsMap)) clearFieldError(node);
}

function evidenceImage(src, caption, fallbackText) {
  const img = el("img", { alt: caption, class: "ops-evidence-img", loading: "lazy" });
  const fallback = el("span", { class: "ops-img-fallback", hidden: true }, fallbackText);
  const small = el(
    "span",
    { class: "ops-evidence-small", hidden: true },
    "图片过小（可能仅为占位缩略图），点击此处查看原图",
  );
  img.addEventListener("error", () => {
    img.hidden = true;
    fallback.hidden = false;
  });
  img.addEventListener("load", () => {
    if (img.naturalWidth && img.naturalHeight && (img.naturalWidth < 24 || img.naturalHeight < 24)) {
      small.hidden = false;
    }
  });
  img.src = src;
  const anchor = el(
    "a",
    {
      href: src,
      target: "_blank",
      rel: "noopener noreferrer",
      class: "ops-evidence-link",
      title: "在新标签页打开原图",
    },
    img,
    fallback,
    small,
    el("span", { class: "ops-evidence-caption meta" }, caption),
  );
  return el("figure", { class: "ops-evidence" }, anchor);
}

/** Route-level entry: load state, then show login gate or console. */
export async function renderOps(view, ctx) {
  const runtime = {
    stopped: false,
    mode: "loading",
    timer: null,
    visibilityListener: null,
    modals: new Set(),
    busyCount: 0,
    poll: null,
    lastPollAt: 0,
    expireSession: () => {},
  };

  const cleanup = () => {
    runtime.stopped = true;
    runtime.mode = "closed";
    if (runtime.timer) {
      clearInterval(runtime.timer);
      runtime.timer = null;
    }
    if (runtime.visibilityListener && typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", runtime.visibilityListener);
      runtime.visibilityListener = null;
    }
    for (const cancel of Array.from(runtime.modals)) {
      try {
        cancel();
      } catch (_err) {
        /* ignore */
      }
    }
    runtime.modals.clear();
  };

  if (typeof document !== "undefined") {
    runtime.visibilityListener = () => {
      if (runtime.stopped || runtime.mode !== "console") return;
      if (document.hidden) return;
      if (runtime.poll && Date.now() - runtime.lastPollAt >= OPS_POLL_MS) {
        runtime.poll();
      }
    };
    document.addEventListener("visibilitychange", runtime.visibilityListener);
  }

  view.replaceChildren(loadingView("加载运营台…"));
  let initialState;
  try {
    initialState = await api.get(OPS_API.state);
  } catch (err) {
    if (runtime.stopped) return cleanup;
    if (isOpsAuthError(err)) {
      mountLogin(view, ctx, runtime, { message: "", kind: "info" });
    } else {
      view.replaceChildren(loadErrorNode(err, () => ctx.reload()));
    }
    return cleanup;
  }
  if (runtime.stopped) return cleanup;
  mountConsole(view, ctx, runtime, initialState);
  return cleanup;
}

function stopPolling(runtime) {
  if (runtime.timer) {
    clearInterval(runtime.timer);
    runtime.timer = null;
  }
  runtime.poll = null;
}

function showConfirm(
  runtime,
  { title, message, details = [], confirmLabel = "确认", cancelLabel = "取消", danger = false },
) {
  return new Promise((resolve) => {
    if (runtime.stopped || typeof document === "undefined" || !document.body) {
      resolve(false);
      return;
    }
    let settled = false;
    const overlay = el("div", { class: "ops-modal-overlay" });
    const close = (value) => {
      if (settled) return;
      settled = true;
      document.removeEventListener("keydown", onKey);
      overlay.remove();
      runtime.modals.delete(cancel);
      resolve(value);
    };
    const cancel = () => close(false);
    const onKey = (ev) => {
      if (ev.key === "Escape") {
        ev.preventDefault();
        close(false);
      }
    };
    const dialog = el(
      "div",
      { class: "ops-modal", role: "dialog", "aria-modal": "true", "aria-label": title },
      el("h3", { class: "ops-modal-title" }, title),
      el("p", { class: "ops-modal-message" }, message),
      details.length
        ? el(
            "ul",
            { class: "ops-modal-list" },
            details.map((line) => el("li", null, line)),
          )
        : null,
      el(
        "div",
        { class: "ops-modal-actions" },
        button(cancelLabel, { class: "btn-ghost", onclick: cancel }),
        button(confirmLabel, {
          class: danger ? "btn-danger" : "btn-primary",
          onclick: () => close(true),
        }),
      ),
    );
    overlay.append(dialog);
    overlay.addEventListener("click", (ev) => {
      if (ev.target === overlay) cancel();
    });
    document.addEventListener("keydown", onKey);
    runtime.modals.add(cancel);
    document.body.append(overlay);
    const focusTarget = dialog.querySelector("button");
    if (focusTarget && typeof focusTarget.focus === "function") {
      focusTarget.focus();
    }
  });
}

function reportActionError(runtime, err, msgArea) {
  if (isOpsAuthError(err)) {
    runtime.expireSession();
    return;
  }
  const text = errorMessage(err);
  if (msgArea) msgArea.show(text, "error");
  showToast(text, "error");
}

function reportActionSuccess(msgArea, text) {
  if (msgArea) msgArea.show(text, "ok");
  showToast(text, "ok");
}

function setStageEnabled(btn, enabled) {
  btn.dataset.stageDisabled = enabled ? "0" : "1";
  if (btn.dataset.busy === "1") {
    btn.disabled = true;
    return;
  }
  btn.disabled = !enabled;
}

function createSubmitHandler(runtime, form, btn, idleLabel, onSubmit, guard = null) {
  form.dataset.busy = "0";
  btn.dataset.idleLabel = idleLabel;
  btn.dataset.stageDisabled = btn.disabled ? "1" : "0";
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (form.dataset.busy === "1") return;
    if (guard && !guard()) return;
    form.dataset.busy = "1";
    runtime.busyCount += 1;
    btn.disabled = true;
    btn.textContent = "提交中…";
    try {
      await onSubmit();
    } catch (err) {
      reportActionError(runtime, err, null);
    } finally {
      runtime.busyCount -= 1;
      form.dataset.busy = "0";
      btn.textContent = btn.dataset.idleLabel || idleLabel;
      btn.disabled = btn.dataset.stageDisabled === "1";
    }
  });
  return {
    btn,
    form,
    setEnabled(enabled) {
      btn.dataset.stageDisabled = enabled ? "0" : "1";
      if (form.dataset.busy === "1") {
        btn.disabled = true;
        return;
      }
      btn.disabled = !enabled;
    },
  };
}

async function runButtonAction(runtime, btn, idleLabel, fn, busyText = "提交中…") {
  if (btn.dataset.busy === "1") return;
  btn.dataset.busy = "1";
  runtime.busyCount += 1;
  btn.disabled = true;
  btn.textContent = busyText;
  try {
    await fn();
  } catch (err) {
    reportActionError(runtime, err, null);
  } finally {
    runtime.busyCount -= 1;
    btn.dataset.busy = "0";
    btn.textContent = btn.dataset.idleLabel || idleLabel;
    btn.disabled = btn.dataset.stageDisabled === "1";
  }
}

function mountLogin(view, ctx, runtime, { message = "", kind = "info" } = {}) {
  stopPolling(runtime);
  runtime.mode = "login";
  for (const cancel of Array.from(runtime.modals)) {
    try {
      cancel();
    } catch (_err) {
      /* ignore */
    }
  }
  runtime.modals.clear();

  const heading = pageHeading("运营台", "运营控制台（仅运营人员）。所有操作均写入审计日志。");
  const msg = messageArea();
  const pw = passwordControl({
    name: "password",
    placeholder: "运营口令",
    autocomplete: "current-password",
    label: "运营口令",
  });
  const pwField = field("运营口令", pw.node, {
    hint: "口令由部署方在服务端配置；连续输错 5 次将限制该 IP 15 分钟。",
  });
  const submitBtn = el("button", { type: "submit", class: "btn btn-primary btn-block" }, "登录");
  const form = el(
    "form",
    { class: "ops-form ops-login-form", noValidate: true },
    pwField,
    msg.node,
    submitBtn,
  );
  form.dataset.busy = "0";

  let busy = false;
  async function submit() {
    if (busy) return;
    clearFieldError(pwField);
    msg.clear();
    const res = buildLoginPayload(pw.input.value);
    if (!res.ok) {
      setFieldError(pwField, res.errors.password);
      msg.show(res.error, "error");
      return;
    }
    busy = true;
    form.dataset.busy = "1";
    runtime.busyCount += 1;
    submitBtn.disabled = true;
    submitBtn.textContent = "登录中…";
    try {
      await api.post(OPS_API.login, res.payload);
      if (runtime.stopped) return;
      let nextState;
      try {
        nextState = await api.get(OPS_API.state);
      } catch (err2) {
        if (runtime.stopped) return;
        msg.show(
          isOpsAuthError(err2) ? "登录状态未生效，请重试。" : errorMessage(err2),
          "error",
        );
        return;
      }
      if (runtime.stopped) return;
      pw.input.value = "";
      mountConsole(view, ctx, runtime, nextState);
    } catch (err) {
      if (runtime.stopped) return;
      const text = errorMessage(err);
      msg.show(text, "error");
      setFieldError(pwField, text);
    } finally {
      busy = false;
      form.dataset.busy = "0";
      runtime.busyCount -= 1;
      submitBtn.disabled = false;
      submitBtn.textContent = "登录";
    }
  }
  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    submit();
  });

  const loginCard = card(
    "运营登录",
    notice("请输入运营口令。登录成功后可在本页管理赛季、玩家、复核、赛务与审计。", "info"),
    form,
  );
  loginCard.classList.add("ops-login-card");
  const wrap = el("div", { class: "ops-login-wrap" }, heading, message ? notice(message, kind) : null, loginCard);
  view.replaceChildren(wrap);
}

function mountConsole(view, ctx, runtime, initialState) {
  stopPolling(runtime);
  runtime.mode = "console";

  const data = {
    state: initialState,
    period: null,
    periodError: "",
    periodSeq: 0,
    bracket: null,
    bracketError: "",
    vote: null,
    voteError: "",
    disputes: {
      status: "all",
      items: [],
      counts: {},
      loaded: false,
      loading: false,
      error: "",
      seq: 0,
    },
    reports: {
      status: "all",
      items: [],
      counts: {},
      loaded: false,
      loading: false,
      error: "",
      seq: 0,
    },
    audit: {
      items: [],
      loaded: false,
      loading: false,
      error: "",
      seq: 0,
    },
    pollInFlight: false,
    lastRefreshedAt: 0,
  };
  const ui = {
    drafts: new Map(),
    inputMemory: new Map(),
    season: null,
    players: null,
    disputes: null,
    reports: null,
    period: null,
    audit: null,
  };

  runtime.expireSession = () => {
    if (runtime.stopped || runtime.mode === "login") return;
    mountLogin(view, ctx, runtime, {
      message: "运营登录已失效，请重新登录。",
      kind: "error",
    });
  };

  // ---------- shell ----------
  const heading = pageHeading(
    "运营台",
    "运营控制台：赛季流转、玩家名册、分数异议/举报复核、本期赛务与审计。页面每 15 秒自动刷新（后台暂停），每次操作后立即刷新。",
  );
  const refreshBtn = button("刷新数据", { class: "btn-ghost" });
  const logoutBtn = button("退出登录", { class: "btn-ghost" });
  const logoutAllBtn = button("全部登出", { class: "btn-danger" });
  const topbar = el(
    "div",
    { class: "ops-topbar" },
    heading,
    el("div", { class: "ops-topbar-actions" }, refreshBtn, logoutBtn, logoutAllBtn),
  );
  const globalMsg = messageArea();
  const pollHost = el("div", { class: "poll-status", "aria-live": "polite" });
  const subnav = el(
    "nav",
    { class: "ops-subnav", "aria-label": "运营台分区" },
    [
      ["#ops-overview", "概览"],
      ["#ops-season", "赛季流转"],
      ["#ops-players", "玩家名册"],
      ["#ops-disputes", "分数异议"],
      ["#ops-reports", "玩家举报"],
      ["#ops-period", "本期赛务"],
      ["#ops-audit", "审计日志"],
    ].map(([href, label]) => el("a", { href }, label)),
  );
  const dashboardHost = el("div");
  const seasonHost = el("div");
  const playersHost = el("div");
  const disputesHost = el("div");
  const reportsHost = el("div");
  const periodHost = el("div");
  const auditHost = el("div");
  const root = el(
    "div",
    { class: "ops-root" },
    topbar,
    globalMsg.node,
    pollHost,
    subnav,
    el("section", { id: "ops-overview", class: "ops-section" }, dashboardHost),
    el("section", { id: "ops-season", class: "ops-section" }, seasonHost),
    el("section", { id: "ops-players", class: "ops-section" }, playersHost),
    el("section", { id: "ops-disputes", class: "ops-section" }, disputesHost),
    el("section", { id: "ops-reports", class: "ops-section" }, reportsHost),
    el("section", { id: "ops-period", class: "ops-section" }, periodHost),
    el("section", { id: "ops-audit", class: "ops-section" }, auditHost),
  );
  view.replaceChildren(root);

  // ---------- generic draft helpers ----------
  function getDraft(key) {
    return ui.drafts.get(key) || null;
  }
  function ensureDraft(key, initial) {
    let draft = ui.drafts.get(key);
    if (!draft) {
      draft = { ...initial };
      ui.drafts.set(key, draft);
    }
    return draft;
  }
  function bindDraft(node, key, initial, fieldName, eventName = "input") {
    const handler = () => {
      const draft = ensureDraft(key, initial);
      draft[fieldName] = node.value;
    };
    node.addEventListener(eventName, handler);
    if (eventName !== "input") node.addEventListener("input", handler);
    return node;
  }
  function rememberedInput(key, attrs = {}) {
    const input = el("input", {
      type: "text",
      value: ui.inputMemory.get(key) || "",
      autocomplete: "off",
      ...attrs,
    });
    input.addEventListener("input", () => {
      ui.inputMemory.set(key, input.value);
    });
    return input;
  }

  // ---------- loaders ----------
  async function runLoad(fn) {
    try {
      await fn();
      return { ok: true };
    } catch (err) {
      if (isOpsAuthError(err)) {
        runtime.expireSession();
        return { ok: false, auth: true, error: "登录已失效" };
      }
      return { ok: false, error: errorMessage(err) };
    }
  }

  function updatePollStatus(errorText = "") {
    if (errorText) {
      pollHost.textContent = `自动刷新异常：${errorText}（将继续重试）`;
      return;
    }
    if (!data.lastRefreshedAt) {
      pollHost.textContent = "";
      return;
    }
    pollHost.textContent = `最近刷新：${formatDateTimeOr(
      new Date(data.lastRefreshedAt).toISOString(),
    )}（每 ${Math.round(OPS_POLL_MS / 1000)} 秒自动刷新，后台暂停）`;
  }

  async function loadState() {
    const next = await api.get(OPS_API.state);
    data.state = next;
    renderDashboard();
    syncSeason();
    syncPlayers();
    renderPeriodSection();
    syncDisputeFilters();
    syncReportFilters();
  }

  async function loadPeriodData() {
    const seq = ++data.periodSeq;
    const [pRes, bRes, vRes] = await Promise.allSettled([
      api.get("/api/period"),
      api.get("/api/bracket"),
      api.get("/api/vote"),
    ]);
    if (seq !== data.periodSeq) return;
    if (pRes.status === "fulfilled") {
      data.period = pRes.value;
      data.periodError = "";
    } else {
      data.periodError = errorMessage(pRes.reason);
    }
    if (bRes.status === "fulfilled") {
      data.bracket = bRes.value;
      data.bracketError = "";
    } else {
      data.bracketError = errorMessage(bRes.reason);
    }
    if (vRes.status === "fulfilled") {
      data.vote = vRes.value;
      data.voteError = "";
    } else {
      data.voteError = errorMessage(vRes.reason);
    }
    renderPeriodSection();
    renderCaptainsIfChanged();
  }

  async function loadDisputes({ silent = false } = {}) {
    const status = data.disputes.status;
    const seq = ++data.disputes.seq;
    data.disputes.loading = true;
    if (!silent) renderDisputes();
    try {
      const payload = await api.get(OPS_API.disputes(status));
      if (seq !== data.disputes.seq) return;
      data.disputes.items = Array.isArray(payload.items) ? payload.items : [];
      data.disputes.counts =
        payload.counts && typeof payload.counts === "object" ? payload.counts : {};
      data.disputes.loaded = true;
      data.disputes.error = "";
    } catch (err) {
      if (seq !== data.disputes.seq) return;
      if (isOpsAuthError(err)) throw err;
      data.disputes.error = errorMessage(err);
      data.disputes.loaded = true;
    } finally {
      if (seq === data.disputes.seq) {
        data.disputes.loading = false;
        renderDisputes();
        syncDisputeFilters();
      }
    }
  }

  async function loadReports({ silent = false } = {}) {
    const status = data.reports.status;
    const seq = ++data.reports.seq;
    data.reports.loading = true;
    if (!silent) renderReports();
    try {
      const payload = await api.get(OPS_API.reports(status));
      if (seq !== data.reports.seq) return;
      data.reports.items = Array.isArray(payload.items) ? payload.items : [];
      data.reports.counts =
        payload.counts && typeof payload.counts === "object" ? payload.counts : {};
      data.reports.loaded = true;
      data.reports.error = "";
    } catch (err) {
      if (seq !== data.reports.seq) return;
      if (isOpsAuthError(err)) throw err;
      data.reports.error = errorMessage(err);
      data.reports.loaded = true;
    } finally {
      if (seq === data.reports.seq) {
        data.reports.loading = false;
        renderReports();
        syncReportFilters();
      }
    }
  }

  async function loadAudit({ silent = false } = {}) {
    const seq = ++data.audit.seq;
    data.audit.loading = true;
    if (!silent) renderAudit();
    try {
      const payload = await api.get(OPS_API.audit(OPS_AUDIT_LIMIT));
      if (seq !== data.audit.seq) return;
      data.audit.items = Array.isArray(payload.items) ? payload.items : [];
      data.audit.loaded = true;
      data.audit.error = "";
    } catch (err) {
      if (seq !== data.audit.seq) return;
      if (isOpsAuthError(err)) throw err;
      data.audit.error = errorMessage(err);
      data.audit.loaded = true;
    } finally {
      if (seq === data.audit.seq) {
        data.audit.loading = false;
        renderAudit();
      }
    }
  }

  async function refreshAll({ manual = false } = {}) {
    const results = await Promise.all([
      runLoad(() => loadState()),
      runLoad(() => loadPeriodData()),
      runLoad(() => loadDisputes({ silent: true })),
      runLoad(() => loadReports({ silent: true })),
      runLoad(() => loadAudit({ silent: true })),
    ]);
    if (runtime.stopped || runtime.mode !== "console") return results;
    const firstError = results.find((item) => !item.ok && !item.auth);
    data.lastRefreshedAt = Date.now();
    updatePollStatus(firstError ? firstError.error : "");
    if (manual) {
      if (firstError) globalMsg.show(`部分刷新失败：${firstError.error}`, "error");
      else globalMsg.show("数据已刷新。", "ok");
    }
    return results;
  }

  async function pollRefresh() {
    if (runtime.stopped || runtime.mode !== "console") return;
    if (typeof document !== "undefined" && document.hidden) return;
    if (runtime.busyCount > 0 || data.pollInFlight) return;
    data.pollInFlight = true;
    runtime.lastPollAt = Date.now();
    try {
      const results = await Promise.all([
        runLoad(() => loadState()),
        runLoad(() => loadPeriodData()),
        runLoad(() => loadDisputes({ silent: true })),
        runLoad(() => loadReports({ silent: true })),
      ]);
      if (runtime.stopped || runtime.mode !== "console") return;
      const firstError = results.find((item) => !item.ok && !item.auth);
      data.lastRefreshedAt = Date.now();
      updatePollStatus(firstError ? firstError.error : "");
    } finally {
      data.pollInFlight = false;
    }
  }

  // =========================================================================
  // Dashboard
  // =========================================================================
  function kvTile(label, value) {
    return el(
      "div",
      { class: "ops-kv" },
      el("span", { class: "ops-kv-label" }, label),
      el("span", { class: "ops-kv-value" }, value === null || value === undefined ? "—" : String(value)),
    );
  }

  function renderDashboard() {
    const state = data.state || {};
    const season = state.season || null;
    const thresholds = state.thresholds || {};
    const counts = state.counts || {};
    const controls = seasonControlsState(state);

    const statusCard = el("section", { class: "card ops-card" }, el("h3", { class: "card-title" }, "赛季状态"));
    if (!season) {
      statusCard.append(notice("尚未初始化赛季。请先在「赛季流转」中初始化赛季。", "info"));
    } else {
      statusCard.append(
        el(
          "div",
          { class: "status-line" },
          el(
            "span",
            { class: `badge status-${season.status || "none"}` },
            seasonStatusLabel(season.status),
          ),
          el("span", { class: "badge badge-strong" }, `赛季 #${season.id}`),
          el("span", null, `名称：${season.name || "—"}`),
          el("span", { class: "badge" }, `共 ${season.periods_total ?? "—"} 期`),
        ),
      );
      const times = [];
      if (season.registration_closed_at) times.push(`锁定首轮名单：${formatDateTimeOr(season.registration_closed_at)}`);
      if (season.score_lock_at) times.push(`公示截止：${formatDateTimeOr(season.score_lock_at)}`);
      if (season.ended_at) times.push(`结束时间：${formatDateTimeOr(season.ended_at)}`);
      if (times.length) statusCard.append(el("p", { class: "meta" }, times.join(" · ")));
      if (season.ended_reason) {
        statusCard.append(el("p", { class: "meta" }, `结束原因：${season.ended_reason}`));
      }
      if (season.created_at) {
        statusCard.append(el("p", { class: "meta" }, `创建时间：${formatDateTimeOr(season.created_at)}`));
      }
      const league = safeHttpUrl(season.league_url || state.league_url || "");
      statusCard.append(
        league
          ? el(
              "p",
              { class: "meta" },
              "Steam 联赛链接：",
              el("a", { href: league, target: "_blank", rel: "noopener noreferrer" }, league),
            )
          : el("p", { class: "meta" }, "Steam 联赛链接：未设置"),
      );
    }

    const todos = Array.isArray(state.todos) ? state.todos : [];
    const todoCard = el("section", { class: "card ops-card" }, el("h3", { class: "card-title" }, "待办"));
    if (!todos.length) {
      todoCard.append(el("p", { class: "muted" }, "当前没有待办。"));
    } else {
      const list = el("ul", { class: "todo-list ops-todo-list" });
      for (const todo of todos) {
        const anchor = TODO_ANCHORS[todo.key] || "#ops-overview";
        list.append(
          el(
            "li",
            { class: "ops-todo-item" },
            el("a", { href: anchor }, todo.label || todo.key),
            todo.blocked ? el("span", { class: "badge badge-warn" }, "受阻") : null,
            todo.pending !== undefined && todo.pending !== null
              ? el("span", { class: "badge badge-strong" }, `待处理 ${todo.pending}`)
              : null,
          ),
        );
      }
      todoCard.append(list);
    }

    const thresholdCard = el("section", { class: "card ops-card" }, el("h3", { class: "card-title" }, "报名门槛与计数"));
    const grid = el("div", { class: "ops-kv-grid" });
    const seasonTotalSignup = state.season_signup_count ?? state.signup_count ?? counts.registered_players ?? "—";
    const relockInfo = state.relock || null;
    grid.append(
      kvTile(
        "首轮有效报名",
        `${state.registered_count ?? "—"} / ${thresholds.min_registered_players ?? "—"}`,
      ),
      kvTile("赛季总报名", seasonTotalSignup),
      kvTile(
        "话事人候选",
        `${state.candidate_count ?? counts.candidate_players ?? "—"} / ${thresholds.min_candidates ?? "—"}`,
      ),
      kvTile("已排除候选", state.excluded_candidate_count ?? counts.excluded_candidates ?? 0),
      kvTile("需人工复核", counts.needs_review ?? 0),
      kvTile("称号字典", `${counts.title_defs ?? 0} / 22`),
      kvTile("待处理分数异议", state.pending_disputes ?? 0),
      kvTile("待处理玩家举报", state.pending_reports ?? 0),
      kvTile(
        "开票门槛（首轮名单）",
        thresholds.met
          ? "已满足"
          : `未满足（还差报名 ${thresholds.need_players ?? 0} / 候选 ${thresholds.need_candidates ?? 0}）`,
      ),
    );
    if (relockInfo && relockInfo.allowed_stage) {
      grid.append(
        kvTile(
          "重新锁定资格",
          relockInfo.met
            ? `可重锁（当前有效报名 ${relockInfo.registered_count ?? "—"} / 候选 ${relockInfo.candidate_count ?? "—"}）`
            : `人数不足（还差报名 ${relockInfo.need_players ?? 0} / 候选 ${relockInfo.need_candidates ?? 0}）`,
        ),
      );
    }
    thresholdCard.append(grid);
    const lateSignupCount = Number(state.late_signup_count ?? 0);
    const missingInitialCount = Number(state.missing_initial_count ?? 0);
    if (lateSignupCount > 0 || missingInitialCount > 0) {
      const parts = [`首轮名单内当前有效 ${state.registered_count ?? "—"} 人`];
      if (lateSignupCount > 0) parts.push(`锁定后新报名 ${lateSignupCount} 人`);
      if (missingInitialCount > 0) parts.push(`原首轮名单失效 ${missingInitialCount} 人`);
      thresholdCard.append(
        el(
          "p",
          { class: "meta" },
          `赛季总报名 ${seasonTotalSignup} 人（${parts.join("，")}）。锁定后新报名不参与本轮话事人投票和候选；如需调整名单或人数不足导致无法开票，可在开票前重新锁定首轮名单并重新公示 24 小时。`,
        ),
      );
    }

    const period = state.current_period || null;
    const periodCard = el("section", { class: "card ops-card" }, el("h3", { class: "card-title" }, "当前期次"));
    if (!period) {
      periodCard.append(el("p", { class: "muted" }, "尚未开启任何期次。"));
    } else {
      periodCard.append(
        el(
          "div",
          { class: "status-line" },
          el("span", { class: "badge badge-strong" }, `第 ${period.period_no} 期`),
          el("span", { class: `badge status-${period.status || "none"}` }, periodStatusLabel(period.status)),
          el(
            "span",
            { class: "badge" },
            `在任话事人 ${(Array.isArray(period.captains) ? period.captains.length : 0) || period.captains_present || 0}/4`,
          ),
          el("span", { class: "badge" }, `名册 ${period.roster_count ?? 0}`),
        ),
      );
      const cp = Array.isArray(period.captains) ? period.captains : [];
      if (cp.length) {
        periodCard.append(
          el(
            "p",
            { class: "meta" },
            `在任话事人：${cp
              .map((c) => `${c.seed_no ?? "?"} 号 ${c.nickname || `玩家 #${c.player_id}`}`)
              .join("、")}`,
          ),
        );
      }
      const times = [];
      if (period.departed_at) times.push(`发车：${formatDateTimeOr(period.departed_at)}`);
      if (period.drafted_at) times.push(`选人完成：${formatDateTimeOr(period.drafted_at)}`);
      if (period.settled_at) times.push(`结算：${formatDateTimeOr(period.settled_at)}`);
      if (times.length) periodCard.append(el("p", { class: "meta" }, times.join(" · ")));
      periodCard.append(
        el(
          "p",
          { class: "actions-row" },
          link("/period", "公开本期名单页", { class: "btn btn-ghost" }),
          link("/bracket", "公开分组与对阵页", { class: "btn btn-ghost" }),
        ),
      );
    }

    const recent = Array.isArray(state.recent_audit) ? state.recent_audit : [];
    const recentCard = el("section", { class: "card ops-card" }, el("h3", { class: "card-title" }, "最近审计（最近 10 条）"));
    if (!recent.length) {
      recentCard.append(el("p", { class: "muted" }, "暂无审计记录。"));
    } else {
      const list = el("ul", { class: "ops-mini-audit" });
      for (const item of recent) {
        list.append(
          el(
            "li",
            { class: "ops-mini-audit-item" },
            el("span", { class: "meta" }, formatDateTimeOr(item.created_at)),
            " ",
            el("strong", null, auditActionLabel(item.action)),
            " ",
            el("span", { class: "meta" }, `· ${auditActorLabel(item)} · ${auditTargetLabel(item)}`),
          ),
        );
      }
      recentCard.append(
        list,
        el("p", { class: "actions-row" }, el("a", { href: "#ops-audit", class: "btn btn-ghost" }, "查看完整审计日志")),
      );
    }

    dashboardHost.replaceChildren(
      sectionHeading("运营概览", "当前赛季状态、门槛、待办、当前期次与最近审计。每次操作后自动刷新。"),
      el("div", { class: "ops-grid-2" }, statusCard, todoCard),
      el("div", { class: "ops-grid-2" }, thresholdCard, periodCard),
      recentCard,
    );
  }

  // =========================================================================
  // Season section
  // =========================================================================
  function buildSeasonSection() {
    seasonHost.replaceChildren(
      sectionHeading(
        "赛季流转",
        "报名 → 分数公示 → 锁定 → 话事人投票 → 话事人产生 → 各期。阶段不适用时按钮禁用并提示，最终以服务端校验为准。",
      ),
    );

    // ---- init + league URL ----
    const initCard = el("section", { class: "card ops-card", id: "ops-season-init" });
    initCard.append(el("h3", { class: "card-title" }, "赛季初始化与联赛链接"));
    const initNotice = notice("尚无赛季：填写赛季名称与总期数后初始化。", "info");
    const initMsg = messageArea();
    const initName = el("input", {
      type: "text",
      value: "S1",
      maxlength: "64",
      autocomplete: "off",
    });
    const initPeriods = el("input", {
      type: "number",
      value: "4",
      min: "1",
      max: "100",
      step: "1",
      inputmode: "numeric",
    });
    const initLeague = el("input", {
      type: "text",
      placeholder: "https://...（可选）",
      autocomplete: "off",
    });
    const initFields = {
      name: field("赛季名称", initName, { hint: "1–64 字。" }),
      periods_total: field("总期数", initPeriods, { hint: "1–100 的整数。" }),
      league_url: field("Steam 联赛链接（可选）", initLeague, {
        hint: "仅支持 http:// 或 https:// 开头，≤500 字符。",
      }),
    };
    const initSubmit = el("button", { type: "submit", class: "btn btn-primary" }, "初始化赛季");
    const initForm = el(
      "form",
      { class: "ops-form", noValidate: true },
      initFields.name,
      initFields.periods_total,
      initFields.league_url,
      el("div", { class: "form-actions" }, initSubmit),
    );
    const initControl = createSubmitHandler(
      runtime,
      initForm,
      initSubmit,
      "初始化赛季",
      async () => {
        initMsg.clear();
        clearFieldErrors(initFields);
        const res = buildSeasonInitPayload({
          name: initName.value,
          periods_total: initPeriods.value,
          league_url: initLeague.value,
        });
        if (!res.ok) {
          applyFieldErrors(initFields, res.errors);
          initMsg.show("请检查标红的输入项。", "error");
          return;
        }
        try {
          const response = await api.post(OPS_API.seasonInit, res.payload);
          reportActionSuccess(
            initMsg,
            `赛季已初始化（#${response.season_id ?? "—"}，状态：${seasonStatusLabel(response.status)}）。`,
          );
          initName.value = "S1";
          initPeriods.value = "4";
          initLeague.value = "";
          await refreshAll();
        } catch (err) {
          reportActionError(runtime, err, initMsg);
        }
      },
      () => {
        if (!seasonControlsState(data.state).canInit) {
          initMsg.show("赛季已存在，不能重复初始化。", "error");
          return false;
        }
        return true;
      },
    );
    initCard.append(initNotice, initForm, initMsg.node);

    const leagueMsg = messageArea();
    const leagueInput = el("input", {
      type: "text",
      placeholder: "https://...",
      autocomplete: "off",
    });
    const leagueFields = {
      league_url: field("Steam 联赛链接", leagueInput, {
        hint: "http:// 或 https:// 开头，≤500 字符；任何阶段均可更新。",
      }),
    };
    const leagueSubmit = el("button", { type: "submit", class: "btn btn-primary" }, "更新联赛链接");
    const leagueForm = el(
      "form",
      { class: "ops-form", noValidate: true },
      leagueFields.league_url,
      el("div", { class: "form-actions" }, leagueSubmit),
    );
    const leagueControl = createSubmitHandler(
      runtime,
      leagueForm,
      leagueSubmit,
      "更新联赛链接",
      async () => {
        leagueMsg.clear();
        clearFieldErrors(leagueFields);
        const res = buildLeagueUrlPayload(leagueInput.value);
        if (!res.ok) {
          applyFieldErrors(leagueFields, res.errors);
          leagueMsg.show("请检查标红的输入项。", "error");
          return;
        }
        try {
          const response = await api.post(OPS_API.leagueUrl, res.payload);
          ui.inputMemory.delete("leagueDirty");
          if (ui.season) ui.season.leagueDirty = false;
          leagueInput.value = response.league_url || res.payload.league_url || "";
          reportActionSuccess(
            leagueMsg,
            `联赛链接已更新：${response.league_url || res.payload.league_url}`,
          );
          await refreshAll();
        } catch (err) {
          reportActionError(runtime, err, leagueMsg);
        }
      },
      () => {
        if (!seasonControlsState(data.state).hasSeason) {
          leagueMsg.show("赛季尚未初始化，无法更新联赛链接。", "error");
          return false;
        }
        return true;
      },
    );
    leagueInput.addEventListener("input", () => {
      if (ui.season) ui.season.leagueDirty = true;
    });
    const leagueCurrent = el("p", { class: "meta" });
    const leagueWrap = el(
      "div",
      { class: "ops-form-block ops-divider" },
      el("h4", { class: "subhead" }, "更新联赛链接"),
      leagueCurrent,
      leagueForm,
      leagueMsg.node,
    );
    initCard.append(leagueWrap);

    // ---- stage transitions ----
    const stageCard = el("section", { class: "card ops-card", id: "ops-season-stage" });
    stageCard.append(
      el("h3", { class: "card-title" }, "阶段推进"),
      el("p", { class: "meta" }, "每次推进都会写入审计日志；点击后会先弹出确认。"),
    );
    function stageRow({ key, label, className = "btn-primary", onClick }) {
      const msg = messageArea();
      const btn = button(label, { class: className });
      const hint = el("p", { class: "ops-action-hint meta" });
      const row = el(
        "div",
        { class: "ops-action-row", dataset: { key } },
        el("div", { class: "ops-action-row-head" }, btn),
        hint,
        msg.node,
      );
      btn.addEventListener("click", () => {
        if (btn.dataset.stageDisabled === "1") return;
        onClick(btn, msg);
      });
      return { row, btn, hint, msg };
    }

    const stageClose = stageRow({
      key: "lock_initial_roster",
      label: "锁定首轮名单并进入分数公示",
      onClick: async (btn, msg) => {
        const currentStatus = data.state && data.state.status;
        const relocking =
          currentStatus === "score_public" || currentStatus === "score_locked";
        const ok = await showConfirm(
          runtime,
          relocking
            ? {
                title: "重新锁定首轮名单并重新公示 24 小时",
                message:
                  "将按当前有效报名者和愿意当话事人的报名者重新生成首轮名单与候选，并重新开始 24 小时分数公示。",
                details: [
                  "保留所有报名、原始关系、历史审核与审计记录；旧首轮名单仅作历史审计保留。",
                  "锁定后新报名者会进入新的首轮名单；投票开启后不可再重新锁定。",
                  "若当前有效报名不足 20 人或愿意当话事人不足 4 位，服务端会拒绝。",
                ],
                confirmLabel: "确认重新锁定并重新公示",
                danger: true,
              }
            : {
                title: "锁定首轮名单",
                message:
                  "将锁定首轮公示/投票名单并进入分数公示期（score_public），同时解析现有报名者的羁绊与宿敌关系。",
                details: [
                  "公示期默认 24 小时，可顺延或提前锁定。",
                  "赛季报名继续开放，锁定后新报名者可正常参赛和上车，但不参加本轮话事人投票、也不会成为候选。",
                ],
                confirmLabel: "锁定首轮名单",
              },
        );
        if (!ok) return;
        const actionLabel = relocking
          ? "重新锁定首轮名单并重新公示"
          : "锁定首轮名单并进入分数公示";
        await runButtonAction(runtime, btn, actionLabel, async () => {
          msg.clear();
          try {
            const res = await api.post(OPS_API.closeRegistration, { confirm: true });
            reportActionSuccess(
              msg,
              relocking
                ? `已重新锁定首轮名单并重新公示 24 小时：有效报名 ${res.registered_count ?? "—"} 人、候选 ${res.candidate_count ?? "—"} 位；解析关系 ${res.relation_count ?? 0} 条（羁绊 ${res.bond_count ?? 0} / 宿敌 ${res.grudge_count ?? 0}）；公示截止 ${formatDateTimeOr(res.score_lock_at)}；历史审核与审计已保留。`
                : `已锁定首轮名单：有效报名 ${res.registered_count ?? "—"} 人、候选 ${res.candidate_count ?? "—"} 位；解析关系 ${res.relation_count ?? 0} 条（羁绊 ${res.bond_count ?? 0} / 宿敌 ${res.grudge_count ?? 0}）；公示截止 ${formatDateTimeOr(res.score_lock_at)}。`,
            );
            await refreshAll();
          } catch (err) {
            reportActionError(runtime, err, msg);
          }
        });
      },
    });
    const stageLock = stageRow({
      key: "lock_score",
      label: "提前锁定公示分数",
      onClick: async (btn, msg) => {
        const ok = await showConfirm(runtime, {
          title: "提前锁定公示分数",
          message: "将立即结束分数公示并把赛季推进到 score_locked；此后不能再更正分数或复核异议/举报。",
          confirmLabel: "锁定分数",
        });
        if (!ok) return;
        await runButtonAction(runtime, btn, "提前锁定公示分数", async () => {
          msg.clear();
          try {
            const res = await api.post(OPS_API.lockScore, {});
            reportActionSuccess(
              msg,
              res.already_locked ? "公示期已到期并自动锁定分数。" : "已提前锁定公示分数。",
            );
            await refreshAll();
          } catch (err) {
            reportActionError(runtime, err, msg);
          }
        });
      },
    });
    const stageVoteOpen = stageRow({
      key: "vote_open",
      label: "开启话事人投票",
      onClick: async (btn, msg) => {
        const ok = await showConfirm(runtime, {
          title: "开启投票",
          message: "将锁定话事人候选名单并开启第 1 轮投票（captain_vote）。",
          details: ["开启后不能再移出候选或重新锁定首轮名单。", "若有效候选不足 4 位，服务端会拒绝。"],
          confirmLabel: "开启投票",
        });
        if (!ok) return;
        await runButtonAction(runtime, btn, "开启话事人投票", async () => {
          msg.clear();
          try {
            const res = await api.post(OPS_API.voteOpen, {});
            reportActionSuccess(
              msg,
              `已开启投票：候选 ${res.candidate_count ?? "—"} 位${res.already_open ? "（此前已开启）" : ""}。`,
            );
            await refreshAll();
          } catch (err) {
            reportActionError(runtime, err, msg);
          }
        });
      },
    });
    const stageVoteClose = stageRow({
      key: "vote_close",
      label: "关闭投票并统计话事人",
      onClick: async (btn, msg) => {
        const candidateCount = Number(
          data.state && data.state.candidate_count !== undefined
            ? data.state.candidate_count
            : 0,
        );
        const subCount = Math.max(0, Math.min(2, (Number.isFinite(candidateCount) ? candidateCount : 0) - 4));
        const subText = subCount > 0 ? `${subCount} 位候补（投票排名第 5、6 名）` : "候补（候选不足 6 位时可能无候补）";
        const ok = await showConfirm(runtime, {
          title: "关闭投票",
          message: `将关闭投票并按票数、恩怨/羁绊、抽签规则产生 4 位话事人与 ${subText}。`,
          confirmLabel: "关闭投票",
        });
        if (!ok) return;
        await runButtonAction(runtime, btn, "关闭投票并统计话事人", async () => {
          msg.clear();
          try {
            const res = await api.post(OPS_API.voteClose, {});
            const captainsText = Array.isArray(res.captains)
              ? res.captains
                  .map((c) => `${c.nickname || `玩家 #${c.player_id}`}（${c.seed_no} 号种子）`)
                  .join("、")
              : "";
            const prefix = res.already_closed
              ? "投票此前已关闭，返回已存结果"
              : `投票已关闭：${res.voter_count ?? 0} 人投票、共 ${res.total_votes ?? 0} 票`;
            reportActionSuccess(
              msg,
              `${prefix}；话事人：${captainsText || "—"}。`,
            );
            await refreshAll();
          } catch (err) {
            reportActionError(runtime, err, msg);
          }
        });
      },
    });
    stageCard.append(
      stageClose.row,
      stageLock.row,
      stageVoteOpen.row,
      stageVoteClose.row,
    );

    // ---- score public tools: extend + score correct ----
    const extendCard = el("section", { class: "card ops-card", id: "ops-season-extend" });
    extendCard.append(el("h3", { class: "card-title" }, "顺延公示期"));
    const extendLockInfo = el("p", { class: "meta" });
    const extendMsg = messageArea();
    const extendMinutes = el("input", {
      type: "number",
      min: "1",
      max: "10080",
      step: "1",
      inputmode: "numeric",
      placeholder: "例如 60",
    });
    const extendReason = el("input", {
      type: "text",
      maxlength: "500",
      placeholder: "顺延原因（必填）",
      autocomplete: "off",
    });
    const extendFields = {
      minutes: field("顺延分钟数", extendMinutes, { hint: "1–10080 分钟（最长 7 天）。" }),
      reason: field("顺延原因", extendReason, { hint: "≤500 字，写入审计。" }),
    };
    const extendSubmit = el("button", { type: "submit", class: "btn btn-primary" }, "顺延公示");
    const extendForm = el(
      "form",
      { class: "ops-form", noValidate: true },
      extendFields.minutes,
      extendFields.reason,
      el("div", { class: "form-actions" }, extendSubmit),
    );
    const extendHint = el("p", { class: "meta" });
    const extendControl = createSubmitHandler(
      runtime,
      extendForm,
      extendSubmit,
      "顺延公示",
      async () => {
        extendMsg.clear();
        clearFieldErrors(extendFields);
        const res = buildExtendScoreLockPayload({
          minutes: extendMinutes.value,
          reason: extendReason.value,
        });
        if (!res.ok) {
          applyFieldErrors(extendFields, res.errors);
          extendMsg.show("请检查标红的输入项。", "error");
          return;
        }
        try {
          const response = await api.post(OPS_API.extendScoreLock, res.payload);
          extendMinutes.value = "";
          extendReason.value = "";
          reportActionSuccess(
            extendMsg,
            `公示期已顺延 ${response.minutes} 分钟，新截止时间：${formatDateTimeOr(response.score_lock_at)}。`,
          );
          await refreshAll();
        } catch (err) {
          reportActionError(runtime, err, extendMsg);
        }
      },
      () => {
        if (!seasonControlsState(data.state).canExtendScoreLock) {
          extendMsg.show("仅公示期（score_public）可顺延。", "error");
          return false;
        }
        return true;
      },
    );
    extendCard.append(
      extendLockInfo,
      extendForm,
      extendHint,
      extendMsg.node,
    );

    const scoreCard = el("section", { class: "card ops-card", id: "ops-score-correct" });
    scoreCard.append(el("h3", { class: "card-title" }, "更正分数（公示期）"));
    const scoreMsg = messageArea();
    const scorePlayerSelect = el("select", { "aria-label": "选择玩家" });
    const scorePlayerMeta = el("p", { class: "meta" });
    const scorePlayerId = el("input", {
      type: "number",
      min: "1",
      step: "1",
      inputmode: "numeric",
      placeholder: "玩家 ID",
    });
    const scoreMmr = el("input", {
      type: "number",
      min: "1",
      max: "20000",
      step: "1",
      inputmode: "numeric",
      placeholder: "更正后的 MMR（例如 5200）",
    });
    const scoreReason = el("input", {
      type: "text",
      maxlength: "500",
      placeholder: "更正原因（必填）",
      autocomplete: "off",
    });
    const scoreEvidence = el("input", {
      type: "text",
      maxlength: "500",
      placeholder: "依据/证据（可选，例如 截图复核）",
      autocomplete: "off",
    });
    const scoreFields = {
      player_id: field("选择玩家", scorePlayerSelect, {
        hint: "列表来自运营台玩家名册；公示尚未发布时也可用。也可选择手动输入玩家 ID。",
      }),
      player_id_manual: field("玩家 ID（手动）", scorePlayerId, { hint: "正整数玩家 ID。" }),
      mmr: field("更正后的 MMR", scoreMmr, { hint: "1–20000 的整数。" }),
      reason: field("更正原因", scoreReason, { hint: "≤500 字，写入审计。" }),
      evidence: field("依据/证据（可选）", scoreEvidence, { hint: "≤500 字，写入审计。" }),
    };
    scoreFields.player_id_manual.hidden = true;
    const scoreSubmit = el("button", { type: "submit", class: "btn btn-primary" }, "提交更正");
    const scoreForm = el(
      "form",
      { class: "ops-form", noValidate: true },
      scoreFields.player_id,
      scorePlayerMeta,
      scoreFields.player_id_manual,
      scoreFields.mmr,
      scoreFields.reason,
      scoreFields.evidence,
      el("div", { class: "form-actions" }, scoreSubmit),
    );
    const scoreHint = el("p", { class: "meta" });
    scorePlayerSelect.addEventListener("change", () => updateScorePlayerMeta());
    scorePlayerId.addEventListener("input", () => updateScorePlayerMeta());
    const scoreControl = createSubmitHandler(
      runtime,
      scoreForm,
      scoreSubmit,
      "提交更正",
      async () => {
        scoreMsg.clear();
        clearFieldErrors(scoreFields);
        const playerIdValue =
          scorePlayerSelect.value === "__manual__"
            ? scorePlayerId.value
            : scorePlayerSelect.value;
        const res = buildScoreCorrectPayload({
          player_id: playerIdValue,
          mmr: scoreMmr.value,
          reason: scoreReason.value,
          evidence: scoreEvidence.value,
        });
        if (!res.ok) {
          const mapped = { ...res.errors };
          if (mapped.player_id) mapped.player_id_manual = mapped.player_id;
          applyFieldErrors(scoreFields, mapped);
          scoreMsg.show("请检查标红的输入项。", "error");
          return;
        }
        try {
          const response = await api.post(OPS_API.scoreCorrect, res.payload);
          scoreMmr.value = "";
          scoreReason.value = "";
          scoreEvidence.value = "";
          reportActionSuccess(
            scoreMsg,
            `已更正 ${response.nickname || `玩家 #${response.player_id}`} 的 MMR：${response.old_mmr ?? "—"} → ${response.new_mmr ?? "—"}（SP ${response.old_sp ?? "—"} → ${response.new_sp ?? "—"}）。`,
          );
          await refreshAll();
        } catch (err) {
          reportActionError(runtime, err, scoreMsg);
        }
      },
      () => {
        if (!seasonControlsState(data.state).canScoreCorrect) {
          scoreMsg.show("仅公示期内可更正分数（公示已结束或尚未开始）。", "error");
          return false;
        }
        return true;
      },
    );
    scoreCard.append(scoreForm, scoreHint, scoreMsg.node);
    const scoreToolsGrid = el("div", { class: "ops-grid-2" }, extendCard, scoreCard);

    // ---- candidates ----
    const candidatesCard = el("section", { class: "card ops-card", id: "ops-candidates" });
    candidatesCard.append(
      el("h3", { class: "card-title" }, "话事人候选管理"),
      el(
        "p",
        { class: "meta" },
        "列出首轮名单内愿意当话事人且未被排除的候选（首轮名单锁定后新报名的不算候选）。移出候选不可撤销，且移出后有效候选不得少于 4 位；投票开启后不可再移出。",
      ),
    );
    const candidatesSummary = el("p", { class: "meta" });
    const candidatesMsg = messageArea();
    const candidatesListHost = el("div");
    candidatesCard.append(candidatesSummary, candidatesMsg.node, candidatesListHost);

    // ---- captains & substitutes ----
    const captainsCard = el("section", { class: "card ops-card", id: "ops-captains" });
    captainsCard.append(
      el("h3", { class: "card-title" }, "话事人 / 候补管理"),
      el(
        "p",
        { class: "meta" },
        "弃权/退出或候补拒绝接任都会记录临阵脱逃 -7（每季一次），并尝试递补下一位候补；候补用尽时赛季提前结束。",
      ),
    );
    const captainsMsg = messageArea();
    const captainsListHost = el("div");
    const substitutesHost = el("div");
    const declinesHost = el("div");
    captainsCard.append(captainsMsg.node, captainsListHost, substitutesHost, declinesHost);

    // ---- misc: open next period / seed titles / end season ----
    const miscCard = el("section", { class: "card ops-card", id: "ops-season-misc" });
    miscCard.append(el("h3", { class: "card-title" }, "下一期、称号字典与提前结束"));
    const nextPeriodMsg = messageArea();
    const nextPeriodBtn = button("开启下一期", { class: "btn-primary" });
    const nextPeriodHint = el("p", { class: "meta" });
    nextPeriodBtn.addEventListener("click", async () => {
      if (nextPeriodBtn.dataset.stageDisabled === "1") return;
      const ok = await showConfirm(runtime, {
        title: "开启下一期",
        message: "将开启下一期（idle 状态），话事人/候补在 idle 期可重新发车。",
        confirmLabel: "开启下一期",
      });
      if (!ok) return;
      await runButtonAction(runtime, nextPeriodBtn, "开启下一期", async () => {
        nextPeriodMsg.clear();
        try {
          const res = await api.post(OPS_API.periodsOpen, {});
          reportActionSuccess(
            nextPeriodMsg,
            `已开启第 ${res.period_no ?? "—"} 期（状态：${periodStatusLabel(res.status || "idle")}）；赛季状态：${seasonStatusLabel(res.season_status)}。`,
          );
          await refreshAll();
        } catch (err) {
          reportActionError(runtime, err, nextPeriodMsg);
        }
      });
    });
    const nextPeriodBlock = el(
      "div",
      { class: "ops-form-block ops-action-block" },
      el("h4", { class: "subhead" }, "开启下一期"),
      nextPeriodHint,
      el("div", { class: "form-actions" }, nextPeriodBtn),
      nextPeriodMsg.node,
    );

    const seedMsg = messageArea();
    const seedBtn = button("写入/复核称号字典", { class: "btn-ghost" });
    const seedHint = el("p", { class: "meta" });
    seedBtn.addEventListener("click", async () => {
      if (seedBtn.dataset.stageDisabled === "1") return;
      await runButtonAction(runtime, seedBtn, "写入/复核称号字典", async () => {
        seedMsg.clear();
        try {
          const res = await api.post(OPS_API.seedTitles, {});
          reportActionSuccess(
            seedMsg,
            `称号字典已写入/复核：共 ${res.total ?? res.count ?? "—"} 条（新增 ${res.inserted ?? 0}，更新 ${res.updated ?? 0}）。`,
          );
          await refreshAll();
        } catch (err) {
          reportActionError(runtime, err, seedMsg);
        }
      });
    });
    const seedBlock = el(
      "div",
      { class: "ops-form-block ops-action-block" },
      el("h4", { class: "subhead" }, "称号字典 seed"),
      seedHint,
      el("div", { class: "form-actions" }, seedBtn),
      seedMsg.node,
    );

    const endMsg = messageArea();
    const endReason = el("input", {
      type: "text",
      maxlength: "500",
      placeholder: "提前结束原因（必填）",
      autocomplete: "off",
    });
    const endFields = {
      reason: field("提前结束原因", endReason, { hint: "≤500 字，写入审计。" }),
    };
    const endSubmit = el("button", { type: "submit", class: "btn btn-danger" }, "提前结束赛季");
    const endForm = el(
      "form",
      { class: "ops-form", noValidate: true },
      endFields.reason,
      el("div", { class: "form-actions" }, endSubmit),
    );
    const endHint = el("p", { class: "meta" });
    const endControl = createSubmitHandler(
      runtime,
      endForm,
      endSubmit,
      "提前结束赛季",
      async () => {
        endMsg.clear();
        clearFieldErrors(endFields);
        const res = buildEndSeasonPayload({ reason: endReason.value });
        if (!res.ok) {
          applyFieldErrors(endFields, res.errors);
          endMsg.show("请检查标红的输入项。", "error");
          return;
        }
        const ok = await showConfirm(runtime, {
          title: "提前结束赛季",
          message: "提前结束不可撤销：赛季变为 ended_early，冻结当前期次，不能开启下一期、结算或继续赛务操作。",
          details: [`原因：${res.payload.reason}`],
          confirmLabel: "确认提前结束",
          danger: true,
        });
        if (!ok) return;
        try {
          const response = await api.post(OPS_API.endSeason, res.payload);
          endReason.value = "";
          reportActionSuccess(
            endMsg,
            `赛季已提前结束（原状态：${seasonStatusLabel(response.previous_status)}）；原因：${response.ended_reason || res.payload.reason}。`,
          );
          await refreshAll();
        } catch (err) {
          reportActionError(runtime, err, endMsg);
        }
      },
      () => {
        const controls = seasonControlsState(data.state);
        if (!controls.hasSeason) {
          endMsg.show("赛季尚未初始化。", "error");
          return false;
        }
        if (!controls.canEndSeason) {
          endMsg.show("当前赛季已结束或已提前结束，不能再次提前结束。", "error");
          return false;
        }
        return true;
      },
    );
    const endBlock = el(
      "div",
      { class: "ops-form-block ops-action-block ops-danger-zone" },
      el("h4", { class: "subhead" }, "提前结束赛季"),
      endHint,
      endForm,
      endMsg.node,
    );
    miscCard.append(nextPeriodBlock, seedBlock, endBlock);

    seasonHost.append(initCard, stageCard, scoreToolsGrid, candidatesCard, captainsCard, miscCard);

    ui.season = {
      initCard,
      initNotice,
      initForm,
      initControl,
      initFields,
      initMsg,
      initName,
      initPeriods,
      initLeague,
      leagueWrap,
      leagueInput,
      leagueForm,
      leagueFields,
      leagueControl,
      leagueCurrent,
      leagueMsg,
      leagueDirty: false,
      stage: {
        close: stageClose,
        lock: stageLock,
        voteOpen: stageVoteOpen,
        voteClose: stageVoteClose,
      },
      extendLockInfo,
      extendForm,
      extendFields,
      extendControl,
      extendHint,
      extendMsg,
      extendMinutes,
      extendReason,
      scoreCard,
      scorePlayerSelect,
      scorePlayerId,
      scorePlayerMeta,
      scoreMmr,
      scoreReason,
      scoreEvidence,
      scoreFields,
      scoreForm,
      scoreControl,
      scoreHint,
      scoreMsg,
      scorePlayersKey: "",
      candidatesSummary,
      candidatesMsg,
      candidatesListHost,
      candidatesKey: "",
      captainsMsg,
      captainsListHost,
      substitutesHost,
      declinesHost,
      captainsKey: "",
      nextPeriodBtn,
      nextPeriodHint,
      nextPeriodMsg,
      seedBtn,
      seedHint,
      seedMsg,
      endForm,
      endFields,
      endControl,
      endHint,
      endMsg,
      endReason,
    };
  }

  function updateScorePlayerMeta() {
    if (!ui.season || !ui.season.scorePlayerSelect) return;
    const select = ui.season.scorePlayerSelect;
    const value = select.value;
    const rawId =
      value === "__manual__" ? ui.season.scorePlayerId.value : value;
    const id = parsePositiveInt(rawId);
    const player = id
      ? (data.state.players || []).find((p) => Number(p.player_id) === id) || null
      : null;
    ui.season.scorePlayerMeta.textContent = player
      ? `当前玩家：${playerLabel(player)}，当前 SP：${spFromMmr(player.mmr) ?? "—"}。`
      : "请选择玩家（或手动填写玩家 ID）。";
    ui.season.scoreFields.player_id_manual.hidden = value !== "__manual__";
  }

  function syncScoreCorrect() {
    if (!ui.season) return;
    const s = data.state || {};
    const controls = seasonControlsState(s);
    const players = Array.isArray(s.players) ? s.players : [];
    const playersKey = JSON.stringify(
      players.map((p) => [p.player_id, p.nickname, p.mmr]),
    );
    const select = ui.season.scorePlayerSelect;
    if (playersKey !== ui.season.scorePlayersKey) {
      ui.season.scorePlayersKey = playersKey;
      const options = [
        { value: "", label: "— 请选择玩家 —" },
        ...players.map((p) => ({ value: p.player_id, label: playerLabel(p) })),
        { value: "__manual__", label: "其他：手动输入玩家 ID" },
      ];
      fillSelect(select, options, select.value);
    }
    updateScorePlayerMeta();
    ui.season.scoreControl.setEnabled(controls.canScoreCorrect);
    ui.season.scoreHint.textContent = controls.canScoreCorrect
      ? "仅公示期内可更正分数；更正后立即更新公示 MMR。"
      : `仅公示期内可更正分数（当前：${seasonStatusLabel(s.status)}）。`;
  }

  function prefillScoreCorrect(player) {
    if (!ui.season || !player) return;
    const select = ui.season.scorePlayerSelect;
    const id = Number(player.player_id);
    const hasOption = Array.from(select.options).some((opt) => opt.value === String(id));
    if (hasOption) {
      select.value = String(id);
    } else {
      select.value = "__manual__";
      ui.season.scorePlayerId.value = String(id);
    }
    updateScorePlayerMeta();
    const controls = seasonControlsState(data.state);
    ui.season.scoreMsg.show(
      controls.canScoreCorrect
        ? `已选择玩家：${playerLabel(player)}。请填写更正后的 MMR、原因与依据。`
        : `已选择玩家：${playerLabel(player)}；当前阶段（${seasonStatusLabel(data.state.status)}）不可更正分数，仅公示期可提交。`,
      controls.canScoreCorrect ? "info" : "warning",
    );
    const target = document.getElementById("ops-score-correct");
    if (target && typeof target.scrollIntoView === "function") {
      target.scrollIntoView({ behavior: "smooth", block: "start" });
    }
    if (typeof ui.season.scoreMmr.focus === "function") {
      ui.season.scoreMmr.focus({ preventScroll: true });
    }
  }

  function renderCandidatesIfChanged() {
    if (!ui.season) return;
    const s = data.state || {};
    const controls = seasonControlsState(s);
    const candidates = candidatePlayers(s);
    const excluded = excludedCandidates(s);
    const key = JSON.stringify({
      candidates: candidates.map((p) => [p.player_id, p.nickname, p.mmr]),
      excluded: excluded.map((p) => [p.player_id, p.nickname]),
      can: controls.canExcludeCandidates,
    });
    if (key === ui.season.candidatesKey) return;
    ui.season.candidatesKey = key;
    ui.season.candidatesSummary.textContent = `有效候选 ${candidates.length} 位（门槛至少 4 位） · 已排除 ${excluded.length} 位${
      controls.canExcludeCandidates ? "" : " · 当前阶段不可再移出候选"
    }`;
    const nodes = [];
    if (!candidates.length) {
      nodes.push(el("p", { class: "muted" }, "暂无愿意当话事人的有效候选。"));
    }
    for (const player of candidates) {
      const keyName = `candidate:${player.player_id}`;
      const reasonInput = rememberedInput(keyName, {
        placeholder: "移出原因（必填）",
        maxlength: "500",
      });
      const rowMsg = el("div", { class: "ops-row-msg", role: "alert" });
      const btn = button("移出候选", { class: "btn-danger btn-small" });
      const statusHint = controls.canExcludeCandidates
        ? "移出后不可撤销；有效候选需保持 ≥4 位。"
        : "当前阶段不可移出候选（仅投票开启前可移出）。";
      setStageEnabled(btn, controls.canExcludeCandidates);
      btn.addEventListener("click", async () => {
        if (btn.dataset.stageDisabled === "1") return;
        rowMsg.textContent = "";
        const res = buildExcludeCandidatePayload({ reason: reasonInput.value });
        if (!res.ok) {
          rowMsg.textContent = res.error;
          return;
        }
        const ok = await showConfirm(runtime, {
          title: "移出话事人候选",
          message: `确认将 ${playerName(player)}（#${player.player_id}）移出话事人候选？`,
          details: [`原因：${res.payload.reason}`, "移出候选不可撤销。"],
          confirmLabel: "移出候选",
          danger: true,
        });
        if (!ok) return;
        await runButtonAction(runtime, btn, "移出候选", async () => {
          try {
            const response = await api.post(
              OPS_API.excludeCandidate(player.player_id),
              res.payload,
            );
            ui.inputMemory.delete(keyName);
            const text = `已移出候选：${playerName(player)}（剩余有效候选 ${response.candidate_count ?? "—"} 位）。`;
            reportActionSuccess(ui.season.candidatesMsg, text);
            await refreshAll();
          } catch (err) {
            rowMsg.textContent = errorMessage(err);
            if (isOpsAuthError(err)) runtime.expireSession();
            else showToast(errorMessage(err), "error");
          }
        });
      });
      nodes.push(
        el(
          "div",
          { class: "ops-row-card" },
          el(
            "div",
            { class: "ops-row-head" },
            el("strong", null, playerName(player)),
            el("span", { class: "badge" }, `#${player.player_id}`),
            el("span", { class: "badge badge-strong" }, "候选"),
            el("span", { class: "meta" }, `MMR ${formatMmr(player.mmr)} · SP ${spFromMmr(player.mmr) ?? "—"}`),
          ),
          el("div", { class: "ops-reason-row" }, reasonInput, btn),
          el("p", { class: "ops-row-hint meta" }, statusHint),
          rowMsg,
        ),
      );
    }
    if (excluded.length) {
      nodes.push(
        el(
          "details",
          { class: "ops-details" },
          el("summary", null, `已排除候选（${excluded.length}）`),
          el(
            "p",
            { class: "meta" },
            excluded
              .map((p) => `${playerName(p)}（#${p.player_id}）`)
              .join("、"),
          ),
        ),
      );
    }
    ui.season.candidatesListHost.replaceChildren(...nodes);
  }

  function renderCaptainsIfChanged() {
    if (!ui.season) return;
    const s = data.state || {};
    const controls = seasonControlsState(s);
    const captains = sortedCaptains(s.captains || []);
    const active = captains.filter((c) => c.status === "active");
    const withdrawn = captains.filter((c) => c.status !== "active");
    const subs = buildSubstituteRows(s, data.vote);
    const declines = Array.isArray(s.captain_declines) ? s.captain_declines : [];
    const key = JSON.stringify({
      captains: captains.map((c) => [
        c.player_id,
        c.nickname,
        c.seed_no,
        c.elected_via,
        c.status,
        c.withdrawn_at,
      ]),
      subs: subs.map((r) => [r.player_id, r.rank, r.status, r.decline_reason]),
      declines: declines.map((d) => [d.player_id, d.nickname, d.reason, d.created_at]),
      canW: controls.canWithdrawCaptain,
      canD: controls.canDeclineCaptain,
      voteError: data.voteError,
    });
    if (key === ui.season.captainsKey) return;
    ui.season.captainsKey = key;

    // Active captains
    const activeNodes = [
      el("h4", { class: "subhead" }, `在任话事人（${active.length}/4）`),
    ];
    if (!active.length) {
      activeNodes.push(el("p", { class: "muted" }, "暂无在任话事人。"));
    }
    for (const captain of active) {
      const reasonKey = `withdraw:${captain.player_id}`;
      const reasonInput = rememberedInput(reasonKey, {
        placeholder: "弃权/退出原因（必填）",
        maxlength: "500",
      });
      const rowMsg = el("div", { class: "ops-row-msg", role: "alert" });
      const btn = button("弃权/退出", { class: "btn-danger btn-small" });
      setStageEnabled(btn, controls.canWithdrawCaptain);
      btn.addEventListener("click", async () => {
        if (btn.dataset.stageDisabled === "1") return;
        rowMsg.textContent = "";
        const res = buildWithdrawCaptainPayload({ reason: reasonInput.value });
        if (!res.ok) {
          rowMsg.textContent = res.error;
          return;
        }
        const ok = await showConfirm(runtime, {
          title: "登记话事人弃权/退出",
          message: `确认登记 ${captain.nickname || `玩家 #${captain.player_id}`}（${captain.seed_no} 号种子）弃权/退出？`,
          details: [
            `原因：${res.payload.reason}`,
            "将记录临阵脱逃 -7（每季一次），并由下一位候补递补、重排 4 位种子。",
            "若候补已用尽，赛季将提前结束。",
          ],
          confirmLabel: "确认弃权/退出",
          danger: true,
        });
        if (!ok) return;
        await runButtonAction(runtime, btn, "弃权/退出", async () => {
          try {
            const response = await api.post(
              OPS_API.withdrawCaptain(captain.player_id),
              res.payload,
            );
            ui.inputMemory.delete(reasonKey);
            reportActionSuccess(ui.season.captainsMsg, withdrawCaptainMessage(response));
            await refreshAll();
          } catch (err) {
            rowMsg.textContent = errorMessage(err);
            if (isOpsAuthError(err)) runtime.expireSession();
            else showToast(errorMessage(err), "error");
          }
        });
      });
      activeNodes.push(
        el(
          "div",
          { class: "ops-row-card" },
          el(
            "div",
            { class: "ops-row-head" },
            el("span", { class: "rank-badge" }, `#${captain.seed_no}`),
            el("strong", null, captain.nickname || `玩家 #${captain.player_id}`),
            el("span", { class: "badge" }, `#${captain.player_id}`),
            el("span", { class: "badge badge-strong" }, electedViaText(captain.elected_via)),
            captain.elected_at
              ? el("span", { class: "meta" }, `当选：${formatDateTimeOr(captain.elected_at)}`)
              : null,
          ),
          el("div", { class: "ops-reason-row" }, reasonInput, btn),
          el(
            "p",
            { class: "ops-row-hint meta" },
            controls.canWithdrawCaptain
              ? "弃权/退出记临阵脱逃 -7，并尝试递补下一位候补。"
              : "当前阶段不可登记弃权/退出（仅话事人已产生或赛季进行中）。",
          ),
          rowMsg,
        ),
      );
    }
    ui.season.captainsListHost.replaceChildren(...activeNodes);

    // Substitutes (ranking 5/6 + active substitute + declined)
    const subNodes = [el("h4", { class: "subhead" }, `候补话事人（${subs.length}）`)];
    if (data.voteError) {
      subNodes.push(
        el("p", { class: "meta" }, `候补排名数据获取失败：${data.voteError}（可刷新重试）。`),
      );
    }
    if (!subs.length) {
      subNodes.push(
        el(
          "p",
          { class: "muted" },
          "暂无候补话事人（有效候选不足 6 位，或投票尚未完成）。",
        ),
      );
    }
    for (const sub of subs) {
      const declined = sub.status === "declined";
      const activeSub = sub.status === "active";
      const retired = sub.status === "withdrawn" || sub.retired === true;
      const unavailable = sub.status === "unavailable" || sub.unavailable === true;
      const canDecline = sub.canDecline !== false && !declined && !retired && !unavailable;
      const reasonKey = `decline:${sub.player_id}`;
      const reasonInput = rememberedInput(reasonKey, {
        placeholder: "拒绝接任原因（必填）",
        maxlength: "500",
      });
      const rowMsg = el("div", { class: "ops-row-msg", role: "alert" });
      const btn = button("拒绝接任", { class: "btn-danger btn-small" });
      setStageEnabled(btn, controls.canDeclineCaptain && canDecline);
      btn.addEventListener("click", async () => {
        if (btn.dataset.stageDisabled === "1" || !canDecline) return;
        rowMsg.textContent = "";
        const res = buildDeclineCaptainPayload({ reason: reasonInput.value });
        if (!res.ok) {
          rowMsg.textContent = res.error;
          return;
        }
        const ok = await showConfirm(runtime, {
          title: "登记候补拒绝接任",
          message: `确认登记 ${sub.nickname || `玩家 #${sub.player_id}`} 拒绝接任？`,
          details: [
            `原因：${res.payload.reason}`,
            "将记录临阵脱逃 -7（每季一次），并递补下一位候补；若在任候补拒绝，会移除其席位。",
            "若候补已用尽，赛季将提前结束。",
          ],
          confirmLabel: "确认拒绝接任",
          danger: true,
        });
        if (!ok) return;
        await runButtonAction(runtime, btn, "拒绝接任", async () => {
          try {
            const response = await api.post(
              OPS_API.declineCaptain(sub.player_id),
              res.payload,
            );
            ui.inputMemory.delete(reasonKey);
            reportActionSuccess(ui.season.captainsMsg, declineCaptainMessage(response));
            await refreshAll();
          } catch (err) {
            rowMsg.textContent = errorMessage(err);
            if (isOpsAuthError(err)) runtime.expireSession();
            else showToast(errorMessage(err), "error");
          }
        });
      });
      const badges = [];
      if (sub.rank !== null && sub.rank !== undefined) {
        badges.push(el("span", { class: "badge" }, `第 ${sub.rank} 名`));
      }
      badges.push(el("span", { class: "badge" }, `#${sub.player_id}`));
      if (declined) badges.push(el("span", { class: "badge badge-warn" }, "已拒绝接任"));
      else if (retired) badges.push(el("span", { class: "badge badge-muted" }, "已退出"));
      else if (unavailable) badges.push(el("span", { class: "badge badge-muted" }, "不可操作"));
      else if (activeSub) badges.push(el("span", { class: "badge badge-mine" }, "已递补在任"));
      else badges.push(el("span", { class: "badge badge-strong" }, "候补中"));
      subNodes.push(
        el(
          "div",
          { class: "ops-row-card" },
          el(
            "div",
            { class: "ops-row-head" },
            el("strong", null, sub.nickname || `玩家 #${sub.player_id}`),
            ...badges,
          ),
          declined
            ? el(
                "p",
                { class: "meta" },
                `已拒绝接任${sub.decline_reason ? `：${sub.decline_reason}` : ""}`,
              )
            : !canDecline
              ? el(
                  "p",
                  { class: "meta" },
                  retired
                    ? "该候补已退出/弃权，不能再登记拒绝接任。"
                    : "该候补当前不可操作（已退出、已匿名化或非有效报名者）。",
                )
              : el(
                  "div",
                  { class: "ops-reason-row" },
                  reasonInput,
                  btn,
                ),
          declined || !canDecline
            ? null
            : el(
                "p",
                { class: "ops-row-hint meta" },
                controls.canDeclineCaptain
                  ? activeSub
                    ? "该候补已递补在任；拒绝接任会移除其席位并递补下一位（记 -7）。"
                    : "拒绝接任记临阵脱逃 -7，并递补下一位候补。"
                  : "当前阶段不可登记候补拒绝接任（仅话事人已产生或赛季进行中）。",
              ),
          rowMsg,
        ),
      );
    }
    ui.season.substitutesHost.replaceChildren(...subNodes);

    // Withdrawn captains + declines
    const extraNodes = [];
    if (withdrawn.length) {
      extraNodes.push(
        el(
          "details",
          { class: "ops-details" },
          el("summary", null, `已退出/弃权话事人（${withdrawn.length}）`),
          el(
            "ul",
            { class: "ops-plain-list" },
            withdrawn.map((c) =>
              el(
                "li",
                null,
                `${c.seed_no ? `原 ${c.seed_no} 号种子 ` : ""}${c.nickname || `玩家 #${c.player_id}`}（#${c.player_id}，${electedViaText(c.elected_via)}${c.withdrawn_at ? `，退出时间：${formatDateTimeOr(c.withdrawn_at)}` : ""}）`,
              ),
            ),
          ),
        ),
      );
    }
    if (declines.length) {
      extraNodes.push(
        el(
          "details",
          { class: "ops-details", open: true },
          el("summary", null, `已拒绝接任名单（${declines.length}）`),
          el(
            "ul",
            { class: "ops-plain-list" },
            declines.map((d) =>
              el(
                "li",
                null,
                `${d.nickname || `玩家 #${d.player_id}`}（#${d.player_id}）${d.reason ? `：${d.reason}` : ""}${d.created_at ? `（${formatDateTimeOr(d.created_at)}）` : ""}`,
              ),
            ),
          ),
        ),
      );
    }
    ui.season.declinesHost.replaceChildren(...extraNodes);
  }

  function withdrawCaptainMessage(response) {
    return withdrawCaptainResultMessage(response);
  }
  function declineCaptainMessage(response) {
    return declineCaptainResultMessage(response);
  }

  function syncSeason() {
    if (!ui.season) return;
    const s = data.state || {};
    const counts = s.counts || {};
    const controls = seasonControlsState(s);
    const season = s.season || null;
    const thresholds = s.thresholds || {};

    ui.season.initNotice.textContent = controls.hasSeason
      ? `赛季已初始化（#${season.id}，${seasonStatusLabel(s.status)}），不能重复初始化。`
      : "尚无赛季：填写赛季名称与总期数后初始化。";
    ui.season.initNotice.className = "notice notice-info";
    ui.season.initForm.hidden = !controls.canInit;
    ui.season.initControl.setEnabled(controls.canInit);

    ui.season.leagueWrap.hidden = !controls.canUpdateLeague;
    ui.season.leagueControl.setEnabled(controls.canUpdateLeague);
    if (!ui.season.leagueDirty) {
      ui.season.leagueInput.value = (season && season.league_url) || "";
    }
    ui.season.leagueCurrent.textContent =
      season && season.league_url
        ? `当前链接：${season.league_url}`
        : "当前未设置联赛链接。";

    const totalSignup =
      s.season_signup_count !== undefined
        ? s.season_signup_count
        : s.signup_count !== undefined
          ? s.signup_count
          : counts.registered_players ?? 0;
    const thresholdText = `首轮有效报名 ${s.registered_count ?? 0}/${thresholds.min_registered_players ?? 20}（赛季总报名 ${totalSignup}；还差 ${thresholds.need_players ?? 0}），候选 ${s.candidate_count ?? 0}/${thresholds.min_candidates ?? 4}（还差 ${thresholds.need_candidates ?? 0}）`;
    const st = ui.season.stage;
    const relocking = controls.relockStage;

    const closeLabel = relocking
      ? "重新锁定首轮名单并重新公示 24 小时"
      : "锁定首轮名单并进入分数公示";
    st.close.btn.textContent = closeLabel;
    st.close.btn.dataset.idleLabel = closeLabel;
    setStageEnabled(st.close.btn, relocking ? controls.canRelockInitialRoster : controls.canCloseRegistration);
    if (relocking) {
      const relock = s.relock || {};
      st.close.hint.textContent = controls.canRelockInitialRoster
        ? `按当前有效报名者 ${relock.registered_count ?? totalSignup} 人、愿意当话事人 ${relock.candidate_count ?? 0} 人重新生成首轮名单并重新公示 24 小时；保留报名、原始关系与历史审核审计，投票开启后不可重锁。`
        : controls.closeRegistrationHint;
    } else {
      st.close.hint.textContent =
        s.status === "signup"
          ? `${controls.closeRegistrationBlocked ? "门槛未满足：" : "门槛已满足："}${thresholdText}。`
          : `仅报名期可用（当前：${seasonStatusLabel(s.status)}）；${thresholdText}。`;
    }

    setStageEnabled(st.lock.btn, controls.canLockScore);
    st.lock.hint.textContent = controls.canLockScore
      ? "立即结束分数公示并锁定分数；此后不能更正分数或复核异议/举报。"
      : `仅公示期内可用（当前：${seasonStatusLabel(s.status)}）。`;

    setStageEnabled(st.voteOpen.btn, controls.canOpenVote);
    st.voteOpen.hint.textContent = controls.canOpenVote
      ? "按首轮有效名单开启第 1 轮投票；开启后不能移出候选或重新锁定首轮名单。"
      : s.status === "score_locked"
        ? `首轮门槛未满足：${thresholdText}。可补齐报名/候选后重新锁定首轮名单并重新公示 24 小时。`
        : `仅分数锁定后可用（当前：${seasonStatusLabel(s.status)}）。`;

    setStageEnabled(st.voteClose.btn, controls.canCloseVote);
    st.voteClose.hint.textContent = controls.canCloseVote
      ? "关闭投票，按票数、恩怨/羁绊、抽签选出 4 位话事人，并产生投票排名第 5、6 名的候补。"
      : `仅投票进行中可用（当前：${seasonStatusLabel(s.status)}）。`;

    const lockAt =
      season && season.score_lock_at
        ? formatDateTimeOr(season.score_lock_at)
        : "—";
    ui.season.extendLockInfo.textContent = `当前公示截止：${lockAt}。`;
    ui.season.extendControl.setEnabled(controls.canExtendScoreLock);
    ui.season.extendHint.textContent = controls.canExtendScoreLock
      ? "在原截止时间上增加分钟数（1–10080）。"
      : `仅公示期内可顺延（当前：${seasonStatusLabel(s.status)}）。`;

    syncScoreCorrect();

    // misc buttons
    const period = s.current_period || null;
    const total = season && season.periods_total !== null && season.periods_total !== undefined
      ? Number(season.periods_total)
      : null;
    const nextNo = period ? Number(period.period_no) + 1 : 1;
    setStageEnabled(ui.season.nextPeriodBtn, controls.canOpenNextPeriod);
    if (!controls.hasSeason) {
      ui.season.nextPeriodHint.textContent = "赛季尚未初始化。";
    } else if (!["captains_set", "ongoing"].includes(s.status)) {
      ui.season.nextPeriodHint.textContent = `需话事人已产生（captains_set）或赛季进行中（ongoing），当前：${seasonStatusLabel(s.status)}。`;
    } else if (controls.hasUnsettledPeriod) {
      ui.season.nextPeriodHint.textContent = `第 ${period.period_no} 期尚未结算（当前：${periodStatusLabel(period.status)}），结算后才能开启下一期。`;
    } else if (total !== null && period && Number(period.period_no) >= total) {
      ui.season.nextPeriodHint.textContent = `已开满全部 ${total} 期，不能开启下一期。`;
    } else {
      ui.season.nextPeriodHint.textContent =
        s.status === "captains_set" && !period
          ? `将开启第 ${nextNo} 期（idle），赛季状态变为进行中（ongoing）。`
          : `将开启第 ${nextNo} 期（idle）${total !== null ? ` / 共 ${total} 期` : ""}。`;
    }

    setStageEnabled(ui.season.seedBtn, controls.canSeedTitles);
    ui.season.seedHint.textContent = controls.canSeedTitles
      ? `当前称号定义 ${s.counts && s.counts.title_defs !== undefined ? s.counts.title_defs : 0} 条；仅首期建立前可写入/复核（幂等 upsert 22 条）。`
      : `已建期或赛季已开赛/结束，不能再更新称号字典（当前：${seasonStatusLabel(s.status)}）。`;

    if (!controls.hasSeason) {
      ui.season.endHint.textContent = "赛季尚未初始化。";
    } else if (s.status === "ended_early") {
      ui.season.endHint.textContent = `赛季已提前结束${season.ended_reason ? `：${season.ended_reason}` : ""}。`;
    } else if (s.status === "finished") {
      ui.season.endHint.textContent = "赛季已正常结束。";
    } else {
      ui.season.endHint.textContent =
        "不可撤销：将赛季置为 ended_early 并冻结当前期次；尚未结算的期次之后不能结算。";
    }
    ui.season.endControl.setEnabled(controls.canEndSeason);

    renderCandidatesIfChanged();
    renderCaptainsIfChanged();
  }

  // =========================================================================
  // Players section
  // =========================================================================
  function buildPlayersSection() {
    playersHost.replaceChildren(
      sectionHeading(
        "玩家名册",
        "来自运营台 state.players（状态为 registered/active 且未匿名化），含仅运营可见的 Steam 好友代码，请勿截图外传。",
      ),
    );
    const cardNode = el("section", { class: "card ops-card" });
    cardNode.append(
      notice("隐私提示：本区含仅运营可见的敏感资料（Steam 好友代码等），请勿截图或外传。", "warning"),
    );
    const searchInput = el("input", {
      type: "search",
      placeholder: "搜索昵称或玩家 ID",
      "aria-label": "搜索玩家",
      autocomplete: "off",
    });
    const countLabel = el("span", { class: "meta" });
    const rosterMsg = messageArea();
    const rosterHost = el("div", { class: "ops-roster" });
    cardNode.append(
      el("div", { class: "ops-filter-bar" }, searchInput, countLabel),
      rosterMsg.node,
      rosterHost,
    );

    const actionCard = el("section", { class: "card ops-card ops-player-action-card" });
    actionCard.hidden = true;
    const actionTitle = el("h3", { class: "card-title" }, "玩家操作");
    const actionClose = button("取消选择", { class: "btn-ghost btn-small" });
    const actionHeader = el(
      "div",
      { class: "ops-row-head ops-player-action-head" },
      actionTitle,
      actionClose,
    );

    const resetMsg = messageArea();
    const pw = passwordControl({
      name: "new_password",
      placeholder: "6–32 位新密码",
      autocomplete: "new-password",
      label: "新密码",
    });
    const resetField = field("新密码", pw.node, {
      hint: "6–32 位，不能全为空白；重置后该玩家所有登录会话将被撤销。",
    });
    const resetSubmit = el("button", { type: "submit", class: "btn-primary" }, "确认重置密码");
    const resetForm = el(
      "form",
      { class: "ops-form", noValidate: true },
      el("h4", { class: "subhead" }, "重置密码"),
      resetField,
      el("div", { class: "form-actions" }, resetSubmit),
      resetMsg.node,
    );
    const resetControl = createSubmitHandler(
      runtime,
      resetForm,
      resetSubmit,
      "确认重置密码",
      async () => {
        const player = ui.players ? ui.players.target : null;
        if (!player) return;
        resetMsg.clear();
        clearFieldError(resetField);
        const res = buildResetPasswordPayload({ new_password: pw.input.value });
        if (!res.ok) {
          setFieldError(resetField, res.errors.new_password);
          resetMsg.show(res.error, "error");
          return;
        }
        const ok = await showConfirm(runtime, {
          title: "重置玩家密码",
          message: `确认重置 ${playerName(player)}（#${player.player_id}）的登录密码？`,
          details: [
            "将撤销该玩家全部现有登录会话（强制重新登录）。",
            "请通过可靠渠道把新密码告知玩家；运营台不会显示旧密码。",
          ],
          confirmLabel: "确认重置密码",
        });
        if (!ok) return;
        try {
          const response = await api.post(
            OPS_API.resetPassword(player.player_id),
            res.payload,
          );
          pw.input.value = "";
          reportActionSuccess(
            resetMsg,
            `已重置 ${playerName(player)} 的登录密码，并撤销 ${response.sessions_revoked ?? 0} 个登录会话。`,
          );
          await refreshAll();
        } catch (err) {
          reportActionError(runtime, err, resetMsg);
        }
      },
      () => {
        if (!ui.players || !ui.players.target) {
          resetMsg.show("请先在名册中选择玩家。", "error");
          return false;
        }
        return true;
      },
    );

    const deleteMsg = messageArea();
    const deleteMode = el("select", { "aria-label": "删除模式" });
    fillSelect(deleteMode, OPS_DELETE_MODE_OPTIONS, "delete");
    const deleteReason = el("input", {
      type: "text",
      maxlength: "500",
      placeholder: "删除/匿名化原因（必填）",
      autocomplete: "off",
    });
    const deleteFields = {
      mode: field("处理方式", deleteMode, {
        hint: "delete 仅在报名期且无关联数据时物理删除；否则自动转匿名化。anonymize 保留记录并清除资料。",
      }),
      reason: field("原因", deleteReason, { hint: "≤500 字，写入审计。" }),
    };
    const deleteSubmit = el("button", { type: "submit", class: "btn-danger" }, "执行删除/匿名化");
    const deleteForm = el(
      "form",
      { class: "ops-form ops-danger-zone", noValidate: true },
      el("h4", { class: "subhead" }, "删除 / 匿名化"),
      deleteFields.mode,
      deleteFields.reason,
      el("div", { class: "form-actions" }, deleteSubmit),
      deleteMsg.node,
    );
    const deleteControl = createSubmitHandler(
      runtime,
      deleteForm,
      deleteSubmit,
      "执行删除/匿名化",
      async () => {
        const player = ui.players ? ui.players.target : null;
        if (!player) return;
        deleteMsg.clear();
        clearFieldErrors(deleteFields);
        const res = buildDeletePlayerPayload({
          mode: deleteMode.value,
          reason: deleteReason.value,
        });
        if (!res.ok) {
          applyFieldErrors(deleteFields, res.errors);
          deleteMsg.show("请检查标红的输入项。", "error");
          return;
        }
        const isDelete = res.payload.mode === "delete";
        const ok = await showConfirm(runtime, {
          title: isDelete ? "删除玩家" : "匿名化玩家",
          message: isDelete
            ? `确认删除 ${playerName(player)}（#${player.player_id}）？`
            : `确认匿名化 ${playerName(player)}（#${player.player_id}）？`,
          details: isDelete
            ? [
                `原因：${res.payload.reason}`,
                "仅报名期且无任何关联数据时物理删除；否则服务端自动转为匿名化。",
                "删除/匿名化不可恢复。",
              ]
            : [
                `原因：${res.payload.reason}`,
                `昵称将改为「已删除-${player.player_id}」，清空 Steam 好友代码 / 自我介绍 / 密码并撤销登录。`,
                "匿名化不可恢复。",
              ],
          confirmLabel: isDelete ? "确认删除" : "确认匿名化",
          danger: true,
        });
        if (!ok) return;
        try {
          const response = await api.post(OPS_API.playerDelete(player.player_id), res.payload);
          deleteReason.value = "";
          const text = deletePlayerResultMessage(response);
          reportActionSuccess(rosterMsg, text);
          if (ui.players) ui.players.selectedId = null;
          if (ui.players) ui.players.target = null;
          actionCard.hidden = true;
          await refreshAll();
        } catch (err) {
          reportActionError(runtime, err, deleteMsg);
        }
      },
      () => {
        if (!ui.players || !ui.players.target) {
          deleteMsg.show("请先在名册中选择玩家。", "error");
          return false;
        }
        return true;
      },
    );

    actionCard.append(
      actionHeader,
      el("p", { class: "meta" }, "选择下方玩家的「重置密码」或「删除/匿名化」后在此填写表单；切换玩家会清空未提交的输入。"),
      resetForm,
      el("div", { class: "ops-divider" }),
      deleteForm,
    );

    playersHost.append(cardNode, actionCard);
    ui.players = {
      searchInput,
      countLabel,
      rosterMsg,
      rosterHost,
      actionCard,
      actionTitle,
      actionClose,
      resetForm,
      resetField,
      pw,
      resetControl,
      resetMsg,
      deleteForm,
      deleteFields,
      deleteMode,
      deleteReason,
      deleteControl,
      deleteMsg,
      selectedId: null,
      target: null,
      key: "",
      search: "",
    };

    searchInput.addEventListener("input", () => {
      if (!ui.players) return;
      ui.players.search = searchInput.value;
      renderPlayersList();
    });
    actionClose.addEventListener("click", () => {
      clearPlayerTarget();
      if (typeof actionCard.scrollIntoView === "function") {
        actionCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
    });
  }

  function clearPlayerTarget() {
    if (!ui.players) return;
    ui.players.selectedId = null;
    ui.players.target = null;
    ui.players.actionCard.hidden = true;
    ui.players.pw.input.value = "";
    ui.players.deleteReason.value = "";
    ui.players.resetMsg.clear();
    ui.players.deleteMsg.clear();
    clearFieldError(ui.players.resetField);
    clearFieldErrors(ui.players.deleteFields);
    renderPlayersList();
  }

  function selectPlayerTarget(player, mode) {
    if (!ui.players) return;
    const changed = ui.players.selectedId !== player.player_id;
    ui.players.selectedId = player.player_id;
    ui.players.target = player;
    ui.players.actionTitle.textContent = `玩家操作：#${player.player_id} ${playerName(player)}`;
    ui.players.actionCard.hidden = false;
    if (changed) {
      ui.players.pw.input.value = "";
      ui.players.deleteReason.value = "";
      ui.players.resetMsg.clear();
      ui.players.deleteMsg.clear();
      clearFieldError(ui.players.resetField);
      clearFieldErrors(ui.players.deleteFields);
    }
    renderPlayersList();
    if (typeof ui.players.actionCard.scrollIntoView === "function") {
      ui.players.actionCard.scrollIntoView({ behavior: "smooth", block: "start" });
    }
    if (mode === "delete") {
      if (typeof ui.players.deleteReason.focus === "function") {
        ui.players.deleteReason.focus({ preventScroll: true });
      }
    } else if (mode === "reset") {
      if (typeof ui.players.pw.input.focus === "function") {
        ui.players.pw.input.focus({ preventScroll: true });
      }
    }
  }

  function renderPlayersList() {
    if (!ui.players) return;
    const s = data.state || {};
    const all = Array.isArray(s.players) ? s.players : [];
    const query = ui.players.search || "";
    const shown = filterPlayers(all, query);
    ui.players.countLabel.textContent = query
      ? `显示 ${shown.length} / 共 ${all.length} 人`
      : `共 ${all.length} 人`;
    const key = JSON.stringify({
      query,
      selected: ui.players.selectedId,
      players: shown.map((p) => [
        p.player_id,
        p.nickname,
        p.mmr,
        p.positions,
        p.intro,
        p.steam_friend_code,
        p.willing_captain,
        p.status,
        p.needs_review,
        p.excluded,
        p.declined,
        p.candidate,
        p.in_initial_roster,
      ]),
    });
    if (key === ui.players.key) return;
    ui.players.key = key;
    const nodes = [];
    if (!all.length) {
      nodes.push(el("p", { class: "muted" }, "暂无有效报名玩家。"));
    } else if (!shown.length) {
      nodes.push(el("p", { class: "muted" }, "没有匹配的玩家，请调整搜索条件。"));
    }
    for (const player of shown) {
      const selected = ui.players.selectedId === player.player_id;
      const steam =
        player.steam_friend_code !== null &&
        player.steam_friend_code !== undefined &&
        String(player.steam_friend_code) !== ""
          ? el("span", { class: "mono" }, String(player.steam_friend_code))
          : el("span", { class: "muted" }, "未填写");
      const resetBtn = button("重置密码", { class: "btn-ghost btn-small" });
      const deleteBtn = button("删除/匿名化", { class: "btn-danger btn-small" });
      const correctBtn = button("更正分数", { class: "btn-ghost btn-small" });
      resetBtn.addEventListener("click", () => selectPlayerTarget(player, "reset"));
      deleteBtn.addEventListener("click", () => selectPlayerTarget(player, "delete"));
      correctBtn.addEventListener("click", () => prefillScoreCorrect(player));
      const intro = player.intro
        ? el("p", { class: "ops-player-intro" }, player.intro)
        : null;
      nodes.push(
        el(
          "article",
          {
            class: `ops-player-card${selected ? " is-selected" : ""}`,
            dataset: { playerId: String(player.player_id) },
          },
          el(
            "div",
            { class: "ops-row-head" },
            el("strong", { class: "ops-player-name" }, playerName(player)),
            el("span", { class: "badge badge-strong" }, `#${player.player_id}`),
            el("span", { class: "badge badge-muted" }, `状态：${playerStatusLabel(player.status)}`),
          ),
          el(
            "p",
            { class: "meta" },
            `MMR ${formatMmr(player.mmr)}（SP ${spFromMmr(player.mmr) ?? "—"}） · 位置：${formatPositions(player.positions)} · 报名时间：${formatDateTimeOr(player.created_at)}`,
          ),
          el(
            "div",
            { class: "ops-flags" },
            el(
              "span",
              { class: `badge ${player.willing_captain ? "badge-strong" : "badge-muted"}` },
              player.willing_captain ? "愿意当话事人" : "只当宝可梦",
            ),
            player.in_initial_roster === false
              ? el("span", { class: "badge badge-warn" }, "首轮锁定后报名")
              : null,
            el(
              "span",
              { class: `badge ${player.candidate ? "badge-elected" : "badge-muted"}` },
              player.candidate ? "有效候选" : "非候选",
            ),
            el(
              "span",
              { class: `badge ${player.excluded ? "badge-warn" : "badge-muted"}` },
              player.excluded ? "已排除候选" : "未排除",
            ),
            el(
              "span",
              { class: `badge ${player.declined ? "badge-warn" : "badge-muted"}` },
              player.declined ? "已拒绝递补" : "未拒绝递补",
            ),
            el(
              "span",
              { class: `badge ${player.needs_review ? "badge-warn" : "badge-muted"}` },
              player.needs_review ? "需人工复核" : "无需人工复核",
            ),
          ),
          el("p", { class: "meta ops-private-line" }, "Steam 好友代码（仅运营可见）：", steam),
          intro,
          el("div", { class: "ops-row-actions" }, resetBtn, deleteBtn, correctBtn),
        ),
      );
    }
    ui.players.rosterHost.replaceChildren(...nodes);
  }

  function syncPlayers() {
    if (!ui.players) return;
    const s = data.state || {};
    if (ui.players.target) {
      const players = Array.isArray(s.players) ? s.players : [];
      const fresh = players.find(
        (p) => Number(p.player_id) === Number(ui.players.target.player_id),
      );
      if (fresh) {
        ui.players.target = fresh;
        ui.players.actionTitle.textContent = `玩家操作：#${fresh.player_id} ${playerName(fresh)}`;
      } else {
        clearPlayerTarget();
      }
    }
    renderPlayersList();
  }

  // =========================================================================
  // Score disputes section
  // =========================================================================
  function buildDisputesSection() {
    disputesHost.replaceChildren(
      sectionHeading(
        "分数异议复核",
        "仅在分数公示期（score_public）可复核。截图仅运营可见；correct 会直接修改目标玩家 MMR，reject 驳回异议。",
      ),
    );
    const cardNode = el("section", { class: "card ops-card" });
    const filterSelect = el("select", { "aria-label": "分数异议状态筛选" });
    const refreshBtn = button("刷新异议列表", { class: "btn-ghost btn-small" });
    const summary = el("p", { class: "meta" });
    const msg = messageArea();
    const listHost = el("div");
    cardNode.append(
      el(
        "div",
        { class: "filter-bar ops-filter-bar" },
        el(
          "label",
          { class: "filter-group" },
          el("span", { class: "field-label" }, "状态"),
          filterSelect,
        ),
        refreshBtn,
      ),
      summary,
      msg.node,
      listHost,
    );
    disputesHost.append(cardNode);
    ui.disputes = { filterSelect, refreshBtn, summary, msg, listHost, key: "" };

    filterSelect.addEventListener("change", () => {
      data.disputes.status = filterSelect.value || "all";
      data.disputes.items = [];
      data.disputes.loaded = false;
      data.disputes.error = "";
      renderDisputes();
      runLoad(() => loadDisputes()).then(() => updatePollStatus());
    });
    refreshBtn.addEventListener("click", () => {
      runButtonAction(
        runtime,
        refreshBtn,
        "刷新异议列表",
        async () => {
          const result = await runLoad(() => loadDisputes());
          if (result && !result.ok && !result.auth) showToast(result.error, "error");
        },
        "刷新中…",
      );
    });
  }

  function disputeCounts() {
    const fromList = data.disputes.counts || {};
    const fromState = (data.state && data.state.dispute_counts) || {};
    const merged = { ...fromState, ...fromList };
    const total = Object.values(merged).reduce(
      (sum, value) => sum + (Number(value) || 0),
      0,
    );
    return { ...merged, all: total };
  }

  function syncDisputeFilters() {
    if (!ui.disputes) return;
    const counts = disputeCounts();
    const options = OPS_DISPUTE_FILTERS.map((item) => ({
      value: item.value,
      label: `${item.label}（${counts[item.value] ?? 0}）`,
    }));
    fillSelect(ui.disputes.filterSelect, options, data.disputes.status);
    const pending = (counts.pending_confirm || 0) + (counts.pending_manual || 0) + (counts.appealed || 0);
    ui.disputes.summary.textContent = `当前筛选：${OPS_DISPUTE_FILTERS.find((f) => f.value === data.disputes.status)?.label || data.disputes.status} · 待处理合计 ${pending} 条 · 共 ${counts.all || 0} 条`;
  }

  function buildDisputeCard(item) {
    const pending = ["pending_confirm", "pending_manual", "appealed"].includes(item.status);
    const extractedMmrRaw =
      item.extracted && typeof item.extracted === "object" ? item.extracted.mmr : null;
    const defaultMmr =
      Number.isInteger(extractedMmrRaw) && extractedMmrRaw >= 1 && extractedMmrRaw <= 20000
        ? String(extractedMmrRaw)
        : "";
    const draftKey = `dispute:${item.id}`;
    const initial = { decision: "correct", mmr: defaultMmr, reason: "" };
    const draft = getDraft(draftKey) || initial;
    const head = el(
      "div",
      { class: "ops-row-head" },
      el("strong", null, `异议 #${item.id}`),
      el("span", { class: "badge badge-warn" }, disputeStatusLabel(item.status)),
      el(
        "span",
        { class: "badge" },
        `目标：${item.target_nickname || `玩家 #${item.target_player_id}`}（当前 MMR ${formatMmr(item.target_mmr)}）`,
      ),
    );
    const metaParts = [];
    metaParts.push(`提交人：${item.submitter_nickname || `玩家 #${item.submitted_by ?? "—"}`}`);
    metaParts.push(`提交时间：${formatDateTimeOr(item.created_at)}`);
    metaParts.push(`置信度：${formatConfidence(item.confidence)}`);
    if (item.model) metaParts.push(`识别模型：${item.model}`);
    const cardNode = el("article", { class: "ops-review-card" }, head);
    cardNode.append(el("p", { class: "meta" }, metaParts.join(" · ")));
    const extractedText = formatExtracted(item.extracted);
    if (extractedText) {
      cardNode.append(el("p", { class: "meta" }, `识别摘要：${extractedText}`));
    }
    if (item.note) cardNode.append(el("p", { class: "ops-review-note" }, `说明：${item.note}`));
    if (item.appeal_note || item.has_appeal_image) {
      const appealBits = [`申诉时间：${formatDateTimeOr(item.appealed_at)}`];
      if (item.appeal_note) appealBits.push(`申诉说明：${item.appeal_note}`);
      cardNode.append(el("p", { class: "ops-review-note" }, appealBits.join(" · ")));
    }
    if (item.resolved_at || item.resolution_reason) {
      cardNode.append(
        el(
          "p",
          { class: "meta" },
          `处理：${item.resolution_reason || "—"} · 处理人：${item.resolved_by || "—"} · 处理时间：${formatDateTimeOr(item.resolved_at)}`,
        ),
      );
    }
    const images = [];
    if (item.has_image) {
      images.push(
        evidenceImage(
          OPS_API.disputeImage(item.id, "original"),
          "原始截图（仅运营可见，点击新标签页打开）",
          "原始截图加载失败（可能图片不存在或会话已过期）",
        ),
      );
    }
    if (item.has_appeal_image) {
      images.push(
        evidenceImage(
          OPS_API.disputeImage(item.id, "appeal"),
          "申诉截图（仅运营可见，点击新标签页打开）",
          "申诉截图加载失败（可能图片不存在或会话已过期）",
        ),
      );
    }
    if (images.length) {
      cardNode.append(el("div", { class: "ops-evidence-grid" }, ...images));
    } else {
      cardNode.append(el("p", { class: "meta" }, "无截图。"));
    }

    if (pending) {
      const decisionSelect = el("select", { "aria-label": "复核决定" });
      fillSelect(decisionSelect, OPS_DISPUTE_DECISION_OPTIONS, draft.decision || "correct");
      draft.decision = decisionSelect.value;
      const mmrInput = el("input", {
        type: "number",
        min: "1",
        max: "20000",
        step: "1",
        inputmode: "numeric",
        placeholder: "更正后的 MMR",
        value: draft.mmr !== undefined && draft.mmr !== null ? String(draft.mmr) : defaultMmr,
      });
      const reasonInput = el("input", {
        type: "text",
        maxlength: "500",
        placeholder: "复核原因（必填）",
        autocomplete: "off",
        value: draft.reason || "",
      });
      const decisionField = field("复核决定", decisionSelect, {
        hint: "correct：直接更正目标玩家 MMR；reject：驳回异议。",
      });
      const mmrField = field("更正后的 MMR", mmrInput, {
        hint: "decision=correct 时必填（1–20000）；reject 时忽略。",
      });
      const reasonField = field("复核原因", reasonInput, { hint: "≤500 字，写入审计。" });
      const fieldsMap = { decision: decisionField, mmr: mmrField, reason: reasonField };
      const syncMmr = () => {
        mmrInput.disabled = decisionSelect.value !== "correct";
      };
      bindDraft(decisionSelect, draftKey, initial, "decision", "change");
      bindDraft(mmrInput, draftKey, initial, "mmr");
      bindDraft(reasonInput, draftKey, initial, "reason");
      decisionSelect.addEventListener("change", syncMmr);
      syncMmr();
      const formMsg = messageArea();
      const submitBtn = el("button", { type: "submit", class: "btn btn-primary" }, "提交复核");
      const form = el(
        "form",
        { class: "ops-form ops-review-form", noValidate: true },
        decisionField,
        mmrField,
        reasonField,
        el("div", { class: "form-actions" }, submitBtn),
        formMsg.node,
      );
      createSubmitHandler(
        runtime,
        form,
        submitBtn,
        "提交复核",
        async () => {
          formMsg.clear();
          clearFieldErrors(fieldsMap);
          const payloadRes = buildDisputeResolvePayload({
            decision: decisionSelect.value,
            mmr: mmrInput.value,
            reason: reasonInput.value,
          });
          if (!payloadRes.ok) {
            applyFieldErrors(fieldsMap, payloadRes.errors);
            formMsg.show("请检查标红的输入项。", "error");
            return;
          }
          const isCorrect = payloadRes.payload.decision === "correct";
          const ok = await showConfirm(runtime, {
            title: "提交分数异议复核",
            message: `确认${isCorrect ? "更正" : "驳回"} ${item.target_nickname || `玩家 #${item.target_player_id}`} 的分数异议？`,
            details: isCorrect
              ? [
                  `MMR：${item.target_mmr ?? "—"} → ${payloadRes.payload.mmr}`,
                  `原因：${payloadRes.payload.reason}`,
                  "更正后立即生效并写入审计；公示期锁定后不可再改。",
                ]
              : [`原因：${payloadRes.payload.reason}`, "驳回后该异议不可再次复核。"],
            confirmLabel: isCorrect ? "确认更正" : "确认驳回",
            danger: isCorrect,
          });
          if (!ok) return;
          try {
            const response = await api.post(
              OPS_API.resolveDispute(item.id),
              payloadRes.payload,
            );
            ui.drafts.delete(draftKey);
            reportActionSuccess(ui.disputes.msg, disputeResolveResultMessage(response));
            await refreshAll();
          } catch (err) {
            reportActionError(runtime, err, formMsg);
          }
        },
      );
      cardNode.append(form);
    } else {
      cardNode.append(
        el(
          "p",
          { class: "meta" },
          item.status === "auto_rejected"
            ? "该异议已自动驳回，无需人工复核。"
            : "该异议已处理，不能重复复核。",
        ),
      );
    }
    return cardNode;
  }

  function renderDisputes() {
    if (!ui.disputes) return;
    const state = data.disputes;
    const nodes = [];
    if (state.loading && !state.items.length) {
      nodes.push(loadingView("加载分数异议…"));
    }
    if (state.error) {
      const retryBtn = button("重试", { class: "btn-ghost btn-small" });
      retryBtn.addEventListener("click", () => {
        runLoad(() => loadDisputes()).then(() => updatePollStatus());
      });
      nodes.push(
        el(
          "div",
          { class: "ops-inline-error" },
          notice(`加载分数异议失败：${state.error}`, "error"),
          retryBtn,
        ),
      );
    }
    if (!state.loading && state.loaded && !state.error && !state.items.length) {
      nodes.push(
        el(
          "p",
          { class: "muted" },
          data.disputes.status === "all"
            ? "暂无分数异议。"
            : "该筛选条件下暂无分数异议。",
        ),
      );
    }
    for (const item of state.items) {
      nodes.push(buildDisputeCard(item));
    }
    ui.disputes.listHost.replaceChildren(...nodes);
    syncDisputeFilters();
  }

  // =========================================================================
  // Player reports section
  // =========================================================================
  function buildReportsSection() {
    reportsHost.replaceChildren(
      sectionHeading(
        "玩家举报裁决",
        "仅在分数公示期（score_public）可裁决。uphold 可同时执行处置动作（更正 MMR / 匿名化 / 删除 / 移出候选）；dismiss 仅驳回。",
      ),
    );
    const cardNode = el("section", { class: "card ops-card" });
    const filterSelect = el("select", { "aria-label": "举报状态筛选" });
    const refreshBtn = button("刷新举报列表", { class: "btn-ghost btn-small" });
    const summary = el("p", { class: "meta" });
    const msg = messageArea();
    const listHost = el("div");
    cardNode.append(
      el(
        "div",
        { class: "filter-bar ops-filter-bar" },
        el(
          "label",
          { class: "filter-group" },
          el("span", { class: "field-label" }, "状态"),
          filterSelect,
        ),
        refreshBtn,
      ),
      summary,
      msg.node,
      listHost,
    );
    reportsHost.append(cardNode);
    ui.reports = { filterSelect, refreshBtn, summary, msg, listHost };

    filterSelect.addEventListener("change", () => {
      data.reports.status = filterSelect.value || "all";
      data.reports.items = [];
      data.reports.loaded = false;
      data.reports.error = "";
      renderReports();
      runLoad(() => loadReports()).then(() => updatePollStatus());
    });
    refreshBtn.addEventListener("click", () => {
      runButtonAction(
        runtime,
        refreshBtn,
        "刷新举报列表",
        async () => {
          const result = await runLoad(() => loadReports());
          if (result && !result.ok && !result.auth) showToast(result.error, "error");
        },
        "刷新中…",
      );
    });
  }

  function reportCounts() {
    const fromList = data.reports.counts || {};
    const fromState = (data.state && data.state.report_counts) || {};
    const merged = { ...fromState, ...fromList };
    const total = Object.values(merged).reduce(
      (sum, value) => sum + (Number(value) || 0),
      0,
    );
    return { ...merged, all: total };
  }

  function syncReportFilters() {
    if (!ui.reports) return;
    const counts = reportCounts();
    const options = OPS_REPORT_FILTERS.map((item) => ({
      value: item.value,
      label: `${item.label}（${counts[item.value] ?? 0}）`,
    }));
    fillSelect(ui.reports.filterSelect, options, data.reports.status);
    ui.reports.summary.textContent = `当前筛选：${OPS_REPORT_FILTERS.find((f) => f.value === data.reports.status)?.label || data.reports.status} · 待人工核实 ${counts.pending_manual || 0} 条 · 共 ${counts.all || 0} 条`;
  }

  function buildReportCard(item) {
    const pending = item.status === "pending_manual";
    const draftKey = `report:${item.id}`;
    const initial = { decision: "uphold", action: "none", mmr: "", reason: "" };
    const draft = getDraft(draftKey) || initial;
    const targetPlayer =
      (data.state.players || []).find(
        (p) => Number(p.player_id) === Number(item.target_player_id),
      ) || null;
    const cardNode = el(
      "article",
      { class: "ops-review-card" },
      el(
        "div",
        { class: "ops-row-head" },
        el("strong", null, `举报 #${item.id}`),
        el("span", { class: "badge badge-warn" }, reportStatusLabel(item.status)),
        el("span", { class: "badge" }, `类型：${reportKindLabel(item.kind)}`),
        el(
          "span",
          { class: "badge badge-strong" },
          `目标：${item.target_nickname || `玩家 #${item.target_player_id}`}${targetPlayer ? `（当前 MMR ${formatMmr(targetPlayer.mmr)}）` : ""}`,
        ),
      ),
      el(
        "p",
        { class: "meta" },
        `提交人：${item.submitter_nickname || `玩家 #${item.submitted_by ?? "—"}`} · 提交时间：${formatDateTimeOr(item.created_at)}`,
      ),
    );
    if (item.note) cardNode.append(el("p", { class: "ops-review-note" }, `举报说明：${item.note}`));
    if (item.statement_note || item.has_statement_image) {
      cardNode.append(
        el(
          "p",
          { class: "ops-review-note" },
          `当事人陈述${item.stated_at ? `（${formatDateTimeOr(item.stated_at)}）` : ""}：${item.statement_note || "（仅图片，无文字）"}`,
        ),
      );
    }
    if (item.resolved_at || item.resolution_reason || item.resolution_action) {
      cardNode.append(
        el(
          "p",
          { class: "meta" },
          `裁决：${item.resolution_reason || "—"} · 处置：${resolutionActionLabel(item.resolution_action) || "无"} · 处理人：${item.resolved_by || "—"} · 时间：${formatDateTimeOr(item.resolved_at)}`,
        ),
      );
    }
    const images = [];
    if (item.has_image) {
      images.push(
        evidenceImage(
          OPS_API.reportImage(item.id, "report"),
          "举报截图（仅运营可见，点击新标签页打开）",
          "举报截图加载失败（可能图片不存在或会话已过期）",
        ),
      );
    }
    if (item.has_statement_image) {
      images.push(
        evidenceImage(
          OPS_API.reportImage(item.id, "statement"),
          "当事人陈述截图（仅运营可见，点击新标签页打开）",
          "陈述截图加载失败（可能图片不存在或会话已过期）",
        ),
      );
    }
    if (images.length) {
      cardNode.append(el("div", { class: "ops-evidence-grid" }, ...images));
    } else {
      cardNode.append(el("p", { class: "meta" }, "无截图。"));
    }

    if (pending) {
      const decisionSelect = el("select", { "aria-label": "举报裁决" });
      fillSelect(decisionSelect, OPS_REPORT_DECISION_OPTIONS, draft.decision || "uphold");
      draft.decision = decisionSelect.value;
      const actionSelect = el("select", { "aria-label": "处置动作" });
      fillSelect(actionSelect, OPS_REPORT_ACTION_OPTIONS, draft.action || "none");
      draft.action = actionSelect.value;
      const mmrInput = el("input", {
        type: "number",
        min: "1",
        max: "20000",
        step: "1",
        inputmode: "numeric",
        placeholder: "更正后的 MMR",
        value: draft.mmr !== undefined && draft.mmr !== null ? String(draft.mmr) : "",
      });
      const reasonInput = el("input", {
        type: "text",
        maxlength: "500",
        placeholder: "裁决原因（必填）",
        autocomplete: "off",
        value: draft.reason || "",
      });
      const decisionField = field("裁决", decisionSelect, {
        hint: "uphold：举报成立并可执行处置；dismiss：驳回举报。",
      });
      const actionField = field("处置动作（仅 uphold 生效）", actionSelect, {
        hint: "dismiss 时强制 none；correct_mmr 需填写 MMR；anonymize/delete 会同步清理玩家资料。",
      });
      const mmrField = field("更正后的 MMR", mmrInput, {
        hint: "仅处置动作为「更正 MMR」时必填（1–20000）。",
      });
      const reasonField = field("裁决原因", reasonInput, { hint: "≤500 字，写入审计。" });
      const fieldsMap = {
        decision: decisionField,
        action: actionField,
        mmr: mmrField,
        reason: reasonField,
      };
      const syncControls = () => {
        const dismiss = decisionSelect.value === "dismiss";
        actionSelect.disabled = dismiss;
        if (dismiss) {
          actionSelect.value = "none";
          const d = ensureDraft(draftKey, initial);
          d.action = "none";
        }
        const needMmr = !dismiss && actionSelect.value === "correct_mmr";
        mmrInput.disabled = !needMmr;
      };
      bindDraft(decisionSelect, draftKey, initial, "decision", "change");
      bindDraft(actionSelect, draftKey, initial, "action", "change");
      bindDraft(mmrInput, draftKey, initial, "mmr");
      bindDraft(reasonInput, draftKey, initial, "reason");
      decisionSelect.addEventListener("change", syncControls);
      actionSelect.addEventListener("change", syncControls);
      syncControls();
      const formMsg = messageArea();
      const submitBtn = el("button", { type: "submit", class: "btn btn-primary" }, "提交裁决");
      const form = el(
        "form",
        { class: "ops-form ops-review-form", noValidate: true },
        decisionField,
        actionField,
        mmrField,
        reasonField,
        el("div", { class: "form-actions" }, submitBtn),
        formMsg.node,
      );
      createSubmitHandler(
        runtime,
        form,
        submitBtn,
        "提交裁决",
        async () => {
          formMsg.clear();
          clearFieldErrors(fieldsMap);
          const payloadRes = buildReportResolvePayload({
            decision: decisionSelect.value,
            action: decisionSelect.value === "dismiss" ? "none" : actionSelect.value,
            mmr: mmrInput.value,
            reason: reasonInput.value,
          });
          if (!payloadRes.ok) {
            applyFieldErrors(fieldsMap, payloadRes.errors);
            formMsg.show("请检查标红的输入项。", "error");
            return;
          }
          const uphold = payloadRes.payload.decision === "uphold";
          const action = payloadRes.payload.action || "none";
          const actionText =
            { none: "仅记录举报成立", correct_mmr: "更正 MMR", anonymize: "匿名化", delete: "删除（必要时转匿名化）", exclude: "移出话事人候选" }[action] ||
            action;
          const ok = await showConfirm(runtime, {
            title: "提交玩家举报裁决",
            message: `确认对 ${item.target_nickname || `玩家 #${item.target_player_id}`} 的举报作出「${uphold ? "成立" : "驳回"}」裁决？`,
            details: uphold
              ? [
                  `处置：${actionText}${action === "correct_mmr" ? `（MMR → ${payloadRes.payload.mmr}）` : ""}`,
                  `原因：${payloadRes.payload.reason}`,
                  "匿名化/删除/移出候选等处置不可撤销并立即生效，写入审计。",
                ]
              : [`原因：${payloadRes.payload.reason}`, "驳回后该举报不可再次裁决。"],
            confirmLabel: uphold ? "确认裁决成立" : "确认驳回",
            danger: uphold && ["anonymize", "delete", "exclude"].includes(action),
          });
          if (!ok) return;
          try {
            const response = await api.post(OPS_API.resolveReport(item.id), payloadRes.payload);
            ui.drafts.delete(draftKey);
            reportActionSuccess(ui.reports.msg, reportResolveResultMessage(response));
            await refreshAll();
          } catch (err) {
            reportActionError(runtime, err, formMsg);
          }
        },
      );
      cardNode.append(form);
    } else {
      cardNode.append(el("p", { class: "meta" }, "该举报已裁决，不能重复处理。"));
    }
    return cardNode;
  }

  function renderReports() {
    if (!ui.reports) return;
    const state = data.reports;
    const nodes = [];
    if (state.loading && !state.items.length) {
      nodes.push(loadingView("加载玩家举报…"));
    }
    if (state.error) {
      const retryBtn = button("重试", { class: "btn-ghost btn-small" });
      retryBtn.addEventListener("click", () => {
        runLoad(() => loadReports()).then(() => updatePollStatus());
      });
      nodes.push(
        el(
          "div",
          { class: "ops-inline-error" },
          notice(`加载玩家举报失败：${state.error}`, "error"),
          retryBtn,
        ),
      );
    }
    if (!state.loading && state.loaded && !state.error && !state.items.length) {
      nodes.push(
        el(
          "p",
          { class: "muted" },
          data.reports.status === "all"
            ? "暂无玩家举报。"
            : "该筛选条件下暂无玩家举报。",
        ),
      );
    }
    for (const item of state.items) {
      nodes.push(buildReportCard(item));
    }
    ui.reports.listHost.replaceChildren(...nodes);
    syncReportFilters();
  }

  // =========================================================================
  // Period ops section
  // =========================================================================
  function periodPayloadForCurrent() {
    const pp = data.period && data.period.period ? data.period.period : null;
    if (!pp || !ui.period || ui.period.periodId === null) return null;
    if (Number(pp.id) !== Number(ui.period.periodId)) return null;
    return pp;
  }

  function bracketForCurrent() {
    const b = data.bracket;
    if (!b) return null;
    const p = b.period;
    if (
      p &&
      ui.period &&
      ui.period.periodId !== null &&
      Number(p.id) !== Number(ui.period.periodId)
    ) {
      return null;
    }
    return b;
  }

  function currentTeams() {
    return periodTeams(data.state, bracketForCurrent());
  }

  function findTeam(teamId) {
    const id = parsePositiveInt(teamId);
    if (id === null) return null;
    return currentTeams().find((team) => Number(team.team_id) === id) || null;
  }

  function periodFingerprint() {
    const pp = periodPayloadForCurrent();
    const b = bracketForCurrent();
    const cp = data.state && data.state.current_period ? data.state.current_period : null;
    return JSON.stringify({
      status: pp ? pp.status : (cp ? cp.status : null),
      teams: currentTeams(),
      matches: b ? b.matches : null,
      roster_seq: cp ? cp.roster_changes_seq ?? null : null,
      roster_changes: cp ? cp.roster_changes ?? null : null,
    });
  }

  function buildPeriodUI(periodId) {
    periodHost.replaceChildren(
      sectionHeading(
        "本期赛务",
        "赛果录入（半决赛 A/B → 决赛）、缺人/替补、放鸽子登记与结算。名单变更与赛果需选人完成（drafted）、赛季未结束且本期未结算；放鸽子在选人开始后（drafting/drafted）可登记。",
      ),
    );
    const summaryHost = el("div");
    const summaryCard = el("section", { class: "card ops-card" }, summaryHost);

    const matchesMsg = messageArea();
    const matchesHost = el("div");
    const matchesCard = el("section", { class: "card ops-card", id: "ops-matches" });
    matchesCard.append(
      el("h3", { class: "card-title" }, "赛果录入与对阵"),
      el(
        "p",
        { class: "meta" },
        "半决赛结果会自动回填决赛队伍；修改半决赛前须先将决赛改回 pending。played_at 在已有缺人/替补登记且首次录入时必填（服务端校验）；名单变更只作用于 played_at 晚于登记时间的场次。",
      ),
      matchesMsg.node,
      matchesHost,
    );

    // roster change form
    const rosterMsg = messageArea();
    const rTeam = el("select", { "aria-label": "选择队伍" });
    const rTeamMembers = el("div", { class: "ops-team-members" });
    const rTeamMembersField = el(
      "div",
      { class: "field" },
      el("span", { class: "field-label" }, "队伍当前成员（回放名单变更后）"),
      rTeamMembers,
      el(
        "span",
        { class: "field-hint" },
        "展示已回放名单变更后的当前成员（服务端重放 roster_changes）。",
      ),
    );
    const rKind = el("select", { "aria-label": "变更类型" });
    fillSelect(rKind, OPS_ROSTER_KIND_OPTIONS, "substitute");
    const rOut = el("select", { "aria-label": "换下玩家" });
    const rIn = el("select", { "aria-label": "替补玩家" });
    const rNote = el("input", {
      type: "text",
      maxlength: "500",
      placeholder: "备注（可选）",
      autocomplete: "off",
    });
    const rFields = {
      team_id: field("队伍", rTeam, { hint: "选人开始后即出现队伍（含 drafting）；服务端校验队伍属于本期。" }),
      kind: field("变更类型", rKind, { hint: "substitute 换人；less_one 仅少打一人。" }),
      out_player_id: field("换下玩家", rOut, { hint: "从所选队伍当前成员中选择（已回放名单变更）。" }),
      in_player_id: field("替补玩家", rIn, {
        hint: "仅列出非话事人且本期未在四队基础/替补名单中的有效报名者；服务端会继续校验是否曾属本队或重复换下。",
      }),
      note: field("备注（可选）", rNote, { hint: "≤500 字，写入审计。" }),
    };
    const rHint = el("p", { class: "meta" });
    const rSubmit = el("button", { type: "submit", class: "btn btn-primary" }, "登记名单变更");
    const rForm = el(
      "form",
      { class: "ops-form", noValidate: true },
      rFields.team_id,
      rTeamMembersField,
      rFields.kind,
      rFields.out_player_id,
      rFields.in_player_id,
      rFields.note,
      rHint,
      el("div", { class: "form-actions" }, rSubmit),
      rosterMsg.node,
    );
    const rosterCard = el(
      "section",
      { class: "card ops-card" },
      el("h3", { class: "card-title" }, "缺人 / 替补登记"),
      el(
        "p",
        { class: "meta" },
        "仅选人完成（drafted）且本期未结算、赛季未结束时登记。换下玩家每期只能登记一次；替补不能是话事人、不能已在其他队名单或曾属于本队。名单变更仅对其登记时间之后才开打的场次生效（按 created_at <= 场次 played_at），已打完的场次不追溯。",
      ),
      rForm,
    );
    const rControl = createSubmitHandler(
      runtime,
      rForm,
      rSubmit,
      "登记名单变更",
      async () => {
        rosterMsg.clear();
        clearFieldErrors(rFields);
        const res = buildRosterChangePayload({
          team_id: rTeam.value,
          kind: rKind.value,
          out_player_id: rOut.value,
          in_player_id: rIn.value,
          note: rNote.value,
        });
        if (!res.ok) {
          applyFieldErrors(rFields, res.errors);
          rosterMsg.show("请检查标红的输入项。", "error");
          return;
        }
        const kindLabel = res.payload.kind === "substitute" ? "替补" : "少打";
        const ok = await showConfirm(runtime, {
          title: "登记缺人/替补",
          message: `确认登记${kindLabel}（队伍 #${res.payload.team_id}）？`,
          details: [
            `换下玩家 #${res.payload.out_player_id}${
              res.payload.kind === "substitute"
                ? `，换上玩家 #${res.payload.in_player_id}`
                : "（少打一人）"
            }`,
            "名单变更登记后不可撤销；仅对登记时间之后才开打的场次生效（created_at <= 场次 played_at）。",
          ],
          confirmLabel: "确认登记",
          danger: true,
        });
        if (!ok) return;
        try {
          const response = await api.post(
            OPS_API.rosterChange(periodId),
            res.payload,
          );
          rOut.value = "";
          rIn.value = "";
          rNote.value = "";
          reportActionSuccess(rosterMsg, rosterChangeResultMessage(response));
          await refreshAll();
        } catch (err) {
          reportActionError(runtime, err, rosterMsg);
        }
      },
      () => {
        const controls = periodControlsState(
          data.state,
          periodPayloadForCurrent() ? { period: periodPayloadForCurrent() } : null,
          bracketForCurrent(),
        );
        if (!controls.canRosterChange) {
          rosterMsg.show(
            "仅选人完成（drafted）、本期未结算且赛季未结束时可以登记缺人/替补。",
            "error",
          );
          return false;
        }
        return true;
      },
    );
    rTeam.addEventListener("change", () => syncRosterMembers());
    rKind.addEventListener("change", () => syncRosterMembers());

    // no-show form
    const noShowMsg = messageArea();
    const nsTeam = el("select", { "aria-label": "选择队伍" });
    const nsPlayer = el("select", { "aria-label": "选择放鸽子玩家" });
    const nsNote = el("input", {
      type: "text",
      maxlength: "500",
      placeholder: "备注（可选）",
      autocomplete: "off",
    });
    const nsFields = {
      team_id: field("队伍", nsTeam, { hint: "显示选人后队伍（选人开始后即存在，包含 drafting/drafted）。" }),
      player_id: field("玩家", nsPlayer, { hint: "从所选队伍曾属成员中选择；服务端接受曾在该队名单中的玩家。" }),
      note: field("备注（可选）", nsNote, { hint: "≤500 字；在任话事人放鸽子的 -7 备注会使用或回退为「选人开始后放鸽子」。" }),
    };
    const nsHint = el("p", { class: "meta" });
    const nsSubmit = el("button", { type: "submit", class: "btn btn-primary" }, "登记放鸽子");
    const nsForm = el(
      "form",
      { class: "ops-form", noValidate: true },
      nsFields.team_id,
      nsFields.player_id,
      nsFields.note,
      nsHint,
      el("div", { class: "form-actions" }, nsSubmit),
      noShowMsg.node,
    );
    const noShowCard = el(
      "section",
      { class: "card ops-card" },
      el("h3", { class: "card-title" }, "放鸽子登记"),
      el(
        "p",
        { class: "meta" },
        "选人开始后（drafting/drafted）可登记（开始选人前尚未分队）；在任话事人放鸽子会记临阵脱逃 -7（每季一次）。放鸽子不改变比赛成员名单。",
      ),
      nsForm,
    );
    const nsControl = createSubmitHandler(
      runtime,
      nsForm,
      nsSubmit,
      "登记放鸽子",
      async () => {
        noShowMsg.clear();
        clearFieldErrors(nsFields);
        const res = buildNoShowPayload({
          team_id: nsTeam.value,
          player_id: nsPlayer.value,
          note: nsNote.value,
        });
        if (!res.ok) {
          applyFieldErrors(nsFields, res.errors);
          noShowMsg.show("请检查标红的输入项。", "error");
          return;
        }
        const team = findTeam(nsTeam.value);
        const member = teamEverMembers(team).find(
          (m) => m.player_id === Number(res.payload.player_id),
        );
        const name = member && member.nickname ? member.nickname : `玩家 #${res.payload.player_id}`;
        const ok = await showConfirm(runtime, {
          title: "登记放鸽子",
          message: `确认登记 ${name} 放鸽子（队伍 #${res.payload.team_id}）？`,
          details: [
            "放鸽子不改变比赛成员名单；在任话事人在选人开始后放鸽子会记临阵脱逃 -7（每季一次）。",
            "如需少打/换人，请另行在「缺人/替补登记」登记。",
          ],
          confirmLabel: "确认登记",
          danger: true,
        });
        if (!ok) return;
        try {
          const response = await api.post(OPS_API.noShow(periodId), res.payload);
          nsPlayer.value = "";
          nsNote.value = "";
          reportActionSuccess(noShowMsg, noShowResultMessage(response, name));
          await refreshAll();
        } catch (err) {
          reportActionError(runtime, err, noShowMsg);
        }
      },
      () => {
        const controls = periodControlsState(
          data.state,
          periodPayloadForCurrent() ? { period: periodPayloadForCurrent() } : null,
          bracketForCurrent(),
        );
        if (!controls.canNoShow) {
          noShowMsg.show(
            "仅选人开始后（drafting/drafted）、本期未结算且赛季未结束时可以登记放鸽子。",
            "error",
          );
          return false;
        }
        return true;
      },
    );
    nsTeam.addEventListener("change", () => syncNoShowMembers());

    // settlement
    const settleMsg = messageArea();
    const previewBtn = button("预演结算", { class: "btn-ghost" });
    const confirmBtn = button("确认结算并落库", { class: "btn-primary" });
    const settleHint = el("p", { class: "meta" });
    const settleHost = el("div", { class: "ops-settlement-host" });

    // FR-13.5: ops settlement page share image entries
    const shareMsg = messageArea();
    const sharePosterBtn = button("生成当期海报", { class: "btn-ghost btn-small" });
    const shareReportHost = el("div", { class: "actions-row" });
    let shareModal = null;
    let shareSeq = 0;
    let shareRegen = null;
    let shareCleanup = null;
    function ensureShareModal() {
      if (!shareModal) {
        shareModal = createShareModal({
          title: "分享图片",
          onRegenerate: () => {
            if (shareRegen) shareRegen();
          },
          onClose: () => {
            // Invalidate any late response and detach cleanup from runtime.
            shareSeq += 1;
            if (shareCleanup) {
              runtime.modals.delete(shareCleanup);
              shareCleanup = null;
            }
            shareModal = null;
            shareRegen = null;
          },
        });
        shareCleanup = () => {
          if (shareModal) shareModal.close();
        };
        runtime.modals.add(shareCleanup);
      }
      return shareModal;
    }
    async function runShare({ title, subtitle, loadingText, fetchFn, buildModel, errLabel }) {
      if (runtime.stopped) return;
      const seq = ++shareSeq;
      const modal = ensureShareModal();
      shareRegen = () => {
        runShare({ title, subtitle, loadingText, fetchFn, buildModel, errLabel });
      };
      modal.open({ title, subtitle });
      modal.setLoading(loadingText);
      shareMsg.clear();
      try {
        const payload = await fetchFn();
        if (runtime.stopped || seq !== shareSeq) return;
        const model = buildModel(payload);
        const images = renderSharePages(model);
        if (runtime.stopped || seq !== shareSeq) return;
        modal.setImages(images, {
          subtitle: `${model.meta.subtitle} · ${model.meta.statusLabel}`,
        });
      } catch (err) {
        if (runtime.stopped || seq !== shareSeq) return;
        const text = errorMessage(err) || "图片生成失败，请重试";
        modal.setError(text);
        shareMsg.show(`${errLabel}：${text}`, "error");
      }
    }
    sharePosterBtn.addEventListener("click", () => {
      if (sharePosterBtn.dataset.stageDisabled === "1") return;
      const periodNo =
        ui.period.periodNo ??
        (data.state && data.state.current_period ? data.state.current_period.period_no : null);
      if (periodNo === null || periodNo === undefined) {
        shareMsg.show("无法确定当前期次，不能生成当期海报。", "error");
        return;
      }
      runShare({
        title: "当期海报",
        subtitle: `第 ${periodNo} 期`,
        loadingText: "正在生成当期海报…",
        fetchFn: () => api.get(`/api/share/poster?period=${encodeURIComponent(periodNo)}`),
        buildModel: (payload) => buildPosterViewModel(payload, { now: new Date() }),
        errLabel: "海报生成失败",
      });
    });
    function closeShare() {
      if (shareModal) shareModal.close();
    }
    function generateReportShare(match) {
      runShare({
        title: "单局战报",
        subtitle: matchTitle(match),
        loadingText: "正在生成战报图片…",
        fetchFn: () => api.get(`/api/reports/${match.id}`),
        buildModel: (payload) => buildReportViewModel(payload, { now: new Date() }),
        errLabel: "战报图片生成失败",
      });
    }
    const shareBlock = el(
      "div",
      { class: "ops-settlement-block" },
      el("h5", { class: "ops-subhead" }, "分享图片（FR-13.5）"),
      el(
        "p",
        { class: "meta" },
        "正式结算后可生成当期海报；已录入赛果（done/forfeit）的场次可生成单局战报图片。图片为 1080×1920 竖图，手机长按保存，桌面可在弹窗内点「下载图片」。",
      ),
      el("div", { class: "actions-row" }, sharePosterBtn),
      shareReportHost,
      shareMsg.node,
    );
    const settleCard = el(
      "section",
      { class: "card ops-card", id: "ops-settlement" },
      el("h3", { class: "card-title" }, "期次结算"),
      el(
        "p",
        { class: "meta" },
        "结算将写入称号积分流水、遭遇记录与结算快照并把期次置为 settled（不可撤销）。需半决赛 A、半决赛 B、决赛均为 done 或 forfeit；pending/void 会返回 409 说明。",
      ),
      settleHint,
      el("div", { class: "form-actions" }, previewBtn, confirmBtn),
      settleMsg.node,
      settleHost,
      shareBlock,
    );
    previewBtn.addEventListener("click", async () => {
      settleMsg.clear();
      await runButtonAction(
        runtime,
        previewBtn,
        "预演结算",
        async () => {
          try {
            const res = await api.post(
              OPS_API.settle(periodId),
              buildSettlePreviewPayload(),
            );
            ui.period.settle.previewResult = res;
            ui.period.settle.previewKey = periodFingerprint();
            renderSettlementResult(res);
            const text = res.already_settled
              ? "本期已结算，已加载已保存的结算快照。"
              : `预演完成：共 ${res.events_count ?? 0} 条称号事件待结算（尚未写入）。`;
            settleMsg.show(text, res.already_settled ? "info" : "ok");
            showToast(text, "ok");
          } catch (err) {
            ui.period.settle.previewResult = null;
            renderSettlementResult(null);
            reportActionError(runtime, err, settleMsg);
          }
        },
        "预演中…",
      );
    });
    confirmBtn.addEventListener("click", async () => {
      if (confirmBtn.dataset.stageDisabled === "1") return;
      const ok = await showConfirm(runtime, {
        title: "确认结算并落库",
        message: `确认结算第 ${ui.period.periodNo ?? "—"} 期并写入数据库？`,
        details: [
          "将写入 22 项称号积分流水、遭遇记录与结算快照，并把本期置为 settled。",
          "结算后不能再修改赛果、名单变更或重复结算（重复调用仅返回快照）。",
        ],
        confirmLabel: "确认结算并落库",
      });
      if (!ok) return;
      await runButtonAction(
        runtime,
        confirmBtn,
        "确认结算并落库",
        async () => {
          settleMsg.clear();
          try {
            const res = await api.post(
              OPS_API.settle(periodId),
              buildSettleConfirmPayload(),
            );
            ui.period.settle.previewResult = res;
            ui.period.settle.previewKey = periodFingerprint();
            renderSettlementResult(res);
            const text = settlementResultMessage(res);
            settleMsg.show(text, "ok");
            showToast(text, "ok");
            await refreshAll();
          } catch (err) {
            reportActionError(runtime, err, settleMsg);
          }
        },
        "结算中…",
      );
    });

    periodHost.append(
      summaryCard,
      matchesCard,
      el("div", { class: "ops-grid-2" }, rosterCard, noShowCard),
      settleCard,
    );

    ui.period = {
      periodId,
      periodNo: null,
      summaryHost,
      matchesHost,
      matchesMsg,
      matchesKey: "",
      roster: {
        teamSelect: rTeam,
        teamMembersHost: rTeamMembers,
        teamMembersField: rTeamMembersField,
        kindSelect: rKind,
        outSelect: rOut,
        inSelect: rIn,
        noteInput: rNote,
        fields: rFields,
        form: rForm,
        control: rControl,
        hint: rHint,
        msg: rosterMsg,
      },
      noShow: {
        teamSelect: nsTeam,
        playerSelect: nsPlayer,
        noteInput: nsNote,
        fields: nsFields,
        form: nsForm,
        control: nsControl,
        hint: nsHint,
        msg: noShowMsg,
      },
      settle: {
        previewBtn,
        confirmBtn,
        settleHint,
        msg: settleMsg,
        host: settleHost,
        previewResult: null,
        previewKey: "",
        sharePosterBtn,
        shareReportHost,
        shareMatchesKey: null,
        generateReportShare,
        closeShare,
        shareMsg,
      },
    };
  }

  function syncRosterMembers() {
    if (!ui.period || !ui.period.roster) return;
    const teamId = ui.period.roster.teamSelect.value;
    const team = findTeam(teamId);
    const members = teamMembers(team);
    if (team) {
      ui.period.roster.teamMembersHost.replaceChildren(
        ...members.map((member) =>
          el(
            "span",
            { class: "badge" },
            `${member.nickname || `玩家 #${member.player_id}`}（${member.role === "captain" ? "话事人" : "宝可梦"} #${member.player_id}）`,
          ),
        ),
      );
    } else {
      ui.period.roster.teamMembersHost.replaceChildren(
        el("span", { class: "muted" }, "请选择队伍以查看成员。"),
      );
    }
    const outOptions = [
      {
        value: "",
        label: team ? "— 请选择换下成员 —" : "— 请先选择队伍 —",
      },
      ...members.map((member) => ({
        value: member.player_id,
        label: `${member.nickname || `玩家 #${member.player_id}`}（${member.role === "captain" ? "话事人" : "宝可梦"} #${member.player_id}）`,
      })),
    ];
    fillSelect(ui.period.roster.outSelect, outOptions, ui.period.roster.outSelect.value);

    const cands = substituteCandidateOptions(data.state, bracketForCurrent(), teamId);
    const inOptions = [
      {
        value: "",
        label: cands.length ? "— 请选择替补玩家 —" : "— 暂无可选替补 —",
      },
      ...cands.map((player) => ({ value: player.player_id, label: playerLabel(player) })),
    ];
    fillSelect(ui.period.roster.inSelect, inOptions, ui.period.roster.inSelect.value);

    const isSub = ui.period.roster.kindSelect.value === "substitute";
    ui.period.roster.inSelect.disabled = !isSub;
    ui.period.roster.fields.in_player_id.hidden = !isSub;
  }

  function syncNoShowMembers() {
    if (!ui.period || !ui.period.noShow) return;
    const team = findTeam(ui.period.noShow.teamSelect.value);
    const members = teamEverMembers(team);
    const options = [
      {
        value: "",
        label: team ? "— 请选择放鸽子玩家 —" : "— 请先选择队伍 —",
      },
      ...members.map((member) => ({
        value: member.player_id,
        label: `${member.nickname || `玩家 #${member.player_id}`}（${member.role === "captain" ? "话事人" : "宝可梦"} #${member.player_id}）`,
      })),
    ];
    fillSelect(ui.period.noShow.playerSelect, options, ui.period.noShow.playerSelect.value);
  }

  function renderPeriodSummary() {
    if (!ui.period || ui.period.periodId === null) return;
    const s = data.state || {};
    const cp = s.current_period && Number(s.current_period.id) === Number(ui.period.periodId)
      ? s.current_period
      : null;
    const pp = periodPayloadForCurrent();
    const info = pp || cp;
    if (!info) return;
    ui.period.periodNo = info.period_no ?? ui.period.periodNo;
    const nodes = [];
    nodes.push(
      el(
        "div",
        { class: "status-line" },
        el("span", { class: "badge badge-strong" }, `第 ${info.period_no} 期`),
        el("span", { class: `badge status-${info.status || "none"}` }, periodStatusLabel(info.status)),
        el("span", { class: `badge status-${s.status || "none"}` }, `赛季：${seasonStatusLabel(s.status)}`),
        el("span", { class: "badge" }, `期次 ID #${ui.period.periodId}`),
      ),
    );
    const times = [];
    if (info.departed_at) times.push(`发车：${formatDateTimeOr(info.departed_at)}`);
    if (info.draft_started_at) times.push(`开始选人：${formatDateTimeOr(info.draft_started_at)}`);
    if (info.drafted_at) times.push(`选人完成：${formatDateTimeOr(info.drafted_at)}`);
    if (info.settled_at) times.push(`结算：${formatDateTimeOr(info.settled_at)}`);
    if (times.length) nodes.push(el("p", { class: "meta" }, times.join(" · ")));

    const boarding = pp && pp.boarding ? pp.boarding : null;
    const onBoard = boarding && Array.isArray(boarding.on_board) ? boarding.on_board : [];
    const queue = boarding && Array.isArray(boarding.queue) ? boarding.queue : [];
    const limit = boarding && boarding.limit !== undefined ? boarding.limit : 16;
    const captains =
      pp && Array.isArray(pp.captains) && pp.captains.length
        ? pp.captains
        : Array.isArray(cp && cp.captains)
          ? cp.captains
          : [];
    const grid = el("div", { class: "ops-kv-grid" });
    grid.append(
      kvTile("在任话事人", `${captains.length}/4（签到 ${cp ? cp.captains_present ?? 0 : "—"}）`),
      kvTile("在车上", `${onBoard.length || (cp ? cp.boarding_count ?? 0 : 0)} / ${limit}`),
      kvTile("排队", queue.length),
      kvTile("名册人数", cp ? cp.roster_count ?? "—" : pp && Array.isArray(pp.roster) ? pp.roster.length : "—"),
    );
    nodes.push(grid);
    if (data.periodError) {
      nodes.push(notice(`公开期次数据获取失败：${data.periodError}（可刷新重试）`, "warning"));
    }
    nodes.push(
      el(
        "p",
        { class: "actions-row" },
        link("/period", "公开本期名单页", { class: "btn btn-ghost" }),
        link("/bracket", "公开分组与对阵页", { class: "btn btn-ghost" }),
      ),
    );
    const details = [];
    details.push(
      el(
        "details",
        { class: "ops-details" },
        el("summary", null, `在任话事人（${captains.length}/4）`),
        captains.length
          ? el(
              "ul",
              { class: "ops-plain-list" },
              captains.map((c) =>
                el(
                  "li",
                  null,
                  `${c.seed_no ?? "?"} 号 · ${c.nickname || `玩家 #${c.player_id}`}${c.source ? `（${c.source === "acting" ? "顶班候补" : "正式话事人"}）` : ""}`,
                ),
              ),
            )
          : el("p", { class: "muted" }, "暂无在任话事人。"),
      ),
    );
    details.push(
      el(
        "details",
        { class: "ops-details" },
        el("summary", null, `在车上（${onBoard.length}）`),
        onBoard.length
          ? el(
              "p",
              { class: "meta" },
              onBoard
                .map((row) => `${row.slot_no ? `${row.slot_no}. ` : ""}${row.nickname || `玩家 #${row.player_id}`}（#${row.player_id}）`)
                .join("、"),
            )
          : el("p", { class: "muted" }, pp ? "暂无在车名单。" : "加载中…"),
      ),
    );
    details.push(
      el(
        "details",
        { class: "ops-details" },
        el("summary", null, `排队（${queue.length}）`),
        queue.length
          ? el(
              "p",
              { class: "meta" },
              queue
                .map((row) => `${row.nickname || `玩家 #${row.player_id}`}（#${row.player_id}）`)
                .join("、"),
            )
          : el("p", { class: "muted" }, pp ? "暂无排队玩家。" : "加载中…"),
      ),
    );
    const roster = pp && Array.isArray(pp.roster) ? pp.roster : [];
    details.push(
      el(
        "details",
        { class: "ops-details" },
        el("summary", null, `期次名册（${roster.length || (cp ? cp.roster_count : 0)}）`),
        roster.length
          ? el(
              "p",
              { class: "meta" },
              roster
                .map((row) => `${row.nickname || `玩家 #${row.player_id}`}（${row.role === "captain" ? "话事人" : "宝可梦"} #${row.player_id}${row.sp !== undefined && row.sp !== null ? `，SP ${row.sp}` : ""}）`)
                .join("、"),
            )
          : el("p", { class: "muted" }, pp ? "暂无期次名册。" : "加载中…"),
      ),
    );
    nodes.push(...details);

    const changes = periodRosterChanges(data.state);
    const teamById = new Map(currentTeams().map((t) => [Number(t.team_id), t]));
    const playerById = new Map(
      (Array.isArray(data.state && data.state.players) ? data.state.players : []).map((p) => [
        Number(p.player_id),
        p,
      ]),
    );
    const nameOf = (pid) => {
      if (pid === null || pid === undefined) return "—";
      const p = playerById.get(Number(pid));
      return p && p.nickname ? p.nickname : `玩家 #${pid}`;
    };
    const teamNameOf = (tid) => {
      const t = teamById.get(Number(tid));
      return t ? teamLabel(t) : `队伍 #${tid}`;
    };
    const changeKindLabel = (kind) => {
      if (kind === "substitute") return "替补";
      if (kind === "less_one") return "少打";
      if (kind === "no_show") return "放鸽子";
      return kind || "未知";
    };
    const changesBox = el("div", { class: "ops-settlement-block" });
    changesBox.append(
      el("h4", { class: "ops-subhead" }, `已登记名单变更 / 放鸽子（${changes.length}）`),
    );
    if (!changes.length) {
      changesBox.append(el("p", { class: "muted" }, "尚无已登记的名单变更或放鸽子。"));
    } else {
      const matchList = bracketForCurrent() && Array.isArray(bracketForCurrent().matches)
        ? bracketForCurrent().matches
        : [];
      const list = el("ul", { class: "ops-plain-list" });
      for (const change of changes) {
        const kind = change.kind;
        const outText = nameOf(change.out_player_id);
        const inText =
          kind === "substitute"
            ? ` → 换上 ${nameOf(change.in_player_id)}`
            : kind === "less_one"
              ? "（少打一人）"
              : "";
        const actionText =
          kind === "no_show"
            ? `标记放鸽子：${outText}（不改变成员名单；如缺人请另登替补/少打）`
            : `换下 ${outText}${inText}`;
        const text = `#${change.seq ?? "—"} ${changeKindLabel(kind)} · ${teamNameOf(change.team_id)} · ${actionText}${change.note ? ` · 备注：${change.note}` : ""} · 登记 ${formatDateTimeOr(change.created_at)}`;
        list.append(el("li", null, text));
        if (kind === "substitute" || kind === "less_one") {
          const played = matchList.filter((m) => m && m.played_at);
          if (
            played.length &&
            change.created_at &&
            !played.some((m) => String(m.played_at) >= String(change.created_at))
          ) {
            list.append(
              el(
                "li",
                null,
                notice(
                  `⚠ 该${changeKindLabel(kind)}登记时间晚于已录入场次的 played_at，未作用于这些已打场次（已打完场次不追溯）。`,
                  "warning",
                ),
              ),
            );
          }
        }
      }
      changesBox.append(list);
      changesBox.append(
        el(
          "p",
          { class: "meta" },
          "名单变更仅对 created_at <= 场次 played_at 的场次生效；已打完场次不追溯。放鸽子不改变成员名单。",
        ),
      );
    }
    nodes.push(changesBox);
    ui.period.summaryHost.replaceChildren(...nodes);
  }

  function renderMatchesIfNeeded(forceRerender = false) {
    if (!ui.period || ui.period.periodId === null) return;
    const b = bracketForCurrent();
    const pp = periodPayloadForCurrent();
    const controls = periodControlsState(
      data.state,
      pp ? { period: pp } : null,
      b,
    );
    const matches = b ? orderedMatches(b) : [];
    const key = JSON.stringify({
      periodId: ui.period.periodId,
      status: pp ? pp.status : (data.state && data.state.current_period ? data.state.current_period.status : null),
      canEdit: controls.canEditMatch,
      bracketError: data.bracketError,
      bracketLoaded: Boolean(b),
      matches,
    });
    if (!forceRerender && key === ui.period.matchesKey) return;
    ui.period.matchesKey = key;

    if (!b) {
      if (data.bracketError) {
        const retry = button("重试", { class: "btn-ghost btn-small" });
        retry.addEventListener("click", () => {
          runLoad(() => loadPeriodData()).then(() => updatePollStatus());
        });
        ui.period.matchesHost.replaceChildren(
          el(
            "div",
            { class: "ops-inline-error" },
            notice(`加载对阵失败：${data.bracketError}`, "error"),
            retry,
          ),
        );
      } else {
        ui.period.matchesHost.replaceChildren(loadingView("加载对阵与赛果…"));
      }
      return;
    }
    if (!matches.length) {
      const status = pp ? pp.status : null;
      let hintText = "";
      if (["idle", "boarding"].includes(status)) {
        hintText = "本期尚未完成选人，对阵尚未生成（选人完成后自动生成半决赛 A、半决赛 B、决赛）。";
      } else if (status === "drafting") {
        hintText = "选人进行中，选人完成后自动生成对阵。";
      } else {
        hintText = "未获取到对阵数据；请刷新或前往公开对阵页查看。";
      }
      ui.period.matchesHost.replaceChildren(
        notice(hintText, "info"),
        el(
          "p",
          { class: "actions-row" },
          link("/draft", "前往选人页", { class: "btn btn-ghost" }),
          link("/bracket", "公开对阵页", { class: "btn btn-ghost" }),
        ),
      );
      return;
    }
    const cards = matches.map((match) => buildMatchCard(match, controls));
    ui.period.matchesHost.replaceChildren(...cards);
  }

  function buildMatchCard(match, controls) {
    const matchId = match.id;
    const draftKey = `match:${matchId}`;
    const server = {
      status: match.status || "pending",
      winner_team:
        match.winner_team !== null && match.winner_team !== undefined
          ? String(match.winner_team)
          : "",
      score_a:
        match.score_a !== null && match.score_a !== undefined ? String(match.score_a) : "",
      score_b:
        match.score_b !== null && match.score_b !== undefined ? String(match.score_b) : "",
      dota_match_id: match.dota_match_id || "",
      note: match.note || "",
      played_at: toDatetimeLocalValue(match.played_at),
    };
    const serverPlayedLocal = server.played_at;
    const draft = getDraft(draftKey) || server;
    const statusInfo = matchStatusInfo(match.status);
    const summary = el("div", { class: "ops-match-summary" });
    summary.append(
      el(
        "div",
        { class: "status-line" },
        el("strong", null, matchTitle(match)),
        el("span", { class: statusInfo.className }, statusInfo.label),
        el("span", { class: "badge" }, `比赛 #${matchId}`),
        match.winner_team !== null && match.winner_team !== undefined
          ? el(
              "span",
              { class: "badge badge-strong" },
              `胜者：${
                Number(match.winner_team) === Number(match.team_a)
                  ? matchSideLabel(match, "a")
                  : Number(match.winner_team) === Number(match.team_b)
                    ? matchSideLabel(match, "b")
                    : `队 #${match.winner_team}`
              }`,
            )
          : null,
      ),
      el(
        "p",
        { class: "ops-match-teams" },
        `${matchSideLabel(match, "a")}  vs  ${matchSideLabel(match, "b")}`,
      ),
    );
    const detailBits = [];
    const score = matchScoreText(match);
    if (score) detailBits.push(`比分 ${score}`);
    if (match.dota_match_id) detailBits.push(`Dota ID ${match.dota_match_id}`);
    if (match.played_at) detailBits.push(`比赛时间 ${formatDateTimeOr(match.played_at)}`);
    if (match.note) detailBits.push(`备注 ${match.note}`);
    if (detailBits.length) {
      summary.append(el("p", { class: "meta" }, detailBits.join(" · ")));
    }

    const serverTeams = [];
    if (match.team_a !== null && match.team_a !== undefined) {
      serverTeams.push({ value: match.team_a, label: matchSideLabel(match, "a") });
    }
    if (match.team_b !== null && match.team_b !== undefined) {
      serverTeams.push({ value: match.team_b, label: matchSideLabel(match, "b") });
    }
    const winnerSelect = el("select", { "aria-label": "胜者队伍" });
    fillSelect(
      winnerSelect,
      [{ value: "", label: serverTeams.length ? "— 请选择胜者队伍 —" : "— 本场两队尚未确定 —" }, ...serverTeams],
      draft.winner_team,
    );
    const scoreAInput = el("input", {
      type: "number",
      min: "0",
      step: "1",
      inputmode: "numeric",
      placeholder: "比分 A（可选）",
      value: draft.score_a,
    });
    const scoreBInput = el("input", {
      type: "number",
      min: "0",
      step: "1",
      inputmode: "numeric",
      placeholder: "比分 B（可选）",
      value: draft.score_b,
    });
    const dotaInput = el("input", {
      type: "text",
      maxlength: "64",
      placeholder: "Dota 比赛 ID（可选）",
      autocomplete: "off",
      value: draft.dota_match_id,
    });
    const noteInput = el("input", {
      type: "text",
      maxlength: "500",
      placeholder: "备注（可选）",
      autocomplete: "off",
      value: draft.note,
    });
    const playedInput = el("input", {
      type: "datetime-local",
      step: "1",
      value: draft.played_at,
    });
    const statusSelect = el("select", { "aria-label": "比赛状态" });
    fillSelect(statusSelect, OPS_MATCH_STATUS_OPTIONS, draft.status);
    const fieldsMap = {
      status: field("状态", statusSelect, {
        hint: "done/forfeit 必须选胜者；pending/void 会清空胜者、比分与 played_at。",
      }),
      winner_team: field("胜者队伍", winnerSelect, {
        hint: serverTeams.length
          ? "必须是本场参赛队伍之一；半决赛保存后自动回填决赛队伍。"
          : "本场两队尚未确定（决赛需先完成两场半决赛）。",
      }),
      score_a: field("比分 A（可选）", scoreAInput),
      score_b: field("比分 B（可选）", scoreBInput),
      dota_match_id: field("Dota 比赛 ID（可选）", dotaInput, { hint: "≤64 字符。" }),
      note: field("备注（可选）", noteInput, { hint: "≤500 字。" }),
      played_at: field("比赛时间 played_at（可选）", playedInput, {
        hint: "未填则保留原记录时间或使用当前时间；若本期已登记缺人/替补，首次录入结果时必须填写（服务端校验）。允许窗口：选人完成前 7 天至当前时间 +5 分钟。名单变更仅对 played_at 晚于登记时间的场次生效。",
      }),
    };
    const formMsg = messageArea();
    const submitBtn = el("button", { type: "submit", class: "btn btn-primary" }, "保存赛果");
    const form = el(
      "form",
      { class: "ops-form ops-match-form", noValidate: true },
      fieldsMap.status,
      fieldsMap.winner_team,
      el("div", { class: "ops-grid-2" }, fieldsMap.score_a, fieldsMap.score_b),
      fieldsMap.dota_match_id,
      fieldsMap.note,
      fieldsMap.played_at,
      el("div", { class: "form-actions" }, submitBtn),
      formMsg.node,
    );
    bindDraft(statusSelect, draftKey, server, "status", "change");
    bindDraft(winnerSelect, draftKey, server, "winner_team", "change");
    bindDraft(scoreAInput, draftKey, server, "score_a");
    bindDraft(scoreBInput, draftKey, server, "score_b");
    bindDraft(dotaInput, draftKey, server, "dota_match_id");
    bindDraft(noteInput, draftKey, server, "note");
    bindDraft(playedInput, draftKey, server, "played_at");
    const syncFields = () => {
      const isResult = statusSelect.value === "done" || statusSelect.value === "forfeit";
      winnerSelect.disabled = !isResult;
      scoreAInput.disabled = !isResult;
      scoreBInput.disabled = !isResult;
      playedInput.disabled = !isResult;
    };
    statusSelect.addEventListener("change", syncFields);
    syncFields();
    const control = createSubmitHandler(
      runtime,
      form,
      submitBtn,
      "保存赛果",
      async () => {
        formMsg.clear();
        clearFieldErrors(fieldsMap);
        const res = buildMatchResultPayload({
          status: statusSelect.value,
          winner_team: winnerSelect.value,
          score_a: scoreAInput.value,
          score_b: scoreBInput.value,
          dota_match_id: dotaInput.value,
          note: noteInput.value,
          // 未改动现有 played_at 时省略字段，由服务端保留原始精确时间。
          played_at:
            playedInput.value === serverPlayedLocal ? "" : playedInput.value,
        });
        if (!res.ok) {
          applyFieldErrors(fieldsMap, res.errors);
          formMsg.show("请检查标红的输入项。", "error");
          return;
        }
        try {
          const response = await api.post(OPS_API.matchResult(matchId), res.payload);
          ui.drafts.delete(draftKey);
          reportActionSuccess(ui.period.matchesMsg, matchResultMessage(response));
          await refreshAll();
        } catch (err) {
          reportActionError(runtime, err, formMsg);
        }
      },
      () => {
        if (!controls.canEditMatch) {
          formMsg.show(
            "仅选人完成（drafted）、本期未结算且赛季未结束时可录入/修改赛果。",
            "error",
          );
          return false;
        }
        return true;
      },
    );
    control.setEnabled(controls.canEditMatch);
    const editNotice = controls.canEditMatch
      ? null
      : el(
          "p",
          { class: "meta" },
          "当前期次不可修改赛果（需 drafted 且未结算、赛季未结束）。",
        );

    const open =
      Boolean(getDraft(draftKey)) ||
      (match.status === "pending" &&
        match.team_a !== null &&
        match.team_a !== undefined &&
        match.team_b !== null &&
        match.team_b !== undefined &&
        controls.canEditMatch);
    const details = el(
      "details",
      { class: "ops-details ops-match-edit", open },
      el("summary", null, "录入 / 修改赛果"),
      editNotice,
      form,
    );
    return el("article", { class: "ops-match-card" }, summary, details);
  }

  function renderSettlementResult(result) {
    if (!ui.period || !ui.period.settle) return;
    const host = ui.period.settle.host;
    if (!result) {
      host.replaceChildren();
      return;
    }
    const s = summarizeSettlementResult(result);
    const wrap = el("div", { class: "ops-settlement" });
    wrap.append(el("h4", { class: "subhead" }, s.title));
    wrap.append(
      el(
        "div",
        { class: "status-line" },
        el("span", { class: "badge badge-strong" }, `第 ${s.periodNo ?? "—"} 期`),
        el("span", { class: `badge status-${s.status || "none"}` }, `期次：${periodStatusLabel(s.status)}`),
        el("span", { class: `badge status-${s.seasonStatus || "none"}` }, `赛季：${seasonStatusLabel(s.seasonStatus)}`),
        s.isPreview
          ? el("span", { class: "badge badge-warn" }, "仅预演 · 未写入")
          : s.alreadySettled
            ? el("span", { class: "badge badge-muted" }, "幂等快照")
            : el("span", { class: "badge badge-mine" }, "已落库"),
      ),
    );
    const metaBits = [];
    if (s.settledAt) metaBits.push(`结算时间：${formatDateTimeOr(s.settledAt)}`);
    if (s.confirmedBy) metaBits.push(`操作人：${s.confirmedBy}`);
    if (s.seasonFinished) metaBits.push("本期为最后一期（结算后赛季结束）");
    if (metaBits.length) wrap.append(el("p", { class: "meta" }, metaBits.join(" · ")));
    for (const warning of s.warnings) {
      wrap.append(notice(warning, s.isPreview ? "warning" : "info"));
    }
    const countsGrid = el("div", { class: "ops-kv-grid" });
    for (const item of s.counts) countsGrid.append(kvTile(item.label, item.value));
    wrap.append(countsGrid);

    const finalistsBox = el("div", { class: "ops-settlement-block" });
    finalistsBox.append(el("h5", { class: "ops-subhead" }, "决赛与冠军"));
    finalistsBox.append(
      el(
        "p",
        { class: "meta" },
        `冠军：${s.championLabel || "—"} · 决赛双方：${s.finalTeamA ? teamLabel(s.finalTeamA) : "待定"} vs ${s.finalTeamB ? teamLabel(s.finalTeamB) : "待定"}`,
      ),
    );
    wrap.append(finalistsBox);

    const matchesBox = el("div", { class: "ops-settlement-block" });
    matchesBox.append(el("h5", { class: "ops-subhead" }, `对局（${s.matches.length}）`));
    if (!s.matches.length) {
      matchesBox.append(el("p", { class: "muted" }, "无对局明细。"));
    } else {
      const list = el("ul", { class: "ops-plain-list" });
      for (const match of s.matches) {
        list.append(
          el(
            "li",
            null,
            `${match.title}：${match.sideA} vs ${match.sideB} · ${match.statusLabel}${match.score ? ` · 比分 ${match.score}` : ""}${match.winnerLabel ? ` · 胜者 ${match.winnerLabel}` : ""}`,
          ),
        );
      }
      matchesBox.append(list);
    }
    wrap.append(matchesBox);

    const previewChanges = Array.isArray(result.roster_changes)
      ? result.roster_changes
      : result.snapshot && Array.isArray(result.snapshot.roster_changes)
        ? result.snapshot.roster_changes
        : [];
    if (previewChanges.length) {
      const changesBox = el("div", { class: "ops-settlement-block" });
      changesBox.append(
        el("h5", { class: "ops-subhead" }, `已登记名单变更（${previewChanges.length}）`),
      );
      const list = el("ul", { class: "ops-plain-list" });
      for (const change of previewChanges) {
        const kindLabel =
          change.kind === "substitute"
            ? "替补"
            : change.kind === "less_one"
              ? "少打"
              : change.kind === "no_show"
                ? "标记放鸽子"
                : change.kind;
        const detail =
          change.kind === "no_show"
            ? `玩家 #${change.out_player_id}（不改变成员名单，仍需另登缺人）`
            : `换下 #${change.out_player_id}${
                change.kind === "substitute" ? ` → 换上 #${change.in_player_id}` : ""
              }`;
        list.append(
          el(
            "li",
            null,
            `#${change.seq ?? "—"} ${kindLabel} · 队 #${change.team_id} · ${detail}${
              change.note ? ` · 备注：${change.note}` : ""
            }`,
          ),
        );
      }
      changesBox.append(list);
      wrap.append(changesBox);
    }

    const membersBox = el("div", { class: "ops-settlement-block" });
    membersBox.append(el("h5", { class: "ops-subhead" }, `各场参赛成员（${s.members.length}）`));
    if (!s.members.length) {
      membersBox.append(el("p", { class: "muted" }, "无成员明细。"));
    } else {
      for (const entry of s.members) {
        const teamLines = entry.teams.map(
          (team) => `${team.label}（${team.count} 人${team.names.length ? `：${team.names.join("、")}` : ""}）`,
        );
        membersBox.append(
          el("p", { class: "meta" }, `${entry.title}：${teamLines.join("；") || "—"}`),
        );
      }
    }
    wrap.append(membersBox);

    const titlesBox = el("div", { class: "ops-settlement-block" });
    titlesBox.append(el("h5", { class: "ops-subhead" }, `称号事件统计（${s.titles.length} 类）`));
    if (!s.titles.length) {
      titlesBox.append(el("p", { class: "muted" }, "无称号事件明细。"));
    } else {
      const list = el("ul", { class: "ops-plain-list" });
      for (const item of s.titles) {
        list.append(
          el(
            "li",
            null,
            `${item.name} × ${item.count}（${item.deltaLabel}）${item.code ? ` [${item.code}]` : ""}`,
          ),
        );
      }
      titlesBox.append(list);
    }
    titlesBox.append(
      el(
        "p",
        { class: "meta" },
        `老六/错付一次性事件：${s.onceMixed.qualified ? "已触发" : "未触发"}${s.onceMixed.eventCount ? ` · ${s.onceMixed.eventCount} 条` : ""}${s.onceMixed.inserted !== null ? ` · 本次写入 ${s.onceMixed.inserted}` : ""}`,
      ),
    );
    wrap.append(titlesBox);
    host.replaceChildren(wrap);
  }

  function renderPeriodSection() {
    const s = data.state || {};
    const livePeriod =
      (data.period && data.period.period) || s.current_period || null;
    const periodExists = Boolean(s.current_period || (data.period && data.period.period));
    if (!periodExists) {
      if (!ui.period || ui.period.periodId !== null) {
        if (ui.period && ui.period.settle && typeof ui.period.settle.closeShare === "function") {
          ui.period.settle.closeShare();
        }
        periodHost.replaceChildren(
          sectionHeading("本期赛务", "当前没有期次。"),
          card(
            null,
            notice("尚未开启期次。请先在「赛季流转」中点击「开启下一期」。", "info"),
            el(
              "p",
              { class: "actions-row" },
              el("a", { href: "#ops-season", class: "btn btn-ghost" }, "前往赛季流转"),
            ),
          ),
        );
        ui.period = { periodId: null };
      }
      return;
    }
    const periodId = s.current_period ? s.current_period.id : livePeriod.id;
    if (!ui.period || Number(ui.period.periodId) !== Number(periodId)) {
      if (ui.period && ui.period.settle && typeof ui.period.settle.closeShare === "function") {
        ui.period.settle.closeShare();
      }
      buildPeriodUI(periodId);
    }
    renderPeriodSummary();
    syncPeriodForms();
    renderMatchesIfNeeded();
    // top-level period payload error (e.g. /api/period failed while bracket ok)
    if (data.periodError && ui.period.summaryHost) {
      // renderPeriodSummary already shows periodError when present
    }
  }

  function syncPeriodForms() {
    if (!ui.period || ui.period.periodId === null) return;
    const pp = periodPayloadForCurrent();
    const b = bracketForCurrent();
    const controls = periodControlsState(
      data.state,
      pp ? { period: pp } : null,
      b,
    );
    const status = pp ? pp.status : data.state && data.state.current_period ? data.state.current_period.status : null;
    const teams = controls.teams;

    // roster change form
    const roster = ui.period.roster;
    const teamOptions = [
      { value: "", label: teams.length ? "— 请选择队伍 —" : "— 暂无队伍（需先完成选人）—" },
      ...teams.map((team) => ({
        value: team.team_id,
        label: `${teamLabel(team)}（队 #${team.team_id}）`,
      })),
    ];
    fillSelect(roster.teamSelect, teamOptions, roster.teamSelect.value);
    syncRosterMembers();
    roster.control.setEnabled(controls.canRosterChange);
    roster.hint.textContent = controls.canRosterChange
      ? "仅选人完成（drafted）、本期未结算且赛季未结束时可登记。"
      : `仅选人完成（drafted）、本期未结算且赛季未结束时可登记（当前期次：${periodStatusLabel(status)}）。`;

    // no-show form
    const ns = ui.period.noShow;
    fillSelect(ns.teamSelect, teamOptions, ns.teamSelect.value);
    syncNoShowMembers();
    ns.control.setEnabled(controls.canNoShow);
    ns.hint.textContent = controls.canNoShow
      ? "仅选人开始后（drafting/drafted）可登记；在任话事人放鸽子会记 -7（每季一次）。"
      : `仅选人开始后（drafting/drafted）、本期未结算且赛季未结束时可以登记放鸽子（当前期次：${periodStatusLabel(status)}）。`;

    // settlement
    const settle = ui.period.settle;
    setStageEnabled(settle.previewBtn, controls.canPreviewSettle);
    setStageEnabled(settle.confirmBtn, controls.canConfirmSettle);
    setStageEnabled(settle.sharePosterBtn, status === "settled");
    if (settle.shareReportHost) {
      const reportMatches = (b && Array.isArray(b.matches) ? b.matches : []).filter(
        (m) => m && ["done", "forfeit"].includes(m.status),
      );
      const matchKey = reportMatches
        .map((m) => [m.id, m.status, m.winner_team, m.score_a, m.score_b].join(":"))
        .join("|");
      if (settle.shareMatchesKey !== matchKey) {
        settle.shareMatchesKey = matchKey;
        settle.shareReportHost.replaceChildren(
          ...reportMatches.map((match) =>
            button(`生成 ${matchTitle(match)} 战报图片`, {
              class: "btn-ghost btn-small",
              onclick: () => settle.generateReportShare(match),
            }),
          ),
        );
        if (!reportMatches.length) {
          settle.shareReportHost.append(
            el("span", { class: "meta" }, "尚无已录入赛果（done/forfeit）的场次，录入后可生成战报图片。"),
          );
        }
      }
    }
    if (!controls.canConfirmSettle) {
      if (status === "settled") {
        settle.confirmBtn.textContent = "本期已结算";
      } else {
        settle.confirmBtn.textContent = "确认结算并落库";
      }
    } else {
      settle.confirmBtn.textContent = "确认结算并落库";
    }
    // keep dataset idle label consistent for busy restore
    settle.confirmBtn.dataset.idleLabel =
      status === "settled" ? "本期已结算" : "确认结算并落库";
    if (controls.canConfirmSettle) {
      settle.settleHint.textContent =
        "可先「预演结算」查看明细，再「确认结算并落库」；落库后不可撤销。";
    } else if (status === "settled") {
      settle.settleHint.textContent = "本期已结算：可点「预演结算」查看已保存的结算快照（幂等）。";
    } else if (controls.terminal) {
      settle.settleHint.textContent = "赛季已结束或提前终止，不能结算本期。";
    } else {
      settle.settleHint.textContent = `仅选人完成（drafted）且赛季未结束时可确认结算（当前期次：${periodStatusLabel(status)}）。`;
    }
    if (
      settle.previewResult &&
      settle.previewResult.preview &&
      !settle.previewResult.confirmed &&
      !settle.previewResult.already_settled
    ) {
      const currentKey = periodFingerprint();
      if (currentKey !== settle.previewKey) {
        settle.previewResult = null;
        settle.previewKey = "";
        renderSettlementResult(null);
        settle.msg.show("期次或赛果数据已变化，原结算预演已失效，请重新预演。", "warning");
      }
    }
  }

  // =========================================================================
  // Audit section
  // =========================================================================
  function buildAuditSection() {
    auditHost.replaceChildren(
      sectionHeading(
        "审计日志",
        "最新 100 条审计记录（newest first）。payload 已由服务端脱敏（不含密码、Token、Steam 好友代码或图片字节）。",
      ),
    );
    const cardNode = el("section", { class: "card ops-card" });
    const refreshBtn = button("刷新审计日志", { class: "btn-ghost btn-small" });
    const msg = messageArea();
    const listHost = el("div");
    cardNode.append(
      el("div", { class: "ops-filter-bar" }, refreshBtn),
      msg.node,
      listHost,
    );
    auditHost.append(cardNode);
    ui.audit = { refreshBtn, msg, listHost };
    refreshBtn.addEventListener("click", () => {
      runButtonAction(
        runtime,
        refreshBtn,
        "刷新审计日志",
        async () => {
          const result = await runLoad(() => loadAudit());
          if (result && !result.ok && !result.auth) showToast(result.error, "error");
          else if (result && result.ok) showToast("审计日志已刷新", "ok");
        },
        "刷新中…",
      );
    });
  }

  function renderAudit() {
    if (!ui.audit) return;
    const state = data.audit;
    const nodes = [];
    if (state.loading && !state.items.length) {
      nodes.push(loadingView("加载审计日志…"));
    }
    if (state.error) {
      const retryBtn = button("重试", { class: "btn-ghost btn-small" });
      retryBtn.addEventListener("click", () => {
        runLoad(() => loadAudit()).then(() => updatePollStatus());
      });
      nodes.push(
        el(
          "div",
          { class: "ops-inline-error" },
          notice(`加载审计日志失败：${state.error}`, "error"),
          retryBtn,
        ),
      );
    }
    if (!state.loading && state.loaded && !state.error && !state.items.length) {
      nodes.push(el("p", { class: "muted" }, "暂无审计记录。"));
    }
    const items = sortAuditItems(state.items);
    for (const item of items) {
      const payload = formatAuditPayload(item.payload);
      nodes.push(
        el(
          "article",
          { class: "ops-audit-item" },
          el(
            "div",
            { class: "ops-audit-head" },
            el("span", { class: "meta" }, formatDateTimeOr(item.created_at)),
            el("strong", null, auditActionLabel(item.action)),
            el("span", { class: "badge" }, auditActorLabel(item)),
            el("span", { class: "badge badge-muted" }, auditTargetLabel(item)),
            el("span", { class: "meta mono ops-audit-action" }, item.action || ""),
          ),
          el(
            "details",
            { class: "ops-details" },
            el("summary", null, "查看 payload"),
            el("pre", { class: "ops-audit-json" }, payload),
          ),
        ),
      );
    }
    ui.audit.listHost.replaceChildren(...nodes);
  }

  // =========================================================================
  // Build sections + topbar wiring
  // =========================================================================
  buildSeasonSection();
  buildPlayersSection();
  buildDisputesSection();
  buildReportsSection();
  buildAuditSection();

  refreshBtn.addEventListener("click", () => {
    runButtonAction(
      runtime,
      refreshBtn,
      "刷新数据",
      async () => {
        globalMsg.clear();
        await refreshAll({ manual: true });
      },
      "刷新中…",
    );
  });

  async function handleLogout(all) {
    if (all) {
      const ok = await showConfirm(runtime, {
        title: "全部登出",
        message: "将清除全部运营台会话（包括其他设备上的登录），并退出当前登录。",
        details: ["已登录的其他运营设备将需要重新输入运营口令。"],
        confirmLabel: "全部登出",
        danger: true,
      });
      if (!ok) return;
    }
    const btn = all ? logoutAllBtn : logoutBtn;
    const idleLabel = all ? "全部登出" : "退出登录";
    await runButtonAction(
      runtime,
      btn,
      idleLabel,
      async () => {
        globalMsg.clear();
        try {
          const res = await api.post(all ? OPS_API.logoutAll : OPS_API.logout, {});
          const text = all
            ? `已清除全部运营会话（${res.cleared_count ?? 0} 个）。`
            : "已退出运营台登录。";
          mountLogin(view, ctx, runtime, { message: text, kind: "ok" });
        } catch (err) {
          if (isOpsAuthError(err)) {
            mountLogin(view, ctx, runtime, {
              message: all ? "已清除全部运营会话。" : "已退出运营台登录。",
              kind: "ok",
            });
            return;
          }
          reportActionError(runtime, err, globalMsg);
        }
      },
      all ? "登出中…" : "退出中…",
    );
  }
  logoutBtn.addEventListener("click", () => handleLogout(false));
  logoutAllBtn.addEventListener("click", () => handleLogout(true));

  // Initial sync + async auxiliary loads
  renderDashboard();
  syncSeason();
  syncPlayers();
  renderPeriodSection();
  syncDisputeFilters();
  renderDisputes();
  syncReportFilters();
  renderReports();
  renderAudit();

  runtime.timer = setInterval(() => {
    if (typeof document !== "undefined" && document.hidden) return;
    pollRefresh();
  }, OPS_POLL_MS);
  runtime.poll = pollRefresh;
  runtime.lastPollAt = Date.now();

  (async () => {
    const results = await Promise.all([
      runLoad(() => loadPeriodData()),
      runLoad(() => loadDisputes()),
      runLoad(() => loadReports()),
      runLoad(() => loadAudit()),
    ]);
    if (runtime.stopped || runtime.mode !== "console") return;
    const firstError = results.find((item) => !item.ok && !item.auth);
    data.lastRefreshedAt = Date.now();
    updatePollStatus(firstError ? firstError.error : "");
  })();
}
