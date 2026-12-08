# 项目约定（market-watch）

全局约定见 `~/.agents/AGENTS.md`；这里只写本项目特有的规则。冲突时按
「用户当次的话 > 本文件 > 全局约定 > 工具默认行为」取舍。

## 测试与门禁

- 所有测试必须走 `MW_DIR` 沙箱；`tests/run_all.sh` 已为每个用例导出独立的
  `MW_DIR` 与 `MW_FC_PACE_FILE`。新增用例不得写生产 `state/`、`logs/` 或
  firecrawl 账号级配额窗口。
- 测试文件数下限 127（`tests/run_all.sh` 的 `_MIN_TESTS`）；新增/删除测试时
  同步修改下限。
- 变异锚点在 `src/selfcheck_mutation.py`：改源码必须同步 `old` 文本。
  锚点完整性检查必须 0 条失配（419 条变异体中 29 条特殊注入器跳过，
  实际逐字匹配 390 条）。
- 关键修复先证明故障注入/变异会红，再修绿。还原变异用 `cp` 备份恢复，
  **不要**用 `git checkout`（会抹掉未提交改动）。
- 发布前至少：`run_all` 全绿、`src/selfcheck.py` rc=0、锚点检查 0 失配
  （419 条变异体，29 条特殊注入器跳过）。
  大改应跑全量变异（2~6 小时）；没跑要在发布说明里明确写“未跑全量”。

## 生产运行

- 本目录就是生产根。不要重启/停止 launchd 服务；配置改动只改文件，等下次
  加载生效。
- 测试、诊断和一次性脚本不得写生产 `state/`/`logs/`，只能走 `MW_DIR`
  沙箱；应用与 `warm_members` 等维护任务自身设计内的状态写入除外。
- 不删别人的锁文件；不清正在跑的进程。
- 改 plist 前备份，改完 `plutil -lint`；不要在未说明影响和回滚方式时动生产配置。
- 密钥只在 `conf/config.json`（600），不进代码、日志、提交、示例。

## Git 与发布

- 小改可直接提交 `main`；功能、重构、跨文件改动走分支 + PR，CI 绿再合。
  主分支不 force-push，不重写共享历史。
- `push`、打 tag、发 Release 必须得到用户明确授权。
- 发版顺序固定为：目标 commit CI 全绿 → annotated tag → push tag →
  GitHub Release。**已推送的 tag 不移动、不删除**；CI 红了就修完用新
  commit 和新 tag。GitHub 已启用 `release-*` tag ruleset 与 main
  禁止删除/force-push 的 ruleset；仓库设置变更需同步说明。
- 回滚、备份、发布失败处理见 `docs/RELEASE.md`。
- 版本用日期 tag `release-YYYY-MM-DD`；每次发布更新 `CHANGELOG.md`
  的 Added/Changed/Fixed/Security 与验证结果。

## 文档

- 行为、配置、测试约定变了，同步 README / CONTRIBUTING / CHANGELOG。
- 文档里的反引号仓库路径必须真实存在（`tests/test_doc_contract.py`）；
  纯运行态文件名不要放进反引号路径契约。
- 私有 `.md` 只允许放 `conf/` 或 `agent/`（自检 `[状态文件权限]` 按此口径
  要求 600）；显式私有文件名（`plan.md`/`private-notes.md`/`claude-plan.md`）
  在任何位置都按敏感处理；其他位置一律视为公开文档。`*.example.*` 模板与
  agent 仓跟踪的 `agent/CLAUDE.md` 按公开处理。
- 不新增文档覆盖率/格式门禁脚本；现有契约检查已经够用。
- 既有代码/文档沿用 `⚠️`/`❌`/`✅` 作为语义标记（历史约定）；新增代码
  优先用文字，避免引入新的表情符号。全量替换会破坏变异锚点，收益低。

## 工具与清理

- 联网默认 keenable；整站抓取用 firecrawl；浏览器默认 ego-browser。
- 长任务放后台/远程，不在本机跑满；用完清理临时目录、worktree、worker、
  终端和自建进程。只清自己的，删前先确认没有未合并改动。
