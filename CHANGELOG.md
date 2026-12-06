# 更新日志

格式参考 Keep a Changelog；版本用日期 tag `release-YYYY-MM-DD`。

## [Unreleased]

## [2026-12-06]

### Added

- 自检 `[AI 通道]` 新增 `ai_final_floor` 收缩的已知答案锚（summary 240 /
  15:31 220 / 15:32 160，构造时间不依赖时钟）；变异回归新增
  `ai-final-floor-no-clamp` 与 `perm-devlink-blind` 两条变异体
  （413 条/29 跳过/384 逐字匹配），把最终地板与目录软链判据纳入永久护栏。
- 项目级约定与发布标准：`AGENTS.md`、本 CHANGELOG、README「版本与发布」、
  CONTRIBUTING 发布检查清单（2026-12-04 发布后补，进入下个版本）。
- `docs/RELEASE.md`：回滚、备份、发布失败处理 runbook。
- README 拆分：目录结构移到 `docs/ARCHITECTURE.md`；环境变量、数据源、
  已知限制移到 `docs/CONFIGURATION.md`；主 README 187 行，补 license badge。
- `docs/CONFIGURATION.md` 增补 `MW_AI_EFFORT`（空值等同默认 low、
  非法值置红）与 `MW_LAUNCHAGENTS`（自检目录覆盖）两行说明。
- GitHub 仓库设置：`release-*` tag ruleset（禁删除/更新/force-push）、
  main 禁删除/force-push ruleset、仓库 topics。
- `AGENTS.md` 记录既有 `⚠️`/`❌`/`✅` 标记例外；新增代码优先用文字。

### Changed

- 盘中 AI 默认使用 `claude --effort low`（`MW_AI_EFFORT` 可升到
  medium/high/xhigh/max，`default`/`none` 不传）；同一条回复冒烟实测
  默认 effort 125s、medium 17s、low 10s。收盘前汇总用 medium 仍在 229s
  被预算掐停，而同口径沙箱 low 111s 产出完整结构，故默认 low，
  降低 AI 空转撞 180~240s 预算后退模板的概率。
- 收盘前汇总/收盘定局（`summary` / `15:00`）单独使用 240s 最终地板；
  普通盘中槽位仍为 180s，避免最后一条被 204~227s 的剩余预算掐停。
  两个槽位的最终地板由 `ai_final_floor()` 按距失效时刻（15:13/15:35）
  的剩余时间收缩 —— 15:00 宽限补推尾部与 summary 数据阶段超支
  （`DATA_BUDGET` 只是计费上限）都会触发；给满 240s 会把推送推过
  失效点、被推送前复检整条丢弃。收缩可**低于普通地板 180s**：尾部
  带宽不足时压到「剩余 − 20s 余量」（15:32 认领 → 160s、15:34 → 40s），
  保住投递窗口 —— AI 被掐停仍能发模板（"发模板比什么都不发好"），
  给满 180s 则可能越过失效时刻整条丢弃；剩余 ≤ 20s 余量（含已过
  失效时刻）时保持 180s（该轮推送反正会被复检丢弃）。首次调用的
  上限与收缩值**双向对齐**（慢取数时抬高、快取数时压低），只抬不压
  会让收缩空转。
- 非法 `MW_AI_EFFORT`（如拼写错误）不再静默吸收：marketlib 写一行
  stderr 警告并记 `AI_EFFORT_INVALID`，自检 `[AI 通道]` 置红；该段
  还会对账 `marketwatch.plist` 的 `EnvironmentVariables` —— watch 侧
  写错同样置红，两处档位不一致记 ⚠️（自检冒烟不代表生产档位）。
- 收盘槽位的慢调用 ERR 文案不再说「会吞掉后续轮次」（当日最后一条，
  无轮可吞；跑满 240s 是设计内行为）。
- `conf/plan.md` 更新到 2026-12-04 收盘与 12-07 观察；只改公开市场
  语境，`sectors.json` 阈值和 `deadline_dates` 未动。
