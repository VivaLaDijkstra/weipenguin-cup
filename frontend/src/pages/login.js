// 登录页 `/login`：昵称 + 密码登录（换设备 / 会话过期时使用）。

import { el } from "../dom.js";
import { api, errorMessage } from "../api.js";
import {
  button,
  card,
  field,
  link,
  messageArea,
  notice,
  pageHeading,
  passwordControl,
} from "../components.js";
import { validateLoginForm } from "../validation.js";

/** 登录后的安全站内回跳地址（仅同源绝对路径；不接受 // 或 /login 自身）。 */
export function loginNextTarget(search) {
  const raw = String(search || "");
  const query = raw.startsWith("?") ? raw.slice(1) : raw;
  let next = "";
  try {
    next = new URLSearchParams(query).get("next") || "";
  } catch (_err) {
    next = "";
  }
  next = next.trim();
  if (!next.startsWith("/") || next.startsWith("//") || next.startsWith("/login")) {
    return "/me";
  }
  return next.split("#")[0];
}

export function renderLogin(view, ctx) {
  const nextTarget = loginNextTarget(
    typeof window !== "undefined" && window.location ? window.location.search : "",
  );
  if (ctx.session.player) {
    ctx.flash("你已登录。", "info");
    ctx.navigate(nextTarget, { replace: true });
    return;
  }

  const heading = pageHeading("登录", "用报名时填写的参赛昵称和本站登录密码登录；邀请码不作为登录凭证。");
  const msg = messageArea();

  const nicknameInput = el("input", {
    type: "text",
    name: "nickname",
    autocomplete: "username",
    placeholder: "参赛昵称",
  });
  const pw = passwordControl({ name: "password", placeholder: "本站登录密码", autocomplete: "current-password", label: "本站登录密码" });
  const nicknameField = field("参赛昵称", nicknameInput);
  const passwordField = el(
    "div",
    { class: "field" },
    el("span", { class: "field-label" }, "本站登录密码"),
    pw.node,
    el(
      "span",
      { class: "field-hint" },
      "报名时设置的本站登录密码（不是 Steam 密码）；忘记密码请联系运营重置。",
    ),
    el("div", { class: "field-error", hidden: true }),
  );

  const submitBtn = button("登录", { type: "submit", class: "btn-primary btn-block" });
  const form = el(
    "form",
    { class: "form", novalidate: true },
    nicknameField,
    passwordField,
    el("div", { class: "form-actions" }, submitBtn),
  );

  const cardNode = card(
    null,
    notice("忘记密码请联系运营重置。登录状态在浏览器中保持 7 天，使用中会自动续期。", "info"),
    msg.node,
    form,
    el("p", { class: "meta" }, "还没报名？", link("/signup", "去报名")),
    el("p", { class: "meta" }, link("/", "返回赛事大厅")),
  );

  view.replaceChildren(heading, cardNode);

  let submitting = false;
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (submitting) return;
    msg.clear();
    const check = validateLoginForm({ nickname: nicknameInput.value, password: pw.input.value });
    nicknameField.classList.toggle("has-error", Boolean(check.errors.form));
    passwordField.classList.toggle("has-error", Boolean(check.errors.form));
    if (!check.ok) {
      msg.show(check.errors.form, "error");
      return;
    }
    submitting = true;
    submitBtn.disabled = true;
    submitBtn.textContent = "登录中…";
    try {
      await api.post("/api/login", check.payload);
      await ctx.refreshSession().catch(() => {});
      ctx.flash("登录成功。", "ok");
      ctx.navigate(nextTarget, { replace: true });
      return;
    } catch (err) {
      msg.show(errorMessage(err), "error");
      submitting = false;
      submitBtn.disabled = false;
      submitBtn.textContent = "登录";
    }
  });
}
