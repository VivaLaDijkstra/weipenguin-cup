import test from "node:test";
import assert from "node:assert/strict";

import {
  SHARE_CAPACITY_UNITS,
  SHARE_INSTRUCTIONS,
  shareDownloadFilename,
  SHARE_PAGE,
  SHARE_WIDTH,
  SHARE_HEIGHT,
  buildCardViewModel,
  buildPosterViewModel,
  buildReportViewModel,
  buildSharePages,
  cardEncounterText,
  cardScopeLabel,
  cardStatsItems,
  ellipsizeText,
  estimateTextWidth,
  formatCardRank,
  formatWinRate,
  makeLineEntriesBlock,
  normalizeCardPlayerId,
  normalizePosterRankChange,
  normalizeShareStatus,
  pageFooterLines,
  pageFooterMeta,
  paginateSections,
  posterTargetForHonors,
  reportIsOfficial,
  renderSharePages,
  shareGeneratedInfo,
  shareStatusLabel,
  sortPosterRankChanges,
  wrapText,
} from "./share-image.js";

// ---------------------------------------------------------------------------
// Helpers / fixtures
// ---------------------------------------------------------------------------

function sectionText(section) {
  const parts = [];
  for (const block of section.blocks || []) {
    if (block.kind === "lines") {
      for (const line of block.lines || []) parts.push(line.text);
    } else if (block.kind === "stats") {
      for (const item of block.items || []) parts.push(`${item.label}：${item.value}`);
    } else if (block.kind === "heading" || block.kind === "continuation") {
      parts.push(block.text);
    }
  }
  return parts.join("\n");
}

function modelText(model) {
  return (model.sections || []).map(sectionText).join("\n");
}

function rawLines(count, prefix = "L", start = 1) {
  return Array.from({ length: count }, (_, i) => ({
    text: `${prefix}${start + i}`,
    style: "body",
  }));
}

function linesBlock(count, { splittable = true, prefix = "L", start = 1 } = {}) {
  return {
    kind: "lines",
    lines: rawLines(count, prefix, start),
    units: count,
    splittable,
  };
}

function pageBlockTexts(page) {
  const out = [];
  for (const block of page.blocks || []) {
    if (Array.isArray(block.lines)) {
      for (const line of block.lines) out.push(line.text);
    } else if (block.kind === "heading" || block.kind === "continuation") {
      out.push(block.text);
    } else if (block.kind === "stats") {
      for (const item of block.items || []) out.push(`${item.label}:${item.value}`);
    }
  }
  return out;
}

function makePoster(overrides = {}) {
  return {
    available: true,
    season: { id: 1, name: "S1", status: "ongoing", periods_total: 4 },
    period: { id: 2, period_no: 2, status: "settled", settled_at: "2026-12-23T12:30:00+00:00" },
    status: "official",
    generated_at: "2026-12-23T12:30:00+00:00",
    champion: {
      team_id: 11,
      seed_no: 1,
      team_sp: 101,
      captain: { player_id: 1, nickname: "甲队长" },
      members: [
        { player_id: 1, nickname: "甲队长", role: "captain" },
        { player_id: 2, nickname: "乙宝可梦", role: "pokemon" },
        { player_id: 3, nickname: "丙宝可梦", role: "pokemon" },
      ],
      match_score: { score_a: 2, score_b: 1, winner_team: 11, status: "done" },
    },
    period_mvp: [
      { player_id: 1, nickname: "甲队长", value: 16, value_label: "本期分榜 16 分", shared_rank: 1, tied: true },
      { player_id: 2, nickname: "乙宝可梦", value: 16, value_label: "本期分榜 16 分", shared_rank: 1, tied: true },
    ],
    cumulative_leader: [
      { player_id: 1, nickname: "甲队长", value: 33, value_label: "总榜 33 分", shared_rank: 1, tied: false },
    ],
    rank_changes: [
      { player_id: 4, nickname: "丁", rank_before: 10, rank_after: 3, rank_change: 7, total_before: 5, total_after: 13, is_new_entry: false },
      { player_id: 5, nickname: "戊", rank_before: 2, rank_after: 5, rank_change: -3, total_before: 20, total_after: 14, is_new_entry: false },
      { player_id: 6, nickname: "己", rank_before: null, rank_after: 8, rank_change: null, total_before: 0, total_after: 6, is_new_entry: true },
    ],
    rank_changes_count: 3,
    ...overrides,
  };
}

function makeCard(overrides = {}) {
  return {
    season: { id: 1, name: "S1", status: "ongoing", periods_total: 4 },
    player: { player_id: 7, nickname: "甲玩家" },
    scope: "all",
    period_filter: "all",
    period: null,
    available_periods: [1, 2],
    latest_settled_period: { id: 2, period_no: 2, status: "settled" },
    status: "official",
    generated_at: "2026-12-23T12:30:00+00:00",
    has_data: true,
    rank: 3,
    total: 24,
    positive_sum: 33,
    negative_title_count: 2,
    negative_sum: -9,
    periods_played: 2,
    matches_played: 5,
    wins: 3,
    losses: 2,
    win_rate: 0.6,
    honors: [
      { code: "leader", name: "领头鹅" },
      { code: "mvp", name: "当期 MVP" },
    ],
    grudges: [
      {
        opponent_id: 8,
        opponent_nickname: "乙宿敌",
        wins: 1,
        losses: 1,
        encounters: [
          { period_no: 1, match_id: 11, winner_id: 7, winner_nickname: "甲玩家", loser_id: 8, loser_nickname: "乙宿敌" },
          { period_no: 2, match_id: 15, winner_id: 8, winner_nickname: "乙宿敌", loser_id: 7, loser_nickname: "甲玩家" },
        ],
      },
    ],
    empty_label: "暂无战绩",
    ...overrides,
  };
}

