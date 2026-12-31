// 报名页 `/signup`：新报名表单（FR-1.2 / FR-1.3），已报名自动跳转 `/me`。

import { el } from "../dom.js";
import { api, errorMessage } from "../api.js";
import {
  buildProfileFields,
  button,
  card,
  clearFieldError,
  link,
  loadErrorNode,
  skeletonView,
  messageArea,
  notice,
  pageHeading,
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
    "报名即建立登录会话（换设备可用参赛昵称 + 本站登录密码登录）。赛季进行中可修改资料；首轮名单锁定后仍可报名（后来报名可正常参赛和上车，但不参加本轮话事人投票，也不会成为话事人候选），MMR 与是否愿意当话事人不可自行修改，赛季结束后全部锁定。",
  );

  if (!home.signup_open) {
    view.replaceChildren(
      heading,
      card(
        "当前不在报名期",
        notice("赛季已结束或尚未开放，暂时不能提交新报名。", "warning"),
        el("p", null, link("/", "回首页")),
        el("p", null, link("/login", "已有账号？登录")),
      ),
    );
    return;
  }

  const msg = messageArea();
  const form = el("form", { class: "form", novalidate: true, autocomplete: "off" });
  const fields = buildProfileFields({ mode: "signup", values: {} });
  form.append(fields.node);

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

  const cardNode = card(null, form);

  view.replaceChildren(heading, cardNode);

  let submitting = false;
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (submitting) return;
    msg.clear();
    const raw = fields.read();
    const check = validateSignupForm(raw);
    fields.setErrors(check.errors);
    if (!check.ok) {
      const errText = firstErrorMessage(check.errors);
      msg.show(errText, "error");
      showToast(errText, "error");
      return;
    }

    const payload = { ...check.payload, password_confirm: raw.password_confirm };

    submitting = true;
    submitBtn.disabled = true;
    submitBtn.textContent = "提交中…";
    try {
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
      if (msg.node && typeof msg.node.scrollIntoView === "function") {
        msg.node.scrollIntoView({ behavior: "smooth", block: "center" });
      }
      submitting = false;
      submitBtn.disabled = false;
      submitBtn.textContent = "提交报名";
    }
  });
}
