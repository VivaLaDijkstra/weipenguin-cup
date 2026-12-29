// 共享 UI 构件：所有文本通过 textContent 渲染（见 dom.js），触控目标 ≥44px 由 style.css 保证。

import { el } from "./dom.js";
import { errorMessage } from "./api.js";
import { clean, charLength, INTRO_MAX_LEN, PASSWORD_MIN_LEN, PASSWORD_MAX_LEN } from "./validation.js";
import { spFromMmr } from "./format.js";

export function notice(text, kind = "info") {
  return el(
    "div",
    { class: `notice notice-${kind}`, role: kind === "error" ? "alert" : undefined },
    text,
  );
}

export function card(title, ...children) {
  const node = el("section", { class: "card" });
  if (title) node.append(el("h3", { class: "card-title" }, title));
  for (const child of children) {
    if (child === null || child === undefined || child === false || child === true) continue;
    if (Array.isArray(child)) node.append(...child);
    else node.append(child);
  }
  return node;
}

export function pageHeading(title, subtitle) {
  const node = el("div", { class: "page-heading" });
  node.append(el("h2", null, title));
  if (subtitle) node.append(el("p", { class: "subtitle" }, subtitle));
  return node;
}

export function link(href, label, attrs = {}) {
  return el("a", { href, ...attrs }, label);
}

export function button(label, attrs = {}) {
  const { class: extraClass = "", type = "button", ...rest } = attrs;
  return el("button", { type, ...rest, class: `btn ${extraClass}`.trim() }, label);
}

export function messageArea() {
  const node = el("div", { class: "message-area", "aria-live": "polite" });
  return {
    node,
    clear() {
      node.replaceChildren();
    },
    show(text, kind = "info") {
      node.replaceChildren(notice(text, kind));
    },
  };
}

export function loadingView(text = "加载中…") {
  return el("p", { class: "loading", role: "status" }, text);
}

/** 页面首次加载骨架屏（避免“黑屏 / 一行加载中”），按页面类型给出近似布局。 */
export function skeletonView(kind = "generic") {
  const wrap = el("div", {
    class: `skeleton-view skeleton-${kind}`,
    role: "status",
    "aria-busy": "true",
    "aria-label": "加载中…",
  });
  wrap.append(el("span", { class: "sr-only" }, "加载中…"));
  const line = (cls = "") => el("span", { class: `skeleton-line ${cls}`.trim() });
  const block = (cls = "") => el("span", { class: `skeleton-block ${cls}`.trim() });
  const card = (...children) => el("div", { class: "skeleton-card" }, ...children);
  const heading = () =>
    el("div", { class: "skeleton-heading" }, line("w-35 title"), line("w-65"));
  if (kind === "home") {
    wrap.append(
      el(
        "div",
        { class: "skeleton-hero" },
        line("w-40"),
        line("w-70 title"),
        line("w-50"),
        el("div", { class: "skeleton-row" }, block("btn-shape"), line("w-30")),
      ),
      card(line("w-35"), line("w-65 title"), line("w-45")),
      card(line("w-30"), block("row"), block("row"), block("row"), block("row")),
    );
  } else if (kind === "list") {
    wrap.append(
      heading(),
      el("div", { class: "skeleton-toolbar" }, block("filter"), block("filter")),
      card(block("row"), block("row"), block("row"), block("row"), block("row"), block("row")),
    );
  } else if (kind === "honors") {
    wrap.append(
      el(
        "div",
        { class: "skeleton-hero" },
        line("w-30"),
        line("w-55 title"),
        line("w-35"),
      ),
      el(
        "div",
        { class: "skeleton-grid" },
        card(line("w-50"), line("w-70 title"), line("w-40")),
        card(line("w-50"), line("w-70 title"), line("w-40")),
        card(line("w-50"), line("w-70 title"), line("w-40")),
        card(line("w-50"), line("w-70 title"), line("w-40")),
      ),
      block("button-wide"),
    );
  } else if (kind === "draft") {
    wrap.append(
      el("div", { class: "skeleton-hero" }, line("w-45"), line("w-60 title")),
      card(
        line("w-35"),
        el(
          "div",
          { class: "skeleton-grid two" },
          block("tile"),
          block("tile"),
          block("tile"),
          block("tile"),
          block("tile"),
          block("tile"),
        ),
      ),
    );
  } else if (kind === "form" || kind === "profile") {
    wrap.append(
      heading(),
      card(
        line("w-40"),
        block("input"),
        line("w-35"),
        block("input"),
        line("w-40"),
        block("input"),
        line("w-30"),
        block("input"),
        block("button-wide"),
      ),
    );
  } else if (kind === "period" || kind === "cards") {
    wrap.append(
      heading(),
      card(line("w-40"), line("w-75"), block("row"), block("row")),
      card(line("w-35"), block("row"), block("row"), block("row"), block("button-wide")),
    );
  } else {
    wrap.append(
      heading(),
      card(line("w-40"), line("w-75"), line("w-55")),
      card(line("w-35"), block("row"), block("row"), block("row"), block("button-wide")),
    );
  }
  return wrap;
}