function makeReport(overrides = {}) {
  const baseMatch = {
    id: 12,
    stage: "semi",
    slot: 1,
    stage_label: "半决赛 A",
    team_a: 1,
    team_b: 2,
    team_a_info: { team_id: 1, seed_no: 1, captain_id: 10, captain_nickname: "甲话事人", team_sp: 101 },
    team_b_info: { team_id: 2, seed_no: 2, captain_id: 20, captain_nickname: "乙话事人", team_sp: 99 },
    status: "done",
    is_forfeit: false,
    winner_team: 2,
    loser_team: 1,
    score_a: 1,
    score_b: 2,
    dota_match_id: "7654321",
    note: "",
    played_at: "2026-12-23T12:30:00Z",
    recorded_at: "2026-12-23T13:00:00Z",
    members: {
      team_a: {
        members: [
          { player_id: 10, nickname: "甲话事人", role: "captain" },
          { player_id: 11, nickname: "甲宝可梦", role: "pokemon" },
        ],
      },
      team_b: {
        members: [{ player_id: 20, nickname: "乙话事人", role: "captain" }],
      },
    },
  };
  return {
    match_id: 12,
    season: { id: 1, name: "S1", status: "ongoing", periods_total: 4 },
    period: { id: 3, period_no: 2, status: "drafted" },
    stage: "semi",
    slot: 1,
    stage_label: "半决赛 A",
    label: "半决赛 A",
    match: baseMatch,
    status: "provisional",
    official: false,
    provisional: true,
    is_forfeit: false,
    forfeit: false,
    winner_team: 2,
    loser_team: 1,
    events: [
      {
        title_code: "daozhen",
        title_name: "到阵",
        delta: 1,
        player_id: 10,
        nickname: "甲话事人",
        board: "captain",
        counterpart_id: null,
        counterpart_nickname: null,
        match_id: 12,
        pick_no: null,
        note: "半决赛 A首次出场",
      },
      {
        title_code: "shouren",
        title_name: "手刃",
        delta: 7,
        player_id: 20,
        nickname: "乙话事人",
        board: "captain",
        counterpart_id: 10,
        counterpart_nickname: "甲话事人",
        match_id: 12,
        pick_no: null,
        note: "半决赛 A手刃宿敌",
      },
      {
        title_code: "meiyingguo",
        title_name: "没赢过？",
        delta: 0,
        player_id: 11,
        nickname: "甲宝可梦",
        board: "pokemon",
        counterpart_id: null,
        counterpart_nickname: null,
        match_id: 12,
        pick_no: 3,
        note: null,
      },
    ],
    title_summary: [
      { title_code: "daozhen", name: "到阵", count: 1, delta: 1 },
      { title_code: "shouren", name: "手刃", count: 1, delta: 7 },
      { title_code: "meiyingguo", name: "没赢过？", count: 1, delta: 0 },
    ],
    rank_changes: [
      {
        player_id: 20,
        nickname: "乙话事人",
        delta: 8,
        total_before: 3,
        total_after: 11,
        rank_before: 2,
        rank_after: 1,
        rank_change: 1,
        is_new: false,
        is_comeback_top: true,
        badge: "反超登顶",
      },
      {
        player_id: 10,
        nickname: "甲话事人",
        delta: 1,
        total_before: 0,
        total_after: 1,
        rank_before: null,
        rank_after: 4,
        rank_change: null,
        is_new: true,
        is_comeback_top: false,
        badge: "新上榜",
      },
      {
        player_id: 11,
        nickname: "甲宝可梦",
        delta: 0,
        total_before: 0,
        total_after: 0,
        rank_before: 3,
        rank_after: 3,
        rank_change: 0,
        is_new: false,
        is_comeback_top: false,
        badge: null,
      },
    ],
    next_match: {
      id: 13,
      stage: "semi",
      slot: 2,
      stage_label: "半决赛 B",
      team_a: 3,
      team_b: 4,
      team_a_info: { team_id: 3, seed_no: 3, captain_id: 30, captain_nickname: "丙话事人", team_sp: 90 },
      team_b_info: { team_id: 4, seed_no: 4, captain_id: 40, captain_nickname: "丁话事人", team_sp: 88 },
      members: {
        team_a: { members: [{ player_id: 30, nickname: "丙话事人", role: "captain" }] },
        team_b: { members: [{ player_id: 40, nickname: "丁话事人", role: "captain" }] },
      },
    },
    as_of: {
      settled_periods: 1,
      official: false,
      provisional: true,
      period_status: "drafted",
      included_match_ids: [12],
      all_match_ids: [12, 13, 14],
      provisional_match_ids: [12, 13, 14],
    },
    ...overrides,
  };
}

// ---------------------------------------------------------------------------
// Constants / status / timestamps
// ---------------------------------------------------------------------------

test("分享图片基础常量：固定 1080×1920 与保存提示", () => {
  assert.equal(SHARE_WIDTH, 1080);
  assert.equal(SHARE_HEIGHT, 1920);
  assert.equal(SHARE_PAGE.width, 1080);
  assert.equal(SHARE_PAGE.height, 1920);
  assert.equal(SHARE_PAGE.capacityUnits, SHARE_CAPACITY_UNITS);
  assert.ok(SHARE_PAGE.contentTop + SHARE_CAPACITY_UNITS * SHARE_PAGE.lineHeight <= SHARE_PAGE.contentBottom);
  assert.equal(SHARE_INSTRUCTIONS, "手机长按图片保存；桌面点「下载图片」或右键另存；生成失败可重试");
});

test("状态文案：正式 / 暂定", () => {
  assert.equal(normalizeShareStatus("official"), "official");
  assert.equal(normalizeShareStatus("provisional"), "provisional");
  assert.equal(normalizeShareStatus("pending"), "provisional");
  assert.equal(normalizeShareStatus(undefined), "provisional");
  assert.equal(shareStatusLabel("official"), "正式");
  assert.equal(shareStatusLabel("provisional"), "暂定");
  assert.equal(shareStatusLabel("pending"), "暂定");
  assert.equal(shareStatusLabel(""), "暂定");
  assert.equal(reportIsOfficial({ status: "official" }), true);
  assert.equal(reportIsOfficial({ official: true }), true);
  assert.equal(reportIsOfficial({ status: "provisional" }), false);
  assert.equal(reportIsOfficial(null), false);
});