- 自检告警去重从「同自然日」扩为「同指纹 3 天内只提醒一次」
  （`ALERT_REALERT_DAYS=3`，判据抽为纯函数 `_alert_dedup_verdict`）：
  同一未修缺陷不再每天 09:0x 各推一条（2026-12-06 用户反馈连续两天
  同一条播报），换了缺陷（指纹不同）立即提醒，满 3 天窗口（第 3 天起）
  即重新提醒（长期未修不会彻底静默）；日期缺失/解析失败/未来日期
  （时钟回拨）fail-open 照推 —— 宁可多推一条，不吞告警。去重文件仍只
  在发送成功且 errcode==0 后写；跳过的日子不续期，窗口始终从「上次
  真正送达」起算，发送失败次日会照常重试。

### Fixed

- 自检 `.md` 权限误报：公开文档（README/docs）不再要求 600；
  `conf/`、`agent/` 和显式私有文件仍按敏感文件检查。
  `agent/.venv/`（第三方 LICENSE/元数据）与 `*.example.*` 公开模板
  不再按敏感文件要求 600 —— 避免 venv 正常重建、干净 checkout 后假红；
  `agent/CLAUDE.md`（agent 仓按 644 跟踪的公开文件）同样豁免。
  `conf/`、`agent/` 等目录下出现**目录软链**时 `[状态文件权限]` 显式
  报红——`os.walk` 不跟随目录软链，否则软链里的文件会逃过权限扫描。
- agent 自检文案改为「记录日 YYYY-MM-DD 已跑」，避免把上一交易日
  的记录读成「当日已跑」；`skip_dry`（人工暂停）不再写成「已推送」。
- 变异回归沙箱补齐 `marketproxy` 的 plist 与 launchctl 夹具，
  `[代理隧道]` 不再因夹具缺项把整轮基线判脏。
- 第六轮复评留档的 5 条 P3 全部修复：`mask_proxy_url` 对 IPv6 代理补回
  方括号（`urlparse` 的 hostname 会剥掉 `[]`，否则回显成
  `socks5h://::1:1080`）；目录软链的 venv 豁免改按路径分量判定
  （顶层 `.venv/lib64` 不再假红，`.venv` 自身是软链仍照报）；
  `[状态文件权限]` 探针开跑前回收上一轮 SIGKILL 遗留的残骸（只动软链与
  空目录，非空目录/普通文件不动）；`[推送通道]` 主机判据改为域名边界
  （`evilweixin.qq.com` 不再冒充企微域名），并兼容绝对 FQDN 的单个
  尾点（`qyapi.weixin.qq.com.` 不再误红）；自检不再本地重复实现代理
  脱敏，统一复用 `marketlib.mask_proxy_url`。新增测试的接线守卫按
  AST 判调用，等价改写（如关键字实参）不会误红。
- 第七轮审查修复：`ai_final_floor` 尾部带宽不足普通地板时按「剩余 −
  20s 余量」收缩（不再抬回 180s），保住投递窗口，AI 掐停仍发模板；
  收盘槽位的**后续**调用（禁用词/结构重写会二次进 ai_analyze）只压
  不抬 —— 尾部重写同样不允许越过失效时刻（第七轮复评 P1）；
  `[状态文件权限]` 的两个知识答案探针不再交给 `_probe22` 的无条件
  `os.remove` 清理（同名普通文件不再被静默删除；实目录锚构造失败改记
  「未验证」，不再中止整段检查），探针块另加运行时不变量保证两条
  路径永远不进清理列表；`_clean_stale_probe` 只对 `_sc_` 开头的保留名
  **rmdir 空目录、绝不 unlink** —— 即使检查与删除之间路径被替换，
  rmdir 也删不到普通文件，从根上消除删文件的 TOCTOU（第八轮复评 P2）；
  软链残骸改由探针 finally 经 `_unlink_probe_link` 回收，归属标记就是
  链接目标（只删指向 DIR 的探针形态），预存的其它软链原样保留；`_webhook_host_ok` 拒绝空标签/
  控制字符/反斜杠等畸形主机（`foo..weixin.qq.com`），并增加标签级
  校验（首尾连字符、单标签 > 63 字符），webhook 端口非法时只报
  「端口非法（原值不回显）」、端口 0 不再回落 443 探活；`mask_proxy_url`
  剥掉宿主名里的 C0 控制字符；`_dir_link_exempt` 拒绝含 `..` 的路径；
  测试接线守卫升级为 AST 条件/死分支/布尔短路判定，约束每一处
  `_Mfb.PROXY` 读取必须走脱敏调用（且脱敏调用必须真的读到 PROXY，
  防读取被删空后守卫空转），并禁止 `_probe22.append`/`+=` 回填探针路径。

