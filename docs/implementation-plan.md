# Astra · 微企鹅杯 S1 从零开发计划

## 0. 使用前提

本计划以 `main` 上的 `docs/requirements.md`、`docs/dev-plan.md`、`docs/proposal.md`、`docs/memo.md`、`docs/honors.md` 为产品来源，不读取 `impl` 或其他实现分支。

在开始并行开发前，先把 `/tmp/astra-dev-review.md` 中的 P0 契约问题修回文档，尤其是：

- `draft_picks` 的最终选人记录与超时让位事件分离，自动归队必须进入队伍成员集合。
- 删除未定义的 `period_proxies`，统一用 `roster_changes` 表达替补/少打。
- 正式定义当期顶班快照表和开始选人冻结名单的生命周期。
- 统一“有效报名者”“有效候选人”“当期在任话事人”的查询口径。
- 统一 `pytest` 入口，补齐 TC-18（文档已补）。

> **2026-12-23 更新**：上述 P0 契约问题已回填文档（见 dev-plan §2.2/§2.3/§5.2/§5.5/§5.6.1、requirements §4/§8/§13/§14）。可直接进入 Phase 0。

这些契约完成后，CC 才开始写业务代码。所有任务都从 `dev` 分支的独立 worktree 开始，不把本地旧仓库历史合入公开分支。

## 1. 共享工程约定

### 1.1 技术栈

- 后端使用 FastAPI、SQLAlchemy 2 的 `Connection` 和参数化原生 SQL。
- 数据库同时支持 SQLite 和 Neon PostgreSQL。所有新表都维护 SQLite schema、PostgreSQL schema 和迁移脚本。
- 前端使用 Vite + 原生 JavaScript，保留现有 SPA 入口，不引入前端框架。
- Vercel 负责静态资源和 FastAPI Function。状态推进依赖请求内惰性处理，不使用后台定时器、WebSocket 或 SSE。
- 时间使用 UTC 数据库时间和 epoch 毫秒倒计时。生产不注入测试时钟或测试随机源。

### 1.2 公开仓库约束

- 模型供应商、服务地址、模型名和密钥只从服务端环境变量读取。代码、配置、文档、测试、提交说明和检查规则都不能写入真实值。
- 视觉审核配置只允许通过 `VISION_*` 环境变量读取。测试使用虚构域名和模拟响应。
- 不把截图、好友代码、微信昵称、邀请码、session token、运营口令写入公开接口、日志或审计 payload。
- 首次使用仓库时执行 `git config --local core.hooksPath .githooks`。每次提交前运行 `python scripts/check_public_config.py`，只报告可疑位置，不在消息里复述敏感原文。

### 1.3 领域契约冻结

在 Phase 0 产出一份 `docs/implementation-contract.md` 或等价的契约文件，包含以下不可各自解释的定义：

- `eligible_registered_players(season)`
- `eligible_captain_candidates(season)`
- `active_period_players(period)`
- `acting_captains(period)`
- `members(team, match)`
- `draft_picks` 最终结果和 `draft_events` 超时事件
- `forfeit`、`void`、`no_show`、`substitute`、`less_one` 的结算边界
- `period_captains`、`period_roster`、`period_teams` 的创建和重建时机

所有 agent 只能依赖这个契约。契约改变必须由集成负责人审阅后再改，不能由单个 agent 在自己的分支中隐式改变。

## 2. 里程碑总览

| Phase | 目标 | 主要依赖 | 里程碑 DoD |
|---|---|---|---|
| P0 | 工程骨架、跨库 schema、共享领域契约 | 无 | 新库/升级库可启动，22 条 title seed 可读，健康检查和 CI 通过 |
| P1 | 报名、公示、关系解析、投票与候补排名 | P0 | 能完成报名、公示锁定、投票、边界裁决，生成完整 1..N 排名 |
| P2 | 每期名单、候补顶班、开始选人冻结、正式选人状态机 | P0、P1 的玩家/话事人查询 | 能完成 4/4 发车、16 人上车、顶班冻结/恢复、16 手选人和超时让位 |
| P3 | 配对、比赛录入、缺人/替补/少打、判负 | P2 的 period/draft 快照 | 能生成三套配对、录入半决赛/决赛、完成 forfeit/void 和成员集合回放 |
| P4 | 22 称号、流水、总榜、恩怨板、暂定战报 | P3 | 结算幂等，所有称号按冻结数据和场次成员集合计算，总榜和按期筛选正确 |
| P5 | 荣誉、运营台补齐、前端整合、部署验收 | P1–P4 | 运营可从初始化到结算完成一季，移动端走查、隐私检查、Preview/Production 部署通过 |

