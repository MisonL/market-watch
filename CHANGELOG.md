# 更新日志

格式参考 Keep a Changelog；版本用日期 tag `release-YYYY-MM-DD`。

## [Unreleased]
### Added

- **自检新增 `[部署角色]`：冷备机器不再被 16 条假红淹没**（2026-12-22）。
  `[实测]` 割接后第一次在 Mac 上跑冷备演练（先 `touch state/DRY_RUN` 防推群）：
  `RESULT rc=1 fails=16`。其中 12 条属"角色必然"（job 全 disabled、面板没起、
  账本停在 12-14），**1 条是假告警** ——
  `❌ 槽位漏投（滚动 24h 窗）… 读者**没收到这几条**`，而读者全收到了（生产在
  81.4 容器推）；**2 条是真问题**，被淹在里面：冷备解释器装不上
  `claude_agent_sdk`（接管后每轮 AI 退化，已按镜像同版本 0.2.165 补装）、
  `agent/uv.lock 0o644` 被当成我们的 umask 缺陷。
  机制：`state/STANDBY` 存在 → 7 处因角色必然红的判据降为 ℹ️ 并计入**不适用**
  （按段去重）。安全边界：生产没有这个标记 → `_standby_gate()` 恒 False，
  **吞不掉生产告警**；并且反向自洽 —— 标着冷备却今日真推成功 → 照样 ❌
  （两处同时在推是要拦的）。`docs/CONFIGURATION.md` 写了用法与"接管前先删标记"。

- **`tools/safe_redeploy.sh`：把「安全重启」从人肉 checklist 变成脚本**（2026-12-22）。
  今天为部署手写了两次监视器脚本，每次都靠脑子记「避开在途轮次 / 避开
  16:05-17:55 代理窗口 / 等 healthy / 读自检 RESULT / 失败回滚」—— 漏一条就是
  盘中掉一轮推送。脚本固化四条边界：无在途 `analyze/collect` 才动手；
  代理窗口内直接拒绝（`FORCE_WINDOW=1` 才越过）；`compose config` 校验不过
  立刻还原备份；等不到 healthy 自动回滚成原 tag 再起来。
  `[实测]` 宿主上 `--dry-run` 正常输出、镜像不存在时 `rc=1`（先写日志再单独取
  `$?`，没踩管道退出码的坑）、`NOT_BEFORE` 等待分支生效。
  `docs/RELEASE.md` 第 4 步已指向它。

- **`audit-trail-stops` 变异体在 Linux 不再跳过**（2026-12-22）。注入器原先
  要求沙箱里已有 `state/history/runs.jsonl` 与 `logs/watch.log`，缺任一个就
  `return False` → 报「锚点未匹配，跳过」；而 Linux 副本是 rsync 时排掉
  `logs/` 的，所以这条**只有 macOS 验得到**（昨天全量 429/0/1 里那 1 就是它）。
  改成缺文件就按场景合成（runs 缺 → 造一条 4 小时前的记录；watch.log 缺 →
  建目录补一条当下时刻的行；末行不是 JSON 也照样换掉）。
  `[实测]` 删掉远端副本的 `logs/watch.log` 后单跑：
  `✅抓住 audit-trail-stops (rc=1, ❌行=2, 段=[执行流水新鲜度],[状态文件权限])`，
  空操作对照干净 → **跳过项归零**。

- **AI 会话原文加保留期（`marketlib.prune_ai_sessions`，7 天）**（2026-12-22 巡检）。
  `[实测]` 生产 `state/claude/projects` 14M + `state/claude-agent/projects` 8.6M，
  每个交易日固定 +1.3~1.4MB（12-16/17/21/22 当日会话 1.42M/1.42M/1.32M/1.35M），
  此前**没有任何保留期**：一年 400~500MB，且跟着 state 卷走、容器重建也不清。
  挂在 `collect.main` 的 `rotate_logs` 之后（collect 每 5 分钟必跑一轮）。
  四条硬约束：过期才删、**账本在用的 id 永不删**、只进 `claude*/projects/**`
  （`backups`/`sessions` 不碰）、账本读不出 id 时整轮不删（宁可不清，也不能把
  正在 resume 的会话删掉——症状会是下一轮 AI 调用失败，起因却看不出来）。
  守卫 `tests/test_prune_ai_sessions.py`（两处变异分别报
  `账本在用的 session_id 被删（resume 会当场失效）` 与
  `账本损坏时行为异常`）。

- **变异全量回归（Linux）：429 抓住 / 0 漏网 / 1 跳过，段覆盖 109/109**
  （2026-12-21 19:00，`MW_FULL=1 MW_JOBS=3`，空操作对照干净）。
  对照 12-20 那轮（411 / 10 / 5）：10 条 launchd 漏网与 4 条 plist 注入型跳过
  全部收口，另加 2 条数据注入型变异体。唯一跳过的是 `audit-trail-stops`
  （Linux 锚点对不上，macOS 单跑已验）。
  `/app/src` 与 HEAD 逐字节一致（`tools/verify_multi_env.sh` 第 ④ 步）。

- **`tools/verify_multi_env.sh` 加第 ④ 步：生产代码对账**（2026-12-21）。
  比对容器 `/app/src` 与 `git archive HEAD src`（`diff -rq`，比内容不比 mtime），
  差异以 warn 列出文件 —— "忘了部署"或"部署的不是 HEAD"两种都会露出来。
  `[实测踩坑]` 第一版用 `rsync -rnc` 做"逐字节"，两处错：
  ① macOS 自带的 rsync 是 **openrsync**（protocol 29 / 2.6.9 兼容），**静默
  忽略 `-c`** —— 内容不同的文件一行都不报（本地对照实验复现）；
  ② 更糟的是我把**本地路径**拼进了在**远端执行**的 rsync 命令，源不存在 →
  stderr 被吞 → 空输出 → 假装"一致"。改用 `git archive` 导出 + 推到远端 +
  `diff -rq` 后立刻抓出真差异（HEAD 里的 `selfcheck_mutation.py` 还没部署）。

- **变异回归：Linux 沙箱合成 launchd plist —— 最后 2 个零覆盖段补上，10 条漏网收口**
  （2026-12-21）。此前 Linux 宿主没有 `~/Library/LaunchAgents` → 沙箱里一个 plist
  都没有 → `[定时任务]`/`[调度方式]` 整段零覆盖：10 条 launchd 变异体在 Linux 上
  **永远漏网**、4 条 plist 注入型直接「跳过」，只能去 macOS 单跑补验。
  - `make_sandbox` 在**宿主没有真 plist 时**按与生产同构的内容合成 6 个（脚本路径
    指进沙箱、`StartInterval` 取 `SCHED_INTERVAL` 单源常量、selfcheck `RunAtLoad`
    为真、日志路径落在 `S/logs` 且基名与各脚本 `harden_logs(...)` 实参一致）；
  - 修掉既有的 plist 路径重写缺陷：路径不在本仓库下时（例如把 macOS 的 plist
    拷到 Linux 副本）只取 basename，把 `src/`、`agent/` 子目录丢了 → `[调度方式]`
    报「脚本不存在」→ 基线脏。改为按能对上的子目录重建；
  - 补 `com.mison.marketproxy` 的 plist：沙箱 config 里配了 proxy，
    `[定时任务]` 的 `_proxy_job_verdict` 于是要求它「已加载」，缺了就报
    「代理隧道未加载」。
  `[实测]`（Linux 单跑，空操作对照干净）：
  · 10 条 launchd 变异体 **10/10 全抓住**（段 `[定时任务]` / `[调度方式]` / `[鲁棒性守卫]`）；
  · 4 条 plist 注入型 **4/4 全抓住**（此前是「锚点未匹配，跳过」）。
  段覆盖 107/109 → **109/109**（这两段不再零覆盖）；只剩 `audit-trail-stops`
  一条在 Linux 上因锚点对不上而跳过（macOS 单跑已验）。

- **`tools/verify_multi_env.sh`：一条命令跑三处验证**（2026-12-21）。
  本地（macOS 冷备）的 `state/history` 是旧的 → 扫真实历史的用例只覆盖旧数据；
  远端 Linux 副本缺 `agent/.venv` → 4 条 agent 测试被跳过；那 4 条只能在
  生产容器里跑（镜像装了 SDK）。脚本把这三处串起来并汇总，判绿看 run_all 的
  结论行（`通过 N / 跳过 M / 失败 0`）而不是退出码（有"跳过"时 run_all 也会
  返回非 0）；失败清单全是已知偶发（kline / sigterm / ai_sdk_bridge）时单跑
  复核一次，过了降级为警告。`[实测]` 全跑：本地 159/0、远端 155/0（4 跳过）、
  容器 4/4。

- **补掉两个零覆盖段：`[成分股缓存]` / `[预热任务]`**（2026-12-20，数据注入型变异体）。
  这两段此前是零覆盖：沙箱里缓存与 warm 状态恒为生产快照（健康），
  「缓存为空」「上次预热失败」这两种**可行动故障**造不出来 —— 纯函数有
  `[成分股缓存判据]`/`[预热任务判据]` 的构造值用例兜着，但**段落接线**
  （判据 → 置红）没人验过。
  - `members-cache-wiped`：清空沙箱 `state/cache/members/*.json`（配合已有
    的 rc=0 完成记录 → `_empty_cache_verdict` 判 fault）→ `[成分股缓存]`
    应报「成分股缓存为空」；
  - `warm-status-rc1-alarm`：把沙箱 `marketwarm-status.json` 写成 rc=1 →
    `[预热任务]` 应报「上次预热 rc=1」。
  `[实测]` 两条都 ✅抓住（`rc=1, ❌行=1`，段分别命中 `[成分股缓存]` /
  `[预热任务]`），空操作对照干净。段覆盖 **105/109 → 107/109**，
  只剩 `[定时任务]`/`[调度方式]` 两段（launchd 形态，Linux 上不跑，
  已在 macOS 单跑补验 10/10）。

- **新检查项 `[调度器配置]`（容器形态的"plist 对账"，2026-12-20）**。
  容器是现在唯一的生产形态，而 launchd 不存在 → `[定时任务]` 整段记
  「不适用」，于是「脚本在不在 / 该有的 job 在不在 / 节拍对不对」在生产上
  **从来没跑过**。故障形态很安静：`scheduler.JOBS` 指向不存在的脚本 →
  调度器每轮 spawn 一个立即 exit≠0 的 python，只有 `logs/<name>.err` 里
  一行 traceback；`warm` 这种没有新鲜度判据的 job 更是彻底无声（缓存吃到
  TTL 后热点榜退化成子集）。
  判据（`_sched_jobs_problems()`）：
  ① `JOBS` 非空、条目是 4 元组、job 名不重复；
  ② 必需的 5 个 job（collect/watch/selfcheck/agent/warm）都在；
  ③ 每个 job 的脚本在盘上存在；
  ④ 节拍与**单源常量**一致（watch/collect 取 `SCHED_INTERVAL`，其余沿用
     launchd 分支那张表 —— 两套部署不各写一份魔法数）；
  ⑤ `DAILY_AT` / `RUN_AT_START` / `MAX_RUNTIME` 不得引用不存在的 job
     （死配置：改名时不报错、配置静默失效）；
  ⑥ 每个 job 必须有 `MAX_RUNTIME`（缺了上一轮卡死就不会被杀，该 job
     之后永远不再触发）。
  守卫：`tests/test_sched_config_check.py`（7 断言：干净仓库不误报 + 六种
  缺陷各点名）。变异体：`sched-jobs-script-missing` / `sched-jobs-interval-wrong`。
  变异框架同步镜像 `tools/` 到沙箱（否则 ③ 在沙箱里假红）。


### Fixed

- **AI 归因不再把 CLI 的「标题小模型自报」当成模型名被拒**（2026-12-23）。今天
  09:23 生产日志：一次只是 150s 没吐正文的调用被写成
  `AI 终止（模型名被网关拒绝（unrecognized_model）后仍未产出 —— CLI 回退默认模型也没能救回；查模型配置/网关渠道）`，
  紧接着一行 ERR 又说「与模型配置无关」，两条自相矛盾地把人往错方向带。
  `[实测]` 依据是 12-22 那次逐请求取证：CLI 每开一个会话都会为
  `query_source:"generate_session_title"` 的标题调用打这行，而**主链路发出去的
  model 仍是配置的名字**（网关 `/v1/models` 里有，HTTP 200）；且 CLI 按
  「模型名+进程」去重，标题调用先抢名额 → 这行**不含任何关于主调用的信息**。
  新增 `marketlib.strip_cli_title_model_markers()` / `has_model_reject_marker()`：
  按**标记片段**剥（不是整行 —— 首字节闸门触发时 marketlib 会把
  `[first-byte-gate …]` 标签拼在同一行行首，整行删会把标签吃掉、归因反而更错，
  写这版时实测踩到），`query_source` 不是标题的其它同名标记**原样保留**，
  2026-10-21 那套真拒绝的判定链路一字未改。接线三点：看门狗的 `_reject_ts`
  （不再被噪声点亮 → 不会提前收回 stderr 活跃权）、`_stall_kind`、
  `_single_fail_verdict`。
  `[实测]` 今天那句现在归因为「通道级故障（网关/上游断流），与模型配置无关」。
  变异验证：把剥噪改成恒等 → 4 条失败、退出码 1（复原即绿）；锚点 431 条 0 失配。

- **「观望」判据的否定词改成紧邻锚定**（2026-12-23 实盘假阴性）。今天 10:00 推出去的
  这句没有被降级：
  `> 风险 …光刻机、光刻胶能否带动半导体链跟进仍是未知，方向未稳前以观望为主。`
  `[实测]` 对整行调 `_advice_hit()` 返回 **None** —— 命中词 `以观望` 前面是
  `方向未稳前`，那个「未」属于"未稳"，离被标记词还隔 3 个字，却被否定判据当成
  「未观望」放过。改成 `$` 锚定（否定词后只容 宜/应/必/需/要/让/是/得/妨/可/建议）：
  `方向未稳前以观望为主` 命中、`未来方向以观望为主` 命中，`无需观望` /
  `并不建议观望` / `未必要观望` 仍放过。
  测试新增 ③b/③c（9 个真实形态 + 今天整行），变异验证：去掉 `$` → 6 条失败、改回即绿。

- **变异回归环境两处补记**（2026-12-22）：① 冷备机/校验机的 `state/pending.json`
  与 `state/cache/`（含 `marketwarm-status.json`）过期会直接让沙箱基线变脏
  （沙箱只拷 `state/*.json`）—— 补了只读 `docker cp` 刷新命令与实测
  `✅空操作对照干净 + ✅抓住 perm-checkout-exempt-dropped (段=[状态文件权限])`；
  ② 多源 rsync 同步后没核对 → 远端套件拿**旧 src** 跑出
  `AttributeError: module 'selfcheck' has no attribute ...`。改为一个源目录一次
  同步并当场 `md5sum`/符号计数核对，重跑 **159 通过 / 4 跳过 / 0 失败**。

- **`[状态文件权限]` 不再把 claude CLI 自己落盘的注册表算成我们的缺陷**（2026-12-22）。
  修掉 `agent/uv.lock` 之后同一段又露出唯一一条 ❌：
  `state/claude/plugins/installed_plugins.json 0o644` —— 我们的代码从不写这个路径，
  权限是 CLI 的落盘习惯（`[实测]` 同目录 `projects/**` 会话原文都是 600，只有它是
  644）。只豁免 `state/claude*/plugins/` 这一层，**不豁免整个 `state/claude/`**：
  会话原文里带行情与内部口径，权限照旧要管。并且不静默 —— 段尾打一条 ℹ️ 说明
  「有几个第三方落盘文件、样例是谁」。

  `[实测]` 冷备两轮对照（同一份代码，只差 `state/STANDBY`）：
  无标记 `RESULT rc=1 fails=14 unverified=2 na=2`；
  有标记 `fails=2 na=9`、12 条 ℹ️ 写明因角色不适用 —— 剩下的 2 条正是
  **该报的两条**（我演练时自己设的 `DRY_RUN`、以及本条刚修的第三方落盘）。

