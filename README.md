# 微企鹅杯 · S1

群内 Dota2 暖场赛「微企鹅杯」S1 的策划文档与网站实现（FastAPI + SQLite / PostgreSQL + Vite 原生 JS 单页）。

规则以 [`docs/proposal.md`](docs/proposal.md) 为准，开发口径见 [`docs/implementation-contract.md`](docs/implementation-contract.md) 与 [`docs/dev-plan.md`](docs/dev-plan.md)。

## 目录

| 路径 | 内容 |
|---|---|
| [`app/`](app/) | FastAPI 应用：`main.py` 入口、`routers/` 路由（pages/season/reviews/period/draft/bracket/ops/standings/reports/honors/share 等）、`services/` 业务状态机与结算/荣誉/分享数据 |
| [`db/`](db/) | SQLite 与 PostgreSQL schema、`migrations/` 升级脚本；`scripts/init_db.py` / `migrate_s1.py` |
| [`frontend/`](frontend/) | Vite 单页前端：报名/登录/公示/投票/出勤/选人/对阵/排行榜/恩怨板/战报/荣誉/运营台/分享图片；`npm test --prefix frontend` |
| [`tests/`](tests/) | pytest 后端测试（契约、状态机、结算、荣誉、运营台、分享接口、用户回归）与公开配置检查测试 |
| [`docs/`](docs/) | 策划书、需求规格、开发方案、契约与各阶段用户测试报告（`docs/user-test-reports/`） |
| [`sim/`](sim/) | 称号数值模拟脚本与结果 JSON |
| [`config/`](config/) | `tournament.yaml` 赛事参数（分值/时长等，不含密钥） |
| [`scripts/`](scripts/) | `check_public_config.py` 公开仓库敏感配置扫描、数据库初始化/迁移 |
| [`vercel.json`](vercel.json) | Vercel 函数与 SPA rewrites 配置 |

## 本地运行

```sh
python -m venv .venv && .venv/bin/pip install -r requirements.txt
npm --prefix frontend install
npm --prefix frontend run build
DB_PATH=./local.db OPS_PASSWORD='请设置至少16位的运营口令' .venv/bin/uvicorn app.main:app --port 8000
```

- 站点：`http://127.0.0.1:8000/`；运营台：`http://127.0.0.1:8000/ops`
- 前端开发模式：`npm run dev --prefix frontend`（`/api/*` 代理到本机 8000）
- 环境变量（只从服务端环境读取，仓库不提交任何真实值）：`DATABASE_URL`（PostgreSQL；未设则用 SQLite）、`DB_PATH`、`INVITE_CODE`、`OPS_PASSWORD`（≥16 位，未配置则运营台不可登录）、`FISH_*`（大肥鱼对话配置，可选）、`VISION_*`（公示期视觉复核配置，未配置则转人工）。模型调用配置均由部署方在服务端环境变量中提供。

## 测试与检查

```sh
.venv/bin/pytest -q
npm test --prefix frontend
python scripts/check_public_config.py
git diff --check
```

公开仓库红线：不得出现真实模型地址/内部域名/密钥/口令/token/真实玩家隐私数据；测试仅用虚构域名与合成数据。部署步骤与数据清理流程见 `docs/dev-plan.md` §9。

## 状态与联系

- 赛季 S1 开发已完成核心流程：报名 → 公示与复核 → 投票 → 出勤/候补 → 选人 → 配对与赛果 → 22 称号结算 → 排行榜/恩怨板/战报 → 荣誉与分享图片 → 运营台。
- 早期 v0.2 原型代码（旧报名/举荐/拍卖流程）已删除，其规则已被现行方案取代。

- 主办：伟大的会长
- 承办：策划 BinBin　·　技术开发 星球杯
- 群友自己玩的，纯图个乐 · 不收费 · 不发奖