### Security

- 非法 `MW_AI_EFFORT` 的**原始值不再回显**：stderr、自检首条 ❌ 与
  watch plist 告警统一改为「长度 + sha1 指纹」。该变量可能被误填成
  token/AK/连接串，而首条 ❌ 会经 `_alert_msg` 进入企微告警正文 ——
  原文回显等于外发密钥（全局约定 §7）。测试断言原文不出现在输出、
  指纹存在。
- `[推送通道]` 结构校验不再回显 webhook URL 的 `netloc`/`path`
  （`netloc` 可能带 userinfo、`path` 在误粘的 URL 里可能带 token，
  且该行是 ❌ 会进告警正文）：只报主机名与 path 长度；curl 可达性
  探针也改用主机名，userinfo 不再进入进程 argv。
- `[网络降级链]` 的代理地址只回显 `scheme://host[:port]`（`MW_PROXY`
  可能含账号密码）；`proxy_get` 的超时分支**不再记录异常原文**（
  `TimeoutExpired` 的文本带完整 curl argv 的 repr，凭据含换行/反斜杠
  时 repr 转义会让字符串替换漏配、截断后仍漏前缀）——只记目标主机、
  超时秒数与脱敏代理；其它异常仍先替换后截断。新增测试用合成凭据
  代理（含换行凭据 + 短 UA 的泄漏形态）+ 桩超时断言凭据不出现在日志。
  `marketlib.mask_proxy_url()` 为统一脱敏入口。
- `[推送通道]` 的可达性探针用 `hostname[:port]`：userinfo 不进进程
  argv，自定义端口（如 `:8443`）也不会被误测成 443 假绿。
- 自检**告警发送失败**路径也不再回显 webhook 原文：urllib 异常文本
  常含完整 URL（带 key）、响应正文也可能被中间层回显请求 URL ——
  两处统一走 `_redact_hook_text()`「**先替换、后截断**」再落 stderr
  （长 URL 若先截断会只剩 key 残段）；守卫用源码序检查 + 300 字符
  key 的长 URL 单测双保险（顺序改回即红）。

### 验证

- 12-06 告警去重扩窗：`run_all` 122/0；锚点 413 条/0 失配（384 逐字、
  29 跳过）、doc contract 31/31；`tests/test_selfcheck_guards.py` 增至
  75 断言（第 5 节 16 条：去重窗口/常量 13 条 —— 同日、1 天、满窗、
  超窗、换指纹、空/坏/缺日期、未来日期 fail-open、today 缺省、窗口
  常量；接线守卫 3 条 —— 赋值绑定、跳过条件极性、去重变量 Store 面
  收敛）。七条故障注入先红后绿
  （退回同日去重、返回值丢弃只留调用、去掉未来日期 fail-open、忽略
  指纹差异、调用移入死分支、跳过条件反转、赋值后覆盖写死），各命中
  预期断言，cp 还原后哈希一致。
- `bash tests/run_all.sh` 121/0（终态多轮）；锚点 413 条/0 失配
  （384 逐字匹配、29 特殊注入器跳过）；doc contract 31/31。
- 12-05 P3 批次：`run_all` 122/0（新增 `tests/test_selfcheck_guards.py`
  59 断言，`test_proxy_config` 43 断言，`test_ai_budget_floor` 29 断言）；
  锚点 413 条/0 失配、doc contract 31/31；故障注入全部先红后绿（IPv6
  括号、webhook 边界与尾点剥离与标签校验、venv 路径分量与 `..`、回收
  空转、探针回填与 AugAssign、三处接线移除、死分支与布尔短路接线、
  mask C0、尾部地板旧公式/取消收缩/重写上限移除、脱敏复用与读取删空），
  等价关键字改写保持绿（AST 守卫不误红），cp 还原后哈希一致。第七轮
  （1 Codex + 2 只读）P0–P2 清零后复验一致。
