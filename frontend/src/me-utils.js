// `/me` 页面纯函数：把报名成功 / 保存成功的一次性查询参数转成内容区成功横幅文案。
// 只用于页面内反馈，不写入任何用户资料或 localStorage。

export function accountSuccessMessage(search, nickname = "") {
  const raw = typeof search === "string" ? search : "";
  const query = raw.startsWith("?") ? raw.slice(1) : raw;
  if (!query) return "";
  let params;
  try {
    params = new URLSearchParams(query);
  } catch (_err) {
    return "";
  }
  if (params.get("welcome") === "1") {
    const who = typeof nickname === "string" && nickname.trim() ? `「${nickname.trim()}」` : "";
    return `报名成功！欢迎参加微企鹅杯 S1${who ? `，${who}` : ""}。请核对下方报名资料；参赛昵称提交后不可修改，其余资料报名截止前可修改。`;
  }
  if (params.get("saved") === "1") return "资料已保存。";
  return "";
}
