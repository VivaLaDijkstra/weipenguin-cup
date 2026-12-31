// 投票选话事人 `/vote`：
// - 报名阶段：候选人名单不公开（API 固定返回 []）；
// - 公示 / 锁定阶段：显示候选人（只读，未开启投票）；
// - 投票中：实时票数 + 排名，报名者可勾选 0–4 位并保存（整张选票覆盖），
//   每 2 秒轮询（document.hidden 暂停，页面可见时恢复；切页清理定时器）；
// - 关闭后：完整名次（前 4 话事人 + 第 5、6 名候补话事人）与边界并列裁决结果。

import { el } from "../dom.js";
import { api, ApiError, errorMessage } from "../api.js";
import { POLL_IDLE_MS, createPollDeferral } from "../poll-defer.js";
import { stageNextStep } from "../next-step.js";
import {
  button,
  card,
  link,
  loadErrorNode,
  skeletonView,
  messageArea,
  notice,
  pageHeading,
} from "../components.js";
import {
  electedViaLabel,
  formatDateTimeOr,
  formatPositions,
  seasonStatusLabel,
} from "../format.js";
import {
  MAX_BALLOT,
  isUrgentVoteUpdate,
  resolveBallotSelection,
  sameBallot,
  tiedCandidateNames,
  toggleBallot,
  voteEligibilityNotice,
  voteNextStep,
  votePhase,
} from "../vote-utils.js";

const POLL_MS = 2000;

