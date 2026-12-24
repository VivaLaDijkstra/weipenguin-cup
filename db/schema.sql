-- ============================================================================
-- 微企鹅杯 S1 · SQLite 全量 schema（从零建库）
-- 对应文档：docs/dev-plan.md §2、docs/implementation-contract.md、docs/requirements.md
--
-- 约定（跨库一致，SQLite / PostgreSQL 两份 schema 保持同构）：
--   1. 时间列：TEXT，统一 UTC ISO8601 `YYYY-MM-DDTHH:MM:SS.ffffff+00:00`
--      （默认值用 strftime('%Y-%m-%dT%H:%M:%f+00:00','now')；不得混用本地时间）。
--   2. 倒计时/会话过期等 *_ms 列：/* BIGINT epoch 毫秒 */；player_sessions/ops_sessions.expires_at 为 epoch 秒。
--   3. 布尔列：INTEGER NOT NULL DEFAULT 0 CHECK (col IN (0,1))，跨库统一用 `= 1` / `= 0` 查询。
--   4. JSON 列：TEXT（应用侧 json.dumps / json.loads），跨 SQLite/PG 行为一致。
--   5. 截图等二进制：BLOB。
--   6. 外键：建表顺序满足依赖；SQLite 运行连接需 `PRAGMA foreign_keys = ON`。
--   7. 本文件可重复执行（IF NOT EXISTS / INSERT OR IGNORE）；旧库升级见 scripts/migrate_s1.py。
-- ============================================================================

PRAGMA foreign_keys = ON;

-- ============================================================================
-- 1. 人员 / 会话 / 模型日志
-- ============================================================================

CREATE TABLE IF NOT EXISTS players (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  nickname          TEXT    NOT NULL UNIQUE,          -- 参赛昵称（登录名）；匿名化后改 已删除-{id}
  wechat_nick       TEXT,                             -- 旧字段（匿名化清空；S1 不采集/不展示）
  invite_code       TEXT,                             -- 旧字段（兼容保留）
  rank_tier         TEXT,                             -- 旧字段（兼容保留；S1 不采集）
  positions         TEXT,                             -- 常打位置 CSV，如 '1,2,3'（取值 ⊆ 1..5）
  want_to_beat      TEXT,                             -- 旧字段（兼容保留；S1 不采集）
  intro             TEXT,                             -- 自我介绍（≤120 字）
  is_player         INTEGER NOT NULL DEFAULT 0,       -- 旧字段（兼容保留）
  is_candidate      INTEGER NOT NULL DEFAULT 0,       -- 旧字段（兼容保留；S1 用 willing_captain）
  is_caster         INTEGER NOT NULL DEFAULT 0,       -- 旧字段（兼容保留）
  is_streamer       INTEGER NOT NULL DEFAULT 0,       -- 旧字段（兼容保留）
  is_referee        INTEGER NOT NULL DEFAULT 0,       -- 旧字段（兼容保留）
  is_spectator      INTEGER NOT NULL DEFAULT 0,       -- 旧字段（兼容保留）
  mmr               INTEGER,                          -- 天梯分（公示锁定后不再变）
  steam_friend_code TEXT,                             -- 仅本人 / 运营可见，公开接口永不返回
  password_hash     TEXT,                             -- scrypt(随机盐) 编码串；匿名化清空
  signup_ip_hash    TEXT,                             -- 报名来源 IP 哈希（匿名化清空）
  willing_captain   INTEGER NOT NULL DEFAULT 0 CHECK (willing_captain IN (0,1)), -- 愿意当话事人（候选池）
  needs_review      INTEGER NOT NULL DEFAULT 0 CHECK (needs_review IN (0,1)),    -- 同 IP 高频报名，运营待复核标记
  anonymized_at     TEXT,                             -- 匿名化时间（非 NULL = 已匿名化）
  status            TEXT    NOT NULL DEFAULT 'registered'
                    CHECK (status IN ('registered','active','withdrawn','banned')),
  created_at        TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  updated_at        TEXT
);
CREATE INDEX IF NOT EXISTS idx_players_status ON players(status);
CREATE INDEX IF NOT EXISTS idx_players_willing_captain ON players(willing_captain);

CREATE TABLE IF NOT EXISTS player_sessions (
  token_hash TEXT    PRIMARY KEY,                     -- sha256(token) hex
  player_id  INTEGER NOT NULL REFERENCES players(id),
  expires_at BIGINT  NOT NULL                         -- epoch 秒；滑动续期（剩余 <3 天才写库）
);
CREATE INDEX IF NOT EXISTS idx_player_sessions_player ON player_sessions(player_id);

