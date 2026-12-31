# 微企鹅杯 S1 · 实现契约（Phase 0 冻结）

> **2026-12-30 P9.1 参与模型修订**：报名与本期参加解耦。`boarding` 是开放上车和排队状态，`start_draft` 是 4 位话事人最终确认并写入 `period_roster`、冻结名单的唯一入口。取消独立的 `closed` / `close` / `reopen` 用户动作。开始选人前允许普通玩家和话事人「跳车」、排队和新报名者按顺序补位，不需要审批。`drafting` 后名单冻结，缺人进入 `roster_changes` 和 FR-7.5 的四位话事人协商流程。

> 所有开发 agent 只能依赖本文件与 `docs/requirements.md` / `docs/dev-plan.md`。契约变化由集成负责人审阅后统一修改，不允许单个 agent 私自改变。

## 1. 共享查询（`app/services/queries.py`）

| 函数 | 定义 |
|---|---|
| `eligible_registered_players(season)` | `players.status IN ('registered','active')` 且 `anonymized_at IS NULL`；`season_exclusions` 只影响候选口径，不减有效报名者 |
| `eligible_captain_candidates(season)` | 上者中 `willing_captain = 1` 且不在 `season_exclusions` |
| `active_period_players(period)` | `period_roster` 的 20 人（`role='captain'` 的当期在任 4 席 + 16 宝可梦）；不含 `roster_changes` 后的换人（按场次用 `members()`） |
| `members(team_id, match_id)` | `period_teams.captain_id` ∪ `draft_picks(team_id)` 为 base − 在 `match.played_at` 之前/等于已登记的 `roster_changes(kind IN ('less_one','substitute'))` 的 `out_player` + 同条件的 `substitute.in_player`；`no_show` **永远不参与**成员集合（选人开始后话事人放鸽子的场次排除/补位，须按 FR-7.5 另登记 `substitute`/`less_one`，`out_player_id`=该话事人）；已打完场次不追溯；**结算只对 `done`/`forfeit` 调 `members()`**，`pending` 仅用于展示/预演 |
| `acting_captains(period)` | 读 `period_captains` 表：当期在任 4 席（`source IN ('captain','acting')`），按 `seed_no` 排序 |

## 2. 每期名单 / 在任 4 席（`periods`）

- `period_captain_presence(period_id, player_id, present, updated_at)`：正式与候补话事人都可写；缺行=未发车。
- 在任 4 席 = `present=1` 的 本期正式话事人（发车后沿用该次发车身份）优先（最多 4）+ 不足时按 `ranking` 顺位（第 5 → 第 6）取 `present=1` 的候补补足。
- 每次 影响在任席位的 `depart`/`undepart`/`jump`（drafting 前）重算：写 `period_captains(period_id, player_id, seed_no, source, replaced_player_id)`（`seed_no` 按在任 4 席 MMR 升序 + 同分抽签重排，当期生效），并在 `period_acting_captains` 追加 `fill`/`evict` 审计事件。`drafting` 后只读。
- `idle` 可发车和撤回。4 席齐进入 `boarding`，此后即便满 20 人也可继续等待及排队。仅 `boarding` 可由两位在任者清车回 `idle`，清空队列、发车状态和当期席位，保留审计与递增的上车序号。
- `boarding` 退出由当前席位判定。`leave` 只供排队者下车，`jump` 只供在任话事人和前 16 位宝可梦跳车。两者均清除本人上车行（含顶班时保留的行）和本期发车意愿，立即按顺序补位。`undepart` 仅供发车前撤回或未在任候补单独撤回顶班意愿。候补因系统调位离任时恢复原序号。操作与当前席位冲突返回 409，禁止将下车静默升级为跳车。
- `boarding_events.action` 取 `board`、`leave`、`jump`。主动跳车留痕，选人前不写扣分、不写 `roster_changes`。`drafting` 起拒绝上述动作以及发车、撤回、清车。

### 2.1 同一版名单确认（P9.1）