export async function renderVote(view, ctx) {
  view.replaceChildren(skeletonView("cards"));
  let initial;
  try {
    initial = await api.get("/api/vote");
  } catch (err) {
    view.replaceChildren(loadErrorNode(err, () => ctx.reload()));
    return;
  }

  const myId = ctx.session.player ? Number(ctx.session.player.player_id) : null;

  let data = initial;
  let selected = new Set((data.my_votes || []).map(Number));
  let dirty = false;
  let submitting = false;
  let stopped = false;
  let timer = null;
  let pollSeq = 0;
  let inFlight = false;
  let lastKey = "";
  let pollError = "";
  let pollHostSig = "";
  let saveBlocked = false;
  let pointerActive = false;
  let ballotEls = null;
  let isScrolling = false;
  let scrollEndTimer = null;
  let suppressScrollUntil = 0;
  let refreshGate = null;

  const heading = pageHeading(
    "投票选话事人",
    `每人最多投 ${MAX_BALLOT} 位候选人，可少投、可投自己；投票期内可随时改票：取消/更换勾选后重新点「保存选票」，以最后一次保存为准。票数与排名实时公开。`,
  );
  const msg = messageArea();
  const statusHost = el("div");
  const bodyHost = el("div", { class: "vote-body" });
  const pollHost = el("div", { class: "poll-status", "aria-live": "polite" });
  view.replaceChildren(heading, msg.node, statusHost, bodyHost, pollHost);

  function maxSlots() {
    const n = Number(data && data.slots);
    return Number.isFinite(n) && n > 0 ? n : MAX_BALLOT;
  }

  function renderStatus() {
    const phase = votePhase(data);
    statusHost.replaceChildren();
    const wrap = card(null);
    const line = el(
      "div",
      { class: "status-line" },
      el("span", { class: `badge status-${data.status || "none"}` }, seasonStatusLabel(data.status)),
      phase === "open" ? el("span", { class: "badge badge-strong" }, "投票进行中") : null,
      phase === "closed" ? el("span", { class: "badge" }, "投票已结束") : null,
      phase === "terminated" ? el("span", { class: "badge badge-warn" }, "投票提前终止") : null,
    );
    wrap.append(line);

    const bits = [];
    if (data.opened_at) bits.push(`开启：${formatDateTimeOr(data.opened_at)}`);
    if (data.closed_at) bits.push(`关闭：${formatDateTimeOr(data.closed_at)}`);
    const slots = maxSlots();
    const totalCandidates =
      Number(data.candidate_count) || (Array.isArray(data.candidates) ? data.candidates.length : 0);
    const subCount = Math.max(0, Math.min(2, totalCandidates - slots));
    let slotText = `话事人 ${slots} 席`;
    if (subCount > 0) {
      const subRanks = [];
      for (let i = 1; i <= subCount; i += 1) subRanks.push(String(slots + i));
      slotText += ` + 候补 ${subCount} 位（第 ${subRanks.join("、")} 名）`;
    }
    bits.push(slotText);
    if (data.candidate_count) bits.push(`候选人 ${data.candidate_count} 位`);
    wrap.append(el("p", { class: "meta" }, bits.join(" · ")));

    if (phase === "signup") {
      wrap.append(notice("报名阶段，候选人名单暂不公开；锁定首轮名单并完成分数公示后，由运营开启投票。", "info"));
    } else if (phase === "pending") {
      if (data.status === "score_public") {
        wrap.append(notice("分数公示中，投票尚未开启（公示结束后由运营手动开启）。", "info"));
      } else if (data.status === "score_locked") {
        wrap.append(notice("分数已锁定，等待运营开启投票。", "info"));
      } else {
        wrap.append(notice(`当前阶段：${seasonStatusLabel(data.status)}；投票尚未开启。`, "info"));
      }
      wrap.append(el("p", { class: "meta" }, "票数、排名始终公开。"));
    } else if (phase === "open") {
      if (data.tied) {
        const names = tiedCandidateNames(data);
        wrap.append(
          notice(
            `当前第 4 名出现边界并列${names.length ? `（${names.join("、")}）` : ""}：关闭投票时将按「成立宿敌对数 → 成立羁绊对数 → 抽签」自动裁决，不加投轮（不会加赛）。`,
            "warning",
          ),
        );
      }
    } else if (phase === "closed") {
      if (Array.isArray(data.ranking) && data.ranking.length) {
        wrap.append(notice("投票已关闭，话事人已产生；下方为完整名次（含候补话事人）。", "ok"));
      } else if (data.status === "ended_early") {
        wrap.append(notice("赛季已提前结束，未产生投票结果。", "warning"));
      } else {
        wrap.append(notice("投票已结束。", "info"));
      }
    } else if (phase === "terminated") {
      wrap.append(notice("赛季已提前结束，投票未结票，未产生话事人（下方仅显示候选人列表）。", "warning"));
    }
    statusHost.append(wrap);
  }

  function candidateCard(c, { mode, canVote = false } = {}) {
    const pid = Number(c.player_id);
    const node = el("div", { class: "candidate-card", "data-player-id": String(pid) });
    const head = el("div", { class: "candidate-head" });
    if (mode !== "pending" && c.rank !== null && c.rank !== undefined) {
      head.append(el("span", { class: "rank-badge" }, `第 ${c.rank} 名`));
    }
    head.append(el("span", { class: "candidate-name" }, c.nickname || `玩家 #${pid}`));
    if (myId !== null && myId === pid) head.append(el("span", { class: "badge" }, "自己"));
    if (mode !== "pending") head.append(el("span", { class: "votes" }, `${c.votes ?? 0} 票`));
    node.append(head);

    const metaBits = [];
    if (c.mmr !== null && c.mmr !== undefined) metaBits.push(`MMR ${c.mmr}`);
    metaBits.push(`位置 ${formatPositions(c.positions)}`);
    node.append(el("div", { class: "meta" }, metaBits.join(" · ")));
    if (c.intro) node.append(el("p", { class: "intro" }, c.intro));

    if (mode === "closed") {
      const badges = el("div", { class: "badge-row" });
      if (c.elected) {
        badges.append(
          el("span", { class: "badge badge-elected" }, "话事人"),
        );
        if (c.elected_via) badges.append(el("span", { class: "badge" }, electedViaLabel(c.elected_via)));
      } else if (c.substitute) {
        badges.append(el("span", { class: "badge badge-substitute" }, "候补话事人"));
      } else {
        badges.append(el("span", { class: "badge badge-muted" }, "未当选"));
      }
      const saved = new Set((data.my_votes || []).map(Number));
      if (saved.has(pid)) badges.append(el("span", { class: "badge badge-mine" }, "我投的"));
      node.append(badges);
    } else if (mode === "open") {
      const badges = el("div", { class: "badge-row" });
      if (canVote) {
        const cb = el("input", {
          type: "checkbox",
          "data-candidate-id": String(pid),
          checked: selected.has(pid),
          "aria-label": `投 ${c.nickname || "候选人"} 一票`,
        });
        badges.append(el("label", { class: "vote-check" }, cb, el("span", null, "投一票")));
      }
      // 「我投的」只表示已保存选票；草稿变更用「待保存」徽标区分。
      // 初始 hidden 状态按 my_votes 渲染，供只读（terminated）卡片直接使用。
      const savedNow = new Set((data.my_votes || []).map(Number));
      badges.append(
        el(
          "span",
          { class: "badge badge-mine", "data-saved-badge": String(pid), hidden: !savedNow.has(pid) },
          "我投的",
        ),
        el("span", { class: "badge badge-draft", "data-draft-badge": String(pid), hidden: true }, "待保存"),
      );
      node.append(badges);
    }
    return node;
  }

  function renderClosed(candidates) {
    const ranking = Array.isArray(data.ranking) ? data.ranking : [];
    const rows = candidates.length
      ? candidates
      : ranking.map((r) => ({ ...r, sp: null, positions: [] }));
    if (!rows.length) return;

    bodyHost.append(
      el(
        "section",
        { class: "card" },
        el("h3", { class: "card-title" }, "最终名次"),
        el("p", { class: "muted" }, "前 4 名当选话事人；候补话事人按实际候选人数顺位（第 5、6 名）；其余为未当选。"),
        el("div", { class: "candidate-list" }, rows.map((c) => candidateCard(c, { mode: "closed" }))),
      ),
    );

    const saved = new Set((data.my_votes || []).map(Number));
    if (saved.size) {
      const nameById = new Map(rows.map((c) => [Number(c.player_id), c.nickname]));
      const names = [...saved].sort((a, b) => a - b).map((id) => nameById.get(id) || `玩家 #${id}`);
      bodyHost.append(el("p", { class: "meta" }, `我的选票：${names.join("、")}（投票已关闭，不可修改）`));
    }

    const boundary = data.boundary;
    if (boundary && typeof boundary === "object" && Array.isArray(boundary.tied_player_ids) && boundary.tied_player_ids.length) {
      const rankById = new Map(ranking.map((r) => [Number(r.player_id), r]));
      const candById = new Map(rows.map((c) => [Number(c.player_id), c]));
      const fallbackElected = rows.filter((c) => c.elected).map((c) => Number(c.player_id));
      const electedSet = new Set(
        (Array.isArray(boundary.elected_player_ids) && boundary.elected_player_ids.length
          ? boundary.elected_player_ids
          : fallbackElected
        ).map(Number),
      );
      const items = boundary.tied_player_ids.map((rawId) => {
        const id = Number(rawId);
        const name = (candById.get(id) || {}).nickname || `玩家 #${id}`;
        const r = rankById.get(id) || {};
        const grudge = boundary.grudge && boundary.grudge[String(id)] !== undefined ? boundary.grudge[String(id)] : r.grudge;
        const bond = boundary.bond && boundary.bond[String(id)] !== undefined ? boundary.bond[String(id)] : r.bond;
        const lot = boundary.lot && boundary.lot[String(id)] !== undefined ? boundary.lot[String(id)] : r.lot;
        const via = boundary.elected_via && boundary.elected_via[String(id)] ? boundary.elected_via[String(id)] : r.elected_via;
        const parts = [];
        if (grudge !== null && grudge !== undefined) parts.push(`成立恩怨 ${grudge}`);
        if (bond !== null && bond !== undefined) parts.push(`成立羁绊 ${bond}`);
        if (lot !== null && lot !== undefined) parts.push(`抽签值 ${lot}`);
        if (electedSet.has(id) && via) parts.push(electedViaLabel(via));
        return el("li", null, `${name}（${parts.join("，") || "—"}）→ ${electedSet.has(id) ? "当选" : "未当选"}`);
      });
      bodyHost.append(
        card(
          "第 4 名边界并列裁决",
          el(
            "p",
            { class: "meta" },
            `边界票数：${boundary.votes ?? "—"} 票 · 待决胜席位：${boundary.slots ?? "—"} 个 · 规则：成立宿敌对数 → 成立羁绊对数 → 抽签`,
          ),
          el("ul", { class: "tie-list" }, ...items),
        ),
      );
    }
  }

  function ballotBar() {
    const countEl = el("span", { class: "ballot-count" });
    const dirtyEl = el("span", { class: "ballot-dirty muted" });
    const saveBtn = button("保存选票", { class: "btn-primary" });
    const clearBtn = button("清空已选", { class: "btn-ghost" });
    saveBtn.addEventListener("click", onSave);
    clearBtn.addEventListener("click", () => {
      if (submitting) return;
      msg.clear();
      selected = new Set();
      dirty = !sameBallot(selected, data.my_votes || []);
      syncSelectionUI();
    });
    const bar = el(
      "div",
      { class: "card ballot-bar" },
      el("div", { class: "ballot-info" }, countEl, dirtyEl),
      el(
        "div",
        { class: "ballot-actions" },
        saveBtn,
        clearBtn,
        link("/", "回首页", { class: "btn btn-ghost btn-small" }),
      ),
    );
    ballotEls = { bar, countEl, dirtyEl, saveBtn, clearBtn };
    return bar;
  }

  function renderBody() {
    const phase = votePhase(data);
    ballotEls = null;
    bodyHost.replaceChildren();
    const candidates = Array.isArray(data.candidates) ? data.candidates : [];

    if (phase === "closed") {
      // 只有已经结票且后端给出完整 ranking 才渲染最终名次。
      if (Array.isArray(data.ranking) && data.ranking.length) renderClosed(candidates);
      const step = voteNextStep(data);
      if (step) {
        bodyHost.append(
          el(
            "p",
            { class: "actions-row ballot-next-step" },
            link(step.href, step.label, { class: "btn btn-primary" }),
          ),
        );
      }
      return;
    }
    if (phase === "terminated") {
      if (candidates.length) {
        bodyHost.append(
          card(
            "候选人（投票提前终止）",
            el("p", { class: "muted" }, "赛季提前结束，以下候选人未产生话事人/候补结果；票数仅供参考。"),
            el(
              "div",
              { class: "candidate-list" },
              candidates.map((c) => candidateCard(c, { mode: "open", canVote: false })),
            ),
          ),
        );
      }
      const step = voteNextStep(data);
      if (step) {
        bodyHost.append(
          el(
            "p",
            { class: "actions-row ballot-next-step" },
            link(step.href, step.label, { class: "btn btn-primary" }),
          ),
        );
      }
      return;
    }
    if (phase === "signup") {
      const step = stageNextStep({ status: data.status }, { isPlayer: myId !== null });
      bodyHost.append(
        el(
          "p",
          { class: "actions-row" },
          link(step.href, step.label, { class: "btn btn-primary" }),
        ),
      );
      return;
    }

    if (phase === "pending") {
      if (candidates.length) {
        bodyHost.append(
          el(
            "section",
            { class: "card" },
            el("h3", { class: "card-title" }, "候选人（投票尚未开启）"),
            el("p", { class: "muted" }, "以下为愿意当话事人的候选人；投票开启后在此显示实时票数与排名。"),
            el("div", { class: "candidate-list" }, candidates.map((c) => candidateCard(c, { mode: "pending" }))),
          ),
        );
      } else {
        const step = stageNextStep({ status: data.status }, { isPlayer: myId !== null });
        bodyHost.append(
          notice("暂无候选人；等待报名与分数公示完成后开启投票。", "info"),
          el(
            "p",
            { class: "actions-row" },
            link(step.href, step.label, { class: "btn btn-primary" }),
          ),
        );
      }
      return;
    }

    // phase === "open"
    const canVote = Boolean(data.can_vote);
    if (canVote) {
      bodyHost.append(ballotBar());
    } else if (myId === null) {
      bodyHost.append(
        card(
          null,
          notice(voteEligibilityNotice({ canVote: false, loggedIn: false }), "info"),
          el("p", null, link("/login?next=/vote", "登录后投票")),
        ),
      );
    } else {
      bodyHost.append(
        notice(voteEligibilityNotice({ canVote: false, loggedIn: true }), "info"),
      );
    }

    if (!candidates.length) {
      bodyHost.append(
        notice("暂无候选人。", "info"),
        el(
          "p",
          { class: "actions-row" },
          link("/", "回首页", { class: "btn btn-primary" }),
        ),
      );
      return;
    }
    const list = el("div", { class: "candidate-list" });
    for (const c of candidates) list.append(candidateCard(c, { mode: "open", canVote }));
    bodyHost.append(list);
    syncSelectionUI();
  }

  function syncSelectionUI() {
    if (!bodyHost) return;
    const max = maxSlots();
    for (const cardNode of bodyHost.querySelectorAll(".candidate-card")) {
      const pid = Number(cardNode.getAttribute("data-player-id"));
      const cb = cardNode.querySelector("input[type='checkbox'][data-candidate-id]");
      const savedBadge = cardNode.querySelector("[data-saved-badge]");
      const draftBadge = cardNode.querySelector("[data-draft-badge]");
      const saved = new Set((data.my_votes || []).map(Number));
      const isSelected = selected.has(pid);
      const isSaved = saved.has(pid);
      if (cb) {
        cb.checked = isSelected;
        cb.disabled = !data.can_vote || submitting || (!isSelected && selected.size >= max);
        const checkLabel =
          typeof cb.closest === "function" ? cb.closest(".vote-check") : null;
        if (checkLabel) {
          checkLabel.classList.toggle("disabled", Boolean(cb.disabled));
          checkLabel.title = cb.disabled
            ? `已达 ${max} 票上限，取消一位后可改选`
            : "";
        }
      }
      if (savedBadge) {
        savedBadge.hidden = !isSaved;
        savedBadge.classList.toggle("badge-pending-remove", isSaved && !isSelected);
      }
      if (draftBadge) {
        const changed = isSelected !== isSaved;
        draftBadge.hidden = !changed;
        draftBadge.textContent = isSelected ? "新增 · 待保存" : "移除 · 待保存";
      }
      cardNode.classList.toggle("selected", isSelected);
    }
    if (ballotEls) {
      ballotEls.countEl.textContent = `已选 ${selected.size} / ${max} 位`;
      if (dirty) ballotEls.dirtyEl.textContent = "有未保存的改动";
      else if (selected.size === 0) ballotEls.dirtyEl.textContent = `未选择候选人（可投 0–${max} 票）`;
      else ballotEls.dirtyEl.textContent = "已保存";
      ballotEls.saveBtn.disabled = saveBlocked || !data.can_vote || submitting || !dirty;
      ballotEls.saveBtn.textContent = submitting ? "保存中…" : "保存选票";
      ballotEls.clearBtn.disabled =
        saveBlocked || !data.can_vote || submitting || (selected.size === 0 && !dirty);
    }
  }

  async function onSave() {
    if (submitting || !data.can_vote) return;
    const max = maxSlots();
    if (selected.size > max) {
      msg.show(`最多投 ${max} 位候选人`, "error");
      return;
    }
    submitting = true;
    msg.clear();
    // 保存开始即作废旧待更新快照与在途 GET，避免旧响应在保存后回写回落。
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    pollSeq += 1;
    inFlight = false;
    pollError = "";
    if (refreshGate) refreshGate.clearPending();
    updatePollError();
    syncSelectionUI();
    const payloadIds = [...selected].sort((a, b) => a - b);
    try {
      const res = await api.put("/api/vote", { candidate_ids: payloadIds });
      submitting = false;
      saveBlocked = false;
      data.my_votes = Array.isArray(res && res.votes) ? res.votes.map(Number) : payloadIds;
      selected = new Set(data.my_votes);
      dirty = false;
      msg.show(res && res.changed === false ? "选票已保存（未变化）。" : "选票已保存。", "ok");
      syncSelectionUI();
      await fetchVote(true);
    } catch (err) {
      submitting = false;
      const stateConflict = err instanceof ApiError && (err.status === 401 || err.status === 409);
      if (stateConflict) saveBlocked = true;
      msg.show(errorMessage(err), "error");
      syncSelectionUI();
      if (stateConflict) {
        await fetchVote(true);
      } else {
        schedule();
      }
    }
  }

  bodyHost.addEventListener("change", (ev) => {
    const input = ev.target;
    if (!input || input.type !== "checkbox" || !input.dataset || input.dataset.candidateId === undefined) return;
    const pid = Number(input.dataset.candidateId);
    if (submitting) {
      input.checked = selected.has(pid);
      return;
    }
    const res = toggleBallot([...selected], pid, maxSlots());
    if (res.error) {
      input.checked = selected.has(pid);
      msg.show(res.error, "error");
      syncSelectionUI();
      return;
    }
    msg.clear();
    selected = new Set(res.selected);
    const saved = new Set((data.my_votes || []).map(Number));
    dirty = !sameBallot(selected, saved);
    syncSelectionUI();
  });

  function fingerprint(d) {
    return JSON.stringify({
      status: d.status,
      round_status: d.round_status,
      can_vote: d.can_vote,
      slots: d.slots,
      candidate_count: d.candidate_count,
      opened_at: d.opened_at,
      closed_at: d.closed_at,
      my_votes: d.my_votes || [],
      tied: d.tied,
      tied_candidate_ids: d.tied_candidate_ids || [],
      candidates: (d.candidates || []).map((c) => [
        c.player_id,
        c.nickname,
        c.sp,
        c.positions,
        c.intro,
        c.votes,
        c.rank,
        c.elected,
        c.elected_via,
        c.seed_no,
        c.substitute,
      ]),
      ranking: d.ranking || [],
      boundary: d.boundary || null,
    });
  }

  function captureFocusKey() {
    if (typeof document === "undefined") return null;
    const active = document.activeElement;
    if (!active || active === document.body) return null;
    const card = typeof active.closest === "function" ? active.closest(".candidate-card") : null;
    if (card) {
      return {
        playerId: card.getAttribute("data-player-id"),
        candidateId:
          active.dataset && active.dataset.candidateId !== undefined
            ? String(active.dataset.candidateId)
            : null,
        tag: active.tagName,
      };
    }
    const bar = typeof active.closest === "function" ? active.closest(".ballot-bar") : null;
    if (bar && active.tagName === "BUTTON") {
      return { kind: "ballot-button", text: (active.textContent || "").trim() };
    }
    return null;
  }

  function restoreFocusKey(key) {
    if (!key || typeof document === "undefined") return;
    if (key.candidateId !== null && key.candidateId !== undefined) {
      const cards = bodyHost.querySelectorAll(".candidate-card");
      for (const card of cards) {
        if (card.getAttribute("data-player-id") !== key.playerId) continue;
        const cb = card.querySelector('input[type="checkbox"][data-candidate-id]');
        if (cb && typeof cb.focus === "function") cb.focus({ preventScroll: true });
        return;
      }
      return;
    }
    if (key.kind === "ballot-button") {
      const buttons = bodyHost.querySelectorAll(".ballot-bar button");
      for (const btn of buttons) {
        if ((btn.textContent || "").trim() === key.text && typeof btn.focus === "function") {
          btn.focus({ preventScroll: true });
          return;
        }
      }
    }
  }

  function restoreScroll(savedY) {
    if (savedY === null || typeof window === "undefined" || typeof window.scrollTo !== "function") {
      return;
    }
    suppressScrollUntil = Date.now() + 150;
    window.scrollTo(0, savedY);
  }

  function applyFresh(fresh) {
    const key = fingerprint(fresh);
    const changed = key !== lastKey;
    const savedY =
      changed && typeof window !== "undefined" && typeof window.scrollY === "number"
        ? window.scrollY
        : null;
    const focusKey = changed ? captureFocusKey() : null;
    data = fresh;
    saveBlocked = false;
    const freshPhase = votePhase(fresh);
    if (
      freshPhase === "closed" ||
      freshPhase === "terminated" ||
      freshPhase === "signup" ||
      freshPhase === "pending" ||
      !fresh.can_vote
    ) {
      dirty = false;
    }
    selected = resolveBallotSelection(fresh, selected, dirty);
    lastKey = key;
    if (changed) {
      renderStatus();
      renderBody();
      restoreFocusKey(focusKey);
      restoreScroll(savedY);
    } else {
      syncSelectionUI();
    }
    updatePollError();
  }

  function handleFresh(fresh, { manual = false } = {}) {
    pollError = "";
    const key = fingerprint(fresh);
    if (manual) {
      if (refreshGate) refreshGate.clearPending();
      applyFresh(fresh);
      return;
    }
    if (key !== lastKey) {
      if (isUrgentVoteUpdate(fresh, data)) {
        if (refreshGate) refreshGate.clearPending();
        applyFresh(fresh);
      } else {
        refreshGate.offer(fresh);
      }
    } else if (refreshGate && refreshGate.hasPending()) {
      refreshGate.clearPending();
      applyFresh(fresh);
    } else {
      applyFresh(fresh);
    }
  }

  function hasProtectedState() {
    if (dirty || submitting || isScrolling || pointerActive) return true;
    try {
      if (typeof window !== "undefined" && typeof window.getSelection === "function") {
        const sel = window.getSelection();
        if (
          sel &&
          !sel.isCollapsed &&
          sel.anchorNode &&
          typeof view.contains === "function" &&
          view.contains(sel.anchorNode)
        ) {
          return true;
        }
      }
    } catch (_err) {
      /* ignore selection errors */
    }
    if (typeof document !== "undefined") {
      const active = document.activeElement;
      if (
        active &&
        active !== document.body &&
        typeof view.contains === "function" &&
        view.contains(active) &&
        !(pollHost && typeof pollHost.contains === "function" && pollHost.contains(active))
      ) {
        return true;
      }
    }
    return false;
  }

  function updatePollError() {
    const pendingNow = Boolean(refreshGate && refreshGate.hasPending());
    const sig = `${pendingNow ? 1 : 0}|${pollError}`;
    if (sig === pollHostSig) return;
    pollHostSig = sig;
    pollHost.replaceChildren();
    if (pendingNow) {
      pollHost.append(
        el(
          "div",
          { class: "vote-pending-notice" },
          el(
            "span",
            null,
            "票数/状态有更新；已保留当前勾选与草稿，可点「立即刷新」获取最新结果。",
          ),
          button("立即刷新", {
            class: "btn btn-small btn-ghost",
            onclick: () => refreshGate.applyNow(),
          }),
        ),
      );
    }
    if (pollError) {
      pollHost.append(el("span", null, `状态刷新失败：${pollError}（正在自动重试）`));
    }
  }

  async function fetchVote(manual = false) {
    if (stopped) return;
    if (!manual && inFlight) return;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    const seq = ++pollSeq;
    inFlight = true;
    try {
      const fresh = await api.get("/api/vote");
      if (stopped || seq !== pollSeq) return;
      if (!manual && submitting) return;
      handleFresh(fresh, { manual });
    } catch (err) {
      if (stopped || seq !== pollSeq) return;
      if (err instanceof ApiError && err.status === 401) {
        // 游客视角仍可读取公开票数；保持页面并重试。
      }
      pollError = errorMessage(err);
    } finally {
      // 最后一个有效请求（含手动保存后的 GET）统一续排下一轮；
      // 避免手动 GET 顶掉 pollSeq 后旧请求失去调度权导致永久停刷。
      if (!stopped && seq === pollSeq) {
        inFlight = false;
        updatePollError();
        schedule();
      }
    }
  }

  function schedule() {
    if (stopped) return;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    if (typeof document !== "undefined" && document.hidden) return;
    const phase = votePhase(data);
    if (phase === "closed" || phase === "terminated") return; // 结票/终止后不再变化
    timer = setTimeout(() => {
      timer = null;
      fetchVote(false);
    }, POLL_MS);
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
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    fetchVote(false);
  }

  function onBeforeUnload(ev) {
    if (stopped || submitting || !dirty) return undefined;
    ev.preventDefault();
    ev.returnValue = "";
    return "";
  }

  function handleInteraction() {
    if (refreshGate) refreshGate.touch();
  }

  function handlePointerDown() {
    pointerActive = true;
    handleInteraction();
  }

  function handlePointerEnd() {
    pointerActive = false;
    handleInteraction();
  }

  function handleScroll() {
    if (Date.now() < suppressScrollUntil) return;
    isScrolling = true;
    if (refreshGate) refreshGate.touch();
    if (scrollEndTimer !== null) clearTimeout(scrollEndTimer);
    scrollEndTimer = setTimeout(() => {
      isScrolling = false;
      scrollEndTimer = null;
    }, 350);
  }

  refreshGate = createPollDeferral({
    idleMs: POLL_IDLE_MS,
    isBusy: () => submitting,
    hasProtectedState,
    onPending: () => updatePollError(),
    onApply: (fresh) => applyFresh(fresh),
  });
  const interactionEvents = ["pointerdown", "keydown", "input", "change", "focusin"];
  for (const eventName of interactionEvents) {
    view.addEventListener(eventName, handleInteraction, true);
  }
  view.addEventListener("pointerdown", handlePointerDown, true);
  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    window.addEventListener("scroll", handleScroll, { passive: true });
    window.addEventListener("pointerup", handlePointerEnd, true);
    window.addEventListener("pointercancel", handlePointerEnd, true);
  }

  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", onVisibilityChange);
  }
  if (typeof window !== "undefined") {
    window.addEventListener("beforeunload", onBeforeUnload);
  }

  applyFresh(initial);
  schedule();

  return () => {
    stopped = true;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    if (scrollEndTimer !== null) {
      clearTimeout(scrollEndTimer);
      scrollEndTimer = null;
    }
    if (refreshGate) {
      refreshGate.dispose();
      refreshGate = null;
    }
    for (const eventName of interactionEvents) {
      view.removeEventListener(eventName, handleInteraction, true);
    }
    view.removeEventListener("pointerdown", handlePointerDown, true);
    if (typeof window !== "undefined" && typeof window.removeEventListener === "function") {
      window.removeEventListener("scroll", handleScroll, { passive: true });
      window.removeEventListener("pointerup", handlePointerEnd, true);
      window.removeEventListener("pointercancel", handlePointerEnd, true);
    }
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", onVisibilityChange);
    }
    if (typeof window !== "undefined") {
      window.removeEventListener("beforeunload", onBeforeUnload);
    }
  };
}