test("生成时间：优先服务端 generated_at，缺失/非法回退本地时刻（Asia/Shanghai）", () => {
  const server = shareGeneratedInfo("2026-12-23T12:30:00+00:00", new Date("2026-01-01T00:00:00Z"));
  assert.equal(server.source, "server");
  assert.equal(server.text, "2026年12月23日 20:30");

  const local = shareGeneratedInfo(null, new Date("2026-12-23T12:30:00Z"));
  assert.equal(local.source, "local");
  assert.equal(local.text, "2026年12月23日 20:30");

  const invalid = shareGeneratedInfo("not-a-date", new Date("2026-12-23T12:30:00Z"));
  assert.equal(invalid.source, "local");
  assert.equal(invalid.text, "2026年12月23日 20:30");

  const empty = shareGeneratedInfo("", new Date("2026-12-23T12:30:00Z"));
  assert.equal(empty.source, "local");
});

test("normalizeCardPlayerId 只接受正整数，多来源依次回退", () => {
  assert.equal(normalizeCardPlayerId(null, undefined, "7"), 7);
  assert.equal(normalizeCardPlayerId(0, -1, "abc", 12), 12);
  assert.equal(normalizeCardPlayerId("3.5", 0, null), null);
  assert.equal(normalizeCardPlayerId(true, false, ""), null);
});

// ---------------------------------------------------------------------------
// Wrapping / ellipsis
// ---------------------------------------------------------------------------

test("wrapText：CJK 按宽度折行、不丢字符、不在行首放闭合标点", () => {
  const lines = wrapText("一二三四五六七八九十", { maxWidth: 50, fontSize: 10 });
  assert.deepEqual(lines, ["一二三四五", "六七八九十"]);
  assert.equal(lines.join(""), "一二三四五六七八九十");

  const punct = wrapText("一二三四五，六", { maxWidth: 50, fontSize: 10 });
  assert.deepEqual(punct, ["一二三四五，", "六"]);
  for (const line of punct) assert.ok(!line.startsWith("，"));

  const opening = wrapText("一二三四（五六", { maxWidth: 50, fontSize: 10 });
  assert.deepEqual(opening, ["一二三四", "（五六"]);
  for (const line of opening) assert.ok(!line.endsWith("（"));
});

test("wrapText：长昵称完整折行、保留显式换行、空文本返回空数组", () => {
  const nickname = "超级无敌长昵称ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";
  const lines = wrapText(nickname, { maxWidth: 120, fontSize: 28, bold: true });
  assert.ok(lines.length > 1);
  assert.equal(lines.join(""), nickname);
  for (const line of lines) {
    assert.ok(estimateTextWidth(line, 28, true) <= 120 + 28 * 2);
  }

  assert.deepEqual(wrapText("甲\n乙", { maxWidth: 100, fontSize: 10 }), ["甲", "乙"]);
  assert.deepEqual(wrapText("", { maxWidth: 100, fontSize: 10 }), []);
  assert.deepEqual(wrapText(null, { maxWidth: 100, fontSize: 10 }), []);
});

test("ellipsizeText：超宽单行截断并加省略号，短文本原样返回", () => {
  const short = ellipsizeText("短昵称", { maxWidth: 200, fontSize: 20 });
  assert.equal(short, "短昵称");

  const long = ellipsizeText("一二三四五六七八九十", { maxWidth: 50, fontSize: 10 });
  assert.equal(long, "一二三四…");
  assert.ok(long.endsWith("…"));
  assert.ok(estimateTextWidth(long, 10, false) <= 50);

  assert.equal(ellipsizeText("", { maxWidth: 50, fontSize: 10 }), "");
  assert.equal(ellipsizeText("甲\n乙", { maxWidth: 200, fontSize: 10 }), "甲 乙");
});

test("makeLineEntriesBlock：每条视觉行占 1 单位；超长列表项允许拆分", () => {
  const block = makeLineEntriesBlock(
    [
      { text: "标题行", style: "main", rowStart: true },
      { text: "细节", style: "detail", indent: 18 },
    ],
    { splittable: false },
  );
  assert.equal(block.kind, "lines");
  assert.equal(block.units, 2);
  assert.equal(block.lines[0].rowStart, true);
  assert.equal(block.lines[1].rowStart, false);
  assert.equal(block.lines[1].indent, 18);
  assert.equal(block.splittable, false);

  const huge = makeLineEntriesBlock(
    [{ text: "长文本" }],
    { splittable: false },
  );
  assert.ok(huge.units >= 1);
});

// ---------------------------------------------------------------------------
// Pagination
// ---------------------------------------------------------------------------

test("paginateSections：按行数容量分页，超长文本在行间拆分并带（续）标签", () => {
  const block = linesBlock(12, { splittable: true, prefix: "X" });
  const pages = paginateSections([{ key: "s", title: "段落", blocks: [block] }], {
    capacity: 8,
    minHeadingRoom: 4,
  });
  assert.equal(pages.length, 2);
  assert.equal(pages[0].used, 8);
  assert.equal(pages[0].blocks[0].kind, "heading");
  assert.equal(pages[0].blocks[0].text, "段落");
  assert.deepEqual(pages[0].blocks[1].lines.map((l) => l.text), ["X1", "X2", "X3", "X4", "X5", "X6"]);
  assert.equal(pages[1].used, 7);
  assert.equal(pages[1].blocks[0].kind, "continuation");
  assert.equal(pages[1].blocks[0].text, "段落（续）");
  assert.deepEqual(pages[1].blocks[1].lines.map((l) => l.text), ["X7", "X8", "X9", "X10", "X11", "X12"]);
  const all = pages.flatMap(pageBlockTexts).filter((t) => t.startsWith("X"));
  assert.deepEqual(all, rawLines(12, "X").map((l) => l.text));
});