每个 phase 合入前都要完成单元测试、相关集成测试、**用户测试（§12.3）**、文档契约检查和公开仓库检查。没有通过 DoD 的分支不进入下一 phase。

## 3. Phase 0：骨架与数据库闭环

### P0-A 仓库骨架和应用入口

- **任务**：创建 `app/main.py`、配置加载、数据库连接、错误响应、`/api/health`，建立 `frontend/` Vite 入口和基础 `vercel.json`。
- **依赖**：无。
- **文件边界**：`app/main.py`、`app/config.py`、`app/db.py`、`frontend/src/main.js`、`vercel.json`。
- **验收**：本地启动成功，`/api/health` 返回 `{ok:true}`，SPA 路由能回退到 `index.html`。
- **并行度**：低。该任务先落地，其他 agent 只读取契约，不改入口文件。

### P0-B 跨库 schema 和迁移

- **任务**：完整定义新表、外键、约束、索引、SQLite/PG 类型差异和迁移顺序。
- **依赖**：P0-A 的数据库配置。
- **文件边界**：`db/schema.sql`、`db/schema.postgres.sql`、`db/migrations/2026-12-s1.sql`、`scripts/migrate_s1.py`。
- **必须包含**：`players` 新字段、`seasons`、关系表、投票表、当期在任话事人快照表、`periods`、`period_actions`、`period_captain_presence`、`boardings`、`period_roster`、`period_teams`、`draft_state`、`draft_picks`、`draft_events`、配对/比赛表、`roster_changes`、`title_defs`、`points_ledger`、`settlements`、`encounters`、审计、会话、异议和举报表。
- **验收**：新 SQLite、新 PG、旧 SQLite 升级、旧 PG 升级四条路径都能建库。外键、部分唯一索引、时间格式和 `PRAGMA foreign_keys=ON` 均有测试。
- **并行度**：低。schema 契约冻结前不允许业务 agent 自行加表。

### P0-C 领域纯函数与共享查询契约

- **任务**：实现不依赖 HTTP 的纯函数和查询接口。包括 `sp()`、蛇形顺序、关系解析、有效报名/候选查询、成员集合、事件 key 生成、track 归属。
- **依赖**：P0-B。
- **文件边界**：`app/services/relations.py`、`app/services/scoring.py` 的纯函数部分、`app/services/queries.py`、`app/clock.py`、`app/rng.py`。
- **验收**：覆盖 half-up、候补/匿名化过滤、单向/双向/混填、同分抽签可复现、members 回放和一次性混填归属。
- **并行度**：中。可与 P0-D 并行，但不要同时修改 schema 文件。

### P0-D 测试夹具、CI 和公开检查

- **任务**：建立测试数据库 fixture、虚构玩家/关系/赛季数据、固定测试时钟和随机源、后端/前端测试命令、CI 检查。
- **依赖**：P0-B；可先使用契约中的表名。
- **文件边界**：`tests/conftest.py` 或等价 fixture、`tests/fixtures/`、`.github/workflows/`、`.githooks/`、`pyproject.toml` 或测试配置。
- **验收**：一条命令运行后端测试、一条命令运行前端测试、一条命令运行公开配置检查。测试数据不包含真实地址、模型名或 key。
- **并行度**：中。

**P0 DoD**

- 新库和升级库都能启动。
- `title_defs` 正确写入 22 条定稿称号。
- 纯函数和 schema smoke test 通过。
- CI 阻止真实敏感配置进入提交。
- 形成后续 agent 必须遵守的 API/schema 契约。

## 4. Phase 1：报名、公示、关系和投票

### P1-A 报名、登录和玩家资料

- **任务**：邀请码门槛、密码哈希、玩家 session、报名表、允许变更的资料字段、公开/私密字段白名单。
- **依赖**：P0-B、P0-C。
- **文件边界**：`app/routers/pages.py`、`app/routers/season.py`、`app/session.py`、玩家资料 service、`frontend/src/signup.*`、`frontend/src/login.*`、`frontend/src/me.*`。
- **验收**：TC-01–03、TC-38；公开接口不返回好友代码、微信昵称或密码材料。
- **并行度**：中。前端表单和后端 API 可以分 agent，先冻结 JSON 字段。

