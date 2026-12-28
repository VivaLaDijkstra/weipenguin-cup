// 分数公示与异议 `/scoreboard`：
// - 未公示（signup 等）：只显示阶段与报名人数，不暴露名单 / MMR；
// - 已公示：公开名单（昵称 / MMR / SP / 位置 / 介绍，永不展示 Steam 好友代码）；
// - score_public 且已登录：分数异议（上传截图）、举报（小号/借号、冒充、其他）、
//   我提的异议 / 举报、被举报提示与一次性说明、被异议申诉（若后端提供 disputes_against_me）。

import { el } from "../dom.js";
import { hubPageHeader, hubNav, standingsHubStatuses } from "../hub-nav.js";
import { stageNextStep } from "../next-step.js";
import { api, ApiError, errorMessage } from "../api.js";
import {
  button,
  card,
  field,
  link,
  loadErrorNode,
  skeletonView,
  messageArea,
  notice,
  pageHeading,
  setFieldError,
} from "../components.js";
import {
  REPORT_KINDS,
  disputeStatusLabel,
  formatDateTimeOr,
  formatPositions,
  formatRemaining,
  reportKindLabel,
  reportStatusLabel,
  resolutionActionLabel,
  seasonStatusLabel,
} from "../format.js";
import {
  clean,
  firstErrorMessage,
  validateDisputeForm,
  validateOptionalAttachmentForm,
  validateReportForm,
} from "../validation.js";
import {
  disputeResultMessage,
  extractedSummary,
  normalizeDisputesAgainstMe,
} from "../scoreboard-utils.js";