test("paginateSections：标题不与内容分离，原子块整块移到下一页", () => {
  const sections = [
    { key: "a", title: "甲区", blocks: [linesBlock(6, { splittable: false, prefix: "A" })] },
    { key: "b", title: "乙区", blocks: [linesBlock(2, { splittable: false, prefix: "B" })] },
  ];
  const pages = paginateSections(sections, { capacity: 10, minHeadingRoom: 4 });
  assert.equal(pages.length, 2);
  assert.equal(pages[0].used, 8);
  assert.equal(pages[0].blocks[0].text, "甲区");
  assert.ok(!pages[0].blocks.some((b) => b.text === "乙区"));
  assert.equal(pages[1].blocks[0].kind, "heading");
  assert.equal(pages[1].blocks[0].text, "乙区");
  assert.deepEqual(pages[1].blocks[1].lines.map((l) => l.text), ["B1", "B2"]);
});

test("paginateSections：可拆分段落可与新节标题同页并续到下一页", () => {
  const sections = [
    { key: "a", title: "甲区", blocks: [linesBlock(2, { splittable: false, prefix: "A" })] },
    { key: "b", title: "乙区", blocks: [linesBlock(10, { splittable: true, prefix: "B" })] },
  ];
  const pages = paginateSections(sections, { capacity: 10, minHeadingRoom: 4 });
  assert.equal(pages.length, 2);
  assert.equal(pages[0].used, 10);
  const headings = pages[0].blocks.filter((b) => b.kind === "heading").map((b) => b.text);
  assert.deepEqual(headings, ["甲区", "乙区"]);
  const bLinesPage1 = pages[0].blocks
    .filter((b) => Array.isArray(b.lines))
    .flatMap((b) => b.lines.map((l) => l.text))
    .filter((t) => t.startsWith("B"));
  assert.deepEqual(bLinesPage1, ["B1", "B2", "B3", "B4"]);
  assert.equal(pages[1].blocks[0].kind, "continuation");
  assert.equal(pages[1].blocks[0].text, "乙区（续）");
  const bLinesPage2 = pages[1].blocks
    .filter((b) => Array.isArray(b.lines))
    .flatMap((b) => b.lines.map((l) => l.text));
  assert.deepEqual(bLinesPage2, ["B5", "B6", "B7", "B8", "B9", "B10"]);
});

test("paginateSections：跳过空节/空块，空输入返回空数组", () => {
  assert.deepEqual(paginateSections([]), []);
  assert.deepEqual(paginateSections(null), []);
  const pages = paginateSections([
    { key: "empty", title: "空节", blocks: [] },
    { key: "bad", title: "无效块", blocks: [{ kind: "lines", units: 0 }] },
    { key: "ok", title: "有效", blocks: [linesBlock(1, { prefix: "Z" })] },
  ]);
  assert.equal(pages.length, 1);
  assert.equal(pages[0].used, 3);
  assert.ok(pages[0].blocks.some((b) => b.kind === "heading" && b.text === "有效"));
});

// ---------------------------------------------------------------------------
// Page metadata / footer
// ---------------------------------------------------------------------------

test("页面页脚元数据：页码、状态、生成时间、续下页标记", () => {
  const meta = pageFooterMeta({
    page: 1,
    pages: 3,
    statusLabel: "正式",
    generatedAt: "2026年12月23日 20:30",
    seasonName: "S1",
    scene: "第 2 期",
    continued: true,
  });
  assert.deepEqual(meta, {
    pageText: "第 1 / 3 页",
    statusText: "状态：正式",
    generatedText: "生成时间：2026年12月23日 20:30",
    noteText: "续下页 →",
    seasonText: "S1 · 第 2 期",
  });
  assert.deepEqual(pageFooterLines({
    page: 1,
    pages: 3,
    statusLabel: "正式",
    generatedAt: "2026年12月23日 20:30",
    continued: true,
  }), ["第 1 / 3 页 · 状态：正式", "生成时间：2026年12月23日 20:30 · 续下页 →"]);

  const last = pageFooterMeta({
    page: 3,
    pages: 3,
    statusLabel: "暂定",
    generatedAt: "2026年12月23日 20:30",
    continued: false,
  });
  assert.equal(last.noteText, "（完）");
  assert.equal(last.statusText, "状态：暂定");
});

test("buildSharePages：每页带标题/赛季期次/页码/生成时间/状态，续页有续下页页脚", () => {
  const model = {
    kind: "poster",
    meta: {
      title: "微企鹅杯 · 当期海报",
      subtitle: "S1 · 第 2 期",
      seasonName: "S1",
      scene: "第 2 期",
      status: "official",
      statusLabel: "正式",
      generatedAt: "2026年12月23日 20:30",
    },
    sections: [
      {
        key: "a",
        title: "甲区",
        blocks: [
          linesBlock(6, { splittable: false, prefix: "A" }),
          linesBlock(3, { splittable: false, prefix: "A", start: 7 }),
        ],
      },
      { key: "b", title: "乙区", blocks: [linesBlock(5, { splittable: false, prefix: "B" })] },
    ],
  };
  const pages = buildSharePages(model, { capacity: 10 });
  assert.equal(pages.length, 3);
  assert.deepEqual(pages.map((p) => p.usedUnits), [8, 4, 7]);
  pages.forEach((page, index) => {
    assert.equal(page.page, index + 1);
    assert.equal(page.pages, 3);
    assert.equal(page.title, "微企鹅杯 · 当期海报");
    assert.equal(page.subtitle, "S1 · 第 2 期");
    assert.equal(page.seasonName, "S1");
    assert.equal(page.scene, "第 2 期");
    assert.equal(page.statusLabel, "正式");
    assert.equal(page.status, "official");
    assert.equal(page.generatedAt, "2026年12月23日 20:30");
    assert.equal(page.continued, index < 2);
    assert.equal(page.footerNote, index < 2 ? "续下页 →" : "（完）");
    assert.ok(page.usedUnits <= 10);
    const lines = pageFooterLines(page);
    assert.ok(lines[0].startsWith(`第 ${index + 1} / 3 页`));
    assert.ok(lines[0].includes("状态：正式"));
    assert.ok(lines[1].includes("生成时间：2026年12月23日 20:30"));
    if (index < 2) assert.ok(lines[1].includes("续下页 →"));
    else assert.ok(lines[1].includes("（完）"));
  });
});