- **`[状态文件权限]` 不再把 git 检出工件当缺陷**（2026-12-22）。判据原先要求
  `agent/uv.lock` 也 600，而 **git 索引只保存可执行位**（`100644` 检出必是 644），
  `uv lock` 重写同样按 umask 落盘 → 每次 checkout / 全新 clone 后都会重新变红。
  改成 `_CHECKOUT_ARTIFACTS` **精确路径**豁免；刻意不用 `*.lock` 通配 ——
  我们自己的运行时锁（`state/pending.json.lock`、`state/cache/mutation.lock`）
  正是这条判据要拦的对象（`tests/test_perm_checkout_artifact.py` ②③⑤ 钉住）。
  配套在变异沙箱里合成 `agent/uv.lock`（沙箱不复制 `agent/`，否则该豁免没有
  输入、判据分支在 Linux 回归里恒不执行 = 假绿）。

- **三条 Mac-only 偶发测试改成「按原因降级」而不是碰运气**（2026-12-22）。
  这台共享机 1 分钟负载常年 10~40×核数（实测 44.2×），原断言把负载抖动当成回归：
  · `test_sigterm_end_record.py`：4 处 `wait(timeout=30)` → `_WAIT`（默认 60，
    可用 `MW_TERM_WAIT` 覆盖）——等的是收尾完成，测的是协议不是速度；
  · `test_ai_sdk_bridge.py`：清理余量固定 `< AI_KILL_GRACE-2` 改为按负载取
    2s/1s，并**打印**走了放宽分支（硬约束仍是必须赶在看门狗前收完）；
  · `test_kline_jump_threshold.py`：活网取不到 K线时先用**同一条取数路径**
    `M._tx_kline_fetch` 直接问源 —— 源也没数据 = 风控/超时，明确打
    `⚠️ …端到端这条本轮没验到` 并降级为源码阈值断言；源有数据而我们返回
    None = 代码坏了，照旧判失败。
  （AGENTS §6：flaky 要先定位原因，不能靠重跑盖过去。）

- **观望类劝退指令进不了 09:25 判据**（2026-12-22 实盘）。生产推送里
  `> 风险 …；贵金属暂以观望为主。` 一直没被认出来（`_ADVICE_ACT` 里没有
  「观望」），早盘「事实优先」形同虚设。新增 `_WATCH_ADVICE_RE`
  （建议/宜/应/需/请观望、观望为主、先观望、以观望、观望不接/追/抢…），
  同子句有资金主语（`主力资金观望情绪浓`）或否定形态（`不建议观望`）时放行。
  `[等价性回放]` 生产 79 个含「观望」的行、48 个去重子句里只有 1 个带资金主语；
  早盘 119 条推送输出变化 6 行（全是该删的），非早盘 592 条逐字节不变。
  守卫 `tests/test_advice_watch_standaside.py`（变异验证：正则永不命中 → 12 处失败）。

- **09:25 动作行降级：删结论时把前面的条件一起收掉**（2026-12-22 实盘）。
  原文 `…CPO概念若反弹，宜先减仓、不追高；…` 删掉两个指令小句后留下
  `…CPO概念若反弹；` 半截话。`_advice_trim_line` 现在在紧挨被删结论的分句里
  找条件标记（`如果/一旦/倘若/假如/要是/若`）并从标记处截断：条件前有主语
  就保留前缀（`存储芯片与 CPO概念`），没有实义（`若低开破位`）或前缀太短
  （`恒指`）整条丢弃；未命中的段仍逐字保留。
  守卫：`tests/test_advice_condition_clause.py` ①b/①c（真实行 + 泛化「不得以
  悬空条件结尾」），变异验证 4 处失败。


- **[桩泄漏] 抓到我漏登记 3 个桩符号**（2026-12-20，v47 上线后生产自检
  `rc=1 fails=1`）。`_probe_cooldown` 新增的三处临时重定向
  （`_FIRECRAWL_NODE` / `_FIRECRAWL_CLI` / `_FC_PACE_FILE`）没同步进
  `_snap_stubs` 的 marketlib 名单 → 自检报
  `❌ 3 个被桩符号不在 _snap_stubs 名单里`，rc 抬到 1。
  这正是该检查项存在的意义：桩了却不登记，还原漏了也查不出来。
  已补进名单（95 → 98 个可替换符号），沙箱自检复核
  `✅ 无桩泄漏（98 个可替换符号均已还原、名单覆盖全部被桩符号）`。
- **独立评审查出的 2 条 P1 + 3 条 P2 + 2 条 P3（2026-12-20，全部修掉）**
  —— 都出在上一轮"劝退式否定"修复里，属于我自己引入的过宽豁免：
  - **P1-1 间隙豁免跨过对比/语气词**：`_NEG_RE` 只挡了动作词，没挡「而/应/
    观望/建议」→「不该观望而应减仓」「不要观望而应加仓」「不应等待而应
    减仓」「避免观望而应加仓」「不应减半而应加仓」「不要紧建议加仓」全被判
    None（真指令被洗掉）。修法：`_NEG_GAP_BLOCK` 扩到对比/转折、语气词、
    其他动词（而/但/却/则/应/宜/该/可/需/要/得/建议/值得/适合/观望/等待/
    持有），并把 `、` 也算标点（`不要观望、开盘减仓` 的否定只管到顿号前）。
  - **P1-2 形态正则的前缀否定过宽**：`_NEG_RE.search(m[:match.start()])`
    会被「非常/非要/除非」里的「非」、以及跨顿号的「不要观望」触发 →
    「非常明确开盘减仓」「非要开盘减仓」「除非回踩到位再减仓」「不要观望
    明日开盘减仓」「不要观望、开盘减仓」「不是反弹明日开盘减仓」全被判
    None。修法：前缀只认劝退一族（`_NEG_PREFIX_RE`，≤2 字、同过 blocker），
    单字「非」加词边界 `(?<![除莫])非(?![常要但银农标法仅])`。
  - **P2-1 冷却探针异常路径会丢 `MW_NO_CLOUD`**：pop 在 ast 解析块之前，
    那几步抛异常不走 finally → 沙箱失去云端关闭标志、可能真发付费请求。
    已把 pop 挪到 `try:` 紧前。
  - **P2-2 临时路径归一化过宽**：第一版把整条 `/tmp/...` 抹成 `<临时路径>`，
    于是 `.../x.plist` 与 `.../other.plist` 变成同一行 → 靠文件名区分的
    失败行被合并、变异体假漏网。改成只归一化 `<...>/mw_mut_<随机>` 这个
    **沙箱根**，后面的相对路径原样保留。
  - **P2-3 冷却探针依赖宿主有 firecrawl CLI**：没装 CLI 的宿主（CI/Linux
    开发机）`firecrawl_get` 在冷却判断之后就 return None → 行为判据空转 →
    测试红、`fc-fail-not-persisted` 仍漏网。探针期间把 `_FIRECRAWL_NODE`/
    `_FIRECRAWL_CLI` 指到一定存在的文件（finally 还原）。
  - **P3-1 冷却探针失败路径会写全局 pace 文件**：探针期间一并重定向
    `_FC_PACE_FILE`。
  - **P3-2 `must_contain` 与失败行归一化不一致**：`_mc_norm` 原先只过
    `_DUR_RE`，现在与失败行共用 `_norm_diff_text`。
  守卫：`test_advice_negation_not_action.py` ②b/②c（44 断言）、
  `test_mutation_ctrl_diag.py` 用例 7/8、`test_selfcheck_cloud_probe_isolation.py`
  3b-3/3b-4（31 断言）。`[实测]` 变异：撤掉 gap blocker →
  `❌ 否定豁免跨过对比/语气词把真指令洗掉了：不该观望而应减仓（命中 None）`；
  前缀换回宽 `_NEG_RE` → `❌ 形态指令被前缀否定的词边界/标点问题误豁免：
  不是反弹明日开盘减仓（命中 None）`；把 ast 解析块挪到 pop 之后 →
  `FAIL: 冷却探针在异常路径把 MW_NO_CLOUD 丢了`；不指假 CLI →
  `FAIL: 无 CLI 宿主上冷却探针空转了`。还原均全过。
- **否定词表不收单字「别」**（2026-12-20，同一处修复的收尾）。第一版我把
  「别」也放进 `_NEG_TOKENS`，随即发现它会从「级别/个别/区别/特别」里切
  出来（`别` + ≤6 字间隙）把**真指令**洗掉：`[实测]` 「个别板块建议逢低
  买入」→ None、「级别上建议加仓」→ None、「区别在于宜减仓」→ None。
  这种假阴性比假阳性危险（该删的指令没删 → 早盘推送直出）。已去掉「别」；
  劝止式的「别买/别追」本就不带语气词、走不到这条判据，收它没有收益。
  「勿」保留（几乎只作否定词）；「非」保留（实测生产 6 处「非+动作」全是
  真否定：非恐慌抛售/并非全面抛售/而非散户抛售/非权重拖累）。
  守卫：`test_advice_negation_not_action.py` ①b（30 断言）。`[实测]` 变异：
  把「别」加回词表 → `❌ 含「别」字头的真指令被否定豁免洗掉了：个别板块
  建议逢低买入（命中 None）`；还原 → 全过。
- **劝退式否定（「不宜逢跌买入」）被当成「买入」指令**（2026-12-20 实测）。
  在 Linux 上跑全量测试时 `test_advice_negation_not_action.py` ⑤「全量历史推送
  里 `买入` 命中 0」红，命中的是生产 2026-12-15 09:49 的真实推送：
  `科技硬件链不宜逢跌买入`。成因：`_advice_hit` 的逐子句否定豁免词表只有
  `而非/不是/并非/非`，`不宜` 不在里面 → 落进语气词 `宜` 分支被判成指令。
  同型说法还有 不应/不要/不该/不建议/勿/别/切忌/避免/切勿。
  修法：① 否定词表扩到「劝退」一族，且**间隙里不能再出现动作词**（否则
  `不但不该加仓反而应该减仓` 的 `减仓` 会被误豁免 —— 加了 6 字窗口后实测
  `test_advice_negation` ② 红，已用 `_NEG_RE` 捕获间隙 + `_NEG_GAP_ACT` 挡住）；
  ② 形态正则（`_ADVICE_SHAPE_RE`）的否定感知补上看**方位词之前**的否定
  （`板块不宜逢跌加仓` 原先整行级命中 `逢跌加仓`）。
  守卫：`test_advice_negation_not_action.py` ① 加 5 条真实形态（27 断言，
  Mac 的历史推送较旧、抓不到这条，所以只靠 ⑤ 不够）。`[实测]` 变异：
  从声明的词表里拿掉 `不宜` → `❌ 否定事实被当指令（命中 '买入'）：
  科技硬件链不宜逢跌买入`；还原 → 27 断言全过。远端（生产全量推送）⑤ 也归零。
- **变异体 `ts-drop` 的替换串写坏了（2026-12-17 加 `_ts_unknown` 后遗症）**
  （2026-12-20）。`ts-drop` 的替换串以 `}` 收尾（想删掉 `_ts` 那一项），但
  12-17 在它后面新增了一行 `**({"_ts_unknown": True} if … else {})` —— 替换
  后留下孤立的 `**({...})` → 语法错误 → 注入被拒，全量回归里记
  `⏭️ ts-drop: 锚点未匹配，跳过`（实测：`[变异体] ts-drop: 变异后
  marketlib.py 语法错误（第 5950 行: unexpected indent）`）。改为「改键名、
  保留逗号」，单跑复核 → `✅抓住 ts-drop (rc=1, ❌行=1, 段=[新鲜度字段透传])`。
  影响：这条变异体自 12-17 起**实际上一直没跑过**（每次都被记成跳过），
  新鲜度闸门的「`_ts` 键名被改」这一侧失去变异覆盖。
- **变异锚 `delivery-verdict-hardcoded-fail` 的文案是日期依赖的 → 休市日假漏网**
  （2026-12-19 实测）。锚文本 `当日 analyze 已` 只在**当天有交易轮次**时成立；
  休市日那条 ❌ 的前缀 `_ddl_label` 变成「最近交易日 2026-12-14」→ 锚匹配不上
  → 判「漏网」，而自检其实**已经红了**（rc=1、新增 ❌ 行就在 `[投递结果]`）。
  这类假漏网比真漏网更费时间（会让人去修一条根本没问题的检查）。锚改为与
  日期无关的稳定片段 `轮**以 error 结束`；`[实测]` 休市日单跑复核 →
  `✅抓住 delivery-verdict-hardcoded-fail (rc=1, ❌行=2, 段=[投递结果],[投递结果判据])`。
  顺手把 426 条锚全扫了一遍：**只有这一条**含"当日/今天/最近交易日"这类
  随日期漂移的字样。
- **修掉变异回归「空操作对照被误判」的第二个根因：临时路径漂移**
  （2026-12-19，Linux 上实测）。`[鲁棒性守卫]` 的「HOT_TTL 判定无法完成」把
  **沙箱路径原文**带进了未验证行
  （`FileNotFoundError: … '/tmp/mw_mut_td8s536p/LaunchAgents/…plist'`），
  而每次运行的沙箱目录名都不同 → 行文本一字不差、只有路径在变 → 差集照样
  把它当成「新增未验证行」→ 空操作对照被误判（rc=0、❌数=0），按脚本规则
  整轮回归的「漏网 0」结论作废、且不回写基线。
  与 2026-10-31 那次「墙钟时长数字漂移」同型：判据关心的是「这条行有没有新
  冒出来」，不是临时目录叫什么。现在 `_fail_lines()` 的比对文本同时归一化
  **墙钟时长**与**临时路径**（`/tmp/…`、`/private/var/folders/…` →
  占位符）。`tests/test_mutation_ctrl_diag.py` 加了用例 6（只有路径不同
  → 仍判 clean）。`[实测]` 变异：撤掉路径归一化 →
  `AssertionError: {'status': 'polluted', … '新增未验证 [[甲]] … /tmp/mw_mut_bbb/…'}`。
- **修掉 `MW_NO_CLOUD=1` 让冷却探针空转的自伤**（2026-12-19，变异回归实测）。
  `MW_NO_CLOUD` 是上一条新增的"不花钱"开关，回归沙箱用它挡付费调用；而
  `firecrawl_get` 在该变量下**于冷却判断之前**就返回 None，于是
  `[跨进程冷却]` 探针"冷却期内不得发包"的行为判据变成空转 ——
  `fc-fail-not-persisted` 变异体（`_fc_fail_set` 不落盘）在沙箱里**漏网**。
  现在探针期间把该变量临时摘掉（那段期间 `subprocess.run` 已被换成"计数并
  抛错"的探针，不会真的发云端请求），退出时还原。
  `tests/test_selfcheck_cloud_probe_isolation.py` 加了守卫（28 断言）：把
  `_fc_fail_set` 桩成不落盘（= 那个变异体），探针必须报"冷却期内仍发起了
  N 次 firecrawl 调用"。`[实测]` 变异：撤掉这一行 →
  `FAIL: MW_NO_CLOUD=1 时冷却探针对「不落盘」变异体空转了：['冷却写读不一致…']`。