export async function renderScoreboard(view, ctx) {
  view.replaceChildren(skeletonView("list"));

  let payload;
  try {
    payload = await api.get("/api/scoreboard");
  } catch (err) {
    view.replaceChildren(loadErrorNode(err, () => ctx.reload()));
    return;
  }
  let standingsSummary = null;
  try {
    standingsSummary = await api.get("/api/standings?period=all");
  } catch (_err) {
    standingsSummary = null;
  }

  const loggedIn = Boolean(ctx.session.player);
  const myId = loggedIn ? Number(ctx.session.player.player_id) : null;
  let myDisputes = [];
  let disputesError = "";

  if (loggedIn) {
    try {
      const res = await api.get("/api/score-disputes/mine");
      myDisputes = Array.isArray(res && res.items) ? res.items : [];
    } catch (err) {
      if (!(err instanceof ApiError && (err.status === 401 || err.status === 403))) {
        disputesError = errorMessage(err);
      }
    }
  }

  const statedLocally = new Set();
  const appealedLocally = new Set();
  const statementDrafts = new Map();
  const appealDrafts = new Map();
  let forms = null;
  let noticesKey = "";
  let mineKey = "";
  let summaryLockP = null;
  let summaryCountEl = null;
  let playersCardNode = null;

  function restoreFileInput(input, file) {
    if (!file) return;
    try {
      const dt = new DataTransfer();
      dt.items.add(file);
      input.files = dt.files;
    } catch (_err) {
      /* 浏览器不支持时保留文字草稿即可 */
    }
  }

  function wireDraft(map, id, noteInput, fileInput) {
    let draft = map.get(id);
    if (!draft) {
      draft = { note: "", file: null };
      map.set(id, draft);
    }
    noteInput.value = draft.note || "";
    if (draft.file) restoreFileInput(fileInput, draft.file);
    noteInput.addEventListener("input", () => {
      draft.note = noteInput.value;
    });
    fileInput.addEventListener("change", () => {
      draft.file = fileInput.files && fileInput.files[0] ? fileInput.files[0] : null;
    });
  }

  const hub = hubNav(
    "standings",
    "scoreboard",
    standingsHubStatuses(payload ? payload.status : null, standingsSummary, payload && Array.isArray(payload.players) ? payload.players.length : null),
  );
  const heading = hubPageHeader({
    title: "分数公示与异议",
    subtitle: "公开昵称 / MMR / SP / 位置 / 简介；Steam 好友代码永不公开",
    rule: "报名截止后公示 24 小时：公开昵称 / MMR / SP / 常打位置 / 自我介绍；Steam 好友代码永不公开。公示期内可提分数异议/举报，到期自动锁定。",
    nav: hub,
  });
  const noticesHost = el("div");
  const contentHost = el("div");
  const mineHost = el("div");
  view.replaceChildren(heading, noticesHost, contentHost, mineHost);

  // -------------------------------------------------------------------------
  // 状态 + 名单 + 反馈表单
  // -------------------------------------------------------------------------
  function summaryCountValue(p) {
    const count = Number(p.signup_count);
    if (Number.isFinite(count)) return count;
    return Array.isArray(p.players) ? p.players.length : 0;
  }

  function summaryLockText(p) {
    const remainingMs = Number(p.score_lock_remaining_ms);
    const remaining =
      Number.isFinite(remainingMs) && remainingMs > 0
        ? `（剩余 ${formatRemaining(remainingMs)}）`
        : "（即将锁定）";
    return `分数公示中：截止 ${formatDateTimeOr(p.score_lock_at)}${remaining}`;
  }

  function syncSummaryClock() {
    if (summaryLockP && payload.score_public === true) {
      summaryLockP.textContent = summaryLockText(payload);
    }
  }

  function syncSummaryCount() {
    if (summaryCountEl) summaryCountEl.textContent = `名单人数：${summaryCountValue(payload)}`;
  }

  function syncFormTargets() {
    if (!forms) return;
    const others = (payload.players || []).filter((p) => Number(p.player_id) !== myId);
    const validIds = new Set(others.map((p) => String(p.player_id)));
    const syncOne = (select, placeholder, fieldNode, msgArea, label) => {
      if (!select) return;
      const previous = select.value;
      const options = [el("option", { value: "" }, placeholder)];
      for (const p of others) {
        options.push(el("option", { value: String(p.player_id) }, p.nickname || `玩家 #${p.player_id}`));
      }
      select.replaceChildren(...options);
      if (previous && validIds.has(previous)) {
        select.value = previous;
        if (fieldNode) setFieldError(fieldNode, "");
      } else {
        select.value = "";
        if (previous) {
          if (fieldNode) setFieldError(fieldNode, "该玩家已不在公示名单，请重新选择");
          if (msgArea) {
            msgArea.show(`你选择的${label}目标已不在公示名单，已清空选择；备注/截图草稿已保留。`, "warning");
          }
        }
      }
    };
    syncOne(forms.disputeSelect, "请选择要异议的玩家", forms.disputeTargetField, forms.disputeMsg, "异议");
    syncOne(forms.reportSelect, "请选择要举报的玩家", forms.reportTargetField, forms.reportMsg, "举报");
  }

  function buildSummaryCard() {
    const summary = card(null);
    summary.append(
      el(
        "div",
        { class: "status-line" },
        el("span", { class: `badge status-${payload.status || "none"}` }, seasonStatusLabel(payload.status)),
        (summaryCountEl = el("span", null, `名单人数：${summaryCountValue(payload)}`)),
      ),
    );
    if (payload.score_public) {
      summaryLockP = el("p", null, summaryLockText(payload));
      summary.append(summaryLockP);
      if (payload.new_feedback_open === true) {
        summary.append(
          notice(
            "公示期内，报名者可对任一报名者提交分数异议（需上传天梯分截图，运营确认后才更正）或举报违规（疑似小号 / 借号、冒充他人等，转运营人工核实）。分数异议与举报分别计算：各自每人每天最多 3 条，同一目标每天只受理第一条；不能对自己提交。",
            "info",
          ),
        );
      } else {
        summary.append(
          notice(
            "新建分数异议 / 举报的入口已截止（公示期顺延仅用于处理已提交的记录）；已提交的异议仍可申诉、被举报者仍可提交说明。",
            "warning",
          ),
        );
      }
    } else if (payload.score_locked) {
      summary.append(
        el(
          "p",
          null,
          `分数已锁定${payload.score_lock_at ? `（${formatDateTimeOr(payload.score_lock_at)} 截止）` : ""}，不再接受分数异议、举报或 MMR 更正。`,
        ),
      );
    } else {
      summary.append(el("p", null, `当前阶段：${seasonStatusLabel(payload.status)}`));
    }
    return summary;
  }

  function buildFeedbackForms() {
    const others = (payload.players || []).filter((p) => Number(p.player_id) !== myId);

    // ---- 分数异议 ----
    const disputeSelect = el("select", { id: "dispute-target", name: "target_player_id", "aria-label": "异议目标玩家" });
    disputeSelect.append(el("option", { value: "" }, "请选择要异议的玩家"));
    for (const p of others) {
      disputeSelect.append(
        el("option", { value: String(p.player_id) }, p.nickname || `玩家 #${p.player_id}`),
      );
    }
    const disputeFile = el("input", { id: "dispute-image", type: "file", name: "image", accept: "image/jpeg,image/png" });
    const disputeNote = el("textarea", { id: "dispute-note", name: "note", rows: "2", maxlength: "200", placeholder: "补充说明（可选，≤200 字）" });
    const disputeTargetField = field("目标玩家", disputeSelect);
    const disputeImageField = field("天梯分截图（必填）", disputeFile, {
      hint: "仅支持 jpg / png，≤2MB；截图仅你与运营可见，不入任何公开接口。",
    });
    const disputeNoteField = field("备注（可选）", disputeNote, { hint: "≤200 字。" });
    const disputeMsg = messageArea();
    const disputeSubmit = button("提交分数异议", { class: "btn-primary" });
    const disputeCard = card(
      "提交分数异议",
      notice(
        "截图会先经视觉自动初审：昵称匹配且分数与公示不一致 → 待运营人工确认（不会自动改分）；一致 → 自动驳回；拿不准 / 昵称对不上 → 转运营人工复核。",
        "info",
      ),
      disputeTargetField,
      disputeImageField,
      disputeNoteField,
      disputeMsg.node,
      el("div", { class: "form-actions" }, disputeSubmit),
    );

    let disputeBusy = false;
    disputeSubmit.addEventListener("click", async () => {
      if (disputeBusy) return;
      disputeMsg.clear();
      const file = disputeFile.files && disputeFile.files[0] ? disputeFile.files[0] : null;
      const raw = { target_player_id: disputeSelect.value, image: file, note: disputeNote.value };
      const errors = validateDisputeForm(raw);
      setFieldError(disputeTargetField, errors.target_player_id || "");
      setFieldError(disputeImageField, errors.image || "");
      setFieldError(disputeNoteField, errors.note || "");
      const first = firstErrorMessage(errors);
      if (first) {
        disputeMsg.show(first, "error");
        return;
      }
      const fd = new FormData();
      fd.append("target_player_id", String(raw.target_player_id));
      fd.append("image", file);
      const cleanedNote = clean(raw.note);
      if (cleanedNote) fd.append("note", cleanedNote);
      disputeBusy = true;
      disputeSubmit.disabled = true;
      disputeSubmit.textContent = "提交中…";
      try {
        const res = await api.postForm("/api/score-disputes", fd);
        let text = disputeResultMessage(res && res.status);
        const summary = extractedSummary(res && res.extracted);
        if (summary) text += ` 识别结果：${summary}。`;
        disputeMsg.show(text, res && res.status === "auto_rejected" ? "info" : "ok");
        disputeSelect.value = "";
        disputeFile.value = "";
        disputeNote.value = "";
        await refreshLists();
      } catch (err) {
        disputeMsg.show(errorMessage(err), "error");
      } finally {
        disputeBusy = false;
        disputeSubmit.disabled = false;
        disputeSubmit.textContent = "提交分数异议";
      }
    });

    // ---- 举报 ----
    const reportSelect = el("select", { id: "report-target", name: "target_player_id", "aria-label": "举报目标玩家" });
    reportSelect.append(el("option", { value: "" }, "请选择要举报的玩家"));
    for (const p of others) {
      reportSelect.append(
        el("option", { value: String(p.player_id) }, p.nickname || `玩家 #${p.player_id}`),
      );
    }
    const reportKind = el("select", { id: "report-kind", name: "kind", "aria-label": "举报类型" });
    reportKind.append(el("option", { value: "" }, "请选择举报类型"));
    for (const item of REPORT_KINDS) {
      reportKind.append(el("option", { value: item.value }, item.label));
    }
    const reportNote = el("textarea", { id: "report-note", name: "note", rows: "3", maxlength: "200", placeholder: "请描述具体情况（必填，≤200 字）" });
    const reportFile = el("input", { id: "report-image", type: "file", name: "image", accept: "image/jpeg,image/png" });
    const reportTargetField = field("目标玩家", reportSelect);
    const reportKindField = field("举报类型", reportKind);
    const reportNoteField = field("举报说明（必填）", reportNote, { hint: "≤200 字。" });
    const reportImageField = field("截图（可选）", reportFile, {
      hint: "jpg / png，≤2MB；仅你、被举报者本人与运营可见。",
    });
    const reportMsg = messageArea();
    const reportSubmit = button("提交举报", { class: "btn-primary btn-danger" });
    const reportCard = card(
      "提交举报",
      notice(
        "举报不走自动判定，一律转运营人工核实。举报人身份不公开；举报内容仅你、被举报者本人与运营可见。",
        "info",
      ),
      reportTargetField,
      reportKindField,
      reportNoteField,
      reportImageField,
      reportMsg.node,
      el("div", { class: "form-actions" }, reportSubmit),
    );

    let reportBusy = false;
    reportSubmit.addEventListener("click", async () => {
      if (reportBusy) return;
      reportMsg.clear();
      const file = reportFile.files && reportFile.files[0] ? reportFile.files[0] : null;
      const raw = {
        target_player_id: reportSelect.value,
        kind: reportKind.value,
        note: reportNote.value,
        image: file,
      };
      const errors = validateReportForm(raw);
      setFieldError(reportTargetField, errors.target_player_id || "");
      setFieldError(reportKindField, errors.kind || "");
      setFieldError(reportNoteField, errors.note || "");
      setFieldError(reportImageField, errors.image || "");
      const first = firstErrorMessage(errors);
      if (first) {
        reportMsg.show(first, "error");
        return;
      }
      const fd = new FormData();
      fd.append("target_player_id", String(raw.target_player_id));
      fd.append("kind", raw.kind);
      fd.append("note", clean(raw.note));
      if (file) fd.append("image", file);
      reportBusy = true;
      reportSubmit.disabled = true;
      reportSubmit.textContent = "提交中…";
      try {
        await api.postForm("/api/player-reports", fd);
        reportMsg.show("举报已提交，等待运营人工核实。", "ok");
        reportSelect.value = "";
        reportKind.value = "";
        reportNote.value = "";
        reportFile.value = "";
        await refreshLists();
      } catch (err) {
        reportMsg.show(errorMessage(err), "error");
      } finally {
        reportBusy = false;
        reportSubmit.disabled = false;
        reportSubmit.textContent = "提交举报";
      }
    });

    function focusTarget(kind, playerId) {
      const isDispute = kind === "dispute";
      const select = isDispute ? disputeSelect : reportSelect;
      const targetCard = isDispute ? disputeCard : reportCard;
      select.value = String(playerId);
      targetCard.classList.add("attention");
      if (typeof targetCard.scrollIntoView === "function") {
        targetCard.scrollIntoView({ behavior: "smooth", block: "start" });
      }
      setTimeout(() => targetCard.classList.remove("attention"), 1500);
    }

    return {
      disputeCard,
      reportCard,
      disputeSelect,
      reportSelect,
      disputeTargetField,
      reportTargetField,
      disputeMsg,
      reportMsg,
      focusTarget,
    };
  }

  function buildPlayersCard(formsRef) {
    const players = Array.isArray(payload.players) ? payload.players : [];
    const playersCard = card(`公示名单（${players.length} 人）`);
    if (!players.length) {
      playersCard.append(el("p", { class: "muted" }, "暂无公示名单。"));
      return playersCard;
    }
    const canAct = loggedIn && payload.score_public === true && Boolean(formsRef);
    for (const p of players) {
      const pid = Number(p.player_id);
      const row = el("div", { class: "player-row" });
      row.append(
        el(
          "div",
          { class: "player-head" },
          el("strong", { class: "player-name" }, p.nickname || `玩家 #${pid}`),
          pid === myId ? el("span", { class: "badge" }, "我") : null,
          el(
            "span",
            { class: "badge badge-strong" },
            `SP ${p.sp !== null && p.sp !== undefined ? p.sp : "—"}`,
          ),
        ),
        el(
          "div",
          { class: "meta" },
          `MMR ${p.mmr !== null && p.mmr !== undefined ? p.mmr : "—"} · 常打位置：${formatPositions(p.positions)}`,
        ),
      );
      if (p.intro) row.append(el("p", { class: "intro" }, p.intro));
      if (canAct && pid !== myId) {
        row.append(
          el(
            "div",
            { class: "row-actions" },
            button("分数异议", { class: "btn-small", onclick: () => formsRef.focusTarget("dispute", pid) }),
            button("举报", { class: "btn-small", onclick: () => formsRef.focusTarget("report", pid) }),
          ),
        );
      }
      playersCard.append(row);
    }
    return playersCard;
  }

  function renderUnpublished() {
    const node = card("分数公示尚未开始");
    node.append(
      el("p", null, `当前阶段：${seasonStatusLabel(payload.status)} · 已报名 ${payload.signup_count ?? 0} 人。`),
    );
    if (payload.status === "ended_early") {
      node.append(notice("赛季已提前结束，未发布分数公示名单。", "warning"));
    } else {
      node.append(
        notice(
          "报名截止后进入 24 小时分数公示，届时在此公开昵称 / MMR / SP / 常打位置 / 自我介绍；公示期内开放分数异议与举报。报名阶段不公开任何人 MMR。",
          "info",
        ),
      );
    }
    let step = stageNextStep({ status: payload.status });
    if (payload.status === "signup" && loggedIn) {
      step = { href: "/me", label: "查看我的报名" };
    }
    const actions = el(
      "p",
      { class: "actions-row" },
      link(step.href, step.label, { class: "btn btn-primary" }),
    );
    if (step.href !== "/") {
      actions.append(link("/", "返回赛事大厅", { class: "btn btn-ghost" }));
    }
    node.append(actions);
    contentHost.replaceChildren(node);
  }

  function renderContent() {
    forms = null;
    playersCardNode = null;
    summaryLockP = null;
    summaryCountEl = null;
    contentHost.replaceChildren();
    if (!payload.published) {
      renderUnpublished();
      return;
    }
    const summary = buildSummaryCard();
    const canFeedback = loggedIn && payload.score_public === true && payload.new_feedback_open === true;
    if (canFeedback) forms = buildFeedbackForms();
    const playersCard = buildPlayersCard(forms);
    playersCardNode = playersCard;
    contentHost.append(summary, playersCard);
    if (forms) {
      contentHost.append(forms.disputeCard, forms.reportCard);
    } else if (payload.score_public && payload.new_feedback_open === true && !loggedIn) {
      contentHost.append(
        card(
          "参与公示期反馈",
          notice("公示期内，登录报名账号后可提交分数异议或举报。", "info"),
          el("p", { class: "actions-row" }, link("/login?next=/scoreboard", "去登录")),
        ),
      );
    } else if (loggedIn && payload.score_public === true && payload.new_feedback_open !== true) {
      contentHost.append(
        notice("公示期新建异议 / 举报已截止（顺延期内只处理已提交的异议与举报）；可在下方查看我的历史记录。", "info"),
      );
    } else if (loggedIn && payload.score_public !== true) {
      contentHost.append(
        notice("当前不在分数公示期，不能再提交新的分数异议或举报；可在下方查看我的历史记录。", "info"),
      );
    } else if (!loggedIn && payload.score_public === true && payload.new_feedback_open !== true) {
      contentHost.append(
        notice("新建分数异议 / 举报已截止；可查看公示名单。", "info"),
      );
    }
  }

  // -------------------------------------------------------------------------
  // 关于我的举报 / 异议（举报人匿名；不含 submitted_by）
  // -------------------------------------------------------------------------
  function buildStatementBlock(item) {
    const rid = Number(item.report_id);
    const block = el("div", { class: "list-item" });
    block.append(
      el(
        "div",
        { class: "list-item-head" },
        el("strong", null, reportKindLabel(item.kind)),
        el("span", { class: "badge badge-warn" }, reportStatusLabel(item.status || "pending_manual")),
      ),
    );
    const bits = [`举报编号 #${rid}`];
    if (item.created_at) bits.push(`提交时间：${formatDateTimeOr(item.created_at)}`);
    block.append(el("div", { class: "meta" }, bits.join(" · ")));
    if (item.note) block.append(el("div", { class: "meta" }, `举报说明：${item.note}`));
    if (item.stated === true || statedLocally.has(rid)) {
      block.append(notice("你已提交说明。", "ok"));
      return block;
    }
    if (payload.score_public !== true) {
      block.append(el("p", { class: "meta" }, "当前不在分数公示期，不能再提交说明。"));
      return block;
    }
    const msg = messageArea();
    const noteInput = el("textarea", { id: `statement-note-${rid}`, name: "note", rows: "3", maxlength: "200", placeholder: "你的说明（可选，≤200 字）" });
    const fileInput = el("input", { id: `statement-image-${rid}`, type: "file", name: "image", accept: "image/jpeg,image/png" });
    wireDraft(statementDrafts, rid, noteInput, fileInput);
    const noteField = field("我的说明（可选）", noteInput, {
      hint: "每条举报仅可提交一次说明；可附 jpg / png 截图，≤2MB。",
    });
    const imageField = field("截图（可选）", fileInput);
    const submit = button("提交说明", { class: "btn-primary" });
    let busy = false;
    submit.addEventListener("click", async () => {
      if (busy) return;
      msg.clear();
      const file = fileInput.files && fileInput.files[0] ? fileInput.files[0] : null;
      const raw = { note: noteInput.value, image: file };
      const errors = validateOptionalAttachmentForm(raw, "说明");
      setFieldError(noteField, errors.note || "");
      setFieldError(imageField, errors.image || "");
      if (errors.note || errors.image) {
        msg.show(errors.note || errors.image, "error");
        return;
      }
      const cleaned = clean(raw.note);
      if (!cleaned && !file) {
        msg.show("请填写说明或上传截图（至少一项）；不提交不会消耗唯一一次说明机会。", "error");
        return;
      }
      const fd = new FormData();
      if (cleaned) fd.append("note", cleaned);
      if (file) fd.append("image", file);
      busy = true;
      submit.disabled = true;
      submit.textContent = "提交中…";
      try {
        await api.postForm(`/api/player-reports/${rid}/statement`, fd);
        statementDrafts.delete(rid);
        statedLocally.add(rid);
        await refreshLists();
      } catch (err) {
        if (err instanceof ApiError && err.status === 409 && /已提交过说明/.test(err.message)) {
          statementDrafts.delete(rid);
          statedLocally.add(rid);
          await refreshLists();
          return;
        }
        msg.show(errorMessage(err), "error");
        busy = false;
        submit.disabled = false;
        submit.textContent = "提交说明";
      }
    });
    block.append(noteField, imageField, msg.node, el("div", { class: "form-actions" }, submit));
    return block;
  }

  function buildAppealBlock(disputeId) {
    const block = el("div", { class: "appeal-block" });
    const msg = messageArea();
    const noteInput = el("textarea", { id: `appeal-note-${disputeId}`, name: "note", rows: "2", maxlength: "200", placeholder: "申诉说明（可选，≤200 字）" });
    const fileInput = el("input", { id: `appeal-image-${disputeId}`, type: "file", name: "image", accept: "image/jpeg,image/png" });
    wireDraft(appealDrafts, disputeId, noteInput, fileInput);
    const noteField = field("申诉说明（可选）", noteInput, { hint: "≤200 字。" });
    const imageField = field("自己的天梯截图（可选）", fileInput, { hint: "jpg / png，≤2MB。" });
    const submit = button("提交申诉", { class: "btn-primary" });
    let busy = false;
    submit.addEventListener("click", async () => {
      if (busy) return;
      msg.clear();
      const file = fileInput.files && fileInput.files[0] ? fileInput.files[0] : null;
      const raw = { note: noteInput.value, image: file };
      const errors = validateOptionalAttachmentForm(raw, "申诉说明");
      setFieldError(noteField, errors.note || "");
      setFieldError(imageField, errors.image || "");
      if (errors.note || errors.image) {
        msg.show(errors.note || errors.image, "error");
        return;
      }
      const cleaned = clean(raw.note);
      if (!cleaned && !file) {
        msg.show("请填写申诉说明或上传截图（至少一项）；不提交不会消耗唯一一次申诉机会。", "error");
        return;
      }
      const fd = new FormData();
      if (cleaned) fd.append("note", cleaned);
      if (file) fd.append("image", file);
      busy = true;
      submit.disabled = true;
      submit.textContent = "提交中…";
      try {
        await api.postForm(`/api/score-disputes/${disputeId}/appeal`, fd);
        appealDrafts.delete(disputeId);
        appealedLocally.add(disputeId);
        await refreshLists();
      } catch (err) {
        if (err instanceof ApiError && err.status === 409 && /已申诉过/.test(err.message)) {
          appealDrafts.delete(disputeId);
          appealedLocally.add(disputeId);
          await refreshLists();
          return;
        }
        msg.show(errorMessage(err), "error");
        busy = false;
        submit.disabled = false;
        submit.textContent = "提交申诉";
      }
    });
    block.append(noteField, imageField, msg.node, el("div", { class: "form-actions" }, submit));
    return block;
  }

  function renderNotices() {
    const noticeKey = JSON.stringify([
      payload.published,
      payload.score_public,
      payload.new_feedback_open,
      payload.report_against_me || [],
      payload.score_disputes_against_me || [],
      statedLocally.size,
      appealedLocally.size,
      loggedIn,
    ]);
    if (noticeKey === noticesKey) return;
    noticesKey = noticeKey;
    noticesHost.replaceChildren();
    if (!payload.published || !loggedIn) return;
    const against = Array.isArray(payload.report_against_me) ? payload.report_against_me : [];
    const pendingReports = against.filter((item) => item && item.pending === true);
    const resolvedReports = against.filter((item) => item && item.pending === false);
    const disputesAgainst = normalizeDisputesAgainstMe(payload);

    if (pendingReports.length) {
      const section = card("有人举报你（待核实）");
      section.append(
        notice(
          "有人举报了你。举报人匿名（不显示举报人），举报内容仅你与运营可见；你可以在运营裁决前提交一次说明（可附截图）。",
          "warning",
        ),
      );
      for (const item of pendingReports) {
        const rid = Number(item.report_id);
        if (!Number.isFinite(rid) || rid <= 0) continue;
        section.append(buildStatementBlock(item));
      }
      noticesHost.append(section);
    }

    if (resolvedReports.length) {
      const section = card("关于你的举报（已裁决）");
      for (const item of resolvedReports) {
        const block = el("div", { class: "list-item" });
        block.append(
          el(
            "div",
            { class: "list-item-head" },
            el("strong", null, reportKindLabel(item.kind)),
            el("span", { class: `badge ${item.status === "resolved_dismissed" ? "" : "badge-warn"}` }, reportStatusLabel(item.status)),
          ),
          el(
            "div",
            { class: "meta" },
            `提交时间：${formatDateTimeOr(item.created_at)}${item.resolved_at ? ` · 裁决时间：${formatDateTimeOr(item.resolved_at)}` : ""}`,
          ),
        );
        if (item.note) {
          block.append(el("div", { class: "meta" }, `举报说明：${item.note}`));
        }
        if (item.resolution_action && item.resolution_action !== "none") {
          block.append(el("div", { class: "meta" }, `处理方式：${resolutionActionLabel(item.resolution_action)}`));
        }
        if (item.resolution_reason) {
          block.append(el("div", { class: "meta" }, `说明：${item.resolution_reason}`));
        }
        block.append(el("div", { class: "meta" }, item.stated ? "你已提交说明。" : "未提交说明。"));
        section.append(block);
      }
      noticesHost.append(section);
    }

    if (disputesAgainst.length) {
      const section = card("有人对你的分数提了异议");
      for (const item of disputesAgainst) {
        const terminal = ["resolved_correct", "resolved_reject", "auto_rejected"].includes(item.status);
        const shownStatus = terminal
          ? item.status
          : item.appealed || appealedLocally.has(item.id)
            ? "appealed"
            : item.status;
        const block = el("div", { class: "list-item" });
        block.append(
          el(
            "div",
            { class: "list-item-head" },
            el("strong", null, `异议 #${item.id}`),
            el("span", { class: "badge" }, disputeStatusLabel(shownStatus)),
          ),
        );
        if (item.created_at || item.resolved_at) {
          const bits = [];
          if (item.created_at) bits.push(`提交时间：${formatDateTimeOr(item.created_at)}`);
          if (item.resolved_at) bits.push(`处理时间：${formatDateTimeOr(item.resolved_at)}`);
          block.append(el("div", { class: "meta" }, bits.join(" · ")));
        }
        if (item.note) block.append(el("div", { class: "meta" }, `异议备注：${item.note}`));
        if (item.resolution_reason) {
          block.append(el("div", { class: "meta" }, `处理说明：${item.resolution_reason}`));
        }
        if (terminal) {
          if (item.status === "auto_rejected") {
            block.append(el("p", { class: "meta" }, "截图分数与公示一致，已自动驳回。"));
          }
        } else if (item.appealed || appealedLocally.has(item.id)) {
          block.append(notice("你已提交申诉，等待人工复核。", "ok"));
        } else if (item.appealable) {
          block.append(
            notice(
              "有人对你的分数提了异议。异议人匿名（不显示异议人）；你可以申诉一次（可附自己的天梯截图说明），申诉与原异议一并转人工复核。",
              "warning",
            ),
          );
          block.append(buildAppealBlock(item.id));
        } else {
          block.append(el("p", { class: "meta" }, "该异议当前状态不可申诉。"));
        }
        section.append(block);
      }
      noticesHost.append(section);
    }
  }

  // -------------------------------------------------------------------------
  // 我提的异议 / 举报
  // -------------------------------------------------------------------------
  function renderMine() {
    const mineSignature = JSON.stringify([
      payload.published,
      payload.score_public,
      payload.my_reports || [],
      myDisputes,
      disputesError,
      loggedIn,
    ]);
    if (mineSignature === mineKey) return;
    mineKey = mineSignature;
    mineHost.replaceChildren();
    if (!payload.published || !loggedIn) return;

    const disputesCard = card("我提的分数异议");
    if (disputesError) disputesCard.append(notice(disputesError, "warning"));
    if (!myDisputes.length) {
      disputesCard.append(el("p", { class: "muted" }, "暂无。"));
    } else {
      for (const d of myDisputes) {
        const item = el("div", { class: "list-item" });
        item.append(
          el(
            "div",
            { class: "list-item-head" },
            el("strong", null, d.target_nickname || `玩家 #${d.target_player_id}`),
            el("span", { class: "badge" }, disputeStatusLabel(d.status)),
          ),
          el(
            "div",
            { class: "meta" },
            `提交时间：${formatDateTimeOr(d.created_at)} · ${d.has_image ? "已附截图" : "未附截图"}`,
          ),
        );
        if (d.note) item.append(el("div", { class: "meta" }, `备注：${d.note}`));
        const sim = extractedSummary(d.extracted);
        if (sim) item.append(el("div", { class: "meta" }, `截图识别：${sim}`));
        if (d.resolved_at) {
          item.append(
            el(
              "div",
              { class: "meta" },
              `处理时间：${formatDateTimeOr(d.resolved_at)}${d.resolution_reason ? ` · 说明：${d.resolution_reason}` : ""}`,
            ),
          );
        }
        disputesCard.append(item);
      }
    }

    const reportsCard = card("我提的举报");
    const reports = Array.isArray(payload.my_reports) ? payload.my_reports : [];
    if (!reports.length) {
      reportsCard.append(el("p", { class: "muted" }, "暂无。"));
    } else {
      for (const r of reports) {
        const item = el("div", { class: "list-item" });
        item.append(
          el(
            "div",
            { class: "list-item-head" },
            el("strong", null, r.target_nickname || `玩家 #${r.target_player_id}`),
            el("span", { class: "badge" }, reportKindLabel(r.kind)),
            el(
              "span",
              { class: `badge ${r.status === "resolved_dismissed" ? "" : "badge-warn"}` },
              reportStatusLabel(r.status),
            ),
          ),
          el(
            "div",
            { class: "meta" },
            `提交时间：${formatDateTimeOr(r.created_at)} · ${r.has_image ? "已附截图" : "未附截图"}`,
          ),
        );
        if (r.note) item.append(el("div", { class: "meta" }, `举报说明：${r.note}`));
        const resBits = [];
        if (r.resolved_at) resBits.push(`处理时间：${formatDateTimeOr(r.resolved_at)}`);
        if (r.resolution_action) resBits.push(`处理方式：${resolutionActionLabel(r.resolution_action)}`);
        if (r.resolution_reason) resBits.push(`说明：${r.resolution_reason}`);
        if (resBits.length) item.append(el("div", { class: "meta" }, resBits.join(" · ")));
        reportsCard.append(item);
      }
    }

    mineHost.append(disputesCard, reportsCard);
  }

  async function refreshLists() {
    let fresh = null;
    try {
      fresh = await api.get("/api/scoreboard");
    } catch (_err) {
      fresh = null;
    }
    if (fresh) {
      const phaseChanged =
        fresh.status !== payload.status ||
        fresh.score_public !== payload.score_public ||
        fresh.published !== payload.published ||
        fresh.new_feedback_open !== payload.new_feedback_open;
      const unpublishedCountChanged =
        !fresh.published && fresh.signup_count !== payload.signup_count;
      const playersSig = JSON.stringify(payload.players || []);
      payload = fresh;
      if (phaseChanged || unpublishedCountChanged) {
        renderContent();
      } else {
        syncSummaryClock();
        const playersChanged =
          JSON.stringify(payload.players || []) !== playersSig;
        if (playersChanged) syncSummaryCount();
        if (payload.published && playersCardNode && playersChanged) {
          const nextCard = buildPlayersCard(forms);
          playersCardNode.replaceWith(nextCard);
          playersCardNode = nextCard;
          syncFormTargets();
        }
      }
    }
    if (loggedIn) {
      try {
        const res = await api.get("/api/score-disputes/mine");
        myDisputes = Array.isArray(res && res.items) ? res.items : [];
        disputesError = "";
      } catch (err) {
        if (!(err instanceof ApiError && (err.status === 401 || err.status === 403))) {
          disputesError = errorMessage(err);
        }
      }
    }
    renderNotices();
    renderMine();
  }

  renderContent();
  renderNotices();
  renderMine();

  // 页面可见时每 5 秒同步大厅/公示状态（暂停于后台标签页；切页清理）。
  let stopped = false;
  let timer = null;
  let inFlight = false;
  function schedule() {
    if (stopped || typeof document === "undefined" || document.hidden) return;
    if (timer !== null) clearTimeout(timer);
    timer = setTimeout(() => {
      timer = null;
      pollOnce();
    }, 5000);
  }
  async function pollOnce() {
    if (stopped || inFlight) return;
    inFlight = true;
    try {
      await refreshLists();
    } finally {
      inFlight = false;
      if (!stopped) schedule();
    }
  }
  function onVisibilityChange() {
    if (stopped) return;
    if (typeof document !== "undefined" && document.hidden) {
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
      return;
    }
    pollOnce();
  }
  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", onVisibilityChange);
  }
  schedule();

  return () => {
    stopped = true;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", onVisibilityChange);
    }
  };
}
