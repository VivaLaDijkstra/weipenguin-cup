# 用户测试报告 · 被异议者 + 被举报者（选手01）

- 日期：2026-12-23；环境：`http://127.0.0.1:8102/`（status=score_public，24h 公示中）
- 方式：无头 Chrome CDP，1280×900；只读体验，仅通过 UI 提交 1 条举报说明和 1 条异议申诉（任务要求）。未改代码/配置/数据库。
- 测试副作用：`选手01` 的举报 #1 已置 `stated`、异议 #1 已置 `appealed`；异议 #2 保持未申诉可申诉；已裁决举报未动。

## 【用户类型/目标】
被异议者 + 被举报者（`选手01`）：登录后查清被举报/被异议了什么、谁提交的（预期看不到），提交说明与申诉，刷新后确认状态保留。

## 操作步骤（实际点击与提示文案）
1. **登录**：`/login` 输入 `选手01 / pw-123456` 点「登录」→ 跳转 `/me`，绿色提示「登录成功。」；导航「登录」变「退出」。登录页有「显示」密码按钮及「登录状态在浏览器中保持 7 天…」说明。cookie `player_session`：HttpOnly、SameSite=Lax、7 天持久；`document.cookie` 为空（正常）。截图 `01-login-page.png`、`02-after-login.png`。
2. **`/scoreboard` 提示卡片**（点导航「公示」）：截图 `03-scoreboard-top.png`、`04a-notice-report-pending-and-resolved.png`、`04b-notice-disputes.png`。
   - **「有人举报你（待核实）」**（1 条 pending_manual）：黄色提示「有人举报了你。举报人匿名（不显示举报人），举报内容仅你与运营可见；你可以在运营裁决前提交一次说明（可附截图）。」；类型「疑似小号 / 借号」+ 徽标「待人工核实」；「举报编号 #1 · 提交时间：2026年12月23日 18:00」；「举报说明：怀疑这是小号，上赛季分数和这个差距很大」；表单「我的说明（可选）」+ 提示「每条举报仅可提交一次说明；可附 jpg / png 截图，≤2MB。」+「截图（可选）」+ 按钮「提交说明」。初始无「已提交」文案。
   - **「关于你的举报（已裁决）」**：「其他违规」+「已驳回」；提交/裁决时间；「举报说明：之前提交的旧举报」；「处理方式：无」；「说明：证据不足，已驳回」；「未提交说明。」；无表单。
   - **「有人对你的分数提了异议」**（2 条）：
     - **异议 #2** 徽标「待人工复核」；备注「昵称看起来对不上，麻烦运营人工看看」；
     - **异议 #1** 徽标「待运营确认」；备注「截图显示他天梯是 5100，不是公示的分数」；
     - 两条均显示黄色提示「有人对你的分数提了异议（待确认）。你可以申诉一次（可附自己的天梯截图说明），申诉与原异议一并转人工复核。」+ 申诉表单（申诉说明可选 ≤200 字、自己的天梯截图可选 jpg/png ≤2MB、按钮「提交申诉」）。
   - **隐私检查：通过**。三张反馈卡片内无任何提交者身份信息；HTML 注释/属性/`<script>` 无举报人信息；`/api/scoreboard` 的 `report_against_me` / `score_disputes_against_me` 仅含 `report_id/pending/status/kind/note/时间/stated` 与 `dispute_id/status/note/时间/appealed/can_appeal`，不含 `submitted_by`/reporter/nickname。全页 `选手04` 仅 3 处：公开公示名单行、下方「分数异议」目标下拉、「举报」目标下拉（全量玩家，与举报来源无关）。页面加载仅请求 `/api/me`、`/api/scoreboard`、`/api/score-disputes/mine`。文案上举报卡片明说「举报人匿名（不显示举报人）」，**异议卡片未明说异议人匿名**（实际未泄露）。
3. **提交举报说明（pending_manual 举报 #1）**：填 `这是我的大号，可以核对战绩`，上传 `assets/screenshot.png`（1×1 PNG 70B，文件名显示 `screenshot.png`），点「提交说明」→ 无确认弹窗，按钮短暂「提交中…」→ `POST /api/player-reports/1/statement` 200 `{"ok":true,"id":1,"status":"pending_manual","stated_at":...}`；表单消失，出现绿色提示「你已提交说明。」，徽标仍「待人工核实」。截图 `05-statement-submitted.png`。
4. **提交 pending_confirm 异议 #1 申诉**：填 `截图里不是我，我的分数没变`，上传同一截图，点该条目「提交申诉」→ `POST /api/score-disputes/1/appeal` 200 `{"ok":true,"id":1,"status":"appealed"}`；表单消失，徽标变「已申诉 · 待人工复核」，绿色提示「你已提交申诉，等待人工复核。」；异议 #2 不受影响。截图 `06-appeal-submitted.png`。
5. **刷新 `/scoreboard`**：完整重新加载，登录态保持（导航「退出」）；举报 #1 显示「待人工核实」+「你已提交说明。」（表单不再出现）；异议 #1 显示「已申诉 · 待人工复核」+「你已提交申诉，等待人工复核。」（表单不再出现）；异议 #2 仍「待人工复核」+ 申诉表单（`#appeal-note-2` 存在）。API 复核：report `stated=true`；dispute #1 `status=appealed, appealed=true, can_appeal=false`；dispute #2 `appealed=false, can_appeal=true`。控制台无报错。截图 `07-after-reload-top.png`、`08-after-reload-disputes.png`、`09-after-reload-report.png`。
6. **pending_manual 异议可申诉性**：本构建中**不存在**不可申诉的 pending_manual 异议。异议 #2（pending_manual / 徽标「待人工复核」）同样显示完整申诉提示与表单，`can_appeal=true`，与 #1 一致；全页无「不可申诉」文案（前端该文案仅在非待处理状态分支）。后端对 `pending_confirm` 与 `pending_manual` 均返回可申诉；若产品预设仅 pending_confirm 可申诉，则与当前实现不一致，需确认。

