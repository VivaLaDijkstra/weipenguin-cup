// 恩怨板 `/grudges`：公开只读页。
// 仅展示成立的关系（互填宿敌 / 互填战友 / 混填按宿敌）；单向填写永不出现在
// 本页（后端不返回）。恩怨局显示交手状态（未交手已 N 期 / 已交手第 N 期
// 胜者与次数）与已结算期次的交手明细；羁绊只展示双方与成立来源。
// 每 5 秒串行轮询（后台暂停、visibilitychange 恢复、切页清理、终态停止）；
// 状态指纹变化才重绘主体，轮询错误仅在 poll-status 轻提示。

import { el } from "../dom.js";
import { honorsHubStatuses, hubPageHeader, hubNav, updateHubNav } from "../hub-nav.js";
import { api, errorMessage } from "../api.js";
import {
  card,
  link,
  loadErrorNode,
  skeletonView,
  notice,
  pageHeading,
} from "../components.js";
import { reportHref } from "../report-utils.js";
import { stageNextStep } from "../next-step.js";
import {
  GRUDGES_POLL_MS,
  encounterText,
  grudgeCounts,
  grudgeOriginBadge,
  grudgeStatusClass,
  grudgeStatusText,
  grudgesEmptyInfo,
  grudgesFingerprint,
  grudgesSummaryText,
  isGrudgesTerminal,
  mixedFillDetail,
  playerName,
} from "../grudges-utils.js";

