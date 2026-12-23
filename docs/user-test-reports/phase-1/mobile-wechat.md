# 微企鹅杯 S1 · Phase 1 用户测试报告（手机微信浏览器 / 新报名者）

## 【用户类型 / 目标】
- 类型：手机微信内置浏览器用户（新报名者），390×844 移动视口（DPR 3，iPhone UA；另以 MicroMessenger UA 复测首页/报名页），单手操作。
- 目标：点群友链接→手机报名→报错看得清→提交后能找到自己的资料并修改→顺手退出。
- 环境：`http://127.0.0.1:8104/`（signup 阶段，测试邀请码）；仅产生本次测试报名 `手机党小鹅`；只读体验。

## 操作步骤
1. `/` 游客态检查导航/文字/入口 → 点导航「报名」。
2. `/signup` 检查布局与输入框 → 滚到底点「提交报名」空提交 → 观察错误。
3. 填：昵称 `手机党小鹅`、密码 `pw-123456`（试「显示/隐藏」）、MMR `4610`、Steam 好友代码 `987654321`、位置点「2 号位」「4 号位」、战友第 1 位 `选手01`、宿敌留空、介绍 `手机上填的，图个乐`、勾「我愿意当话事人」、邀请码（测试提供）→ 点「提交报名」。
4. `/me` 查看总览/滚动浏览修改表单 → 改介绍为 `手机上改的，图个乐` → 点「保存修改」，检查成功提示是否可见 → 滚回顶部复核。
5. `/me` 把 MMR 改成 `abc` → 点「保存修改」看错误可见性（不落库）。
6. 检查退出入口：页底「退出登录」与顶部导航「退出」；退出后回首页看游客态（重复 4 次统计落点）。
7. 用昵称+密码 `/login` 登录，已登录态回首页看「我的身份」；API 只读复核数据。
8. 复核 SPA 链接跳转滚动落点（signup→login、login→home、home→signup）。

## 实际结果
- **首页 `/`**：`innerWidth=390`、`scrollWidth=390`（无横向滚动条），`scrollHeight=1227`；正文 16px；无 fixed/sticky。6 项导航折两行（首页/报名/公示/投票 y=10；我的/登录 y=56），每项 44×44，header 111px、`position:static`；入口卡片 358×75；「Steam 联赛页：打开链接」仅 **56×17** 热区。
- **`/signup`**：`scrollWidth=390`，`scrollHeight=2076`（空提交后 2255）。输入 328×48/16px（不触发 iOS 缩放）；密码 260×48+「显示」60×48（切换 `type` 正常）；MMR/Steam 为 `inputmode=numeric`；textarea 328×99，「已填 9 / 120 字」实时更新；位置卡 104×65（原生 checkbox 22×22，整卡可点）；话事人 171×44；提交 328×44。首输入框在 y=418（首屏内），但提示文字较密（说明+2 个蓝框+每条 2–3 行 hint）。
- **空提交**（从页底 y=1232）：自动滚到 `scrollY=40`、聚焦 nickname（top 428）；顶部红条「请填写参赛昵称」（top 347，`aria-live=polite`）+ 内联红字（top 526）均在 844 视口内；共 5 条内联错误带红框；无 `aria-invalid/aria-describedby`；`scrollWidth` 仍 390。
- **提交成功**：跳转 `/me`，绿色横幅「报名成功！欢迎参加微企鹅杯 S1。」可见；资料：身份 `报名者（愿意当话事人）`、MMR `4610`/SP `46`、位置 `2、4 号位`、介绍、Steam `987654321`+徽标「仅本人可见」、话事人 `是（进入候选池）`、战友 `选手01`、宿敌 `未填写`、更新时间 18:02；首页「已报名 1 人」。
- **`/me` 布局**：`scrollWidth=390`，`scrollHeight=2517`（约 3 屏）；导航显示「我的/退出」（退出 44×44）。总览两列 key 折行：「Steam 好友代/码」「天梯分（MMR）」；表单预填正确；「保存修改」328×44（y≈2231）、「退出登录」91×44（y≈2368）。
- **改介绍保存（关键卡点）**：从 `scrollY=1673` 点「保存修改」后 1s：URL 仍 `/me`、`scrollY` 仍 1673、`scrollHeight` 2517；绿字「资料已保存。」在 **top=-1538**（视口外）；无 toast、按钮无完成态、焦点回到 BODY；保存前后视口截图（09a/09b）几乎一致；滚回顶部才见「资料已保存。」与更新时间 18:04。API 复核数据确已保存。
- **无效保存**：MMR=`abc` 保存 → `scrollY` 1591→712，聚焦 MMR（top 428），内联错误「天梯分（MMR）必须是整数」top 525 可见（顶部错误条 -486 不可见但不影响）；数据未变（MMR 仍 4610）。
- **退出**：页底「退出登录」与顶部导航「退出」均可用；退出后回 `/` 显示「已退出登录。」、游客身份、导航「登录」。但从 `/me` 底部退出 **4 次中 2 次落在首页最底部**（`scrollY=441`，提示 top=-306 不可见，见 `10c`），另 2 次正常 `scrollY=0` 可见。退出后访问 `/me` → 「请先登录」+ 去登录/去报名。
- **SPA 链接跳转**：signup→login、login→home、home→signup 均落 `y=0` 标题可见。
- **微信 UA**：首页与 `/signup` 正常渲染，`scrollWidth=390=innerWidth`（未真机验证 WebView 键盘/字体缩放）。