CREATE TABLE IF NOT EXISTS fish_usage (
  player_id INTEGER NOT NULL REFERENCES players(id),
  usage_day TEXT    NOT NULL,                         -- 日期（YYYY-MM-DD，按应用约定时区）
  calls     INTEGER NOT NULL DEFAULT 0 CHECK (calls >= 0),
  PRIMARY KEY (player_id, usage_day)
);

CREATE TABLE IF NOT EXISTS agent_logs (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  player_id  INTEGER REFERENCES players(id),          -- 关联玩家（大肥鱼/视觉调用）
  trigger_pt TEXT    NOT NULL DEFAULT 'unknown',      -- fish / vision / ...
  model      TEXT    NOT NULL DEFAULT '',             -- 运行时模型标识；不记录 URL/密钥等敏感配置原文
  prompt     TEXT,
  output     TEXT,
  tokens_in  INTEGER,
  tokens_out INTEGER,
  ok         INTEGER NOT NULL DEFAULT 1 CHECK (ok IN (0,1)),
  related_id INTEGER,                                 -- 关联业务行（如 dispute/report id）
  created_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))
);
CREATE INDEX IF NOT EXISTS idx_agent_logs_trigger ON agent_logs(trigger_pt, created_at);
CREATE INDEX IF NOT EXISTS idx_agent_logs_player ON agent_logs(player_id);

-- ============================================================================
-- 2. 赛季 / 称号字典
-- ============================================================================

CREATE TABLE IF NOT EXISTS seasons (
  id                     INTEGER PRIMARY KEY AUTOINCREMENT,
  name                   TEXT    NOT NULL UNIQUE,
  status                 TEXT    NOT NULL DEFAULT 'signup'
                         CHECK (status IN ('signup','score_public','score_locked',
                           'captain_vote','captains_set','ongoing','finished','ended_early')),
  periods_total          INTEGER NOT NULL DEFAULT 4 CHECK (periods_total >= 1),
  registration_closed_at TEXT,
  score_lock_at          TEXT,
  ended_at               TEXT,
  ended_reason           TEXT,
  league_url             TEXT,
  created_at             TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))
);

CREATE TABLE IF NOT EXISTS title_defs (
  code        TEXT    PRIMARY KEY,
  name        TEXT    NOT NULL UNIQUE,
  points      INTEGER NOT NULL,
  scope       TEXT    NOT NULL CHECK (scope IN ('both','captain','pokemon')),
  timing      TEXT    NOT NULL CHECK (timing IN ('per_game','per_period','once')),
  sort_no     INTEGER NOT NULL UNIQUE,
  description TEXT    NOT NULL DEFAULT ''
);

-- ============================================================================
-- 3. 报名关系 / 公示期异议与举报 / 排除与拒任
-- ============================================================================

CREATE TABLE IF NOT EXISTS player_relations (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  from_player INTEGER NOT NULL REFERENCES players(id),
  to_player   INTEGER REFERENCES players(id),         -- 截止前可空（对方尚未报名）
  to_steam_id TEXT    NOT NULL,                       -- 对方报名时填写的 Steam 好友代码（匹配键，不公开）
  kind        TEXT    NOT NULL CHECK (kind IN ('ally','rival')),
  created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  UNIQUE (from_player, to_steam_id),
  CHECK (to_player IS NULL OR to_player <> from_player)
);
CREATE INDEX IF NOT EXISTS idx_player_relations_to ON player_relations(to_player);

CREATE TABLE IF NOT EXISTS season_relations (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  season_id   INTEGER NOT NULL REFERENCES seasons(id),
  player_a    INTEGER NOT NULL REFERENCES players(id),
  player_b    INTEGER NOT NULL REFERENCES players(id),
  kind        TEXT    NOT NULL CHECK (kind IN ('bond','grudge')),
  origin      TEXT    NOT NULL CHECK (origin IN ('mutual_ally','mutual_rival','mixed')),
  a_fill      TEXT    NOT NULL CHECK (a_fill IN ('ally','rival')),
  b_fill      TEXT    NOT NULL CHECK (b_fill IN ('ally','rival')),
  resolved_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  UNIQUE (season_id, player_a, player_b),
  CHECK (player_a < player_b)
);
CREATE INDEX IF NOT EXISTS idx_season_relations_season_kind ON season_relations(season_id, kind);
CREATE INDEX IF NOT EXISTS idx_season_relations_b ON season_relations(season_id, player_b);

CREATE TABLE IF NOT EXISTS season_exclusions (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  season_id  INTEGER NOT NULL REFERENCES seasons(id),
  player_id  INTEGER NOT NULL REFERENCES players(id),
  reason     TEXT,
  created_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  UNIQUE (season_id, player_id)
);

