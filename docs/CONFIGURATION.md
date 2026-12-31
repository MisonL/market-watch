# 配置、数据源与已知限制

## 环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `MW_DIR` | `~/.market-watch` | 数据根目录（容器里设 `/app`） |
| `MW_PROXY` | 未设置→读 config.json | 代理地址，如 `http://127.0.0.1:7890`。**变量出现即生效，空串也算显式值**（`MW_PROXY=` 表示"不用代理"并覆盖 config.json 的 `proxy` 字段） |
| `ANTHROPIC_API_KEY` | 空 | claude CLI 的凭据；出现即视为"AI 已部署"的证据（见「容器部署」一节）。容器里经 `.env` 注入 |
| `MW_LAUNCHD_PREFIX` | `com.mison.market` | launchd 标签前缀；容器里决定自检「生产语境」认的 label（`<前缀>selfcheck`），迁移自自定义 label 的部署需要同步 |
| `MW_LAUNCHAGENTS` | `~/Library/LaunchAgents` | launchd plist 目录覆盖（沙箱/异机部署用；自检按此目录对账定时任务与 watch plist 的环境变量） |
| `MW_FULL` | — | 变异测试强制全量 |
| `MW_ONLY` | — | 只跑指定变异体（`a\|b\|c`） |
| `MW_JOBS` | 3 | 变异测试并行度（**CPU 密集型**，刻意取小） |
| `MW_TEST_JOBS` | 动态 | 单元测试并行度（**IO 密集型**；不设则按实测吞吐自适应 4~12 路） |
| `MW_SKIP_AI_PROBE` | — | 跳过 AI 探活（离线自检用） |
| `MW_AI_EFFORT` | `low` | Claude CLI 思考强度（`low`/`medium`/`high`/`xhigh`/`max`）；`default`/`none` 不传 `--effort`，用 CLI 默认值；空值等同默认 `low`；**非法值回落 `low` 并在自检 `[AI 通道]` 置红** |
| `MW_AI_DRIVER` | `sdk` | AI 调用驱动：`sdk` = 经 `src/ai_sdk_run.py` 桥用 claude-agent-sdk 驱动同一 CLI；`cli` = 直接 exec CLI（回退开关，**不带头信号后的后代清理**）。**非法值按 sdk 处理并在自检置红**。`cli` 回退同时要保证 CLI 自己的凭据路径可用（`~/.claude/settings.json` 或真实环境变量）—— sdk 桥把 `CLAUDE_CONFIG_DIR` 重定向到 `state/claude`，磁盘 settings 不再被读取 |
| `MW_AGENT_PY` | — | 指向**预构建 venv 解释器**时，`agent/run.py` 直接 `python -m mw_agent`（容器只读镜像层跑不了 `uv run` 的写路径，且不要求装 uv）。**设了却不存在会指名报错**，不静默回落 uv |
| `MW_PROBE_NO_CLOUD` | — | `probe=True` 时跳过 firecrawl/keenable 云端兜底（变异回归默认开） |
| `MW_NO_CLOUD` | — | 设为 `1` 时**彻底**关闭 firecrawl/keenable 两家按量计费的云端出口（代理层照走，免费源照走）。给"要真数据、不花钱"的场景：变异回归（426 轮自检，原先每轮 1~3 次付费调用）、离线自检。**生产不要设**（会让第三级兜底消失） |
| `MW_FC_PACE_FILE` | `~/.market-watch-firecrawl-pace.json` | firecrawl 配额窗口文件覆盖（测试隔离用） |
| `MW_NO_LOCK` | — | 跳过 run 锁（仅调试） |
| `MW_HOST` | `127.0.0.1` | webui 监听地址（容器里需 `0.0.0.0`） |
| `MW_HOST_ALLOW_REMOTE` | — | 允许 webui 绑非回环地址。**必须同时给 ≥16 字符的 `MW_PANEL_TOKEN`**，否则拒绝启动（2026-12-15 起；2026-12-17 起加长度门槛） |
| `MW_PANEL_TOKEN` | — | 面板令牌。设了就对**每个请求**校验（`?t=`、`X-Panel-Token` 头或 `mw_panel_tok` cookie；`hmac.compare_digest` 常量时间比较）。**容器部署必须设**（它绑 `0.0.0.0`）；宿主回环部署可不设（历史行为）。首次用 `/?t=<token>` 打开会下发 cookie 并 302 去掉地址栏里的 token |
| `MW_FREE_SECTORS` | `1` | 板块列表与**成分股**是否先走免费接口 `data.eastmoney.com/dataapi/bkzj`（一次给全，零成本）。设 `0` 整段关闭、回到 push2 + 云端付费兜底。**倍率**：`f3/f8/f10/f24/f69/f184` ÷100，`f6/f62/f66` 原始元；东财响应里的 `f1` 是**小数位数**（板块 f1=2、B 股 f1=3）—— 若以后用这条路供**价格**，必须按 `f1` 换算，固定倍率会错 10 倍 |
| `MW_PORT` | `8787` | webui 端口（容器里**还要同步改 compose 的 `ports`**，它写死 8787） |
| `MW_PROD_DIR` | — | 显式指定"生产根"（自检据此区分生产与沙箱）。容器里默认取 `MW_DIR`，取不到用 `/app`；宿主默认 `~/.market-watch` |
| `MW_AGENT_TIMEOUT_S` | `2700` | 调研 Agent 单轮超时（秒），夹在 600~2900。默认 45 分钟：2026-12-16 由 1800 上调（当天 17:50 那轮跑到 30 分钟整点被掐）。**必须小于** `scheduler.MAX_RUNTIME['agent']`(3000)，且**大于** `AGENT_HARD_CAP`(2400) |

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

