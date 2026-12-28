// FR-13.5 分享图片：纯模型/分页/格式化工具 + Canvas 2D 竖版渲染 + 预览弹窗。
// - 纯函数部分不依赖 DOM，可在 node --test 中直接导入（分页、换行、海报/战绩卡/战报模型）。
// - 画布与弹窗只在浏览器调用时访问 document/canvas；导出竖图 1080×1920 PNG data URL。
// - 所有文本通过 el()/textContent 写入，不使用 innerHTML。

import { formatDateTime } from "./format.js";
import { el } from "./dom.js";
import {
  isForfeitReport,
  nextMatchInfo,
  rankChangeInfo,
  reportEventDetailParts,
  reportEventName,
  reportEventTitle,
  reportEvents,
  reportForfeitNotice,
  reportHeadline,
  reportMatchMetaLines,
  reportRankChanges,
  reportScoreText,
  reportSides,
  reportStageLabel,
  reportStatusNotice,
  reportTitleChips,
} from "./report-utils.js";
import { formatPoints, formatSignedDelta, normalizePeriod, titleChipText } from "./standings-utils.js";

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

export const SHARE_WIDTH = 1080;
export const SHARE_HEIGHT = 1920;
export const SHARE_INSTRUCTIONS = "手机长按图片保存；桌面点「下载图片」或右键另存；生成失败可重试";
export const SHARE_LINE_HEIGHT = 44;
export const SHARE_CAPACITY_UNITS = 34;
export const SHARE_HEADING_UNITS = 2;
export const SHARE_CONTINUATION_UNITS = 1;
export const SHARE_MIN_HEADING_ROOM = 4;
export const SHARE_SPLIT_ITEM_THRESHOLD = 10;
export const SHARE_WRAP_WIDTH = 944;

export const SHARE_PAGE = Object.freeze({
  width: SHARE_WIDTH,
  height: SHARE_HEIGHT,
  paddingX: 64,
  contentWidth: 952,
  wrapWidth: SHARE_WRAP_WIDTH,
  lineHeight: SHARE_LINE_HEIGHT,
  contentTop: 200,
  contentBottom: 1720,
  capacityUnits: SHARE_CAPACITY_UNITS,
  footerDividerY: 1750,
  footerLine1Y: 1790,
  footerLine2Y: 1830,
});

export const SHARE_STATUS_LABELS = Object.freeze({
  official: "正式",
  provisional: "暂定",
});

export const SHARE_LINE_STYLES = Object.freeze({
  hero: Object.freeze({ fontSize: 40, bold: true, color: "#ffffff" }),
  main: Object.freeze({ fontSize: 30, bold: true, color: "#e8edf5" }),
  body: Object.freeze({ fontSize: 27, bold: false, color: "#e8edf5" }),
  detail: Object.freeze({ fontSize: 23, bold: false, color: "#8b94a6" }),
  accent: Object.freeze({ fontSize: 27, bold: true, color: "#9fc2ff" }),
  positive: Object.freeze({ fontSize: 27, bold: true, color: "#8be0a4" }),
  negative: Object.freeze({ fontSize: 27, bold: true, color: "#ff9b9b" }),
  warn: Object.freeze({ fontSize: 27, bold: true, color: "#ffd479" }),
  empty: Object.freeze({ fontSize: 28, bold: false, color: "#8b94a6" }),
});

// ---------------------------------------------------------------------------
// Small value helpers
// ---------------------------------------------------------------------------

function cleanText(value) {
  if (value === null || value === undefined) return "";
  return String(value).trim();
}

function toNumberOrNull(value) {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value === "boolean") return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

function playerName(player, fallback = "未知玩家") {
  if (!player || typeof player !== "object") return fallback;
  const nick = cleanText(player.nickname);
  if (nick) return nick;
  const id = toNumberOrNull(player.player_id);
  return id !== null ? `玩家 #${id}` : fallback;
}

function memberLabel(member) {
  if (!member || typeof member !== "object") return "未知玩家";
  const name = playerName(member);
  return member.isCaptain || member.role === "captain" ? `${name}（话事人）` : name;
}