CREATE TABLE IF NOT EXISTS score_disputes (
  id                 INTEGER PRIMARY KEY AUTOINCREMENT,
  season_id          INTEGER NOT NULL REFERENCES seasons(id),
  target_player_id   INTEGER NOT NULL REFERENCES players(id),
  submitted_by       INTEGER NOT NULL REFERENCES players(id),
  image_mime         TEXT    NOT NULL,
  image_bytes        BLOB    NOT NULL,
  note               TEXT,
  status             TEXT    NOT NULL
                     CHECK (status IN ('pending_confirm','auto_rejected','pending_manual',
                       'appealed','resolved_correct','resolved_reject')),
  model              TEXT,
  extracted          TEXT,                            -- JSON: {nickname, mmr, confidence}
  confidence         REAL,
  appeal_note        TEXT,
  appeal_image_mime  TEXT,
  appeal_image_bytes BLOB,
  appealed_at        TEXT,
  created_at         TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  resolved_by        TEXT,                            -- 运营（ops）
  resolved_at        TEXT,
  resolution_reason  TEXT,
  CHECK (submitted_by <> target_player_id)
);
CREATE INDEX IF NOT EXISTS idx_score_disputes_season_status ON score_disputes(season_id, status);
CREATE INDEX IF NOT EXISTS idx_score_disputes_target ON score_disputes(season_id, target_player_id);
CREATE INDEX IF NOT EXISTS idx_score_disputes_submitter ON score_disputes(submitted_by);

CREATE TABLE IF NOT EXISTS player_reports (
  id                      INTEGER PRIMARY KEY AUTOINCREMENT,
  season_id               INTEGER NOT NULL REFERENCES seasons(id),
  target_player_id        INTEGER NOT NULL REFERENCES players(id),
  submitted_by            INTEGER NOT NULL REFERENCES players(id),
  kind                    TEXT    NOT NULL CHECK (kind IN ('smurf','impersonation','other')),
  note                    TEXT    NOT NULL,
  image_mime              TEXT,
  image_bytes             BLOB,
  status                  TEXT    NOT NULL DEFAULT 'pending_manual'
                          CHECK (status IN ('pending_manual','resolved_upheld','resolved_dismissed')),
  statement_note          TEXT,
  statement_image_mime    TEXT,
  statement_image_bytes   BLOB,
  stated_at               TEXT,
  resolution_action       TEXT,                       -- correct_mmr / anonymize / delete / exclude / none
  resolution_reason       TEXT,
  created_at              TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  resolved_by             TEXT,
  resolved_at             TEXT,
  CHECK (submitted_by <> target_player_id)
);
CREATE INDEX IF NOT EXISTS idx_player_reports_season_status ON player_reports(season_id, status);
CREATE INDEX IF NOT EXISTS idx_player_reports_target ON player_reports(season_id, target_player_id);
CREATE INDEX IF NOT EXISTS idx_player_reports_submitter ON player_reports(submitted_by);

-- ============================================================================
-- 4. 话事人投票 / 当选 / 候补递补
-- ============================================================================

CREATE TABLE IF NOT EXISTS captain_vote_rounds (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  season_id     INTEGER NOT NULL REFERENCES seasons(id),
  round_no      INTEGER NOT NULL CHECK (round_no = 1),
  status        TEXT    NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed')),
  candidate_ids TEXT,                                 -- JSON array（开票时快照，可空）
  slots         INTEGER,
  result        TEXT,                                 -- JSON（完整 ranking + 并列裁决过程）
  opened_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  closed_at     TEXT,
  UNIQUE (season_id, round_no)
);

CREATE TABLE IF NOT EXISTS captain_votes (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  season_id    INTEGER NOT NULL REFERENCES seasons(id),
  round_no     INTEGER NOT NULL,
  voter_id     INTEGER NOT NULL REFERENCES players(id),
  candidate_id INTEGER NOT NULL REFERENCES players(id),
  created_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  UNIQUE (season_id, round_no, voter_id, candidate_id)
);
CREATE INDEX IF NOT EXISTS idx_captain_votes_candidate ON captain_votes(season_id, round_no, candidate_id);

CREATE TABLE IF NOT EXISTS captain_vote_events (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  season_id     INTEGER NOT NULL REFERENCES seasons(id),
  round_no      INTEGER NOT NULL,
  voter_id      INTEGER NOT NULL REFERENCES players(id),
  action        TEXT    NOT NULL CHECK (action IN ('set','clear')),
  candidate_ids TEXT    NOT NULL,                     -- JSON array（改票后整张选票）
  created_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))
);
CREATE INDEX IF NOT EXISTS idx_captain_vote_events_voter ON captain_vote_events(season_id, round_no, voter_id, created_at);