⚠️ 自检 `[网络降级链]` 按「使用痕迹」判定可选能力缺失：firecrawl 的
痕迹包括 `state/cache/firecrawl_fail.json`（失败记录；成功调用也会
写入 `ok_ts`，文件保留不删）、CLI 凭据目录
（`~/Library/Application Support/firecrawl-cli` 或
`~/.config/firecrawl-cli`）、`FIRECRAWL_API_KEY`。
决定**弃用** firecrawl 时请删掉该记录文件（或整段缓存），否则自检会
持续按「用过、后来坏了」置红；同理 keenable 的痕迹是
`state/cache/keenable_usage.json`。

**边缘 IP 钉住的失效切换**（`state/cache/edge_pins.json`）：同一 IP 连续
连接失败 2 次换下一个候选，候选全试过一轮都失败则进入 **600s 的"不钉"
窗口**（`EDGE_BYPASS_S`，2026-12-24）—— 窗口内请求不带 `--resolve`，改走
系统解析（可能落到 IPv6 或另一条边缘），窗口过后自动恢复钉住。起因是
`[实测]` 12-24 09:30 起本机到 `push2/push2delay/push2his` 的连接被上游
回绝（curl `000`），而裸系统解析当天 11:47 仍回过 `200 / 0.14s`；钉住的
候选重新解析拿到的还是同一批 IPv4 边缘，等于把"另一条路"堵死，当天为此
烧掉 firecrawl 26 次、keenable 10 次。

**成分股缓存**（`state/cache/members/`，TTL 7 天）：冷启动/过期后热点榜
会先以子集运行（推送标注「成分股未取全」）。可运行
`python3 tools/warm_members.py` 并行预热（全市场 1071 个板块，
`[实测]` 2026-12-24 免费列表；`--limit N` 只预热前 N 个，调试用），
之后各轮直接命中。

