# 微企鹅杯 S1 · 开发方案
> 对应需求：`docs/requirements.md`。**从零新建**（FastAPI + SQLAlchemy + SQLite/Neon PostgreSQL + Vite 原生 JS 单页 + Vercel）；不依赖、不迁移旧原型或其他实现分支的代码。本文给出数据模型、API、前端、算法、安全与测试方案；开发里程碑与并行分工见 `docs/implementation-plan.md`。
>
> 注：旧 v0.2 原型代码与早期实现均不在 main。下文出现「旧文件 / 兼容旧表」等字样时仅为历史背景，一律按**从零新建**理解；无旧代码可复用。

- **P9 体验整改（2026-12-30）**：按 Astra 初访报告落地 12 项并统一玩家侧用词（`docs/proposal.md` 优先，玩家界面不再出现「出勤 / 快照 / seq / slot / 临时增量 / 正式流水 / 服务端判定 / void / 重赛占位」等技术词，风险与不可逆提示保留）。① 名单页 A1/A2：首屏当前操作卡 + 紧凑实时名单，4 个话事人位显示来/空位，实际车位与空位旁「上车」、满员「加入排队」；按 P9.1 同版 4/4 锁定名单并开始选人，完整身份表/乘客详情/动作进度/荣誉说明折叠；缺本人时高亮空勾与「锁定名单并开始选人」，已选者看「等谁」，确认后才可提交，换期/名单换版/409 清理旧确认，仅本人或等待中的在任话事人在状态转 `drafting` 时自动进入选人（选人页空态原位切换）。② 选人页 D1–D8：单列待选表 + MMR 排序 + 点行锁定预览 + 悬停/聚焦跟随；4×4 蛇形棋盘与固定槽位；确认面板锁与关闭遮罩防连点/穿透；宽限小数显示；D6 后端仅向当前可选话事人下发 `hints/preview`、所有人可见 `pairs`；公开阵容双方关系标记与详单；队员/游客/队长各自进度与上一手、完成后「看我队对阵/看对阵」；对阵页我队下一场优先与我的比赛高亮；`/api/bracket` 成员补 `mmr`。③ J1/J2：报名身份文案与关系互填说明去重；投票页指针活动期保护、MMR 展示、保存后与关闭/终止态下一步直达；后端报错文案同步去技术词。④ 浏览器 390/1280/320 实测报告与截图存 `/tmp/astra-visual/ux-review/`（不入库）。
---
## 1. 技术栈与架构
| 层 | 选型 |
|---|---|
| 后端 | FastAPI（Python 3.12）、SQLAlchemy 2 `Connection` + 原生 SQL（`text()`）、`python-multipart`、PyYAML、httpx（视觉模型） |
| 数据库 | 本地 SQLite（`db/weipenguin.db`）/ 线上 Neon PostgreSQL（Pooled，`NullPool`）；两份 schema 并行维护：`db/schema.sql`、`db/schema.postgres.sql` |
| 前端 | Vite 7 + 原生 JS 单页；`main.js` 内 `pages` 路由表 + `*.html?raw` 模板 + 原生 DOM 渲染；无框架 |
| 部署 | Vercel：静态 CDN + FastAPI Function（`/api/*`，`maxDuration: 60`）；`vercel.json` rewrites 把 SPA 路由指向 `/index.html` |
| 新增依赖 | 无。随机用 `secrets`（生产强制；`app/rng.py`/`app/clock.py` 的注入只在测试环境允许，生产启动检测到注入即报错），精确有理数用 `fractions.Fraction`，时间用 `time.time_ns()`（可注入时钟） |
| 实时 | 轮询（选人：当前话事人 1s、其他 2s；本期名单/投票 2s；其余 5s）。不用 WebSocket/SSE（Vercel serverless 无长连接/定时器） |

**架构原则**：① 服务端权威（倒计时/配对/结算）；② 状态只靠显式操作推进（无后台定时器，超时在下次请求按 `void_at` 惰性推进）；③ 写操作幂等 + 唯一约束；④ 一切判定可回放（事件表 + 审计 + 结算快照）；⑤ 公开接口白名单字段，私密字段永不下发。

### 1.1 目录结构（从零新建）
```
app/
  main.py                 入口：注册 routers、health、前端静态目录
  config.py               yaml + env（赛制/期数等非敏感配置；模型配置只读环境变量）
  db.py                   连接 / init_db（SQLite / Neon PG）；SQLite 写事务 BEGIN IMMEDIATE 见 §6
  session.py              player_session + ops_session 签发/校验
  clock.py                now_ms()/db_now()（测试可注入）
  rng.py                  抽签/随机数统一入口（secrets；测试可注入固定种子）
  routers/
    pages.py              /api/home、/api/signup、/api/login、/api/logout、/api/me
    season.py             /api/season、/api/scoreboard、/api/vote、/api/score-disputes、/api/player-reports
    period.py             /api/period、/api/period/{board,leave,jump,depart,undepart,clear,start-draft}
    draft.py              /api/draft、/api/draft/pick
    bracket.py            /api/bracket、/api/standings、/api/grudges、/api/reports/{match_id}、/api/honors
    ops.py                /api/ops/*（登录、阶段、投票、结算、替补、审计、异议/举报）
  services/
    relations.py          报名关系校验、截止全表解析
    scoring.py            SP、蛇形、BT 配对、22 称号结算（纯函数 + 落库）
    settlement.py         期次结算（结算快照 + 幂等流水）
    draft.py              选人状态机（advance / start_turn / pick / skip_on_timeout）
    period.py             每期名单状态机、在任 4 席、候补顶班、车位冻结
    season.py             阶段推进、投票计票、并列检测、抽签
    queries.py            共享查询契约（有效报名者 / 有效候选 / 当期参赛者 / members）
    reporting.py          暂定总榜、单局战报、荣誉（FR-13）
    audit.py              审计写入
    vision.py             分数异议截图识别（OpenAI 兼容 multimodal；由环境变量指定；失败转人工）
frontend/src/
  main.js                 路由表、轮询与服务器时钟工具
  signup / login / me、vote、period、draft、bracket、standings、grudges、honors、report、ops 等页面与组件
config/tournament.yaml    赛制/期数/宽限等非敏感配置（模型地址/模型名/密钥只从环境变量读）
db/schema.sql / schema.postgres.sql   全量 schema（从零建库，见 §2）
db/migrations/2026-12-s1.sql           PG 升级迁移（SQLite 用 scripts/migrate_s1.py）
scripts/                  init_db / migrate_s1 / check_public_config
tests/                    test_scoring.py / test_draft.py / test_season.py / test_ops.py / test_public_config.py + 用户测试报告
```

## 2. 数据模型
### 2.1 表清单
| 表 | 动作 | 说明 |
|---|---|---|
| `players` | 新 | `id`、`nickname UNIQUE`、`mmr INTEGER`、`steam_friend_code TEXT`、`updated_at`、`password_hash TEXT`、`anonymized_at TIMESTAMPTZ`、`signup_ip_hash TEXT`、`status`、**`willing_captain BOOLEAN NOT NULL DEFAULT 0`**（报名勾「愿意当话事人」）、`created_at` 等（从零建库） |
| `player_sessions` | 新 | 从零建：玩家会话（token_hash、player_id、expires_at） |
| `player_relations` | 新 | 报名填写的原始关系（单向/双向都存，含被填者未报名时先按对方 Steam 好友代码（Steam ID）暂存见 §2.3） |
| `season_relations` | 新 | 按适用范围解析后的**成立**关系（bond / grudge，含混填），只此表对外公开；首轮名单锁定解析已有报名者，后续新报名者在首次参加的未开始期次前追加解析 |
| `seasons` | 新 | 赛季阶段单行（S1）：`signup/score_public/score_locked/captain_vote/captains_set/ongoing/finished/ended_early` |
| `captain_vote_rounds` / `captain_votes` | 新 | 单轮投票（`round_no` 恒为 1）；每人 ≤4 票，唯一约束防重；`result` 记边界并列裁决（恩怨数/羁绊数/抽签） |
| `season_captains` | 新 | 4 位在任话事人（含候补递补，`withdrawn` 保留历史）：`seed_no 1..4`（active 内唯一）、当选方式（main/grudge/bond/lot/substitute）、退出状态 |
| `periods` | 新 | 期（1..4）：`idle/boarding/drafting/drafted/settled` + 发车、清车、开始选人 epoch 计数 |
| `period_actions` | 新 | 发车/清车/开始选人点击流水（`UNIQUE(period, action, epoch, captain)`）；最终确认与冻结统一记 `start_draft` |
| `period_captain_presence` | 新 | 每期**正式与候补**话事人的发车状态：period_id、player_id、present BOOL、updated_at，PK(period_id, player_id)；**缺行 = 未发车（默认）** |
| `period_captains` | 新 | **当期在任 4 席快照**（唯一权威）：period_id、player_id、`seed_no 1..4`、`source captain/acting`、`replaced_player_id`、created_at；PK(period_id, player_id)、UNIQUE(period_id, seed_no)；`drafting` 前随 presence 重算 |
| `period_acting_captains` | 新 | 顶班变更**审计流水**（append-only）：period_id、player_id（候补）、for_player_id（可空）、action `fill/evict`、created_at；不参与权限/结算判定 |
| `boardings` / `boarding_events` | 新 | 当前上车/排队状态（有序）+ `board`/`leave`/`jump` 历史事件 |
| `period_roster` | 新 | 开始选人时写入的 20 人快照（role=captain 的**当期在任 4 席** + 16 宝可梦，含 MMR/SP）；选人页/结算唯一数据源 |
| `period_teams` | 新 | 每期 4 队：`seed_no`、`captain_id`（来自 `period_captains`）、`team_sp`（选人完成时写入） |
| `draft_state` | 新 | 选人状态单行：`pick_order`、当前手、`turn_started_at_ms`、`turn_void_at_ms`、`version` |
| `draft_picks` | 新 | **16 手最终选人流水（每 pick_no 一行）**：`player_id`、`selection_mode manual/auto_timeout`、`actor_id`（自动归队为 NULL）、`sp`、起止时刻 |
| `draft_events` | 新 | 超时让位/自动归队事件流水（append-only）：seq、kind `timeout_swap/timeout_auto`、pick_no、from/to captain、occurred_at_ms、detail |
| `period_pairings` | 新 | 3 套方案期望（精确分数 `a/b`）、选中方案、随机结果 |
| `period_matches` | 新 | 半决赛×2 + 决赛×1：队伍、胜者、状态（`pending/done/forfeit/void`）、比分、dota_match_id |
| `title_defs` | 新 | 22 个称号字典（分值/归属/频率），由迁移脚本 seed（§2.3） |
| `points_ledger` | 新 | 积分流水：`event_key UNIQUE` 幂等；`board` 区分话事人/宝可梦 |
| `settlements` | 新 | 每期/一次性结算记录与快照（`computed/confirmed`） |
| `encounters` | 新 | 恩怨交手记录（每局每对一行，`UNIQUE(match_id, relation_id)`） |
| `roster_changes` | 新 | 替补 / 少打登记（逐人一条；缺 N 人可多条） |
| `score_disputes` | 新 | 分数异议：提交人/目标/截图（BLOB）/模型提取结果/状态/复核人/申诉 |
| `player_reports` | 新 | 公示期举报：举报人/目标/类型/说明/截图（BLOB）/被举报者说明/状态/裁决人 |
| `audit_logs` | 新 | 运营与关键动作审计 |
| `ops_sessions` | 新 | 运营登录会话（token_hash、过期） |
| 旧原型表（`recommendations/candidates/votes/grudges/teams/team_members/...`） | 不建 | 从零建库，不创建旧原型表，不做旧数据迁移 |