/** 复制文本到剪贴板（优先 Clipboard API，退化到临时 textarea）。 */
export async function copyText(text) {
  const value = String(text === undefined || text === null ? "" : text);
  if (!value) return false;
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(value);
      return true;
    }
  } catch (_err) {
    /* fallback below */
  }
  try {
    if (typeof document === "undefined" || !document.body) return false;
    const area = el("textarea", { value, "aria-hidden": "true" });
    area.value = value;
    area.style.position = "fixed";
    area.style.opacity = "0";
    area.style.pointerEvents = "none";
    document.body.append(area);
    area.focus();
    area.select();
    const ok = typeof document.execCommand === "function" ? document.execCommand("copy") : false;
    area.remove();
    return Boolean(ok);
  } catch (_err) {
    return false;
  }
}

export function loadErrorNode(err, onRetry) {
  const children = [notice(errorMessage(err), "error")];
  if (onRetry) children.push(button("重试", { class: "btn-primary", onclick: onRetry }));
  return card("加载失败", ...children);
}

/** A labelled form field (<label class="field">) with hint + hidden error slot. */
export function field(labelText, control, { hint = "" } = {}) {
  return el(
    "label",
    { class: "field" },
    el("span", { class: "field-label" }, labelText),
    control,
    hint ? el("span", { class: "field-hint" }, hint) : null,
    el("div", { class: "field-error", hidden: true }),
  );
}

/** A <fieldset> field group (checkboxes / multiple inputs) with legend + error slot. */
export function groupField(legendText, control, { hint = "" } = {}) {
  return el(
    "fieldset",
    { class: "field" },
    el("legend", { class: "field-label" }, legendText),
    control,
    hint ? el("span", { class: "field-hint" }, hint) : null,
    el("div", { class: "field-error", hidden: true }),
  );
}

export function setFieldError(fieldNode, message) {
  if (!fieldNode) return;
  const errNode = fieldNode.querySelector(".field-error");
  if (errNode) {
    errNode.textContent = message || "";
    errNode.hidden = !message;
  }
  fieldNode.classList.toggle("has-error", Boolean(message));
  for (const control of fieldNode.querySelectorAll("input, textarea, select")) {
    if (message) control.setAttribute("aria-invalid", "true");
    else control.removeAttribute("aria-invalid");
  }
}

export function clearFieldError(fieldNode) {
  setFieldError(fieldNode, "");
}

export function passwordControl({ name = "password", placeholder = "", autocomplete = "new-password", label = "登录密码" } = {}) {
  const input = el("input", {
    type: "password",
    name,
    placeholder,
    autocomplete,
    "aria-label": label,
  });
  const toggle = el("button", {
    type: "button",
    class: "btn btn-ghost toggle-password",
    "aria-label": "显示密码",
  }, "显示");
  toggle.addEventListener("click", () => {
    const showing = input.type === "text";
    input.type = showing ? "password" : "text";
    toggle.textContent = showing ? "显示" : "隐藏";
    toggle.setAttribute("aria-label", showing ? "显示密码" : "隐藏密码");
  });
  return { node: el("div", { class: "password-wrap" }, input, toggle), input };
}