### P1-B 公示、分数异议、举报和匿名化

- **任务**：公示阶段、24 小时惰性锁定、MMR 更正、异议/申诉、举报/说明、运营裁决和匿名化。
- **依赖**：P1-A、P0-B。
- **文件边界**：`app/routers/season.py`、`app/routers/ops.py` 的公示部分、`app/services/vision.py`、`app/services/audit.py`、`frontend/src/scoreboard.*`、`frontend/src/ops.*` 公示模块。
- **验收**：TC-04、TC-31、TC-37、TC-40；视觉服务不可用时转人工；图片只进 DB BLOB，不生成公开 URL。
- **并行度**：中。

### P1-C 关系解析和公开关系板

- **任务**：报名关系暂存、首轮名单锁定和后续新报名者首次参赛前解析、双向成立、混填按宿敌、单向不公开，提供恩怨板读取纯函数。
- **依赖**：P1-A、P0-C。
- **文件边界**：`app/services/relations.py`、`app/routers/bracket.py` 的关系读接口、关系测试。
- **验收**：TC-01、TC-21、TC-36；重复昵称、未报名目标和匿名化目标都有确定结果。
- **并行度**：中。

### P1-D 投票和候补完整排名

- **任务**：候选集、0–4 票整张覆盖、实时公开、边界并列裁决、抽签记录、完整排名、候补第 5/6 名派生。
- **依赖**：P1-A、P1-C、P0-C。
- **文件边界**：`app/services/season.py`、`app/routers/season.py` 的 vote 路由、`frontend/src/vote.*`。
- **验收**：TC-05–07、TC-06 的多席位并列、候补完整 ranking 可复核。投票关闭和改票互斥且幂等。
- **并行度**：中。投票后端和页面可并行，均不得自行改候选查询。

**P1 DoD**

- 能从空库完成报名、公示、锁分、关系解析、投票、候补排序。
- 运营可看到审计和异议状态。
- 公开响应字段经过隐私测试。
- `season_captains` 只记录正式 4 席，候补来源于同一份完整 ranking，后续顶班使用同一契约。

## 5. Phase 2：每期名单和选人

### P2-A 每期名单状态机和候补顶班

- **任务**：`depart/undepart/board/leave/jump/clear/start-draft`，在任 4 席计算，正式优先、候补顺位补位，候补车位冻结/恢复，当期种子快照；`start_draft` 同时承担最终确认和名单冻结。
- **依赖**：P1-D、P0-B、P0-C。
- **文件边界**：`app/services/period.py`、`app/routers/period.py`、每期名单相关 schema 适配、`frontend/src/period.*`。
- **验收**：TC-08–11、TC-26、TC-41、TC-44–47。必须验证 `boarding` 中普通跳车和排队补位无需额外审批，只有 `start_draft` 写入冻结快照，最终确认面板展示并锁定当时的 20 人。
- **并行度**：低到中。该任务是选人和比赛的核心依赖，先合入。

### P2-B 选人状态机

- **任务**：创建队伍、读取当期话事人种子、16 手蛇形、60 秒宽限、超时让位、最后连续自动归队、版本和行锁。
- **依赖**：P2-A、P0-C。
- **文件边界**：`app/services/draft.py`、`app/routers/draft.py`、`frontend/src/draft.*`。
- **关键实现约定**：
  - `draft_picks` 一行代表一个最终 pick（**无 `outcome` 列**）；`selection_mode` 标记 `manual` / `auto_timeout`（自动归队 `actor_id` 为 NULL）。
  - 超时让位写 `draft_events`，不占用 `draft_picks.pick_no`。
  - 自动归队的最终 pick 仍进入 `draft_picks`，`selection_mode='auto_timeout'`。
  - `draft_state.pick_order` 保存让位后的最终顺序，`draft_events` 保存变更原因。
- **验收**：TC-12–19、TC-26、TC-27；多人长时间不访问时，下一次请求能按固定 `void_at` 顺序补完所有超时。
- **并行度**：中。服务端状态机先于页面合入，前端只消费冻结 API。

### P2-C 选人称号预结算