- **新增 `MW_NO_CLOUD=1`：变异回归不再烧云端额度**（2026-12-19）。变异回归
  给沙箱设的 `MW_PROBE_NO_CLOUD=1` 只挡 `probe=True` 的调用，而自检的
  `[行情取数]` 调的是 `M.quotes()`（非探针）——东财直连被出口封禁时它每轮
  都去打 firecrawl/keenable。426 个变异体 × 每轮 1~3 次 = 白烧几百次额度，
  还会让 firecrawl 撞「11 req/min」限流把基线判脏。现在 `marketlib` 的四个
  云端入口（`firecrawl_get`/`firecrawl_json`/`keenable_get`/`keenable_json`）
  在 `MW_NO_CLOUD=1` 时直接返回 None（代理层与免费源照走），回归沙箱已带上
  这个变量；`tests/test_proxy_config.py` 加了 ⑧d 断言（四个入口均返回 None
  且零子进程）。生产不设该变量，行为不变。
- **自检探针加了「生产云状态零改动」行为绊线**（2026-12-19）：上一轮把两条
  探针的泄漏逐个补了桩/重定向，但那是**手写清单** —— 清单短一截，那份生产
  状态就永远免检（12-19 的 P1 正是漏了 `keenable_get` 与 `_FB_STATS_FILE`）。
  现在两个探针（`_probe_shape_502` / `_probe_cooldown`）进出时对生产
  `fallback_stats.json` / `keenable_fail.json` / `keenable_usage.json` /
  `firecrawl_fail.json` 做 `(大小, sha256)` 快照比对，改了就在问题清单里点名
  是哪个文件、前后各是什么；覆盖面随后扩到 **11 份**（再加 `none_ts.json`
  告警静默戳、`ai_fail.json` AI 熔断、`feed_health.json` 面板板块源状态、
  `pending.json` 业务状态 —— 这四份在 2026-10-26 / 10-30 / 12-02 的历史
  事故里都被探针写脏过；再加 `history/` 三份 `runs.jsonl` / `pushes.jsonl`
  / `beat.json` —— 推送流水里的假行会被面板当成真投递，心跳里的假行会
  压掉真实的停摆告警）。`[自检对生产状态的副作用]` 再用 AST 锚住"两个
  探针函数体里都调了 `_cloud_state_guard()`"，把绊线本身也纳入守卫。
  判据从"我记得列了哪些常量"变成"文件到底动没动"，将来新增云端状态文件时
  漏隔离会当场变红。`[实测]` 变异：把冷却探针的 `_FB_STATS_FILE` 重定向拿掉
  → `FAIL: 冷却探针在沙箱里报问题：["探针改动了生产 fallback_stats.json
  （None → (67, '8fe7...')）…"]`。
- **自检探针不再污染云端兜底的生产状态**（2026-12-19）：`[JSON 形状契约]`
  的 502 探针只桩了 `proxy_get`/`firecrawl_get`，漏桩第三级 `keenable_get`
  —— 假 502 页于是走进 keenable 的真实失败记账：`_kc_usage_take()` 扣当日
  额度、`_kc_fail_bump()` 武装最长 900s 冷却、`_fb_stat()` 写一条假失败；
  `[跨进程冷却]` 的探针调 `_fc_fail_set()` 时也没管它内部的
  `_fb_stat("firecrawl", False)`。`[实测]` 12-19 生产容器：
  `keenable_usage.json` 当日 3/3 次"用量"正好等于 3 轮自检（生产取数一次都没
  调用 keenable），`keenable_fail.json` n=11 / `until`=now+900s（**每轮自检后
  keenable 第三级兜底被按停 15 分钟**），`fallback_stats.json` 里 keenable
  fail=4、firecrawl fail=6 全是探针写的假数 —— 面板与自检末尾那行
  「云端兜底（今日）」显示的健康度因此不可信。两个探针抽成模块级
  `_probe_shape_502()` / `_probe_cooldown()`（可被回归直接驱动）：三条云端
  入口全桩 + `_FB_STATS_FILE`/`_KC_FAIL_FILE`/`_KC_USAGE_FILE` 重定向到探针
  文件；`[自检对生产状态的副作用]` 增加这三份状态的静态锚与"跑完必须指回
  生产"的动态对账，并新增"云端兜底入口必须被桩掉"的 AST 锚（13 → 16 类）；
  `[数据源]` 的源码级形状检查补上 `keenable_json`。新回归
  `tests/test_selfcheck_cloud_probe_isolation.py`。
- **AI 层镜像的 claude-code 安装不再产出"看起来成功"的坏层**（2026-12-19）：
  原生二进制来自**可选依赖** `@anthropic-ai/claude-code-linux-x64`
  （unpackedSize 420MB），npm 对可选依赖的下载失败是**静默跳过**的 ——
  `npm i -g` 照样报 "added 63 packages"、postinstall 也不报错
  （`install.cjs` 里 `FAIL_ON_MISSING_NATIVE=false`），直到最后一层
  `claude --version` 才炸，而坏层已被 BuildKit 缓存，后续 9 次重试全部复用
  同一坏层、零进展。现在 `Dockerfile.ai` 显式放大
  `--fetch-retries/--fetch-retry-maxtimeout/--fetch-timeout`，装完**就地**验
  `claude --version`，不通过就 `npm rm -g` 重装（最多 3 轮），3 轮全败即
  exit 1。

- **面板对"被信号杀掉的轮次"的归因不再退化成"没执行"**（2026-12-19）：
  新增 `runlog` 状态 `terminated`（进程被 SIGTERM 杀掉后补写的收尾记录）后，
  面板槽位表按 `analyze` 的 start/end **计数差**判孤儿轮次，那条 terminated
  end 记录把计数补平了 → 归因从「该轮进程已启动但未正常结束（查 OOM/超时/
  kill）」退回「该时段窗口内无执行记录（查 launchd 没触发）」，**排查方向被
  引反**。现在：terminated 不计入"正常结束"，当日有终止记录时归因直接点出
  「被信号终止 —— 查容器重启/调度超时/手动 kill」。
- **SIGTERM 收尾不再与调度器的 10s 宽限赛跑**：处理器里 `runlog.run()` 先
  `beat()`，而 `beat()` 等 `beat.json.lock` 的上限恰好也是 10s ——
  锁竞争时处理器会被 SIGKILL 抢掉、terminated 一条都写不进。现在
  `runlog.run(..., with_beat=False)` 跳过心跳（只剩 3s 的追加锁等待）。
- **Agent 桥的清树不再把"空快照"当"确认没有后代"**：`ps` 连续 3 次超时后
  `_proc_table` 返回空表，旧实现在首轮空表就收工 —— 一次 SIGTERM/SIGKILL
  都没发，忽略 SIGTERM 的 CLI 孙进程原地复活（每轮一个持续烧额度的 claude）。
  现在空表一律继续扫；整段预算都没拿到可信快照时追加 1s 预算再试。
- **预热的免费板块列表补回完整性判据**：免费路径原先只靠"≥900 个"魔数，
  服务端说 t:3 有 576 行、实际只回 450 行时（495+450=945）仍报成功，
  约 126 个板块的成分股缓存没刷新而无人知情。现在按服务端 total 对账，
  对不上仍预热已取到的部分，但退出码按失败计（与代理路径同口径）。
- **预热不再报"免费接口缺 13 个字段"的假告警**：调用方显式指定 `keys`
  （预热只要 f12/f14）时跳过字段对齐自检 —— 那是按需裁剪，不是缺字段。
- **锁竞争让位不再复用 `rc=1`**：`RESULT` 的 rc 契约原本是 0 正常 / 1 有异常 /
  2 自检崩了，让位塞进 rc=1 会让人和 CI 把"本轮没跑、上一轮结论仍有效"
  读成"自检失败"。让位改用独立的 **rc=3**。

### Changed


- **容器部署的「生产根」判据收敛到 `paths.prod_root()` / `is_prod_root()`
  （2026-12-15）**：2026-12-14 生产从 Mac 迁到容器的 81.4（`MW_DIR=/app`，
  conf/state/logs 由 compose 挂进去），而"这是不是生产根"到处硬编码
  `~/.market-watch` —— 容器里那个目录**不存在**，一次迁移把 9 项检查同时
  变成瞎的：
  · `[沙箱 webhook 隔离]` 报「读不到生产 config.json」→ 未验证，而容器里
    的变异沙箱恰恰**是从 /app/conf 拷的** config，最该防的场景成了盲区；
  · `[主链路存活]` 把生产自己判成「沙箱环境」→ 存活检查**一次都没真跑过**；
  · `[调度方式]`/plist 对账/HOT_TTL 间隔/MW_AI_EFFORT 对账 → 恒"未验证"。
  修法：`prod_root()`（宿主 `~/.market-watch`，容器 `/app`，`MW_PROD_DIR`
  可覆盖）+ `is_prod_root()`，selfcheck 里两处生产参照改走它；死常量
  `PROD_DIR` 删除（自检的「死常量」守卫当场抓到它已没人引用）。
- **「不适用」与「未验证」分开计数**：容器部署恒定打出「9 项未验证」，
  数字一恒定就没有信号（当天我自己就因为这个数字去翻 selfcheck.out，
  把历史轮次的 ❌ 读成了本轮的）。新增 `_na` 计数：launchd 专有判据、
  无 LaunchAgents 目录、plist 日志路径对账在容器里归「不适用」；
  结论行与 `RESULT` 行都分别报数（`unverified=2 na=2`）。
- **`docs/RELEASE.md` 的切换时机补上 agent 窗口**（`[实测]` 2026-12-15 16:13：
  在 16:05~17:55 的调研 Agent 窗口里重建容器，SIGTERM 掐掉正在跑的一轮，
  `last_run_result` 记成 `rc=1 push=sigterm`，自检随即报「当日调研失败」——
  这是**真告警**、机制正常，但白丢一个窗口）。
- **两项容器形态的判据从"未验证"变成真检查**：`HOT_TTL` 的调度间隔改从
  `scheduler.py` 的 `JOBS` 表取（与 launchd 主站读 plist `StartInterval`
  同性质），`MW_AI_EFFORT` 按容器 ENV（watch 与自检继承同一份）核对。
- **`Dockerfile.ai`：`agent/` 的属主还给 `mw`，`uv.lock` 收到 600**。
  `COPY` 落进来的是 root:root，而运行用户是 mw —— 自检的敏感文件权限项
  对 root 属主的文件**没法收紧**，只能报「宿主侧处理」，可宿主上根本没有
  这个文件（在镜像层里），于是容器部署每天固定一条谁都处理不掉的 ⚠️。

### Changed

- **补取加熔断：连续 3 轮补不到就只报不补（2026-12-16）**：实测补取命中率
  只有约 10%（12-15：20 次里 18 次"新增 0 行"；12-16 换页宽上线后连跑 4 轮
  一次都没补到），而缺口补扫已把涨跌两端按全市场排序锁死 4/4 方向 ——
  缺那 1 行**不影响榜单正确性**。按今天的节奏，每轮两个列表稳定烧 3 个请求，
  一天约 260 个，换一个不影响结论的数字。新增 `clist_repair.json` 记账：
  连续 `_REPAIR_MIN_ROUNDS=3` 轮 0 收获 → 该列表冷静 `_REPAIR_BENCH_S=3600`，
  期间只报缺口、不发请求；任何一次补到就清零（机制能自愈）。
- **云端兜底健康度进自检与面板（2026-12-16）**：`fallback_stats.json` 按天
  记录 firecrawl / keenable 的成功与失败，自检打一行
  `ℹ️ 云端兜底（今日）：firecrawl 20/39（51.3%），keenable 23/76（30.3%）`
  （**不参与置红** —— 那是外部服务的健康度），面板「总体状态」多一格。
  这个数字此前只在 watch.log 里，主源被出口 DPI 拦时能不能出数据全看它。
- **`complete` 却 `got<total` 的段在源头降级成 `partial`（2026-12-16）**：
  这种自相矛盾的 meta 会让下游两头为难（`_sector_coverage` 对 complete 返回
  空串不标注，`_sector_gap_severe` 又只在 partial 下判缺口）→ "缺了却没人说"。
  新增 `hot._demote_contradictory()`，降级并留痕。

### Fixed

- **云端兜底取回的 JSON 被 ```json 围栏包住时会误判失败（2026-12-16）**：
  12-15 有 7 条 `keenable 返回非 JSON: '```json\n{"rc":0,…'` —— 内容本身
  完好，只是被抓取端包了一层。原实现直接 `json.loads` → 失败 → 记一条
  「非 JSON」→ **武装 120s 冷却**。于是"兜底就在手里，我们自己把它扔了"，
  而那几轮恰好是主源被 DPI 拦、最需要兜底的时候（10:33 那轮 300/576 的
  成因之一）。全日志共 53 次。新增 `_strip_fence()`（只剥首行 ``` 或
  ```json / 末行 ``` 这一种，剥完仍非法照旧失败）。
- **只读守卫补上装饰器与反射路径（2026-12-16）**：`_assert_readonly()` 现在
  扫 `AnnAssign`/`AugAssign`/元组解包/属性目标/下标目标，并禁止
  `setattr/exec/eval/__import__` 装 banned 名字；`@_reg("do_POST")` 这类
  装饰器注册也会被拦。实测四种绕过写法全部拦下、正常文件放行。
- **板块名单缺口过一成时，涨跌榜整段降级（2026-12-15 实盘）**：当天 10:33
  那轮概念板块只取到 **300/576（缺 276，47.9%）** —— firecrawl/keenable
  同时不可用、连重试都无意义；14:36 还有一轮 499/576。而推送里的写法仍是
  「仅取到 300/576 个板块，名次不完整」并照常列出「今日涨幅 TOP3」三行。
  读者看的是数字不是标题：那个 TOP1 会被当成"全市场第一"，实际只是"已取到
  的 300 个里第一"。新增 `_SECTOR_GAP_SEVERE = 0.10` + `_sector_gap()` /
  `_sector_gap_severe()`：缺口超一成且**两端没被校准**时，`_chg_board` 不
  渲染名次行，只留段头 + 一行「本段名次不可用」；措辞升级为「仅取到
  300/576 个板块，缺 276 个（47.9%）—— 本轮板块名次**不可用**」。
  `extremes_f3_ok=True`（涨跌两端已按全市场排序各钉一页）时**不判严重** ——
  那时名次本身是准的，判严重是反向误报（2026-12-11 的教训）。小缺口
  （495/496 = 0.2%）行为不变。
- **clist 补取顺序：先换页宽、再退回原页（2026-12-15 实测）**：当天 20 次
  定向补取里 **18 次"新增 0 行"** —— 同一 URL 重取基本拿到同一批重复行
  （排序确定）；换页宽才会**挪动并列边界**。原顺序先打原页，九成情况先白花
  一次请求才做有效的事。现在换宽补到就不再退回原页（省一次请求），补不到
  才兜底重取；日志分别写「换页宽补 N 行」「原页重取补 N 行」「两种补取都
  没补到」。
- **401 的载体分开（2026-12-15）**：页面请求回一个极简 HTML 提示页（讲清
  「加 `?t=<token>` 打开一次即可」+ 令牌在 `.env` 的 `MW_PANEL_TOKEN`），
  `/api/*` 仍回 JSON。原先一律 JSON，用户在地址栏打开只看到一行
  `{"error":"unauthorized"}`。