export async function renderGrudges(view, ctx) {
  view.replaceChildren(skeletonView("list"));
  let initial;
  try {
    initial = await api.get("/api/grudges");
  } catch (err) {
    view.replaceChildren(loadErrorNode(err, () => ctx.reload()));
    return;
  }

  const myIdRaw = ctx.session && ctx.session.player ? Number(ctx.session.player.player_id) : NaN;
  const myId = Number.isFinite(myIdRaw) ? myIdRaw : null;
  let honorsSummary = null;
  try {
    honorsSummary = await api.get("/api/honors?period=all");
  } catch (_err) {
    honorsSummary = null;
  }
  let data = initial;
  let lastKey = grudgesFingerprint(initial);
  let pollError = "";
  let stopped = false;
  let timer = null;
  let inFlight = false;
  let pollSeq = 0;

  const hub = hubNav("honors", "grudges", honorsHubStatuses(honorsSummary, initial));
  const heading = hubPageHeader({
    title: "恩怨板",
    subtitle: "只展示成立关系；单向填写仅存档、不公开",
    rule: "只展示成立的关系：互填宿敌 / 互填战友，混填按宿敌算；单向填写仅存档、不公开。交手数据仅来自已结算期次。",
    nav: hub,
  });
  const summaryHost = el("div");
  const grudgesHost = el("div");
  const bondsHost = el("div");
  const footerActions = el(
    "p",
    { class: "actions-row" },
    link("/standings", "查看排行榜 →", { class: "btn btn-ghost" }),
    link("/honors", "查看荣誉与名人堂 →", { class: "btn btn-ghost" }),
    link("/bracket", "查看分组与对阵 →", { class: "btn btn-ghost" }),
  );
  const footnote = el("p", { class: "footnote" });
  const pollHost = el("div", { class: "poll-status", "aria-live": "polite" });
  view.replaceChildren(
    heading,
    summaryHost,
    grudgesHost,
    bondsHost,
    footerActions,
    footnote,
    pollHost,
  );

  function updatePollNote() {
    footnote.textContent = isGrudgesTerminal(data)
      ? "本页只读；赛季已结束，不再自动刷新。"
      : `本页只读 · 每 ${Math.round(GRUDGES_POLL_MS / 1000)} 秒自动刷新（后台暂停）。`;
  }

  function updatePollError() {
    pollHost.textContent = pollError
      ? `状态刷新中…（网络异常，将自动重试：${pollError}）`
      : "";
  }

  function renderEmpty(emptyInfo) {
    const wrap = card(emptyInfo.title);
    const step = stageNextStep(
      data && data.status !== null && data.status !== undefined ? { status: data.status } : null,
      { isPlayer: myId !== null },
    );
    wrap.append(
      notice(emptyInfo.text, "info"),
      el(
        "p",
        { class: "actions-row" },
        link(step.href, step.label, { class: "btn btn-primary" }),
      ),
    );
    grudgesHost.append(wrap);
  }

  function playerNameWithMe(player) {
    const name = playerName(player);
    const pid = player && player.player_id !== undefined ? Number(player.player_id) : null;
    const mine = myId !== null && pid !== null && pid === myId;
    return el("span", { class: mine ? "grudge-player is-mine" : "grudge-player" }, name, mine ? el("span", { class: "badge badge-mine" }, "我") : null);
  }

  function renderGrudge(grudge) {
    const a = playerNameWithMe(grudge.player_a);
    const b = playerNameWithMe(grudge.player_b);
    const badge = grudgeOriginBadge(grudge);
    const node = el("div", {
      class: "grudge-item",
      "data-relation-id":
        grudge.relation_id !== null && grudge.relation_id !== undefined
          ? String(grudge.relation_id)
          : "",
    });

    node.append(
      el(
        "div",
        { class: "grudge-head" },
        el("strong", { class: "grudge-pair" }, a, " vs ", b),
        el("span", { class: badge.className }, badge.label),
      ),
      el(
        "p",
        { class: "grudge-status-line" },
        el(
          "span",
          { class: `${grudgeStatusClass(grudge)} grudge-status-badge` },
          grudgeStatusText(grudge),
        ),
      ),
    );

    const mixed = mixedFillDetail(grudge);
    if (mixed) node.append(el("p", { class: "meta" }, mixed));

    const encounters = Array.isArray(grudge.encounters) ? grudge.encounters : [];
    if (encounters.length) {
      const box = el("div", { class: "grudge-encounters" });
      box.append(el("p", { class: "subhead" }, `交手记录（${encounters.length} 次）`));
      const list = el("ul", { class: "grudge-encounter-list" });
      for (const encounter of encounters) {
        if (!encounter || typeof encounter !== "object") continue;
        const item = el("li", { class: "grudge-encounter" });
        item.append(
          el("span", { class: "grudge-encounter-text" }, encounterText(encounter, grudge)),
        );
        const href = reportHref(encounter.match_id);
        if (href) item.append(link(href, "查看单局战报 →"));
        list.append(item);
      }
      box.append(list);
      node.append(box);
    }
    return node;
  }

  function renderGrudgesList() {
    const grudges = Array.isArray(data.grudges) ? data.grudges : [];
    const wrap = card(`恩怨局（${grudges.length}）`);
    if (!grudges.length) {
      wrap.append(notice("暂无成立的恩怨局。", "info"));
      grudgesHost.append(wrap);
      return;
    }
    wrap.append(
      el(
        "p",
        { class: "meta" },
        "按成立关系列出；未交手显示已等待的已结算期数，已交手显示最近一次期次、胜者与累计交手次数。",
      ),
    );
    const list = el("div", { class: "grudge-list" });
    for (const grudge of grudges) {
      if (grudge && typeof grudge === "object") list.append(renderGrudge(grudge));
    }
    wrap.append(list);
    grudgesHost.append(wrap);
  }

  function renderBond(bond) {
    const a = playerNameWithMe(bond.player_a);
    const b = playerNameWithMe(bond.player_b);
    const badge = grudgeOriginBadge(bond);
    return el(
      "li",
      {
        class: "grudge-bond",
        "data-relation-id":
          bond.relation_id !== null && bond.relation_id !== undefined
            ? String(bond.relation_id)
            : "",
      },
      el("strong", { class: "grudge-pair" }, a, " 与 ", b),
      el("span", { class: badge.className }, badge.label),
    );
  }

  function renderBondsList() {
    const bonds = Array.isArray(data.bonds) ? data.bonds : [];
    const wrap = card(`羁绊（${bonds.length}）`);
    if (!bonds.length) {
      wrap.append(notice("暂无成立的羁绊。", "info"));
      bondsHost.append(wrap);
      return;
    }
    wrap.append(
      el("p", { class: "meta" }, "互填战友成立；羁绊不展示交手记录。"),
    );
    const list = el("ul", { class: "grudge-bond-list" });
    for (const bond of bonds) {
      if (bond && typeof bond === "object") list.append(renderBond(bond));
    }
    wrap.append(list);
    bondsHost.append(wrap);
  }

  function paint() {
    updateHubNav(hub, honorsHubStatuses(honorsSummary, data));
    summaryHost.replaceChildren();
    grudgesHost.replaceChildren();
    bondsHost.replaceChildren();
    updatePollNote();
    updatePollError();
    if (!data || typeof data !== "object") return;

    const summary = grudgesSummaryText(data);
    if (summary) {
      const wrap = card("赛季与统计");
      wrap.append(el("p", { class: "meta" }, summary));
      const counts = grudgeCounts(data);
      if (counts.settledPeriods === 0 && counts.grudges > 0) {
        wrap.append(
          el(
            "p",
            { class: "meta" },
            "当前尚无已结算期次：交手状态均为未交手；结算后自动更新。",
          ),
        );
      }
      summaryHost.append(wrap);
    }

    const emptyInfo = grudgesEmptyInfo(data);
    if (emptyInfo.empty) {
      renderEmpty(emptyInfo);
      return;
    }
    renderGrudgesList();
    renderBondsList();
  }

  async function fetchGrudges() {
    if (stopped || inFlight) return;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    const seq = ++pollSeq;
    inFlight = true;
    try {
      const fresh = await api.get("/api/grudges");
      if (stopped || seq !== pollSeq) return;
      pollError = "";
      const key = grudgesFingerprint(fresh);
      if (key !== lastKey) {
        lastKey = key;
        data = fresh;
        paint();
      } else {
        updatePollError();
        updatePollNote();
      }
    } catch (err) {
      if (stopped || seq !== pollSeq) return;
      pollError = errorMessage(err);
      updatePollError();
    } finally {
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
    if (inFlight) return;
    if (isGrudgesTerminal(data)) return;
    timer = setTimeout(() => {
      timer = null;
      fetchGrudges();
    }, GRUDGES_POLL_MS);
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
    if (isGrudgesTerminal(data)) return;
    fetchGrudges();
  }

  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", onVisibilityChange);
  }
  paint();
  schedule();

  return () => {
    stopped = true;
    pollSeq += 1;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", onVisibilityChange);
    }
  };
}