- **任务**：在 16 手完成时即时写入选人类称号，包含懦夫、拖家带口、成对、没赢过、世纪特么大和解，保证 event key 幂等。
- **依赖**：P2-B、P0-C。
- **文件边界**：`app/services/scoring.py` 的 draft 事件部分、选人完成事务。
- **验收**：TC-22，特别测试自动归队、最后一手和重复请求。
- **并行度**：低。与 P2-B 紧耦合，最好由同一 agent 完成或由集成负责人统一合入。

**P2 DoD**

- 4/4 发车、2/4 清车、同版 4/4 开始选人的计数和 epoch 行为稳定。
- 顶班候补拥有当期操作权限，正式话事人回来能按规则挤出候补并恢复车位。
- 开始选人时写入的 period_roster 是选人唯一数据源；最终确认和名单冻结合并在 `start_draft`，不再提供独立关车门动作。
- 16 手中人工、让位、自动归队三种结果都能重放，所有人恰好 4 手。
- 选人类称号不依赖后续比赛结算。

## 6. Phase 3：配对、比赛和缺人（drafting 后）

### P3-A BT 配对和比赛图

- **任务**：三套半决赛方案、Fraction 精确期望、抽签、比赛树、半决赛胜者回填决赛。
- **依赖**：P2-B、P2-C。
- **文件边界**：`app/services/bracket.py` 或 `scoring.py` 的配对模块、`app/routers/bracket.py`、`frontend/src/bracket.*`。
- **验收**：TC-20、TC-29、TC-36。三方案都展示，完全并列写入随机结果，半决赛 `void` 不回填决赛，修改半决赛需先将非 pending 决赛改回 pending。
- **并行度**：中。算法纯函数和页面可并行。

### P3-B 比赛结果录入和 forfeit/void

- **任务**：运营结果录入、`played_at` 解析/范围校验、半决赛和决赛状态机、审计。
- **依赖**：P3-A、P0-B。
- **文件边界**：`app/routers/ops.py` 比赛部分、比赛 service、运营台结果页面。
- **验收**：TC-23、TC-29、TC-30。`done/forfeit` 必须有 winner，`void` 不参与结算，结算后所有结果修改拒绝。

### P3-C 缺人、替补、少打和放鸽子

- **任务**：逐人 `roster_changes`、生效时间、成员集合回放、no-show 记录、选人开始后话事人放鸽子的惩罚流水。
- **依赖**：P2-A、P3-B、P0-C。
- **文件边界**：`app/services/roster_changes.py`、`app/routers/ops.py`、成员集合和结算 fixtures。
- **验收**：TC-27、TC-28、TC-34、TC-43。替补是普通宝可梦，少打/被替换者从登记时间起不拿后续场次称号，登记前已完成场次不追溯；no-show 不改变成员集合。
- **并行度**：中。必须先冻结 `members(team, match)` 纯函数，再接比赛结算。

**P3 DoD**

- 三套配对和比赛树在真实快照上可运行。
- 结果录入可处理正常胜、判负、void 和重赛。
- 缺人规则能够补位、少打或录入 forfeit，不需要临时人工改库。
- `played_at`、替补登记时间和成员集合的回放结果确定且可审计。

## 7. Phase 4：称号结算、总榜和战报

### P4-A 22 称号结算器

- **任务**：实现比赛类称号、成员集合、到阵、冠军、恩怨/羁绊、头马/自动马顺延、一次性混填、forfeit 口径和 `points_ledger` 幂等写入。
- **依赖**：P3-B、P3-C、P2-C、P0-C。
- **文件边界**：`app/services/scoring.py`、`app/services/settlement.py`、`title_defs` seed。
- **验收**：TC-21–24、TC-28–30、所有标题单元测试。`void` 不产生任何事件，`forfeit` 使用录入胜者和同一场 members 集合。

### P4-B 总榜、track 和恩怨板

- **任务**：总分聚合、话事人/宝可梦 track、小计、按期筛选、同分同名次、成立恩怨和 encounter 聚合。
- **依赖**：P4-A、P1-C。
- **文件边界**：`app/routers/standings.py`、`app/routers/bracket.py` 的恩怨读取、`frontend/src/standings.*`、`frontend/src/grudges.*`。
- **验收**：TC-24、TC-33、TC-36。一次性混填流水按筛选规则并入，未成立单向关系永远不公开。