- **面板：把"零鉴权面板挂上网卡"这个组合堵死（2026-12-15）**：原先
  `MW_HOST_ALLOW_REMOTE=1` 一个环境变量就能把只读面板绑到所有网卡，而它
  会吐出推送正文（含 AI 结论）、持仓口径、`pushes.jsonl` 全部历史与
  `/api/log` 里的 prompt 片段。现在：非回环绑定**必须**同时给
  `MW_PANEL_TOKEN`，否则拒绝启动；给了 token 就逐请求校验（`?t=` 或
  `X-Panel-Token`，`hmac.compare_digest` 常量时间比较）。回环 + 无 token
  的历史形态不变（既定取舍，仍写进文档）。前端 `get()` 自动把 token 带到
  每个 `/api` 请求；自检的 `[WebUI 应答]` 探针也带（否则设了 token 会
  每个端点 401、面板好好的却报红）。
- **`clist()` 二级补取：换页宽重建并列窗口（2026-12-15 实盘）**：13:29 那轮
  第 4 页跨页重复、定向补取"新增 0 行"，名单仍 495/496 —— 服务端在同一
  窗口里返回了同一批重复行。并列排序的分界由 `(页号, 页宽)` 共同决定，
  于是补不回时把该页覆盖的逻辑区间用**半个页宽**重取（2 页、有界、只补
  那一段），日志写清"换页宽再补 N 行"。
- **`scheduler`：日历槽撞慢轮不再整天丢（2026-12-15）**：`warm` 的槽在
  08:30，若那一刻 `analyze` 慢轮还在跑（单轮上限 3000s），原实现把槽消费
  掉、推到次日 —— **当天开盘前完全不预热**，成分股缓存冷启动。现在日历型
  **保持到期**，等这一轮结束立刻补跑（对齐 launchd 的合并延后语义）；间隔型
  仍照常推进（否则慢轮结束后连跑一轮，300s 节拍被打成 0s）。这推翻了
  2026-12-08 按 Codex 评审写的"同一天不跑第二次"那条期望 —— 两次执行的
  价值不对等：一次预热 vs 一次没有。测试里的场景 B/D 双向钉住了这个边界。

### Fixed

- **面板令牌上线把生产打挂 4 分钟（2026-12-15 17:23~17:27），三个连带问题
  一起修**：加鉴权那次部署后 `health=unhealthy`、8787 探不到。三个原因叠在一起：
  ① 容器 `MW_HOST=0.0.0.0` + `MW_HOST_ALLOW_REMOTE=1`，新判据要求"非回环必须
  给 token" → webui **拒绝启动**（这是设计意图，但部署侧没给 token）；
  ② 补上 token 后仍 unhealthy —— 健康检查探针没带令牌，`curl -f` 拿 401 判失败；
  ③ 更隐蔽：`HEALTHCHECK` 在 `Dockerfile` 和 `docker-compose.yml` **各有一份**，
  镜像改了但运行中的容器按 compose 的旧定义跑，于是"我改对了却没用"。
  处置：`.env` 加 `MW_PANEL_TOKEN`（`compose.override.yaml` 用 `${…:?}` 映射，
  fail-closed）、compose 的探针带令牌、**删掉 Dockerfile 里的 HEALTHCHECK**
  （健康检查只留 compose 一份真值源）。
- **令牌的日常使用不增加摩擦**：首次用 `/?t=<token>` 打开，服务端下发
  `mw_panel_tok` cookie（SameSite=Strict、30 天）并 **302 到不含 token 的地址**
  —— 随机串不会留在地址栏和浏览器历史里；之后正常访问即可。curl/脚本用
  `X-Panel-Token` 头。自检的 `[WebUI 应答]` 探针也带令牌（否则设了 token
  会每端点 401、面板好好的却报红）。

### Added

- **自检的单行机读结论 `RESULT rc=… fails=… unverified=… at=…`
  （2026-12-15）**：`selfcheck.out` 是**追加**的累积文件（容器里同一个文件
  躺着 12 轮：12-08 → 12-15），直接 `grep ❌` 会把历史轮次的失败当成本轮的
  —— 2026-12-15 10:20 就这么读错过一次：把 12-09 那轮的「调研 Agent 记录
  停留在 2026-12-08」当成 10:02:35 那轮的结论去汇报，而 10:02 那轮
  `[调研 Agent]` 实际是 ✅（`记录日 2026-12-14 已跑 rc=0 并已推送`）。
  `总体: …` 结论行与轮次头 `=== 盯盘系统自检 · <ts> ===` 之间隔着几百行，
  归属靠肉眼抓不住。`_result_line()` 把本轮的 rc / ❌ 数 / 未验证数 / 时刻
  绑成一行，取最后一条 `^RESULT ` 即当前状态；自检自身崩溃（rc=2）也留一行
  （否则那一轮在 grep 里是空白，与"这轮没跑"分不开）。
  `tests/test_selfcheck_result_line.py`（26 断言）锁住格式、rc=2 的保留，以及
  **接线位置**（必须在 `_main(ok_all)` 与"补打 ❌"分支之后，计数才准）；
  两条变异验证（删掉打印、提前到 `_main` 之前）均变红，恢复后 sha256 一致。

### Fixed

- **面板「总体状态」在容器部署下谎报「7 个任务全都没加载」（2026-12-14
  实盘）**：生产已迁到 81.4 的容器（调度交给 `scheduler.py`），而面板仍按
  launchd 口径渲染 —— 容器里没有 launchd，`launchctl print` 一个 label 都
  查不到，7 格全是红色的「未加载 / —」，而同一时刻 `docker logs` 每 5 分钟
  一条 `collect 启动 / watch 启动`。更糟的是它把两种相反情况画成同一屏：
  「环境不适用」和「真的没人调度（一行推送都不会发）」。修法：判据收敛到
  `paths.in_container()` / `scheduler_pid()` / `scheduler_alive()`（与
  selfcheck 2026-11-18 的修法同源，不再各抄一份）；launchd 段每条带
  `applicable`（容器里 False 且不探测，白跑 7 次 `launchctl` 没意义）；
  `/api/summary` 与 `/api/launchd` 都带 `scheduler`（`mode`/`pid`/`alive`）；
  前端按 `mode` 分支，容器形态显示「容器调度（scheduler.py）· 在跑 pid=N」，
  真挂掉时才红并写明后果。`alive` 在 launchd 形态是 `None`（不适用 ≠ 挂了）。
- **`clist()` 每轮白烧 8s 去打一个不存在的页，并把缺口说成源故障
  （2026-12-14 实盘：495/496 每轮）**：只读探针实测 `m:90+t:2`（`fid=f62`，
  `po=1`）是 5 页 100/100/100/100/96、`total=496`，第 6 页起始偏移 500 已
  越过 total —— 服务端必然回空，而原实现照发、把空包判成"这页失败"、走满
  2 次重试（含 2s+6s 退避），日志写成「第 6 页重试 2 次仍失败」，读起来像
  源坏。三处修：① 偏移越过 `total` 的页**根本不请求**（页大小用实测的
  `_pace` 而非调用方传的 `pz` —— 服务端把 500 截到 100，拿 pz 算会把
  「还有 554 条没取」误判成翻过头、静默少取 3 页，自测抓到）；② 495/496
  的真因是**跨页重复**（并列排序把一行挤出窗口）→ 记下重复发生在哪页，
  出口**定向补取那一页一次**，补到就补齐；③ 末页"短页"判据把去重丢掉的
  条数加回来再判，否则 495/496 会让正常返回 96 行的末页被判短、白重试。
- **测试**：`tests/test_clist_page_bounds.py`（20 断言）锁住偏移守卫、
  定向补取、补不到时如实报因、预算不足留痕，以及 `pz` 被服务端截断的
  回归；`tests/test_webui_scheduler_mode.py`（20 断言）锁住两种形态的
  API 读数和**前端接线**（容器分支里不许出现「未加载」）。三条变异验证
  `clist`（拿掉偏移守卫 → 请求序列变 `1,2,3,4,5,6,6,6`；拿掉重复记账 →
  补不回 496；`_page_short` 忽略 `_dup_n` → 末页被误判成重试失败）、三条
  验证 `webui`（前端不分支 / `applicable` 取反 / launchd 形态 `alive` 报
  False），每次恢复后文件 sha256 与变异前一致、用例复绿。

### Changed

- **自检 [成分股缓存]/[预热任务] 段级判别力补齐（P3 遗留）**：判据纯函数
  已有构造值用例，但「判据结果 → 段落严重度 / rc」这一层在沙箱里只跑
  健康分支，映射写反不会变红（v6/v8 覆盖报告里两段零覆盖）。把映射抽成
  `_members_cache_action` / `_warm_status_action`，在 [成分股缓存判据] /
  [预热任务判据] 各加 8 / 5 个构造值用例（含未知输入回退）与段级 AST
  接线断言（匹配 `_mact = …` / `_wact = …` 赋值，而非全局 Call 计数，
  避免自检自己的调用把段落接线漏检兜住；同型收紧既有的 `_mfv` / `_ecv` /
  `_wst_state` 三处接线断言）；新增 4 条变异体（空缓存故障降级、dead 降级、
  无代理部署形态假红、fail 静默）覆盖两个段级零覆盖段。生产行为不变。
- **`test_ai_round_deadline` 的高负载假红**：看门狗子进程用 `total_limit=
  0.5s`，宿主 load≈635 时子解释器启动本身超过 0.5s、还没打印就被掐，
  stdout 为空 → 断言失败（实测 rc=-15、err 只有闸门行）。阈值提到 3s
  （仍远短于子进程自然结束的 10s），闸门与「保留已读内容」断言不变；
  高负载下连跑三次稳定绿。

- **停摆告警的「建议」按部署形态给（2026-12-15）**：`collect._maybe_stall_alert`
  原先写死「查 `launchctl print …/com.mison.marketwatch`」——容器里那 7 个
  label 全是 disabled 的，照着做是把人引到死胡同。容器形态改成
  `docker logs --tail 50 market-watch` + 容器内 `/app/logs/watch.log`。
  `paths` 导入失败时的兜底分支按 `MW_CONTAINER` 粗判（判错只影响"该查什么"
  这句话，不影响告警本身发出）。`tests/test_stall_alert_advice.py`（7 断言）
  用桩 curl 抓请求体，两种形态各断言一次；变异（判据写死 False）变红。

### Docs

- **`docs/RELEASE.md` 补上容器部署的发布/回滚口径（2026-12-15）**：
  迁移到 81.4 之后 runbook 仍是 launchd 口径 —— 照着做会在 Mac 上改工作树、
  kickstart 一个 disabled 的 label，而生产毫无变化。新增「1b. 生产部署形态：
  容器」：代码烤进镜像所以**必须重建镜像 + 换 compose 的 `image:`**、两层构建
  的命令（`Dockerfile.ai` 的 pip/npm 要代理 build-arg）、切换时机（避开推送
  槽位 / 午间休市）、三条验证、以及换回上一行 tag 的回滚。原第 2 节标注为
  宿主部署口径并指向 1b。

## [2026-12-14]

### Fixed

- **慢轮推送仍 100% 报「名次不完整」（2026-12-14 实盘验收）**：12-11 批次
  部署后板块数已恢复到 1064~1070/1072，但文案仍标不完整。根因：主扫遇
  瞬时页失败（页重试退避 + 云端兜底 5xx）时常吃掉约 100s（数据预算
  120s），进入缺口补扫时全局剩余仅 8~19s，全部低于 40s 预留 —— 补扫
  一次都没发出。补扫本身是单页请求（直连健康时 0.1~1s/方向），预留由
  40s 降为 8s：剩余超过地板即按 `min(20, 剩余−8)` 计算本方向可用值；
  单方向最小可用值同步由 2s 降为 1s（`_FILL_MIN_S` —— 8s 地板叠加 2s
  最小值后门槛是「剩余 ≥10s」，当日 10~11s 窄带里 alert 第二段
  `f62_out` 仍会被挡）。轮级 24s 累计上限与逐方向检查不变。代价：慢轮
  members 通常只剩 8s 附近；`clist` 的 `budget_s` 只在页边界和重试前
  检查，云兜底慢页（实测 5~8s）一次可把剩余压到 1~4s、把轮级记账推到
  28~31s（直连健康时不会发生）。members 按既有 `data_cap` 路径如实
  降级披露；`hot.analyze` 里「members 保证 40s」的旧注释同步改写为
  实际语义。
- **测试**：`test_sector_gap_fill` 由 78 增至 84 断言 —— ③b 由「剩 41s
  止步」改为「剩 8s 止步」，新增「剩 9s（富余恰 1s，门槛必须放行）」
  与最小可用值下沿「剩 8.9s 止步」把地板与最小值两侧钉住；新增「剩
  19s（当日实盘形态）必须四方向补扫」与「19s 下生产调用链（alert 两段
  `f62_out` + hot 两段 f3/成交额共八方向）全部发得出去、按 1s/请求的
  假时钟记账恰为 8s 且 ≤24s」两条现场回归；③d 的逐方向检查改用可配
  置 `drop_to=8.5`。变异验证四条：地板回置 40.0（19s 用例红）、地板改
  12.0（9s 用例红）、最小可用值改 2.0（9s 用例红）、改 0.9（8.9s 用例
  红，实得四方向全发）；每次恢复后文件 sha256 与变异前一致、测试复绿。
  本机 run_all 131/0/0 全绿。已知留待下批（P3）：19s 链路用例的「剩余
  19s」是桩常量，未复刻 `fetch_sectors` 两段主扫的实际消耗；24s 截断
  证据由既有 ⑰/⑭ 用例覆盖。

## [2026-12-11]

### Added

- **`tools/sync_snapshot.sh`：变异基线前置的快照同步工具入仓（2026-12-10）**：
  冷备机上 `selfcheck_mutation.py` 的基线闸门会因本机 state 陈旧而带 ❌
  （[采集新鲜度] 判 pending.json 非当日、[预热任务] 判上次预热超 36h），
  闸门按设计拒绝出结论。工具把最小文件集（pending.json、
  history/{pushes,runs}.jsonl、history/beat.json、cache/marketwarm-status.json）
  从生产宿主只读导出（docker cp + scp）并覆盖本机快照：覆盖前备份现值到
  临时目录、覆盖后统一 600，宿主与容器名参数化，不内置任何环境信息。
  CONTRIBUTING 的变异流程同步加了使用指引。

### Changed

- **CONTRIBUTING 新增提交规则（2026-12-10）**：变异回归运行期间禁止
  `git add -A` / 全树提交——变异会短暂改写 `src/*.py`（注入→还原），
  全树 add 会把注入的缺陷代码带进提交。只 add 明确列出的文件，提交前
  用 `git diff --cached` 确认没有注入特征。

- **agent/ 并入主仓库、整体方案一起发布（2026-12-10）**：调研 Agent 原为
  被 `.gitignore` 排除的独立仓库、无远端、仅存于本机；按用户决定与主系统
  作为整体方案发布，以 `git subtree` 并入并保留原提交历史（tip 098fbd4）。
  运行时私有数据仍不入库：`agent/state/`、`agent/memory.md`、
  `agent/.venv`、`agent/logs`。CI 克隆由此获得 agent 源码（MW_AGENT_PY
  接线断言在 CI 也生效）；`agent/.venv` 不入库，8 项 venv 相关跳过逻辑
  不变。`Dockerfile.ai` 的构建上下文现在可直接来自仓库克隆。