1. `GET /api/period` 的 `period.id` 和 `period.draft_epoch` 标识当前期次与拟锁定名单版本。每位在任话事人点「锁定名单并开始选人」先看 4 位话事人、16 位宝可梦和单列的排队者。取消不计票。面板只读，用户核对期间不持有数据库锁。
2. 拟锁定名单按种子排列在任话事人，按上车顺序取前 16 位有效宝可梦。所有影响名单的写路径（含资格变化、顶班、恢复）在同一事务内比较前后名单。成员、顺序或在任种子变化时递增 `draft_epoch`，旧票只作审计。成员离开再回来也不能恢复旧票。仅排队区变化、重复点击或读取无需重排种子或变更版本。
3. `POST /api/period/start-draft` 必传打开面板时的 `{period_id, draft_epoch}`。缺参 400。PG 按赛季、期次顺序加行锁，SQLite 用 `BEGIN IMMEDIATE`。锁内复核赛季可写、期次、版本、`boarding`、在任权限和 4+16 个不同的有效身份。旧版或状态冲突 409，前端刷新并提示重新核对，不能静默换版重试。轮询发现换期或换版即作废旧面板。
4. `period_actions` 按 `(period_id, action, epoch, captain_id)` 去重，仅计本版在任者。1–3 票维持 `boarding`。第 4 票同一事务写 20 行 `period_roster`、4 行 `period_teams`、1 行 `draft_state`，以锁内实际启动时间初始化首手计时，转 `drafting`。任一步失败整笔回滚。并发清车、跳车或重复确认按锁内状态处理，禁止重复启动或重置计时。
5. SQLite 和 PostgreSQL 升级前备份。旧 `periods.status='closed'` 且尚未开选的期次回 `boarding`，保留队列、发车状态与历史审计，重算席位，移除该期预快照并作废旧票。旧 `boarding` 的开选票也须一次性作废。迁移幂等，已开选和已结算期次原样保留。旧 `close/reopen` 动作仅作历史记录，退役对应期次路由。投票关闭和首轮名单锁定各自独立。

## 3. 选人（`draft_state` / `draft_picks` / `draft_events`）

- `draft_picks`：每 `pick_no` 恰好一行**最终选人**；字段 `period_id, pick_no, round_no, team_id, captain_id, actor_id(NULL=自动归队), player_id, selection_mode('manual'|'auto_timeout'), sp, started_at_ms, ended_at_ms`；**无 `outcome` 列**；`UNIQUE(period_id, pick_no)`、`UNIQUE(period_id, player_id)`。
- `draft_events`：append-only，`seq` 递增，`kind IN ('timeout_swap','timeout_auto')`，记录 `pick_no, from_captain_id, to_captain_id, occurred_at_ms, detail`；超时换位不占 `draft_picks.pick_no`。
- 超时让位：把当前手与后面最近的、属于别的话事人的一手交换顺位（`pick_order` swap）；若后面全是自己的手 → 剩下的手连续自动归他（`selection_mode='auto_timeout'`，池中剩余按 SP 降序、同分昵称顺序逐手写入 `draft_picks` + `draft_events`）。每人恰好 4 手。
- 同一手连续超时：已在该手超时过的话事人不再接回该手，避免来回交换；若四位话事人都已在该手超时过，则**仅该手**按当前 owner 自动归队（`auto_timeout`, `detail.reason='all_captains_timeout'`），下一手按当前 `pick_order` 继续正常计时，不因四次连续超时自动完成整轮选人。
- 选人称号归属 = 该手 `draft_picks.captain_id`（当期在任席位，含顶班候补）；选人完成（`start_turn(17)`）时入账；比赛阶段成员集合/到阵只读 `period_roster` + `roster_changes`。

## 4. 缺人 / 替补 / 少打（`roster_changes`）

