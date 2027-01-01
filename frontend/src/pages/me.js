// 我的报名 `/me`：查看本人资料（含私密 Steam 好友代码与关系），截止前可修改、改密、退出登录。

import { el } from "../dom.js";
import { api, ApiError, errorMessage } from "../api.js";
import {
  buildProfileFields,
  button,
  card,
  clearFieldError,
  copyText,
  link,
  loadErrorNode,
  skeletonView,
  messageArea,
  notice,
  pageHeading,
  showToast,
} from "../components.js";
import {
  formatDateTimeOr,
  formatPositions,
  roleLabel,
  seasonStatusLabel,
} from "../format.js";
import { firstErrorMessage, validateMeForm } from "../validation.js";
import { accountSuccessMessage } from "../me-utils.js";
import {
  buildCardViewModel,
  createShareModal,
  normalizeCardPlayerId,
  renderSharePages,
} from "../share-image.js";

function kv(label, value) {
  return el(
    "div",
    { class: "kv" },
    el("span", { class: "kv-key" }, label),
    el("span", { class: "kv-value" }, value),
  );
}

function relationText(list, detail) {
  if (Array.isArray(detail) && detail.length) {
    const parts = detail
      .map((item) => {
        if (typeof item === "string") return item;
        if (!item || typeof item !== "object") return "";
        const code = item.steam_friend_code ? String(item.steam_friend_code) : "";
        const nickname = item.nickname ? String(item.nickname) : "";
        if (nickname && code) return `${nickname}（${code}）`;
        return nickname || code;
      })
      .filter(Boolean);
    if (parts.length) return parts.join("、");
  }
  if (!Array.isArray(list) || !list.length) return "未填写";
  return list.join("、");
}