- **容器运行时切到 SDK 驱动（release-2026-12-09 部署，2026-12-09 18:22）**：
  生产主机上镜像链重建为 `mw-20261209.1`（基础层）+ `mw-sdk-20261209.1`（AI 层：
  claude-code 2.1.335 / firecrawl-cli 1.30.0 / keenable 0.9.0 /
  claude-agent-sdk 0.2.165 / agent venv 预构建），compose override v2 接位
  （旧 override 原位备份）。容器实测：自检 `[AI 通道]` ✅ AI 驱动=sdk
  （冒烟 5.0s 真实返回）、镜像内桥测试 90 断言全过（一次性容器）、
  `CLAUDE_CONFIG_DIR` 下 `.claude.json`/transcript/plugins 均 0600、
  `[投递结果]` 当日模板兜底 3/13 未过半。自检唯一 ❌ 为 `[调研 Agent]`
  记录停在 12-08（旧镜像无 `agent/`）；agent 真跑窗口是**交易日
  16:05~17:55**（每小时唤醒、窗口内只跑一次），窗口外的 tick 只写
  `last_tick.json`（`gate=window`）不碰 `last_run_result.json`，因此容器
  内首次真跑验收在 2026-12-10 收盘窗口。

  已知限制（接受，不修）：① 容器形态下 agent 的 `_code_sync_threshold`
  （改阈值时把兜底值同步回 `src/` 的多份副本）写入的是**容器可写层** ——
  容器重建即回退到镜像内值；`sectors.json` 在 state 卷持久，正常读配置
  不受影响，仅在配置缺键、需要兜底值时才暴露。**重建镜像前应把兜底值
  同步进仓库源码**。② 镜像内 `/app/agent/uv.lock` 为 0644（只读层，
  容器内无法收紧），自检 `[状态文件权限]` 记为未验证；该文件不含凭据，
  接受。

### Fixed

- **板块名单连续多日取不完整（743/1063），名次失真（2026-12-11，用户实报）**：
  根因是主扫按 `fid=f62` 降序翻页、失败的几乎总是尾页（服务端每页硬上限
  100 行：行业 496 + 概念 567 要 11 页），被丢的恰好是「流出最猛」「涨/跌
  两端」。修法三件套：① `clist()` 页重试之间加退避（2s/6s，原先零等待
  三连击，撞上限流窗口等于白打；预算放不下则放弃并如实留痕）；② 新增
  **缺口补扫** —— `sector_rows()` 在确认没取全时，用服务端排序各补一页
  （`f3` 降/升 = 涨跌两端、`f62` 升 = 流出端、`f6` 降 = 成交额头部），
  每方向一次请求、正常轮零额外开销，并入后按 `f12` 去重；③ 口径同步：
  `hot._sector_meta` 新增 `extremes_f3_ok/f62_ok`，两端锁定时推送与面板
  不再说「名次不完整」，改为「涨跌榜两端已按全市场排序校准」（主扫缺口
  依然如实披露）。新增 `tests/test_sector_gap_fill.py`（72 断言：补扫
  触发/不触发、预算止步/预留/逐方向检查、单端失败、短页不锁定、
  complete 重算、退避序列、quiet 语义、口径切换、meta 接线、补扫行
  窗口标记、过滤后校准判定、旧缓存证据校验、窗口行优先拉成分股、
  两段主扫后再补扫的调用契约）。
  本机 run_all 131/0/0 全绿。独立评审（只读 + 变异验证）P0/P1 无；P2
  四条已修：members_unseen 分支同时披露主扫缺口、面板校准文案不再与
  「不代表全市场」长句打架、无全局 deadline 时补扫预算不为 None、
  补扫结果无条件留痕（锁定端/新增行数）；P3 数条一并处理（死变量删除、
  去重夹具含重叠行、旧用例桩掉退避睡眠）。随后独立的 Codex 评审提出
  两条 P1 与若干 P2，均已处理：① 补扫页只保证「原始排序头 100」在池里，
  而涨跌榜排的是过滤后的 `kept_all` —— 新增过滤后判定：窗口行过
  统计口径/成交额/成分股/去重后不足展示名额时，`extremes_f3_ok` 自动
  降级，文案回到「名次不完整」，不再过度宣称；② `Dockerfile.ai` 的
  `ARG BASE` 去掉旧批次默认值（漏传即构建失败），node 发行包与
  keenable 安装脚本按固定 SHA-256 校验；③ 旧缓存缺 `got` 时不再拿
  `pool` 冒充实取行数（不可核实就不写数字）。第二路只读复审又提出
  四条 P2，同样已修：A. 补扫延后到**两段主扫都结束后**统一执行，行业段
  不再挤占概念段主扫的预算；补扫加轮级累计上限（12s）与「剩余 >40s
  才补、单方向 ≤20s、低于 2s 不发请求」；B. 补扫页必须**满一页**才记
  「锁定」（限流短页可能不是排序头部，短页仍并入名单但不打窗口标记）；
  C. members 的 40s 截止时刻后移到 `fetch_sectors` 之后起算，带窗口
  标记的行优先拉成分股 —— 补扫不再反过来饿死校准证据；D. 旧热缓存
  缺证据字段 `ext_f3_gate` 时，「已校准」就地降级（面板同判据），
  消除部署后 TTL 窗口的误报；另把面板 `members_unseen` 纳入校准口径，
  与推送一致。Codex 复审另指出单边/空榜时 `min(3, len(side))` 门槛
  退化为 0，已改为**两端各需 3 条窗口证据**才宣称校准；补扫页再加
  「页内极值必须不低于池内极值」的头部校验，堵住满页但非头部的残余
  误锁。新增断言均做过变异验证（删标记、去掉预留/过滤后判定/头部校验/
  优先排序/缓存降级、恢复 min(3,len) 即变红）。第三路 Codex 复审中途因
  通道余额中断（不算评审通过，其余结论改由只读复评补齐），中断前报的
  1 条属实并已修：webui 的 `members_unseen` 只在 `_sector_meta` 为
  dict 的分支里赋值，**旧缓存缺 meta 时 UnboundLocalError 被兜底吞掉，
  整块榜单变成空榜**；已提前初始化 `_unseen`、兜底 dict 补齐同形键，
  `test_boards_completeness` 加 3 条断言（先红后绿），顺带钉住缺 meta
  时 `extremes_f3_ok=False`、`members_unseen=None`。第二路只读复评
  （针对 0b1e09c）又提出 1 条 P1 与 2 条 P2，均已修并做变异验证：
  E. 生产里 **alert 比 hot 先跑**（should_alert 在 analyze_cached 前），
  补扫「f3 优先 + 12s 轮级上限」在云兜底（单页实测 5~8s）下会把
  `f62_out` 饿死 —— 而 alert 主扫按 f62 降序，被截掉的正是流出尾部；
  改为方向顺序按调用方指定（alert 传 f62_out 优先、hot 用默认 f3 两端
  优先），已补方向按 `(fs, 方向)` 记账（两个调用方互不重复请求），
  轮级上限提到 24s，记账改用 monotonic（假时钟变异：回退 12s 即红）；
  F. 主扫整段为空时 hot 第二遍「重取缓存」实际会触发**第二次完整主扫**
  （最多 8 页），源失败轮白烧预算 —— 空段直接跳过；
  G. `analyze_cached` 重算路径的 setdefault meta 未经证据校验、
  `analyze` 的 `extremes_f3_ok` 用 truthiness —— 统一严格 bool/过
  sanitizer；另把 `_slim` 提为模块级并补双键标记的 JSON 往返断言。
  补扫测试 59→72 断言；四组新变异（12s 回退/去掉方向记账/忽略顺序/
  去掉空段跳过）各自精确变红，恢复即绿。第三轮复评再提 1 条 P1：
  alert 逐 fs 扫描且旧顺序把 f3 排在 f62_out 之后，8s/页时第一个 fs
  吃满 24s、第二个 fs 的 f62_out 仍拿不到名额 —— alert 改为**只补
  f62_out**（两段共 ≤16s），f3 两端交给 hot 的两段后补扫；同时
  `fill_order` 补去重/未知键/裸字符串防御，`hot.analyze` 的 extremes
  判定统一 `is True`。慢轮 8s/页下 6 个方向（30~48s）装不进 24s 的
  残余按保守文案处理（f3 未双端锁定时「名次不完整」，注释已改成如实
  口径）。补扫测试 72→78 断言；新增三组变异（alert 方向回退/不去重/
  裸字符串不特判）各自精确变红。

- **冷备（cli 驱动）自检 AI 冒烟误传 SDK 专属参数，0.5s 假红（2026-12-10）**：
  P5 回滚演练最后一轮自检报 `AI 空输出（0.5s）stderr="error: unknown
  option '--session-scope'"`。`--session-scope` 是 SDK 桥 `ai_sdk_run.py`
  的专属参数（独立会话账本），冒烟调用点原先**无条件**拼接 —— cli 驱动
  下前缀只有 claude 本体，参数直接落到 CLI 上 → unknown option（并因
  `--tools ""` 等后续参数一并被拒，冒烟快速失败）。生产 analyze 各调用点
  从不传该参数，故冷备的生产 AI 路径不受影响，坏的只是冒烟判据本身
  （会把「冷备 AI 可用」误报成通道故障）。修法：新增
  `marketlib.ai_smoke_scope_args()` 按驱动取值（sdk → 带 scope 参数；
  cli → 空），冒烟改为接线调用；新增 `tests/test_ai_smoke_scope.py`
  （4 断言：两档取值、selfcheck 接线、字面量回归）。本机 run_all
  130/0/0 全绿、锚点完整性 422 条 0 失配。

- **「关注板块」用复用快照时不标注数据时点；量能行成交额/成交量口径混排
  （2026-12-10）**：`analyze.run()` 每轮优先复用 collect 刚落盘的
  pending.json（≤360s），但 `_quotes_from_snapshot()` 不给行打
  `_snap_hhmm` —— 既有披露机制只认"全缺补齐"路径的标记，主路径成了盲区
  （用户实报：13:12 触发提醒的关注板块 8 行全是约 4 分半前的值、无任何
  标注；同条消息 TOP3 来自实时扫描所以准确，两段并排更误导）。现在复用行
  带 `_snap_hhmm` + `_snap_reuse`：`build_brief` 段头与 `_ensure_sector_gap`
  后置守卫对复用路径自动标注「数据截至 HH:MM 快照」；文案按来源区分
  （复用路径不再误写「本轮板块源未取到」）；复用成功时留一行含时点的
  [FEED] 日志。量能行由「今日至此刻 X亿（成交量为上日全天的 Y%）」改为
  「今日至此刻成交额 X亿，成交量相当于上一交易日全天的 Y%」—— 比例来自
  成交量（日K 量列）、金额是成交额（f6），原句并排混排会让读者认错主语。
  新增 `tests/test_snapshot_reuse_disclosure.py`（14 断言）。

- **全量变异 422/422 抓住、0 漏网，但空操作对照被误判 → 整轮判废且不回写
  基线（2026-12-10）**：两个根因都在 `selfcheck_mutation.py` 的判据层。
  ① `_fail_lines` 的续行归并只判「首字符是空白」而非 docstring 写的
  「更深缩进」—— 段内一旦出现过「未验证」行，后面所有缩进 ✅ 行都被逐行
  收进命中集合；其中「✅ AI 计时口径自洽（桩调用记下 4ms…）」打的是实测
  毫秒数，基线 4ms / 对照 0ms 的漂移被当成「新增未验证」→ 对照污染。
  修法：✅ 结论行永远不算失败证据（独立命中与续行都不算，并切断续行链）。
  ② `_DUR_RE` 只归一化分钟/小时/秒、不含毫秒 —— 补 `ms|毫秒`（全库
  must_contain 无一条含数字+ms/毫秒，已 grep 核对）。复现：用 runner 自身
  的 `_run_one_mutant(None)` 探针先复现污染（基线 4ms / 对照 0ms），修复后
  复验干净。同次探针还暴露了**环境问题**：代理隧道中途失联导致「clist
  不可用」未验证行真实翻转 —— 属运行环境，不计入判据（重跑前已将隧道换
  成带保活与自动重连的）。`tests/test_mutation_ctrl_diag.py` 新增
  PASS 7–9：✅ 不作证据 + 毫秒漂移不产生新增条目、毫秒归一化、明细续行
  归并不得误伤。

- **并入 agent/ 后两个用例的入场条件过期，CI 全红（2026-12-10）**：
  `test_agent_hard_cap.py` 原先以"agent/ 目录是否存在"决定跳过 —— 并入后
  目录恒存在，CI 跑到端到端段才 FileNotFoundError（`agent/.venv` 未构建）。
  改为分层：源码级断言（①②③⑦）在 CI 照常跑，端到端（④⑤⑥⑥b）需要
  venv、缺失时显式打印"未验证"后跳过。`test_audit_round3.py` 的 killpg
  检查进场后暴露平台差异：Linux 上未被 reap 的僵尸仍算进程组成员，
  `killpg(pgid,0)` 照样成功 → 检查恒红（macOS 相反；python:3.12-slim
  容器与本机分别实测）。探针前先 `_pr.wait()` 回收 leader，检查本意
  （整组 SIGKILL）不变。验证：本机全量 128/0/0 绿；Linux 容器复现 CI
  路径双绿。

## [2026-12-09]

SDK 驱动桥批次（用户指令：所有调用 claude code 的地方都用 SDK）。

发布门槛记录：

- `run_all` 128 通过 / 0 跳过 / 0 失败（rc=0）。第一次 127/1，唯一失败
  `test_kline_jump_threshold.py` 为活网取数在并行负载下的腾讯 WAF 抖动
  （该用例与 `src/alert.py` 均不在本批改动内；单跑复现 131 根真实 K 线）。
- 锚点完整性：422 条变异体 / 29 条特殊注入器跳过 / 393 条逐字匹配 /
  0 条失配。
- **全量变异未跑**（2~6 小时）；本批跑了 3 条 SDK 变异（3 抓住 / 0 漏网 /
  0 跳过，基线闸门干净），另对两处 P1 修复做了定向变异红验（回退判定
  退回旧语义、去掉 ps 重试，均精确变红）。
- `selfcheck` rc=1：红项全部为 **Mac 冷备语境**而非代码缺陷 —— 系统解释器
  无 claude-agent-sdk（P5 回滚须同时设 `MW_AI_DRIVER=cli`，否则 AI 全退
  模板）、launchd 任务全部 disabled、WebUI 未运行、SOCKS 出口隧道未加载。
  容器内 selfcheck 待部署后核。
- 独立复评第三轮：两处 P1（is_error 回退在 stream-json 生产模式恒不触发、
  ps 快照静默退化成一个都不杀）判定已解决且未引入新问题；容器侧三项
  （新版桥测试、`CLAUDE_CONFIG_DIR` 下 600、开机自检 `[AI 通道]` sdk 行）
  待部署后验。

### Added

- **AI 调用改由 claude_agent_sdk 驱动**（2026-12-09 用户指令：所有调用
  claude code 的地方都用 SDK）：新增 `src/ai_sdk_run.py`「claude 兼容 SDK
  桥」——argv 形状、stdout stream-json 事件流（紧凑分隔符，`_StreamScanner`
  的字节子串判据逐字兼容）、stderr 行为都与 claude CLI 完全一致，进程内部
  改用 `claude_agent_sdk.query()` 驱动同一个 CLI。生产两条调用点
  （analyze.py 盘中轮次、selfcheck AI 冒烟）经 `*M.ai_driver_prefix()`
  展开前缀；`MW_AI_DRIVER=cli` 一条环境变量回退旧形态。桥作为直接子进程，
  看门狗/预算/重试/重写/熔断/流解析全部零改动；后代清理由三段组成：①收到
  SIGTERM/SIGHUP/SIGINT 时同步清树再以 143/129/130 退出；②登记名单只增不减
  （中间层 claude 先退出会把顽固孙进程 reparent 出树，每轮重算就永远补不到刀）、
  收工要求"空且无新增"的确认轮；③正常/异常收尾也过一遍兜底清扫（SDK 半途崩
  不留 claude）。Linux 另设 `PR_SET_CHILD_SUBREAPER`；/proc 读不动≠已死；
  总预算 6s 严格小于看门狗 `AI_KILL_GRACE=10s`；stderr 留一行清理留痕（通路/
  subreaper/登记数/SIGKILL 数/耗时）。ps 快照对空表/缺自身做有界重试（并行
  门禁下 ps 偶发超时曾被静默吞成空表 = 一个后代都不杀；24 路压测可复现），
  仍退化则把通路留痕为 `ps-degraded`，不冒充正常。容器实测与本机两层树复现
  都证明"只抛 SystemExit 靠 asyncio 收尾"会留下孤儿 claude 继续烧网关额度。