/** 分享图片下载文件名：清理非法字符，避免路径/空标题。 */
export function shareDownloadFilename(title, pageNo = 1, total = 1) {
  const safeTitle =
    cleanText(title).replace(/[\\/:*?"<>|\s]+/g, "_").slice(0, 40) || "微企鹅杯";
  return `${safeTitle}-${pageNo}of${total}.png`;
}

export function normalizeShareStatus(status) {
  return status === "official" ? "official" : "provisional";
}

export function shareStatusLabel(status) {
  return SHARE_STATUS_LABELS[normalizeShareStatus(status)] || "暂定";
}

export function reportIsOfficial(data) {
  return Boolean(data && (data.status === "official" || data.official === true));
}

/** 用服务端 generated_at，缺失/非法时回退到本地生成时刻（统一按 Asia/Shanghai 展示）。 */
export function shareGeneratedInfo(generatedAt, now = new Date()) {
  if (generatedAt !== null && generatedAt !== undefined && generatedAt !== "") {
    const fromServer = formatDateTime(generatedAt);
    if (fromServer) return { text: fromServer, source: "server" };
  }
  const base = now instanceof Date ? now : new Date(now);
  const fromNow = base && !Number.isNaN(base.getTime()) ? formatDateTime(base) : "";
  return {
    text: fromNow || formatDateTime(new Date()),
    source: "local",
  };
}

export function normalizeCardPlayerId(...values) {
  for (const value of values) {
    if (value === null || value === undefined || value === "") continue;
    if (typeof value === "boolean") continue;
    const n = Number(value);
    if (Number.isInteger(n) && n > 0) return n;
  }
  return null;
}

// ---------------------------------------------------------------------------
// Text measurement / wrapping (deterministic, canvas-free)
// ---------------------------------------------------------------------------

export function charWidthRatio(ch) {
  if (!ch) return 0;
  const code = ch.codePointAt(0);
  if (
    code >= 0x1100 &&
    (code <= 0x115f ||
      code === 0x2329 ||
      code === 0x232a ||
      (code >= 0x2e80 && code <= 0xa4cf && code !== 0x303f) ||
      (code >= 0xac00 && code <= 0xd7a3) ||
      (code >= 0xf900 && code <= 0xfaff) ||
      (code >= 0xfe10 && code <= 0xfe19) ||
      (code >= 0xfe30 && code <= 0xfe6f) ||
      (code >= 0xff00 && code <= 0xff60) ||
      (code >= 0xffe0 && code <= 0xffe6) ||
      (code >= 0x1f300 && code <= 0x1faff) ||
      (code >= 0x20000 && code <= 0x3fffd))
  ) {
    return 1;
  }
  if (ch === " ") return 0.32;
  if (/[0-9]/.test(ch)) return 0.6;
  if (/[A-Z]/.test(ch)) return 0.68;
  if (/[a-z]/.test(ch)) return 0.58;
  return 0.45;
}

export function estimateTextWidth(text, fontSize = 28, bold = false) {
  const raw = text === null || text === undefined ? "" : String(text);
  let ratio = 0;
  for (const ch of raw) ratio += charWidthRatio(ch);
  return ratio * fontSize * (bold ? 1.04 : 1);
}

function isClosingPunctuation(ch) {
  return "，。、；：？！）》」』】〕〉”’%,.;:!?)]}".includes(ch);
}

function isOpeningPunctuation(ch) {
  return "（《「『【〔〈“‘([{".includes(ch);
}

/**
 * 按像素宽度折行（CJK 逐字、拉丁按估算宽度），不丢字符、不在行首放闭合标点、
 * 不在行尾留开启标点。返回各行文本数组（可能为空数组）。
 */
export function wrapText(
  text,
  { maxWidth = SHARE_WRAP_WIDTH, fontSize = 28, bold = false } = {},
) {
  const raw = text === null || text === undefined ? "" : String(text);
  if (!raw) return [];
  const limit = Math.max(fontSize, Number(maxWidth) || SHARE_WRAP_WIDTH);
  const lines = [];
  for (const paragraph of raw.replace(/\r\n?/g, "\n").split("\n")) {
    if (paragraph === "") {
      lines.push("");
      continue;
    }
    let current = "";
    let currentWidth = 0;
    for (const ch of paragraph) {
      const w = estimateTextWidth(ch, fontSize, bold);
      if (current && currentWidth + w > limit) {
        if (isClosingPunctuation(ch)) {
          current += ch;
          currentWidth += w;
          continue;
        }
        const chars = Array.from(current);
        let carry = "";
        while (chars.length > 1 && isOpeningPunctuation(chars[chars.length - 1])) {
          carry = chars.pop() + carry;
        }
        lines.push(chars.join("").trimEnd());
        current = carry + ch;
        currentWidth = estimateTextWidth(current, fontSize, bold);
      } else {
        current += ch;
        currentWidth += w;
      }
    }
    if (current) lines.push(current.trimEnd());
  }
  return lines;
}

/** 单行截断：超宽时保留尽可能多字符并以「…」结尾。 */
export function ellipsizeText(
  text,
  { maxWidth = SHARE_WRAP_WIDTH, fontSize = 28, bold = false } = {},
) {
  const raw = text === null || text === undefined ? "" : String(text).replace(/\s+/g, " ").trim();
  if (!raw) return "";
  if (estimateTextWidth(raw, fontSize, bold) <= maxWidth) return raw;
  const ellipsis = "…";
  const ellipsisWidth = estimateTextWidth(ellipsis, fontSize, bold);
  let out = "";
  let width = 0;
  for (const ch of raw) {
    const w = estimateTextWidth(ch, fontSize, bold);
    if (width + w + ellipsisWidth > maxWidth) break;
    out += ch;
    width += w;
  }
  return `${out}${ellipsis}`;
}

// ---------------------------------------------------------------------------
// Blocks & sections
// ---------------------------------------------------------------------------

/**
 * Build a line block from styled entries. Each entry: { text, style?, indent?, rowStart? }.
 * Every wrapped visual line becomes 1 unit (44px). Splittable blocks may break between lines
 * across pages; lines themselves are never cut.
 */
export function makeLineEntriesBlock(entries, { splittable = false } = {}) {
  const lines = [];
  for (const rawEntry of Array.isArray(entries) ? entries : []) {
    if (rawEntry === null || rawEntry === undefined) continue;
    const entry = typeof rawEntry === "string" ? { text: rawEntry } : rawEntry;
    if (!entry || typeof entry !== "object") continue;
    const text = entry.text === null || entry.text === undefined ? "" : String(entry.text);
    const styleKey = entry.style && SHARE_LINE_STYLES[entry.style] ? entry.style : "body";
    const st = SHARE_LINE_STYLES[styleKey];
    const indentRaw = Number(entry.indent);
    const indent = Number.isFinite(indentRaw) ? Math.max(0, indentRaw) : 0;
    const wrapped = wrapText(text, {
      maxWidth: SHARE_WRAP_WIDTH - indent,
      fontSize: st.fontSize,
      bold: st.bold,
    });
    const parts = wrapped.length ? wrapped : [""];
    for (let i = 0; i < parts.length; i += 1) {
      lines.push({
        text: parts[i],
        style: styleKey,
        indent,
        rowStart: Boolean(entry.rowStart) && i === 0,
      });
    }
  }
  const units = lines.length;
  return {
    kind: "lines",
    lines,
    units,
    splittable: Boolean(splittable) || units > SHARE_SPLIT_ITEM_THRESHOLD,
  };
}

export function paragraphBlock(text, style = "body") {
  return makeLineEntriesBlock([{ text, style }], { splittable: true });
}

export function itemBlock(entries) {
  return makeLineEntriesBlock(entries, { splittable: false });
}

export function emptyBlock(text) {
  return makeLineEntriesBlock([{ text, style: "empty" }], { splittable: true });
}

export function statsBlock(items) {
  const list = (Array.isArray(items) ? items : [])
    .filter((item) => item && typeof item === "object")
    .map((item) => ({
      label: cleanText(item.label),
      value: cleanText(item.value) || "—",
    }));
  return {
    kind: "stats",
    items: list,
    units: Math.max(1, Math.ceil(list.length / 2)) * 2,
  };
}

function makeSection(key, title, blocks) {
  return {
    key: String(key || title || "section"),
    title: title || "",
    blocks: (Array.isArray(blocks) ? blocks : []).filter(Boolean),
  };
}

// ---------------------------------------------------------------------------
// Pagination: pack sections/blocks into fixed 1080×1920 pages by line units
// ---------------------------------------------------------------------------

/**
 * Paginate sections into pages by cumulative line units.
 * - A section heading is kept with at least a few content units (no orphan heading).
 * - When a section spans pages, the new page gets a "(续)" continuation label.
 * - Splittable blocks (long paragraphs) split between full lines; atomic items move
 *   to the next page whole unless the block alone is huge.
 * Returns [{ blocks, used }].
 */
export function paginateSections(sections, options = {}) {
  const capacity = Math.max(1, Math.floor(options.capacity ?? SHARE_CAPACITY_UNITS));
  const minHeadingRoom = Math.max(1, Math.floor(options.minHeadingRoom ?? SHARE_MIN_HEADING_ROOM));
  const pages = [];
  let page = null;

  function newPage() {
    page = { blocks: [], used: 0, labels: new Set(), contentBlocks: 0 };
    pages.push(page);
  }

  function pushContent(block) {
    page.blocks.push(block);
    page.used += block.units;
    page.contentBlocks += 1;
  }

  for (const rawSection of Array.isArray(sections) ? sections : []) {
    if (!rawSection || typeof rawSection !== "object") continue;
    const title = cleanText(rawSection.title);
    const sectionKey = cleanText(rawSection.key) || title || `section-${pages.length}`;
    const blocks = (Array.isArray(rawSection.blocks) ? rawSection.blocks : []).filter(
      (block) => block && typeof block === "object" && Number.isFinite(block.units) && block.units > 0,
    );
    if (!blocks.length) continue;
    let headingEmitted = false;

    for (const block of blocks) {
      let rest = block;
      while (rest) {
        if (!page) newPage();

        if (title && !page.labels.has(sectionKey)) {
          const isContinuation = headingEmitted;
          const labelUnits = isContinuation ? SHARE_CONTINUATION_UNITS : SHARE_HEADING_UNITS;
          const minRoom = Math.min(rest.units, minHeadingRoom);
          if (page.contentBlocks > 0) {
            const canShare =
              rest.splittable === true
                ? page.used + labelUnits + minRoom <= capacity
                : page.used + labelUnits + rest.units <= capacity;
            if (!canShare) {
              newPage();
              continue;
            }
          }
          page.blocks.push({
            kind: isContinuation ? "continuation" : "heading",
            sectionKey,
            title: isContinuation ? `${title}（续）` : title,
            text: isContinuation ? `${title}（续）` : title,
            units: labelUnits,
          });
          page.used += labelUnits;
          page.labels.add(sectionKey);
          headingEmitted = true;
        }

        const space = capacity - page.used;
        if (rest.units <= space) {
          pushContent(rest);
          rest = null;
          continue;
        }

        // Try splitting between lines: for splittable blocks, or when the page has no
        // content yet (guarantee forward progress without orphaning the heading).
        const canSplit =
          Array.isArray(rest.lines) &&
          rest.lines.length > 1 &&
          (rest.splittable === true || page.contentBlocks === 0) &&
          space >= 1;
        if (canSplit) {
          const take = Math.min(space, rest.lines.length - 1);
          if (take >= 1) {
            const headLines = rest.lines.slice(0, take);
            const tailLines = rest.lines.slice(take);
            pushContent({
              kind: rest.kind || "lines",
              lines: headLines,
              units: headLines.length,
              splittable: true,
              splitTail: true,
            });
            rest = {
              kind: rest.kind || "lines",
              lines: tailLines,
              units: tailLines.length,
              splittable: true,
              splitHead: true,
            };
            newPage();
            continue;
          }
        }

        if (page.contentBlocks > 0) {
          // Move whole atomic block to a fresh page (heading/continuation re-emitted there).
          newPage();
          continue;
        }

        // Page has only a heading/continuation and the block cannot fit/split:
        // force-place to guarantee progress (not reachable with built-in block sizes).
        pushContent(rest);
        rest = null;
      }
    }
  }

  return pages
    .filter((p) => p.blocks.length > 0)
    .map((p) => ({ blocks: p.blocks, used: p.used }));
}

// ---------------------------------------------------------------------------
// Page metadata / footer helpers
// ---------------------------------------------------------------------------

export function pageFooterMeta(page) {
  const p = page && typeof page === "object" ? page : {};
  const pageNo = Number.isFinite(Number(p.page)) ? Number(p.page) : 1;
  const pages = Number.isFinite(Number(p.pages)) ? Number(p.pages) : 1;
  const seasonText = [cleanText(p.seasonName), cleanText(p.scene)].filter(Boolean).join(" · ");
  return {
    pageText: `第 ${pageNo} / ${pages} 页`,
    statusText: `状态：${cleanText(p.statusLabel) || "暂定"}`,
    generatedText: `生成时间：${cleanText(p.generatedAt) || "—"}`,
    noteText: p.continued ? "续下页 →" : "（完）",
    seasonText,
  };
}

/** 两行页脚文案（纯展示/测试用）：页码+状态 / 生成时间+续页标记。 */
export function pageFooterLines(page) {
  const meta = pageFooterMeta(page);
  return [
    `${meta.pageText} · ${meta.statusText}`,
    `${meta.generatedText} · ${meta.noteText}`,
  ];
}

function normalizeViewModelMeta(viewModel) {
  const meta = viewModel && viewModel.meta && typeof viewModel.meta === "object" ? viewModel.meta : {};
  const status = normalizeShareStatus(meta.status);
  return {
    title: cleanText(meta.title) || "微企鹅杯 · 分享图片",
    subtitle: cleanText(meta.subtitle),
    seasonName: cleanText(meta.seasonName),
    scene: cleanText(meta.scene),
    status,
    statusLabel: cleanText(meta.statusLabel) || shareStatusLabel(status),
    generatedAt: cleanText(meta.generatedAt),
    instructions: cleanText(meta.instructions) || SHARE_INSTRUCTIONS,
  };
}

/** Paginate a view model and attach page header/footer metadata to every page. */
export function buildSharePages(viewModel, options = {}) {
  const meta = normalizeViewModelMeta(viewModel);
  const sections = viewModel && Array.isArray(viewModel.sections) ? viewModel.sections : [];
  let rawPages = paginateSections(sections, options);
  if (!rawPages.length) rawPages = [{ blocks: [], used: 0 }];
  const total = rawPages.length;
  return rawPages.map((page, index) => {
    const continued = index < total - 1;
    return {
      ...meta,
      kind: viewModel && viewModel.kind ? viewModel.kind : "share",
      page: index + 1,
      pages: total,
      continued,
      footerNote: continued ? "续下页 →" : "（完）",
      blocks: page.blocks,
      usedUnits: page.used,
      capacityUnits: options.capacity ?? SHARE_CAPACITY_UNITS,
    };
  });
}

// ---------------------------------------------------------------------------
// Poster view model
// ---------------------------------------------------------------------------

function normalizeLeaderEntries(rawList) {
  if (!Array.isArray(rawList)) return [];
  return rawList
    .filter((item) => item && typeof item === "object")
    .map((item) => {
      const value = toNumberOrNull(item.value);
      const valueLabel = cleanText(item.value_label) || (value !== null ? `${formatPoints(value)} 分` : "—");
      return {
        playerId: toNumberOrNull(item.player_id),
        nickname: playerName(item),
        value,
        valueLabel,
        sharedRank: toNumberOrNull(item.shared_rank),
        tied: Boolean(item.tied),
      };
    });
}

function buildLeaderEntries(list) {
  return normalizeLeaderEntries(list).map((entry) => {
    const rankPrefix =
      entry.sharedRank !== null
        ? `第 ${entry.sharedRank} 名${entry.tied ? "（并列）" : ""} · `
        : "";
    return [
      { text: `${rankPrefix}${entry.nickname}`, style: "main", rowStart: true },
      { text: entry.valueLabel, style: "detail", indent: 18 },
    ];
  });
}

function buildPosterLeaderSection(key, title, rawList, emptyText) {
  const groups = buildLeaderEntries(rawList);
  const blocks = [];
  if (!groups.length) {
    blocks.push(emptyBlock(emptyText));
  } else {
    for (const entries of groups) blocks.push(itemBlock(entries));
  }
  return makeSection(key, title, blocks);
}

function buildPosterChampionSection(champion) {
  const blocks = [];
  if (!champion || typeof champion !== "object") {
    blocks.push(emptyBlock("暂无冠军信息。"));
    return makeSection("champion", "冠军阵容", blocks);
  }
  const seed = toNumberOrNull(champion.seed_no);
  const sp = toNumberOrNull(champion.team_sp);
  const teamBits = [];
  if (seed !== null) teamBits.push(`第 ${seed} 号种子队`);
  if (sp !== null) teamBits.push(`总 SP ${sp}`);
  if (teamBits.length) blocks.push(paragraphBlock(teamBits.join(" · "), "accent"));

  const captain = champion.captain && typeof champion.captain === "object" ? champion.captain : null;
  const captainName = captain ? playerName(captain) : "";
  if (captainName) {
    blocks.push(itemBlock([{ text: `话事人：${captainName}`, style: "main", rowStart: teamBits.length > 0 }]));
  }

  const members = Array.isArray(champion.members)
    ? champion.members.filter((member) => member && typeof member === "object")
    : [];
  const captainId = captain ? toNumberOrNull(captain.player_id) : null;
  const memberNames = [];
  for (const member of members) {
    const name = playerName(member);
    if (!name) continue;
    const memberId = toNumberOrNull(member.player_id);
    const isCaptain =
      member.role === "captain" || (captainId !== null && memberId !== null && memberId === captainId);
    if (isCaptain) continue;
    if (!memberNames.includes(name)) memberNames.push(name);
  }
  if (memberNames.length) {
    blocks.push(paragraphBlock(`队员：${memberNames.join("、")}`, "body"));
  } else if (!captainName) {
    blocks.push(emptyBlock("暂无冠军成员信息。"));
  } else {
    blocks.push(paragraphBlock("队员：暂无其他成员记录", "detail"));
  }

  const score = champion.match_score && typeof champion.match_score === "object" ? champion.match_score : null;
  if (score) {
    const scoreA = toNumberOrNull(score.score_a);
    const scoreB = toNumberOrNull(score.score_b);
    if (scoreA !== null && scoreB !== null) {
      const forfeitLabel = score.status === "forfeit" ? "（判负）" : "";
      blocks.push(paragraphBlock(`决赛比分：${scoreA} : ${scoreB}${forfeitLabel}`, "positive"));
    }
  }
  return makeSection("champion", "冠军阵容", blocks);
}

/** 海报名次变化单条：rank_before → rank_after、名次升降、积分增减、新上榜。 */
export function normalizePosterRankChange(change) {
  if (!change || typeof change !== "object") return null;
  const isNew = Boolean(change.is_new_entry ?? change.is_new);
  const before = toNumberOrNull(change.rank_before);
  const after = toNumberOrNull(change.rank_after);
  const totalBefore = toNumberOrNull(change.total_before);
  const totalAfter = toNumberOrNull(change.total_after);
  let delta = 0;
  if (totalBefore !== null && totalAfter !== null) delta = totalAfter - totalBefore;
  else {
    const rawDelta = toNumberOrNull(change.delta);
    if (rawDelta !== null) delta = rawDelta;
  }
  let rankDelta = 0;
  let movementKind = "same";
  let movement = "";
  if (isNew) {
    movementKind = "new";
    movement = "新上榜";
  } else if (before !== null && after !== null) {
    rankDelta = before - after;
    if (rankDelta > 0) {
      movementKind = "up";
      movement = `上升 ${rankDelta} 位`;
    } else if (rankDelta < 0) {
      movementKind = "down";
      movement = `下降 ${-rankDelta} 位`;
    } else {
      movementKind = "same";
      movement = "名次不变";
    }
  }
  const rankText = isNew
    ? `新上榜${after !== null ? ` → 第 ${after} 名` : ""}`
    : before !== null && after !== null
      ? `第 ${before} 名 → 第 ${after} 名`
      : after !== null
        ? `第 ${after} 名`
        : "名次未变化";
  const totalBeforeText = totalBefore === null ? "—" : formatPoints(totalBefore);
  const totalAfterText = totalAfter === null ? "—" : formatPoints(totalAfter);
  return {
    playerId: toNumberOrNull(change.player_id),
    nickname: playerName(change),
    isNew,
    rankBefore: before,
    rankAfter: after,
    rankDelta,
    movementKind,
    movement,
    rankText,
    delta,
    deltaText: formatSignedDelta(delta),
    totalBefore,
    totalAfter,
    totalText: `总分 ${totalBeforeText} → ${totalAfterText}`,
  };
}

/** 新上榜优先，其次按名次变动幅度（升/降均计），再按现名次与昵称稳定排序。 */
export function sortPosterRankChanges(changes) {
  const items = (Array.isArray(changes) ? changes : [])
    .map((change) =>
      change && typeof change === "object" && "rankDelta" in change && "movementKind" in change
        ? change
        : normalizePosterRankChange(change),
    )
    .filter(Boolean);
  return items.slice().sort((a, b) => {
    const scoreA = a.isNew ? Number.MAX_SAFE_INTEGER : Math.abs(a.rankDelta);
    const scoreB = b.isNew ? Number.MAX_SAFE_INTEGER : Math.abs(b.rankDelta);
    if (scoreB !== scoreA) return scoreB - scoreA;
    const rankA = a.rankAfter === null ? Number.MAX_SAFE_INTEGER : a.rankAfter;
    const rankB = b.rankAfter === null ? Number.MAX_SAFE_INTEGER : b.rankAfter;
    if (rankA !== rankB) return rankA - rankB;
    return String(a.nickname).localeCompare(String(b.nickname), "zh-CN");
  });
}

function buildPosterRankChangesSection(rawChanges, rawCount) {
  const normalized = (Array.isArray(rawChanges) ? rawChanges : [])
    .map(normalizePosterRankChange)
    .filter(Boolean);
  const sorted = sortPosterRankChanges(normalized);
  const countNum = toNumberOrNull(rawCount);
  const total = countNum !== null && countNum > sorted.length ? Math.trunc(countNum) : sorted.length;
  const blocks = [paragraphBlock("对比基准：本期开选前累计榜；按名次变动幅度展示全部变化。", "detail")];
  if (!sorted.length) {
    blocks.push(emptyBlock("本期暂无选手名次变化。"));
  } else {
    sorted.forEach((info, index) => {
      const main = `${index + 1}. ${info.nickname}${info.isNew ? "【新上榜】" : ""}`;
      const rankDetail = [info.rankText];
      if (info.movement && !info.isNew) rankDetail.push(info.movement);
      const deltaStyle = info.delta > 0 ? "positive" : info.delta < 0 ? "negative" : "detail";
      blocks.push(
        itemBlock([
          { text: main, style: "main", rowStart: true },
          { text: rankDetail.join(" · "), style: "detail", indent: 18 },
          {
            text: `积分 ${info.deltaText} · ${info.totalText}`,
            style: deltaStyle,
            indent: 18,
          },
        ]),
      );
    });
  }
  return makeSection("rank_changes", `本期名次变化（${total} 人）`, blocks);
}

/** Build async poster view model from GET /api/share/poster payload. */
export function buildPosterViewModel(data, options = {}) {
  if (!data || typeof data !== "object") {
    throw new Error("海报数据缺失，请重试");
  }
  if (data.available === false) {
    throw new Error(cleanText(data.detail) || "该期次暂无可生成的正式海报");
  }
  const season = data.season && typeof data.season === "object" ? data.season : {};
  const period = data.period && typeof data.period === "object" ? data.period : {};
  const periodNo = toNumberOrNull(period.period_no);
  const seasonName = cleanText(season.name) || "S1";
  const scene = periodNo !== null ? `第 ${periodNo} 期` : "当期";
  const status = normalizeShareStatus(data.status);
  const generatedAt = shareGeneratedInfo(data.generated_at, options.now).text;
  const sections = [
    buildPosterChampionSection(data.champion),
    buildPosterLeaderSection("period_mvp", "当期 MVP", data.period_mvp, "暂无当期 MVP（空榜空缺）。"),
    buildPosterLeaderSection(
      "cumulative_leader",
      "总榜累计榜首",
      data.cumulative_leader,
      "暂无累计榜首（空榜空缺）。",
    ),
    buildPosterRankChangesSection(data.rank_changes, data.rank_changes_count),
  ];
  return {
    kind: "poster",
    meta: {
      title: "微企鹅杯 · 当期海报",
      subtitle: `${seasonName} · ${scene}`,
      seasonName,
      scene,
      status,
      statusLabel: shareStatusLabel(status),
      generatedAt,
      instructions: SHARE_INSTRUCTIONS,
    },
    sections,
  };
}

/**
 * Honors 页当前筛选范围是否可生成海报：all → 最新已结算期；N → 仅当第 N 期正式结算。
 * Returns { available, period, label, reason }.
 */
export function posterTargetForHonors(data, selectedPeriod = "all") {
  const selected = normalizePeriod(selectedPeriod);
  if (!data || typeof data !== "object") {
    return { available: false, period: null, label: "", reason: "荣誉数据尚未加载。" };
  }
  if (selected === "all") {
    const latest =
      data.latest_settled_period && typeof data.latest_settled_period === "object"
        ? data.latest_settled_period
        : null;
    const no = latest ? toNumberOrNull(latest.period_no) : null;
    if (data.has_settled === false || no === null || !Number.isInteger(no) || no <= 0) {
      return { available: false, period: null, label: "", reason: "尚无已结算期次，暂不能生成当期海报。" };
    }
    return { available: true, period: no, label: `第 ${no} 期`, reason: "" };
  }
  const periodNo = selected;
  const period = data.period && typeof data.period === "object" ? data.period : null;
  const dataPeriodNo = period ? toNumberOrNull(period.period_no) : null;
  const matches = dataPeriodNo === null || dataPeriodNo === periodNo;
  const periodSettled = period ? period.status === "settled" : true;
  const settled = Boolean(matches && data.status === "official" && periodSettled);
  if (!settled) {
    return {
      available: false,
      period: periodNo,
      label: `第 ${periodNo} 期`,
      reason: `第 ${periodNo} 期尚未正式结算，暂不能生成当期海报。`,
    };
  }
  return { available: true, period: periodNo, label: `第 ${periodNo} 期`, reason: "" };
}

// ---------------------------------------------------------------------------
// Player card view model
// ---------------------------------------------------------------------------

export function cardScopeLabel(data) {
  const payload = data && typeof data === "object" ? data : {};
  const rawScope = payload.scope !== undefined ? payload.scope : payload.period_filter;
  const scope = normalizePeriod(rawScope);
  if (scope === "all") {
    const latest = payload.latest_settled_period;
    const latestNo = latest ? toNumberOrNull(latest.period_no) : null;
    if (latestNo !== null && Number.isInteger(latestNo) && latestNo > 0) {
      return `全部（截至第 ${latestNo} 期）`;
    }
    return "全部（截至最近结算）";
  }
  return `第 ${scope} 期`;
}

export function formatCardRank(rank) {
  const n = toNumberOrNull(rank);
  if (n === null || !Number.isInteger(n) || n <= 0) return "—";
  return `第 ${n} 名`;
}

/**
 * 胜率格式化：支持 0..1 比例与 0..100 百分数两种后端字段形态；
 * 传 wins/matchesPlayed 时用上下文消歧（如 1% vs 100%）。null/非法 → "—"。
 */
export function formatWinRate(winRate, options = {}) {
  if (winRate === null || winRate === undefined || winRate === "") return "—";
  const value = Number(winRate);
  if (!Number.isFinite(value) || value < 0) return "—";
  const matches = toNumberOrNull(options.matchesPlayed ?? options.matches_played);
  const wins = toNumberOrNull(options.wins);
  let percent;
  if (value > 1.0001) {
    percent = value;
  } else {
    const ratioPercent = value * 100;
    if (matches !== null && matches > 0 && wins !== null) {
      const computed = (wins / matches) * 100;
      const asRatio = Math.abs(ratioPercent - computed);
      const asPercent = Math.abs(value - computed);
      percent = asPercent < asRatio ? value : ratioPercent;
    } else {
      percent = ratioPercent;
    }
  }
  const rounded = Math.round(percent * 10) / 10;
  return `${rounded}%`;
}

export function cardStatsItems(data) {
  const payload = data && typeof data === "object" ? data : {};
  const count = (value) => {
    const n = toNumberOrNull(value);
    return n === null ? 0 : Math.trunc(n);
  };
  return [
    { label: "总榜名次", value: formatCardRank(payload.rank) },
    {
      label: "净分",
      value: payload.total === null || payload.total === undefined ? "—" : formatPoints(payload.total),
    },
    {
      label: "正分合计",
      value:
        payload.positive_sum === null || payload.positive_sum === undefined
          ? "—"
          : formatPoints(payload.positive_sum),
    },
    { label: "负分称号次数", value: `${count(payload.negative_title_count)} 次` },
    { label: "出场期数", value: `${count(payload.periods_played)} 期` },
    { label: "有胜负出场局数", value: `${count(payload.matches_played)} 局` },
    { label: "胜 / 负", value: `${count(payload.wins)} 胜 ${count(payload.losses)} 负` },
    {
      label: "胜率",
      value: formatWinRate(payload.win_rate, {
        wins: payload.wins,
        matchesPlayed: payload.matches_played,
      }),
    },
  ];
}

export function cardEncounterText(encounter) {
  if (!encounter || typeof encounter !== "object") return "";
  const periodNo = toNumberOrNull(encounter.period_no);
  const matchId = toNumberOrNull(encounter.match_id);
  const winner = cleanText(encounter.winner_nickname) || "未知玩家";
  const loser = cleanText(encounter.loser_nickname) || "未知玩家";
  const parts = [];
  if (periodNo !== null) parts.push(`第 ${periodNo} 期`);
  if (matchId !== null) parts.push(`场次 #${matchId}`);
  parts.push(`${winner} 胜 ${loser}`);
  return parts.join(" · ");
}

/** Build player card view model from GET /api/share/card/{player_id} payload. */
export function buildCardViewModel(data, options = {}) {
  if (!data || typeof data !== "object") {
    throw new Error("战绩卡数据缺失，请重试");
  }
  const season = data.season && typeof data.season === "object" ? data.season : {};
  const seasonName = cleanText(season.name) || "S1";
  const scopeLabel = cardScopeLabel(data);
  const status = normalizeShareStatus(data.status);
  const generatedAt = shareGeneratedInfo(data.generated_at, options.now).text;
  const hasData = data.has_data !== false;
  const nickname = playerName(data.player, "未知玩家");
  const sections = [];

  if (!hasData) {
    const emptyText = cleanText(data.empty_label) || "暂无战绩";
    sections.push(
      makeSection("empty", "", [
        itemBlock([
          { text: emptyText, style: "hero" },
          { text: `范围：${scopeLabel}`, style: "detail", indent: 0 },
        ]),
        paragraphBlock("该范围内尚无有效出场记录；参与对局并结算后会生成战绩。", "detail"),
      ]),
    );
  } else {
    sections.push(makeSection("player", "", [itemBlock([{ text: nickname, style: "hero" }])]));
    const stats = cardStatsItems(data);
    const statBlocks = [statsBlock(stats)];
    statBlocks.push(paragraphBlock("胜率按有胜负的出场局数计算；净分 = 全部称号得分合计。", "detail"));
    sections.push(makeSection("stats", "战绩数据", statBlocks));

    const honors = Array.isArray(data.honors)
      ? data.honors.filter((honor) => honor && typeof honor === "object")
      : [];
    const honorBlocks = [];
    if (!honors.length) {
      honorBlocks.push(emptyBlock("暂无荣誉"));
    } else {
      for (const honor of honors) {
        const name = cleanText(honor.name) || cleanText(honor.code) || "未知荣誉";
        honorBlocks.push(itemBlock([{ text: name, style: "main", rowStart: true }]));
      }
    }
    sections.push(makeSection("honors", "荣誉", honorBlocks));

    const grudges = Array.isArray(data.grudges)
      ? data.grudges.filter((grudge) => grudge && typeof grudge === "object")
      : [];
    const grudgeBlocks = [];
    if (!grudges.length) {
      grudgeBlocks.push(emptyBlock("暂无已公开宿敌交手记录"));
    } else {
      for (const grudge of grudges) {
        const opponentId = toNumberOrNull(grudge.opponent_id);
        const opponent =
          cleanText(grudge.opponent_nickname) ||
          (opponentId !== null ? `玩家 #${opponentId}` : "未知对手");
        const wins = Math.max(0, Math.trunc(toNumberOrNull(grudge.wins) ?? 0));
        const losses = Math.max(0, Math.trunc(toNumberOrNull(grudge.losses) ?? 0));
        const headerStyle = wins > losses ? "positive" : losses > wins ? "negative" : "main";
        const entries = [
          {
            text: `对手：${opponent}（${wins} 胜 ${losses} 负）`,
            style: headerStyle,
            rowStart: true,
          },
        ];
        const encounters = Array.isArray(grudge.encounters)
          ? grudge.encounters.filter((item) => item && typeof item === "object")
          : [];
        if (!encounters.length) {
          entries.push({ text: "尚未交手", style: "detail", indent: 18 });
        } else {
          for (const encounter of encounters) {
            const line = cardEncounterText(encounter);
            if (line) entries.push({ text: line, style: "detail", indent: 18 });
          }
        }
        grudgeBlocks.push(itemBlock(entries));
      }
    }
    sections.push(makeSection("grudges", "已公开宿敌交手记录", grudgeBlocks));
  }

  return {
    kind: "card",
    meta: {
      title: "微企鹅杯 · 个人战绩卡",
      subtitle: `${seasonName} · ${scopeLabel}`,
      seasonName,
      scene: scopeLabel,
      status,
      statusLabel: shareStatusLabel(status),
      generatedAt,
      instructions: SHARE_INSTRUCTIONS,
    },
    sections,
  };
}

// ---------------------------------------------------------------------------
// Match report view model
// ---------------------------------------------------------------------------

function buildReportMatchSection(data, { official, forfeit }) {
  const blocks = [];
  if (!official) blocks.push(paragraphBlock(reportStatusNotice(data), "warn"));
  const matchId = toNumberOrNull(data.match_id);
  if (matchId !== null) blocks.push(paragraphBlock(`场次编号 #${matchId}`, "detail"));

  const sides = reportSides(data);
  let sideItems = 0;
  for (const side of [sides.a, sides.b]) {
    const emptySide = side.teamId === null && side.label === "待定" && !side.members.length;
    if (emptySide) continue;
    sideItems += 1;
    const tag = side.side === "a" ? "A 方" : "B 方";
    const suffixes = [];
    if (side.isWinner) suffixes.push("胜者");
    if (side.isLoser && forfeit) suffixes.push("判负/弃权");
    const mainText = `${tag}：${side.label}${suffixes.length ? `（${suffixes.join(" · ")}）` : ""}`;
    const entries = [
      { text: mainText, style: side.isWinner ? "positive" : "main", rowStart: true },
    ];
    const bits = [];
    if (side.sp !== null) bits.push(`队伍总 SP：${side.sp}`);
    if (side.captainNickname && !side.label.includes(side.captainNickname)) {
      bits.push(`话事人：${side.captainNickname}`);
    }
    if (side.members.length) {
      bits.push(`成员：${side.members.map(memberLabel).join("、")}`);
    }
    if (bits.length) entries.push({ text: bits.join(" · "), style: "detail", indent: 18 });
    blocks.push(itemBlock(entries));
  }
  if (!sideItems) blocks.push(emptyBlock("对阵信息缺失。"));

  const score = reportScoreText(data);
  blocks.push(paragraphBlock(score ? `比分：${score}` : "比分：未记录", "accent"));
  const winnerLabel = sides.a.isWinner ? sides.a.label : sides.b.isWinner ? sides.b.label : "";
  if (winnerLabel) blocks.push(paragraphBlock(`胜方：${winnerLabel}`, "positive"));
  if (forfeit) blocks.push(paragraphBlock(reportForfeitNotice(data), "warn"));
  for (const line of reportMatchMetaLines(data)) {
    blocks.push(paragraphBlock(line, "detail"));
  }
  return makeSection("match", "对阵与胜者", blocks);
}

function buildReportEventsSection(data) {
  const events = reportEvents(data);
  const chips = reportTitleChips(data);
  const blocks = [];
  if (chips.length) {
    blocks.push(
      paragraphBlock(`称号汇总：${chips.map((item) => titleChipText(item)).join(" · ")}`, "body"),
    );
  }
  if (!events.length) {
    blocks.push(emptyBlock("本场暂无称号得分事件。"));
    return makeSection("events", "称号与得分明细（0 条）", blocks);
  }
  events.forEach((event, index) => {
    const delta = toNumberOrNull(event.delta) ?? 0;
    const style = delta > 0 ? "positive" : delta < 0 ? "negative" : "main";
    const entries = [
      {
        text: `${index + 1}. ${reportEventTitle(event)} ${formatSignedDelta(delta)} · ${reportEventName(event)}`,
        style,
        rowStart: true,
      },
    ];
    const parts = reportEventDetailParts(event);
    if (parts.length) entries.push({ text: parts.join(" · "), style: "detail", indent: 18 });
    blocks.push(itemBlock(entries));
  });
  return makeSection("events", `称号与得分明细（${events.length} 条）`, blocks);
}

function buildReportRankChangesSection(data) {
  const changes = reportRankChanges(data);
  const blocks = [];
  let rendered = 0;
  const note = "本场前后累计总榜对比（含此前已录入场次的正式/暂定增量）；「新上榜」「反超登顶」以服务端判定为准。";
  for (const change of changes) {
    const info = rankChangeInfo(change);
    if (!info) continue;
    rendered += 1;
    const main = `${rendered}. ${info.nickname}${info.badge ? `【${info.badge}】` : ""}`;
    const detailParts = [info.rankText];
    if (info.movementText) detailParts.push(info.movementText);
    detailParts.push(`${info.deltaText} 分`);
    detailParts.push(info.totalText);
    const deltaStyle = info.delta > 0 ? "positive" : info.delta < 0 ? "negative" : "detail";
    blocks.push(
      itemBlock([
        { text: main, style: "main", rowStart: true },
        { text: detailParts.join(" · "), style: deltaStyle, indent: 18 },
      ]),
    );
  }
  if (!rendered) {
    return makeSection("rank_changes", "总榜名次变化", [emptyBlock("本场没有影响总榜的选手。")]);
  }
  return makeSection("rank_changes", "总榜名次变化", [paragraphBlock(note, "detail"), ...blocks]);
}

function buildReportNextSection(next) {
  const entries = [{ text: next.text, style: "main", rowStart: true }];
  if (next.finished) {
    const bits = [];
    if (next.winnerLabel) bits.push(`胜者：${next.winnerLabel}`);
    if (next.score) bits.push(`比分：${next.score}`);
    if (next.isForfeit) bits.push("判负");
    entries.push({
      text: `本场已结束${bits.length ? ` · ${bits.join(" · ")}` : ""}。`,
      style: "detail",
      indent: 18,
    });
  } else {
    entries.push({
      text: "下一场已确定双方的对阵；比赛时间待定（以群内通知为准）。",
      style: "detail",
      indent: 18,
    });
  }
  if (next.matchId !== null) entries.push({ text: `场次编号 #${next.matchId}`, style: "detail", indent: 18 });
  if (next.membersA.length) {
    entries.push({ text: `A 方成员：${next.membersA.map(memberLabel).join("、")}`, style: "detail", indent: 18 });
  }
  if (next.membersB.length) {
    entries.push({ text: `B 方成员：${next.membersB.map(memberLabel).join("、")}`, style: "detail", indent: 18 });
  }
  return makeSection("next_match", "下一场已确定对阵", [itemBlock(entries)]);
}

/** Build match report view model from existing /api/reports/{id} page data (no new API). */
export function buildReportViewModel(data, options = {}) {
  if (!data || typeof data !== "object") {
    throw new Error("战报数据缺失，请重试");
  }
  const official = reportIsOfficial(data);
  const status = official ? "official" : "provisional";
  const season = data.season && typeof data.season === "object" ? data.season : {};
  const seasonName = cleanText(season.name) || "S1";
  const periodNo = toNumberOrNull(data.period && data.period.period_no);
  const stageLabel = reportStageLabel(data);
  const scene = periodNo !== null ? `第 ${periodNo} 期 · ${stageLabel}` : stageLabel;
  const generatedAt = shareGeneratedInfo(data.generated_at, options.now).text;
  const forfeit = isForfeitReport(data);
  const sections = [
    buildReportMatchSection(data, { official, forfeit }),
    buildReportEventsSection(data),
    buildReportRankChangesSection(data),
  ];
  const next = nextMatchInfo(data.next_match);
  if (next) sections.push(buildReportNextSection(next));
  return {
    kind: "report",
    meta: {
      title: "微企鹅杯 · 单局战报",
      subtitle: `${seasonName} · ${reportHeadline(data)}`,
      seasonName,
      scene,
      status,
      statusLabel: shareStatusLabel(status),
      generatedAt,
      instructions: SHARE_INSTRUCTIONS,
    },
    sections,
  };
}

// ---------------------------------------------------------------------------
// Canvas rendering (browser only)
// ---------------------------------------------------------------------------

function fontString(size, bold = false) {
  return `${bold ? "700" : "400"} ${size}px "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Noto Sans CJK SC", system-ui, -apple-system, sans-serif`;
}

function roundRectPath(ctx, x, y, width, height, radius) {
  const r = Math.max(0, Math.min(radius, width / 2, height / 2));
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + width, y, x + width, y + height, r);
  ctx.arcTo(x + width, y + height, x, y + height, r);
  ctx.arcTo(x, y + height, x, y, r);
  ctx.arcTo(x, y, x + width, y, r);
  ctx.closePath();
}

function measureCanvasText(ctx, text, fontSize = 28, bold = false) {
  if (ctx && typeof ctx.measureText === "function") {
    try {
      const measured = ctx.measureText(String(text));
      if (measured && Number.isFinite(measured.width)) return measured.width;
    } catch (_err) {
      /* fall through to estimate */
    }
  }
  return estimateTextWidth(text, fontSize, bold);
}

function drawStatsBlock(ctx, block, y) {
  const items = Array.isArray(block.items) ? block.items : [];
  const padX = SHARE_PAGE.paddingX;
  const contentW = SHARE_PAGE.contentWidth;
  const cols = 2;
  const gapX = 20;
  const gapY = 12;
  const rowH = SHARE_PAGE.lineHeight * 2;
  const tileW = (contentW - gapX) / cols;
  const tileH = rowH - gapY;
  items.forEach((item, index) => {
    const row = Math.floor(index / cols);
    const col = index % cols;
    const x = padX + col * (tileW + gapX);
    const tileY = y + row * rowH + gapY / 2;
    roundRectPath(ctx, x, tileY, tileW, tileH, 14);
    ctx.fillStyle = "#161b24";
    ctx.fill();
    ctx.strokeStyle = "#232a36";
    ctx.lineWidth = 1.5;
    ctx.stroke();
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillStyle = "#8b94a6";
    ctx.font = fontString(22, false);
    ctx.fillText(
      ellipsizeText(item.label || "", { maxWidth: tileW - 44, fontSize: 22, bold: false }),
      x + 22,
      tileY + 24,
    );
    ctx.fillStyle = "#e8edf5";
    ctx.font = fontString(32, true);
    ctx.fillText(
      ellipsizeText(item.value || "—", { maxWidth: tileW - 44, fontSize: 32, bold: true }),
      x + 22,
      tileY + 54,
    );
  });
}

export function drawShareBlock(ctx, block, y) {
  if (!block || typeof block !== "object") return;
  const padX = SHARE_PAGE.paddingX;
  const contentW = SHARE_PAGE.contentWidth;
  const lh = SHARE_PAGE.lineHeight;

  if (block.kind === "heading") {
    ctx.fillStyle = "#5b9cff";
    roundRectPath(ctx, padX, y + 14, 6, 52, 3);
    ctx.fill();
    ctx.fillStyle = "#e8edf5";
    ctx.font = fontString(38, true);
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(
      ellipsizeText(block.text || "", { maxWidth: contentW - 24, fontSize: 38, bold: true }),
      padX + 22,
      y + 40,
    );
    return;
  }
  if (block.kind === "continuation") {
    ctx.fillStyle = "#8b94a6";
    ctx.font = fontString(24, true);
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(
      ellipsizeText(block.text || "", { maxWidth: contentW, fontSize: 24, bold: true }),
      padX,
      y + lh / 2,
    );
    return;
  }
  if (block.kind === "stats") {
    drawStatsBlock(ctx, block, y);
    return;
  }
  if (block.kind === "spacer") return;
  if (Array.isArray(block.lines)) {
    for (let i = 0; i < block.lines.length; i += 1) {
      const line = block.lines[i] || {};
      const lineY = y + i * lh;
      if (line.rowStart) {
        ctx.fillStyle = "#232a36";
        ctx.fillRect(padX, lineY, contentW, 1);
      }
      const styleKey = line.style && SHARE_LINE_STYLES[line.style] ? line.style : "body";
      const st = SHARE_LINE_STYLES[styleKey];
      ctx.font = fontString(st.fontSize, st.bold);
      ctx.fillStyle = st.color;
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      const indentRaw = Number(line.indent);
      const indent = Number.isFinite(indentRaw) ? Math.max(0, indentRaw) : 0;
      ctx.fillText(line.text || "", padX + indent, lineY + lh / 2);
    }
  }
}

export function drawSharePage(ctx, page) {
  if (!ctx) throw new Error("缺少画布上下文");
  const W = SHARE_PAGE.width;
  const H = SHARE_PAGE.height;
  const padX = SHARE_PAGE.paddingX;
  const contentW = SHARE_PAGE.contentWidth;

  ctx.save();
  ctx.fillStyle = "#0f1218";
  ctx.fillRect(0, 0, W, H);

  // Top accent bar
  if (typeof ctx.createLinearGradient === "function") {
    const grad = ctx.createLinearGradient(0, 0, W, 0);
    grad.addColorStop(0, "#5b9cff");
    grad.addColorStop(1, "#9fc2ff");
    ctx.fillStyle = grad;
  } else {
    ctx.fillStyle = "#5b9cff";
  }
  ctx.fillRect(0, 0, W, 6);

  // Header: status pill (top-right), title, subtitle, divider
  const pillText = page.statusLabel || "暂定";
  const official = page.status === "official";
  ctx.textBaseline = "middle";
  ctx.font = fontString(24, true);
  const pillTextW = measureCanvasText(ctx, pillText, 24, true);
  const pillW = Math.max(112, Math.ceil(pillTextW + 48));
  const pillH = 48;
  const pillX = padX + contentW - pillW;
  const pillY = 72;
  roundRectPath(ctx, pillX, pillY, pillW, pillH, 24);
  ctx.fillStyle = official ? "#1b3a2a" : "#3a2f16";
  ctx.fill();
  ctx.strokeStyle = official ? "#2b6645" : "#6e5722";
  ctx.lineWidth = 2;
  ctx.stroke();
  ctx.fillStyle = official ? "#b8f0cd" : "#ffe1a8";
  ctx.textAlign = "center";
  ctx.fillText(pillText, pillX + pillW / 2, pillY + pillH / 2 + 1);

  ctx.textAlign = "left";
  ctx.fillStyle = "#ffffff";
  ctx.font = fontString(46, true);
  const titleMaxW = Math.max(240, contentW - pillW - 24);
  ctx.fillText(
    ellipsizeText(page.title || "", { maxWidth: titleMaxW, fontSize: 46, bold: true }),
    padX,
    96,
  );

  ctx.fillStyle = "#8b94a6";
  ctx.font = fontString(26, false);
  ctx.fillText(
    ellipsizeText(page.subtitle || "", { maxWidth: contentW, fontSize: 26, bold: false }),
    padX,
    150,
  );

  ctx.fillStyle = "#232a36";
  ctx.fillRect(padX, 178, contentW, 2);

  // Content
  let y = SHARE_PAGE.contentTop;
  for (const block of page.blocks || []) {
    drawShareBlock(ctx, block, y);
    y += (block.units || 0) * SHARE_PAGE.lineHeight;
  }

  // Footer
  ctx.fillStyle = "#232a36";
  ctx.fillRect(padX, SHARE_PAGE.footerDividerY, contentW, 2);
  const meta = pageFooterMeta(page);
  ctx.textBaseline = "middle";

  ctx.font = fontString(24, true);
  ctx.fillStyle = "#9fc2ff";
  ctx.textAlign = "left";
  ctx.fillText(meta.pageText, padX, SHARE_PAGE.footerLine1Y);

  ctx.font = fontString(22, false);
  ctx.fillStyle = "#8b94a6";
  ctx.textAlign = "right";
  ctx.fillText(meta.generatedText, padX + contentW, SHARE_PAGE.footerLine1Y);

  const statusBits = [meta.statusText];
  if (meta.seasonText) statusBits.push(meta.seasonText);
  ctx.font = fontString(22, false);
  ctx.textAlign = "left";
  ctx.fillStyle = official ? "#8be0a4" : "#ffd479";
  ctx.fillText(
    ellipsizeText(statusBits.join(" · "), { maxWidth: contentW - 180, fontSize: 22, bold: false }),
    padX,
    SHARE_PAGE.footerLine2Y,
  );

  ctx.textAlign = "right";
  ctx.fillStyle = page.continued ? "#9fc2ff" : "#8b94a6";
  ctx.font = fontString(22, page.continued ? true : false);
  ctx.fillText(meta.noteText, padX + contentW, SHARE_PAGE.footerLine2Y);

  ctx.restore();
}

/**
 * Render a view model into 1080×1920 PNG data URLs (one per page).
 * Throws on any failure so the caller can show retry UI.
 * Returns [{ dataUrl, width, height, page, pages, title, subtitle, alt }].
 */
export function renderSharePages(viewModel, options = {}) {
  if (typeof document === "undefined" || typeof document.createElement !== "function") {
    throw new Error("当前环境不支持生成图片");
  }
  const pages = buildSharePages(viewModel, options);
  const images = [];
  for (const page of pages) {
    try {
      const canvas = document.createElement("canvas");
      canvas.width = SHARE_WIDTH;
      canvas.height = SHARE_HEIGHT;
      const ctx = canvas.getContext("2d");
      if (!ctx) throw new Error("无法创建画布上下文");
      drawSharePage(ctx, page);
      const dataUrl = canvas.toDataURL("image/png");
      if (!dataUrl || !String(dataUrl).startsWith("data:image/")) {
        throw new Error("画布导出失败");
      }
      const subtitlePart = page.subtitle ? ` · ${page.subtitle}` : "";
      images.push({
        dataUrl,
        width: SHARE_WIDTH,
        height: SHARE_HEIGHT,
        page: page.page,
        pages: page.pages,
        title: page.title,
        subtitle: page.subtitle,
        alt: `${page.title}${subtitlePart} · 第 ${page.page} / ${page.pages} 页`,
      });
    } catch (err) {
      throw new Error("图片生成失败，请重试", { cause: err });
    }
  }
  return images;
}

// ---------------------------------------------------------------------------
// Modal preview (DOM)
// ---------------------------------------------------------------------------

let _shareModalSeq = 0;

/**
 * Create a modal preview controller:
 *   open(patch), setLoading(text), setImages(images, { subtitle }), setError(message),
 *   close(), update(patch), isOpen(), element, dialog.
 * Features: vertical scrollable page images, alt text, page count, instructions,
 * 重新生成 / 重试 / 关闭 buttons, Escape + overlay click close, focus management,
 * background scroll lock, cleanup on close.
 */
export function createShareModal(options = {}) {
  const opts = options && typeof options === "object" ? options : {};
  const titleId = `share-modal-title-${++_shareModalSeq}`;
  let overlay = null;
  let dialog = null;
  let titleNode = null;
  let subtitleNode = null;
  let bodyNode = null;
  let countNode = null;
  let actionsNode = null;
  let closed = true;
  let previousActive = null;
  let previousBodyOverflow = "";
  const state = {
    title: cleanText(opts.title) || "分享图片",
    subtitle: "",
    images: [],
    error: "",
    loading: false,
    loadingText: "正在生成图片…",
  };

  function onKeydown(ev) {
    if (closed) return;
    if (ev.key === "Escape") {
      ev.preventDefault();
      close();
      return;
    }
    if (ev.key !== "Tab" || !dialog) return;
    const focusables = Array.from(
      dialog.querySelectorAll(
        'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
      ),
    ).filter((node) => typeof node.getClientRects !== "function" || node.getClientRects().length > 0);
    if (!focusables.length) {
      ev.preventDefault();
      dialog.focus({ preventScroll: true });
      return;
    }
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    const active = document.activeElement;
    if (ev.shiftKey) {
      if (active === first || active === dialog) {
        ev.preventDefault();
        last.focus({ preventScroll: true });
      }
    } else if (active === last) {
      ev.preventDefault();
      first.focus({ preventScroll: true });
    }
  }

  function build() {
    overlay = el("div", { class: "share-modal-overlay" });
    dialog = el("div", {
      class: "share-modal",
      role: "dialog",
      "aria-modal": "true",
      "aria-labelledby": titleId,
      tabindex: "-1",
    });
    overlay.append(dialog);
    overlay.addEventListener("click", (ev) => {
      if (ev.target === overlay) close();
    });
    titleNode = el("h3", { class: "share-modal-title", id: titleId }, state.title);
    subtitleNode = el("p", { class: "share-modal-subtitle" });
    bodyNode = el("div", { class: "share-modal-body" });
    countNode = el("p", { class: "share-modal-count" });
    actionsNode = el("div", { class: "share-modal-actions" });
    dialog.append(
      titleNode,
      subtitleNode,
      el("p", { class: "share-modal-hint" }, SHARE_INSTRUCTIONS),
      bodyNode,
      countNode,
      actionsNode,
    );
  }

  function render() {
    if (!dialog) return;
    const focusWasInside = Boolean(dialog.contains(document.activeElement));
    titleNode.textContent = state.title;
    subtitleNode.textContent = state.subtitle || "";
    subtitleNode.hidden = !state.subtitle;

    bodyNode.replaceChildren();
    if (state.loading) {
      bodyNode.append(
        el(
          "p",
          { class: "loading share-modal-loading", role: "status" },
          state.loadingText || "正在生成图片…",
        ),
      );
    }
    if (state.error) {
      bodyNode.append(el("div", { class: "notice notice-error", role: "alert" }, state.error));
    }
    if (state.images.length) {
      const pages = el("div", { class: "share-modal-pages" });
      state.images.forEach((image, index) => {
        const pageNo = Number.isFinite(Number(image.page)) ? Number(image.page) : index + 1;
        const total = Number.isFinite(Number(image.pages)) ? Number(image.pages) : state.images.length;
        const figure = el("figure", { class: "share-page" });
        const downloadName = shareDownloadFilename(state.title, pageNo, total);
        const caption = el(
          "figcaption",
          { class: "share-page-caption" },
          el("span", null, `第 ${pageNo} / ${total} 页`),
          el(
            "a",
            {
              class: "share-download-link",
              href: image.dataUrl,
              download: downloadName,
              "aria-label": `下载第 ${pageNo} 页图片`,
            },
            "下载图片",
          ),
        );
        figure.append(
          el("img", {
            class: "share-page-img",
            src: image.dataUrl,
            alt: image.alt || `${state.title} 第 ${pageNo} / ${total} 页`,
            width: String(image.width || SHARE_WIDTH),
            height: String(image.height || SHARE_HEIGHT),
          }),
          caption,
        );
        pages.append(figure);
      });
      bodyNode.append(pages);
    }

    if (state.images.length) {
      const first = state.images[0];
      countNode.textContent = `共 ${state.images.length} 页 · ${first.width || SHARE_WIDTH}×${
        first.height || SHARE_HEIGHT
      }`;
      countNode.hidden = false;
    } else {
      countNode.textContent = "";
      countNode.hidden = true;
    }

    actionsNode.replaceChildren();
    if (state.images.length) {
      const total = state.images.length;
      state.images.forEach((image, index) => {
        const pageNo = Number.isFinite(Number(image.page)) ? Number(image.page) : index + 1;
        const pages = Number.isFinite(Number(image.pages)) ? Number(image.pages) : total;
        actionsNode.append(
          el(
            "a",
            {
              class: "btn btn-primary share-download-btn",
              href: image.dataUrl,
              download: shareDownloadFilename(state.title, pageNo, pages),
              "aria-label": total > 1 ? `下载第 ${pageNo} 页图片` : "下载图片",
            },
            total > 1 ? `下载第 ${pageNo} 页` : "下载图片",
          ),
        );
      });
    }
    if (typeof opts.onRegenerate === "function") {
      const label = state.loading
        ? "生成中…"
        : state.error
          ? "重试"
          : state.images.length
            ? "重新生成"
            : "生成图片";
      actionsNode.append(
        el(
          "button",
          {
            type: "button",
            class: `btn ${state.images.length ? "btn-ghost" : "btn-primary"}`,
            disabled: Boolean(state.loading),
            onclick: () => {
              if (!state.loading) opts.onRegenerate();
            },
          },
          label,
        ),
      );
    }
    actionsNode.append(
      el("button", { type: "button", class: "btn btn-ghost", onclick: () => close() }, "关闭"),
    );

    if (focusWasInside) {
      dialog.focus({ preventScroll: true });
    }
  }

  function open(patch = {}) {
    if (closed) {
      state.images = [];
      state.error = "";
      state.loading = false;
      state.loadingText = "正在生成图片…";
    }
    if (patch && typeof patch === "object") {
      for (const key of ["title", "subtitle", "images", "error", "loading", "loadingText"]) {
        if (Object.prototype.hasOwnProperty.call(patch, key)) state[key] = patch[key];
      }
    }
    if (!closed) {
      render();
      return controller;
    }
    if (typeof document === "undefined" || !document.body) {
      throw new Error("当前环境不支持弹窗预览");
    }
    previousActive = document.activeElement;
    previousBodyOverflow = document.body.style ? document.body.style.overflow : "";
    build();
    closed = false;
    document.body.append(overlay);
    if (document.body.style) document.body.style.overflow = "hidden";
    document.addEventListener("keydown", onKeydown);
    render();
    if (dialog && typeof dialog.focus === "function") dialog.focus({ preventScroll: true });
    return controller;
  }

  function close() {
    if (closed) return;
    closed = true;
    if (typeof document !== "undefined") {
      document.removeEventListener("keydown", onKeydown);
      if (document.body && document.body.style) document.body.style.overflow = previousBodyOverflow;
    }
    if (overlay && overlay.parentNode) overlay.parentNode.removeChild(overlay);
    overlay = null;
    dialog = null;
    titleNode = null;
    subtitleNode = null;
    bodyNode = null;
    countNode = null;
    actionsNode = null;
    const restore = previousActive;
    previousActive = null;
    if (restore && typeof restore.focus === "function") {
      try {
        if (typeof document === "undefined" || !document.contains || document.contains(restore)) {
          restore.focus({ preventScroll: true });
        }
      } catch (_err) {
        try {
          restore.focus();
        } catch (_err2) {
          /* ignore */
        }
      }
    }
    if (typeof opts.onClose === "function") opts.onClose();
  }

  function setLoading(text = "正在生成图片…") {
    state.loading = true;
    state.error = "";
    state.loadingText = text;
    state.images = [];
    if (!closed) render();
    return controller;
  }

  function setImages(images, patch = {}) {
    state.loading = false;
    state.error = "";
    state.images = Array.isArray(images) ? images : [];
    if (patch && typeof patch === "object") {
      if (Object.prototype.hasOwnProperty.call(patch, "subtitle")) state.subtitle = patch.subtitle || "";
      if (Object.prototype.hasOwnProperty.call(patch, "title") && patch.title) state.title = patch.title;
    }
    if (!closed) render();
    return controller;
  }

  function setError(message) {
    state.loading = false;
    state.error = cleanText(message) || "生成失败，请重试";
    state.images = [];
    if (!closed) render();
    return controller;
  }

  function update(patch = {}) {
    if (patch && typeof patch === "object") {
      for (const key of ["title", "subtitle", "images", "error", "loading", "loadingText"]) {
        if (Object.prototype.hasOwnProperty.call(patch, key)) state[key] = patch[key];
      }
    }
    if (!closed) render();
    return controller;
  }

  const controller = {
    open,
    close,
    setLoading,
    setImages,
    setError,
    update,
    isOpen: () => !closed,
    get element() {
      return overlay;
    },
    get dialog() {
      return dialog;
    },
  };
  return controller;
}
