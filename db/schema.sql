-- 微企鹅杯 · 数据模型 v0.2（旧版原型；S1 新 schema 见 docs/dev-plan.md；旧表如举荐/拍卖/值班/解说预测/争议裁定等已停用）
-- SQLite 3 方言。所有时间字段为 ISO8601 文本（CST）。
-- 设计原则：一切有记录、甩锅有对象、可复盘。

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

-- ============================================================
-- 1. 人员
-- ============================================================
CREATE TABLE IF NOT EXISTS players (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  nickname        TEXT    NOT NULL UNIQUE,          -- 群昵称，人工唯一
  wechat_nick     TEXT,                             -- 微信昵称，用于身份绑定校验
  invite_code     TEXT,                             -- 使用的邀请码（一次性）
  rank_tier       TEXT,                             -- 段位：herald..immortal / 自填
  positions       TEXT,                             -- 位置 CSV：1,2,3,4,5
  want_to_beat    TEXT,                             -- 我最想赢谁（公开展示）
  intro           TEXT,                             -- 一句话自我介绍
  -- 岗位位图，一人可多岗（对应 requirements 六身份）
  is_player       INTEGER NOT NULL DEFAULT 0,
  is_candidate    INTEGER NOT NULL DEFAULT 0,
  is_caster       INTEGER NOT NULL DEFAULT 0,
  is_streamer     INTEGER NOT NULL DEFAULT 0,
  is_referee      INTEGER NOT NULL DEFAULT 0,
  is_spectator    INTEGER NOT NULL DEFAULT 0,
  status          TEXT    NOT NULL DEFAULT 'registered'
                  CHECK (status IN ('registered','active','withdrawn','banned')),
  created_at      TEXT    NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE INDEX IF NOT EXISTS idx_players_status ON players(status);

CREATE TABLE IF NOT EXISTS player_sessions (
  token_hash TEXT PRIMARY KEY,
  player_id INTEGER NOT NULL REFERENCES players(id),
  expires_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS fish_usage (
  player_id INTEGER NOT NULL REFERENCES players(id),
  usage_day TEXT NOT NULL,
  calls INTEGER NOT NULL,
  PRIMARY KEY (player_id, usage_day)
);

-- ============================================================
-- 2. 举荐（他人联名推荐候选人）
-- ============================================================
CREATE TABLE IF NOT EXISTS recommendations (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  recommender_id INTEGER NOT NULL REFERENCES players(id),
  target_id      INTEGER NOT NULL REFERENCES players(id),
  reason         TEXT    NOT NULL,                  -- 必填，节目素材
  created_at     TEXT    NOT NULL DEFAULT (datetime('now','localtime')),
  UNIQUE (recommender_id, target_id)
);

CREATE INDEX IF NOT EXISTS idx_rec_target ON recommendations(target_id);

-- ============================================================
-- 3. 候选人（话事人候选）
-- ============================================================
CREATE TABLE IF NOT EXISTS candidates (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  player_id   INTEGER NOT NULL UNIQUE REFERENCES players(id),
  speech      TEXT    NOT NULL,                     -- 公开喊话，必须含点名或画饼
  vote_count  INTEGER NOT NULL DEFAULT 0,           -- 冗余计数，以 votes 表为准
  is_elected  INTEGER NOT NULL DEFAULT 0,           -- 是否当选话事人
  elected_rank INTEGER,                             -- 票数排名
  created_at  TEXT    NOT NULL DEFAULT (datetime('now','localtime'))
);

-- ============================================================
-- 4. 投票（全群开放，一人一票）
-- ============================================================
CREATE TABLE IF NOT EXISTS votes (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  voter_id     INTEGER NOT NULL UNIQUE REFERENCES players(id),  -- 一人一票
  candidate_id INTEGER NOT NULL REFERENCES candidates(id),
  created_at   TEXT    NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE INDEX IF NOT EXISTS idx_votes_cand ON votes(candidate_id);

-- ============================================================
-- 5. 恩怨图谱（从报名/举荐/点名自动抽取）
-- ============================================================
CREATE TABLE IF NOT EXISTS grudges (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  from_player INTEGER NOT NULL REFERENCES players(id),
  to_player   INTEGER NOT NULL REFERENCES players(id),
  strength    TEXT    NOT NULL DEFAULT 'single'
              CHECK (strength IN ('single','mutual')),   -- 单向 / 双向
  source      TEXT    NOT NULL DEFAULT 'signup'
              CHECK (source IN ('signup','recommend','manual')),
  fulfilled_at TEXT,                                -- 兑现于哪场（matches.id 文本记录）
  created_at  TEXT    NOT NULL DEFAULT (datetime('now','localtime')),
  UNIQUE (from_player, to_player)
);

CREATE INDEX IF NOT EXISTS idx_grudges_to ON grudges(to_player);

-- ============================================================
-- 6. 队伍
-- ============================================================
CREATE TABLE IF NOT EXISTS teams (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  name           TEXT    NOT NULL,
  captain_id     INTEGER NOT NULL REFERENCES players(id),   -- 话事人
  budget_initial INTEGER NOT NULL,
  budget_left    INTEGER NOT NULL,
  created_at     TEXT    NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS team_members (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  team_id     INTEGER NOT NULL REFERENCES teams(id),
  player_id   INTEGER NOT NULL REFERENCES players(id),
  price_paid  INTEGER NOT NULL DEFAULT 0,
  is_sub      INTEGER NOT NULL DEFAULT 0,
  UNIQUE (player_id)                                -- 一人只能在一队
);

-- ============================================================
-- 7. 拍卖
-- ============================================================
CREATE TABLE IF NOT EXISTS bids (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  auction_seq INTEGER NOT NULL,                     -- 第几个被拍的（1..N）
  player_id   INTEGER NOT NULL REFERENCES players(id),
  team_id     INTEGER NOT NULL REFERENCES teams(id),
  amount      INTEGER NOT NULL,
  is_hammer   INTEGER NOT NULL DEFAULT 0,           -- 是否落锤成交
  created_at  TEXT    NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE INDEX IF NOT EXISTS idx_bids_seq ON bids(auction_seq);

-- ============================================================
-- 8. 赛程与比赛
-- ============================================================
CREATE TABLE IF NOT EXISTS matches (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  stage         TEXT    NOT NULL
                CHECK (stage IN ('group','semi','final','third','show')),
  round_no      INTEGER NOT NULL,
  team_a        INTEGER REFERENCES teams(id),
  team_b        INTEGER REFERENCES teams(id),
  scheduled_at  TEXT,
  best_of       INTEGER NOT NULL DEFAULT 1,
  score_a       INTEGER NOT NULL DEFAULT 0,
  score_b       INTEGER NOT NULL DEFAULT 0,
  winner_team   INTEGER REFERENCES teams(id),
  dota_match_id TEXT,                               -- 官方 match id（可选）
  heat_score    REAL    NOT NULL DEFAULT 0,         -- 恩怨热度分
  is_prime_time INTEGER NOT NULL DEFAULT 0,         -- 黄金时段（当晚首/末场）
  status        TEXT    NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','live','done','void','forfeit')),
  created_at    TEXT    NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE INDEX IF NOT EXISTS idx_matches_stage ON matches(stage, round_no);

-- ============================================================
-- 9. 值班（解说 / 直播 / 裁判）
-- ============================================================
CREATE TABLE IF NOT EXISTS staff_avail (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  player_id        INTEGER NOT NULL UNIQUE REFERENCES players(id),
  -- 可用时段位图：bit0=W1周一 ... bit5=W2周六，1 表示有空
  available_mask   INTEGER NOT NULL DEFAULT 0,
  device_ok        INTEGER NOT NULL DEFAULT 0,      -- 设备自检是否通过
  obs_experience   TEXT,                            -- 直播员填
  checked_at       TEXT
);

CREATE TABLE IF NOT EXISTS staff_shifts (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  match_id     INTEGER NOT NULL REFERENCES matches(id),
  role         TEXT    NOT NULL CHECK (role IN ('caster','streamer','referee')),
  player_id    INTEGER NOT NULL REFERENCES players(id),
  is_primary   INTEGER NOT NULL DEFAULT 0,          -- 主解说 / 副解说
  grudge_type  TEXT CHECK (grudge_type IN
               (NULL,'public_execution','reverse_execution','teammate_drama','head_to_head')),
  heat_score   REAL    NOT NULL DEFAULT 0,
  swapped      INTEGER NOT NULL DEFAULT 0,
  swap_reason  TEXT,
  UNIQUE (match_id, role, player_id)
);

CREATE INDEX IF NOT EXISTS idx_shifts_match ON staff_shifts(match_id);

-- ============================================================
-- 10. 拒绝权（全季一次）
-- ============================================================
CREATE TABLE IF NOT EXISTS refusals (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  player_id  INTEGER NOT NULL REFERENCES players(id),
  shift_id   INTEGER NOT NULL REFERENCES staff_shifts(id),
  used_at    TEXT    NOT NULL DEFAULT (datetime('now','localtime'))
);

-- ============================================================
-- 11. Flag 与恩怨墙
-- ============================================================
CREATE TABLE IF NOT EXISTS flags (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  match_id    INTEGER NOT NULL REFERENCES matches(id),
  team_id     INTEGER NOT NULL REFERENCES teams(id),
  side        TEXT    NOT NULL DEFAULT 'loser' CHECK (side IN ('loser','both')),
  content     TEXT    NOT NULL,                     -- 输方要执行的具体动作
  executed    INTEGER NOT NULL DEFAULT 0,
  evidence    TEXT,                                 -- 截图/文字凭证
  executed_at TEXT,
  created_at  TEXT    NOT NULL DEFAULT (datetime('now','localtime'))
);

-- ============================================================
-- 12. 解说预测
-- ============================================================
CREATE TABLE IF NOT EXISTS predictions (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  match_id         INTEGER NOT NULL REFERENCES matches(id),
  player_id        INTEGER NOT NULL REFERENCES players(id),
  predicted_winner INTEGER NOT NULL REFERENCES teams(id),
  hit              INTEGER,                         -- 结算后回填
  UNIQUE (match_id, player_id)
);

-- ============================================================
-- 13. 争议裁定（大肥鱼）
-- ============================================================
CREATE TABLE IF NOT EXISTS rulings (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  code          TEXT    NOT NULL UNIQUE,            -- 如 'A-007'
  submitted_by  INTEGER REFERENCES players(id),
  subject       TEXT    NOT NULL,                   -- 事由
  evidence      TEXT,                               -- 截图路径/比赛ID/文字
  facts         TEXT,                               -- 大肥鱼提取的事实（只来自证据）
  basis         TEXT,                               -- 依据的规则条款
  conclusion    TEXT,                               -- 结论
  status        TEXT    NOT NULL DEFAULT 'issued'
                CHECK (status IN ('issued','appealed','overridden','void')),
  overridden_by INTEGER REFERENCES players(id),
  override_note TEXT,
  created_at    TEXT    NOT NULL DEFAULT (datetime('now','localtime'))
);

-- ============================================================
-- 14. Agent 审计日志（防甩锅失败的三道保险之二）
-- ============================================================
CREATE TABLE IF NOT EXISTS agent_logs (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  trigger_pt  TEXT    NOT NULL,                     -- signup_guide / schedule / ruling / report ...
  model       TEXT    NOT NULL,                     -- 实际调用的模型标识
  prompt      TEXT,
  output      TEXT,
  tokens_in   INTEGER,
  tokens_out  INTEGER,
  ok          INTEGER NOT NULL DEFAULT 1,
  related_id  INTEGER,                              -- 关联 ruling_id / match_id
  created_at  TEXT    NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE INDEX IF NOT EXISTS idx_logs_trigger ON agent_logs(trigger_pt, created_at);

-- ============================================================
-- 15. 奖项（P1）
-- ============================================================
CREATE TABLE IF NOT EXISTS awards (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  name        TEXT    NOT NULL,                     -- 最佳整活 / 最惨翻盘 / 最坑队友 ...
  winner_id   INTEGER REFERENCES players(id),
  note        TEXT,
  votes_count INTEGER NOT NULL DEFAULT 0,
  created_at  TEXT    NOT NULL DEFAULT (datetime('now','localtime'))
);

-- ============================================================
-- 视图：积分榜（含 tie-break 所需字段）
-- ============================================================
CREATE VIEW IF NOT EXISTS v_standings AS
SELECT
  t.id                AS team_id,
  t.name              AS team_name,
  COUNT(m.id)         AS played,
  COALESCE(SUM(CASE WHEN m.winner_team = t.id THEN 1 ELSE 0 END), 0) AS wins,
  COALESCE(SUM(CASE WHEN m.winner_team IS NOT NULL
                    AND m.winner_team <> t.id THEN 1 ELSE 0 END), 0) AS losses,
  COALESCE(SUM(CASE WHEN m.team_a = t.id THEN m.score_a ELSE m.score_b END), 0) AS score_for,
  COALESCE(SUM(CASE WHEN m.team_a = t.id THEN m.score_b ELSE m.score_a END), 0) AS score_against
FROM teams t
LEFT JOIN matches m
  ON (m.team_a = t.id OR m.team_b = t.id)
 AND m.stage = 'group'
 AND m.status = 'done'
GROUP BY t.id;