CREATE TABLE IF NOT EXISTS season_captains (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  season_id    INTEGER NOT NULL REFERENCES seasons(id),
  player_id    INTEGER NOT NULL REFERENCES players(id),
  seed_no      INTEGER NOT NULL CHECK (seed_no BETWEEN 1 AND 4),
  elected_via  TEXT    NOT NULL CHECK (elected_via IN ('main','grudge','bond','lot','substitute')),
  status       TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active','withdrawn')),
  elected_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  withdrawn_at TEXT,
  UNIQUE (season_id, player_id)
);
-- 在任 4 人 seed_no 唯一（withdrawn 保留历史行，不占号）
CREATE UNIQUE INDEX IF NOT EXISTS ux_season_captains_active_seed
  ON season_captains(season_id, seed_no) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_season_captains_player ON season_captains(player_id);

CREATE TABLE IF NOT EXISTS captain_declines (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  season_id  INTEGER NOT NULL REFERENCES seasons(id),
  player_id  INTEGER NOT NULL REFERENCES players(id),
  reason     TEXT,
  created_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  UNIQUE (season_id, player_id)
);

-- ============================================================================
-- 5. 期次 / 出勤 / 在任 4 席 / 上下车
-- ============================================================================

CREATE TABLE IF NOT EXISTS periods (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  season_id        INTEGER NOT NULL REFERENCES seasons(id),
  period_no        INTEGER NOT NULL CHECK (period_no >= 1),
  status           TEXT    NOT NULL DEFAULT 'idle'
                   CHECK (status IN ('idle','boarding','closed','drafting','drafted','settled')),
  depart_epoch     INTEGER NOT NULL DEFAULT 0,
  close_epoch      INTEGER NOT NULL DEFAULT 0,
  reopen_epoch     INTEGER NOT NULL DEFAULT 0,
  clear_epoch      INTEGER NOT NULL DEFAULT 0,        -- 当前清车计票 epoch
  draft_epoch      INTEGER NOT NULL DEFAULT 0,
  boarding_seq     INTEGER NOT NULL DEFAULT 0,        -- 上车序号单调递增（清车/重新开门不清零）
  departed_at      TEXT,
  closed_at        TEXT,
  draft_started_at TEXT,
  drafted_at       TEXT,
  settled_at       TEXT,
  created_at       TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  UNIQUE (season_id, period_no)
);

CREATE TABLE IF NOT EXISTS period_actions (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  period_id  INTEGER NOT NULL REFERENCES periods(id),
  epoch      INTEGER NOT NULL DEFAULT 0,
  action     TEXT    NOT NULL CHECK (action IN ('depart','close','reopen','clear','start_draft')),
  captain_id INTEGER NOT NULL REFERENCES players(id),
  created_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  UNIQUE (period_id, action, epoch, captain_id)
);

-- 正式与候补话事人「来 / 不来」；缺行 = 不来
CREATE TABLE IF NOT EXISTS period_captain_presence (
  period_id  INTEGER NOT NULL REFERENCES periods(id),
  player_id  INTEGER NOT NULL REFERENCES players(id),
  present    INTEGER NOT NULL DEFAULT 0 CHECK (present IN (0,1)),
  updated_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  PRIMARY KEY (period_id, player_id)
);

-- 当期在任 4 席快照（唯一权威）；drafting 前随 presence 重算，drafting 后只读
CREATE TABLE IF NOT EXISTS period_captains (
  period_id         INTEGER NOT NULL REFERENCES periods(id),
  player_id         INTEGER NOT NULL REFERENCES players(id),
  seed_no           INTEGER NOT NULL CHECK (seed_no BETWEEN 1 AND 4),
  source            TEXT    NOT NULL CHECK (source IN ('captain','acting')),
  replaced_player_id INTEGER REFERENCES players(id),
  created_at        TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  PRIMARY KEY (period_id, player_id),
  UNIQUE (period_id, seed_no)
);

-- 顶班变更审计流水（append-only；不参与权限/结算判定）
CREATE TABLE IF NOT EXISTS period_acting_captains (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  period_id      INTEGER NOT NULL REFERENCES periods(id),
  player_id      INTEGER NOT NULL REFERENCES players(id),
  for_player_id  INTEGER REFERENCES players(id),
  action         TEXT    NOT NULL CHECK (action IN ('fill','evict')),
  created_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))
);
CREATE INDEX IF NOT EXISTS idx_period_acting_captains_period ON period_acting_captains(period_id);