- **跨轮常驻会话**：桥以 `state/ai_session.json`（08:30 分界，之前算前一
  交易日）逐轮 `--resume`，transcript 落 `CLAUDE_CONFIG_DIR=state/claude`
  （随 state 卷持久化，容器重建不丢）；跨日 / resume 失败 / resume 后错误
  零产出自动回退新会话一次；**已回放过内容事件（assistant/stream_event）的
  轮次不重试**（重试会把上一轮残文拼进正文、rc=0 静默推送）。result 收尾
  事件推迟到重试判定之后才回放：否则 stream-json（生产唯一模式）下
  is_error 的 result 一进流就被当成"已回放"，stale 会话回退恒不触发、一次
  本地会话问题被误写成 10 分钟通道熔断（第二路评审实测复现）；推迟后回退
  轮次的 stdout 也不会残留上一轮的 `API Error` 错误串。账本 0600 + flock +
  pid 唯一 tmp；自检 AI 冒烟用独立 `--session-scope smoke` 账本，不混进盘中
  会话。（app/state 卷备份与分享时注意：`state/claude/` 的 transcript 含
  plan 原文与持仓口径。）
  1M 上下文为该 CLI 版本对此模型的默认（实测 result JSON
  `contextWindow=1000000`）；800k 自动压缩由
  `CLAUDE_CODE_AUTO_COMPACT_WINDOW=800k` 继承（随 .env 注入）。
- 桥的 `--output-format` 默认值与 CLI 一致为 **text**（未显式传 flag 时
  回放 JSONL 会让 AI_OUTPUT_MODE=text 的正文闸门收到事件流）；`--session-scope`
  非法值直接报错。
- 桥显式传 `system_prompt={"type":"preset","preset":"claude_code"}`：SDK 对
  `None` 会传 `--system-prompt ""` 把 CLI 默认系统提示关掉，与直连 CLI 行为漂移。
- selfcheck `[AI 通道]` 新增驱动检查：非法 `MW_AI_DRIVER` 报红（不静默回落）、
  sdk 前缀形态与桥文件验证（用 `ai_driver_prefix_for("sdk", …)` 纯函数恒定
  执行，与当前生效驱动无关——保证 cli 回退模式下这两类缺陷仍可判红）、
  解释器可导入 `claude_agent_sdk`（sdk 生效时缺失即 ❌，cli 模式计入未验证）；
  另加 AST 接线断言「AI 调用点必须拼 `*ai_driver_prefix()`」。配套变异体
  3 条（`sdk-prefix-broken` / `sdk-prefix-unwired` / `sdk-bridge-missing`，
  总数 419→422）。
- agent/run.py 支持 `MW_AGENT_PY` 直连预构建 venv 解释器（容器只读镜像层
  跑不了 `uv run` 对 .venv 的写操作；且不装 uv 也能运行）——G7 调研 Agent
  进容器的运行时基础。

### Changed

- `AI 调用` 留痕日志新增「驱动 sdk|cli」字段（排查时区分驱动形态与模型）。

## [2026-12-08.2]

同日第二次发布（Docker 优先部署批）。

### Added

- **容器调度器补齐 launchd 的三个生产语义缺口**（Docker 优先部署，
  迁移方案 v0.3 的 G1/G2）：
  - `warm` 成分股预热任务进入调度表：每天 **08:30 墙钟**触发（对齐
    launchd `StartCalendarInterval`，不是"容器启动时刻 + 86400s"），
    且启动即跑一轮（`RunAtLoad`）。不补则 2–3 个交易日后 `[预热任务]`
    恒红、`[成分股缓存]` 空缓存 ❌。`Dockerfile` 相应补 `COPY tools/`
    ——漏拷的话 `_present_jobs` 会把 warm 静默摘出调度表。
  - **`XPC_SERVICE_NAME` 按 job 注入（仅容器环境）**：selfcheck/agent
    的生产推送是白名单闸门（只认 launchd 拉起的语境），容器里该变量
    天然不存在 → rc=1 的 webhook 告警与 agent 摘要推送**全部静默不发**。
    调度器在**容器里**（`MW_CONTAINER=1` 或运行时标记）按 job 注入与
    launchd 相同的值（selfcheck 跟随 `MW_LAUNCHD_PREFIX`，agent 精确
    `com.mison.marketagent`）；launchd 主机上手工启动调度器不会注入。
    白名单设计不变，终端手工跑依旧不推（闸门细节见 Fixed）。
- `.env.example` + compose `env_file`：AI key（`ANTHROPIC_API_KEY`）与
  代理（`MW_PROXY`）从 `.env` 注入容器。**不能**在 compose 的
  `environment:` 里写 `${MW_PROXY:-}` —— 那会在未设置时注入空串，把
  `conf/config.json` 的 `proxy` 字段静默覆盖（该变量"出现即生效，
  空串也算显式值"）。
- entrypoint 拒绝模板 webhook（`REPLACE_WITH_YOUR_KEY`）且校验其非空，
  同时校验两份 JSON 的合法性：拷模板直接启动的话程序能跑、日志干净、
  一条消息都发不出去——启动即拦。
- selfcheck 新增两块判别力自检：`[可选能力判据]`（5 例）与
  `[成分股缓存判据]` 的空缓存归因（7 例），各配变异体
  （变异体总数 419）。

### Fixed

- **XPC 注入加容器语境闸门**（Codex 评审 P1，安全）：注入只在容器环境
  （`MW_CONTAINER=1` —— 镜像里已写死；或 `/.dockerenv` /
  `/run/.containerenv` 运行时标记）发生。此前在 launchd 主机上手工/
  cron 启动 `scheduler.py` 会把 selfcheck/agent 变成生产推送语境
  （agent 会真推摘要）。附**主循环驱动测试**（假时钟 + 桩 `_spawn`
  驱动真 `main()`）：07:59 启动 → 恰好 2 次（RunAtLoad + 08:30 日历
  槽）；08:29 启动、首轮跨过 08:30 → 恰好 1 次（慢轮跳过不补跑）——
  同时证实评审所称「同日双跑」在真实循环中不存在（其结论来自简化
  状态机转写）。
- **firecrawl「用过、后来坏了」不再静默**（Codex 评审 P1）：`_fc_ok`
  成功时也落盘 `ok_ts`（原实现只在失败计数非零时重写文件，从没失败过
  的机器成功一次后什么文件都没有）；证据判定新增 CLI 凭据目录
  （`~/Library/Application Support/firecrawl-cli`、
  `~/.config/firecrawl-cli`）。nvm 升级把 CLI 带走后仍有痕迹可判红。
- **compose 的 state/logs 改 named volume**（Codex 评审 P1）：容器以
  UID 10001 运行，Linux 上 docker 会把**不存在的** bind-mount 源目录
  建成 root:root —— 全新 checkout 直接 `docker compose up` 会卡在
  entrypoint 的可写检查。named volume 首次创建继承镜像属主，开箱即用；
  数据持久性不变（备份用 `docker compose cp`，别 `down -v`）。
- **warm 的代理解析与 marketlib 同口径**（Codex 评审 P2）：`_pick_proxy`
  —— `MW_PROXY` 出现即优先（空串 = 显式清空并覆盖 config.json），
  修掉 `.env` 写 `MW_PROXY=` 时 collect/analyze 与 warm 语义分叉。
- **firecrawl 状态文件加共享 flock**（第二轮复评 P1）：`_fc_ok` /
  `_fc_fail_set` / `_fc_fail_bump` 原为无锁读改写 —— 并发下成功方会用
  旧快照把失败方刚写的 `until` 覆盖为 0（隔离竞态探针复现），对故障
  网关多打请求。现在三个写者共用 `_fc_state_update`（flock 串行化，
  数据仍是原子替换；锁不可用时退化为旧行为不阻塞取数）。
- **日历槽边界的第三个场景入测**（第二轮复评复核点）：首轮在 08:30
  **槽位之前结束** → 日历槽照常触发（RunAtLoad 轮 + 日历轮 = 2 次，
  与 launchd 一致）；「跳过不补跑」只发生在槽位 tick 时仍在跑的场景。
  判定以 tick 为粒度（≤1s），已用 `_drive(run_seconds=60/90)` 两向钉死。
- entrypoint webhook 校验加类型与形态（复评 P2）：要求字符串且
  `https://` 开头 —— JSON 里 `webhook: 123` 会被 `str()` 放过启动校验、
  随后被 analyze 拒收（容器活着却发不出消息）。
- **权限判据区分「可写→置红 / 只读→未验证」**（第二轮复评 P1）：容器
  里 `conf/` 是 `:ro` 挂载（还含镜像自带的 sectors.json），全新 clone
  按 README `cp` 出的模板默认 644 —— 原判据一律 ❌，Docker 用户首日
  起 rc=1（且经本批 XPC 注入会**真推告警**）。现在：只读且带
  group/other 位的敏感文件记 ⚠️ 未验证并给宿主侧修法（chmod 600 +
  属主对齐容器 UID），**可写**文件（我们自己建的状态/日志/锁）照旧
  置红；附 644 可写 / 444 只读两向已知答案锚。README 增「文件权限」
  说明。
- entrypoint 诊断分型（复评 P1/P3）：`conf/` 下文件读不到
  （PermissionError，Linux 上 600 但属主非 10001 的典型形态）与 JSON
  损坏分开报错并各给修法；plan.md 可读性在启动时即验证；派生镜像缺
  python3 时从静默跳过改为 ⚠️ 告警。
- **compose 的 `env_file: - .env` 改为 `required: false`**（容器冒烟
  实测 P2）：README 把 `cp .env.example .env` 标为可选、仓库本身也不
  带 `.env`，但文件不存在时 `docker compose config/up` 直接报错 ——
  全新检出照文档跳过就卡在第一步。现在缺 `.env` = 按未配置处理
  （与「从未部署 AI/代理」同语义），存在但写坏仍报错。需要
  compose ≥ 2.24。
- 计数口径与文案（复评 P2/P3）：AGENTS/CONTRIBUTING 的锚点数
  384→390（419−29）、CI 通过数 114→119；CHANGELOG 断言数
  （70/20）；selfcheck 的「空缓存归因 4 例」→ 7 例；
  `.env.example` 的 `ANTHROPIC_API_KEY` 改为注释掉（空串 env 与
  「未设置」在部分 SDK 语义不同）；scheduler/CONFIGURATION 注明
  「日历槽撞上慢轮 → 跳过不补跑」与 launchd 合并延后的已知差异。
- 文档口径（独立评审 P1/P2）：README/CONFIGURATION 原写「手工运行不推
  送 webhook」—— 对 `analyze.py` 不成立（它的推送**没有**语境闸门，
  交易时段手工跑会真推）。已改为「selfcheck/agent 有白名单闸门不推；
  analyze 手工跑会真推，演练先 `touch state/DRY_RUN`」。
- 接线守卫差一（评审 P3）：`_opt_cap_verdict` 调用点门槛 3→4、测试
  `>=4`→`>=5` —— 原值删掉一处真实接线仍全绿。
- CONTRIBUTING.md / AGENTS.md 的用例数（122→127）与变异体数
  （413→419）同步；scheduler/launchd 示例里「无 marketwarm 时空缓存
  报 ❌」等旧口径注释更新。
- **15y2 守卫（「未验证」计数可定位性）自身的误红**（D1–D3 端到端
  实测 P1）：`[预热任务]` 新增的「状态文件损坏 vs 不存在」分支写成
  计数在外、嵌套 if/else 两个「未验证」print 在内 —— 违反 15y2 的
  双向配对判据，自检把自己红掉（`ok_all=False`）。后果：全新部署
  （空缓存 + 无代理 + warm 尚未跑过）本应 rc=0 也变 rc=1，经本批
  XPC 注入会**真推 webhook 告警**——正是本批要消灭的"第一天假红"。
  修法：两个文案收进同一个 print 表达式（计数与 print 同块），并在
  守卫里补「自身范围标记（`15y2)`）丢失即 ❌」的兜底——标记丢了会让
  反向检查把全部 print 当自身排除、判据静默失效。e2e 五场景
  （A 全新部署 rc=0 / B 代理被移除 rc=1 / C 生产沙箱 rc=0 零 ❌ /
  D 只读 444 → rc=0 记未验证 / E 可写 644 → rc=1）复验通过。
- **`alert._kline_closes` 退回裸 curl 的漏洞补上**（run_all 真实网络
  断言实测 P1）：它是**同一个缺陷的第二处** —— 2026-11-03 修
  `marketlib._kline_ohlc` 的裸 curl 时漏掉了它，之后 5 周里它一直是
  全库唯一不走「直连→代理」降级链的取数路径。2026-12-08 本机 IP 再
  被腾讯风控（直连一律 WAF 挑战页），`_kline_closes` 静默返回 None →
  `ewma_sigma` 退回静态值，紧急推送阈值基于错误 σ，**连日志都没有**。
  改为走 `M._tx_kline_fetch`（直连失败自动经代理重试；两路都挂才
  None，且补一条「直连与代理均不可用」日志）。`[网络降级链]` 的接线
  不变量从 `_kline_ohlc` 扩到 `_kline_closes`（AST 认调用不认注释），
  并配变异体 `kline-closes-bare-curl-back`（419 条）。

### Changed

- **可选能力缺失按"使用痕迹"判红**（`_opt_cap_verdict`）：firecrawl /
  keenable / claude CLI 在从未部署的容器/新机器上缺失 → `ℹ️`（与
  「未配置代理」同级的部署形态，不再 rc=1 常亮、每日告警）；
  本机有使用痕迹（firecrawl 失败记录、keenable 用量文件、`~/.claude`、
  `ANTHROPIC_API_KEY`）却缺失 → 仍 ❌（2026-10-23 nvm 升级把 firecrawl
  路径带走的事故形态不能静默）。
- **全新部署首跑不再假红**：成分股缓存为空且预热**尚无完成记录**时记
  「未验证」（容器里 warm 与自检同为 RunAtLoad，首轮自检先到是常态）；
  有完成记录仍为空 → 仍 ❌（目录被清/warm 假成功）。
- **未配置代理的部署不再天天告警**：warm 只走代理（设计如此：不拿本机
  IP 空撞东财），无代理时必然 rc=2（reason=`proxy not configured`）。
  此前会被 `[预热任务]` 判 fail、`[成分股缓存]` 判 fault —— 容器/新用户
  首日与每日 rc=1 假红，且本批 XPC 注入会让它真推 webhook。现在：
  缓存为空（从未预热过）= 部署形态 → ℹ️；缓存非空（预热过、代理被
  移除）= 真故障 → 仍 ❌；缓存状态判不了时保守置红。判据
  `_warm_proxy_unconfigured` + `members_present` 维度有构造值覆盖
  （[预热任务判据] 12 例）并配变异体（`warm-proxy-skip-judged-fail`）。