### P4-C 暂定总榜和单局战报

- **任务**：比赛结果录入后只读计算暂定对局增量，不写正式流水，固定按半决赛 A、半决赛 B、决赛顺序生成战报。
- **依赖**：P4-A、P4-B、P3-B。
- **文件边界**：`app/services/reporting.py`、`app/routers/reports.py`、`frontend/src/report.*`。
- **验收**：TC-39；结果更正/重赛撤销失效战报，切换正式榜时不重复入账。

**P4 DoD**

- 一期从比赛结果到结算快照可重复运行且不重复加分。
- 22 个称号都有至少一条正例、边界例和幂等测试。
- 总榜、track 明细、按期筛选、恩怨板和单局战报使用同一结算来源。
- 结算快照足以离线重放和审计。

## 8. Phase 5：荣誉、运营台整合、前端和部署

### P5-A 荣誉和名人堂

- **任务**：按 `docs/honors.md` 实现流动荣誉、并列和跳位、当期 MVP、复仇者、赛季名人堂、`ended_early` 展示。
- **依赖**：P4-B、P4-C。
- **文件边界**：`app/services/honors.py`、`app/routers/honors.py`、`frontend/src/honors.*`。
- **验收**：FR-13、TC-39；第一期空榜、并列共享、负分登顶、提前结束标识都正确。

### P5-B 运营台闭环

- **任务**：OPS 登录/限速/登出全部、赛季 init、阶段推进、投票、候补递补、异议/举报、每期名单、drafting 后替补、结果、结算、审计。
- **依赖**：P1-B、P1-D、P2-A、P3-B、P4-A。
- **文件边界**：`app/routers/ops.py`、`app/services/audit.py`、`frontend/src/ops.*`。
- **验收**：所有运营 API 的鉴权、幂等和审计通过。能从空库初始化 S1 并完整走到 `finished` 或 `ended_early`。

### P5-C 前端整合和移动端走查

- **任务**：统一导航、路由回退、轮询、服务端时钟、权限按钮、错误提示、固定声明、深色模式和微信内置浏览器布局。
- **依赖**：各 API 契约稳定，P1–P5 后端接口可用。
- **文件边界**：`frontend/src/`、`index.html`、`public/`、`vercel.json`。
- **验收**：TC-25、无障碍触控目标、隐藏页面暂停轮询、重试不重复写入。

### P5-D 部署、迁移和公开检查

- **任务**：Preview/Neon Preview 建库，跑 SQLite/PG 全套测试，部署 Vercel Preview，手机走查，Production 初始化和环境变量检查。
- **依赖**：全部前置 DoD。
- **文件边界**：`vercel.json`、部署说明、CI 配置、迁移脚本。
- **验收**：健康检查、数据库迁移、静态资源、API、cookie、CSP、公开配置检查全部通过。生产只使用环境变量，不在仓库留下真实配置。

**P5 DoD**

- 运营从报名到结算可以不直接改数据库完成一整季。
- SQLite 和 Neon PG 走同一业务测试集。
- 移动端主流程完成手工走查。
- `git diff --cached` 检查、`python scripts/check_public_config.py`、后端测试、前端测试和部署 smoke test 全通过。

## 9. Multi-agent 并行策略

### 9.1 角色分工

建议 CC 作为集成负责人，启动 4–6 个 subagent，但每个 agent 只拿一个清晰的文件边界：

1. **Schema/基础设施 agent**：P0-A、P0-B、P0-D。只改 `app/db.py`、`app/config.py`、`db/`、`scripts/`、测试 fixture 和 CI。
2. **报名/公示/投票 agent**：P1-A、P1-B、P1-C、P1-D 的后端。只改 `app/routers/season.py`、`app/services/relations.py`、玩家 session 相关文件和对应后端测试。
3. **每期名单/候补/选人 agent**：P2-A、P2-B、P2-C。只改 `period.py`、`draft.py`、对应 routers 和状态机测试。
4. **比赛/结算 agent**：P3-A、P3-B、P3-C、P4-A。只改 bracket、roster changes、scoring、settlement 和对应测试。该 agent 必须等 P2 契约合入后启动。
5. **前端 agent**：按页面切分为报名/投票、本期名单/选人、对阵/榜单/荣誉三个小任务。页面 agent 不改后端 service，不改 schema。
6. **运营/部署 agent**：P5-B、P5-D，等所有 API 契约稳定后开始。只改 ops router/page、部署配置和 smoke test。