-- 当前上下车状态（有序；按 seq 升序取 status='on' 前 16 位）
CREATE TABLE IF NOT EXISTS boardings (
  period_id  INTEGER NOT NULL REFERENCES periods(id),
  player_id  INTEGER NOT NULL REFERENCES players(id),
  status     TEXT    NOT NULL DEFAULT 'on' CHECK (status IN ('on','off')),
  seq        BIGINT  NOT NULL CHECK (seq >= 0),
  updated_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  PRIMARY KEY (period_id, player_id)
);
CREATE INDEX IF NOT EXISTS idx_boardings_period_seq ON boardings(period_id, seq);
CREATE INDEX IF NOT EXISTS idx_boardings_player ON boardings(player_id);

CREATE TABLE IF NOT EXISTS boarding_events (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  period_id  INTEGER NOT NULL REFERENCES periods(id),
  player_id  INTEGER NOT NULL REFERENCES players(id),
  action     TEXT    NOT NULL CHECK (action IN ('board','leave')),
  seq        BIGINT  NOT NULL,
  created_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))
);
CREATE INDEX IF NOT EXISTS idx_boarding_events_period_seq ON boarding_events(period_id, seq);

-- 关车门 20 人快照：role='captain' 的 4 行与 period_captains 当期在任 4 席一一对应
CREATE TABLE IF NOT EXISTS period_roster (
  period_id INTEGER NOT NULL REFERENCES periods(id),
  player_id INTEGER NOT NULL REFERENCES players(id),
  role      TEXT    NOT NULL CHECK (role IN ('captain','pokemon')),
  slot_no   INTEGER NOT NULL,
  mmr       INTEGER NOT NULL,
  sp        INTEGER NOT NULL,
  PRIMARY KEY (period_id, player_id),
  UNIQUE (period_id, role, slot_no),
  CHECK ((role = 'captain' AND slot_no BETWEEN 1 AND 4)
      OR (role = 'pokemon' AND slot_no BETWEEN 1 AND 16))
);
CREATE INDEX IF NOT EXISTS idx_period_roster_period_role ON period_roster(period_id, role);

-- ============================================================================
-- 6. 选人（start_draft 才建 period_teams；team_sp 选人完成时写入）
-- ============================================================================

CREATE TABLE IF NOT EXISTS period_teams (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  period_id  INTEGER NOT NULL REFERENCES periods(id),
  seed_no    INTEGER NOT NULL CHECK (seed_no BETWEEN 1 AND 4),
  captain_id INTEGER NOT NULL REFERENCES players(id),
  team_sp    INTEGER,
  UNIQUE (period_id, seed_no),
  UNIQUE (period_id, captain_id)
);

CREATE TABLE IF NOT EXISTS draft_state (
  period_id          INTEGER PRIMARY KEY REFERENCES periods(id),
  status             TEXT    NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','running','done')),
  pick_order         TEXT    NOT NULL,                -- JSON array，16 个 seed_no（蛇形，可被超时 swap）
  current_pick_no    INTEGER NOT NULL DEFAULT 1 CHECK (current_pick_no BETWEEN 1 AND 17),
  turn_started_at_ms BIGINT,
  turn_void_at_ms    BIGINT,
  version            INTEGER NOT NULL DEFAULT 0,
  updated_at         TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))
);