export function positionsPicker(selected = []) {
  const chosen = new Set((selected || []).map(Number));
  const boxes = [];
  const grid = el("div", { class: "check-grid" });
  for (const pos of [1, 2, 3, 4, 5]) {
    const input = el("input", { type: "checkbox", value: String(pos), checked: chosen.has(pos) });
    boxes.push(input);
    grid.append(el("label", { class: "check-option" }, input, el("span", null, `${pos} 号位`)));
  }
  const node = groupField("常打位置（可多选，至少 1 个）", grid, {
    hint: "可多选，至少 1 个；只作参考，不设任何位置约束。",
  });
  const count = el("span", { class: "field-hint positions-count" });
  const updateCount = () => {
    count.textContent = `已选 ${boxes.filter((box) => box.checked).length} 个（可多选）`;
  };
  for (const box of boxes) box.addEventListener("change", updateCount);
  updateCount();
  node.append(count);
  return {
    node,
    getValue() {
      return boxes.filter((box) => box.checked).map((box) => Number(box.value));
    },
    setValue(values) {
      const set = new Set((values || []).map(Number));
      for (const box of boxes) box.checked = set.has(Number(box.value));
      updateCount();
    },
  };
}

export function relationKindInputs(label, values = [], hint = "") {
  const inputs = [0, 1].map((idx) =>
    el("input", {
      type: "text",
      placeholder: "对方 Steam 好友代码（5–20 位数字，可留空）",
      inputmode: "numeric",
      maxlength: "20",
      autocomplete: "off",
      "aria-label": `${label} 第 ${idx + 1} 位`,
      value: (values && values[idx]) || "",
    }),
  );
  const row = el("div", { class: "inputs-row" }, inputs);
  const node = groupField(label, row, { hint });
  return {
    node,
    getValue() {
      return inputs.map((input) => input.value);
    },
    setValue(vals) {
      inputs.forEach((input, idx) => {
        input.value = (vals && vals[idx]) || "";
      });
    },
  };
}

/**
 * Shared signup / edit-profile field set.
 * mode: "signup" (nickname editable, password required) or "edit" (nickname read-only, password optional).
 * Returns { node, read(), setErrors(errors) }.
 */