### 9.2 可并行和合入顺序

- **可并行**：P0-C 与 P0-D；P1-A 前端与后端；P1-B 与 P1-C；P1-D 的页面与后端；P3-A 的算法与页面；P4-B 与 P4-C 的读模型页面。
- **不可并行或必须顺序**：schema → 共享查询/纯函数 → 每期名单状态机 → 选人状态机 → 比赛/缺人 → 结算 → 荣誉/部署。
- **合入顺序**：P0 基础设施 → P1 领域入口 → P2 状态机 → P3 比赛 → P4 结算 → P5 运营/前端/部署。
- 每次合入只允许一个 agent 修改同一核心文件。冲突由 CC 在集成分支解决，不让 agent 互相覆盖。

### 9.3 每个 agent 的输入、输出和 DoD

**输入**

- 当前已合入的主分支。
- `implementation-contract`、相关 FR/TC 列表、明确文件边界。
- 固定测试夹具和 dummy 配置。

**输出**

- 一个小分支或 worktree。
- 代码、测试、必要的迁移/文案。
- 变更说明、依赖、未决问题、测试命令和结果。
- 不含真实敏感值的提交。

**DoD**

- 任务范围内的单元/集成测试通过。
- 不改未授权的 schema/API 契约。
- 不写模型真实配置、内部 URL、key 或隐私字段。
- 运行 `git diff --check` 和公开配置检查。
- 给集成负责人一份可 cherry-pick 的提交，或明确说明为什么不能独立合入。

### 9.4 集成负责人职责

CC 每合入一个 agent 都要：

1. 先审 diff，再跑该 agent 的测试。
2. 跑共享领域测试和 schema smoke test。
3. 解决契约冲突，必要时回退整个 agent 分支，不在生产分支上手工拼接半成品。
4. 在每个 phase 结束打一个可回滚 tag 或保留明确的集成提交。
5. 发现契约变化时先改文档和契约测试，再通知其他 agent rebase，不能默默改变 API。

## 10. API 契约清单

首批冻结以下接口。请求字段、响应字段、错误码和权限必须先写成 JSON 示例或 OpenAPI 片段，再允许前端并行。

### 10.1 玩家公开/登录

- `POST /api/invite`
- `POST /api/signup`
- `POST /api/login`
- `POST /api/logout`
- `GET/PUT /api/me`
- `GET /api/home`
- `GET /api/season`
- `GET /api/scoreboard`
- `POST/GET /api/score-disputes`
- `POST /api/score-disputes/{id}/appeal`
- `POST/GET /api/player-reports`
- `POST /api/player-reports/{id}/statement`

### 10.2 投票和期流程

- `GET/PUT /api/vote`
- `GET /api/period`
- `POST /api/period/depart`
- `POST /api/period/undepart`
- `POST /api/period/board`
- `POST /api/period/leave`（排队退出）
- `POST /api/period/jump`（已占席本人）
- `POST /api/period/clear`
- `POST /api/period/start-draft`（必传 `{period_id, draft_epoch}`）
- `GET /api/draft`
- `POST /api/draft/pick`

### 10.3 对阵、榜单和运营

- `GET /api/bracket`
- `GET /api/standings`
- `GET /api/grudges`
- `GET /api/honors`
- `GET /api/reports/{match_id}`
- `POST /api/ops/login`、`logout`、`logout-all`
- `POST /api/ops/season/init`、阶段控制、投票控制、候补递补
- `POST /api/ops/periods/{id}/roster-change`
- `POST /api/ops/periods/{id}/no-show`（仅 drafting 后缺席记录；drafting 前主动跳车由玩家动作记录）
- `POST /api/ops/matches/{id}/result`
- `POST /api/ops/periods/{id}/settle`
- `GET /api/ops/state`、`audit`、异议/举报列表和处理

所有写接口统一返回 `{ok, data, request_id?}` 或 `{detail, code}`，409 细分 `state_conflict`、`stale_version`、`voided`、`already_settled`。重复请求必须返回同一状态或无副作用的幂等结果。

## 11. 关键 schema 和 seed 决定

### 11.1 领域表关系

