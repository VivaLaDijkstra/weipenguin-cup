// 首页纯函数：阶段化「下一步」主行动与分数公示副标题（可在 node --test 中做状态表回归）。

import { formatDateTimeOr, formatRemaining } from "./format.js";
import { rowHighlights } from "./standings-utils.js";

/** 首页报名进度卡的真实时间文案：未确定时明确写待定，不填假日期。 */
export function homeSignupFacts(season) {
  const s = season && typeof season === "object" ? season : {};
  const closedAt = s.registration_closed_at
    ? formatDateTimeOr(s.registration_closed_at, "待群内商定")
    : "待群内商定";
  const startRaw = s.start_at || s.start_time || s.started_at || null;
  const startAt = startRaw ? formatDateTimeOr(startRaw, "待定，群内通知") : "待定，群内通知";
  return { deadlineText: closedAt, startText: startAt };
}

/** 首页报名名单：仅昵称/是否愿意当话事人；话事人候选排前，最多默认展示 20 人。 */
export function buildSignupRoster(players, limit = 20) {
  const list = (Array.isArray(players) ? players : [])
    .filter((p) => p && typeof p === "object" && typeof p.nickname === "string" && p.nickname.trim())
    .map((p) => ({
      nickname: p.nickname.trim(),
      willing_captain: Boolean(p.willing_captain),
    }));
  const captains = list.filter((p) => p.willing_captain);
  const others = list.filter((p) => !p.willing_captain);
  const sorted = [...captains, ...others];
  const safeLimit = Math.max(0, Number.isFinite(Number(limit)) ? Math.floor(Number(limit)) : 20);
  const visible = sorted.slice(0, safeLimit);
  const rest = sorted.slice(safeLimit);
  return {
    total: sorted.length,
    captainCount: captains.length,
    sorted,
    visible,
    rest,
    hasMore: rest.length > 0,
  };
}

/** 首页报名链接：使用当前站内 origin，不写死任何内部地址。 */
export function signupInviteUrl(origin) {
  const base = typeof origin === "string" && origin.trim() ? origin.trim().replace(/\/+$/, "") : "";
  return base ? `${base}/signup` : "/signup";
}

/** 首页阶段化「下一步」主行动：只突出当前最该做的一件事。 */
/** Human hint for registrants who joined after the initial roster lock. */
export function lateSignupNotice(my) {
  if (!my || my.in_initial_roster !== false) return "";
  return "你是在首轮名单锁定后报名的：可正常参赛和上车，但不参加本轮话事人投票，也不会成为话事人候选。";
}