> **指数行情有免费兜底**（2026-12-24 加）。`quotes()` 拿不到指数时（主源 + EM
> 备用都失败）先走免费接口 `data.eastmoney.com/dataapi/bkzj/getbkzj`
> （`code=i:<secid>`，**每个 id 都要带 `i:` 前缀**，一次批量拿全），再走腾讯/
> 新浪。免费源与 push2 同源同字段（含 f62 / f104 / f105 / f184），而腾讯/新浪缺
> 这几列，所以顺序是「免费 → 腾讯/新浪」。`[实测]` 同分钟 6 个配置指数逐字段
> 一致，仅 `f2/f3/f4/f24/f184` 是 ×100 定点；港股这四项免费源给 0、push2 给
> None，代码里归回 None。个股**没有**免费形态（`i:1.600519` 回 rc=102）。

> **成分股名单有 25 个板块天生取不全**（2026-12-24 实测口径）。免费接口
> `data.eastmoney.com/dataapi/bkzj/getbkzj` 对成分股**不分页**：声明
> total>600 的板块每次恰好回 600 行（BK0596 3898→600、BK0800 761→600），
> `pn/pz/pageNo/pageSize/start/offset/num/limit/sortColumns/po` 全部无效。
> `hot.members()` 因此把「本轮行数已达 600 且仍少于声明数」判成**接口截断**：
> 每天只重试一次（不是每轮 5 分钟）并记一条每日日志，缓存按已取到的部分
> 保留 —— 这些板块参与热点榜是**按子集**算的（`FREE_MEMBERS_CAP`）。
> 原先它被当成"翻页半途失败"，那 4 个已进候选池的大板块 7 天里刷了 146 条
> 「缓存标记为 5 分钟后重试」，而重试一条新代码都补不到。

> 这些板块的截断状态登记在 `state/cache/members_capped.json`（30 天没再登记
> 自动清掉），`hot.analyze()` 把它与候选池取交集后放进 `members_capped`，推送
> 段头据此加一句「其中 N 个板块的成分股按接口上限只取到 600 只，热点参与按
> 子集算」（`_sector_coverage` 的包装层负责并进已有括号，brief / 兜底模板 /
> AI 输出补齐三处一起生效）。

> **命中缓存的 600 只也算截断**（2026-12-27）。`[实测]` 上线后推送只说
> 「其中 1 个板块」，而 `state/cache/members/` 下正好 600 只的缓存有 **25 份**：
> 登记只在真重拉时发生，其余 24 份要等各自 7 天 TTL 到期才补上 —— 披露数字
> 落后一周。于是 `members()` 读缓存时按「长度正好等于硬顶」推断登记
> （`decl=0` = 声明数未知；已有真实 `decl` 时不被推断值覆盖）。
> 这个判据站得住：`[实测]` 1063 份缓存里长度 595~599 的一份都没有。

> **没配代理也会预热**（2026-12-23 改）。此前脚本在 `MW_PROXY` 为空时直接
> `return 2`（注释写"只走代理，不拿本机 IP 空撞"），但那条前提已经不成立：
> `[实测]` 12-23 12:38 生产容器内（`MW_PROXY=''`）随机 30 个板块调
> `hot._clist("b:BKxxxx","f12")` → **30/30 有数据，均 0.18s、p95 0.33s**，
> 全量按此约 3 分钟；`marketlib.clist()` 对 `b:BKxxxx` 本来就先走免费源。
> 12-22 15:10 停用代理后 members 曾**零写入**（`find -newermt` = 0）。
> 影响不是"缓存立刻作废"——`[实测]` 13:50 生产 1051 个 members 里只有 1 个过期，
> 过期板块由盘中按需拉取兜住；代价在每轮 `MEMBERS_BUDGET=40s` 封顶，
> 过期板块一多就重演 12-01 的"候选池缺席、热点榜出子集"。
> 现在无代理时保留直连口径继续预热，
> 有代理时仍强制走 `proxy_json`（行为不变）。
> `[实测]` 用新镜像起一次性容器只读挂载补丁文件跑 `--limit 40`：
> 免费列表 1071 个板块、`DONE ok=40 miss=0 err=0`。