- `players` 是报名身份，`season_captains` 是赛季正式话事人历史。
- `captain_vote_rounds.result` 保存完整 ranking，候补第 5/6 名从同一结果派生。
- `period_captains` 保存当期在任 4 席和种子，是顶班/递补后当期权限与比赛成员的唯一来源。
- `period_roster` 保存开始选人时 20 人冻结快照，包含角色、MMR、SP 和当期席位；`start_draft` 是最终确认与冻结入口。
- `period_teams` 在 `start_draft` 从当期快照创建，之后只读。
- `draft_picks` 保存最终 16 个 pick，`draft_events` 保存超时让位和自动推进原因。
- `roster_changes` 是成员集合的事件来源。每条替补/少打记录必须有生效时间、顺序、操作者和审计 payload。
- `period_matches` 保存比赛树和结果，`settlements` 保存计算快照，`points_ledger` 保存可追溯事件。

### 11.2 22 条 `title_defs`

seed 必须按 `requirements.md` FR-8.2 的 1–22 条生成，至少包含：code、中文名、points、scope、timing、sort_no、description。seed 在 SQLite 和 PG 中同值，重复执行不重复插入，不在运行时私自改分。

### 11.3 测试夹具

固定提供以下 fixture：

- 20 名基础报名者、4 名正式话事人候选、2 名候补、额外排队宝可梦。
- 同盟双向、宿敌双向、混填、单向和未报名目标。
- 同 MMR 的候选人和宝可梦，用于抽签稳定性测试。
- 顶班候补已经在前 16、候补不在前 16、正式话事人回来挤出候补。
- 四队正常比赛、判负、void、少打、替补和多次成员变更。
- 选人正常、单次超时、连续超时、最后连续自动归队。
- 22 个称号的最小正例、边界反例、重复 settle。
- 匿名化、候选排除、公示锁定、异议/举报、OPS 限速。

## 11.5 P9.1 参与模型修订

本阶段以 2026-12-30 规则修订为准，先改契约和测试，再改服务层与页面。

- 报名持续开放，报名身份与本期参加状态分离。新报名者可以参加尚未开始选人的期次，投票和候选资格以首轮快照为准。
- `boarding` 满员可继续等待。排队退出为下车，实际占席后离开为跳车，系统自动补位，无排队时新报名者可直接上车。
- 话事人跳车统一复用同一玩家动作，系统按正式话事人优先、候补顺位自动重算当期在任 4 席。
- 前端先展示 4+16 和单列排队者，取消不计票。确认绑定期次和 `draft_epoch`，名单换人或换序作废旧票及旧面板。队尾单独变化不重置。第 4 票同一事务写 20 行 `period_roster`、4 队、1 份 `draft_state` 并启动首手。
- 按实现契约 §2.1 迁移 SQLite/PG。旧 `closed` 未开选期回 `boarding`，保留发车和排队，作废预快照与旧确认。退役期次关门和开门路由。
- `drafting` 后的缺人由四位话事人商定补位、少打或弃权，运营只录入决定和审计，不拥有裁决权。

**文件边界**：`docs/*` 契约先行；随后修改 SQLite/PG schema、迁移和期次动作约束、`app/services/period.py`、`app/services/roster_changes.py`、对应 routers、前端 period/signup 页面及测试。

**DoD**：验收 TC-08–11、TC-26、TC-44–47，含跨版本确认、并发最后一票与跳车/清车、重复迁移。后端覆盖 20 人准备完成后主动跳车自动补位、无排队时新报名者上车、话事人跳车席位重算、`start_draft` 最终确认与冻结、`drafting` 后跳车拒绝和四位话事人协商登记；前端覆盖动作词、最终确认面板和阶段入口；文档、SQLite/PG schema、迁移和测试夹具一致。

## 12. 验证、风险和回滚

### 12.1 验证命令

后端统一 `python -m pytest`，前端统一 `npm test --prefix frontend`（已在 dev-plan §8 固定，不混用 unittest 入口）。

每个 phase 至少运行：

```text
python -m pytest
npm test --prefix frontend
python scripts/check_public_config.py
```

部署前额外运行 SQLite/PG 两套 schema smoke test、API 集成测试、移动端手工流程和 Vercel Preview smoke test。

### 12.2 风险与回滚点