### 2.2 核心 SQL 草案（PostgreSQL；SQLite 镜像用 `INTEGER PRIMARY KEY AUTOINCREMENT` + `TEXT` 时间）
```sql
-- 增量（SQLite 镜像：INTEGER PRIMARY KEY AUTOINCREMENT；时间 TEXT；*_ms 同为 BIGINT）
ALTER TABLE players ADD COLUMN IF NOT EXISTS mmr INTEGER;
ALTER TABLE players ADD COLUMN IF NOT EXISTS steam_friend_code TEXT;
ALTER TABLE players ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ;
ALTER TABLE players ADD COLUMN IF NOT EXISTS password_hash TEXT;
ALTER TABLE players ADD COLUMN IF NOT EXISTS anonymized_at TIMESTAMPTZ;
ALTER TABLE players ADD COLUMN IF NOT EXISTS signup_ip_hash TEXT;

CREATE TABLE IF NOT EXISTS seasons (
  id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL DEFAULT 'signup' CHECK (status IN ('signup','score_public','score_locked',
    'captain_vote','captains_set','ongoing','finished','ended_early')),
  periods_total INTEGER NOT NULL DEFAULT 4,
  registration_closed_at TIMESTAMPTZ, -- legacy nullable field; new flow keeps signup open
  score_lock_at TIMESTAMPTZ,
  ended_at TIMESTAMPTZ, ended_reason TEXT, league_url TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS player_relations (
  id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  from_player INTEGER NOT NULL REFERENCES players(id),
  to_player INTEGER REFERENCES players(id), to_steam_id TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('ally','rival')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (from_player, to_steam_id), CHECK (to_player IS NULL OR to_player <> from_player)
);

CREATE TABLE IF NOT EXISTS season_relations (
  id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  season_id INTEGER NOT NULL REFERENCES seasons(id),
  player_a INTEGER NOT NULL REFERENCES players(id), player_b INTEGER NOT NULL REFERENCES players(id),
  kind TEXT NOT NULL CHECK (kind IN ('bond','grudge')),
  origin TEXT NOT NULL CHECK (origin IN ('mutual_ally','mutual_rival','mixed')),
  a_fill TEXT NOT NULL CHECK (a_fill IN ('ally','rival')),
  b_fill TEXT NOT NULL CHECK (b_fill IN ('ally','rival')),
  resolved_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (season_id, player_a, player_b), CHECK (player_a < player_b)
);

CREATE TABLE IF NOT EXISTS captain_vote_rounds (
  id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  season_id INTEGER NOT NULL REFERENCES seasons(id),
  round_no INTEGER NOT NULL CHECK (round_no = 1),
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed')),
  candidate_ids TEXT, slots INTEGER, result TEXT,
  opened_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP, closed_at TIMESTAMPTZ,
  UNIQUE (season_id, round_no)
);

CREATE TABLE IF NOT EXISTS captain_votes (
  id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  season_id INTEGER NOT NULL REFERENCES seasons(id), round_no INTEGER NOT NULL,
  voter_id INTEGER NOT NULL REFERENCES players(id), candidate_id INTEGER NOT NULL REFERENCES players(id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (season_id, round_no, voter_id, candidate_id)
);

CREATE TABLE IF NOT EXISTS season_captains (
  id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  season_id INTEGER NOT NULL REFERENCES seasons(id), player_id INTEGER NOT NULL REFERENCES players(id),
  seed_no INTEGER NOT NULL CHECK (seed_no BETWEEN 1 AND 4),
  elected_via TEXT NOT NULL CHECK (elected_via IN ('main','grudge','bond','lot','substitute')),
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','withdrawn')),
  elected_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP, withdrawn_at TIMESTAMPTZ,
  UNIQUE (season_id, player_id)
);
-- 在任 4 人 seed_no 唯一（withdrawn 保留历史行，不占号）
CREATE UNIQUE INDEX IF NOT EXISTS ux_season_captains_active_seed ON season_captains (season_id, seed_no) WHERE status = 'active';

CREATE TABLE IF NOT EXISTS periods (
  id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  season_id INTEGER NOT NULL REFERENCES seasons(id), period_no INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'idle' CHECK (status IN ('idle','boarding','drafting','drafted','settled')),
  depart_epoch INTEGER NOT NULL DEFAULT 0, clear_epoch INTEGER NOT NULL DEFAULT 0,
  draft_epoch INTEGER NOT NULL DEFAULT 0, boarding_seq INTEGER NOT NULL DEFAULT 0,
  departed_at TIMESTAMPTZ, draft_started_at TIMESTAMPTZ,
  drafted_at TIMESTAMPTZ, settled_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (season_id, period_no)
);

CREATE TABLE IF NOT EXISTS period_actions (
  id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  period_id INTEGER NOT NULL REFERENCES periods(id), epoch INTEGER NOT NULL DEFAULT 0,
  action TEXT NOT NULL CHECK (action IN ('depart','clear','start_draft')),
  captain_id INTEGER NOT NULL REFERENCES players(id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (period_id, action, epoch, captain_id)
);

CREATE TABLE IF NOT EXISTS period_captains (
  period_id INTEGER NOT NULL REFERENCES periods(id), player_id INTEGER NOT NULL REFERENCES players(id),
  seed_no INTEGER NOT NULL CHECK (seed_no BETWEEN 1 AND 4),
  source TEXT NOT NULL CHECK (source IN ('captain','acting')),
  replaced_player_id INTEGER REFERENCES players(id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (period_id, player_id), UNIQUE (period_id, seed_no)
);

CREATE TABLE IF NOT EXISTS period_acting_captains (
  id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  period_id INTEGER NOT NULL REFERENCES periods(id), player_id INTEGER NOT NULL REFERENCES players(id),
  for_player_id INTEGER REFERENCES players(id),
  action TEXT NOT NULL CHECK (action IN ('fill','evict')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS period_roster (
  period_id INTEGER NOT NULL REFERENCES periods(id), player_id INTEGER NOT NULL REFERENCES players(id),
  role TEXT NOT NULL CHECK (role IN ('captain','pokemon')), slot_no INTEGER NOT NULL,
  mmr INTEGER NOT NULL, sp INTEGER NOT NULL,
  PRIMARY KEY (period_id, player_id), UNIQUE (period_id, role, slot_no)
);
-- period_roster.role='captain' 的 4 行与 period_captains 的当期在任 4 席一一对应

CREATE TABLE IF NOT EXISTS period_teams (
  id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  period_id INTEGER NOT NULL REFERENCES periods(id), seed_no INTEGER NOT NULL CHECK (seed_no BETWEEN 1 AND 4),
  captain_id INTEGER NOT NULL REFERENCES players(id), team_sp INTEGER,
  UNIQUE (period_id, seed_no), UNIQUE (period_id, captain_id)
);

CREATE TABLE IF NOT EXISTS draft_state (
  period_id INTEGER PRIMARY KEY REFERENCES periods(id),
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','running','done')),
  pick_order TEXT NOT NULL,
  current_pick_no INTEGER NOT NULL DEFAULT 1,
  turn_started_at_ms BIGINT, turn_void_at_ms BIGINT,
  version INTEGER NOT NULL DEFAULT 0, updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS draft_picks (
  id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  period_id INTEGER NOT NULL REFERENCES periods(id), pick_no INTEGER NOT NULL CHECK (pick_no BETWEEN 1 AND 16),
  round_no INTEGER NOT NULL, team_id INTEGER NOT NULL REFERENCES period_teams(id),
  captain_id INTEGER NOT NULL REFERENCES players(id), actor_id INTEGER REFERENCES players(id),  -- 自动归队为 NULL
  player_id INTEGER NOT NULL REFERENCES players(id),
  selection_mode TEXT NOT NULL CHECK (selection_mode IN ('manual','auto_timeout')),
  sp INTEGER,
  started_at_ms BIGINT NOT NULL, ended_at_ms BIGINT NOT NULL,
  UNIQUE (period_id, pick_no)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_draft_player ON draft_picks(period_id, player_id);

CREATE TABLE IF NOT EXISTS draft_events (
  id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  period_id INTEGER NOT NULL REFERENCES periods(id),
  seq INTEGER NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('timeout_swap','timeout_auto')),
  pick_no INTEGER NOT NULL CHECK (pick_no BETWEEN 1 AND 16),
  from_captain_id INTEGER REFERENCES players(id),
  to_captain_id INTEGER REFERENCES players(id),
  occurred_at_ms BIGINT NOT NULL,
  detail TEXT,
  UNIQUE (period_id, seq)
);
-- draft_picks 每 pick_no 一行**最终选人**（无 outcome 列）；超时让位与自动归队过程只写 draft_events，不占最终选人流水。

CREATE TABLE IF NOT EXISTS points_ledger (
  id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  season_id INTEGER NOT NULL REFERENCES seasons(id), period_id INTEGER REFERENCES periods(id),
  player_id INTEGER NOT NULL REFERENCES players(id), title_code TEXT NOT NULL REFERENCES title_defs(code),
  delta INTEGER NOT NULL, board TEXT CHECK (board IN ('captain','pokemon')),  -- once_mixed 行写 NULL，读取时按是否话事人归 track
  counterpart_id INTEGER REFERENCES players(id), match_id INTEGER REFERENCES period_matches(id),
  pick_no INTEGER, event_key TEXT NOT NULL UNIQUE, note TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
```

> 建表顺序（PG 外键）：`title_defs`、`period_matches` 必须在 `points_ledger` 之前创建；`schema.*.sql` 与迁移脚本按此顺序排，不按本文行文顺序。

其余表（字段要点，完整 DDL 按同一约定补齐）：

| 表 | 字段要点 |
|---|---|
| `boardings` / `boarding_events` | 当前状态 `(period_id, player_id)` PK、`status on/off`、`seq BIGINT`；事件表 id、action `board/leave/jump`、seq、created_at |
| `period_pairings` | id、period_id、`scheme_no 1..3`、`pairs` JSON、`expected 'a/b'`、`chosen`、`random_lot`、`computed_at`；`UNIQUE(period_id, scheme_no)` |
| `period_matches` | id、period_id、`stage semi/final`、slot、team_a/team_b→period_teams、`status pending/done/forfeit/void`、winner_team、score_a/b、dota_match_id、note、recorded_by/at、played_at；`UNIQUE(period_id, stage, slot)` |
| `title_defs` | code PK、name、points、`scope both/captain/pokemon`、`timing per_game/per_period/once`、sort_no、description（启动 seed 22 条） |
| `settlements` / `encounters` | 结算：id、season_id、period_id、`kind period/once_mixed`、`status computed/confirmed`、snapshot JSON、confirmed_at/by、**部分唯一索引**：`UNIQUE(season_id, period_id, kind) WHERE period_id IS NOT NULL` 与 `UNIQUE(season_id, kind) WHERE period_id IS NULL`（普通 UNIQUE 在 PG 下对 NULL 不生效）；交手：id、season_id、period_id、match_id、relation_id、winner_id、loser_id、`UNIQUE(match_id, relation_id)` |
| `roster_changes` | 缺人/替补/放鸽子：period_id、team_id、`kind substitute/less_one/no_show`、`seq`（每期单调）、out_player_id、in_player_id、note、decided_by、created_at；`UNIQUE(period_id, seq)`；部分唯一 `UNIQUE(period_id, in_player_id) WHERE in_player_id IS NOT NULL`、`UNIQUE(period_id, out_player_id) WHERE kind IN ('less_one','substitute')`；状态机：原成员 `active→out` 一次、替补 `substitute_in→out` 一次，同一状态不可重复登记，成员变更按 `seq` 回放 |
| `audit_logs` / `ops_sessions` | 审计：actor_type ops/player/system、actor_id、action、target_type、target_id、payload JSON、created_at；运营会话：token_hash PK、expires_at BIGINT |

其余小表：`score_disputes(id, season_id, target_player_id, submitted_by, image_mime, image_bytes BLOB, note, status IN ('pending_confirm','auto_rejected','pending_manual','appealed','resolved_correct','resolved_reject'), model, extracted JSON, confidence REAL, appeal_note, appealed_at, created_at, resolved_by, resolved_at)`（截图仅存 DB、不留公开 URL；`UNIQUE(season_id, target_player_id, submitted_by, id)` 不限重复，重复由限速与「同一目标同日只受理第一条」控制）；`captain_declines(season_id, player_id, reason, created_at, UNIQUE(season_id, player_id))`（候补被叫到递补时拒绝接任的记录）；`player_reports(id, season_id, target_player_id, submitted_by, kind IN ('smurf','impersonation','other'), note, image_mime, image_bytes BLOB, status IN ('pending_manual','resolved_upheld','resolved_dismissed'), statement_note, statement_image_mime, statement_image_bytes, stated_at, resolution_action, created_at, resolved_by, resolved_at)`（截图仅存 DB、不留公开 URL；被举报者说明每条举报 1 次）；`season_exclusions(season_id, player_id, reason, created_at, UNIQUE(season_id, player_id))`（运营移出候选人；计票与「有效报名者 ≥4」查询均排除之，不改 `players.status`）；`roster_changes` 部分唯一索引 `UNIQUE(period_id, in_player_id) WHERE in_player_id IS NOT NULL`（一人本期只能替补一队）；`captain_vote_events(id, season_id, round_no, voter_id, action set/clear, candidate_ids JSON, created_at)`（append-only 改票审计）；`boarding_events(period_id, player_id, action, seq, created_at)`、`roster_changes(period_id, team_id, kind substitute/less_one/no_show, out_player_id, in_player_id, note, decided_by, created_at)`、`ops_sessions(token_hash, expires_at)`、`ops_login_attempts(id, ip_hash, failed_at TIMESTAMPTZ)` + `INDEX(ip_hash, failed_at)`（DB 侧限速，Vercel 无共享内存；旧行在每次登录时顺带 `DELETE ... WHERE failed_at < now - 1 day`）。

### 2.3 关键数据约定
- **时间**：业务时间用 `TIMESTAMPTZ`（SQLite `TEXT`）；**选人倒计时统一用 `BIGINT` epoch 毫秒**（`*_ms`），跨库一致、无时区问题。SQLite 文本格式统一为 UTC ISO8601：`YYYY-MM-DDTHH:MM:SS.ffffff+00:00`，全部写入经 `app/clock.db_now()` 产出（Python 侧），`db/schema.sql` 列默认值改为 `strftime('%Y-%m-%dT%H:%M:%f+00:00','now')`（**不得**混合基线旧默认值 `datetime('now','localtime')`；旧表新写入一律显式传值），保证 SQL 字符串比较（`created_at <= played_at`、限速窗口、清理）顺序正确。
- **关系暂存**：报名时填的对方 **Steam 好友代码（Steam ID）**存在 `to_steam_id`；若对方尚未报名，`to_player` 为 NULL、保留 `to_steam_id`；解析按 `players.steam_friend_code = to_steam_id` 匹配有效报名者（昵称变化不影响匹配）；首轮名单锁定前每次修改资料只重新解析 `to_player` 指针；首轮名单锁定事务解析已有报名者关系，后续新报名者在其首次参加的、尚未开始选人的期次前追加解析；关系进入适用的投票或期次后不追溯改写。仍未匹配的保持未解析（不成立、不公开）。`players.steam_friend_code` 在有效报名者（registered/active 且未匿名化）中唯一（报名与 `/api/me` 修改均在写事务内校验并返回 409）。**老六/错付的 ±5 不在关系解析时入账**：等混填双方本赛季**都出场过**（各至少有一期有 ≥1 场 `done`/`forfeit` 对局，`void` 不计；口径同「到阵」）之后的第一次适用期结算时一次性写入 `points_ledger`（`event_key=once:{season}:laoliu|cuofu:{player}:{counterpart}`）；赛季结束仍未满足 → 不结算。
- **SP**：`period_roster` 在 `start_draft` 冻结 MMR 与 SP。**无工资帽**（无预算/豁免位/兜底/扣帽）。
- **快照生命周期（冻结契约）**：
  - `period_captains`（当期在任 4 席 + `seed_no`）在每次 `depart`/`undepart`/`jump` 影响在任席位后重算（`drafting` 前）；正式优先、候补按 `ranking` 顺位补足；被挤出的候补删行并在 `period_acting_captains` 记 `evict`；顶班占席记 `source='acting'`、`replaced_player_id`（无被顶正式时可为 NULL）并记 `fill`。
  - `start_draft` 按实现契约 §2.1。前端先展示名单。提交后 PG 依次锁赛季和期次，SQLite 用 `BEGIN IMMEDIATE`。锁内复核期次、版本、在任权限和 4+16 个不同有效身份，按人去重。第 4 票在同一事务写 `period_roster`（4+16）、按 `period_captains` 创建 4 个 `period_teams`、初始化唯一的 `draft_state` 与首手计时、进入 `drafting`。失败整体回滚。
- **幂等键**：`points_ledger.event_key` 形如 `p{period}:{title}:{player}:{match_id|pick_no|pair_key}`、`once:{season}:{title}:{player}:{counterpart}`；`draft_picks(period_id, pick_no)`、`period_actions(period_id, action, epoch, captain_id)`、`encounters(match_id, relation_id)` 均唯一。
- **称号字典 seed**：`title_defs` 22 条写入 `db/schema.postgres.sql` 末尾（`INSERT ... ON CONFLICT DO NOTHING`，新库 `init_db` 即带 seed，满足 `points_ledger.title_code → title_defs(code)` 外键）、`db/migrations/2026-12-s1.sql`（已有 PG 库）与 `db/schema.sql` 末尾的 seed 段（SQLite `INSERT OR IGNORE`）——**不**在 `init_db()` 代码里跑（Vercel 冷启动不可控）；另提供幂等 `POST /api/ops/seed-titles` 用于补救/更新分值（仅开赛前）。
- **话事人种子**：`captains_set` 时按 MMR 升序 + 同分 `app/rng.py` 抽签写 `season_captains.seed_no`（基准）；**每期实际种子写 `period_captains.seed_no`**（在任 4 席确定/变动时按在任 4 席 MMR 升序 + 同分抽签重排，当期生效）；`start_draft`/选人顺序只读 `period_captains`，`draft_state` 不存 `seed_lots`。
- **epoch 语义**：`depart_epoch/clear_epoch/draft_epoch` **只增不减**，初值 0。规则：某动作的投票记在 `epoch = 该动作自己的 *_epoch` 列；**任一动作达到阈值并成功推进状态的同一事务里，把三个 `*_epoch` 全部 +1**（所有动作的旧票一并作废，任何阶段切换后都从 0 重新计票）。`boarding` 内拟锁定名单成员、顺序、有效资格或种子变化时同事务递增 `draft_epoch`，包括补位和恢复。队尾单独变化不影响版本。`period_actions` 只增不删：

  | 动作 | 允许状态 | 阈值 | 计票 epoch 列 | 达成后 | 达成后 epoch |
  |---|---|---|---|---|---|
  | `depart` | `idle`（推进状态）；`boarding` 只做在任 4 席重算、不推进状态 | 在任 4 席满 4/4 | `depart_epoch` | `status='boarding'`，`departed_at`（仅 `idle→boarding`） | 三列全部 +1（仅 `idle→boarding`）；在任席位或种子变化按上文更新 `draft_epoch` |
  | `clear` | `boarding` | 2/4 | `clear_epoch` | `status='idle'`，清空 `boardings`、发车状态和当期席位，`departed_at=NULL`（`boarding_seq` 不清零） | 三列全部 +1 |
  | `start_draft` | `boarding`（同版 4+16 名有效玩家） | 4/4 | `draft_epoch` | `status='drafting'`，最终确认并写入快照 | 三列全部 +1（此后不再有期动作） |

  > 发车按在任席位计，清车和开选只计当前在任者的有效票。