- 预热状态文件「损坏/不可读」与「不存在」区分开（评审 P3）：前者是
  曾跑过、状态丢失（记未验证并明示「状态丢失」），后者是全新部署。
- `marketlib` 的 firecrawl/node 查找加 **PATH 兜底**（nvm 优先不变）：
  Linux/容器里 node 与 firecrawl 走发行版或 `npm i -g`，原先只认 nvm
  路径 → 在镜像里装好了 CLI 兜底层也永远不可用。
- README 改为 **Docker-first**（容器为推荐部署，launchd 移到「其他部署
  方式」）；`docs/CONFIGURATION.md` 新增「容器部署」一节（调度语义、
  推送语境注入、可选能力判据、`.env` 语义）。README 的用例数下限同步
  到 127。

### Tests

- `tests/test_scheduler.py` 扩到 70 断言：warm 任务与 `DAILY_AT(8,30)`、
  `_next_daily` 墙钟算术（跨日/跨年/边界秒）、`_advance` 接线（主循环
  四处触发点）、`_job_env` XPC 注入与真实闸门对表（selfcheck
  `_push_context` 认账、agent 精确值）。
- 新增 `tests/test_opt_cap_verdict.py`（20 断言）与空缓存归因 7 例
  （`test_members_freshness_verdict.py`）。
- 新增 `tests/test_unverified_print_pairing.py`（13 断言）：把 15y2 的
  「未验证」双向配对判据搬进 run_all —— 计数无 print / print 无计数 /
  12-08 被禁的嵌套形状各有已知答案样本，形状违规在提交前就红，不等
  生产自检误红。`bash tests/run_all.sh` 127/127 通过。
- **v9 全量变异（419 条，最终树）：419 抓 / 0 漏 / 0 跳过 / 0 静默**，
  空操作对照干净，基线回写全绿。零覆盖段 2 个（`[成分股缓存]`、
  `[预热任务]`）—— 判据已抽纯函数并由「判据」块构造值 + 专属变异体
  覆盖，剩薄接线。单条验证：`kline-closes-bare-curl-back` 被抓
  （段=[网络降级链]）、空操作对照 rc=0/0 ❌。
- 容器冒烟（docker build + 实跑）：镜像构建过；模板 webhook 被
  entrypoint 拒绝（rc=1）；生产形态（named volume + TZ）启动后 jobs
  表含 `warm/每天08:30`、agent 因镜像不含而预期移除、webui 返回 200、
  `XPC_SERVICE_NAME=com.mison.marketselfcheck` 只注入 selfcheck 子进程
  （scheduler 自身无）；warm 首轮 rc=2（proxy not configured，符合
  设计）；容器内 selfcheck 唯一 ❌ 为 eastmoney（容器未配代理时直连被
  封的真实信号，其余 21 项 ℹ️/未验证）——可选能力零假红。

### 发布门槛偏离（按 CONTRIBUTING 发布前检查清单第 3 条写明范围）

- 第 3 条 `selfcheck` rc=0 本次未达成：发版时（22:2x 盘外）自检 rc=1，
  唯一红项是「当日模板兜底 **10/10 轮**」—— 2026-12-08 全天 AI 单轮
  超时（自检原文归因：取数只占预算 <4 成，是 AI 自己跑太久），属当日
  生产 AI 通道实况，与本批代码无关（本批未改 AI 调用路径；今晨
  release-2026-12-08 已就同一红项记录过一次偏离）。同一次运行里本批
  相关项（可选能力判据、成分股缓存、预热任务、状态文件权限）均为
  ✅/ℹ️；另 3 项未验证为 baidu 风控窗口、历史日回退无日志覆盖、
  盘外存活检查不适用。

## [2026-12-08]

### Changed

- AI 单轮预算地板按实际使用从 180s 上调到 **220s**（`AI_MIN_CALL`）。
  2026-12-07 慢通道实测：8 轮 AI 有 4 轮退模板，其中 3 轮首调在 180/193s
  被掐（取数 47–100s 把预算压到地板附近），而同一天 224s/226s 预算的
  调用成功产出——200s 级是真实成功区间，旧 180s 的 P75 口径已不覆盖。
  整轮最坏 120(计费)+220=340s，仍在收盘槽位已接受的 360s 之内；代价是
  慢轮更容易吞掉一个 300s 调度 tick（340s 为计费口径，墙钟另计掐停
  延迟与收尾开销）。当日评审（W1 P2）发现普通槽位没有失效收缩会让尾段
  出现「发模板 → 整条丢弃」的反转窄带，已在合并前修复（见 Fixed）。
  配套把
  `tests/test_data_overrun_no_double_bill.py` 的地板上界从 200 放宽到
  225，并解耦三处与 180 巧合耦合的断言/锚（`test_ai_budget_floor.py`
  两处 `AI_MIN_CALL - AI_FINAL_MARGIN` 与 `selfcheck.py` 的
  `ai_final_floor` 已知答案锚 → 字面量 160.0）。

### Fixed

- 普通槽位也按距失效时刻收缩 AI 上限（评审 W1 P2，只压不抬）：此前
  只有收盘三槽位收缩，10:00 槽宽限尾认领 + 慢取数 + AI 跑过 180s 的
  组合会越过失效时刻、被推送前复查整条丢弃；现在普通槽位同样按
  「剩余 - 20s 余量」封顶，首调与重写都受约束（重写另与首调上限取
  min）。自检 `ai_final_floor` 已知答案锚补 10:00→189s 一行。
- 启动失败重试路径消费 `[budget-exhausted` 标记（评审 S1 P3）：重试被
  同轮预算或槽位收缩挤掉时记 `budget` 归因、不写熔断，此前会落进
  通用分支记错归因并熔断 10 分钟。
- 人称闸门对「我」字头股票名误拦（生产实测）：`PRON_RE` 命中
  「龙头我爱我家」的「我」，2026-12-07 14:36 整条「决策时段」模板
  推送被拦、回滚重试，17 分钟后靠龙头换人才送出（期间白烧两轮取数 +
  两轮 220s AI）。修法为 PRON 判定前整名剔除 `_WO_STOCK_NAMES`
  （我爱我家/我乐家居）；按首字排除行不通（「我家」是真·人称）。
- 同轮第二次及以后的 AI 调用（禁用词/结构重写）剩余预算不足 5s 时直接
  跳过：此前 10:00 那轮首调 224s 成功后，结构重写只剩 ~0.4s 预算，照样
  拉起一次 CLI、立刻被掐——必然零产出，还在日志里留下误导性的
  「AI 终止」。收盘尾部 40s 级的重写（既定设计）不受影响。
- **❌ 失败行判据收敛为行首标记**（2026-12-07 全量变异基线实测 P1）：
  自检 [投递结果] 段的 ℹ️ 结构缺段行正文带「不置❌」字样，所有"行内
  含 ❌ 即失败行"的判定都被它污染——变异基线闸门把 rc=0 的干净基线判成
  「❌ 行数=2」（ℹ️ 行 + 紧随的 ✅ 槽位投递行被当作续行）当场中止；
  自检告警的「首个失败」与去重指纹也会取到该 ℹ️ 行而不是真缺陷。
  现统一为 `strip().startswith("❌")`：变异框架 `_fail_lines`/
  `bad_sections`/`_first_fail_detail`/`silent_fail` 计数，自检
  `_current_run_fail_lines`（告警正文 + 指纹）；ℹ️ 文案改为「设计内
  取舍，不算失败」，非失败行不再携带 ❌ 字形（告警正文本身叫用户
  `grep ❌` 定位）。新增 `tests/test_fail_line_marker.py` 15 断言双向
  守卫（散文不计 / 真失败仍计）。
- 普通槽位收缩带引入的三处每日假红窗口（评审 S1 P2 + S2 P2）：给
  `tests/test_ai_round_deadline.py`（10:32:01–10:34:39）、
  `tests/test_ai_launch_retry.py`（11:59:36–11:59:39）与
  `selfcheck.py` 上游断流重试探针（09:34:35–09:34:40，生产自检假告警）
  钉墙钟，敌意时钟实测通过。
- `PRON` 股票名遮蔽从"删除"改为**同长度「□」占位**（评审 S1 P3）：
  删除会改变字符邻接，`(?<![自])` 会把「数据来自我乐家居我核实过」这类
  真·第一人称放行；占位方案保持邻接语义，命中串仍与原文逐字一致。
  `test_safe_wo_stock_names.py` 补两条邻接用例。
- 启动重试路径的 budget 归因收敛为单一值（评审 S2 P3）：走到重试前
  `_ROUND_AI_MS` 必然非空，`budget-skip` 臂不可达，去掉误导性三元；
  重试被 <5s 守卫跳过时归因 `budget`、不写熔断（S1 P3 的 marker 消费
  块此前无测试，现由 11:59:36 场景钉住）。
- `edge_pins.json` 落盘权限 0644 → **0600**（2026-12-07 重跑变异时的
  基线闸门抓到）：`marketlib._edge_save()` 用裸 `open(tmp,"w")` 继承
  umask，与 `state/cache` 其余缓存（0600）不一致，被 [状态文件权限]
  判「group/other 位」红。改走 `_atomic_write_json`（mkstemp 0600 +
  fsync + replace），`test_edge_pin.py` 补权限断言（先红后绿）。
- 变异回归两条漏网的根因修复（2026-12-07 全量实测，105 抓住时的 2 条）：
  ① 自检 [行情主机排序] 的活体判据只在 `PERMANENTLY_DEAD` 非空时有
  判别力（生产当前为空 → `em-hosts-perm-unsorted` 漏网），新增**夹具
  子检查**：临时把一台真实候选标成永久封锁、断言被排到末位再恢复，
  任何环境都有判别力；② `arity-mismatch` 变异体的 3 参替换前提被
  11-27（30d74a3）给 `threshold()` 增加的 `cfg` 第三参合法化，
  [跨模块参数个数] 正确地不再报（11-18 全绿时还是 2 参签名）——
  替换更新为 4 参、must_contain 同步。两条均单条复跑 caught，
  锚点完整性 413/29/0。
- ❌ 行首判据的**续行合并**修正（2026-12-07 v4 全量实测，136 抓住时
  的 2 条假漏网）：失败汇总行的缩进明细正文常引用 ❌（如「不计 ❌ →
  坏源不告警」），行首判据把明细排除出独立失败行后，又因原续行条件
  `marker not in line` 被排除出续行合并 → 明细文本从命中集合消失，
  must_contain 假漏网（feeds-risk-flag-forged / feeds-risk-signal-dropped）。
  修正：紧邻失败行、缩进的散文 ❌ 行**并入该失败项**；非邻接散文行
  依旧完全不计（基线闸门的安全边界不放松）。`test_fail_line_marker`
  补 ②b 用例（先红后绿，19 断言）。
- 全量变异 v5（2026-12-07，413 变异体 + 1 空操作对照）**406 抓住 /
  7 漏网 / 0 跳过 / 0 静默**，基线 rc=0 且 0 条 ❌ 行。7 条漏网全部
  是锚点/注入器自 11-18 上次全绿以来随生产演进失配（**无一为判据
  逻辑缺陷**），逐条修复并单条复跑 caught；目标变异体
  `ai-tools-not-disabled` 抓住（rc=1，[AI 通道]）。具体：
  ① `plan-md-stale-position`：plan.md 标题改为「（2026-12-07 收盘）」
  后，旧注入器按 `（{日期}）` 字面替换失效（日期后紧跟"收盘"），改为
  按标题正则 group(1) 的**位置**替换；② `plan-md-threshold-drift`、
  `kline-impossible-date-kept`、`quote-source-trust-emtest`、
  `webhook-url-malformed`：检查项的 ❌ 文案演进后 must_contain 未同步
  （命中集合里没有旧文案），按现行文案更新；
  ③ `https-hosts-include-permadead`：判据依赖 `PERMANENTLY_DEAD`
  非空，生产当前为空 → 变异体注入时同时补一行把夹具主机加入该集合，
  触发条件不再依赖运行时状态；④ `planmd-pct-read-as-threshold`：
  两层失效叠加 —— plan.md 现行内容已无「下方 N%」恒科句（11-20 修掉
  的误报原形态），注入器改为**源码降级 + plan.md 追加夹具句**；随后
  发现 `apply_mutant` 的 `_INJECTORS_SRC` 分派是**硬编码 3 个名字的
  元组**，第 4 条注册进表后从未被调用（apply 走裸逐字替换返回 True、
  夹具没写进沙箱 → 变异体空转），分派改为按注册表成员判断。
  该教训与此前 em-hosts 一致：先问触发条件是否存在，再问检查项。
- 七条修复后**同树全量复跑 v6**（2026-12-07 深夜至 12-08 凌晨）：
  **413 抓住 / 0 漏网 / 0 跳过 / 0 静默**（413 变异体 + 1 空操作对照），
  空操作对照干净（rc=0、0 ❌ 行），锚点健康度 386 有效/跨行 192/15 条
  >200 字符/11 条 <20 字符，零覆盖段仍为 [成分股缓存]/[预热任务]
  （设计内，无变异体覆盖），增量基线已回写全绿。
- **[成分股缓存] 维护失效判据的前提修正**（2026-12-08 09:06 生产告警
  假红）：原判据「最新一份 >3 天 ⇒ 预热任务可能失效」把正常的 **7 天
  TTL 锯齿**当故障 —— `hot.members()` 对 TTL 内的缓存直接命中、不重拉
  不重写，warm 每日跑但只在缺失/临近 TTL 时才真正发请求（其 docstring
  写明「5 天内不必为空打一轮」）。`[实测]` 12-08 晨：1047/1063 个文件
  停在 12-03（全部在 TTL 内）、[预热任务] 当晨 rc=0 成功，而自检报 ❌
  「最新一份已是 3.0 天前」并把 rc 抬成 1、推了 webhook。修法：判据抽成
  纯函数 `_members_freshness_verdict`（empty / dead / partial / ok），
  dead 的新口径 = 最新一份 > TTL+1 天宽限且期间过了 ≥1 个交易日（宽限
  覆盖「到期日恰逢周末/长假」）；过半过期仍记未验证、不置红。新增
  `[成分股缓存判据]` 构造值自检块（7 例：锯齿/TTL 宽限/长假/空/脏数据
  + AST 接线断言），补上了该段此前的**零变异覆盖**：新变异体
  `members-freshness-dead-branch-always-ok` 单条复跑 caught（rc=1，
  ❌行=1，段=[成分股缓存判据]）；`tests/test_members_freshness_verdict.py`
  13 断言（含「3.03 天 = ok」的生产实测回归锚 + 旧 3 天规则已知答案锚）。
- **[状态文件权限] 豁免 `.git/` 元数据**（2026-12-08 09:06 生产告警，
  与上一条同晨）：`.git/orca-checkpoint-indexes/<id>/meta.json 0644`
  被扫描判红 —— 那是 Orca 评审工作流的 checkpoint 索引，git/Orca 自己
  创建的元数据，不是本系统状态文件；本判据守的是**我们自己代码的
  umask 缺陷**（`.market-watch/` 本身 700，无实际暴露面）。`_sens22`
  按顶层路径分量豁免整个 `.git/`，并补两条合成路径锚
  （`.git/**/meta.json` → 公开、`.git/config` → 公开）。