> **AI 每次调用的 token 用量进日志与流水**（2026-12-28）：日志行
> `AI 调用：… 耗时 Xs · 原始 N 字符 · tokens 入 A 出 B（缓存读 C）· 估算成本 $…`，
> 其中「估算成本」是 CLI 自报的 `total_cost_usd`（按它自己的价目表，接网关模型时
> 实际账单另算），而且它是**会话累计** —— 所以按「本次 − 上次」差分后才落盘
> （`ai_cost_seen.json`；换会话或累计变小按本次全部）。`[实测]` 同会话连续两次：
> call1 `in=37370 out=53 缓存读=1088 $0.3775` → call2 `in=85 out=3 缓存读=38400
> $0.4169`。**提示缓存 TTL 约 5 分钟、与 300s 轮间隔贴线**，生产各轮多数是
> `in≈38k`（系统提示/工具定义全价重算，如 13:35 `入 38175 出 759 缓存读 94016`）
> —— 每轮成本主要就是这 38k，命中缓存时才掉到 85，
> `state/history/runs.jsonl` 的 end 记录带 `ai_in / ai_out / ai_cache_read /
> ai_cost`（缺省不写：取不到用量不冒充 0）。`原始 N 字符` 是 stream-json
> **事件流**长度（含逐字 delta），不能当规模看 —— 规模以 `tokens 入/出` 为准。
> 累计成本的查看：`python3 -c "import json;print(sum(json.loads(l).get('ai_cost') or 0 for l in open('state/history/runs.jsonl')))"`

> **A 股指数与板块行情也是免费优先**（2026-12-28）：`quotes()` 先问
> `data.eastmoney.com` 的 `i:<secid>` 快照，取不到才走主机/付费兜底。
> `[实测]` 12-28 早盘（12-19 的出口封锁未解、push2 直连全灭）每轮 21 个标的
> 都要经 `cj` 掉进 firecrawl，09:17/09:22 两轮就记了 `firecrawl ok=11`（付费）；
> 而免费快照与 push2 同分钟逐字段对比：指数六条全同（12-24），板块
> `90.BK1036/1037` 的 f2/f3/f6/f24/f62/f104/f105/f184 **八项全同**（12-28）——
> 每轮 21 个标的里有 12 个是 watch 板块，这才是大头。混批也可以
> （`code=i:1.000001,i:90.BK1036` 一次回两行）。
> 不接管的两类：港股仍走腾讯（那条链本来就免费，且 `alert` 对 HK 行的 `_src`
> 有专门判据）；个股没有免费形态（`i:1.600519` rc=102、`90.BK1036` 不带 `i:`
> 也 rc=102）。`MW_FREE_SECTORS=0` 可一键关掉。

> **免费接口有失败冷却**（2026-12-27）：`data.eastmoney.com` 是板块列表主扫 /
> 成分股 / 指数兜底三条链的**首选**，走独立直连（刻意不进 `cj()`，否则一失败就
> 掉进付费兜底）—— push2 那套 dead_hosts/熔断/冷却管不到它。
> `[实测]` 挂死一次要白等 20s（成分股）/15s（指数），而 `MEMBERS_BUDGET=40s`
> → 挂两次吃光一轮预算、候选池塌成子集。现在传输层失败（curl 非 0 / 空响应 /
> 非 JSON）会武装冷却 `state/cache/em_free_cool.json`：300s 起、每次连续失败
> +300s、封顶 900s，期间一个字节都不发；成功一次即清零。
> 「合法 JSON 但没数据」（`rc=102`、`diff` 空）**不算失败** —— 那是查询没数据，
> 拿它冷却会因一次空查询关掉全天免费通道。失败次数计进 `source_stat` 的
> `em_free_cool`，面板可查。

