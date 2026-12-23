// 玩家侧页面渲染器注册表（由 main.js 按 ROUTES[].page 查找）。

import { renderHome } from "./home.js";
import { renderSignup } from "./signup.js";
import { renderLogin } from "./login.js";
import { renderMe } from "./me.js";
import { renderScoreboard } from "./scoreboard.js";
import { renderVote } from "./vote.js";
import { renderPeriod } from "./period.js";
import { renderDraft } from "./draft.js";
import { renderBracket } from "./bracket.js";
import { renderStandings } from "./standings.js";
import { renderGrudges } from "./grudges.js";
import { renderReport } from "./report.js";
import { renderHonors } from "./honors.js";
import { renderOps } from "./ops.js";

export const PAGES = {
  home: renderHome,
  signup: renderSignup,
  login: renderLogin,
  me: renderMe,
  scoreboard: renderScoreboard,
  vote: renderVote,
  period: renderPeriod,
  draft: renderDraft,
  bracket: renderBracket,
  standings: renderStandings,
  grudges: renderGrudges,
  report: renderReport,
  honors: renderHonors,
  ops: renderOps,
};