-- 16 手最终选人流水（每 pick_no 恰好一行；无 outcome 列）
CREATE TABLE IF NOT EXISTS draft_picks (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  period_id      INTEGER NOT NULL REFERENCES periods(id),
  pick_no        INTEGER NOT NULL CHECK (pick_no BETWEEN 1 AND 16),
  round_no       INTEGER NOT NULL CHECK (round_no BETWEEN 1 AND 4),
  team_id        INTEGER NOT NULL REFERENCES period_teams(id),
  captain_id     INTEGER NOT NULL REFERENCES players(id), -- 当期在任席位（含顶班候补）
  actor_id       INTEGER REFERENCES players(id),          -- NULL = 超时自动归队
  player_id      INTEGER NOT NULL REFERENCES players(id),
  selection_mode TEXT    NOT NULL CHECK (selection_mode IN ('manual','auto_timeout')),
  sp             INTEGER,
  started_at_ms  BIGINT  NOT NULL,
  ended_at_ms    BIGINT  NOT NULL,
  UNIQUE (period_id, pick_no),
  CHECK (actor_id IS NULL OR actor_id <> player_id),
  CHECK ((selection_mode = 'manual' AND actor_id IS NOT NULL)
         OR (selection_mode = 'auto_timeout' AND actor_id IS NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_draft_player ON draft_picks(period_id, player_id);
CREATE INDEX IF NOT EXISTS idx_draft_picks_team ON draft_picks(team_id);
CREATE INDEX IF NOT EXISTS idx_draft_picks_player ON draft_picks(player_id);

-- 超时让位 / 自动归队事件流水（append-only；不占 draft_picks.pick_no）
CREATE TABLE IF NOT EXISTS draft_events (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  period_id       INTEGER NOT NULL REFERENCES periods(id),
  seq             INTEGER NOT NULL,
  kind            TEXT    NOT NULL CHECK (kind IN ('timeout_swap','timeout_auto')),
  pick_no         INTEGER NOT NULL CHECK (pick_no BETWEEN 1 AND 16),
  from_captain_id INTEGER REFERENCES players(id),
  to_captain_id   INTEGER REFERENCES players(id),
  occurred_at_ms  BIGINT  NOT NULL,
  detail          TEXT,                               -- JSON / 说明文本
  UNIQUE (period_id, seq)
);

-- ============================================================================
-- 7. 配对 / 比赛 / 缺人替补
-- ============================================================================

CREATE TABLE IF NOT EXISTS period_pairings (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  period_id   INTEGER NOT NULL REFERENCES periods(id),
  scheme_no   INTEGER NOT NULL CHECK (scheme_no BETWEEN 1 AND 3),
  pairs       TEXT    NOT NULL,                       -- JSON: [[1,2],[3,4]]（seed_no 对）
  expected    TEXT    NOT NULL,                       -- 精确分数 'a/b'
  chosen      INTEGER NOT NULL DEFAULT 0 CHECK (chosen IN (0,1)),
  random_lot  TEXT,                                   -- 完全并列时的抽签记录（可空）
  computed_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  UNIQUE (period_id, scheme_no)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_period_pairings_chosen
  ON period_pairings(period_id) WHERE chosen = 1;

CREATE TABLE IF NOT EXISTS period_matches (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  period_id     INTEGER NOT NULL REFERENCES periods(id),
  stage         TEXT    NOT NULL CHECK (stage IN ('semi','final')),
  slot          INTEGER NOT NULL,
  team_a        INTEGER REFERENCES period_teams(id),
  team_b        INTEGER REFERENCES period_teams(id),
  status        TEXT    NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','done','forfeit','void')),
  winner_team   INTEGER REFERENCES period_teams(id),
  score_a       INTEGER,
  score_b       INTEGER,
  dota_match_id TEXT,                                 -- 官方 match id（字符串，旧原型约定；接口层统一转 str）
  note          TEXT,
  recorded_by   TEXT,                                 -- 运营标识（'ops'）
  recorded_at   TEXT,
  played_at     TEXT,                                 -- 实际开打时间（UTC；pending/void 时置 NULL）
  created_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  UNIQUE (period_id, stage, slot),
  CHECK ((stage = 'semi' AND slot IN (1,2)) OR (stage = 'final' AND slot = 1)),
  CHECK (winner_team IS NULL OR winner_team = team_a OR winner_team = team_b),
  CHECK (status NOT IN ('done','forfeit') OR winner_team IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_period_matches_period ON period_matches(period_id);

-- 缺人 / 替补 / 放鸽子（逐人一条）
CREATE TABLE IF NOT EXISTS roster_changes (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  period_id     INTEGER NOT NULL REFERENCES periods(id),
  team_id       INTEGER NOT NULL REFERENCES period_teams(id),
  kind          TEXT    NOT NULL CHECK (kind IN ('substitute','less_one','no_show')),
  seq           INTEGER NOT NULL,                     -- 每期单调递增
  out_player_id INTEGER NOT NULL REFERENCES players(id),
  in_player_id  INTEGER REFERENCES players(id),
  note          TEXT,
  decided_by    TEXT,                                 -- 运营标识
  created_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  UNIQUE (period_id, seq),
  CHECK (in_player_id IS NULL OR in_player_id <> out_player_id),
  CHECK ((kind = 'substitute' AND in_player_id IS NOT NULL)
      OR (kind IN ('less_one','no_show') AND in_player_id IS NULL))
);
CREATE INDEX IF NOT EXISTS idx_roster_changes_team ON roster_changes(team_id);
-- 一人本期只能替补一队；原成员 / 替补只能被 out 一次（no_show 不改成员集合，不进此约束）
CREATE UNIQUE INDEX IF NOT EXISTS ux_roster_changes_in
  ON roster_changes(period_id, in_player_id) WHERE in_player_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_roster_changes_out
  ON roster_changes(period_id, out_player_id) WHERE kind IN ('less_one','substitute');

-- ============================================================================
-- 8. 积分流水 / 结算 / 交手 / 审计 / 会话 / 限速
-- ============================================================================

CREATE TABLE IF NOT EXISTS points_ledger (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  season_id      INTEGER NOT NULL REFERENCES seasons(id),
  period_id      INTEGER REFERENCES periods(id),
  player_id      INTEGER NOT NULL REFERENCES players(id),
  title_code     TEXT    NOT NULL REFERENCES title_defs(code),
  delta          INTEGER NOT NULL,
  board          TEXT    CHECK (board IN ('captain','pokemon')), -- once_mixed 行写 NULL，读取时按身份归 track
  counterpart_id INTEGER REFERENCES players(id),
  match_id       INTEGER REFERENCES period_matches(id),
  pick_no        INTEGER CHECK (pick_no IS NULL OR pick_no BETWEEN 1 AND 16),
  event_key      TEXT    NOT NULL UNIQUE,             -- 幂等键（见 implementation-contract §7）
  note           TEXT,
  created_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))
);
CREATE INDEX IF NOT EXISTS idx_points_ledger_season_period ON points_ledger(season_id, period_id);
CREATE INDEX IF NOT EXISTS idx_points_ledger_player ON points_ledger(player_id);
CREATE INDEX IF NOT EXISTS idx_points_ledger_title ON points_ledger(title_code);
CREATE INDEX IF NOT EXISTS idx_points_ledger_match ON points_ledger(match_id);

CREATE TABLE IF NOT EXISTS settlements (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  season_id    INTEGER NOT NULL REFERENCES seasons(id),
  period_id    INTEGER REFERENCES periods(id),
  kind         TEXT    NOT NULL CHECK (kind IN ('period','once_mixed')),
  status       TEXT    NOT NULL DEFAULT 'computed' CHECK (status IN ('computed','confirmed')),
  snapshot     TEXT    NOT NULL,                      -- JSON（事件列表 / 结算快照）
  confirmed_at TEXT,
  confirmed_by TEXT,
  created_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))
);
-- 普通 UNIQUE 对 NULL 不生效，PG 用部分唯一索引对齐语义
CREATE UNIQUE INDEX IF NOT EXISTS ux_settlements_period
  ON settlements(season_id, period_id, kind) WHERE period_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_settlements_once
  ON settlements(season_id, kind) WHERE period_id IS NULL;

CREATE TABLE IF NOT EXISTS encounters (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  season_id   INTEGER NOT NULL REFERENCES seasons(id),
  period_id   INTEGER NOT NULL REFERENCES periods(id),
  match_id    INTEGER NOT NULL REFERENCES period_matches(id),
  relation_id INTEGER NOT NULL REFERENCES season_relations(id),
  winner_id   INTEGER NOT NULL REFERENCES players(id),
  loser_id    INTEGER NOT NULL REFERENCES players(id),
  created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  UNIQUE (match_id, relation_id)
);
CREATE INDEX IF NOT EXISTS idx_encounters_season ON encounters(season_id);
CREATE INDEX IF NOT EXISTS idx_encounters_period ON encounters(period_id);
CREATE INDEX IF NOT EXISTS idx_encounters_relation ON encounters(relation_id);

CREATE TABLE IF NOT EXISTS audit_logs (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  actor_type  TEXT    NOT NULL DEFAULT 'system' CHECK (actor_type IN ('ops','player','system')),
  actor_id    INTEGER,                                -- player_id（player）；ops/system 为 NULL
  action      TEXT    NOT NULL,
  target_type TEXT,
  target_id   INTEGER,
  payload     TEXT,                                   -- JSON（必须脱敏：不写好友代码/口令/token）
  created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))
);
CREATE INDEX IF NOT EXISTS idx_audit_logs_created ON audit_logs(created_at);
CREATE INDEX IF NOT EXISTS idx_audit_logs_action ON audit_logs(action);
CREATE INDEX IF NOT EXISTS idx_audit_logs_target ON audit_logs(target_type, target_id);