> **免费渠道的日用量进 `state/cache/source_stat.json`**（2026-12-27）：
> `em_free_members / em_free_sectors / em_free_quote` 三个键按天累计，面板
> `/api/status` 的 `sources` 字段直接读它。此前免费接口扛了 12-25 全天 883 个
> 板块的成分股，而账上只有 `em*/em_push2*` 四个付费键，"省了多少"查不出来。

> **「每日一条」的去重名单 `perm_dead_warn.json` 只留当天**（2026-12-27）：
> 判据本来就是「值 == 今天」，隔日条目永不命中；不清会只增不减（实测积到
> 1755 条 / 75KB，且每报一条新日志都要整份读改写）。自检跑的是真实取数路径，
> 所以入口把这份名单**也**重定向到临时文件（`_sc_daily_once_<pid>.json`，跑完删除）
> —— 否则自检会吃掉当天的键、而 `M.LOG=devnull` 又把文字吞掉，真故障那天
> watch.log 里连一行诊断都不剩（实测 12-27：`hit|em_free_quote` 被两次自检写掉、
> 日志零行）。副作用判据 `_pdw_verdict()` 按三态认账：指向临时=正常、
> 指向生产=屏蔽没生效（报）、指向别处=探针没还原（报）。

> **休市日 watch.log 每日一条**（2026-12-27）：原先每轮（300s）写一行
> 「非交易日」，实测 12-27 全天 172 行里 163 行（94%）是这一句。逐轮存活证据
> 本来就在 `state/history/runs.jsonl`（`status=not_trading_day`，12-26 有 576 条），
> 日志不需要重复它。
launchd 与容器调度器都每日 08:30 跑一次；非交易日且缓存 <5 天、期间无
交易日时自动跳过，缓存接近 TTL 或工作日漏跑时会在周末补跑。

每次**完整**运行会在 `state/cache/` 下写一份 marketwarm-status.json 状态文件
（0600，含 `ts/rc/reason`）；`--limit` 调试运行不覆盖它。自检 `[预热任务]` 在
rc≠0 或按**交易日**计龄超过 36h（08:35 前不把当天算作错过）时置红；
例外是旧版 warm 留下的 `rc=2 / reason="proxy not configured"` —— 那是
2026-12-23 前「无代理直接退出」的已废弃部署形态，按 `ℹ️` 放行（换镜像时
自检可能与新版 warm 同时启动，读到昨天旧状态不应假红）；缓存是否失效由
`[成分股缓存]` 的 TTL/过期判据独立兜底，其余 rc≠0（含代理配了却坏了）
仍置红。除 members 缓存和这份状态外，其它运行状态仍在临时沙箱。

### 会话轮换（`conf/config.json` 的 `ai_fresh_session_in`）

上一 AI 轮输入 token 达到该值时，本轮首调自动开新会话（防止全天 resume
把历史重放撑爆成本；12-30 调研稿落地，默认 `80000`）。热停：设 `0` 或负数
回到「全天一个会话」；键缺失/写坏取默认。**不在 .env**——改的是
`conf/config.json`，下一轮生效、无需重启。轮换发生的轮会在 watch.log 打
「会话轮换」并在 runs 行记 `ai_rot`，自检 `[会话轮换上限]`/验收段直接读这些。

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