- 12-05 复评轮（1 Codex + 2 只读评审）：抓出并修掉应用层「只抬不压」P1
  （快取数时收缩空转，④f 注入红绿）、`agent/CLAUDE.md` 假红（只豁免
  精确路径）、watch plist 环境对账（补 `MW_LAUNCHAGENTS` 覆盖、按生效
  档位比较）、`__pycache__` 子串误判、④b/④c 跨秒竞态、慢调用文案；
  驳回：尾部低余量时「跳过 AI 改发模板」（既有 180s 地板语义，低 effort
  早完成仍可送达；取舍已在 `ai_final_floor` 注释留档）。
- 故障注入七条均先红后绿（cp 还原、还原后哈希一致）：默认 effort 改成
  `default`/`none` → env 探针红；非法值不标记 `AI_EFFORT_INVALID` → 红；
  最终地板收缩只护 15:00 / 完全移除 → summary 与 15:00 边界用例各自红；
  应用层退回「只抬不压」→ ④f 快取数用例红（238s vs 220s）；
  自检层注入「收缩被拆」→ `[AI 通道]` 两条 ❌；「软链判据恒 False」→
  `[状态文件权限]` 一条 ❌（新变异体 `ai-final-floor-no-clamp` /
  `perm-devlink-blind` 的判别力由此证明，完整回归待周一）。
- 沙箱探针：`conf/` 下造目录软链 → `[状态文件权限]` 报红
  「目录软链不会被权限扫描覆盖」；生产树除 `.venv` 外无软链，该项为绿。
- 目标变异 `ai-tools-not-disabled` 在 12-04 深夜 RED-OK、空操作对照干净；
  12-05 复评再次重跑时被框架判「基线不干净」而中止 —— 原因是周末自检
  按最近交易日（12-04）统计出历史 8/14 兜底 ❌，属修复前轮次。框架拒绝
  在脏基线上给结论是设计行为；该变异锚点未受复评改动影响（锚点 0 失配），
  待周一历史项清零后补跑。
- 生产自检（12-05 复评后）：`[状态文件权限]` 绿（`.venv`/`*.example.*`/
  `agent/CLAUDE.md` 排除、合成路径锚、目录软链两向锚在真实环境通过，
  探针无残留）；`[AI 通道]` `AI_EFFORT='low'`，冒烟成功（9.6s / 66.9s，
  CLI 波动），watch plist 环境对账无异常。唯一红项仍是历史当日模板
  兜底 8/14 轮（均为修复前轮次），下一交易日重新计数后才能验证降档效果。
- 生产实测：14:34 决策轮 medium 199s 成功；14:52 summary medium
  229s 被 227s 预算掐停；15:00 收盘定局 low 206s 被 204s 预算掐停。
  已加 summary/15:00 的 240s 最终地板（15:00 宽限尾部自适应收缩）；
  沙箱同口径 summary low 111s 产出完整结构（关键位/板块/风险机会齐全）。
- 发布门槛偏离（按 CONTRIBUTING 第 5 条写明范围）：本机
  `python3 src/selfcheck.py` 仍 rc=1，唯一红项是修复前轮次的历史兜底
  8/14（最近交易日 2026-12-04），非本轮代码缺陷；413 条全量变异本轮
  未跑（周末该历史项把基线判脏，框架按设计拒绝出结论），目标变异
  `ai-tools-not-disabled` 与全量回归待下一交易日补跑。CI（3.11/3.13/
  3.14）在目标 commit 全绿后才打 tag。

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

[Unreleased]: https://github.com/MisonL/market-watch/compare/release-2026-12-06...main
[2026-12-06]: https://github.com/MisonL/market-watch/releases/tag/release-2026-12-06
[2026-12-04]: https://github.com/MisonL/market-watch/releases/tag/release-2026-12-04
[2026-12-01]: https://github.com/MisonL/market-watch/releases/tag/release-2026-12-01
