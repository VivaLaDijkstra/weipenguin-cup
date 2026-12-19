# 微企鹅杯 · S1

群内 Dota2 暖场赛「微企鹅杯」的站点。当前仓库包含 S1 的策划文档（`docs/`）与早期原型代码（`app/`、`frontend/`，按旧流程实现；S1 网站按 `docs/dev-plan.md` 重写）。

## 本地试玩

已安装前后端依赖的 Windows 环境可以双击 [preview.cmd](preview.cmd)，或在项目根目录执行以下命令。

```sh
npm run build --prefix frontend
python scripts/preview.py
```

打开 [赛事大厅](http://127.0.0.1:8717/)。试玩服务仅监听本机，使用单独的会话、临时 SQLite 和 28 个虚拟报名身份，无需邀请码，不连接正式数据库或外部模型。关掉服务后，重新启动会恢复初始名单。使用 `--port 其他端口` 可以避开端口占用。

（早期原型按 v0.2 旧流程实现：报名、举荐、投票；S1 的新流程——投票选话事人、发车/上车/关车门、选人页、称号结算——见 `docs/proposal.md` 与 `docs/requirements.md`。）

## 部署到 Vercel 和 Neon

一个 Vercel 项目同时部署两个部分。Vite 构建 `frontend/` 下的移动端页面，Vercel 的 CDN 提供静态文件。FastAPI 在同一域名的 `/api/*` 下处理请求，报名身份由 HttpOnly Cookie 传递。报名、投票和模型调用记录写入 Neon PostgreSQL。

1. 在 Neon 创建数据库。在 SQL Editor 选择目标分支，执行 [PostgreSQL 建表脚本](db/schema.postgres.sql)。也可以在已安装 Python 依赖的环境中设置 `DATABASE_URL`，运行 `python scripts/init_db.py`。重复运行会保留已有记录。首次部署需要这一步，后续函数冷启动只连接数据库。
2. 在 Vercel 导入此仓库，Root Directory 选仓库根目录 `.`，使用 [vercel.json](vercel.json) 的 FastAPI 预设和构建命令。Python 入口是 `app/main.py`，Vite 构建到 `frontend/dist/`，FastAPI 的 `app.frontend()` 将该目录映射到站点根路径。项目的 Node.js 版本可选 22.x 或 24.x。
3. 设置服务端环境变量。必填项为 `DATABASE_URL`；`INVITE_CODE` 可选（留空即不校验邀请码）。运行时用 Neon **Pooled connection** 的完整连接串，保留控制台给出的 TLS 参数。给 Vercel Preview 和 Production 分别选择对应的 Neon 分支，并分别建表。Vercel Function 和 Neon 选择相同或邻近地区可缩短每次读写的往返时间。
4. 部署后访问 `/api/health`，它会实际查询会话表。用 Preview 的邀请链接打开首页，完成报名、投票、刷新和聊天。发正式群公告前，用微信在手机上打开正式域名测试。修改 Vercel 环境变量后重新部署。

建表脚本用于初始化数据库。如果以前已有 SQLite 报名记录，需要另行迁移数据；旧版数字 `pid` Cookie 无法证明玩家身份，切换正式库前需要安排已有选手重新绑定。

## 大肥鱼的模型后端

浏览器向 `POST /api/fish/chat` 提交问题，FastAPI 读取赛事上下文并调用所选模型。未配置密钥时，大肥鱼使用本地报名人数和赛规回答常见问题。

### 使用其他 OpenAI Responses API 兼容渠道

如需改走 OpenAI Responses API 兼容的自建渠道，在 Vercel 项目的 Settings → Environment Variables 中为同一环境（正式站选 Production）设置以下变量，保存后重新部署。地址与模型名只用环境变量提供，不写进仓库。

| 变量 | 值 |
|---|---|
| `FISH_PROVIDER` | `responses` |
| `FISH_API_KEY` | 该渠道的 API Key，无需加 `Bearer` 前缀。建议标记为 Sensitive。 |
| `FISH_RESPONSES_BASE_URL` | Responses API 根地址（例如 `https://<你的渠道>/v1`） |
| `FISH_RESPONSES_MODEL` | 渠道提供的模型名 |

请求发往 `{FISH_RESPONSES_BASE_URL}/responses`。请求设置 `store: false`，只提取助手的最终文本，不展示或记录推理内容。

部署后用已报名身份提问“比赛时间”，检查 `agent_logs` 最新一条记录的 `model`、`ok = 1` 和输入输出用量。仅收到聊天回复或 `/api/health` 返回成功，无法证明上游模型调用成功。双击 `preview.cmd` 会禁用真实模型。

### 默认渠道与其他服务端变量

使用 [DeepSeek 官方接口](https://api-docs.deepseek.com/zh-cn/) 时，设置 `FISH_PROVIDER=deepseek` 或留空，并配置对应的官方密钥。默认采用 `deepseek-flash` 的非思考模式，通过 `/chat/completions` 调用。切换渠道时请同步更换密钥。

| 服务端变量 | 用途 |
|---|---|
| `DATABASE_URL` | Neon PostgreSQL 连接串。Vercel 上必填。 |
| `INVITE_CODE` | 可选邀请码；留空（默认）即不启用。 |
| `FISH_PROVIDER` | `deepseek`（默认）或 `responses`。未知值会停用外部调用。 |
| `FISH_API_KEY` | 所选渠道的 API Key，仅 FastAPI 使用。留空时使用本地规则答疑。 |
| `FISH_BASE_URL` | 仅默认渠道可选，覆盖 Chat Completions 根地址 `https://api.deepseek.com`。 |
| `FISH_MODEL` | 仅默认渠道可选，覆盖默认模型 `deepseek-flash`。 |
| `FISH_RESPONSES_BASE_URL` | 仅 `FISH_PROVIDER=responses` 时使用：Responses API 根地址。 |
| `FISH_RESPONSES_MODEL` | 仅 `FISH_PROVIDER=responses` 时使用：模型名。 |
| `FISH_DAILY_LIMIT` | 每个报名身份每天允许的真实模型调用次数，默认 10，按 UTC 日期重置。请求在调用前计数，上游失败也占一次。 |
| `DB_PATH` | 本地 SQLite 路径，默认 `db/weipenguin.db`。 |

模型密钥和数据库连接串只填在服务端环境变量中。前端构建公开所有 `VITE_*` 变量的使用值。

## 本地开发

Python 3.12，Node.js 22.12+ 或 24.x。先在一个终端创建并激活 Python 虚拟环境，再启动 API。

```sh
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload --port 8000
```

在另一个终端启动前端。

```sh
npm ci --prefix frontend
npm run dev --prefix frontend
```

打开 Vite 输出的本地地址，默认是 `http://localhost:5173`。Vite 将 `/api/*` 代理到 8000 端口。本地未设置 `DATABASE_URL` 时，应用启动会自动初始化 SQLite。使用 PostgreSQL 时先运行建表脚本。

运行 `python -m unittest discover -s tests -v` 检查报名、投票和模型代理。默认使用临时 SQLite 文件。可选的 `TEST_POSTGRES_URL` 指向有建 schema 权限的**测试库直连地址**时，同一组测试在随机创建的 PostgreSQL schema 内运行，并在结束后清理。

## 业务行为

- 当前原型页面：`/` 首页、`/signup` 报名、`/vote` 投票（`/candidates` 重定向到 `/vote`）。S1 的完整入口见 `docs/requirements.md` §9。
- 报名人数统计包含 `registered` 和 `active`；邀请码可留空（默认不校验）。
- 身份会话有效期为七天；登录方式为昵称 + 密码（6–32 位），忘记密码可找运营重置。
- 投票票数实时公开，以 `votes` 表为准。
- 大肥鱼的真实模型调用限已报名玩家。模型服务商会收到问题、提问者的报名昵称和赛事概况，`agent_logs` 保存实际调用的提示词、回复与用量。