- 字段：`period_id, team_id, kind('substitute'|'less_one'|'no_show'), seq(每期单调), out_player_id, in_player_id, note, decided_by, created_at`。
- 状态机：原成员 `active→out` 一次；替补 `substitute_in→out` 一次；`in_player_id` 全期唯一（`WHERE in_player_id IS NOT NULL`）；`out_player_id` 唯一（`WHERE kind IN ('less_one','substitute')`）；不能重复/再入。
- 结算成员集合按 `roster_changes.seq` 回放，`created_at <= match.played_at` 的变更对未开打/当时场次生效；登记前已打完场次按当时集合保留。
- 替补 = 普通宝可梦身份（记宝可梦 track）。
- **`no_show` 与成员集合正交**：`drafting` 前的主动跳车记录在 `boarding_events`，释放车位并触发排队自动补位，不写比赛成员变更；到开始选人仍未出现的无通知放鸽子可记录为 `no_show`，不改 `members()`。`drafting` 后若要移除缺席者，必须另登记 `substitute`（`out_player_id`=缺席者、`in_player_id`=替补）或 `less_one`（`out_player_id`=缺席者）。四位话事人共同决定方案，运营只记录决定和审计。

## 5. 比赛结果与称号口径

- `period_matches.status IN ('pending','done','forfeit','void')`；`done`/`forfeit` 按录入 `winner_team` 结算；`void` 不产生任何事件。
- 判负（`forfeit`）与正常输赢同等结算：破阵/夺冠/击掌/拥泣/手刃/伏诛/一马当先/马失前蹄/黑马/下次一定/分有什么用？/旗鼓相当的对手 均照算。
- 夺冠 = 决赛胜方该场 `members(team, final)`。到阵 = 本期至少一场 `done`/`forfeit` 的 `members(team, m)` 含本人。
- 两个新称号的队伍总 SP 取选人完成时冻结的 `period_teams.team_sp`（替补/缺人不改）；奖励对象 = 该场 `members(team, m)` 中的宝可梦。
- 头马/自动马被少打或被替补换下时顺延到该场仍在 `members(team, m)` 的 `picked` 中第一个/最后一个，全无则不计。

## 6. 总榜与 track

- 总榜总分 = 话事人 track + 宝可梦 track；`board='captain'` 若 `player_id ∈ season_captains`，否则 `'pokemon'`；`once_mixed` 行 `board IS NULL`，读取时按是否话事人归 track；「临阵脱逃」`scope='both'`，`board` 按登记时身份。
- 普通宝可梦只开宝可梦 track；普通话事人只开话事人 track；候补话事人两条都开（平时宝可梦侧 + 顶班/递补当期话事人侧）。

## 7. 事件 key（幂等）

- 对局类：`p{period}:{title}:{player}:{match}`（变体如 `...:{counterpart}`）；
- 选人类：`p{period}:{title}:{captain}:{pick_no}` / `p{period}:{title}:{captain}`；
  - 「成对」如同一 `pick_no` 同时完成多对（如 3 人两两成对），第一对用基础 key，其余追加 `:{earlier_player_id}` 区分；
- 一次性：`once:{season}:{title}:{player}:{counterpart}`；
- 临阵脱逃：`s{season}:linzhentaotao:{player}`；
- `points_ledger.event_key UNIQUE`，重复结算 `ON CONFLICT DO NOTHING`。

## 8. API 约定

- 统一前缀 `/api/*`；`Cache-Control: private, no-store`。
- 错误体 `{"detail": "中文提示", "code": "..."}`；状态码 `400` 校验、`401` 未登录/未报名、`403` 无权限、`409` 状态冲突/重复（`code`：`state_conflict` / `stale_version` / `voided` / `already_settled`）。
  - 例外（按 dev-plan 接口表）：异议申诉 / 举报说明中「非本人」或重复/状态不允许的操作返回 `409 state_conflict`（而非 403），详情提示仍为中文。
- 写接口幂等；重复调用返回当前状态或 409，不重复生效。
- 健康检查 `GET /api/health` → `{"ok": true}`。

## 9. 安全与公开仓库

- 模型相关地址/模型名/密钥只从服务端环境变量读取（`VISION_*`）；仓库任何文件（代码/配置/文档/测试/提交说明）不得出现真实 URL、内部域名、内部模型名或 key。
- 公开接口不返回 `steam_friend_code`、微信昵称、session/口令、单向关系。
- 提交前跑 `python scripts/check_public_config.py` 与 `git diff --check`。