> **出口隧道（`mw-socks190`）现状（2026-12-19）**：81.4 上的
> `mw-socks190.service` 是到旧出口机 `172.16.81.190:22` 的 SOCKS 隧道
> （`-D 172.17.0.1:11080`，容器用 `MW_PROXY=socks5h://172.17.0.1:11080`）。
> 那台机器已下线（`No route to host`），但 unit 里 `Restart=always
> RestartSec=5` 让它每 5 秒重试一次 —— 一天约 **2.2 万次**失败重启、
> 10 万行 journal，把真信号埋了。替换机尚未到位（IP 也要改），所以
> **已 `stop` + `disable`**（unit 文件原样保留），不再空转。
> · ~~代价：无~~ —— **2026-12-22 实测推翻了这个判断**：留着死代理确实拖慢取数。
>   当天 `watch.log` 里 3 次「代理连续失败 16 次（push2his）」、4 次「主机判死」、
>   3 次靠 firecrawl 兜底救回，两个慢轮的**取数**就吃掉 22s / 28s
>   （`取数吃掉 22s，AI 只剩 218s`），自检里 `代理配置了但当前不通` 常驻 ⚠️。
>   现在（12-22 起）生产 `/home/qdm/market-watch/.env` 写的是 **`MW_PROXY=`（空串）**：
>   本程序的口径是「环境变量存在即优先，哪怕空串」（见 `src/marketlib.py` 里
>   `_env_proxy` 上方的注释），空串会盖掉 `conf/config.json` 里的 `proxy`，
>   等于干净停用，而不是让每轮去撞一个没人监听的端口。
>   板块列表等本来就走 `data.eastmoney.com` 免费接口，不依赖隧道。
> · 顺带收了这台机器的 journal：原先没有任何上限配置（`SystemMaxUse`
>   默认取容量的 15% ≈ 29G，等于永不回收），一次空转就堆到 683M。
>   现加 drop-in `/etc/systemd/journald.conf.d/50-mw-cap.conf`：
>   `SystemMaxUse=200M`、`SystemMaxFileSize=32M`、`MaxRetentionSec=1month`，
>   回收后实际 181M。`docker` 单元近 14 天的记录清理前留了一份
>   `/home/qdm/journal-keep/docker-14d-before-vacuum-20261219.gz`（176K）；
>   容器自身日志是 `json-file`（50m×3 轮转），不受 journald 影响。
> · 恢复办法（替换机就绪后）：改 unit 里的目标 IP，
>   `sudo systemctl daemon-reload && sudo systemctl enable --now mw-socks190`，
>   再把 `.env` 里的 `MW_PROXY=` 改回 `MW_PROXY=socks5h://172.17.0.1:11080`
>   并 `docker compose up -d`（只改 `.env` 不重启不生效），
>   然后 `ss -ltn | grep 11080` 应见监听、容器内
>   `curl -s -m 5 -x socks5h://172.17.0.1:11080 https://push2.eastmoney.com` 应通。

> 板块数据（`90.BKxxxx`）**以东财为主源**。东财板块列表整段不可达时，
> 涨跌榜会降级到新浪行业粗分类，并在推送与面板**明确标注降级源与
> 缺失的资金字段**；两源都不可用时标注「无实时报价」，不编造数字。

---

## 容器部署（Docker / Linux）

容器里没有 launchd，调度由 `src/scheduler.py` 接管。它复现的 launchd
语义与容器专属行为：

- **同一 job 不并发**、**webui 常驻 + 退避重启**（见 scheduler.py 文档）；
- **日历任务**（`DAILY_AT`）：`warm` 每天 **08:30**、`selfcheck` 每天
  **10:35** 墙钟触发（对齐 launchd 的 `StartCalendarInterval`），不是
  "从容器启动时刻起算 86400s"；`selfcheck` / `warm` 另外启动即跑一轮
  （`RunAtLoad`）。selfcheck 之所以必须给墙钟槽（2026-12-24）：它原先只有
  间隔语义 → 触发时刻锚在容器启动那一刻（实测 12-19 部署 20:07、12-23 部署
  20:10，自检就永远 20:11 跑），而 `[数据存活/回退链]` 要的是"同一小时内
  有没有成功取数" —— 盘外跑只会记「非盘中，本轮跳过」，等于那条存活检查
  从上线起没真正执行过一次。10:35 落在连续竞价时段内。
- 日历槽到点时若上一轮还在跑，调度器**保持到期、结束后补跑**
  （`_held_next`，对齐 launchd 的合并延后语义；2026-12-15 改，此前是跳过
  该槽、推到次日 —— 对 warm 意味着当天开盘前完全不预热）。