test("buildSharePages：空内容也生成 1 页，默认容量不超界", () => {
  const pages = buildSharePages({ meta: { title: "空", status: "provisional" }, sections: [] });
  assert.equal(pages.length, 1);
  assert.equal(pages[0].page, 1);
  assert.equal(pages[0].pages, 1);
  assert.equal(pages[0].statusLabel, "暂定");
  assert.equal(pages[0].continued, false);
});

// ---------------------------------------------------------------------------
// Poster view model
// ---------------------------------------------------------------------------

test("buildPosterViewModel：冠军阵容、MVP、累计榜首、名次变化与页眉页脚元数据", () => {
  const model = buildPosterViewModel(makePoster());
  assert.equal(model.kind, "poster");
  assert.equal(model.meta.title, "微企鹅杯 · 当期海报");
  assert.equal(model.meta.subtitle, "S1 · 第 2 期");
  assert.equal(model.meta.seasonName, "S1");
  assert.equal(model.meta.scene, "第 2 期");
  assert.equal(model.meta.status, "official");
  assert.equal(model.meta.statusLabel, "正式");
  assert.equal(model.meta.generatedAt, "2026年12月23日 20:30");
  assert.deepEqual(
    model.sections.map((s) => s.title),
    ["冠军阵容", "当期 MVP", "总榜累计榜首", "本期名次变化（3 人）"],
  );

  const champion = model.sections[0];
  const championText = sectionText(champion);
  assert.ok(championText.includes("第 1 号种子队 · 总 SP 101"));
  assert.ok(championText.includes("话事人：甲队长"));
  assert.ok(championText.includes("队员：乙宝可梦、丙宝可梦"));
  assert.ok(!championText.includes("甲队长（话事人）"));
  assert.ok(championText.includes("决赛比分：2 : 1"));

  const mvpText = sectionText(model.sections[1]);
  assert.ok(mvpText.includes("第 1 名（并列） · 甲队长"));
  assert.ok(mvpText.includes("第 1 名（并列） · 乙宝可梦"));
  assert.ok(mvpText.includes("本期分榜 16 分"));

  const leaderText = sectionText(model.sections[2]);
  assert.ok(leaderText.includes("第 1 名 · 甲队长"));
  assert.ok(leaderText.includes("总榜 33 分"));

  const changes = model.sections[3];
  const changeText = sectionText(changes);
  assert.ok(changeText.includes("对比基准：本期开选前累计榜"));
  // 新上榜优先，其次按变动幅度
  assert.ok(changeText.indexOf("1. 己【新上榜】") >= 0);
  assert.ok(changeText.indexOf("2. 丁") > changeText.indexOf("1. 己【新上榜】"));
  assert.ok(changeText.indexOf("3. 戊") > changeText.indexOf("2. 丁"));
  assert.ok(changeText.includes("新上榜 → 第 8 名"));
  assert.ok(changeText.includes("积分 +6 · 总分 0 → 6"));
  assert.ok(changeText.includes("第 10 名 → 第 3 名 · 上升 7 位"));
  assert.ok(changeText.includes("积分 +8 · 总分 5 → 13"));
  assert.ok(changeText.includes("第 2 名 → 第 5 名 · 下降 3 位"));
  assert.ok(changeText.includes("积分 -6 · 总分 20 → 14"));

  const pages = buildSharePages(model);
  assert.ok(pages.length >= 1);
  assert.equal(pages[0].title, "微企鹅杯 · 当期海报");
  assert.equal(pages[0].pages, pages.length);
});

test("buildPosterViewModel：空榜单/无冠军显示占位文案，缺失 generated_at 回退本地时间", () => {
  const model = buildPosterViewModel(
    makePoster({
      generated_at: undefined,
      champion: null,
      period_mvp: [],
      cumulative_leader: [],
      rank_changes: [],
      rank_changes_count: 0,
      status: "provisional",
    }),
    { now: new Date("2026-12-23T12:30:00Z") },
  );
  assert.equal(model.meta.statusLabel, "暂定");
  assert.equal(model.meta.generatedAt, "2026年12月23日 20:30");
  assert.deepEqual(
    model.sections.map((s) => s.title),
    ["冠军阵容", "当期 MVP", "总榜累计榜首", "本期名次变化（0 人）"],
  );
  const text = modelText(model);
  assert.ok(text.includes("暂无冠军信息"));
  assert.ok(text.includes("暂无当期 MVP"));
  assert.ok(text.includes("暂无累计榜首"));
  assert.ok(text.includes("本期暂无选手名次变化"));
});

test("buildPosterViewModel：available=false 抛错；无数据抛错", () => {
  assert.throws(() => buildPosterViewModel({ available: false, detail: "尚未结算" }), /尚未结算/);
  assert.throws(() => buildPosterViewModel({ available: false }), /暂无可生成的正式海报/);
  assert.throws(() => buildPosterViewModel(null), /海报数据缺失/);
});

