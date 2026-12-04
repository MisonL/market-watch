# 更新日志

格式参考 Keep a Changelog；版本用日期 tag `release-YYYY-MM-DD`。

## [Unreleased]

### Added

- 项目级约定与发布标准：`AGENTS.md`、本 CHANGELOG、README「版本与发布」、
  CONTRIBUTING 发布检查清单（2026-12-04 发布后补，进入下个版本）。
- `docs/RELEASE.md`：回滚、备份、发布失败处理 runbook。
- README 拆分：目录结构移到 `docs/ARCHITECTURE.md`；环境变量、数据源、
  已知限制移到 `docs/CONFIGURATION.md`；主 README 187 行，补 license badge。
- GitHub 仓库设置：`release-*` tag ruleset（禁删除/更新/force-push）、
  main 禁删除/force-push ruleset、仓库 topics。
- `AGENTS.md` 记录既有 `⚠️`/`❌`/`✅` 标记例外；新增代码优先用文字。

## [2026-12-04]

### Added

- keenable 第三级云端兜底：`--max-age-hours 0` 禁缓存、每进程 24 次 /
  当日 1500 次上限、`target_error` 就地重试。
- 预热任务完整运行写 `state/cache/marketwarm-status.json`，自检新增
  `[预热任务]`（rc、按交易日计龄、08:35 前不把当天算作错过）。
- 自检新增 `[代理隧道]`：marketproxy 是否已加载且运行。

### Changed

- 代理 per-host 冷却在冷却期内不再 bump，避免 300s/轮把 `until` 永久续期。
- 预算耗尽后本地代理每进程封顶 8 次；`MW_PROXY=""` 可显式关闭代理。
- `probe=True` 贯穿 firecrawl/keenable，探针失败不写生产熔断；变异回归
  默认 `MW_PROBE_NO_CLOUD=1`。
- 预热工具：按 fs 校验列表完整性、`--limit` 仅调试、非交易日且缓存 <5 天
  且期间无交易日时跳过，工作日漏跑会在周末补跑。
- 状态文件统一为 `marketwarm-status.json`；运行态文件名不再放进 README
  的路径契约反引号。

### Fixed

- launchd 默认 PATH 不含 `/usr/local/bin` 时 keenable 在 collect/selfcheck
  恒不可用；改为显式查常见安装目录。
- 报告日漏掉“整日 `status=error`”的日期；error 行现在计为有轮次。
- 自检与部分单测真实调用 keenable/firecrawl、写生产配额窗口；全部桩掉，
  `run_all` 与 parity 检查统一导出 `MW_FC_PACE_FILE`。
- 预热分页无 `total` 时只取第一页；`miss`/异常/列表未确认时仍返回 0。
- `conf/config.json` 坏 JSON 静默禁用代理；现在按日留痕一次。
- 代理隧道任务未加载/未运行无人发现；自检现在置红。

### Security

- 探针失败不再写生产熔断状态；变异回归不消耗云端账号额度。
- 文档/测试不包含生产 webhook key；配置权限保持 600。

### 验证

- `tests/run_all.sh` 121/0；生产 `selfcheck.py` rc=0；锚点 411/0。
- 关键变异逐条 RED-OK，cp 恢复后 GREEN。
- GitHub Actions 3.11 / 3.13 / 3.14 全绿（run 47239977725）。

## [2026-12-01]

### Added

- 自检全绿基线（107 个测试 + 360 项精度检查）。
- 取数链路修复：非有限值、端口归并、站点熔断、source_stat 接通面板。

### Fixed

- 全面复核：`_fmt_yi` 非有限值、`_site_of` 端口/IPv4、`source_stat.json`
  只写不读（已接入 `/api/summary.sources`）。

[Unreleased]: https://github.com/MisonL/market-watch/compare/release-2026-12-04...main
[2026-12-04]: https://github.com/MisonL/market-watch/releases/tag/release-2026-12-04
[2026-12-01]: https://github.com/MisonL/market-watch/releases/tag/release-2026-12-01