- **推送语境由调度器注入（仅容器内）**：`XPC_SERVICE_NAME` 按 job 注入
  （selfcheck → `<MW_LAUNCHD_PREFIX>selfcheck`，agent →
  `com.mison.marketagent`）。容器里没有 launchd、这个变量天然不存在，
  而两处推送守卫都是**白名单**——不注入的话，自检 rc=1 的 webhook 告警
  和 agent 摘要推送会**静默不发**。注入只在容器环境发生（镜像写死
  `MW_CONTAINER=1`，或 `/.dockerenv`/`/run/.containerenv` 标记）：
  launchd 主机上手工/cron 启动调度器**不会**注入，手工运行不会被当成
  生产语境。⚠️ 但 `analyze.py` 的推送**没有**语境闸门，手工跑会真实
  推送（演练先 `touch state/DRY_RUN`）。
- **本机角色用 `state/STANDBY` 声明（冷备专用）**：割接后不再生产播报的机器
  （现在是这台 Mac）`touch state/STANDBY` 即可。自检新增 `[部署角色]` 一节，
  并把 7 处**因角色而必然红**的判据（定时任务 / WebUI 应答 / 投递结果 /
  自检漏跑 / 调研 Agent / 采集新鲜度 / 预热任务）降为 `ℹ️` 并计入「不适用」。
  为什么要有它：12-22 首次冷备演练实测 `fails=16`，其中一条写的是
  「读者**没收到这几条**」—— 而读者全收到了（生产在 81.4 容器），
  这种假红会让人去查不存在的故障，也把当时的**真**缺陷（冷备的解释器
  装不上 `claude_agent_sdk`，接管后每轮 AI 退化）淹掉。
  ⚠️ 边界：**生产容器里不要放这个文件** —— 没有它 `_standby_gate()` 恒为
  False，吞不掉任何生产告警（`tests/test_standby_role.py` ① 钉住）。
  反向自洽也守着：标着冷备、今日却真有 `ok:true` 推送记录 → 照样 `❌`
  （要么忘了删标记，要么两处同时在推）。接管时**先删 `state/STANDBY` 再启 job**。
- **数据卷**：compose 用 named volume（`mw_state`/`mw_logs`）承载
  `state/` 与 `logs/` —— 容器 UID 10001 对 named volume 首启即可写，
  避免 Linux 上 bind-mount 目录被 docker 建为 root:root 的启动失败。
  备份用 `docker compose cp`，`state/` 是推送去重记账，别 `down -v`。
- **云兜底归因（`state/cache/fallback_stats.json` 的 `hosts` 段）**：自检与面板的
  `云端兜底（今日）` 一行带 `主要在 hostA 6 / hostB 3`。这是**按主机的尝试归因**，
  与 `ok/fail` 通道账本视角不同（网关重试/解析失败在通道内部另计），两边数对不齐
  是预期行为，不是记账错乱；主机键上限 8 台、跨日清零。要查"谁在烧付费通道"看这个。
- **AI 用量（今日，面板首屏 / `/api/summary` 的 `ai` 段）**：`runs.jsonl` 里带
  `ai_in/ai_out/ai_cache_read/ai_cost` 的行汇总。口径 `marketlib.ai_usage_rollup()`：
  **"有键才算一次"**（runlog 没用量就不写键），bool/非数值退化成 0，成本 4 位小数；
  `max_in/max_in_slot` 挂当日最大单次输入——「日会话累积 + 缓存过期」的直接读数。
- **可选能力按"使用痕迹"判红**：firecrawl / keenable / claude CLI 在
  **从未部署**的容器里缺失 → `ℹ️`（部署形态，不是故障）；本机有使用
  痕迹（firecrawl 失败记录、keenable 用量文件、`~/.claude`、
  `ANTHROPIC_API_KEY`）却缺失 → ❌（nvm 升级事故形态）。