export function homeNextAction(payload, my) {
  const season = payload && payload.season ? payload.season : null;
  const status = season ? season.status : null;
  if (!season) {
    return {
      eyebrow: "赛季尚未开始",
      title: "等待运营初始化赛季",
      text: "运营初始化并开放报名后，这里会直接告诉你下一步。",
      href: "",
      label: "",
    };
  }
  // 赛季终态优先于任何期次状态：终态后不再提示下一期/选人/发车。
  if (status === "finished") {
    return {
      eyebrow: "赛季已结束",
      title: "查看最终荣誉、榜单与各期战报",
      text: "各期正式记录与名人堂状态已保留。",
      href: "/honors",
      label: "查看荣誉与名人堂",
    };
  }
  if (status === "ended_early") {
    const settled = Math.max(0, Number(payload.settled_periods || 0));
    if (settled > 0) {
      return {
        eyebrow: "赛季提前结束",
        title: "查看已结算期次荣誉、榜单与各期战报",
        text: `已结算 ${settled} 期正式记录与名人堂状态已保留；赛季大奖空缺。`,
        href: "/honors",
        label: "查看荣誉与名人堂",
      };
    }
    return {
      eyebrow: "赛季提前结束",
      title: "赛季提前结束，尚无已结算期次",
      text: "本赛季没有产生已结算期次；可查看赛季状态与留存记录。",
      href: "/honors",
      label: "查看荣誉与名人堂",
    };
  }
  const period = payload.period || null;
  const pno = period && period.period_no ? `第 ${period.period_no} 期` : "本期";
  if (status === "signup") {
    if (!my) {
      return {
        eyebrow: "现在 · 报名进行中",
        title: "先完成报名，才能参加投票、发车和选人",
        text: `已有 ${Number(payload.signup_count || 0)} 人报名；报名截止前可随时修改资料。`,
        href: "/signup",
        label: "立即报名",
      };
    }
    return {
      eyebrow: "现在 · 报名进行中",
      title: `已报名成功：${my.nickname || "选手"}`,
      text: "报名截止前可以修改资料；也可以拉群友一起报名凑满开赛门槛。",
      href: "/me",
      label: "查看 / 修改我的报名",
    };
  }
  if (status === "score_public") {
    const extension = payload.new_feedback_open === false;
    return {
      eyebrow: extension ? "现在 · 分数公示顺延中" : "现在 · 分数公示期（24 小时）",
      title: extension ? "新建异议已截止，仅处理已提交的反馈" : "核对公示分数；有异议要趁公示期提",
      text: extension
        ? "已提交的异议仍可申诉，被举报者仍可提交说明；到期后分数自动锁定。"
        : "公示截止前可查看名单、提交分数异议或举报；到期后分数自动锁定。",
      href: "/scoreboard",
      label: "查看分数公示",
    };
  }
  if (status === "score_locked") {
    return {
      eyebrow: "现在 · 分数已锁定",
      title: "等待运营开启话事人投票",
      text: "分数和候选名单已锁定；投票开启后就能在这里投票。",
      href: "/vote",
      label: "查看投票页",
    };
  }
  if (status === "captain_vote") {
    if (my) {
      return {
        eyebrow: "现在 · 投票进行中",
        title: "投出你的一票，选出 4 位话事人",
        text: "每人最多投 4 位不同候选；截止前可随时改票。",
        href: "/vote",
        label: "去投票",
      };
    }
    return {
      eyebrow: "现在 · 投票进行中",
      title: "话事人投票进行中，登录后参与投票",
      text: "登录报名账号后可投给最多 4 位候选；游客可查看实时排名。",
      href: "/login?next=/vote",
      label: "登录投票",
      secondaryLinks: [{ href: "/vote", label: "看票数" }],
    };
  }
  const pStatus = period ? period.status : null;
  if (pStatus === "drafting") {
    return {
      eyebrow: `现在 · ${pno}选人中`,
      title: "选人进行中：查看当前轮次与待选名单",
      text: "只有轮到的队长能选人，每手 60 秒；超时会自动顺位让位。",
      href: "/draft",
      label: "进入选人",
    };
  }
  if (pStatus === "idle" || pStatus === "boarding") {
    return {
      eyebrow: `现在 · ${pno}${pStatus === "boarding" ? "已发车" : "未发车"}`,
      title:
        pStatus === "boarding"
          ? "本期已发车，上车、排队与跳车进行中"
          : "本期尚未发车，话事人入席后发车",
      text:
        pStatus === "boarding"
          ? "前 16 位在车上，满员可继续排队；在任 4 席同版确认「锁定名单并开始选人」后冻结名单并开始计时。"
          : "4 位话事人发车后可上车；前 16 位在车上，满员后排队。",
      href: "/period",
      label: "看本期名单",
    };
  }
  if (pStatus === "drafted") {
    return {
      eyebrow: `现在 · ${pno}选人完成`,
      title: "查看对阵与赛果；未结算前可看暂定榜",
      text: "三套配对方案已生成，赛果录入后自动出单局战报。",
      href: "/bracket",
      label: "看对阵",
    };
  }
  if (pStatus === "settled") {
    return {
      eyebrow: `现在 · ${pno}已结算`,
      title: "查看正式排行榜、荣誉与分享海报",
      text: "本期称号与积分已入账；下一期由运营开启。",
      href: "/standings",
      label: "查看排行榜",
    };
  }
  if (status === "captains_set") {
    return {
      eyebrow: "现在 · 话事人已产生",
      title: "4 位话事人已产生，查看投票结果",
      text: "本期名单尚未开启；运营开启后即可发车、上车。",
      href: "/vote",
      label: "查看话事人投票结果",
    };
  }
  return {
    eyebrow: "现在",
    title: "查看当前赛季状态",
    text: "选择下方入口继续。",
    href: "/scoreboard",
    label: "查看分数公示",
  };
}

/** 首页/阶段入口「分数公示」副标题；公示顺延期间只处理已有反馈。 */
export function homeScoreSubText(payload) {
  const season = payload && payload.season ? payload.season : null;
  const status = season ? season.status : null;
  if (status === "signup") return "报名截止后开启（公示 24 小时）";
  if (status === "score_public") {
    const remaining = formatRemaining(payload.score_lock_remaining_ms);
    const cutoff = `截止 ${formatDateTimeOr(season.score_lock_at)}${remaining ? ` · 剩余 ${remaining}` : ""}`;
    if (payload.new_feedback_open === false) {
      return `公示顺延中 · 仅处理已有反馈 · ${cutoff}`;
    }
    return `公示中 · ${cutoff}`;
  }
  if (status === "score_locked") return "分数已锁定 · 查看公示名单";
  if (status === "ended_early") return "赛季提前结束";
  return "查看公示名单";
}


// ---------------------------------------------------------------------------
// 赛后首页首屏：决赛结果 / 当期 MVP / 赛季总榜（纯函数组装，便于回归）
// ---------------------------------------------------------------------------

function finalOfBracket(bracket) {
  if (!bracket || typeof bracket !== "object") return null;
  if (bracket.final && typeof bracket.final === "object") return bracket.final;
  const matches = Array.isArray(bracket.matches) ? bracket.matches : [];
  return matches.find((m) => m && m.stage === "final") || null;
}

function teamSeedLabel(info, fallbackId) {
  const cap = info && info.captain && typeof info.captain === "object" ? info.captain : null;
  const capName =
    cap && cap.nickname
      ? String(cap.nickname)
      : info && info.captain_nickname
        ? String(info.captain_nickname)
        : "";
  if (capName) return `${capName}队`;
  const seed = info ? Number(info.seed_no) : NaN;
  if (Number.isFinite(seed) && seed > 0) return `${seed} 号队`;
  if (fallbackId !== null && fallbackId !== undefined) return `队 #${fallbackId}`;
  return "未知队伍";
}