test("normalizePosterRankChange / sortPosterRankChanges：新上榜、升降、并列/稳定排序", () => {
  assert.equal(normalizePosterRankChange(null), null);
  const newEntry = normalizePosterRankChange({
    player_id: 1,
    nickname: "甲",
    rank_before: null,
    rank_after: 5,
    total_before: 0,
    total_after: 9,
    is_new_entry: true,
  });
  assert.equal(newEntry.isNew, true);
  assert.equal(newEntry.movementKind, "new");
  assert.equal(newEntry.rankText, "新上榜 → 第 5 名");
  assert.equal(newEntry.delta, 9);
  assert.equal(newEntry.totalText, "总分 0 → 9");

  const fall = normalizePosterRankChange({
    player_id: 2,
    nickname: "乙",
    rank_before: 1,
    rank_after: 4,
    total_before: 20,
    total_after: 12,
    is_new_entry: false,
  });
  assert.equal(fall.movementKind, "down");
  assert.equal(fall.rankDelta, -3);
  assert.equal(fall.movement, "下降 3 位");
  assert.equal(fall.deltaText, "-8");

  const sorted = sortPosterRankChanges([
    { player_id: 2, nickname: "乙", rank_before: 1, rank_after: 4, total_before: 20, total_after: 12, is_new_entry: false },
    { player_id: 3, nickname: "丙", rank_before: 5, rank_after: 2, total_before: 8, total_after: 19, is_new_entry: false },
    { player_id: 1, nickname: "甲", rank_before: null, rank_after: 5, total_before: 0, total_after: 9, is_new_entry: true },
  ]);
  assert.deepEqual(sorted.map((c) => c.nickname), ["甲", "丙", "乙"]);
});

test("posterTargetForHonors：all 用最新已结算期，N 要求第 N 期已正式结算", () => {
  const settled = posterTargetForHonors(
    {
      status: "official",
      has_settled: true,
      latest_settled_period: { period_no: 2, status: "settled" },
      period: null,
    },
    "all",
  );
  assert.deepEqual(settled, { available: true, period: 2, label: "第 2 期", reason: "" });

  const noSettled = posterTargetForHonors(
    { status: "pending", has_settled: false, latest_settled_period: null, period: null },
    "all",
  );
  assert.equal(noSettled.available, false);
  assert.ok(noSettled.reason.includes("尚无已结算期次"));

  const periodSettled = posterTargetForHonors(
    { status: "official", period: { period_no: 2, status: "settled" } },
    2,
  );
  assert.deepEqual(periodSettled, { available: true, period: 2, label: "第 2 期", reason: "" });

  const periodPending = posterTargetForHonors(
    { status: "pending", period: { period_no: 3, status: "draft" } },
    "3",
  );
  assert.equal(periodPending.available, false);
  assert.equal(periodPending.period, 3);
  assert.ok(periodPending.reason.includes("第 3 期尚未正式结算"));

  const mismatched = posterTargetForHonors(
    { status: "official", period: { period_no: 1, status: "settled" } },
    2,
  );
  assert.equal(mismatched.available, false);

  assert.equal(posterTargetForHonors(null, "all").available, false);
});

// ---------------------------------------------------------------------------
// Player card view model
// ---------------------------------------------------------------------------

test("formatWinRate：比例/百分数兼容、上下文消歧、null 显示 —", () => {
  assert.equal(formatWinRate(0.6), "60%");
  assert.equal(formatWinRate(60), "60%");
  assert.equal(formatWinRate(0), "0%");
  assert.equal(formatWinRate(1), "100%");
  assert.equal(formatWinRate(0.3333), "33.3%");
  assert.equal(formatWinRate(66.666), "66.7%");
  assert.equal(formatWinRate(null), "—");
  assert.equal(formatWinRate(undefined), "—");
  assert.equal(formatWinRate("abc"), "—");
  assert.equal(formatWinRate(-1), "—");
  assert.equal(formatWinRate(1, { wins: 1, matchesPlayed: 1 }), "100%");
  assert.equal(formatWinRate(1, { wins: 1, matchesPlayed: 100 }), "1%");
  assert.equal(formatWinRate(0.5), "50%");
});

test("cardScopeLabel / formatCardRank / cardEncounterText 基础格式化", () => {
  assert.equal(cardScopeLabel({ scope: "all", latest_settled_period: { period_no: 2 } }), "全部（截至第 2 期）");
  assert.equal(cardScopeLabel({ scope: "all", latest_settled_period: null }), "全部（截至最近结算）");
  assert.equal(cardScopeLabel({ scope: 1 }), "第 1 期");
  assert.equal(cardScopeLabel({ period_filter: "3", available_periods: [1, 3] }), "第 3 期");
  assert.equal(formatCardRank(3), "第 3 名");
  assert.equal(formatCardRank(null), "—");
  assert.equal(formatCardRank(0), "—");
  assert.equal(formatCardRank("abc"), "—");
  assert.equal(
    cardEncounterText({
      period_no: 1,
      match_id: 11,
      winner_nickname: "甲",
      loser_nickname: "乙",
    }),
    "第 1 期 · 场次 #11 · 甲 胜 乙",
  );
  assert.equal(cardEncounterText(null), "");
});

test("buildCardViewModel：个人战绩卡数据、荣誉、宿敌交手记录与页脚元数据", () => {
  const model = buildCardViewModel(makeCard());
  assert.equal(model.kind, "card");
  assert.equal(model.meta.title, "微企鹅杯 · 个人战绩卡");
  assert.equal(model.meta.subtitle, "S1 · 全部（截至第 2 期）");
  assert.equal(model.meta.scene, "全部（截至第 2 期）");
  assert.equal(model.meta.statusLabel, "正式");
  assert.equal(model.meta.generatedAt, "2026年12月23日 20:30");
  assert.deepEqual(
    model.sections.map((s) => s.title),
    ["", "战绩数据", "荣誉", "已公开宿敌交手记录"],
  );

  assert.deepEqual(cardStatsItems(makeCard()), [
    { label: "总榜名次", value: "第 3 名" },
    { label: "净分", value: "24" },
    { label: "正分合计", value: "33" },
    { label: "负分称号次数", value: "2 次" },
    { label: "出场期数", value: "2 期" },
    { label: "有胜负出场局数", value: "5 局" },
    { label: "胜 / 负", value: "3 胜 2 负" },
    { label: "胜率", value: "60%" },
  ]);

  const text = modelText(model);
  assert.ok(text.includes("甲玩家"));
  assert.ok(text.includes("总榜名次：第 3 名"));
  assert.ok(text.includes("胜 / 负：3 胜 2 负"));
  assert.ok(text.includes("领头鹅"));
  assert.ok(text.includes("当期 MVP"));
  assert.ok(text.includes("对手：乙宿敌（1 胜 1 负）"));
  assert.ok(text.includes("第 1 期 · 场次 #11 · 甲玩家 胜 乙宿敌"));
  assert.ok(text.includes("第 2 期 · 场次 #15 · 乙宿敌 胜 甲玩家"));
});