export function buildProfileFields({ mode = "signup", values = {} } = {}) {
  const v = values || {};
  const container = el("div", { class: "profile-fields" });
  const errorMap = {};

  let nicknameInput = null;
  let nicknameConfirmInput = null;
  let confirmedNickname = null;
  let syncNicknamePreview = null;
  if (mode === "signup") {
    nicknameInput = el("input", {
      type: "text",
      name: "player_nickname",
      autocomplete: "off",
      autocapitalize: "off",
      autocorrect: "off",
      spellcheck: "false",
      "data-lpignore": "true",
      "data-1p-ignore": "true",
      "data-bwignore": "true",
      "data-form-type": "other",
      placeholder: "游戏内常用昵称（1–32 字）",
      value: v.nickname || "",
    });
    const nicknameField = field("参赛昵称", nicknameInput, {
      hint: "1–32 字，同时作为登录名；请勿填真实姓名 / 公司 / 职位。",
    });
    nicknameField.insertBefore(
      el(
        "span",
        { class: "nickname-warning" },
        "⚠ 提交后不可修改，请核对浏览器是否自动填入别人的账号名。",
      ),
      nicknameField.querySelector(".field-error"),
    );
    errorMap.nickname = nicknameField;
    container.append(nicknameField);

    nicknameConfirmInput = el("input", {
      type: "checkbox",
      name: "nickname_confirmed",
      autocomplete: "off",
    });
    const nicknamePreview = el("div", {
      class: "nickname-submit-preview",
      "aria-live": "polite",
    });
    const nicknameConfirmField = el(
      "div",
      { class: "field checkbox-field nickname-confirm-field" },
      el("span", { class: "field-label" }, "提交前确认昵称"),
      el(
        "label",
        { class: "check-option nickname-confirm-option" },
        nicknameConfirmInput,
        el("span", null, "我确认昵称无误，提交后不可修改"),
      ),
      nicknamePreview,
      el(
        "span",
        { class: "field-hint" },
        "确认仅用于防误操作，不会写入报名资料。",
      ),
      el("div", { class: "field-error", hidden: true }),
    );
    const renderNicknamePreview = (shown) => {
      const previewText = shown
        ? `即将提交的参赛昵称：「${shown}」`
        : "即将提交的参赛昵称：（尚未填写）";
      if (nicknamePreview.textContent !== previewText) {
        nicknamePreview.textContent = previewText;
      }
    };
    syncNicknamePreview = () => {
      const shown = clean(nicknameInput.value);
      renderNicknamePreview(shown);
      if (nicknameConfirmInput.checked && confirmedNickname !== shown) {
        nicknameConfirmInput.checked = false;
        confirmedNickname = null;
      }
      return shown;
    };
    nicknameConfirmInput.addEventListener("change", () => {
      if (nicknameConfirmInput.checked) {
        const shown = clean(nicknameInput.value);
        renderNicknamePreview(shown);
        confirmedNickname = shown;
      } else {
        confirmedNickname = null;
      }
    });
    nicknameInput.addEventListener("input", syncNicknamePreview);
    nicknameInput.addEventListener("change", syncNicknamePreview);
    syncNicknamePreview();
    errorMap.nickname_confirmed = nicknameConfirmField;
    container.append(nicknameConfirmField);
  }

  const pw = passwordControl({
    placeholder: mode === "signup" ? `${PASSWORD_MIN_LEN}–${PASSWORD_MAX_LEN} 位本站登录密码` : "留空则不修改本站登录密码",
    label: mode === "signup" ? "本站登录密码" : "修改本站登录密码",
  });
  const pwField = el(
    "div",
    { class: "field" },
    el("span", { class: "field-label" }, mode === "signup" ? "本站登录密码" : "修改本站登录密码（可选）"),
    pw.node,
    el(
      "span",
      { class: "field-hint" },
      mode === "signup"
        ? `${PASSWORD_MIN_LEN}–${PASSWORD_MAX_LEN} 位；这是本站登录密码（不是 Steam 密码），用于换设备或会话过期时登录本站。请自行记住，忘记可找运营重置。`
        : "留空不修改；修改后请使用新的本站登录密码登录（当前会话保持）。忘记密码可找运营重置。",
    ),
    el("div", { class: "field-error", hidden: true }),
  );
  errorMap.password = pwField;
  container.append(pwField);

  const pwConfirm = passwordControl({
    name: "password_confirm",
    placeholder: mode === "signup" ? "再次输入本站登录密码" : "修改时再次输入新的本站登录密码",
    label: mode === "signup" ? "确认本站登录密码" : "确认新的本站登录密码",
  });
  const pwConfirmField = el(
    "div",
    { class: "field" },
    el(
      "span",
      { class: "field-label" },
      mode === "signup" ? "确认本站登录密码" : "确认新的本站登录密码（修改时必填）",
    ),
    pwConfirm.node,
    el(
      "span",
      { class: "field-hint" },
      mode === "signup"
        ? "再次输入上面的本站登录密码，避免输错后无法登录。忘记密码可找运营重置。"
        : "修改本站登录密码时必填且需与上面一致；不修改则留空。忘记密码可找运营重置。",
    ),
    el("div", { class: "field-error", hidden: true }),
  );
  errorMap.password_confirm = pwConfirmField;
  container.append(pwConfirmField);

  const mmrInput = el("input", {
    type: "text",
    name: "mmr",
    inputmode: "numeric",
    autocomplete: "off",
    placeholder: "例如 4850",
    value: v.mmr !== null && v.mmr !== undefined ? String(v.mmr) : "",
  });
  const spPreview = el("span", { class: "field-hint sp-preview" });
  const updateSp = () => {
    const raw = mmrInput.value.trim();
    const sp = /^[0-9]+$/.test(raw) ? spFromMmr(Number(raw)) : null;
    spPreview.textContent = sp === null ? "" : `对应 SP：${sp}（天梯分 ÷ 100，四舍五入）`;
  };
  mmrInput.addEventListener("input", updateSp);
  updateSp();
  const mmrField = field("当前天梯分（MMR）", mmrInput, {
    hint: "必填整数；须为本人主账号（大号）当前天梯分，必须已出分（不接受小号 / 借号）。SP＝实力点，供选人参考（天梯分 ÷ 100，四舍五入）。",
  });
  mmrField.append(spPreview);
  errorMap.mmr = mmrField;
  container.append(mmrField);

  const steamInput = el("input", {
    type: "text",
    name: "steam_friend_code",
    inputmode: "numeric",
    autocomplete: "off",
    placeholder: "5–20 位数字",
    value: v.steam_friend_code || "",
  });
  const steamField = field("Steam 好友代码（必填，5–20 位数字）", steamInput, {
    hint: "Steam 好友代码，5–20 位数字；仅本人与运营可见，任何公开页面都不会展示。只填好友代码，不要填写 Steam 密码或验证码。",
  });
  errorMap.steam_friend_code = steamField;
  container.append(steamField);

  const positions = positionsPicker(v.positions || []);
  errorMap.positions = positions.node;
  container.append(positions.node);

  const allies = relationKindInputs(
    "战友（最多 2 位，可选）",
    v.allies || [],
    "填对方的 Steam 好友代码，5–20 位数字；双方把自己的好友代码发给对方并互填；对方未报名时先只保存代码，不会报错。截止时统一匹配，不能填自己。",
  );
  errorMap.allies = allies.node;
  container.append(allies.node);

  const rivals = relationKindInputs(
    "宿敌（最多 2 位，可选）",
    v.rivals || [],
    "填对方的 Steam 好友代码，5–20 位数字；双方把自己的好友代码发给对方并互填；对方未报名时先只保存代码，不会报错。同一人不能同时填为战友和宿敌。",
  );
  errorMap.rivals = rivals.node;
  container.append(rivals.node);

  const introInput = el("textarea", {
    name: "intro",
    rows: "3",
    placeholder: "一句话介绍自己（可选，≤120 字）",
    value: v.intro || "",
  });
  const introCount = el("span", { class: "field-hint intro-count" });
  const updateIntroCount = () => {
    introCount.textContent = `已填 ${charLength(clean(introInput.value))} / ${INTRO_MAX_LEN} 字`;
  };
  introInput.addEventListener("input", updateIntroCount);
  updateIntroCount();
  const introField = field("自我介绍（可选）", introInput, { hint: `≤${INTRO_MAX_LEN} 字。` });
  introField.append(introCount);
  errorMap.intro = introField;
  container.append(introField);

  const willingInput = el("input", {
    type: "checkbox",
    name: "willing_captain",
    checked: Boolean(v.willing_captain),
  });
  const willingField = el(
    "div",
    { class: "field checkbox-field" },
    el("label", { class: "check-option" }, willingInput, el("span", null, "我愿意当话事人（队长）")),
    el(
      "span",
      { class: "field-hint" },
      "话事人＝队长（负责选队员）；宝可梦＝普通队员。勾选后进入话事人候选池；不勾只当宝可梦，不会被选上。报名截止前可改。",
    ),
    el("div", { class: "field-error", hidden: true }),
  );
  errorMap.willing_captain = willingField;
  container.append(willingField);

  return {
    node: container,
    read() {
      let nicknameConfirmed = false;
      if (mode === "signup" && nicknameConfirmInput && syncNicknamePreview) {
        const shown = syncNicknamePreview();
        nicknameConfirmed = Boolean(nicknameConfirmInput.checked && confirmedNickname === shown);
      }
      return {
        nickname: mode === "signup" ? nicknameInput.value : v.nickname || "",
        nicknameConfirmed,
        password: pw.input.value,
        password_confirm: pwConfirm.input.value,
        mmr: mmrInput.value,
        steam_friend_code: steamInput.value,
        positions: positions.getValue(),
        allies: allies.getValue(),
        rivals: rivals.getValue(),
        intro: introInput.value,
        willing_captain: willingInput.checked,
      };
    },
    setErrors(errors = {}) {
      let firstNode = null;
      for (const key of Object.keys(errorMap)) {
        const msg = errors[key] || "";
        setFieldError(errorMap[key], msg);
        if (msg && !firstNode) firstNode = errorMap[key];
      }
      if (firstNode) {
        if (typeof firstNode.scrollIntoView === "function") {
          firstNode.scrollIntoView({ behavior: "smooth", block: "center" });
        }
        const control = firstNode.querySelector("input, textarea, select");
        if (control && typeof control.focus === "function") {
          control.focus({ preventScroll: true });
        }
      }
    },
  };
}


let _appToastTimer = null;

/** 视口内固定 toast（写操作结果在长页面/手机上也可见）。 */
export function showToast(message, kind = "ok") {
  if (typeof document === "undefined" || !document.body) return;
  let node = document.getElementById("app-toast");
  if (!node) {
    node = el("div", { id: "app-toast", class: "app-toast", role: "status", "aria-live": "polite" });
    document.body.append(node);
  }
  node.className = `app-toast app-toast-${kind}`;
  node.textContent = message;
  node.hidden = false;
  if (_appToastTimer) clearTimeout(_appToastTimer);
  _appToastTimer = setTimeout(() => {
    const current = document.getElementById("app-toast");
    if (current) current.hidden = true;
  }, 4000);
}