## 实际结果
全流程一次通过、无阻塞、无报错、无隐私泄露；提交后刷新状态完整持久。

## 卡点 / 误解 / 报错
- **阻塞性问题：无**；**隐私泄露：无**。
- 困惑点/风险：
  1. **一次性操作 + 说明/截图全可选 + 无二次确认（风险最高）**：两项均可留空，后端也接受空 note+无图并将状态置 `stated`/`appealed`；误点一次即消耗唯一机会且不可撤回（未实际点空提交，由前后端校验逻辑确认）。
  2. **提交后无法回看自己提交的内容/附件**：仅显示「你已提交说明。」「你已提交申诉，等待人工复核。」，不显示原文、是否成功附截图、申诉时间；刷新后亦无。
  3. 异议 #2 徽标「待人工复核」但提示写「（待确认）」，措辞不一致。
  4. 已裁决举报「处理方式：无」略费解（真正信息在「说明：证据不足，已驳回」）。
  5. 异议卡片未明说「异议人匿名」（举报卡片有）。
  6. 登录后落在 `/me`，无任何待处理举报/异议提示，导航无角标；必须主动点「公示」，24h 窗口 + 一次性操作容易错过。
  7. 同页两个同名「提交申诉」按钮（靠条目分隔线区分）。
  8. 文件选择仅显示浏览器默认文件名，无缩略图/移除按钮/大小提示（上传本身成功）。

## 恢复路径
- 刷新或重新登录后从服务端恢复全部状态；无本地存储依赖。
- 误提交无法自助恢复：提交后无编辑/撤回/重提入口，页面也无反馈入口（仅登录页「忘记密码请联系运营重置」），只能联系运营。
- 提示入口集中在 `/scoreboard` 顶部三张卡片。

## 体验评分
**4 / 5**

## 改进建议（按严重度）
- **blocker**：无
- **major**：
  1. 一次性提交防误触：说明与截图均为空时禁用按钮或点击时二次确认（「仅可提交一次，提交后不可修改」）；后端可拒绝空提交并返回友好提示。
  2. 提交后回显自己提交的内容摘要（原文、是否附截图/缩略图、提交时间），刷新后仍可见。
- **minor**：
  3. 统一异议提示措辞（「待运营确认」/「待人工复核」），并像举报卡片一样明确异议人匿名。
  4. 隐藏或改写已裁决举报的「处理方式：无」。
  5. `/me` 或导航对有待处理举报/异议的用户加提示入口（含数量 + 跳转）。
  6. 「提交申诉」按钮带异议编号或加强条目分隔。
  7. 文件选择后显示缩略图/文件名/大小/移除；提交后显示「已附截图」。
  8. 确认 pending_manual 是否应可申诉，收敛后端 `can_appeal` 与前端文案。

## 截图文件清单（绝对路径）
`user-test/target-disputee/` 下：
- `01-login-page.png`（/login 初始页）
- `02-after-login.png`（登录后 /me，「登录成功。」、导航「退出」）
- `03-scoreboard-top.png`（/scoreboard 顶部与举报待核实卡片）
- `03-scoreboard-initial.png`（同 03-top，初次探测截图）
- `04a-notice-report-pending-and-resolved.png`（举报待核实 + 已裁决举报）
- `04b-notice-disputes.png`（分数异议 #2/#1 及申诉表单）
- `05-statement-submitted.png`（说明提交后「你已提交说明。」）
- `06-appeal-submitted.png`（异议 #1 已申诉状态）
- `07-after-reload-top.png`（刷新后顶部）
- `08-after-reload-disputes.png`（刷新后异议卡片）
- `09-after-reload-report.png`（刷新后举报卡片）
- 脚本：`step1-login.mjs`、`step2-inspect.mjs`、`step2b-inspect-dom.mjs`、`step2-detail.mjs`、`step3-5-submit-reload.mjs`、`step6-network-and-final.mjs`

（`report.md` 因 harness 禁止子代理写报告类 md 文件而未能落盘，内容即本回复。）
