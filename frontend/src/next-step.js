// 各主要空状态的「下一步」按钮：按赛季阶段落到报名 / 投票 / 本期 / 回首页。

export const DEFAULT_NEXT_STEP = Object.freeze({ href: "/", label: "返回赛事大厅" });

export function stageNextStep(seasonOrStatus, options = {}) {
  const opts = options && typeof options === "object" ? options : {};
  const fallback = opts.fallback || DEFAULT_NEXT_STEP;
  const isPlayer = Boolean(opts.isPlayer);
  const status =
    typeof seasonOrStatus === "string"
      ? seasonOrStatus
      : seasonOrStatus && typeof seasonOrStatus === "object"
        ? seasonOrStatus.status
        : null;
  if (status === "signup") {
    return isPlayer
      ? { href: "/me", label: "查看我的报名" }
      : { href: "/signup", label: "去报名" };
  }
  if (status === "score_public" || status === "score_locked") {
    return { href: "/scoreboard", label: "查看分数公示" };
  }
  if (status === "captain_vote") return { href: "/vote", label: "去投票选话事人" };
  if (status === "captains_set") return { href: "/vote", label: "查看投票结果" };
  if (status === "ongoing") return { href: "/period", label: "查看本期出勤" };
  return { href: fallback.href, label: fallback.label };
}