function numericOrNull(value) {
  if (value === null || value === undefined || value === "") return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

/**
 * 已结算期次的赛后首屏模型；数据不完整时返回 null，由首页退回原行动入口。
 * 无比分只写胜者；判负照实标识；并列（MVP/榜单）保留多人/同名次。
 */
export function buildHomeShowcase({ bracket, honors, standings, periodNo, season } = {}) {
  const final = finalOfBracket(bracket);
  if (!final || !["done", "forfeit"].includes(final.status)) return null;
  const winnerId = numericOrNull(final.winner_team);
  if (winnerId === null) return null;
  const aId = numericOrNull(final.team_a);
  const bId = numericOrNull(final.team_b);
  let winnerSide = null;
  if (aId !== null && aId === winnerId) winnerSide = "a";
  else if (bId !== null && bId === winnerId) winnerSide = "b";
  if (!winnerSide) return null;
  const loserSide = winnerSide === "a" ? "b" : "a";
  const winnerInfo = winnerSide === "a" ? final.team_a_info : final.team_b_info;
  const loserInfo = loserSide === "a" ? final.team_a_info : final.team_b_info;
  const loserId = loserSide === "a" ? aId : bId;
  const championLabel = teamSeedLabel(winnerInfo, winnerId);
  const loserLabel = loserId !== null ? teamSeedLabel(loserInfo, loserId) : "";
  const isForfeit = final.status === "forfeit";
  const sa = numericOrNull(final.score_a);
  const sb = numericOrNull(final.score_b);
  let scoreWinner = null;
  let scoreLoser = null;
  if (sa !== null && sb !== null) {
    scoreWinner = winnerSide === "a" ? sa : sb;
    scoreLoser = winnerSide === "a" ? sb : sa;
  }
  const hasScore = scoreWinner !== null && scoreLoser !== null;
  const hasOpponent = loserId !== null;

  const rowsRaw = standings && Array.isArray(standings.rows) ? standings.rows : [];
  if (!rowsRaw.length) return null;
  const rows = rowsRaw.slice(0, 4).map((row) => ({
    rank: row.rank,
    player_id: row.player_id,
    nickname: row.nickname,
    total: row.total,
    track_captain: row.track_captain,
    track_pokemon: row.track_pokemon,
    highlights: rowHighlights(row, 2),
  }));

  let mvp = null;
  const honorsList = honors && Array.isArray(honors.honors) ? honors.honors : [];
  const mvpEntry = honorsList.find((item) => item && item.code === "period_mvp");
  if (mvpEntry && !mvpEntry.vacant) {
    const players = (Array.isArray(mvpEntry.players) ? mvpEntry.players : []).filter(
      (player) => player && player.nickname,
    );
    if (players.length) {
      const topRank = Number(players[0].rank || 1);
      const winners = players.filter((player) => Number(player.rank || 1) === topRank);
      const first = winners[0];
      const value = numericOrNull(first.value);
      mvp = {
        names: winners.map((player) => String(player.nickname)),
        tied: winners.length > 1 || Boolean(mvpEntry.tied),
        value,
        valueText:
          first.value_label ||
          (value !== null ? `本期 ${value} 分` : ""),
      };
    }
  }

  const effectivePeriodNo =
    periodNo !== null && periodNo !== undefined
      ? periodNo
      : honors && honors.period && honors.period.period_no !== undefined
        ? honors.period.period_no
        : season && season.period ? season.period.period_no : null;
  const settledPeriodsRaw =
    standings && standings.settled_periods !== undefined
      ? standings.settled_periods
      : honors && honors.settled_periods !== undefined
        ? honors.settled_periods
        : null;
  const settledPeriods = numericOrNull(settledPeriodsRaw);
  const periodsTotalRaw =
    season && season.periods_total !== undefined
      ? season.periods_total
      : standings && standings.season
        ? standings.season.periods_total
        : null;
  const periodsTotal = numericOrNull(periodsTotalRaw);

  const hasFinalId =
    final.id !== null && final.id !== undefined && String(final.id).trim() !== "";
  const reportHref = hasFinalId
    ? `/report/${final.id}`
    : effectivePeriodNo !== null && effectivePeriodNo !== undefined
      ? `/bracket?period=${effectivePeriodNo}`
      : "/bracket";
  const reportLabel = hasFinalId ? "看决赛战报" : "看对阵";
  const seasonStatus = season && season.status ? String(season.status) : null;
  return {
    periodNo: effectivePeriodNo,
    status: final.status,
    isForfeit,
    championLabel,
    loserLabel: hasOpponent ? loserLabel : "",
    hasScore,
    scoreWinner,
    scoreLoser,
    hasOpponent,
    reportHref,
    reportLabel,
    seasonStatus,
    seasonFinished: seasonStatus === "finished",
    mvp,
    standings: {
      rows,
      totalPlayers: rowsRaw.length,
      settledPeriods,
      periodsTotal,
    },
  };
}