test("buildCardViewModel：按期范围、无数据（零局）显示「暂无战绩」", () => {
  const periodModel = buildCardViewModel(
    makeCard({ scope: 1, period_filter: 1, period: { id: 1, period_no: 1, status: "settled" } }),
  );
  assert.equal(periodModel.meta.subtitle, "S1 · 第 1 期");
  assert.equal(periodModel.meta.scene, "第 1 期");

  const emptyModel = buildCardViewModel(
    makeCard({
      has_data: false,
      rank: null,
      total: 0,
      win_rate: null,
      honors: [],
      grudges: [],
    }),
    { now: new Date("2026-12-23T12:30:00Z") },
  );
  assert.equal(emptyModel.sections.length, 1);
  assert.equal(emptyModel.sections[0].title, "");
  const emptyText = modelText(emptyModel);
  assert.ok(emptyText.includes("暂无战绩"));
  assert.ok(emptyText.includes("范围：全部（截至第 2 期）"));
  assert.ok(!emptyText.includes("战绩数据"));
  assert.equal(emptyModel.meta.generatedAt, "2026年12月23日 20:30");

  const fallbackEmpty = buildCardViewModel(makeCard({ has_data: false, empty_label: "" }));
  assert.ok(modelText(fallbackEmpty).includes("暂无战绩"));

  const nullStats = cardStatsItems({
    rank: null,
    total: String(0),
    positive_sum: 0,
    negative_title_count: 0,
    periods_played: 0,
    matches_played: 0,
    wins: 0,
    losses: 0,
    win_rate: null,
  });
  assert.equal(nullStats[0].value, "—");
  assert.equal(nullStats[0].label, "总榜名次");
  assert.equal(nullStats[7].value, "—");
});

test("buildCardViewModel：无荣誉/无宿敌显示空态；宿敌无交手记录也显示", () => {
  const model = buildCardViewModel(
    makeCard({
      honors: [],
      grudges: [{ opponent_id: 9, opponent_nickname: "丙宿敌", wins: 0, losses: 0, encounters: [] }],
    }),
  );
  const honorText = sectionText(model.sections[2]);
  assert.ok(honorText.includes("暂无荣誉"));
  const grudgeText = sectionText(model.sections[3]);
  assert.ok(grudgeText.includes("对手：丙宿敌（0 胜 0 负）"));
  assert.ok(grudgeText.includes("尚未交手"));
});

// ---------------------------------------------------------------------------
// Report view model
// ---------------------------------------------------------------------------

test("buildReportViewModel：正式战报含阶段/双方/比分/称号/名次变化/下一场", () => {
  const data = makeReport({ status: "official", official: true, provisional: false });
  const model = buildReportViewModel(data, { now: new Date("2026-12-23T12:30:00Z") });
  assert.equal(model.kind, "report");
  assert.equal(model.meta.title, "微企鹅杯 · 单局战报");
  assert.equal(model.meta.subtitle, "S1 · 第 2 期 · 半决赛 A");
  assert.equal(model.meta.scene, "第 2 期 · 半决赛 A");
  assert.equal(model.meta.status, "official");
  assert.equal(model.meta.statusLabel, "正式");
  assert.equal(model.meta.generatedAt, "2026年12月23日 20:30");
  assert.deepEqual(
    model.sections.map((s) => s.title),
    ["对阵与胜者", "称号与得分明细（3 条）", "总榜名次变化", "下一场已确定对阵"],
  );

  const matchText = sectionText(model.sections[0]);
  assert.ok(matchText.includes("场次编号 #12"));
  assert.ok(matchText.includes("A 方：1 号种子队（甲话事人）"));
  assert.ok(matchText.includes("B 方：2 号种子队（乙话事人）（胜者）"));
  assert.ok(matchText.includes("队伍总 SP：101"));
  assert.ok(matchText.includes("成员：甲话事人（话事人）、甲宝可梦"));
  assert.ok(matchText.includes("比分：1 : 2"));
  assert.ok(matchText.includes("胜方：2 号种子队（乙话事人）"));
  assert.ok(matchText.includes("比赛时间：2026年12月23日 20:30"));
  assert.ok(!matchText.includes("暂定战报"));

  const eventsText = sectionText(model.sections[1]);
  assert.ok(eventsText.includes("称号汇总：到阵 ×1（+1） · 手刃 ×1（+7） · 没赢过？ ×1（0）"));
  assert.ok(eventsText.includes("1. 到阵 +1 · 甲话事人"));
  assert.ok(eventsText.includes("2. 手刃 +7 · 乙话事人"));
  assert.ok(eventsText.includes("3. 没赢过？ 0 · 甲宝可梦"));
  assert.ok(eventsText.includes("话事人 track · 对手：甲话事人 · 半决赛 A手刃宿敌"));
  assert.ok(eventsText.includes("宝可梦 track · 第 3 手"));

  const rankText = sectionText(model.sections[2]);
  assert.ok(rankText.includes("1. 乙话事人【反超登顶】"));
  assert.ok(rankText.includes("名次 第 2 名 → 第 1 名 · 上升 1 位 · +8 分 · 总分 3 → 11"));
  assert.ok(rankText.includes("2. 甲话事人【新上榜】"));
  assert.ok(rankText.includes("名次 未上榜 → 第 4 名 · +1 分 · 总分 0 → 1"));
  assert.ok(rankText.includes("3. 甲宝可梦"));
  assert.ok(rankText.includes("名次不变"));

  const nextText = sectionText(model.sections[3]);
  assert.ok(nextText.includes("半决赛 B：3 号种子队（丙话事人） vs 4 号种子队（丁话事人）"));
  assert.ok(nextText.includes("下一场已确定双方的对阵；比赛时间待定"));
  assert.ok(nextText.includes("场次编号 #13"));
  assert.ok(nextText.includes("A 方成员：丙话事人（话事人）"));
  assert.ok(nextText.includes("B 方成员：丁话事人（话事人）"));
});