export async function renderMe(view, ctx) {
  view.replaceChildren(skeletonView("profile"));
  let me;
  try {
    me = await api.get("/api/me");
  } catch (err) {
    if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
      view.replaceChildren(
        pageHeading("我的报名"),
        card(
          "请先登录",
          notice("登录后才能查看和修改报名资料。", "info"),
          el("p", { class: "actions-row" }, link("/login", "去登录"), link("/signup", "去报名")),
        ),
      );
      return;
    }
    view.replaceChildren(loadErrorNode(err, () => ctx.reload()));
    return;
  }

  const heading = pageHeading("我的报名", "这里显示你的报名资料与关系；Steam 好友代码仅本人与运营可见。");
  const msg = messageArea();
  const search =
    typeof ctx.search === "string"
      ? ctx.search
      : typeof window !== "undefined" && window.location
        ? window.location.search
        : "";
  const successText = accountSuccessMessage(search, me.nickname);
  if (
    successText &&
    typeof window !== "undefined" &&
    window.history &&
    typeof window.history.replaceState === "function"
  ) {
    window.history.replaceState({}, "", "/me");
  }

  // ---- 资料总览 ----
  const profileCard = card("报名资料");
  profileCard.append(
    kv("参赛昵称", el("strong", null, me.nickname || "—")),
    kv("身份", roleLabel(me.role, me.willing_captain)),
    kv("赛季阶段", seasonStatusLabel(me.season_status)),
    kv("天梯分（MMR）", me.mmr !== null && me.mmr !== undefined ? String(me.mmr) : "—"),
    kv("常打位置", formatPositions(me.positions)),
    kv("自我介绍", me.intro || "未填写"),
    kv(
      "Steam 好友代码",
      el(
        "span",
        { class: "kv-inline" },
        el("span", { class: "mono" }, me.steam_friend_code || "未填写"),
        el("span", { class: "badge badge-muted" }, "仅本人可见"),
        me.steam_friend_code
          ? button("复制", {
              class: "btn btn-ghost btn-small",
              type: "button",
              onclick: async () => {
                const ok = await copyText(me.steam_friend_code);
                showToast(
                  ok ? "Steam 好友代码已复制，可以发给对方了" : "复制失败，请手动选择复制",
                  ok ? "ok" : "error",
                );
              },
            })
          : null,
      ),
    ),
    kv("愿意当话事人", me.willing_captain ? "是（已勾选愿意当话事人）" : "否（只当宝可梦）"),
    kv("战友", relationText(me.allies, me.allies_detail)),
    kv("宿敌", relationText(me.rivals, me.rivals_detail)),
    kv("更新时间", formatDateTimeOr(me.updated_at)),
  );
  profileCard.append(
    el(
      "p",
      { class: "meta" },
      "已报名的好友显示「昵称（Steam 好友代码）」；未报名的仅显示好友代码；单向填写仅存档、不公开。",
    ),
  );

  const nodes = [heading];
  if (successText) {
    nodes.push(
      el(
        "div",
        { class: "notice notice-ok me-success-banner", role: "status" },
        successText,
      ),
    );
  }
  nodes.push(profileCard);

  // ---- 个人战绩卡（FR-13.5）----
  let stopped = false;
  let cardBusy = false;
  let cardModal = null;
  let cardSeq = 0;
  let optionsLoading = false;
  let optionValuesKey = "";
  const playerId = normalizeCardPlayerId(
    me.player_id,
    ctx && ctx.session && ctx.session.player ? ctx.session.player.player_id : null,
  );
  const scopeSelect = el(
    "select",
    { "aria-label": "个人战绩卡范围", id: "share-card-scope" },
    el("option", { value: "all" }, "全部（截至最近结算）"),
  );
  const cardBtn = button("生成个人战绩卡", {
    class: "btn-primary",
    disabled: cardBusy || playerId === null,
    onclick: () => generateCard(),
  });
  const cardHint = el(
    "p",
    { class: "meta" },
    playerId === null
      ? "无法确定玩家编号，暂不能生成个人战绩卡。"
      : "生成竖版个人战绩卡（1080×1920）；手机长按保存，桌面可在弹窗内点「下载图片」。",
  );
  const cardMsg = el("div");
  const shareCard = card(
    "个人战绩卡",
    el(
      "div",
      { class: "filter-bar" },
      el(
        "label",
        { class: "filter-group" },
        el("span", { class: "field-label" }, "范围"),
        scopeSelect,
      ),
    ),
    el("div", { class: "share-actions" }, cardBtn),
    cardHint,
    cardMsg,
  );
  nodes.push(shareCard);

  function updateCardButton() {
    cardBtn.disabled = cardBusy || playerId === null;
    cardBtn.textContent = cardBusy ? "生成中…" : "生成个人战绩卡";
    scopeSelect.disabled = cardBusy;
  }

  function applyCardOptions(payload) {
    const rawPeriods =
      payload && Array.isArray(payload.available_periods) ? payload.available_periods : [];
    const periods = [...new Set(rawPeriods.map(Number).filter((n) => Number.isInteger(n) && n > 0))].sort(
      (a, b) => a - b,
    );
    const options = [{ value: "all", label: "全部（截至最近结算）" }].concat(
      periods.map((n) => ({ value: String(n), label: `第 ${n} 期` })),
    );
    const key = options.map((item) => `${item.value}\u0000${item.label}`).join("\u0001");
    const previous = scopeSelect.value || "all";
    if (key !== optionValuesKey) {
      optionValuesKey = key;
      scopeSelect.replaceChildren(
        ...options.map((item) => el("option", { value: item.value }, item.label)),
      );
    }
    scopeSelect.value = options.some((item) => item.value === previous) ? previous : "all";
    const latestRaw =
      payload && payload.latest_settled_period ? payload.latest_settled_period.period_no : null;
    const latestNo = Number(latestRaw);
    if (Number.isInteger(latestNo) && latestNo > 0) {
      cardHint.textContent = `已结算至第 ${latestNo} 期；选择范围后生成竖版战绩卡（1080×1920），手机长按保存，桌面可在弹窗内点「下载图片」。`;
    } else {
      cardHint.textContent = "生成竖版战绩卡（1080×1920），手机长按保存，桌面可在弹窗内点「下载图片」。";
    }
  }

  function showCardError(text, retryFn) {
    cardMsg.replaceChildren(
      el(
        "div",
        { class: "share-msg" },
        notice(text, "error"),
        button("重试", { class: "btn-small", onclick: retryFn }),
      ),
    );
  }

  async function loadCardOptions() {
    if (stopped || optionsLoading || playerId === null) return;
    optionsLoading = true;
    cardMsg.replaceChildren();
    try {
      const payload = await api.get(`/api/share/card/${playerId}?period=all`);
      if (stopped) return;
      applyCardOptions(payload);
    } catch (err) {
      if (stopped || cardBusy) return;
      cardHint.textContent = "未能加载可选期次；仍可选择「全部（截至最近结算）」生成。";
      showCardError(`加载可选期次失败：${errorMessage(err)}`, () => loadCardOptions());
    } finally {
      optionsLoading = false;
    }
  }

  async function generateCard() {
    if (stopped || cardBusy || playerId === null) return;
    const rawScope = scopeSelect.value;
    const scope = rawScope === "all" || !rawScope ? "all" : Number(rawScope);
    if (scope !== "all" && (!Number.isInteger(scope) || scope <= 0)) return;
    cardBusy = true;
    cardMsg.replaceChildren();
    updateCardButton();
    if (!cardModal) {
      cardModal = createShareModal({
        title: "个人战绩卡",
        onRegenerate: () => {
          generateCard();
        },
        onClose: () => {
          cardModal = null;
          updateCardButton();
        },
      });
    }
    const modal = cardModal;
    modal.open({ subtitle: scope === "all" ? "全部（截至最近结算）" : `第 ${scope} 期` });
    modal.setLoading("正在生成个人战绩卡…");
    const seq = ++cardSeq;
    try {
      const payload = await api.get(
        `/api/share/card/${playerId}?period=${scope === "all" ? "all" : scope}`,
      );
      if (stopped || seq !== cardSeq) return;
      applyCardOptions(payload);
      const model = buildCardViewModel(payload, { now: new Date() });
      const images = renderSharePages(model);
      if (stopped || seq !== cardSeq) return;
      modal.setImages(images, { subtitle: `${model.meta.subtitle} · ${model.meta.statusLabel}` });
    } catch (err) {
      if (stopped || seq !== cardSeq) return;
      const text = errorMessage(err) || "图片生成失败，请重试";
      modal.setError(text);
      showCardError(`战绩卡生成失败：${text}`, () => generateCard());
    } finally {
      cardBusy = false;
      updateCardButton();
    }
  }

  // ---- 修改表单（赛季进行中可改；首轮锁定后 MMR/话事人意愿锁定）----
  if (me.can_edit) {
    const fields = buildProfileFields({
      mode: "edit",
      values: {
        nickname: me.nickname,
        mmr: me.mmr,
        steam_friend_code: me.steam_friend_code,
        positions: me.positions,
        allies: me.allies,
        rivals: me.rivals,
        intro: me.intro,
        willing_captain: me.willing_captain,
      },
    });
    const initialLocked = Boolean(me.season_status && me.season_status !== "signup");
    if (initialLocked) {
      // MMR, willing_captain and relation inputs lock after the initial
      // roster lock; keep values in the payload unchanged (backend accepts
      // unchanged values).
      for (const input of fields.node.querySelectorAll(
        'input[name="mmr"], input[name="willing_captain"], input[name^="allies_"], input[name^="rivals_"]',
      )) {
        input.disabled = true;
      }
    }
    const submitBtn = button("保存修改", { type: "submit", class: "btn-primary btn-block" });
    const form = el(
      "form",
      { class: "form", novalidate: true },
      el(
        "p",
        { class: "meta" },
        initialLocked
          ? `参赛昵称（${me.nickname}）不可修改；首轮名单已锁定，天梯分、是否愿意当话事人与战友/宿敌关系不可自行修改（公示期分数异议请走分数异议流程），位置与自我介绍仍可修改。`
          : `参赛昵称（${me.nickname}）不可修改；赛季进行中可修改其余资料，首轮名单锁定后天梯分、是否愿意当话事人与战友/宿敌关系不可自行修改。`,
      ),
      me.in_initial_roster === false
        ? notice(
            "你是在首轮名单锁定后报名的：可正常参赛和上车，但不参加本轮话事人投票，也不会成为话事人候选。",
            "info",
          )
        : null,
      fields.node,
      msg.node,
      el("div", { class: "form-actions" }, submitBtn),
    );
    const editCard = card("修改报名资料", form);
    nodes.push(editCard);

    const clearOnEdit = (ev) => {
      const holder =
        ev.target && typeof ev.target.closest === "function"
          ? ev.target.closest(".field")
          : null;
      if (holder) clearFieldError(holder);
      msg.clear();
    };
    form.addEventListener("input", clearOnEdit);
    form.addEventListener("change", clearOnEdit);

    let submitting = false;
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (submitting) return;
      msg.clear();
      const raw = fields.read();
      const check = validateMeForm(raw, { ownSteamCode: me.steam_friend_code || "" });
      fields.setErrors(check.errors);
      if (!check.ok) {
        const errText = firstErrorMessage(check.errors);
        msg.show(errText, "error");
        showToast(errText, "error");
        return;
      }
      const payload = {
        mmr: check.payload.mmr,
        steam_friend_code: check.payload.steam_friend_code,
        positions: check.payload.positions,
        intro: check.payload.intro,
        willing_captain: check.payload.willing_captain,
        allies: check.payload.allies,
        rivals: check.payload.rivals,
      };
      if (check.payload.password !== undefined) {
        payload.password = check.payload.password;
        payload.password_confirm = raw.password_confirm;
      }

      submitting = true;
      submitBtn.disabled = true;
      submitBtn.textContent = "保存中…";
      try {
        await api.put("/api/me", payload);
        showToast("资料已保存。", "ok");
        await ctx.navigate("/me?saved=1", { replace: true });
        return;
      } catch (err) {
        const message = errorMessage(err);
        msg.show(message, "error");
        showToast(message, "error");
        if (msg.node && typeof msg.node.scrollIntoView === "function") {
          msg.node.scrollIntoView({ behavior: "smooth", block: "center" });
        }
        submitting = false;
        submitBtn.disabled = false;
        submitBtn.textContent = "保存修改";
      }
    });
  } else {
    nodes.push(
      card(
        "报名资料已锁定",
        notice(
          "赛季已结束或尚未开放，报名资料暂不可修改。",
          "info",
        ),
      ),
    );
  }

  // ---- 退出登录 ----
  const logoutBtn = button("退出登录", { class: "btn-danger" });
  const logoutMsg = messageArea();
  logoutBtn.addEventListener("click", async () => {
    if (logoutBtn.disabled) return;
    if (
      typeof window !== "undefined" &&
      typeof window.confirm === "function" &&
      !window.confirm("确定退出登录吗？")
    ) {
      return;
    }
    logoutBtn.disabled = true;
    logoutBtn.textContent = "退出中…";
    logoutMsg.clear();
    try {
      await api.post("/api/logout");
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401)) {
        logoutMsg.show(errorMessage(err), "error");
        logoutBtn.disabled = false;
        logoutBtn.textContent = "退出登录";
        return;
      }
    }
    await ctx.refreshSession().catch(() => {});
    ctx.flash("已退出登录。", "ok");
    showToast("已退出登录。", "ok");
    await ctx.navigate("/", { replace: true });
  });
  nodes.push(card("账号", logoutMsg.node, el("div", { class: "form-actions" }, logoutBtn)));

  view.replaceChildren(...nodes);
  if (playerId !== null) {
    void loadCardOptions();
  }

  return () => {
    stopped = true;
    cardSeq += 1;
    if (cardModal) {
      const modal = cardModal;
      cardModal = null;
      modal.close();
    }
  };
}
