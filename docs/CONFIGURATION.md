# 配置、数据源与已知限制

## 环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `MW_DIR` | `~/.market-watch` | 数据根目录（容器里设 `/app`） |
| `MW_PROXY` | 空（禁用） | 代理地址，如 `http://127.0.0.1:7890` |
| `MW_LAUNCHD_PREFIX` | `com.mison.market` | launchd 标签前缀 |
| `MW_LAUNCHAGENTS` | `~/Library/LaunchAgents` | launchd plist 目录覆盖（沙箱/异机部署用；自检按此目录对账定时任务与 watch plist 的环境变量） |
| `MW_FULL` | — | 变异测试强制全量 |
| `MW_ONLY` | — | 只跑指定变异体（`a\|b\|c`） |
| `MW_JOBS` | 3 | 变异测试并行度（**CPU 密集型**，刻意取小） |
| `MW_TEST_JOBS` | 动态 | 单元测试并行度（**IO 密集型**；不设则按实测吞吐自适应 4~12 路） |
| `MW_SKIP_AI_PROBE` | — | 跳过 AI 探活（离线自检用） |
| `MW_AI_EFFORT` | `low` | Claude CLI 思考强度（`low`/`medium`/`high`/`xhigh`/`max`）；`default`/`none` 不传 `--effort`，用 CLI 默认值；空值等同默认 `low`；**非法值回落 `low` 并在自检 `[AI 通道]` 置红** |
| `MW_PROBE_NO_CLOUD` | — | `probe=True` 时跳过 firecrawl/keenable 云端兜底（变异回归默认开） |
| `MW_FC_PACE_FILE` | `~/.market-watch-firecrawl-pace.json` | firecrawl 配额窗口文件覆盖（测试隔离用） |
| `MW_NO_LOCK` | — | 跳过 run 锁（仅调试） |
| `MW_HOST` | `127.0.0.1` | webui 监听地址（容器里需 `0.0.0.0`） |
| `MW_HOST_ALLOW_REMOTE` | — | 允许 webui 绑非回环地址（它无认证，慎用） |
| `MW_PORT` | `8787` | webui 端口 |

`MW_AI_EFFORT` 控制主链 `claude -p` 的思考强度（含生产轮次与自检
`[AI 通道]` 冒烟）；收盘后的调研 Agent（`agent/`，走 claude-agent-sdk）
不读这个变量。需要 claude CLI 支持
`--effort`（2.1.x 实测支持）；CLI 不识别该参数时冒烟会空输出、
自检 `[AI 通道]` 置红。launchd 部署时，环境变量要写进 plist 的
`EnvironmentVariables`（shell 里 `export` 不会进定时任务）。

---


## 数据源

| 源 | 用途 | 备注 |
|---|---|---|
| 东方财富 `push2*` | 主源：指数、板块、资金流（`f62` 主力净额、`f184` 占比、`f104/f105` 涨跌家数） | 会间歇性抖动 |
| 腾讯 `qt.gtimg.cn` | 备源：指数与港股价格 | 无资金流字段 |
| 新浪 `hq.sinajs.cn` | 备源：指数价格 | 需 `Referer` |
| 新浪 `newSinaHy.php` | **板块降级源**：行业分类（49 个粗分类） | 仅在东财板块列表整段不可达时启用；无 `f62`/`f184`/`f104`/`f105`，推送与面板会标注「降级自新浪行业粗分类，名次仅供参考」 |

**降级链**：东财多主机轮询 → 代理 → firecrawl → keenable（两级云端兜底，
互相独立：firecrawl 5xx/限流时 keenable 仍可从另一个云端出口取数）。
主机失败进入 5 分钟冷却（按连续失败次数指数退避，封顶 1 小时），
到期后半开探测自动恢复。

**成分股缓存**（`state/cache/members/`，TTL 7 天）：冷启动/过期后热点榜
会先以子集运行（推送标注「成分股未取全」）。可运行
`python3 tools/warm_members.py` 走代理并行预热（全市场约 1058 个板块，
实测 74s；`--limit N` 只预热前 N 个，调试用），之后各轮直接命中。
launchd 每日 08:30 跑一次；非交易日且缓存 <5 天、期间无交易日时自动跳过，
缓存接近 TTL 或工作日漏跑时会在周末补跑。

每次**完整**运行会在 `state/cache/` 下写一份 marketwarm-status.json 状态文件
（0600，含 `ts/rc/reason`）；`--limit` 调试运行不覆盖它。自检 `[预热任务]` 在
rc≠0 或按**交易日**计龄超过 36h（08:35 前不把当天算作错过）时置红；
除 members 缓存和这份状态外，其它运行状态仍在临时沙箱。

**代理怎么配**：环境变量 `MW_PROXY`（如 `socks5h://127.0.0.1:1080`）优先，
其次 `conf/config.json` 的 `proxy` 字段。配置文件在每轮取数进程启动时读取，
改完**下一轮自动生效**，不需要重载 launchd。fake-IP（TUN/透明代理）宿主机
必须用 `socks5h://`：普通 `socks5://` 会把本机解析出的 `198.18.x.x` 发给
代理，必然超时。

> **TUN / 透明代理宿主机**（Clash、Surge 等的 fake-IP 模式）：
> 本机 DNS 会把所有域名解析到 `198.18.x.x`，直连成败由代理规则决定，
> 且 HTTPS 与 HTTP 的连通性可能完全相反。系统按**协议**分别记录主机
> 健康度与站点熔断：HTTPS 被 RST 不会连累明文 HTTP 候选，站点级短路
> 也只跳过直连、云端兜底仍会尝试。自检的 `[数据源]` 段在此时会提示
> 「DNS 为 fake-IP」以及是否「经明文 HTTP 备用主机取到」。

> 板块数据（`90.BKxxxx`）**以东财为主源**。东财板块列表整段不可达时，
> 涨跌榜会降级到新浪行业粗分类，并在推送与面板**明确标注降级源与
> 缺失的资金字段**；两源都不可用时标注「无实时报价」，不编造数字。

---


## 已知限制

- **调度平台**：macOS 用 `launchd`；Linux/容器用内置 `src/scheduler.py`
  （见 README 的「常驻（Docker / Linux）」一节与 `Dockerfile`）。Windows 未支持
- **板块数据以单源为主**：东财提供完整口径；其不可达时仅有新浪行业
  粗分类降级（无资金/涨跌家数字段），已在推送中标注
- **资金流字段无替代**：`f62`/`f184` 是东财独有加工数据
- **节假日表**：内置 2026–2027 年 A 股与港股假期，到期前需更新

---