- **计划窗口（`sectors.json` 的 `deadline_dates`）**（2026-12-28 起**已取消计划**）：
  取值为 `[]` 表示「显式取消」—— 自检 `[计划窗口]` 打
  `ℹ️ 计划窗口已取消（deadline_dates: []）`，**不置红**，截止提醒不启用。
  判据读**原始 sectors.json**（不是 `config()`，后者把缺键/坏形状都吞成空），
  所以下面三种真事故仍会 ❌ 置红、不会被"已取消"掩盖：
  ① `deadline_dates` **键丢了**（配置被覆盖/丢档 —— 变异体 `deadline-key-missing`）；
  ② 值不是 list（裸字符串会被逐字符遍历/回空 —— 变异体 `deadline-dates-scalar`）；
  ③ list 里有非 ISO 日期的元素，或截止日落在**休市日**（当天 `analyze` 早退，
  一条提醒都不会产生）。
  有日期时：全部过期是正常状态，只打 `⚠️ …（非故障，不置红）`；
  要恢复计划就把最后一日填回去（**必须是交易日**）。
- **全新卷首跑**：成分股缓存为空且预热尚无完成记录 → 记「未验证」
  （warm 首轮要几分钟，自检先到是常态），预热跑完后按正常口径判定。

`.env`（`cp .env.example .env`）是容器里注入可选变量（AI key / 代理）
的入口；compose 用 `env_file` 注入，**只注入真实出现的变量** —— 别在
compose 的 `environment:` 里写 `MW_PROXY: ${MW_PROXY:-}`，那会在未设置
时注入空串，把 `conf/config.json` 的 `proxy` 静默覆盖掉。

---


## 已知限制

- **调度平台**：macOS 用 `launchd`；Linux/容器用内置 `src/scheduler.py`
  （见 README 与 `Dockerfile`）。Windows 未支持
- **板块数据以单源为主**：东财提供完整口径；其不可达时仅有新浪行业
  粗分类降级（无资金/涨跌家数字段），已在推送中标注
- **资金流字段无替代**：`f62`/`f184` 是东财独有加工数据
- **节假日表**：内置 2026–2027 年 A 股与港股假期，到期前需更新
- **东财直连在服务器侧被封（2026-12-19 实测）**：TLS 握手成功后**空回复**
  （`curl: (52)`），换 UA/Referer/协议/主机名均无效 —— 是**出口 IP 的应用层
  封锁**。因此容器部署下东财数据只能走 firecrawl → keenable 的**付费**兜底；
  腾讯/新浪/同花顺/百度四路直连免费可用，但字段少（无 f62/f184 等东财独有
  加工数据）。免费代理层 `MW_PROXY` 指向的隧道上游已下线（`mw-socks190`
  已 disable），留着配置以便上游恢复后自动接上。证据与复评条件见
  `docs/process/2026-12-19-free-channel-audit.md`

---

## 运行期自适应（无需配置）

两个机制会自动调优，出问题时看自检与面板即可：

- **补取熔断**（`state/cache/clist_repair.json`）：板块列表出现跨页重复时，
  `clist` 会先换页宽、再退回原页各补一次。实测命中率约 10%，而缺口补扫已把
  涨跌两端按全市场排序锁死，缺那 1 行不影响名次。所以**连续 3 轮补不到任何
  行**后，该列表冷静 1 小时（期间只报缺口、不发请求）；任何一次补到就清零。
- **云端兜底统计**（`state/cache/fallback_stats.json`）：按天记 firecrawl /
  keenable 的成功与失败。自检打一行 `ℹ️ 云端兜底（今日）：…`，**不参与置红**
  ——那是外部服务的健康度；面板「总体状态」同一份数据。

兜底链的固定顺序是 **直连（多主机按健康度轮转）→ 本地代理 → firecrawl →
keenable**，每一级有自己的冷却与半开探测；`tvly` 未接入本项目链路。