test("buildReportViewModel：暂定战报加提示、无下一场省略该节；判负场次标注", () => {
  const provisional = buildReportViewModel(
    makeReport({ next_match: null }),
    { now: new Date("2026-12-23T12:30:00Z") },
  );
  assert.equal(provisional.meta.status, "provisional");
  assert.equal(provisional.meta.statusLabel, "暂定");
  assert.deepEqual(
    provisional.sections.map((s) => s.title),
    ["对阵与胜者", "称号与得分明细（3 条）", "总榜名次变化"],
  );
  const matchText = sectionText(provisional.sections[0]);
  assert.ok(matchText.includes("暂定战报：本期尚未结算"));

  const forfeitData = makeReport({
    is_forfeit: true,
    forfeit: true,
    match: {
      ...makeReport().match,
      status: "forfeit",
      is_forfeit: true,
      forfeit: true,
    },
  });
  const forfeit = buildReportViewModel(forfeitData);
  const forfeitText = sectionText(forfeit.sections[0]);
  assert.ok(forfeitText.includes("判负/弃权"));
  assert.ok(forfeitText.includes("判负场次：本场按判负/弃权处理"));
  assert.ok(forfeitText.includes("A 方：1 号种子队（甲话事人）（判负/弃权）"));
});

test("buildReportViewModel：无称号事件/无排名变化显示空态；数据缺失抛错", () => {
  const model = buildReportViewModel(
    makeReport({ events: [], title_summary: [], rank_changes: [], next_match: null }),
  );
  assert.equal(model.sections[1].title, "称号与得分明细（0 条）");
  assert.ok(sectionText(model.sections[1]).includes("本场暂无称号得分事件"));
  assert.ok(sectionText(model.sections[2]).includes("本场没有影响总榜的选手"));
  assert.throws(() => buildReportViewModel(null), /战报数据缺失/);
});

test("buildReportViewModel：长称号事件/名次变化分页且不丢失内容", () => {
  const base = makeReport();
  const events = Array.from({ length: 40 }, (_, i) => ({
    ...base.events[1],
    title_name: i % 2 === 0 ? "手刃" : "伏诛",
    delta: i % 2 === 0 ? 7 : -7,
    nickname: `玩家${i + 1}`,
    counterpart_nickname: "对手甲",
    note: null,
  }));
  const rankChanges = Array.from({ length: 40 }, (_, i) => ({
    player_id: 100 + i,
    nickname: `选手${i + 1}`,
    delta: i % 3 === 0 ? -3 : 5,
    total_before: i,
    total_after: i + (i % 3 === 0 ? -3 : 5),
    rank_before: i + 2,
    rank_after: i + 1,
    rank_change: 1,
    is_new: false,
    is_comeback_top: false,
    badge: i === 0 ? "反超登顶" : null,
  }));
  const model = buildReportViewModel(
    makeReport({ events, rank_changes: rankChanges, next_match: null }),
  );
  const pages = buildSharePages(model);
  assert.ok(pages.length >= 2);
  for (const page of pages) {
    assert.ok(page.usedUnits <= SHARE_CAPACITY_UNITS);
    assert.equal(page.pages, pages.length);
  }
  assert.equal(pages[0].continued, true);
  assert.equal(pages[0].footerNote, "续下页 →");
  assert.equal(pages[pages.length - 1].continued, false);
  assert.equal(pages[pages.length - 1].footerNote, "（完）");

  // 所有完整事件/选手都出现在某一页（行未在中间截断）
  const allLines = pages.flatMap(pageBlockTexts);
  const joined = allLines.join("\n");
  assert.ok(joined.includes("1. 手刃 +7 · 玩家1"));
  assert.ok(joined.includes("40. 伏诛 -7 · 玩家40"));
  assert.ok(joined.includes("1. 选手1【反超登顶】"));
  assert.ok(joined.includes("40. 选手40"));

  const continuations = pages
    .flatMap((page) => page.blocks)
    .filter((block) => block.kind === "continuation")
    .map((block) => block.text);
  assert.ok(continuations.some((text) => text.includes("称号与得分明细（40 条）（续）")));
  assert.ok(continuations.some((text) => text.includes("总榜名次变化（续）")));
});

// ---------------------------------------------------------------------------
// Browser-only renderer guard
// ---------------------------------------------------------------------------

test("renderSharePages 在无 DOM 环境抛错，供页面显示重试", () => {
  const model = buildPosterViewModel(makePoster());
  assert.throws(() => renderSharePages(model), /当前环境不支持生成图片/);
});

test("分享图片页眉/页脚保留赛季、期次、状态与生成时间", () => {
  const model = buildPosterViewModel(makePoster());
  const pages = buildSharePages(model);
  const meta = pageFooterMeta(pages[0]);
  assert.equal(meta.pageText, `第 1 / ${pages.length} 页`);
  assert.equal(meta.statusText, "状态：正式");
  assert.equal(meta.generatedText, "生成时间：2026年12月23日 20:30");
  assert.equal(meta.seasonText, "S1 · 第 2 期");
});

test("shareDownloadFilename：清理标题并生成页码文件名", () => {
  assert.equal(shareDownloadFilename("个人战绩卡", 1, 2), "个人战绩卡-1of2.png");
  assert.equal(shareDownloadFilename("a/b:c* d", 3, 4), "a_b_c_d-3of4.png");
  assert.equal(shareDownloadFilename("", 1, 1), "微企鹅杯-1of1.png");
  assert.equal(shareDownloadFilename("x".repeat(60), 2, 2).length, 40 + "-2of2.png".length);
});
