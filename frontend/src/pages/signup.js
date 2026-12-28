// 报名页 `/signup`：新报名表单（FR-1.2 / FR-1.3），已报名自动跳转 `/me`。

import { el } from "../dom.js";
import { api, errorMessage } from "../api.js";
import {
  buildProfileFields,
  button,
  card,
  clearFieldError,
  field,
  link,
  loadErrorNode,
  skeletonView,
  messageArea,
  notice,
  pageHeading,
  setFieldError,
  showToast,
} from "../components.js";
import {
  firstErrorMessage,
  validateSignupForm,
} from "../validation.js";

export async function renderSignup(view, ctx) {
  if (ctx.session.player) {
    ctx.flash("你已报名，可在这里修改报名资料。", "info");
    ctx.navigate("/me", { replace: true });
    return;
  }

  view.replaceChildren(skeletonView("form"));
  let home;
  try {
    home = await api.get("/api/home");
  } catch (err) {
    view.replaceChildren(loadErrorNode(err, () => ctx.reload()));
    return;
  }

  const heading = pageHeading(
    "报名参赛",
    "参赛昵称提交后不可修改；其余资料报名截止前可修改，截止后全部锁定。报名即建立登录会话（换设备可用参赛昵称 + 本站登录密码登录）。",
  );

  if (!home.signup_open) {
    view.replaceChildren(
      heading,
      card(
        "当前不在报名期",
        notice("报名已截止或尚未开放，暂时不能提交新报名。", "warning"),
        el("p", null, link("/", "返回赛事大厅")),
        el("p", null, link("/login", "已有账号？登录")),
      ),
    );
    return;
  }

  const msg = messageArea();
  const form = el("form", { class: "form", novalidate: true, autocomplete: "off" });
  const fields = buildProfileFields({ mode: "signup", values: {} });
  form.append(fields.node);

  // 仅当部署方配置了邀请码（/api/home 返回 invite_required）时才显示该字段；
  // 不泄露、不提示任何邀请码内容。
  let inviteInput = null;
  let inviteField = null;
  if (home.invite_required) {
    inviteInput = el("input", {
      type: "text",
      name: "invite_code",
      autocomplete: "off",
      placeholder: "群内发放的邀请码",
    });
    inviteField = field("邀请码", inviteInput, {
      hint: "本次报名需要邀请码；填错或失效会提示。提交时会先校验并记住邀请码。",
    });
    form.append(inviteField);
  }

  // 输入/勾选时清除该字段的旧校验错误与顶部旧提示（避免已填合法值仍显示红字）。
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

  const submitBtn = button("提交报名", { type: "submit", class: "btn-primary btn-block" });
  form.append(
    msg.node,
    el("div", { class: "form-actions" }, submitBtn),
    el("p", { class: "meta" }, "已有账号？", link("/login", "去登录")),
  );

  const cardNode = card(
    null,
    notice(
      "名词解释：话事人＝队长，负责选队员；宝可梦＝普通队员；SP＝由天梯分换算的实力点，供选人参考。",
      "info",
    ),
    notice(
      "Steam 好友代码，5–20 位数字；只填好友代码，不要填写 Steam 密码或验证码。下方「本站登录密码」仅用于登录本站，不是 Steam 密码。",
      "info",
    ),
    notice(
      "⚠ 参赛昵称提交后不可修改（同时作为登录名）；浏览器 / 密码管理器自动填充的昵称请务必逐字核对，提交前勾选下方确认。请填本人主账号（大号）当前天梯分，不接受小号 / 借号；不要填真实姓名、公司或职位。",
      "warning",
    ),
    form,
  );

  view.replaceChildren(heading, cardNode);

  let submitting = false;
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (submitting) return;
    msg.clear();
    const raw = fields.read();
    const check = validateSignupForm(raw);
    const invite = inviteInput ? inviteInput.value.trim() : "";
    const inviteError = inviteField && !invite ? "请填写邀请码" : "";
    fields.setErrors(check.errors);
    if (inviteField) setFieldError(inviteField, inviteError);
    if (!check.ok || inviteError) {
      const errText = inviteError && check.ok ? inviteError : firstErrorMessage(check.errors);
      if (inviteError && check.ok) {
        inviteField.scrollIntoView({ behavior: "smooth", block: "center" });
        if (typeof inviteInput.focus === "function") inviteInput.focus({ preventScroll: true });
      }
      msg.show(errText, "error");
      showToast(errText, "error");
      return;
    }

    const payload = { ...check.payload, password_confirm: raw.password_confirm };
    if (invite) payload.invite_code = invite;

    submitting = true;
    submitBtn.disabled = true;
    submitBtn.textContent = "提交中…";
    try {
      if (invite) {
        await api.post("/api/invite", { invite });
      }
      await api.post("/api/signup", payload);
      await ctx.refreshSession().catch(() => {});
      const successText = "报名成功！欢迎参加微企鹅杯 S1。";
      showToast(successText, "ok");
      await ctx.navigate("/me?welcome=1", { replace: true });
      return;
    } catch (err) {
      const message = errorMessage(err);
      msg.show(message, "error");
      showToast(message, "error");
      if (inviteField && /邀请码/.test(message)) {
        setFieldError(inviteField, message);
        inviteField.scrollIntoView({ behavior: "smooth", block: "center" });
        if (typeof inviteInput.focus === "function") inviteInput.focus({ preventScroll: true });
      } else if (msg.node && typeof msg.node.scrollIntoView === "function") {
        msg.node.scrollIntoView({ behavior: "smooth", block: "center" });
      }
      submitting = false;
      submitBtn.disabled = false;
      submitBtn.textContent = "提交报名";
    }
  });
}