- **发车与跳车**。`period_captain_presence` 缺行为未发车。`depart` 置 `present=1`，先本期正式、再按第 5、6 名补足，4 席满后开放上车。发车前或未在任候补撤回顶班意愿用 `undepart`。已在任者用 `jump`。退出本期清除本人发车状态和上车行。`boarding` 席位不足时等人补或 2/4 清车。候补被正式换下保留发车意愿、恢复原上车序号。`drafting` 起拒绝席位变化。
- **上车序号**：`boardings.seq` 取自 `periods.boarding_seq` 单调递增（取号在锁 `periods` 行的写事务内 `boarding_seq += 1` 后取新值），**清车不清零**（旧行已删，新 `seq` 仍更大），排除正在顶班和不再有效的报名者，按 `seq` 升序取前 16 位为本期宝可梦。
- **24h 惰性锁定**：`score_public` 期间任何读请求发现 `now >= score_lock_at` 即落库转 `score_locked` 并拒绝更正（`score-correct` 返回 409）；运营也可提前 `POST /api/ops/season/lock-score`。
- **选人宽限**：`turn_void_at_ms = turn_started_at_ms + 60_000 + grace_ms`（`config`：`draft.grace_ms = 1500`）；`pick` 在 `now_ms <= turn_void_at_ms` 内到达都算按时，`advance()` 以 `turn_void_at_ms` 判超时并执行让位（需求 FR-5.6）。
- **放鸽子**：`roster_changes.kind='no_show'`（运营人工标记，仅提示/记录；仅选人开始后 `drafting`/`drafted` 可登记——开始选人前尚未分队，无 `team_id`）；**不改变成员集合、不扣分、不影响任何称号结算**（与需求 FR-7.6 一致；是否请奶茶由群内人工执行）。**单次 60 秒超时让位不算放鸽子**（不写 `no_show`）。**例外**：被标记者是**在任话事人且本期已开始选人** → 同事务写「临阵脱逃」−7（`event_key=s{season}:linzhentaotao:{player}`，`board='captain'`，`period_id=NULL`）。**no_show 标记本身不改成员集合**：选人开始后话事人放鸽子的场次排除/补位，按 FR-7.5 另登记 `roster_changes(kind='substitute'|'less_one', out_player_id=该话事人)`；结算成员集合只看 `roster_changes` 的 `less_one`/`substitute`（`no_show` 永远不参与 `members()`）。
- **一次性混填的归属**：`points_ledger.board` 对 `once_mixed` 写 NULL，读取时按「`player_id` 是否在 `season_captains`」归 track（实时榜看全部曾任话事人；历史期/战报按 `elected_at <= 截止时间` 的同口径）；其余行写入时确定。

## 3. API 设计
约定：`/api/*` 全部 `Cache-Control: private, no-store`（沿用）；错误 `{"detail": "中文提示", "code": "..."}`；状态码 `400` 校验、`401` 未登录/未报名、`403` 无权限、`409` 状态冲突/重复。`409` 的 `code` 区分 `state_conflict` / `stale_version` / `voided` / `already_settled`，前端据此提示刷新或重试。所有写接口幂等（重复调用返回当前状态或 409 但不重复生效）。

### 3.1 玩家侧
| 方法 路径 | 权限 | 请求要点 | 响应要点 |
|---|---|---|---|
| `GET /api/home` | 公开 | — | 赛季阶段、`league_url`（Steam 联赛链接，若有）、期摘要、赛季总报名人数（`signup_count`/`season_signup_count`，含锁定后新报名）、首轮有效报名数（`initial_registered_count`）、锁定后新报名数（`late_signup_count`）、报名名单 `signup_players:[{nickname, willing_captain}]`（`willing_captain` 仅表示该玩家是否属于首轮有效话事人候选=首轮名单∩当前有效且未被移出；锁定后新报名即使勾选也标 false；不返回 MMR/SP/位置/介绍/Steam/关系；按报名顺序返回，前端话事人候选优先展示）、首轮有效话事人候选数（`willing_captain_count`，报名门槛进度）、`new_feedback_open`（公示顺延仅处理已有反馈）、`settled_periods`（已结算期次数，首页终态文案据此区分有无正式记录）、我的角色（player/captain，`my.in_initial_roster` 表示是否在首轮名单内）、待办入口 |
| `POST /api/invite` | 公开 | `invite`（沿用） | `{ok}` + cookie |
| `POST /api/logout` | 报名者 | — | 删除本人 `player_sessions` 行并清 cookie |
| `POST /api/login` | 公开 | `{nickname, password}` | 签发 `player_session`（报名后换设备/过期时登录）；校验昵称 + **密码**（`hashlib.scrypt` 哈希 + 每人随机盐，`hmac.compare_digest` 比对；**邀请码不作为登录凭证**）；按「昵称」与 IP 双维度计失败并限速（同 IP 15 分钟 10 次失败 → 429）；失败 401；运营台可重置密码 |
| `POST /api/signup` | 公开（未报名） | `nickname, password, password_confirm, mmr, steam_friend_code, positions[], allies[≤2], rivals[≤2], intro, willing_captain (bool，默认 false), invite_code`；`allies`/`rivals` 为对方 Steam 好友代码列表；`password_confirm` 为确认本站登录密码，必须与 `password` 完全一致 | `{ok}` + `player_session` cookie；`password` 6–32 位且 `password_confirm` 必填并一致（缺失/不一致返回 400 `validation_error`；确认字段不落库），入库前 `hashlib.scrypt`（每人随机盐）存 `players.password_hash`（标准库，无新依赖）；邀请码只作报名门槛；昵称重复 / `steam_friend_code` 与其他有效报名者重复 / 关系与自身好友代码冲突等按校验返回 400 或 409 `state_conflict`；记录 `signup_ip_hash`（同一 IP 每小时成功报名 >N 不阻断，但写审计并在运营台标「待复核」供首轮名单锁定前批量清理） |
| `GET /api/me` | 报名者 | — | 本人全部字段（含 `steam_friend_code`、本人填写的 `allies`/`rivals` Steam 好友代码列表及 `allies_detail`/`rivals_detail`、是否可改、`in_initial_roster` 是否在首轮名单内）；`*_detail` 按当前好友代码动态查询有效报名者（`registered/active` 且未匿名化），展示 `{steam_friend_code, nickname}`，未报名/已匿名化 `nickname=null`（仅本人可见）；公开接口永不返回这些字段 |
| `PUT /api/me` | 已报名者（赛季未结束，按字段锁定规则） | 同上（可改关系/位置/MMR/steam/介绍/密码；改密码传 `password` + `password_confirm` 且二者一致；`password`/`password_confirm` 均留空或不传表示不改密码；只传非空 `password_confirm` 而不传 `password` 返回 400；关系为对方 Steam 好友代码列表） | `{ok}`；终态或字段已锁定时 409；`password_confirm` 缺失或不一致返回 400 `validation_error`；新 `steam_friend_code` 与其他有效报名者重复 → 409 `state_conflict`（排除本人）；PUT 响应不回显匹配结果；保存后 `/me` 重新读取 `/api/me`，已报名好友显示「昵称（Steam 好友代码）」，未报名仅显示代码 |
| `GET /api/season` | 公开 | — | 阶段、`league_url`、时间线、公示截止时间、是否已锁定、最新期次摘要 `period:{id,period_no,status}`（顶部「本期」按状态优先落点：选人中→`/draft`、选人完成/赛后→`/bracket`、其余→`/period`）、我的角色 |
| `GET /api/scoreboard` | 公开（仅 `score_public` 及之后） | — | `[{player_id, nickname, mmr, sp, positions, intro}]`（**无 steam/微信**）；`signup` 阶段返回 `{published:false, signup_count}`，**不暴露任何人 MMR** |
| `POST /api/score-disputes` | 报名者（`score_public` 内且 `now < min(首轮名单锁定+24h, score_lock_at)`） | multipart：`target_player_id, image (jpg/png ≤2MB), note?` | `{status, extracted:{nickname, mmr, confidence}}`；一致→`auto_rejected`；昵称匹配且分数不符→`pending_confirm`（**不改 MMR**，等运营确认）；低置信/昵称对不上→`pending_manual`；409 非公示期/新建已截止（顺延只处理存量）、400 校验、429 超限 |
| `GET /api/score-disputes/mine` | 报名者 | — | 我提的异议与结果 |
| `POST /api/score-disputes/{id}/appeal` | 被异议者本人（`score_public` 期内，含顺延） | multipart：`image? (jpg/png ≤2MB), note?` | 仅 `target_player_id` 本人、每条异议 1 次；`status→appealed` 转人工复核；409 非公示期/非本人/已申诉 |
| `POST /api/player-reports` | 报名者（`score_public` 内且 `now < min(首轮名单锁定+24h, score_lock_at)`） | multipart：`target_player_id, kind (smurf\|impersonation\|other), note, image? (jpg/png ≤2MB)` | `{status:'pending_manual'}`（不走视觉模型，全转人工）；409 非公示期/新建已截止（顺延只处理存量）、400 校验、429 超限（每天 ≤3 条、同一目标同日只受理第一条、不能举报自己） |
| `GET /api/player-reports/mine` | 报名者 | — | 我提的举报与结果（不含他人举报；不含被举报者说明正文） |
| `POST /api/player-reports/{id}/statement` | 被举报者本人（`score_public` 期内，含顺延） | multipart：`note?, image? (jpg/png ≤2MB)` | 每条举报 1 次；写 `statement_*`；409 非公示期/非本人/已说明 |
| `GET /api/scoreboard` 补充 | 公开（登录报名者） | — | 响应另带 `new_feedback_open`（新建异议/举报是否仍开放）、`my_reports`（不含被举报者说明正文）、`report_against_me`（`pending` + `report_id` + `status`/`kind`/`note`/`created_at`/`resolution_action`/`resolution_reason`/`resolved_at`/`stated`，不泄露举报人）、`score_disputes_against_me`（`dispute_id`/`status`/`note`/`created_at`/`appealed`/`can_appeal`/`resolved_at`/`resolution_reason`，不泄露提交人）供 `/scoreboard` 显示提示与申诉/说明入口 |
| `GET /api/vote` | 公开 | — | 状态（单轮）、`candidates`（**`signup` 阶段固定返回 `[]`，不提前暴露投票候选人与票数**；`score_public` 起才返回 `nickname, mmr, sp, positions, intro, votes, rank, elected`；页面票数区展示 MMR，SP 仅保留计算/详情）、`my_votes`、`can_vote`、`tied`；投票关闭后另返回 `ranking`（完整名次，含候补话事人：第 5、6 名） |
| `PUT /api/vote` | 报名者 | `{candidate_ids: [...]}` 整张选票覆盖（需求 FR-3.9 已定：投票期内可改票/撤票，旧票写 `captain_vote_events` 审计）；0–4 个互异报名者（单轮，无加投） | `{ok, votes}`；非投票期 409；重复投同一位 400 |
| `GET /api/period` | 公开 | — | `period.id`、`period.draft_epoch`、状态、在任者、车上 16 + 排队、动作计数 `{depart, clear, start_draft}`、`last_action`、`my_actions`。发车按实际席位，待完成动作按当前版本在任者去重，已完成动作按生效时审计。仅 `drafting` 起返回冻结快照 |
| `POST /api/period/board`、`/leave`、`/jump`（同一 `/api/period` 前缀） | 本人 | — | 仅 `boarding`。`board` 非本期正式且未在任者按序上车，`leave` 仅排队者下车，`jump` 仅在任话事人或前 16 位宝可梦跳车。退出本期释放所有保留位和发车意愿，自动重算。席位已变、请求不适用时 409 |
| `POST /api/period/depart`、`/undepart` | 本期正式或候补本人 | — | `depart` 仅 `idle/boarding`，满 4 席发车。`undepart` 限发车前撤回或未在任候补撤回顶班意愿，保留其宝可梦位置。发车后在任者用 `jump` |
| `POST /api/period/clear` | 在任话事人 | — | `boarding` 两位不同在任者确认后清车回 `idle` |
| `POST /api/period/start-draft` | 在任话事人 | `{period_id, draft_epoch}` | 确认面板打开时的期次与版本。缺参 400，旧期次、旧版或状态冲突 409。同版 4 人确认才冻结并开选。所有期次动作统一按实现契约 §2.1 加锁复核 |
| `GET /api/draft` | 公开 | — | 未开始选人（无 `draft_state` 行）返回空态 `{status:'idle', pick_no:null, teams:[], pool:[], can_pick:false, period_status}`；已开始返回 `server_now_ms, grace_ms, version, status, pick_no, round_no, current_captain_id, turn_started_at_ms, turn_void_at_ms, pick_order, teams[{team_id, seed_no, captain_id, captain{player_id,nickname,mmr,sp,positions,intro}, team_sp, picks[], pairs[{player_a,player_b,kind,formed_pick_no,title_code,delta}]}], pool[{player_id, slot_no, nickname, sp, mmr, positions, intro, picked, picked_by, picked_by_seed, picked_at_pick_no, hints[], preview[{other_player_id,kind,state,title_code,delta}]}], can_pick, my_team_seed, period_id, period_no, season_id, period_status`；**关系预测仅当前轮次且 `can_pick` 的话事人可见**：`hints` 为其选此人触发的称号 code 列表（`nuofu`/`mianzi`/`tuojiadaikou`/`baobanhunyin`/`dajiehe`；最后一张且宿敌给 `dajiehe` 而非 `nuofu`），`preview` 的 `state=ready` 带 `title_code/delta`（自己/已选队友可立即触发）、`state=waiting` 指向另一待选且 `title_code/delta=null`；其他视角 `hints/preview` 均为 `[]`。`teams[].pairs` 所有人可见，仅含已成立关系（单向不输出、不含隐私字段），运行中/完成/刷新可按真实 picks 复原 |
| `POST /api/draft/pick` | 当前轮次话事人 | `{pick_no, player_id, version}`（前端确认面板另锁定 period_id/current_captain_id 做本地核对，仅发送这三个字段） | 新状态（按当下视角返回，POST 后若仍轮到同一人可带下一手 preview，否则为空）；401 未登录/未报名；403 非当前话事人；409 `stale_version`/`voided`/`state_conflict`/`already_settled`；400 `validation_error`/`cannot_pick_self`/`already_picked`/`not_in_pool`；429 限速；到达时 `now_ms <= turn_void_at_ms` 即算按时（§5.2） |
| `GET /api/bracket` | 公开 | `?period=all\|N`（默认当期；`N` 查往期归档） | 4 队成员（`player_id/nickname/role/is_captain/mmr/sp/positions`，队名用话事人昵称）、`league_url`、3 套配对方案期望、选中方案、半决赛/决赛与结果；另带 `periods`（各期摘要）、`is_current`/`archived` 供 `/bracket` 往期归档选择与战报入口 |
| `GET /api/standings` | 公开 | `?period=all\|N`（可选 `track=captain\|pokemon` 看该 track 子排名） | 行：名次、昵称、总分（= 话事人 track + 宝可梦 track）、`track_captain`/`track_pokemon` 小计、`titles:[{code,name,count,delta}]`、`honors:[]`（当前荣誉标识）；另返回 `season`、`period`/`latest_period`、`settled_periods`、`status`/`has_provisional`、`rows`、`signup_count`（有效报名人数，用于榜单 0 人且未开赛时的空态提示“已报名 N 人。话事人当选、队员被选中后陆续上榜。”；筛选空态只说明当前筛选，`ended_early`/`finished` 使用终态文案） |
| `GET /api/reports/{match_id}` | 公开 | — | 单局战报：期次、场次、胜方、称号及得分明细、总榜名次变化、下一场已确定对阵、`status`（暂定/正式）；未录入 404 |
| `GET /api/honors` | 公开 | `?period=all\|N` | 流动荣誉（话事之王 / 最强宝可梦 / 卫冕冠军 / 当期 MVP / 复仇者，含并列）+ 赛季名人堂（未结束为空）；与 `/api/standings` 同源计算；`/period`、`/draft`、`/standings` 页面按此显示玩家荣誉标识 |
| `GET /api/grudges` | 公开 | — | `grudges[]`（成立恩怨 + 交手状态/次数/最近期次）、`bonds[]`；**无单向** |
| `GET /api/share/poster` | 公开 | `?period=all\|N`（`all`=最近已结算期；未结算 409/无已结算 404） | 当期海报数据（FR-13.5）：冠军阵容与决赛比分、当期 MVP、总榜累计榜首（含并列）、本期名次变化（以本期开选前累计榜为基准，含 `rank_before/rank_after/rank_change/is_new_entry`）、赛季/期次/生成时间/正式状态；只含公开昵称 |
| `GET /api/share/card/{player_id}` | 公开 | `?period=all\|N`（`all`=截至最近正式结算；可选已结算期次） | 个人战绩卡数据（FR-13.5）：名次、净分、正分合计、负分称号次数、出场期数、有胜负出场局数、胜场/负场/胜率、荣誉、已公开宿敌交手记录、`available_periods`、零局 `暂无战绩`；只输出公开数据并应用匿名化昵称 |
| `GET /api/health` | 公开 | — | `{ok}`（沿用） |