- **schema 设计错误**：P0-B 合入前不启动业务 agent。回滚到上一个 schema commit，不在已迁移生产库上直接删列。
- **顶班快照错乱**。开始选人前按实时名单重算，满足清车条件可重新发车。启动事务校验失败整体回滚。已开始选人的期次保留快照与审计，按 FR-7.5 处理实际缺人。
- **选人状态机错误**：保留 `draft_events` 和 `draft_picks`，用固定时钟重放；回滚到 P2 合入点，重新开启未结算期。
- **成员集合/结算错误**：结算前只读预演，正式流水由单事务写入。发现问题时禁止改已 settled 数据，使用 P2 冲正/重算流程或回滚未结算期。
- **隐私检查失败**：阻止合入和推送，清除工作树中的可疑内容后重新跑检查。不要把敏感字符串复制到聊天、提交说明或测试日志。
- **Vercel/PG 差异**：Preview 先跑完整 PG 集成测试，失败时回滚部署，不把 SQLite 通过当作 PG 通过。

### 12.3 用户测试（每个 phase 结束前必做）

测试不只有单元/集成测试：每个 phase 结束时，由 CC 派多个 subagent **模拟不同类型的用户**，给每个 subagent 一个具体目标（「我想完成 X」），让它在实际页面上（桌面 + 手机微信视口）交互并按目标走流程，返回体验报告。

**用户类型（每 phase 至少覆盖对应流程的主要类型）**
- 新报名者（填 MMR/Steam 好友代码、填战友宿敌、改资料、看公示/提异议）
- 被异议者 / 举报者 / 被举报者（提示可见性、申诉/说明）
- 正式话事人（发车、锁定名单并开始选人、选人点卡、超时、查看对手关系提示）
- 候补话事人（平时当宝可梦；点发车、补位、被正式挤出、车位冻结/恢复）
- 普通宝可梦（上车/下车、排队、看名单、看自己积分/称号）
- 运营（组委会：开/锁定首轮名单、投票、录结果、登记 drafting 后替补/缺人/放鸽子、结算、审计）
- 迟到 / 放鸽子 / 掉线者 / 围观游客 / 手机微信用户
- 赛季末查看者（总榜、荣誉、名人堂、战报、个人卡）

**执行方式**
- 每个 subagent 拿到：用户类型 + 目标 + 入口 URL + 本轮 phase 的验收范围；不得修改代码/数据（只读体验，必要时用运营台合法操作）。
- subagent **必须实际打开页面、点按钮、读提示/报错**（必要时截图/记录 DOM 文案），不能只看代码猜测体验。
- 输出格式：`【用户类型/目标】→ 操作步骤 → 实际结果 → 卡点/误解/报错（页面/按钮名）→ 恢复路径 → 体验评分（1–5）→ 改进建议`。
- CC 汇总成 `docs/user-test-reports/phase-N.md`（或等价清单），将「体验/可用性/文案错误」问题回填 issue 清单；影响流程的列为该 phase 的阻塞项，文案/体验类至少当 phase 内修复或记录 TODO。
- 用户测试发现的问题修复后，下一 phase 开始前复测一遍关键路径。

**验收**
- 每个 phase DoD 包含「本 phase 主要用户类型的用户测试已完成，报告已归档，阻塞问题已清零」。
- P5 结束前覆盖全部用户类型的完整一季走查（含手机微信内置浏览器）。
- 用户测试报告不含真实个人信息/敏感配置。

## 13. 最终发布 Definition of Done

- 文档契约和实现一致，所有 P0 复核项已经回填并通过契约测试。
- 新库、升级库、SQLite、Neon PG 均能从初始化到 S1 结算。
- 报名、公示、投票、候补、本期名单、选人、配对、比赛、缺人、结算、总榜、荣誉和运营审计全部可走通。
- 22 条称号均有实现和测试，积分流水可回放，重复请求不重复加分。
- 公开接口没有好友代码、微信昵称、邀请码、token、口令、单向关系或模型敏感配置。
- 前端通过移动端走查，超时倒计时以服务器时间为准。
- 后端、前端、公开配置检查、SQLite/PG smoke test 和 Preview 部署全部通过。
- 每个 phase 的用户测试报告已归档，体验/可用性问题闭环。
- 提交前检查暂存差异，核对远端、分支和全部待推送提交，确认没有合入本地旧仓库历史。