## 卡点 / 误解 / 报错
| 页面 | 触发 | 现象 | 阻塞 | 证据 |
|---|---|---|---|---|
| `/me` | 改介绍→保存修改 | 成功但无可见反馈：提示在页顶（top -1538），不滚动、无 toast、焦点丢失；易误以为没保存 | 否（数据已存，滚到顶可见） | 09a/09b/09c |
| `/me`→`/` | 页底退出登录 | 4 次中 2 次落首页底部（y=441），看不到「已退出登录。」/游客态；2 次正常 | 否（上滑恢复） | 10c、14-logout-repeat |
| `/signup` | 空提交 | 无阻塞，自动滚回首个错误并聚焦 | 否 | 03b/03c |
| `/signup` | 位置多选 | 3 列太窄，「2 号位」折成「2 号/位」 | 否 | 04b/02 |
| 首页/报名页 | 文字链 | 「打开链接」56×17、「已有账号？去登录」42×17 热区过小 | 否 | DOM 尺寸 |
| `/login` | 提示文案 | 出现开发术语「remaining < 3 天时写操作会自动续期」 | 否 | 05a |

## 恢复路径
- 空提交：自动恢复（滚回+聚焦首个错误，修正即可）。
- `/me` 无效修改：自动恢复（滚动+聚焦出错字段，内联错误可见）。
- 保存后看不到提示：手动滚回顶部可见「资料已保存。」与更新时间（或刷新）。
- 退出落首页底部：上滑/点「首页」即可见游客态与提示。
- 退出后误入 `/me`：有「去登录/去报名」引导。

## 体验评分：3 / 5
加分：全程无横向溢出；输入 16px/48px、numeric 键盘、密码显隐、大卡片热区；错误自动聚焦且可见；报名成功横幅与总览清晰、Steam 码带「仅本人可见」。
扣分：核心目标「成功提示可见」不达标；退出落点偶发底部；导航折行与小热区等细节毛糙。

## 改进建议
**blocker**：无。

**major**
1. `/me` 保存成功反馈不可见：成功后把提示放按钮附近/固定 toast，或 `scrollIntoView` 提示并转移焦点；也可在「保存修改」上方显示「已保存 · 18:04」。
2. SPA 路由切换未重置滚动：退出后约半数次停在首页底部（同源风险含 signup→`/me`）；建议 `navigate/render` 新路由时 `window.scrollTo(0,0)`。

**minor**
3. 扩大文字链热区（「打开链接」56×17、「去登录」42×17 → ≥44px）。
4. 位置复选改 2 列或 nowrap，避免「2 号/位」折行。
5. 战友/宿敌 160px 双列 placeholder 截断（「对方参赛昵称（可留」）→ 缩短或窄屏单列。
6. `/me` 总览 key 折行（「Steam 好友代/码」）→ key 不折行或窄屏上下布局。
7. 导航 6 项折两行、header 111px 非 sticky → 可收紧间距或调整登录/退出位置。
8. 登录页去掉术语「remaining < 3 天」。
9. 可访问性：错误与输入框补 `aria-invalid/aria-describedby`；22px 原生 checkbox 视觉偏小。
10. 键盘遮挡风险（未真机验证）：首个错误内联文案（526–547）可能贴 iOS 键盘上沿，建议错误置于输入框上方或 `scroll-padding-bottom`。

## 截图文件清单
目录 `user-test/mobile-wechat/`（29 张，含脚本 `*.mjs` 同目录备查）：
`01-home-mobile.png`（游客首屏）、`02-signup-mobile-top.png`、`03a-signup-bottom-before-submit.png`、`03b-signup-empty-submit-viewport.png`、`03c-signup-empty-submit-top.png`、`04a-signup-filled-bottom.png`、`04b-signup-filled-mid.png`、`05-me-after-signup-top.png`（报名成功横幅+总览）、`05a-login-mobile.png`、`05-me-top.png`（登录成功+总览）、`06-me-edit-form-top.png`、`07-me-edit-form-mid.png`、`08-me-bottom-logout.png`、`09a-me-before-save.png`、`09b-me-after-save-viewport.png`（保存后无可见提示）、`09c-me-after-save-top.png`（滚顶见「资料已保存。」）、`10a-me-login-msg-top.png`、`10b-me-bottom-account.png`、`10c-after-logout.png`（偶发落首页底部）、`11-home-after-logout-guest.png`、`12-signup-wechat-ua-top.png`、`13-after-logout-immediate.png`（正常落顶）、`14-nav-logout-from-top.png`、`15-login-after-link-from-signup-bottom.png`、`16-home-after-link-from-login-bottom.png`、`17-signup-after-link-from-home-bottom.png`、`19-home-logged-in-top.png`、`19b-home-logged-in-bottom.png`、`20-me-invalid-save-viewport.png`（MMR 无效时内联错误可见）。