CREATE TABLE IF NOT EXISTS ops_sessions (
  token_hash TEXT   PRIMARY KEY,                      -- sha256(token) hex
  expires_at BIGINT NOT NULL,                         -- epoch 秒（12h）
  created_at TEXT   NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))
);

CREATE TABLE IF NOT EXISTS ops_login_attempts (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  ip_hash   TEXT NOT NULL,
  failed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))
);
CREATE INDEX IF NOT EXISTS idx_ops_login_attempts_ip ON ops_login_attempts(ip_hash, failed_at);

CREATE TABLE IF NOT EXISTS rate_limit_events (
  id       INTEGER PRIMARY KEY AUTOINCREMENT,
  bucket   TEXT NOT NULL,
  key_hash TEXT NOT NULL,
  at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))
);
CREATE INDEX IF NOT EXISTS idx_rate_limit_events_lookup ON rate_limit_events(bucket, key_hash, at);
CREATE INDEX IF NOT EXISTS idx_rate_limit_events_at ON rate_limit_events(at);

-- ============================================================================
-- 9. 22 条称号字典 seed（requirements.md FR-8.2 1–22；幂等）
--    scope: both / captain / pokemon；timing: per_game / per_period / once
-- ============================================================================
INSERT INTO title_defs (code, name, points, scope, timing, sort_no, description) VALUES
  ('daozhen',        '到阵',            1,  'both',    'per_period', 1,  '本期至少有一场已完成对局（含判负）且本人在该场参赛成员中；每期一次'),
  ('pozhen',         '破阵',            3,  'both',    'per_game',   2,  '赢下一局；每局一次'),
  ('duoguan',        '夺冠',            5,  'both',    'per_period', 3,  '本期决赛胜方参赛成员；每期一次'),
  ('jizhang',        '击掌',            5,  'both',    'per_game',   4,  '羁绊两人同队且该队赢下一局；双方各得'),
  ('yongqi',         '拥泣',           -5,  'both',    'per_game',   5,  '羁绊两人同队且该队输掉一局；双方各扣'),
  ('shouren',        '手刃',            7,  'both',    'per_game',   6,  '自己的宿敌在对面且我方赢下该局；每局每恩怨对'),
  ('fuzhu',          '伏诛',           -7,  'both',    'per_game',   7,  '自己的宿敌在对面且我方输掉该局；每局每恩怨对'),
  ('nuofu',          '懦夫',           -3,  'captain', 'per_period', 8,  '池中还有其他可选时，主动把自己的宿敌选进自己队；选人完成时结算'),
  ('mianzi',         '都给我个面子',   -3,  'captain', 'per_period', 9,  '同一期把一对宿敌都选进自己队；每对一次，选人完成时结算'),
  ('tuojiadaikou',   '拖家带口',        1,  'captain', 'per_period', 10, '把自己的羁绊选进自己队；选人完成时结算'),
  ('baobanhunyin',   '包办婚姻',        3,  'captain', 'per_period', 11, '同一期把一对羁绊都选进自己队；每对一次，选人完成时结算'),
  ('yimadangxian',   '一马当先',        3,  'pokemon', 'per_game',   12, '头马所在队赢下一局；每局一次'),
  ('mashiqianti',    '马失前蹄',       -3,  'pokemon', 'per_game',   13, '头马所在队输掉一局；每局一次'),
  ('heima',          '黑马',            3,  'pokemon', 'per_game',   14, '自动马所在队赢下一局；每局一次'),
  ('xiaciyiding',    '下次一定',       -3,  'pokemon', 'per_game',   15, '自动马所在队输掉一局；每局一次'),
  ('laoliu',         '老六',            5,  'both',    'once',       16, '混填中填宿敌的一方（对方填战友）；双方本赛季均出场后一次性结算'),
  ('cuofu',          '错付',           -5,  'both',    'once',       17, '混填中填战友的一方（对方填宿敌）；双方本赛季均出场后一次性结算'),
  ('meiyingguo',     '没赢过？',        0,  'captain', 'per_period', 18, '本期选到的 4 位宝可梦 SP 之和大于四队平均 + 5；选人完成时结算（0 分）'),
  ('dajiehe',        '世纪特么大和解',  0,  'captain', 'per_period', 19, '最后一手池里仅剩一张且恰为自己的宿敌；该手不记懦夫（0 分）'),
  ('linzhentaotao',  '临阵脱逃',       -7,  'both',    'once',       20, '话事人弃权/退出、候补拒递补或选人开始后放鸽子；登记时结算，每季一次'),
  ('fenyoushenme',   '分有什么用？',    7,  'pokemon', 'per_game',   21, '本队总 SP 比对手低 10 分及以上却赢下该局；胜方该场参赛宝可梦各得'),
  ('qiguxiangdang',  '旗鼓相当的对手',  1,  'pokemon', 'per_game',   22, '对阵双方总 SP 差不超过 5 分且本方赢下该局；胜方该场参赛宝可梦各得')
ON CONFLICT(code) DO UPDATE SET
  name=excluded.name, points=excluded.points, scope=excluded.scope,
  timing=excluded.timing, sort_no=excluded.sort_no, description=excluded.description;