- 变异框架两处健壮性收紧（2026-12-08 独立评审 3 条 P3）：
  ① `_inj_planmd_pct_read_as_threshold` 补上与通用逐字替换路径同款的
  守卫 —— 非唯一锚拒绝替换、替换后 `ast.parse` 不通过拒绝注入（此前
  特殊注入器只查 `old not in sc`，锚点重复时可能造出"半血"缺陷伪装成
  假漏网）；② `test_mutation_ctrl_diag.py` 补第 6 节：变异体名单无重名、
  同一名字不得同时注册两张注入器表（`_INJECTORS` 先查会吞掉
  `_INJECTORS_SRC` 的注册 —— 与本次根因同型）、注册表不得有名单外的
  孤儿名；③ 夹具值 `3.4` 与未来真实阈值相撞的理论风险（评审 P3-2）
  记录不修：真阈值是点位（当前 3367.15），百分比与之相撞可忽略。
- **最后一个零变异覆盖段收口**：[预热任务] 段补 `[预热任务判据]`
  构造值自检块（9 例：健康 / rc≠0 / 停跑 48h / 长假 0 交易日 / 非交易
  日跳过 / 缺文件 / 坏时间戳 / 未来时间戳 / 缺 rc，+ AST 接线断言）——
  沙箱里状态文件永远是健康快照，异常形态造不出来正是它零覆盖的原因
  （与 [成分股缓存判据] 同型修法）；新变异体
  `warm-status-age-rule-never-fires` 单条复跑 caught（rc=1，段=
  [预热任务判据]）。至此 v6 报告的两个零覆盖段（[成分股缓存]/
  [预热任务]）全部有了变异覆盖。
- 评审 P3-2 从「记录不修」升级为**注入期守卫**：pct 夹具在注入前读
  沙箱 `sectors.json` 的 `hstech_down`，恰等于 3.4 时拒绝注入 —— 让
  回归报告「跳过」而不是静默失去触发条件（假漏网的另一种成因）。
  拒绝路径实测：两条变异体（planmd-pct-read-as-threshold 与新
  warm-status 变异体）单条复跑均 caught，锚点完整性 415/29/0/0。
- 权限判据文案修正：`敏感 .md 分类错误` → `敏感文件分类错误`（该消息
  同时用于 .json 等合成路径锚，旧文案误导；无变异锚引用，安全改名）。

### 发布门槛偏离（按 CONTRIBUTING 发布前检查清单第 3/5 条写明范围）

- 第 3 条 `selfcheck` rc=0 本次未达成：发版时本机自检 rc=1，唯一红项
  是「当日模板兜底 3/3 轮」—— 2026-12-08 盘中 AI 网关上游持续抖动
  （上游网关 HTTP 5xx / 流中断 / first-byte、rewrite、budget
  三种掐停），属外部通道状态，非本批代码缺陷；同一次运行里本批修复的
  [成分股缓存]、[状态文件权限] 与新增的 [成分股缓存判据]/[预热任务判据]
  均为 ✅（生产实测原文）。
- 第 5 条全量变异**未在发版前跑完**：v8（415 条，含本批 2 条新变异体）
  发版时仍在运行（宿主机外部负载 + swap 近满，预计晚间完成，结果回填）。
  本批发布依据：v6 全量 413 抓/0 漏/0 静默（2026-12-08 凌晨，紧邻本批
  的树）+ 本批增量的逐条验证（members-freshness / warm-status 两条新
  变异体单条 caught、planmd-pct 复验 caught）+ 锚点完整性 415/29/0/0 +
  run_all 125/0/0 + 目标 commit CI 绿。

### Added

- 新测试 `tests/test_safe_wo_stock_names.py`（12 断言）：我字头股票名
  放行 / 真·第一人称仍拦 双向守卫，含股票名紧贴真代词的邻接样例。
- 新测试 `tests/test_members_freshness_verdict.py`（13 断言）：成分股
  缓存维护失效判据的行为契约（见 Fixed 同批次条目）。
- `AI 调用` 日志行新增 `effort` 字段（生效的 `--effort` 值；未传时显示
  `CLI 默认`），并在 `test_ai_observability.py` 加了行为断言；
  `selfcheck_mutation.py` 的
  `ai-observability-log-removed` 变异锚同步更新为含 effort 的逐字文本。

## [2026-12-07]

### Fixed

- 第八轮全量审查（2 Codex + 3 只读）修复：`tests/test_ai_budget_floor.py`
  ④d 桩掉墙钟（此前每天 15:11:21–15:12:39 有约 80 秒必红窗口，CI 与
  本地各一个）；自检告警哨兵在写 `sig` 前先 flush stdout（launchd 块缓冲
  下可能记录**上一轮**的首条 ❌ 指纹）；`[状态文件权限]` 实目录锚遇
  保留名被软链/非空目录预占时记「未验证」，不再假红或静默空转；
  `_push_context` 按生效 `MW_LAUNCHD_PREFIX` 匹配 launchd label（自定义
  前缀部署不再永不推送告警）；变异框架补齐
  `threshold-default-drift-cfg-kwarg` 的 `_MUST_EXTRA` 登记；变异锚
  `hkclosed-wording-lost-earlyreturn` 加唯一上下文（其 old 在 analyze.py
  出现两次，自 12-03 起被运行时静默跳过、从未真正注入）。
- 守卫加强（`tests/test_selfcheck_guards.py` 75→77 断言）：去重调用实参
  顺序（`(last, sig, today)` 互换即红）、去重变量的动态写（`globals()`
  下标赋值 / `setattr` / `exec`/`eval` 常量串）、`_hook` 取用必须在
  `if not _deduped:` 分支且发送分支必须 `elif _hook:` 内含 `urlopen`、
  webhook 域名判据的 Not 极性 + `_shape_bad.append` 后果 + `_main` 调用点、
  `_dir_link_exempt` 极性、`_clean_stale_probe` 调用点、
  `_unlink_probe_link` 必须位于 finally 且实参 `(_ld22, DIR)`；
  `_in_dead_branch` 补 `while False` 与布尔运算尾部常量（`… and False`）。
  以上每种形态都用注入实测先红后绿。`test_anchor_integrity.py` 新增
  「锚点必须唯一」判据（非唯一锚点会被注入器拒绝、运行时静默跳过）。
- 收盘 AI 最终地板纳入 `deadline` 槽位（失效同为 15:00；数据阶段超支把
  起跑推过 14:55:40 时按「剩余 − 20s 余量」收缩，与 summary/15:00 同一
  失效家族）；`ai_final_floor` docstring 修正「剩余 ≤ 余量」段措辞 ——
  既有取舍是赌低 effort 快完成仍可送达，不是「反正会被复检丢弃」。
- 慢调用 ERR 日志的后果措辞按槽位区分（`_slow_call_note`）：`summary`/
  `15:00` 写明「按设计允许跑满，无后续轮次可吞」，`deadline` 写明「当日
  最后机会，但慢轮仍会吞掉后续整点触发」；原先三个槽位共用一句「会吞掉
  后续轮次」，与收盘槽位的实际语义不符（S1 复评 P3，仅日志文案，
  按仓库口径纯文案不设测试锚）。
  同处注释「两个收盘槽位」修为「收盘三个槽位」。
- 收盘槽位**重写上限**不再被墙钟推进抬回（2026-12-07 Codex 评审 P1）：
  `ai_final_floor` 在「剩余 ≤ 余量」会回落 180s（首调保留「赌快完成」
  语义），但重写发生在首调之后 —— 15:34:00 首调 cap=40s、跑满 40s 后
  重写入参时钟已到 15:34:40，旧实现于是放行 180s，越过 15:35 被推送前
  复检整条丢弃，`后续只压不抬` 被墙钟推进打穿。新增 `_ROUND_AI_FIN`
  记录首调生效上限，后续调用取 `min(当前 floor, 首调上限)`；④k 锚住
  该时序（无修复时实得 `[40.0, 180.0]`，红）。
- 第八轮 Codex 安全评审 3 条 P1：①告警发送失败日志的脱敏只替换 webhook
  原文，`urllib` 的 `InvalidURL` 文本用 `%r` 拼 URL（key 里的换行变成
  `\n` 字面转义），替换匹配不到、key 原样落进 `selfcheck.err` ——
  `_redact_hook_text` 现同时替换 unicode_escape/JSON/repr 三种转义形态，
  并以 `key=<值>` 正则兜底；②软链探针用固定保留名，`islink`/`readlink`
  检查与 `unlink` 之间是 TOCTOU（检查后被同名普通文件顶替即误删）——
  改用 pid+urandom 一次性随机名，历史残骸按前缀回收且仍只认「链接目标
  == DIR」；③`_sens22` 的 venv 豁免原按**绝对路径子串**判，DIR 位于
  `…/.venv/…` 下时 conf/ 全部逃检、`conf/.venv/…` 也被豁免 —— 改按
  相对 DIR 的路径分量判，只豁免顶层/agent 内的第三方树，并补 3 条
  合成路径锚。
- 第八轮 Codex 评审 2 条 P2：`_webhook_host_ok` 不再先 strip（旧实现
  剥掉首尾空白后校验通过、探针却用未 strip 的原值，校验与使用不一致；
  `urlparse` 的 hostname 会保留尾部空格），带首尾空白的主机直接判非法；
  发布口径统一 —— CONTRIBUTING/CHANGELOG/Release 说明把 `run_all`
  写成「本机满配 122/0/0；CI 无 agent/.venv 为 114 通过/8 跳过/0 失败、
  rc=2」，不再只写 122/0。
- 守卫再加强（`tests/test_selfcheck_guards.py` 77→94 断言，逐条注入
  先红后绿）：webhook 判据实参钉死 `_host2`（换成常量 = 双层静默）；
  `_hook` 的 Store 面收敛（try 之后插 `_hook = None` 即红）；`not not`
  双否定不再算 not 极性；发送分支里塞进 `if False:` 的 urlopen 不算；
  动态写扫描补 `globals().update` 常量键与全常量 f-string 折叠；
  告警脱敏的转义/截断形态各加锚；patch `paths.LAUNCHD_PREFIX` 的自定义
  前缀行为锚 3 条（此前改回硬编码默认值全绿）。
- 守卫收尾（2026-12-07，把上一轮交接的 3 条 P3 与 1 条保守误红全部
  消化，断言数不变 94、判别力更强）：dedup 实参改为**按函数签名绑定**
  后钉变量 —— 位置与关键字两种等价写法都放行（`today=_today_sc`、
  全关键字），错绑/缺参/重复实参/`*args` 展开仍红；`_hook` 的异常兜底
  None 不再只看「在处理器内」，还要求同一或更外层处理器的子树里真有
  一次 `.get("webhook")` 取用尝试（整段兜底被替换成 `_hook = None` 即
  红）；动态写扫描补 **Attribute 目标**（`sys.modules[__name__]._hook
  = None`）与 **`globals()` 别名容器**（`_g = globals()` 后
  `_g.update({...})` / `_g["_deduped"] = True`）。同处理器「先 `.get` 后
  `_hook = None` 覆盖」不放行（None 只被**更外层**的记功处理器放行）；
  `.update({...})` 的常量键检测对任意接收者生效（含
  `__dict__.update`）；别名收集含带注解的 AnnAssign。17 条注入（7 新
  形态 + 4 回归抽样 + 6 关键字正负例）全部按预期判红/判绿，且在 /tmp
  副本上执行、生产树零改动。已知边界（留档、不设判据）：诱饵 print、
  Lambda/Comprehension 作用域、调用顺序挪动、运行时拼接的动态写，以及
  「先 `.get` 后经恒抛错嵌套分支 `_hook = None`」的对抗形态（静态判据
  无法证明路径互斥）。
- `_push_context` 成功分支的依据串回显实际命中的 label（自定义前缀部署
  不再指向不存在的默认任务名）；`conf/launchd.example.plist` 的任务
  清单注释按实际检查项名与红/未验证来源改写（`[调研 Agent]`、
  `[定时任务]` 代理隧道判定、`[预热任务]`/`[成分股缓存]`）。

### Changed

- `docs/ARCHITECTURE.md` 目录树补齐 `tools/`、`agent/`（独立仓库）、
  `docs/`、`state/`、`logs/`；`conf/launchd.example.plist` 任务清单从
  「4 个任务」改为完整 7 个并标注各自对应的自检项（缺 agent/proxy/warm
  时自检会显式报 ❌，属设计内）；`docs/RELEASE.md` 记录 TUN/fake-IP 宿主
  的 fetch 差异（origin 的 fetch/push 已统一走 `ssh.github.com:443`）。

### 验证

- 第八轮：`run_all` 本机 122/0/0（rc=0；CI/无 agent/.venv 为 114 通过/
  8 跳过/0 失败、rc=2）、锚点 413 条/29 跳过/384 逐字/0 失配且
  「0 条不唯一」、doc contract 31/31、guards 94 断言、预算地板 32 断言；
  19 条故障注入先红后绿（含此前全绿的 9 种等价破坏形态：实参互换、
  `globals()` 覆盖、`_hook` 反转/写死、webhook 极性/布尔尾部/丢后果、
  venv 豁免反转、探针回收移入死分支、软链回收实参互换；以及 ④k 的
  「重写被墙钟抬回」），另有 11 条新守卫注入全部先红后绿（webhook 实参
  换 `_u2.path`/写死常量、`not not` 双否定、`_hook` try 后覆盖与 try
  体内再置 None、urlopen 塞 `if False:`、`globals().update` 与 f-string
  下标动态写、host strip 回退、自定义前缀回退、脱敏整函数回退），
  `_sens22` 以 AST 提取真实函数体做红绿对照（旧子串实现对 DIR 含
  `.venv`、`conf/.venv`、`conf/site-packages` 三条敏感路径全部漏检）；
  cp 还原后各文件哈希一致；12-07 守卫收尾 17 条注入（7 新形态 + 4 回归
  抽样 + 6 关键字正负例）在 /tmp 副本上按预期判红 15 / 判绿 2，生产树
  零改动。生产自检手工跑 rc=1 仅因既有
  「12-04 模板兜底 8/14」历史项（下一交易日报告日重算），
  `[状态文件权限]`（含新增合成路径锚与一次性软链探针）/
  `[推送守卫]`/webhook 结构各项通过。CHANGELOG 旧
  「121/0（终态多轮）」笔误改为 122/0。
- 发布门槛偏离（按 CONTRIBUTING 第 5 条写明范围）：本机
  `python3 src/selfcheck.py` 仍 rc=1，唯一红项是修复前轮次的「12-04
  模板兜底 8/14」历史统计（下一交易日报告日重算后自然消失），非本批
  代码缺陷；413 条全量变异本批未跑（安排在 2026-12-07 收盘后补跑），
  发布依据为 run_all 122/0/0、定向注入矩阵（17 条）与冻结字节复评；
  CI（3.11/3.13/3.14）在目标 commit 全绿后才打 tag。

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
- `bash tests/run_all.sh` 本机满配 122/0/0（rc=0；无 agent/.venv 的检出
  与 CI 为 114 通过/8 跳过/0 失败，rc=2 —— 跳过不算验证，口径与 README
  一致）；锚点 413 条/0 失配（384 逐字匹配、29 特殊注入器跳过）；
  doc contract 31/31。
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

[Unreleased]: https://github.com/MisonL/market-watch/compare/release-2026-12-08.2...main
[2026-12-08.2]: https://github.com/MisonL/market-watch/releases/tag/release-2026-12-08.2
[2026-12-08]: https://github.com/MisonL/market-watch/releases/tag/release-2026-12-08
[2026-12-07]: https://github.com/MisonL/market-watch/releases/tag/release-2026-12-07
[2026-12-06]: https://github.com/MisonL/market-watch/releases/tag/release-2026-12-06
[2026-12-04]: https://github.com/MisonL/market-watch/releases/tag/release-2026-12-04
[2026-12-01]: https://github.com/MisonL/market-watch/releases/tag/release-2026-12-01