### 3.2 运营侧（`/api/ops/*`，需 `ops_session`）
| 方法 路径 | 请求要点 | 说明 |
|---|---|---|
| `POST /api/ops/login` / `logout` / `logout-all` | `{password}` | `logout-all`：清空全部 `ops_sessions`（换口令后使用，写审计）； 比对 `OPS_PASSWORD`（`hmac.compare_digest`；启动时要求长度 ≥16，否则拒绝登录并报配置错误），签发 `ops_session`（HttpOnly，SameSite=Lax，Secure，`Path=/api/ops`）；**DB 限速**：同一来源 15 分钟内失败 ≥5 次 → 429（`ops_login_attempts`） |
| `POST /api/ops/season/league-url` | `{league_url}` | 更新 Steam 联赛链接（任意阶段，写审计）；仅接受 `http://`/`https://` 且长度 ≤500，否则 400 |
| `POST /api/ops/season/init` | `{name, periods_total, league_url?}` | 创建 S1 赛季单行（`status='signup'`）；已有赛季则 409；也可由迁移 seed；`league_url`（Steam 联赛页链接，策划书承诺「贴到网站上」）由运营在 `/ops` 填写，首页/对阵页展示 |
| `GET /api/ops/state` | — | 赛季状态、当前期、待办、审计摘要（含报名者私密字段，仅运营）；`thresholds`/`registered_count`/`candidate_count` 为首轮有效集合口径，`signup_count`/`season_signup_count` 为赛季总报名，另有 `relock`（`allowed_stage`/`met`/当前报名与候选数/差额）与玩家 `candidate`/`in_initial_roster` 标记 |
| `POST /api/ops/season/lock-initial-roster`（兼容旧路径名） | 运营；重锁可传 `{confirm:true}`（显式 `confirm:false` → 400） | 两种模式：①`signup` 首次锁定首轮公示/投票名单 → `score_public`，写 `score_lock_at=+24h`；②`score_public`/`score_locked` 且尚无投票轮次时**重新锁定首轮名单**：按当前有效报名者/当前有效候选（含锁定后新报名、排除已失效/已移出候选）生成新首轮名单并重新公示 24 小时（重置 `registration_closed_at`/`score_lock_at`），保留全部报名、原始关系、历史审核与审计并追加 `season.relock_initial_roster` 审计；`captain_vote` 及之后 409 不可重锁。两条路径前置（FR-1.8）：有效候选 ≥4 且有效报名者 ≥20，否则 409 附差额 `{need_players, need_candidates}`。锁定后普通报名仍开放，已锁定首轮名单内候选/计票以首轮有效集合为准，不追溯改写 |
| `POST /api/ops/season/reopen-registration` | — | **废弃，不进入新流程**（固定 409，不改写数据）。赛季报名持续开放；需要调整首轮名单时改用上面的 `lock-initial-roster` 重锁路径（仅开票前） |
| `POST /api/ops/season/score-correct` | `{player_id, mmr, reason, evidence}` | 仅 `score_public` 期内且 `now < score_lock_at`；写审计（旧值/新值）；已锁定 409 |
| `GET /api/ops/score-disputes` | `?status=pending_confirm\|pending_manual\|appealed\|all` | 异议列表（含缩略图、模型提取结果、申诉） |
| `POST /api/ops/score-disputes/{id}/resolve` | `{decision: correct\|reject, mmr?, reason}` | 人工复核（`pending_confirm`/`pending_manual`/`appealed` 均可）：更正或驳回；写审计；`correct` 同事务改 MMR/重算 SP（`pending_confirm` 的 `correct` 即确认自动初审） |
| `GET /api/ops/player-reports` | `?status=pending_manual\|resolved_upheld\|resolved_dismissed\|all` | 公示期举报列表（含截图、被举报者说明） |
| `POST /api/ops/player-reports/{id}/resolve` | `{decision: uphold\|dismiss, action?: correct_mmr\|anonymize\|delete\|exclude\|none, mmr?, reason}` | 人工裁决：`dismiss` → `resolved_dismissed`；`uphold` → `resolved_upheld`，`correct_mmr` 同事务改 MMR/重算 SP（`smurf` 限期改正）、`anonymize`/`delete` 复用玩家删除接口、`exclude` 复用移出候选；写审计 |
| `POST /api/ops/season/extend-score-lock` | `{minutes, reason}` | 顺延 `score_lock_at`（仅 `score_public`，写审计；延长期内只处理已提交的异议/举报） |
| `POST /api/ops/season/lock-score` | — | 提前锁定公示分数（`score_public → score_locked`） |
| `POST /api/ops/season/candidates/{player_id}/exclude` | `{reason}` | 把候选人移出选票（退选/拒绝当选）；仅投票开始前（`signup`/`score_public`/`score_locked`），且**排除后有效候选（`willing_captain=1` 且未被移出）须 ≥4**，否则 409（不足 4 位候选时运营 `season/end` 提前结束）；写审计 |
| `POST /api/ops/players/{player_id}/delete` | `{reason, mode: delete\|anonymize}` | 「删除候选」仅投票开始前且删后有效候选 ≥4；删除普通报名者须保证删后有效报名者 ≥20（不能跌破开赛门槛）；**硬删仅限 `signup` 阶段**（尚未解析关系、无任何依赖行；首轮名单锁定后 `season_relations` 等已写入）→ `delete`：删除该玩家的 `player_relations`/`captain_votes`/`player_sessions`/`season_exclusions`，并把他人 `player_relations.to_player = this.id` 置 NULL（保留 `to_steam_id`）；若仍有旧表/其它表外键引用则退回 `anonymize`；**被硬删/匿名化的昵称不得再被报名复用**（`/api/signup` 校验昵称不在历史已删昵称集合，集合来自 `audit_logs` 的 `old_nickname`）；被硬删/匿名化后其原 Steam 好友代码释放（`players.steam_friend_code` 置空或行删除，不再计入有效报名者唯一性）；`score_public` 及之后或任何有依赖行（`season_relations`/`encounters`/`roster_changes`/`season_exclusions`/`season_captains`/`period_roster`/`draft_picks`/`points_ledger`）一律 `anonymize`：**`status='withdrawn'` + 新列 `players.anonymized_at=NOW()`**（不改旧 CHECK 枚举）、昵称改 `已删除-{id}`、清空 `steam_friend_code`/`wechat_nick`/intro/`player_relations`/**`password_hash`/`signup_ip_hash`**（`season_relations`/`encounters` 保留，历史积分与恩怨板记录不悬空），同事务删除其 `player_sessions` 与 `boardings`（原 cookie 立即失效、密码不可登录）；`start_draft` 写 `period_roster` 时只取非 withdrawn 的报名者（`/api/period` 的车上/排队同理过滤）；**若该玩家是 `season_captains.status='active'` 的话事人 → 409（须先走 `withdraw`，由候补递补）；例外：赛季已 `finished`/`ended_early` 收尾清理时允许原位匿名化在任话事人（保留历史身份与赛果、不扣分不递补）**；保留 id 与积分流水；写脱敏审计 |
| `POST /api/ops/season/vote/open` / `vote/close` | — | 开投票（**先执行 24h 惰性锁定判定**，前置 `status='score_locked'` 且有效候选 ≥4、有效报名者 ≥20，否则 409）/ 关投票：统计；无边界并列 → 写 `season_captains`（`elected_via='main'`）；有边界并列 → **同一事务**在并列者间按「成立的恩怨对数 ↓ → 成立的羁绊对数 ↓ → `app/rng.py` 抽签」决出剩余席位（`elected_via` 记 `grudge` / `bond` / `lot`），写 `season_captains` 与 `captain_vote_rounds.result`（含并列者、各自计数、抽签值，可复核）；种子 `seed_no` 同事务按 MMR 升序+同分抽签写入；赛季置 `captains_set` |
| `POST /api/ops/season/captains/{player_id}/withdraw` | `{reason}` | 登记在任话事人弃权/退出：同一事务置 `season_captains.status='withdrawn'`、`withdrawn_at=NOW()`；写「临阵脱逃」−7 流水（`s{season}:linzhentaotao:{player}`）；取 `ranking` 中下一个未拒绝的候补 → 新增 `season_captains` 行（`elected_via='substitute'`, `status='active'`）；4 位 active 按 MMR 升序+同分抽签重排 `seed_no`（当前期 `idle` → 当期生效；当期已开始 → 保持本期发车时的正式/候补身份、展示/上下车/重算/开选均按本期发车身份，缺人走 FR-7.5，递补与重排种子下一期生效；清车后重发以最后一次成功发车/清车为身份边界）；**候补用尽 → 赛季 `ended_early`**（冻结当前期与 `draft_state`；公开 `ended_reason` 用固定文案，不拼接运营填写的个人原因，原因只留审计） |
| `POST /api/ops/season/captains/{player_id}/decline` | `{reason}` | 登记「候补被叫到递补时拒绝接任」：写 `captain_declines` + 「临阵脱逃」−7 流水（同 event_key）；自动顺延下一位候补递补；同时清除该候补本期 presence（`idle`/`boarding` 重算在任席位）；无候补 → 赛季 `ended_early`（固定公开原因，原因只留审计） |
| `POST /api/ops/season/end` | `{reason}` | 提前结束 |
| `POST /api/ops/periods/open` | — | 开下一期（`period_no+1`，`idle`）；前置：赛季 `captains_set`/`ongoing`、无未 `settled` 的期、`period_no < periods_total`、非 `ended_early`/`finished`，否则 409；最后一期结算后赛季自动置 `finished` |
| `POST /api/ops/periods/{id}/roster-change` | `{team_id, kind: substitute\|less_one, out_player_id, in_player_id, note}` | 缺人/替补登记；仅 `drafted` 之后、`settled` 之前可改，已 settled 409；**事务内锁 `periods` 行并复核状态**；服务端校验：`out_player_id` ∈ 该队 `members(team)`；`substitute` 的 `in_player_id` 须为报名者、非话事人、本期未在别队、且 ∉ 该队当前 `members`（含 `less_one` 出局者）；`less_one` 不接受 `in_player_id`；`in_player_id != out_player_id` 且 `in_player_id` 不在该队当前 `members`；不满足 400；**状态机**：原成员仅可 `active→out` 一次、替补仅可 `substitute_in→out` 一次（`out_player_id`/`in_player_id` 部分唯一索引防重复），`seq` 每期单调递增。缺 N 人逐人登记（多条 `substitute` / `less_one`）；**谈不拢弃权不走本接口** → 按该场比赛结果 `status='forfeit'`、胜方=对手录入 |
| `POST /api/ops/periods/{id}/no-show` | `{team_id, player_id, note}` | 放鸽子人工标记（入参 `player_id` 写入 `roster_changes.out_player_id`，`kind='no_show'`），不参与结算；仅选人开始后（`drafting`/`drafted`）可登记，开始选人前无队伍快照故 409；锁 `periods` 行；**若 `player_id` 是在任话事人且本期已开始选人** → 同事务写「临阵脱逃」−7（`s{season}:linzhentaotao:{player}`，`board='captain'`，`period_id=NULL`）；单次超时让位不算放鸽子 |
| `POST /api/ops/players/{player_id}/reset-password` | `{new_password}` | 重置该玩家密码（写哈希、清其 session、写审计） |
| `POST /api/ops/seed-titles` | — | 幂等写入/更新 `title_defs` 22 条（分值为定稿值）；**仅首个期次 `periods` 建立之前（赛季未进入 `ongoing`）可调用**，之后 409 |
| `POST /api/ops/matches/{id}/result` | `{winner_team, status, score_a, score_b, dota_match_id, note, played_at?}` | 锁 `periods` 行并复核状态；`status IN ('done','forfeit')` 时 `winner_team` 必须 ∈ {该场 `team_a`, `team_b`} 否则 400；`played_at` 入参为 **epoch 毫秒或带时区 ISO8601**（如 `2026-12-18T21:50:00+08:00`），服务端统一转 UTC 并按 `db_now()` 格式落库，非法格式或**超出 `[本期 drafted_at − 7d, now + 5min]` 范围（如误传 10 位秒级 epoch 会落成 1970）→ 400**；用于替补/少打生效时点判定：**首次录入**（或原 `played_at IS NULL` 的重录）且本期已有 `roster_changes(kind IN ('less_one','substitute'))` 时必填（实际开打时间；仅 `no_show` 不触发），否则缺省=now；**修改已有结果且原 `played_at` 非空时不传则保留原值**（不会前移）；`status IN ('pending','void')` 时同一事务把 `played_at` 置 NULL（改回 done/forfeit 时按重录规则重取）； 录入/修改比赛结果（结算确认前可改，写审计） |
| `POST /api/ops/periods/{id}/settle` | `{confirm: true}` | 单事务「计算 + 确认 + 置 `settled`」（幂等：已 `settled` 直接返回快照）；未带 `confirm:true` 返回预演摘要（3 场结果+两队决赛队+成员数）不落库；前置：`periods.status='drafted'` 且 3 场 `period_matches` 的 `status IN ('done','forfeit')`（`pending`/`void` 均拒绝），否则 409 `state_conflict` |
| `GET /api/ops/audit` | `?limit=` | 审计日志 |

## 4. 前端页面与路由
### 4.1 路由
现有 `main.js` 用 `pages[path]` 精确匹配；扩展为「精确 + 前缀」匹配：

| 路由 | 页面 | 说明 |
|---|---|---|
| `/` | 首页 | 阶段进度、入口卡片（投票 / 本期名单 / 选人 / 对阵 / 排行榜 / 恩怨板 / 我的报名） |
| `/signup` | 报名 | 新表单：参赛昵称、**登录密码**（6–32 位，带显示切换）、MMR（数字）、Steam 好友代码、位置多选、**「愿意当话事人」勾选**（默认不勾）、战友×2、宿敌×2（输入对方 Steam 好友代码（5–20 位数字）；不提供昵称联想；首页报名进度卡展示已报名昵称与愿意当话事人标记）；文案明确「报名是赛季身份，不等于参加本期」；赛季进行期间报名持续开放，仅 finished/ended_early 拒绝 |
| `/login` | 登录 | 昵称 + 密码 → 签发 session（过期/换设备时用；改密入口在 `/me`） |
| `/me` | 我的报名 | 查看/修改允许变更的资料（按当前分数锁定/赛季状态校验）；展示私密 Steam 好友代码；生成个人战绩卡（按期可选，FR-13.5） |
| `/scoreboard` | 分数公示与异议 | 选手列表（昵称/MMR/位置/介绍）+「有异议」上传截图 +「举报」（类型/说明/截图）；我的异议/举报状态；被异议者申诉入口；被举报者提示与说明入口 |
| `/vote` | 投票选话事人 | 候选人卡片（MMR/位置/简介）实时票数/排名；勾选 0–4 位确认；指针按下/滚动保护避免轮询刷新丢点击；保存后与关闭/终止态给下一步（回首页 / 看本期名单）；已当选标记；关闭时的并列裁决结果 |
| `/period` | 本期名单 | 二级页签固定「名单 / 选人 / 对阵」，页签只切换不显示动作计数；首屏当前操作卡（余位/上车/加入排队/下车/跳车/发车/锁定名单并开始选人，缺本人时高亮空勾与主按钮）+ 紧凑实时名单（4 话事人位、车上 16 个实际车位、排队/候补/原车位保留）；`boarding` 期间排队下车、占席跳车，按队列自动补位，话事人跳车按正式优先/候补顺位重算；在任话事人分别核对同一版 4+16 名单，`start_draft` 达 4/4 才写入并冻结 20 人名单，之后隐藏上下车/跳车入口；规则、完整身份表、详细乘客与动作历史折叠；展示荣誉标识 |
| `/draft` | 选人页 | 顶部粘性栏（轮到你/轮到谁、第 k/16 手与轮次、我队上一手与下一手、倒计时/宽限）；4×4 蛇形棋盘（每队四轮固定格、当前格描边、连选箭头、双方关系标记与可展开明细）；单列待选表（昵称/MMR/号位/与我队关系/选入，默认稳定序、MMR 可排序、点行锁定唯一预览、点「选入」开确认面板）；确认面板锁定 `{period_id,pick_no,version,player_id,current_captain_id}`、显示本手触发关系与合计、取消零请求、连点只提交一次、关闭动画遮罩防穿透、状态变化/409 立即作废；当前话事人专属预测，所有人可见已成立关系；空态 3/4 复用开始选人确认并原位切到 running；个人视角（队长/已被选/等待/未上车/游客上一手）；完成态主按钮「看我队对阵」/「看对阵」 |
| `/bracket` | 对阵 | 4 队阵容（话事人队名、成员 MMR 与位置、「我」标记）；我队的下一场优先并保留全局下一场、可定位到我的比赛卡片与双方高亮；3 套方案期望值对比与选中方案；半决赛/决赛结果（作废场次标「本场作废 · 不计分」）；支持 `?period=N` 查看往期归档与战报入口 |
| `/standings` | 排行榜 | 总榜（筛选「总分 / 话事人得分 / 宝可梦得分」，展开看两项得分）、按期筛选、称号明细、荣誉标识；暂定/正式榜提示与无高频轮询文案 |
| `/report/:match_id` | 单局战报 | 暂定/正式战报（话事人队名、MMR/位置）、称号得分明细（`话事人得分 / 宝可梦得分`）、名次变化、下一场对阵；作废场「本场作废 · 不计分」；运营可点「生成图片」 |
| `/grudges` | 恩怨板 | 恩怨局（未交手/已交手）与羁绊 |
| `/honors` | 荣誉与名人堂 | 流动荣誉、赛季名人堂、当期海报/分享图片生成（FR-13） |
| `/ops` | 运营台 | 口令登录；阶段/投票/结果/结算/替补/审计；结算页可生成当期海报与单局战报图片（FR-13.5） |

- `vercel.json` rewrites 为每个新路由（及 `/period/:path*`、`/draft/:path*` 等前缀）加 `destination: /index.html`；顶部一级导航收敛为四项：**首页 / 本期 / 榜单 / 荣誉**（登录/我的固定右上角），「本期」按最新期次状态优先落点（选人中→选人、选人完成/赛后→对阵与战报、其余→本期名单），本期名单页与二级页签始终直达、不强制跳转；一级内二级页签：本期（名单 / 选人 / 对阵）、榜单（公示 / 排行榜）、荣誉（荣誉 / 恩怨），页签只负责切换、不承载动作计数；单局战报只从对阵卡片进入；报名入口在首页当前阶段主 CTA（报名期），投票入口在 `captain_vote` 阶段首页主 CTA。
- **P7 视觉改版（2026-12-24）**：主色 `#0a111d/#121e2e`，青 `#70e9f3` 用于主行动/当前状态，金 `#ffca6a` 用于荣誉；桌面导航与内容边缘对齐、赛事页内容约 1100px、表单保留 680px 窄栏。赛后首页首屏按需读取 `/api/bracket?period=N`、`/api/honors?period=N`、`/api/standings?period=all`（同页停留每 30 秒与从后台返回时刷新、请求串行防乱序；不跨刷新缓存、不写 sessionStorage，并清理旧版残留；失败/缺失退回原行动入口），展示决赛胜者/比分/判负标识、当期 MVP 与赛季总榜前 4；正常 `finished` 额外标注「赛季已结束」并提供「赛季名人堂」入口 `/honors?section=hall`（荣誉页首轮渲染后一次性定位到名人堂区块；正常 `/honors` 与历史期次链接仍从页首进入）；无比分只写胜者且战报标签/目标一致（有 final id 一律「看决赛战报」→`/report/id`，否则「看对阵」→`/bracket?period=N`）；报名首页突出 `signup_count/20`、`willing_captain_count/4`、立即报名与「先公示 24 小时再投票」。榜单取消独立状态卡与生成时间，同排短筛选「全部期次/总分」，行内展开两项分与全部称号次数（保留已展开行）；荣誉以领头鹅主卡 + 轻量网格呈现（`align-items:start`，多人并列直接列出全部昵称与「我」，网格卡片点开看完整排名，海报按钮紧随荣誉之后）；选人页顶部吸顶状态条（期/手/轮到你/倒计时）+ 手机候选优先两列卡片（保留介绍/提示，长昵称可增高）+ 四队摘要折叠、桌面候选池与四队并排；已冻结期次隐藏到场标签。
- **P8 体验修复（2026-12-28/29）**：① 报名/改密前后端一致要求 `password_confirm`；昵称提交前必选确认并展示即将提交的昵称（确认字段仅前端）；校验失败滚动聚焦首错，`/me` 内容区展示成功状态，退出二次确认。② 主页面首屏使用轻量骨架屏；榜单与投票页数据更新经 `poll-defer` 统一延迟器：滚动/展开/筛选/编辑时保留当前内容并显示“有更新 + 立即刷新”，停止操作约 8 秒后自动应用，应用时保留筛选、展开、焦点、滚动与未保存选票草稿。③ 首页报名进度卡显示真实首轮名单锁定时间或“待群内商定”、开赛时间“待定，群内通知”（`start_at/start_time/started_at` 真实字段接入为后续项）及复制当前站内报名链接；报名/登录/改密文案统一“参赛昵称 / Steam 好友代码（5–20 位数字，不填 Steam 密码或验证码）/ 本站登录密码”；话事人/宝可梦/SP 在报名页就地解释，发车/上车在本期页解释；位置统一“可多选，至少 1 个”；战友/宿敌补充互填与未报名暂存说明。④ 榜单 `signup_count` 用于 0 上榜且未开赛时的空态说明（“已报名 N 人。话事人当选、队员被选中后陆续上榜。”；筛选空态只说明当前筛选，终态不再预告开放）；报名期已登录者空态按钮统一去 `/me`“查看我的报名”；首页报名进度卡附近展示已报名昵称名单（话事人候选优先并带标记，≤20 人全展示、超出折叠 20 人后可展开滚动）；主要空状态按阶段给下一步按钮；个人战绩卡等分享弹窗提供“下载图片”按钮并保留移动端长按提示。

### 4.2 实时刷新与时钟
- 轮询封装：`poll(fetchState, intervalMs)`；选人页：**当前话事人 1s、其他 2s**；本期名单/投票页 2s、其余 5s；`document.hidden` 时暂停，`visibilitychange` 恢复；页面切换/卸载清理定时器；请求串行（上一次返回后再排下一次，避免堆积）。
- **服务器时钟**：每个状态响应带 `server_now_ms`；前端记 `offset = server_now_ms - Date.now()`（用响应往返中点校正更佳）；倒计时只用 `Date.now() + offset` 计算，**不信任本机时钟**。
- 选人页倒计时：`t < 60s` 绿色倒计时；`60s` 到 `turn_void_at_ms` 之间为宽限段（卡片仍可点，服务端仍受理）；到达 `turn_void_at_ms` 后显示「超时，顺位已让出」等下一次状态刷新。点卡后按钮进入 pending 禁用，等待服务端返回再解锁（防双击）。

### 4.3 交互要点
- 本期优先显示本人可做的动作和动态名单。排队者显示「下车」，已占席者显示「跳车」，跳车前提示将释放位置并记录主动放鸽子。清车和开选需二次确认。开选面板列 4 位在任话事人、16 位宝可梦，排队另列，提示「4 人确认后立即开始计时，不能再跳车或自动补位」。取消不发请求。旧期次或版本变化立即关闭旧面板，提示「名单已变，请重新确认」。以服务端返回为准。
- 投票：勾选最多 4 位（超出禁用），提交为整张选票；显示「我投的」标记与实时名次；关闭投票时边界并列按「恩怨数 → 羁绊数 → 抽签」自动裁决并展示结果。
- 选人页所有人可看；当前话事人高亮「轮到你」；非当前用户卡片不可点（无点击事件）。
- 移动端：卡片网格自适应，触控目标 ≥44px；沿用现有深色模式与 `decorate()` 图标。
- 固定声明（验收项，需求 §10，与 `proposal.md` 口径一致）：首页/页脚「群友自己玩的，纯图个乐 · 不收费 · 不发奖」；报名页「只填好友代码，不用给密码或验证码」；放鸽子处「图个乐，自愿」；测试断言页面含这些文案。

## 5. 算法细节
### 5.1 SP 与蛇形顺序
```python
def sp(mmr: int) -> int: return (mmr + 50) // 100          # half-up；禁止用 Python round()（银行家舍入）
```
- **无工资帽**（2026-12-19 拍板）：没有每队预算、豁免位、兜底、扣帽；每手从池里任选。

- 种子：4 位话事人在 `captains_set` 时按 `(mmr, lot)` 升序排 1–4 号；MMR 相同者用 `app/rng.py`（`secrets` 实现）抽签，写入 `season_captains.seed_no`；`start_draft` 只读该列。
- `pick_order = [1,2,3,4, 4,3,2,1, 1,2,3,4, 4,3,2,1]`；第 `pick_no` 手（1 起）的队伍 = `pick_order[pick_no-1]`；轮次 = `(pick_no-1)//4 + 1`。

### 5.2 选人状态机（服务端权威）
**无工资帽**：没有预算判定、没有豁免位、没有兜底、没有扣帽；每手任何人都可选池中未选宝可梦。**超时 = 让位**：把当前这一手与后面最近的、属于别的话事人的一手交换顺位（见下 `skip_on_timeout`）。
```
start_draft():  读 period_roster/period_captains 创建 4 个 period_teams（seed_no 来自 period_captains；team_sp 选人完成时写入）；写 draft_state(pick_no=1, pick_order=蛇形种子序, version=0)；start_turn(1, now)
start_turn(k, started_at_ms):
    if k > 16: status='done'；period→drafted；计算 team_sp 写入 period_teams；compute_pairing()；建 period_matches；return
    void_at = started_at_ms + 60_000 + grace_ms                   # grace_ms=1500
advance(now_ms):                                              # 惰性推进
    advanced = False
    while status=='running' and now_ms > turn_void_at_ms:            # pick 在 == 时仍算按时
        t = turn_void_at_ms                                   # 以截止时刻（非 now）为下一手起点
        skip_on_timeout(t)                                    # 超时让位（下）
        start_turn(current_pick_no + 1, t)
        advanced = True
    if advanced: version += 1                                  # 未推进则 version 不变（60s 内正常点卡不 409）

skip_on_timeout(t):
    # 把当前手 k 与后面最近的「不同话事人」的手 j 交换（pick_order[k-1] <-> pick_order[j-1]）
    k = current_pick_no; owner = pick_order[k-1]
    j = next(i for i in k+1..16 if pick_order[i-1] != owner), 若无则 None
    if j is not None:
        swap(pick_order[k-1], pick_order[j-1])
        new_owner = pick_order[k-1]                           # 接手本手的话事人
        写 draft_events(seq++, kind='timeout_swap', pick_no=k, from_captain=owner, to_captain=new_owner, occurred_at_ms=t) + audit
    else:                                                     # 后面没有别的话事人的手 → 剩下几手连续自动归他（不再计时）
        for h in k..16:
            p = 池中剩余第一张（SP 从高到低、同分按昵称）
            写 draft_picks(pick_no=h, team_id=owner 的队, captain_id=owner, actor_id=NULL, player_id=p, selection_mode='auto_timeout', sp=sp[p], started_at_ms=t, ended_at_ms=t)
            写 draft_events(seq++, kind='timeout_auto', pick_no=h, from_captain=owner, to_captain=owner, occurred_at_ms=t)
        current_pick_no = 16                                  # 随后 start_turn(17) 结束选人
    # 不改变「每人 4 手」；可连环让位；pick_order 是可变数组，已持久化
pick(actor, pick_no, player_id, version, now_ms):
    事务内加锁（PG: SELECT ... FOR UPDATE draft_state；SQLite: BEGIN IMMEDIATE）
    校验赛季非 ended_early/finished、期非 settled，否则 409 state_conflict
    advance(now_ms)
    校验：status=='running'（否则 409 voided/state_conflict）；
          pick_no < current_pick_no → 409 voided（迟到请求指向已过手/超时）；
          pick_no > current_pick_no → 409 state_conflict；
          pick_no == current_pick_no 且 version 一致（否则 409 stale_version）；
          actor == 当前话事人；**actor != player_id**（话事人不可自选）；player 在未选池；
    写 draft_picks(pick_no=current_pick_no, team_id=owner 的队, captain_id=owner, actor_id=actor, player_id=player_id, selection_mode='manual', sp=sp[player_id], started_at_ms=turn_started_at_ms, ended_at_ms=now_ms)
    start_turn(current_pick_no + 1, now_ms)；version += 1；commit
```

- **同一手四位话事人都超时**：已在该手超时过的不再接回该手；四人全超时后仅该手按当前 owner 自动归队（`auto_timeout`，`detail.reason='all_captains_timeout'`），下一手按当前 `pick_order` 重新计时，不自动完成整轮。若同一 `pick_no` 同时凑成多对「成对」称号，第一对用基础 event_key，其余追加 `:{earlier_player_id}` 后缀。
- **`draft_picks` / `draft_events` 分工（冻结）**：`draft_picks` 每个 `pick_no` 恰好一行，只存**最终选走**的宝可梦（**无 `outcome` 列**；`selection_mode='manual'|'auto_timeout'`，`actor_id IS NULL` = 超时自动归队）；超时换位/连续自动归队的每一步写 `draft_events`（`seq` 递增、append-only）。所有下游（成员集合、成对、头马/自动马）直接读 `draft_picks` 全表，不按 outcome 过滤。

- **GET 只读快路径**：`GET /api/draft` 命中时**只做只读查询**：仅当 `status=='running'` 且 `now_ms > turn_void_at_ms` 才转入写事务调 `advance()`（事务内重新加锁并复核）；否则不开事务、不写库。写接口（`pick`）一律在事务内 `advance()`。`advance()` 单次最多推进 16 手；并在 `periods.status='settled'` 或赛季 `ended_early/finished` 时直接停下（冻结，不再改任何表）。
- 若该队话事人缺席：无人可点卡，到点按超时让位处理（下一位先选）——**不设代管**。
- **关键点**：① 一手之内池子不会变（只有当前话事人能选），`void_at` 在 `start_turn` 时确定，无需后台计时器；② 连续超时时下一手起点取上一手的 `void_at`（不是请求到达时刻），保证结果与轮询频率无关；③ 选人请求到达 `now_ms > turn_void_at_ms` 时，`advance()` 已先处理并推进，随后返回 409 `voided`；`now_ms == turn_void_at_ms` 仍算按时；④ 让位只改 `pick_order`（数组 swap），`draft_state.version` 递增，前端下次轮询即见新顺序。

### 5.3 BT 配对
```python
from fractions import Fraction
schemes = [((1,2),(3,4)), ((1,3),(2,4)), ((1,4),(2,3))]       # seed_no
s = {t.seed_no: t.team_sp for t in teams}                      # 话事人 + 全部宝可梦
seed_of_team = {t.id: t.seed_no for t in teams}
def team_seed(player):                                         # 统一转成 seed_no 键
    tid = team_of(player, period)                              # team_id 或 None（本队无该人）
    return seed_of_team.get(tid)
def p_win(i, j):                                               # i,j 均为 seed_no
    den = s[i] + s[j]
    return Fraction(s[i], den) if den > 0 else Fraction(1, 2)   # 全 0 SP 退化
for scheme in schemes:
    pairs = {frozenset(p) for p in scheme}
    opp = {t: other for a, b in scheme for t, other in ((a, b), (b, a))}
    e = Fraction(0)
    for rel in season_relations(kind='grudge'):
        u, v = team_seed(rel.player_a), team_seed(rel.player_b)
        if u is None or v is None or u == v: continue          # 本期未上场/同队：不可能相遇
        if frozenset((u, v)) in pairs: e += 1                  # 同场半决赛直接对阵
        else: e += p_win(u, opp[u]) * p_win(v, opp[v])         # 不同半区：各自赢半决赛的概率积
    expected[scheme] = e
best = max(expected.values()); tied = [k for k, v in expected.items() if v == best]
chosen = secrets.choice(tied) if len(tied) > 1 else tied[0]   # 完全并列随机
```

- 用 `Fraction` 精确比较（避免浮点误差把「完全并列」判成不等）；落库统一 `f"{f.numerator}/{f.denominator}"`（`str(Fraction)` 对整数会变成 `"0"`/`"1"`，不用它），`pairs` 存为 list（`frozenset` 不能 JSON 序列化）；前端显示 3 位小数。
- `team_sp` 在选人完成时写入 `period_teams`；替补/缺人不改 `team_sp`（建议，见需求 §14）。
- 配对写入 `period_pairings`（3 行 + chosen）并生成 `period_matches`：`semi` slot 1/2 各一场（两对），`final` slot 1 待半决赛胜者填入。
- **决赛自动回填**：录入半决赛结果为 `done/forfeit` 时，同一事务把胜者写入 `final.team_a`（semi slot 1）/ `final.team_b`（semi slot 2）；`void` 只作重赛占位，不回填。录入接口前置校验：`semi` 可为 pending/done/forfeit/void（void 仅作重赛占位，改回 pending/void 的同一事务清空已回填的 `final.team_a/b`；改回 done/forfeit 时重新回填）；**改半决赛结果时若 `final` 非 `pending` → 409 `state_conflict`**（须先把决赛改回 `pending` 再改半决赛）；`final` 两队必须已回填且非 void；`settled` 后 409 `already_settled`。

### 5.4 关系解析与混填（按适用的投票或期次名单锁定；老六/错付双方均出场后入账）
```
for each from_player f, relation (f → g, kind_k) with g 已解析:
    rev = relation(g → f) if exists
    if not rev: continue                                      # 单向：仅存档
    if kind_k == rev.kind == 'ally':  season_relations(bond,  origin='mutual_ally')
    elif kind_k == rev.kind == 'rival': season_relations(grudge, origin='mutual_rival')
    else:                                                      # 混填 → 按宿敌算
        season_relations(grudge, origin='mixed', a_fill, b_fill)
        （老六 +5 / 错付 −5 此处**不**入账：等双方本赛季都出场过后，在期结算时写 points_ledger，见 §5.5）
```

- 每对只处理一次（`player_a < player_b`）；首轮名单锁定写入已有报名者关系，后续新报名者在首次参加的未开始期次前追加 `season_relations`（均不写 `points_ledger`）；老六/错付在**混填双方本赛季都出场过**后的第一次期结算（`settle`）时写入 `points_ledger`（`board` 写 NULL，读取时按是否话事人归 track）并记 `settlements(kind='once_mixed')`；幂等靠 `event_key`。
- 解析按 `player_relations.to_steam_id = players.steam_friend_code` 匹配有效报名者（`eligible_registered_players` 序列化不含好友代码，需要时另取 `{id: steam_friend_code}` 补齐本地副本）；首轮名单锁定时解析已有报名者，后续新报名者在首次参加的未开始期次前追加解析；解析后所有下游逻辑只认 `player_id`（`to_steam_id` 仅存档）。

### 5.5 称号结算映射（22 个）
结算输入：本期 `period_roster`、`period_teams`、`draft_picks`、`season_relations`、`period_matches`（`status='done'`/`'forfeit'` 计入；`void` 不计；`forfeit` 按录入胜者计，需求 FR-8.2 已定）、`roster_changes`。

**成员集合（所有称号统一口径）**：队伍归属 = `period_teams.captain_id`（话事人）或 `draft_picks(team_id=team)`（宝可梦；`draft_picks` 全表即最终选人）；对某场 `m`：`members(team, m) = 该队成员 − (roster_changes 中 kind IN ('less_one','substitute') 且 created_at <= m.played_at 的 out_player) + (roster_changes substitute 同时间条件的 in_player)`（已打完场次 `played_at` 必非空；`pending` 场次不计分）（被替补换下的人同样移出；**已打完的场次不追溯**：登记晚于 `played_at` 的不影响该场，按该场当时成员集合计分）。破阵/夺冠/击掌/拥泣/手刃/伏诛/头马/自动马按场次用 `members(team, m)`；到阵 = 本期至少一场 `done`/`forfeit` 的 `members(team, m)` 含本人；`less_one` 或 `substitute` 的 out_player 自登记时间起（含尚未开打的场次）不拿任何称号积分，**登记前已打完的场次按其时集合保留得分**。
- **成员变更回放**：`roster_changes` 按 `seq` 顺序回放；同一 `(period, player)` 状态机见 §2.1——原成员 `active→out` 一次、替补 `substitute_in→out` 一次（`out_player_id` / `in_player_id` 部分唯一）；不能对已 out 者重复登记、不能把已 out 者再补入。
- **判负 / 夺冠口径**：`forfeit` 以该场录入的 `winner_team` 为准，全部胜负类称号（**含夺冠，按决赛该场 `members(team, final)`**）与正常输赢同等结算；`void` 不产生任何事件。
- **选人称号归属 vs 成员集合**：选人阶段归属 = 该手 `draft_picks.captain_id`（当期在任席位；顶班候补占席时为该候补）；选人称号记在选人完成时的 `captain_id` 名下（话事人 track）；比赛阶段成员集合与到阵只读 `period_roster`（role=captain 行与 `period_captains` 一一对应）+ `roster_changes`——原话事人缺席/被替补换下时不在 `members(team, m)`，不拿到阵/场次类称号。

| 称号 | 事件来源 | 对象 | 次数/键 |
|---|---|---|---|
| 到阵 +1 | 本期有 ≥1 场 `done`/`forfeit` 对局，且本人属于某场参赛队的 `members(team, m)`（`void` 不计、`no_show` 不改集合） | 队员 | 每期 1 次 `p{n}:daozhen:{player}` |
| 破阵 +3 | 每场 `done`/`forfeit` 的胜方队伍 `members(team, m)` | 队员 | 每场 `p{n}:pozhen:{player}:{match}` |
| 夺冠 +5 | 决赛胜方队伍 `members(team, final)` | 队员 | 每期 `p{n}:duoguan:{player}` |
| 击掌 +5 / 拥泣 −5 | 每场：`bond` 两人同属一队且均在 `members(team, m)`；该队胜 → 双方击掌；负 → 双方拥泣 | 双方 | 每场 `p{n}:jizhang\|yongqi:{player}:{match}` |
| 手刃 +7 / 伏诛 −7 | 每场：`grudge` 两人分属对阵两队且均在 `members(各自队, m)`；胜方队员手刃、负方队员伏诛 | 双方各一 | 每场 `p{n}:shouren\|fuzhu:{player}:{match}:{counterpart}` |
| 懦夫 −3 | 选人：话事人 c 选中自己的 `grudge` 对象 p，**且该手池里还有别的可选（不是池里只剩最后一张）**；**选人完成时（`start_turn(k>16)`）即时写 `points_ledger`**（不等 settle，幂等 event_key） | c | 每次 `p{n}:nuofu:{c}:{pick_no}` |
| 拖家带口 +1 | 选人：话事人 c 选中自己的 `bond` 对象 p；选人完成时即时写流水 | c | 每次 `p{n}:tuojiadaikou:{c}:{pick_no}` |
| 都给我个面子 −3 | 选人：同一话事人 c 本期选中的宝可梦中有两名成 `grudge` 对（不要求相邻）；选人完成时即时写流水 | c | 每对 `p{n}:mianzi:{c}:{pick_no}`（pick_no=后选中的那一手） |
| 包办婚姻 +3 | 同上但为 `bond` 对；选人完成时即时写流水 | c | 每对 `p{n}:baobanhunyin:{c}:{pick_no}` |
| 没赢过？ 0 | 选人：话事人 c 本期 4 位 `picked` 宝可梦 SP 之和 > 四队平均 + 5 SP（等价 `4×本队和 > 四队总和 + 20`）；**选人完成时（`start_turn(17)`）即时写 `points_ledger`（points=0）** | c | 每期 `p{n}:meiyingguo:{c}` |
| 世纪特么大和解 0 | 选人：本期最后一手（`pick_no` 最大的一手，池里只剩 1 张）选中的 p 满足 `grudge(c, p)`（含超时 `auto_assign`）→ 该手不写懦夫，改写本称号；**选人完成时（`start_turn(17)`）即时写 `points_ledger`（points=0）** | c | 每期 `p{n}:dajiehe:{c}` |
| 临阵脱逃 −7 | 运营登记：在任话事人弃权/赛季中途退出（`withdraw`）、候补拒绝递补（`decline`），或选人开始后话事人放鸽子（`no-show`）；**登记时立即写 `points_ledger`**（`period_id=NULL`、`scope='both'`；`board` 按登记时身份：在任话事人放鸽子 → `'captain'`；弃权/退出/拒递补（已回宝可梦身份）→ `'pokemon'`） | 本人 | 一次性 `s{season}:linzhentaotao:{player}`（每季每人至多 1 次） |
| 分有什么用？ +7 | 每场 `done`/`forfeit`：胜方 `members(team, m)` 的宝可梦；**`team_sp(胜方) ≤ team_sp(负方) − 10`**（`team_sp` 取选人完成时快照，替补/缺人不改，见需求 §14#8） | 胜方该场实际参赛的宝可梦 | 每场 `p{n}:fenyoushenme:{player}:{match}` |
| 旗鼓相当的对手 +1 | 每场 `done`/`forfeit`：胜方 `members(team, m)` 的宝可梦；**`abs(team_sp(a) − team_sp(b)) ≤ 5`**（同上口径） | 胜方该场实际参赛的宝可梦 | 每场 `p{n}:qiguxiangdang:{player}:{match}` |
| 一马当先 +3 / 马失前蹄 −3 | 头马（按 `pick_no` 取第一个 **∈ 该场 `members(team, m)`** 的 `picked` 宝可梦；头马被少打或被替补换下（不在 `members(team, m)`）时顺延到下一个，全无则不计）所在队每场：胜/负；本期 16 手全超时未选时不触发 | 头马 | 每场 `p{n}:yimadangxian\|mashiqianti:{player}:{match}` |
| 黑马 +3 / 下次一定 −3 | 自动马（按 `pick_no` 取最后一个 **∈ 该场 `members(team, m)`** 的 `picked` 宝可梦；被少打或被替补换下（不在 `members(team, m)`）时向前顺延，全无则不计）所在队每场：胜/负 | 自动马 | 每场 `p{n}:heima\|xiaciyiding:{player}:{match}` |
| 老六 +5 / 错付 −5 | 混填（首轮名单锁定定对）且**双方本赛季都出场过**（在该期 `settle` 时写） | 填宿敌方 / 填战友方 | 一次性 `once:{season}:laoliu\|cuofu:{player}:{counterpart}` |

- 「成对」判定：同一话事人本期 `draft_picks` 中，任取两名宝可梦（不含话事人本人）若关系成立（`grudge`→都给我个面子 / `bond`→包办婚姻）→ 在两人中后选中的那一手记一次；不要求 `pick_no` 相邻；3 人两两成对各记一次。
- 归属（track）：`board = 'captain'` 若 `player_id ∈ season_captains`，否则 `'pokemon'`（即记入哪条 track）；`scope` 过滤（`captain` 专属称号只给话事人，`pokemon` 专属只给宝可梦，`both` 都能拿）。**「临阵脱逃」`scope='both'`，`board` 按登记时身份**：在任话事人放鸽子 → `'captain'`；弃权/退出/拒递补（已回宝可梦身份）→ `'pokemon'`（其在任期间的话事人 track 流水保留）。**总榜行总分 = 话事人 track 小计 + 宝可梦 track 小计**（`board` 仅用于分 track 展示，所有流水都计入总分）。
- 选人称号（懦夫/都给我个面子/拖家带口/包办婚姻/没赢过？/世纪特么大和解）在 `start_turn(17)`（选人完成）时即写入 `points_ledger`（`event_key` 幂等），不等 settle——即使该期 `ended_early` 未结算也已入账；`settle` 重放同样用 `ON CONFLICT DO NOTHING`。
- 结算流程（单事务，锁 `periods` 行）：`advance` 至 `done` → 前置校验（3 场均已 `done/forfeit`）→ 生成全部事件 → `INSERT points_ledger ... ON CONFLICT (event_key) DO NOTHING` → 写 `encounters`（每对恩怨每场，且该场两人**分属对阵两队**并均在 `members(各自队, m)`；同队不写）→ 写 `settlements(period)` + `snapshot`（事件列表 JSON）→ `periods.status='settled'`。重复调用：`status='settled'` 直接返回快照（幂等）；结算后改结果/改名单一律 409 `already_settled`。
- 排行榜（总榜）：`SELECT ... FROM points_ledger WHERE season_id=? [AND (period_id=? OR period_id IS NULL)]`（按某期筛选时固定并入 `period_id IS NULL` 的一次性混填流水，保证「按期筛选不丢」；全季视图取全部），**在 Python 里按 `player_id` 聚合**（`json_agg` 为 PG 专有，SQLite 不支持）；`board` 非空取 `board`，`board IS NULL`（once_mixed）按 `player_id ∈ season_captains` 归 `captain/pokemon`（只用于 track 小计）；**总榜行 = 该 `player_id` 全部流水之和**（= 话事人 track + 宝可梦 track）。入榜：`draft_picks` 的 `player_id`（全表即最终选人） ∪ `roster_changes(kind='substitute' 的 in_player_id)` ∪ `season_captains`（含顶班/递补/已退出）∪ 被记「临阵脱逃」且 `board='pokemon'` 者（即使从未上场；未被选走的报名者即使留在 `period_roster` 也不入榜）；同分同名次、按昵称稳定排序。
- `team_of(player, period, m=None)`：若 player 是 `roster_changes` 中 `kind IN ('less_one','substitute')` 的 out_player 且（`m` 为空或 `m.played_at` 晚于/等于登记时间）→ 返回 None（不参与该场及之后场次的称号与配对；登记前已打完的场次仍返回原队）；先查 `roster_changes(kind='substitute', in_player_id=player)` → team_id；再查 `period_teams.captain_id`；再查 `draft_picks(player_id=player)` 的 team_id。
- 恩怨板：`season_relations(kind='grudge')` + `encounters` 聚合（交手次数、最近期次、胜者）；「已 N 期」= 当前已结算期数 − 已交手期数（未交手时）。

### 5.6 投票计票与并列裁决
```
counts = GROUP BY candidate_id（仅统计已报名、未在 season_exclusions、未退出 且 `willing_captain=1` 者；有效候选数 = 同口径）
ordered = sort by (-votes, player_id)
if len(ordered) < 4: 409 state_conflict（报名人数不足 4，无法选出 4 位话事人；运营处理）
top = ordered[:4]
boundary = votes[ordered[3]]；strictly_above = [c for c in ordered if votes[c] > boundary]
slots = 4 - len(strictly_above)
if len(ordered) > 4 and votes[ordered[4]] == boundary:      # 边界并列（含 0 票并列、多席并列）
    tied = 所有票数 == boundary 的候选
    # 不加投轮：同一事务自动裁决，按 (恩怨数↓, 羁绊数↓, 抽签) 排序取前 slots
    grudge[c] = season_relations 中 kind='grudge' 且涉及 c 的行数（互填宿敌 + 混填）
    bond[c]   = season_relations 中 kind='bond'  且涉及 c 的行数
    rank = sort tied by (-grudge[c], -bond[c], rng_lot())
    取 rank[:slots]；elected_via：按实际决胜字段记 'grudge' / 'bond' / 'lot'（三项全并列 = 抽签）
else:                                                       # 无边界并列 → 直接当选
    写 season_captains（elected_via='main'）
写 season_captains（4 人），按 MMR 升序 + 同分抽签定 seed_no；赛季置 captains_set
```

- **边界并列裁决**（2026-12-20 定，取消加投轮）：并列者按「① 本人**成立的恩怨对数**多者优先 → ② 还并列看**成立的羁绊对数** → ③ 仍并列 `app/rng.py` 抽签」排序，取满剩余席位。计数只看 `season_relations`（`origin` 不分；单向未成立的、已排除/退出的候选不计）。结果一次性写入 `captain_vote_rounds.result`（并列者、各自 恩怨数/羁绊数、抽签值、最终取谁），可复核；重复关闭返回原结果。
- 投票写入事务：**先锁 `captain_vote_rounds` 对应行**（PG `FOR UPDATE` / SQLite `BEGIN IMMEDIATE`）并复核 `status='open'`，再锁 `players` 行；`PUT /api/vote` 为整张覆盖：先把本人旧票写入 `captain_vote_events`（append-only：season_id、round_no=1、voter_id、action='set'/'clear'、candidate_ids JSON、created_at），再 `DELETE` 本人全部票后 `INSERT` 新票（同一事务）；校验候选均在有效候选集（报名者且未退出/未匿名化 − `season_exclusions`）、互异、数量 ≤4，投给无效候选 400。`vote/close` 同样先锁行并复检 `status='open'` 再统计落库——与投票互斥，关投票后到达的票一律 409。

### 5.6.1 候补话事人与递补（FR-3.10）
- 投票关闭时把**完整名次**写入 `captain_vote_rounds.result.ranking`：按 `票数 → 边界并列裁决` 从高到低 `[{player_id, votes, grudge, bond, lot, elected_via}]`；前 4 名（`elected_via ∈ main/grudge/bond/lot`）写 `season_captains`（`status='active'`）；**第 5、6 名为候补话事人**（从 `ranking` 派生，有几位算几位；不写 `season_captains` 行；**平时是普通报名者**：照常可上车/被选为宝可梦）。
- **顶班（临时；候补也能点 `depart`）**：候补话事人与正式一样可点 `depart`，撤回和跳车按当前席位处理（见 §5.2 发车 / 跳车）；正式未坐满 4 席时，present=1 的候补按 `ranking` 顺位（第 5 → 第 6）补入**在任 4 席**（一期可顶 1–2 位）；4 位正式都 present → 候补不占席。**正式话事人在后 `depart`** → 重算在任 4 席（正式优先）→ 挤掉顺位最低的顶班候补（先第 6、再第 5；记 `evict` 事件并重写 `period_captains`，恢复宝可梦身份）。落库：**`period_captains` 是当期在任 4 席唯一权威快照**（每次重算重写 `period_captains(period_id, player_id, seed_no, source, replaced_player_id)`，`seed_no` 按在任 4 席 MMR 升序 + 同分抽签、当期生效，不改 `season_captains.seed_no`）；`period_acting_captains` 只追加 `fill`/`evict` 审计事件，不作为权限/结算依据；`drafting` 后 `period_captains` 只读。**当期在任 4 席** = `present=1` 的本期正式 + present=1 的候补按顺位补足 4。**权益让渡**：在任 4 席的话事人当期为话事人——当期权限（4/4 按钮、选人页点卡）与当期话事人侧积分/称号/荣誉全记在任 4 席；**不在任 4 席的正式话事人当期 0 分**（`team_of`/结算成员按当期在任 4 席）。**车位冻结**：候补占席时若在当期 16 宝可梦名单中 → 保留其上车位置、暂不占 16 名额（`boardings` 行冻结保留，后面前移补满 16）；被挤出 → 恢复原车位、临时补上者退回原排队位置；顶班到开始选人没被挤 → 冻结作废、临时补上者留下；顶班前不在 16 人里的，被挤出后回原排队位置。**按状态走**：`boarding` → 重算在任 4 席后等待 4/4 `start_draft` 最终确认（仍不满 4 → 等补，或 2/4 `clear` 回 `idle`）；无候补 → 在任不足 4 → 2/4 `clear` 回 `idle`。顶班者当期的话事人侧分记**话事人 track**；**不记临阵脱逃**。
- **`withdraw`（在任话事人弃权/退出）**：事务内 ① `season_captains.status='withdrawn'`、`withdrawn_at=NOW()`；② 写「临阵脱逃」−7（`points_ledger`, `event_key=s{season}:linzhentaotao:{player}`, `board='pokemon'`, `period_id=NULL`，`ON CONFLICT DO NOTHING`）；③ 取 `ranking` 候补话事人（第 5、6 名）中下一个未拒绝、未上任的 → 新增 `season_captains` 行（`elected_via='substitute'`, `status='active'`）；④ 4 位 active 话事人按 MMR 升序 + 同分抽签重排 `seed_no` 1..4（唯一索引 `WHERE status='active'`，先清后写或临时值避免冲突）；⑤ 当前期 `status='idle'` → 新种子当期生效；当前期已开始（`boarding` 及之后）→ 当期顺序不变（选人阶段走超时让位；缺人走 FR-7.5），种子下一期起生效；⑥ 无候补话事人可递补 → 赛季 `ended_early`（冻结当前期与 `draft_state`）。
- **`decline`（候补话事人拒绝递补）**：写 `captain_declines` + 「临阵脱逃」−7（同 event_key，`board='pokemon'`：候补是宝可梦身份）→ 顺延下一位候补做 `substitute`；无候补 → `ended_early`。
- 递补者：接任当期起的话事人侧分记话事人 track；此前当宝可梦的宝可梦 track 分照留（总分 = 两 track 相加）；递补不重开当期已完成的选人。
- 幂等：同一 `player_id` 已有临阵脱逃流水则不再写；重复 `withdraw`/`decline` 返回当前状态（或 409 state_conflict，按实现固定其一）。

### 5.7 荣誉与传播（单局战报 / 暂定总榜 / 荣誉，FR-13，详见 `docs/honors.md`）

- **不新增表**：荣誉、单局战报、名次变化都从 `points_ledger` / `period_matches` / `draft_picks` / `roster_changes` 现算（读时派生）。
- **暂定榜** = 正式流水（最近一次已确认期）+ 本期尚未入账的对局事件：复用正式计分函数（同一套 22 称号规则），按「半决赛 A → 半决赛 B → 决赛」固定顺序累计；每局前后各取一次累计榜求差；`到阵` 在个人本期首场有效出场时触发，`夺冠` 在决赛产生胜者后触发；替补按各场 `members(team, m)` 计分；待赛/`void` 场次跳过。**只读，不写 `points_ledger`。**
- 结果/名单更正或重赛后：重算受影响场次及后续排名、撤下失效战报；正式确认走 FR-7.3（整期校验 + 幂等写入），切到正式榜时撤掉暂定增量，以同一版本发布荣誉与海报。
- 荣誉：流动荣誉（话事之王 / 最强宝可梦 / 卫冕冠军 / 当期 MVP / 复仇者）与赛季名人堂按 `honors.md` 口径；并列共享名次、后续跳位（1、1、3）；空榜空缺；允许负分登顶；次数类至少发生一次才颁发；第一期开始为空；提前结束则名人堂展示已确认各期并标注提前结束、赛季大奖空缺。
- 图片：前端用页面同一份数据渲染（微信内长按保存竖图；长名单分页并标赛季/期次/页码/生成时间/暂定或正式状态；生成失败可重试）；图片与页面统一应用删除/匿名化结果。

## 6. 安全与公平
| 项 | 方案 |
|---|---|
| 玩家会话 | 沿用 `player_session`（43 字符 token，sha256 存 `player_sessions`，HttpOnly + SameSite=Lax + Vercel 上 Secure）；**滑动续期**：仅当剩余 TTL < 3 天才把 `expires_at` 延至 now+7d 并重发 cookie——**普通轮询 GET 绝不写库**（未触发续期的 GET 保持只读快路径）；写接口顺带续期（同样只在 TTL < 3 天时写）；不另设「上次续期」列；另建 `POST /api/login`（`{nickname, password}`：密码报名时设置，库中存 scrypt 哈希，邀请码不作登录凭证）签发；有效期 = 最后续期 +7d（连续每 ≥ 3 天登录一次即可覆盖整个赛季）；间隔超过约 3 天未访问可能过期，用昵称 + 密码 `POST /api/login` 重新登录 |
| 运营会话 | `POST /api/ops/login` 比对 `OPS_PASSWORD`（`hmac.compare_digest`；`OPS_PASSWORD` 长度 <16 启动即报错），签发独立 `ops_session` cookie（`Path=/api/ops`，`ops_sessions` 表存哈希，12h 过期）；**先比对口令再计限速**：口令正确（`hmac.compare_digest`）即放行并清空该 IP 失败行，不受任何失败阈值影响；**仅口令错误**时计数，同 IP 15 分钟 5 次失败 → 429（防暴力猜解，且不影响合法运营登录）｜全局失败仅写审计告警不阻断；旧行定期清理、换口令后「全部登出」；`logout` 删除对应 `ops_sessions` 行；换口令后用运营台「全部登出」清空 `ops_sessions`（写审计） |
| 报名/玩家列变更 | `players` 新增 `anonymized_at TIMESTAMPTZ`（匿名化标记；不新增 `status` 枚举值，避免撞旧 CHECK）；新库 `CREATE TABLE players` 含该列，旧库迁移 `ALTER TABLE players ADD COLUMN anonymized_at`；匿名化用户按 `status='withdrawn'` 处理，不参与投票/上车 |
| 写接口全局守卫 | 所有写接口（signup/me/vote/period 五动作/board/leave/pick/roster-change/no-show/result/settle/seed-titles/exclude/delete）入口统一调用 `guard_writable(season)`：赛季 `ended_early`/`finished` → 409 `state_conflict`；目标期 `settled` → 409 `already_settled`；**例外：`settle` 对已 `settled` 的期返回 200 + 快照（幂等）；`/api/ops/players/{id}/delete` 的 `mode=anonymize`（活动结束 30 天内仍可匿名化）、`/api/ops/logout-all`、`/api/ops/season/*`、登录/登出、`/api/me` 只读**；`ended_early`（含候补用尽）时同事务冻结当前期与 `draft_state`。测试逐个接口断言 |
| 事务与锁 | SQLite：沿用基线写法——只在**写事务**路径 `exec_driver_sql("BEGIN IMMEDIATE")`（不设 `isolation_level=None` + begin 事件，否则只读 SELECT 也会发 `BEGIN IMMEDIATE` 变全局写锁；删除旧 signup 里内嵌的 `BEGIN IMMEDIATE`/`LOCK TABLE`）；PG：显式 `BEGIN` + `SELECT ... FOR UPDATE`（`periods` / `draft_state` / `captain_vote_rounds` / `players` 行）。`advance()` 写路径只在 `now > turn_void_at_ms` 时进入 |
| 报名/冒名 | 沿用 env `INVITE_CODE`（运营可轮换）；`scoreboard` 在 `signup` 阶段不暴露 MMR；运营可 `POST /api/ops/players/{id}/delete` 删除冒名/错误报名（级联关系与选票）；共享邀请码无法防刷，靠首轮名单锁定后的公示名单 + 运营删除兜底（写入风险表） |
| 候选资格 | 候选人 = 报名者中 `willing_captain=1` 者（报名表勾「愿意当话事人」，默认不勾）；`POST /api/ops/season/candidates/{id}/exclude` 可将候选人移出选票（退选/拒绝当选），仅投票开始前 |
| 投票唯一与上限 | `UNIQUE(season_id, round_no, voter_id, candidate_id)`；事务内锁 voter 行后统计本人票数（≤4）；仅报名者可投；单轮（round_no=1） |
| 选人鉴权 | 服务端校验：`status=='running'`、`pick_no`/`version` 匹配、`actor` == 当前手话事人；**actor != player_id**（不可自选）；非当前话事人 403；**不设代管**——话事人缺席时无人可点，到点按超时让位（FR-5.6）推进 |
| 倒计时/超时 | 全部用服务端 `clock.now_ms()`；客户端时间只用于展示；请求以服务器收到时刻判定；`void_at` 确定性推进防「不刷新就不超时」 |
| 重放/并发 | `draft_picks(period_id, pick_no)` 唯一 + 行锁 + `version` 乐观校验；`period_actions` 唯一约束防重复点击；`points_ledger.event_key` 唯一防重复结算；`encounters` 唯一；写操作全部幂等 |
| 抽签公平 | 用 `secrets`；结果（种子/并列/配对）写入对应表与审计，可复核 |
| 隐私 | 序列化白名单：`steam_friend_code` 仅 `/api/me`（本人）与 `/api/ops/*`；`/api/me` 返回本人填写的 `allies`/`rivals` 好友代码列表（属于本人私密数据）；公开接口只输出昵称/MMR/SP/位置/介绍/当选/分队/成绩/成立关系；单向关系与关系目标好友代码永不出现 |
| 限速 | 落库 `rate_limit_events(id, bucket TEXT, key_hash TEXT, at TIMESTAMPTZ)` + `INDEX(bucket, key_hash, at)`（Vercel 无共享内存；每次写入顺带清理 `at < now - 1 day`）；**仅对写接口限速（GET 轮询一律豁免）**；按可信来源 IP（平台 `x-forwarded-for` 最后一个由边缘追加的值，或 `x-real-ip`；**不取首项**）计数，阈值按 30–50 人共享出口留余量：`/api/invite` 30 次/分、`/api/signup` 30 次/时且**只计失败**、**已登录的写接口按 `player_id` 计数**（不按 IP，避免共享出口误伤）：`/api/draft/pick` 5 次/2 秒、`/api/period/*` 写动作 5 次/2 秒、`PUT /api/vote` 5 次/2 秒、`PUT /api/me` 10 次/分；未登录接口按 IP：`/api/login` 60 次/分；IP 仅留高上限兜底 300 次/10 秒；超限 429（各 bucket 独立计数，测试覆盖 429）；运营登录失败另计 `ops_login_attempts` |
| 分数异议截图 | 仅 `score_public` 期内、仅报名者；每人每日 ≤3 条、同一目标同日只受理第一条、不能异议自己；multipart 限 2MB，按魔数校验 jpg/png（非图片 400）；截图存 DB BLOB、不公开 URL，仅提交者与 `/api/ops/*` 可见，公示期结束后 7 天删除；模型输出按 JSON schema 校验（只取 nickname/mmr/confidence）；置信度阈值 `vision.confidence_threshold`（默认 0.8），低于阈值或昵称不匹配 → `pending_manual`；模型不可用 → 转人工（不阻断异议） |
| 公示期举报 | 同分数异议的限速与校验（`score_public` 期内、仅报名者、每日 ≤3 条、同一目标同日只受理第一条、不能举报自己）；**不走视觉模型**，全部人工；举报人/内容不公开（仅举报人、被举报者本人、运营可见）；截图 7 天后删除；`extend-score-lock` 仅运营、写审计 |
| 输入校验 | 昵称 1–32 字唯一；MMR 整数范围；Steam 好友代码 5–20 位纯数字且在有效报名者中唯一（报名 / `/api/me` 修改，修改时排除本人）；位置 ⊆ {1..5}；关系列表 ≤2/类、每项为 5–20 位 Steam 好友代码、不重复、不自指（与本人当前/新代码比较）、不跨类（按代码判断）；介绍 ≤120 字；所有文本按现有 `clean()` 压缩空白 |
| XSS/CSRF | 沿用 `textContent` 渲染；无 CORS 放开；SameSite=Lax + 同源 JSON/form POST；所有写接口校验 `Origin`（存在时必须同源）或 `Sec-Fetch-Site: same-origin`；响应加 `X-Frame-Options: DENY`、`X-Content-Type-Options: nosniff`；`vercel.json` 的 `headers` 覆盖 `/(.*)`：`Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'`（把 `index.html` 的内联脚本抽成同源 `.js` 文件；`icons.js` 的内联 `style=` 保留 `style-src 'unsafe-inline'`，脚本不放行 `unsafe-inline`） |
| 审计 | `audit_logs` 记录运营写操作、关系修改、替补、抽签；`period_actions`/`draft_picks`/`captain_votes`/`points_ledger` 本身即流水；`payload` 脱敏——不写 `steam_friend_code`、不写明文口令/token；关系修改审计只记数量（`allies_count`/`rivals_count`），不写关系 Steam 好友代码明文 |

## 7. 分期实施计划
完整开发计划见 **`docs/implementation-plan.md`**（P0–P5 里程碑、任务依赖、文件边界、验收 FR/TC、DoD 与 multi-agent 并行分工）。

| 阶段 | 目标 | 里程碑 DoD |
|---|---|---|
| P0 | 骨架、跨库 schema、共享领域契约、测试夹具 | 新库/升级库可启动，22 条 title seed 可读，健康检查与 CI 通过 |
| P1 | 报名、公示、关系解析、投票与候补排名 | 能完成报名、公示与分数锁定、投票、边界裁决，生成完整 1..N 排名 |
| P2 | 每期名单、候补顶班、开始选人冻结、正式选人状态机 | 4/4 发车、16 人上车、顶班冻结/恢复、16 手选人和超时让位 |
| P3 | 配对、比赛录入、缺人/替补/少打、判负 | 三套配对、录入半决赛/决赛、forfeit/void 和成员集合回放 |
| P4 | 22 称号、流水、总榜、恩怨板、暂定战报 | 结算幂等，称号按冻结数据和场次成员集合计算，总榜和按期筛选正确 |
| P5 | 荣誉、运营台、前端整合、部署验收 + 用户测试 | 运营可从初始化到结算完成一季，移动端走查、隐私检查、部署通过 |

> 旧的「P0 一次性打包 / P1 打磨 / P2 扩展」粗分法已由 `docs/implementation-plan.md` 取代。

### P9.1 参与模型修订（2026-12-30）

- **目标**：把报名身份、本期上车和开始选人后的名单冻结拆开，统一玩家动作词为「上车 / 下车 / 跳车」，移除没有独立业务效果的关车门动作。
- **规则来源**：`docs/proposal.md` 2026-12-30 参与模型修订、`docs/requirements.md` FR-1.5、FR-4.3–4.8、FR-7.5–7.6。
- **后端任务**。赛季持续报名。`boarding` 按本人席位处理下车或跳车，`boarding_events` 记录主动跳车，自动补位。所有名单变更路径维护 `draft_epoch`。`start_draft` 同版 4/4 时原子冻结并启动首手。SQLite/PG 升级按实现契约 §2.1 第 5 条处理存量期次，旧期次关门、开门接口退役。
- **协商边界**：`drafting` 后任何缺人不由系统自动换入，四位话事人商定补位、少打或弃权，运营只录入决定和审计；`roster_changes` 仍负责比赛成员回放。
- **前端任务**。报名页说明“报名后，想打哪一期就上哪一期的车”。按实时席位提供唯一退出动作。展示 4+16 和另外排队的玩家，确认进度与名单版本同步。选人后隐藏上下车、跳车、清车入口。
- **验收**：覆盖 TC-08–11、TC-26、TC-44–47，含满员等待、旧面板作废、纯排队变化保留确认，以及最终确认前宝可梦跳车自动补位、无队列时新报名者上车、话事人跳车自动重算、报名不参加本期、开始选人瞬间冻结、drafting 后跳车被拒、四位话事人协商登记替补/少打。
- **回滚点**：在 `start_draft` 前保留 `boardings` 与 `boarding_events`，不修改已结算期次；若自动补位或席位重算异常，清车回 `idle` 后重来。
- **首轮有效集合与重锁恢复（2026-12-31）**：首轮有效集合 = 首轮名单快照 ∩ 当前有效身份，统一用于 `/api/home` 候选数/候选标记、`/api/ops/state` 门槛与候选标记、删除保护、投票资格与计票；赛季总报名（含锁定后新报名）单独展示，锁定后新报名不参加本轮话事人投票、不列候选，但仍可正常参赛和上车。投票开启前因人数不足无法开票时，复用 `POST /api/ops/season/lock-initial-roster` 重新锁定首轮名单并重新公示 24 小时，保留报名、原始关系、历史审核与审计；运营台需二次确认；旧 `reopen-registration` 仍退役，投票开启后不可重锁。举报成立的冒名移除可突破门槛，随后按上述路径恢复或终止赛季。玩家文案不使用“快照”术语。

## 8. 测试计划
- **单元测试（`tests/test_scoring.py`）**：SP half-up（4850→49、4849→48、5000→50、0）；蛇形顺序与种子；超时让位（`skip_on_timeout`：与后面最近不同话事人 swap；后面没有别人的手 → 剩余手连续自动归（如 1 号从第 1 手连续超时 → 第 13 手起剩 4 手全归他）；每人仍 4 手）；`成对` 判定（同一话事人同一期选中一对宿敌/羁绊即触发，不论是否相邻；3 人两两成对各计一次；超时未选不计）；混填/单向/羁绊解析；BT 期望（同半决赛=1、不同半区=概率积、同队=0、完全并列、精确分数）；22 称号逐条事件映射与归属（含临阵脱逃：弃权/退出/拒递补 → −7、event_key 幂等）（含没赢过？：4 位宝可梦 SP 之和 vs 四队平均 + 5；恰好等于平均 + 5 不触发；0 分也入流水；世纪特么大和解：末手仅剩 1 张为自己的宿敌 → 0 分、不记懦夫；有其他可选时选宿敌仍记懦夫）；投票边界并列裁决（成立恩怨对数→成立羁绊对数→抽签；0 票并列同样适用）；候补话事人与递补（ranking 第 5、6 名为候补话事人，平时可当宝可梦；候补也可点 `depart`：正式没满 4 席时按顺位补进在任 4 席（4 席满 = 发车）、4 位正式都已发车则不占席；正式后来 `depart` → 挤掉顺位最低的顶班候补、原正式回席；顶班者当期为话事人、权益让渡、不在任的正式 0 分；候补车位冻结/被挤出恢复原车位；当期在任 4 席按 MMR 重排当期 seed；withdraw → 下一候补 `substitute` 且 seed 重排；decline 顺延；候补用尽 → `ended_early`；临阵脱逃 −7 且 event_key 幂等；`boarding` 中跳车/补位 → 直接重算在任 4 席和车上 16 人；`start_draft` 才生成冻结快照；`undepart` 不允许在任者绕过跳车）。
- **选人状态机（`tests/test_draft.py`，注入 `app.clock`、`app.rng`）**：正常 16 手；60s 内点卡；宽限内（`void_at − 1ms`）仍可点；超时让位（4 号第 4 手超时 → 第 4 手改 3 号、4 号挪到第 6 手；1 号连超到第 13 手 → 剩 4 手连续自动归；连环让位；每人仍 4 手、16 人全选走）；重复/并发点卡只生效一次；非当前话事人 403；版本过期 409 `stale_version`；`GET /api/draft` 未到 `void_at` 时只读不写库（断言 `draft_state.updated_at` 不变）；`ended_early` 后所有写接口 409。
- **集成测试（`tests/test_season.py` / `test_ops.py`，使用 FastAPI `TestClient` + 临时 SQLite + 可选 `TEST_POSTGRES_URL` 随机 schema）**：报名校验/修改/锁定；登录（正确/错密码/限速/改密后旧密码失效）；公示更正/惰性锁定；分数异议（mock 视觉模型：一致→驳回、不符→pending_confirm、运营确认后才改 MMR、低置信/昵称不符→转人工、被异议者申诉→appealed、非公示期 409、超限 429、非法图片 400；公示期举报：非公示期 409、举报自己 400、同目标同日只受理第一条、被举报者说明一次（再提 409）、运营 uphold→correct_mmr 改 MMR / anonymize、dismiss→驳回、extend-score-lock 顺延）；首期开赛门槛（lock-initial-roster：有效候选 <4 或 有效报名者 < 20 → 409 附差额；补齐可关；vote/open 前置同式；重新锁定首轮名单后公示重来）；投票全流程（<4 人 409、只有勾了「愿意当话事人」者进候选池、未勾者不会被选、有效候选 <4 → 409、边界并列按 恩怨数/羁绊数/抽签 裁决且结果可复核、0 票并列同样适用、候选 exclude）；候补话事人（ranking 5/6 名、平时可当宝可梦；候补 `depart` 补位 → 满 4 发车；正式后到 → 挤掉顺位最低候补；候补车位冻结/恢复；跳车 `jump` → 重算在任 4 席、改当期种子；withdraw 后 `elected_via='substitute'`、当期已开始不重排、decline 顺延、候补用尽 `ended_early`）；发车/上车/下车/跳车/排队/清车/开始选人（4/4、2/4，epoch 递增；开始选人同时完成最终确认与冻结）；配对公示与决赛自动回填；比赛结果录入；结算幂等与前置校验（pending 409；重复 settle 200 返回快照；已 settled 后改结果/改名单 409）；once_mixed 归 track（读取时按是否话事人）；候补顶班（`boarding` 直接重算在任 4 席；`start_draft` 时生成最终快照）；缺多人（缺 2 补 2；补不满少打须对手同意；谈不拢 `forfeit` 弃权）；选人开始后话事人缺席 → 超时让位（无代管接口）；选人开始后话事人放鸽子 → 临阵脱逃 −7 + 请这场受影响的其他人奶茶（运营登记）；排行榜/恩怨板接口不泄露私密字段与单向关系；运营鉴权（未登录 401/403）；荣誉与传播（FR-13）：仅录入半决赛 A 可出暂定战报且正式流水无新增、连赢两局增量 +4/+8（合计 +12，重复确认仍 +12）、并列共享与跳位、匿名化后图片数据无好友代码/单向关系、伯乐跨期去重。
- **并发测试**：沿用 `ThreadPoolExecutor` 模式——同时 4 人发车、同时点第 4 个开始选人、两人同时点同一手、同一选民并发改票、重复确认结算。
- **前端**：`npm test --prefix frontend` 覆盖纯函数（倒计时展示计算等）；浏览器手工清单：微信内置浏览器（iOS/Android）走查 TC-25 全流程、后台切回、弱网重试、深色模式。
- **用户测试（必做，每 phase 结束前）**：派 subagent 模拟**不同类型用户**（新报名者、正式话事人、候补话事人、宝可梦、运营、被异议者/举报者、跳车/放鸽子/迟到/掉线者、手机微信用户等），给每个 subagent 一个明确目标（如「我想报名并改一次分数」「我今晚要跳车」「我是话事人想挤掉候补」），让它在页面上**实际交互**（读页面/点按钮/看提示/处理报错），输出：目标、操作步骤、结果、卡点/误解、恢复路径、体验评价、改进建议。发现的体验/可用性问题回填并作为该 phase DoD 的一部分；报告格式与流程见 `docs/implementation-plan.md` §12.3。
- **旧代码**：v0.2 原型已删除；新站按本方案从零新建。
- **需求 TC 覆盖**：TC-01..07 报名/公示/投票 → `test_season.py`；TC-08..11 本期名单动作 → `test_ops.py`；TC-12..18 选人 → `test_draft.py` + `test_scoring.py`；TC-19..25 配对/结算/榜单/移动端 → `test_scoring.py` + `test_season.py` + 手工清单；TC-26..36 并发/替补/结算封口/公示锁/运营不代点/旧字段 → `test_ops.py` + `test_season.py` + `test_flows.py`。
- **命令**：`python -m pytest -q`（后端统一用 pytest）；`TEST_POSTGRES_URL=... python -m pytest -q`（PG 行锁路径）；`npm test --prefix frontend`；`python scripts/check_public_config.py`。

## 9. 部署与数据迁移
- **schema（从零建库）**：`db/schema.sql`（SQLite）与 `db/schema.postgres.sql`（Neon PG）从零建全部新表 + seed（`title_defs` 22 条），`init_db()` 一次建好；不创建、不保留旧原型表，不做旧数据迁移。测试：SQLite 新库与 PG 新库各跑一遍 `init_db()` + 冒烟查询（SQLite 需 `PRAGMA foreign_keys=ON`；外键建表顺序见 §2.2）。`db/migrations/2026-12-s1.sql` 仅作后续升档留档。
- **数据**：S1 使用新库重新开放报名（不做旧数据迁移；旧原型数据不导入）。
- **Vercel**：`vercel.json` 增加新路由 rewrites（`/login`、`/vote`、`/me`、`/period`、`/period/:path*`、`/draft`、`/draft/:path*`、`/bracket`、`/standings`、`/grudges`、`/ops`）；`/candidates → /vote` 用 `redirects` 段；`functions.includeFiles` 不变（`config/tournament.yaml` + `frontend/dist/**`）。
- **环境变量**：保留 `DATABASE_URL`、`INVITE_CODE`（可留空）、`OPS_PASSWORD`（≥16 位）和独立的 `VISION_MODEL`、`VISION_BASE_URL`、`VISION_API_KEY`，视觉配置不完整时转人工（分数异议转人工复核）。废弃 `STAGE`、`SHOW_VOTES`（赛季阶段改由数据库驱动）。
- **上线步骤**：Preview 分支 + Neon Preview 分支建表 → 跑全量测试（含 PG）→ 手机微信走查 → Production 建表/迁移 → 运营台初始化 S1（`seasons` 单行 `signup`；`title_defs` 已由迁移写入，可再用 `POST /api/ops/seed-titles` 复核）→ 开报名。
- **数据清除（对齐策划书 §8 隐私与数据）**：活动结束 30 天内运营在运营台对 `players` 逐批 `anonymize`（昵称 `已删除-{id}`、清空 Steam 好友代码/微信昵称/介绍/关系，保留 id 与积分流水；写审计）；玩家要求删除时同接口即时处理；运营手册补该步骤与截止日期。
- **运营手册（简）**：锁定首轮名单（门槛：报名 ≥20 且 愿意当话事人 ≥4，不够就继续报名、群里喊人）→ 公示 24h（可更正）→ 开投票 → 关投票（边界并列按 恩怨数→羁绊数→抽签 自动裁决）→ 开第 1 期 → 在任 4 席 4/4 发车（正式优先 + 候补顺位补）→ 宝可梦上下车 → 4/4 锁定名单并开始选人 → 16 手（超时让位）→ 自动配对公示 → 录半决赛×2/决赛 → 结算确认 → 开下一期（×4）→ `finished`。

## 10. 风险与应对
| 风险 | 应对 |
|---|---|
| Vercel 无后台定时器，倒计时/超时依赖请求推进 | `void_at` 在每手开始时确定性计算，`advance()` 按 `void_at` 顺序补推进；写请求与到点的 GET 才进入写事务；结果与轮询频率无关 |
| 轮询压力（选人页 ~30 人 × 1s） | 选人期间：当前话事人 1s、其他 2s；其余 2–5s；后台标签暂停；GET 只读单行+小表（未到 `void_at` 不开事务）；Neon Pooled；P1 可加 ETag |
| 网络延迟导致卡点选人 | 以服务器收到时刻为准；UI 显示「以服务器时间为准」；到点前 1–2 秒提示；超时后页面明确展示结果 |
| 误点清车、跳车或开始选人 | 二次确认；开选只认同版 4/4，清车仅限 `boarding`，退出按当前席位重新校验 |
| 关系目标未报名/改昵称 | 按对方 Steam 好友代码（Steam ID）匹配，昵称变化不影响；首轮名单锁定前可改并每次重解析；锁定时全表扫描；未匹配仅存档 |
| 结算争议 | 流水 `event_key` + `snapshot` 可回放；P2 冲正；录入结果可改到确认前 |
| 并发/重复提交 | 行锁 + 唯一约束 + 幂等；409 提示刷新 |
| 旧数据/旧代码残留 | 从零新建，无旧代码可残留；旧原型表不创建、数据不迁移 |
| 视觉审核误判（截图不清、昵称对不上、伪造截图） | 置信度阈值 + 昵称匹配双条件；拿不准/冲突一律转人工；自动初审只提议、运营确认后才更正（写审计可回退）；被异议者可申诉 |
| 话事人退出/缺席 | 候补也能点 `depart` 补位（正式优先、候补顺位；正式后来挤掉候补；FR-3.10）；运营登记 `withdraw` → 候补话事人递补；候补用尽 → `ended_early`；期中退出当期走超时让位/缺人流程；无自动缺席判定 |

## 11. 明确不做（开发层面）
- 不做全局可行性校验、折价/调价、位置约束/位置提示、密约/企鹅币、系统代选/超时自动抽人。
- 不做 WebSocket/SSE/常驻后台任务；不做原生 App、微信授权登录、消息推送。
- 不做多角色管理后台（仅单一运营口令 + 审计；组委会多人共用这一个口令，不区分个人）；不做自动判定迟到/掉线/放鸽子；**S1 不做 Steam 昵称赌约**（留待下一季）。
- 不引入 ORM 重写或前端框架；不恢复举荐/自选候选人/竞选喊话；不保留四队试选 demo。
