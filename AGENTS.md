# AGENTS.md · 公开仓库协作规则

本仓库是公开仓库，所有文件、提交说明、测试数据和分支历史都可能被任何人看到。

## 开始前

- 以 `docs/` 下最新文档为准：`implementation-contract.md`、`requirements.md`、`dev-plan.md`、`implementation-plan.md`。
- 不读取、不合入本地旧仓库历史或其他实现分支（如 `impl`）；所有开发从 `dev` 分支的独立 worktree 开始。
- 领域契约以 `docs/implementation-contract.md` 为准；修改 schema 或契约前先由集成负责人审阅。

## 公开仓库红线

- 仓库内任何文件（代码、配置、文档、测试、脚本、提交说明）都不得出现真实模型地址、内部域名、内部模型名、密钥、口令、邀请码、session token 或真实玩家隐私数据。
- 模型相关地址、模型名、密钥只从服务端环境变量读取（`FISH_*`、`VISION_*`）；不得写入字面量默认值。
- 测试只能使用虚构域名（`.invalid` / `.test`）、模拟响应和假数据；不要提交环境文件或私钥文件。
- 不要把敏感原文复制到日志、提交说明、issue 或聊天记录中。

## 提交前

```sh
git config --local core.hooksPath .githooks   # 首次使用仓库时执行
python scripts/check_public_config.py
git diff --check
```

- 检查器只输出对象 id 与原因类别，不会回显敏感内容；命中时修复文件后重新检查，不要绕过。
- 提交前核对远端、分支和待推送提交，确认没有合入本地旧历史。
- 后端测试：`python -m pytest -q`；前端测试：`npm test --prefix frontend`（如已配置）。
- 测试使用临时 SQLite（通过 `DB_PATH` 环境变量），不要把测试数据写入仓库数据库。
