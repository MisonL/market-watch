# 全项目巡检（2026-12-22）：还剩哪些问题

按「实测证据 → 影响 → 建议」列。分级沿用项目口径（P2 该修、P3 登记即可）。
本轮巡检 + 修复见下；截至 17:45 只剩 `deadline_dates` 一个业务决定待用户给日期。

## P2-1 计划窗口截止日早就过期（需要用户给新日期）

```
[计划窗口]
  ✅ 1 个截止日：2026-11-20
     ⚠️  所有截止日均已过期 —— 计划进入新窗口后需更新（非故障，不置红）
```

- 值在 `conf/sectors.json` 的 `deadline_dates`（容器里 `/app/conf/sectors.json`，
  mtime 2026-12-03，值 `["2026-11-20"]`）—— 已过期 **32 天**。
- 消费方只有面板：`webui.cfg_deadline_dates()` → 「截止提醒」槽位
  （`webui.py:1914` 注明它不是每日槽位，由 `deadline_dates` 驱动）。
  `analyze.py` 里没有 `deadline_dates` 的引用 → **不会漏推，只是那一格常暗**。
- **复核结论（同日）：这不是缺陷，是有意保留的状态**，依据在
  `conf/claude-plan.md` 116-119 行的「窗口状态（2026-12-03 注）」：阶梯窗口
  已于 2026-11-20 结束（当天 13:40 发过截止提醒），**留空反而会让
  `[计划窗口]` 报红**（等于宣告"截止提醒永远静默"），所以故意留着过期日期，
  自检只提示不置红。另外要更正我先前写的一句：`conf/` 是**目录级 rw 挂载**
  （`compose.override.yaml` 的 `- ./conf:/app/conf`），改 `sectors.json`
  **不需要重新构建镜像**。
- 真正待办的是业务侧：开新观察期窗口时把该字段换成新窗口最后一日（这需要用户定日期）。

## P2-2 AI 会话原文没有保留期（本轮已修）

`[实测]` 容器里 `state/claude/projects` 14M、`state/claude-agent/projects` 8.6M；
每个交易日固定 **+1.3~1.4MB**（12-16/17/21/22 的当日会话分别是
1.42M / 1.42M / 1.32M / 1.35M）。CLI 每轮 `--resume` 都在往当天那个 jsonl 里
追加，项目里从来没有清理逻辑，且这些文件跟 state 卷一起，容器重建也不消失。
一年 400~500MB，虽然不至于撑爆盘，但没人知道它在长。

修：`marketlib.prune_ai_sessions(keep_days=7)`，挂在 `collect.main()` 的
`rotate_logs` 之后（collect 今天跑了 183 次，是最稳的定时点）。四条硬约束：
① 只按 mtime 判过期；② **账本 `ai_session*.json` 里在用的 id 永不删**；
③ 只进 `claude*/projects/**`（`backups`/`sessions` 一个都不碰）；
④ 账本读不出 `session_id` 时整轮不删 —— 账本坏掉还照删，症状会是
「下一轮 AI 调用 resume 失败」，而起因（一次磁盘维护）根本看不出来。

守卫 `tests/test_prune_ai_sessions.py`，两处变异分别报
`账本在用的 session_id 被删（resume 会当场失效）` / `账本损坏时行为异常`。

## P3-1 代理层配置指向已下线的上游（**已处理：12-22 起空串停用**）

`MW_PROXY=socks5h://172.17.0.1:11080`，81.4 上 11080 **无监听**
（上游 `mw-socks190.service` → 172.16.81.190 已下线，unit 2026-12-19 停并 disable）。
今天实际开销：3 次「代理连续失败」、4 次「主机判死」、2 个慢轮
（取数 22s / 28s），3 次靠 firecrawl 兜底救回。
实测代价（推翻 12-19 文档里"代价：无"的说法）：今天 3 次「代理连续失败 16 次」、
4 次「主机判死」、3 次靠 firecrawl 兜底救回，两个慢轮的取数分别吃掉 22s / 28s。

**处理**：`/home/qdm/market-watch/.env` 的 `MW_PROXY` 改为**空串**（本程序口径
「环境变量存在即优先，哪怕空串」，空串会盖掉 `conf/config.json` 的 `proxy`）。
15:10 那次重启即生效。`docs/CONFIGURATION.md` 里那段"代价：无"已就地改成实测数据，
并写清恢复步骤（改 unit 目标 IP → enable → 回填 `.env` → `docker compose up -d`）。

## P3-2 agent 的 stderr 有 10 条 unrecognized_model（**查清；决定不改**）

```
[claude-code:unrecognized_model] {"model":"deepseek-v4.1-flash","query_source":"generate_session_title"}
```
~~CLI 生成会话标题时拿主模型名去问网关，网关不认。~~ ← **这句是错的**（见下文
第二轮实测）：告警是 **CLI 自己**在发请求之前打的（它自己的模型目录里没有
`deepseek-v4.1-flash` 这个名字），网关 `/v1/models` 里**有这个模型**。
agent 本身没受影响（`agent/state/last_run_result.json` = rc=0 / push=ok，
12-21 17:01:43）。官方开关查过：只有 `modelOverrides` 能消警，但它会改主链路
的 system 提示（+4.3KB）—— **决定不改**，理由与实测矩阵见第二轮那节。

## P3-3 巨型单文件（结构性技术债）

```
24125 行  src/selfcheck.py
10880  行  src/analyze.py
10299  行  src/marketlib.py
```
配套后果已经在提示：变异锚点里**跨行锚点 202/401 已过半**，
改这几个文件时那批锚点会集体「未匹配」（`test_anchor_integrity.py` 现在 0 失配）。
不建议现在拆（风险 > 收益），但新独立能力优先落到新模块（像 `ai_sdk_run.py` 那样）。

## P3-4 已知盲区（都有记录，不是新发现）

- 3 条 Mac-only 偶发：`test_kline_jump_threshold.py`（真实网络）、
  `test_sigterm_end_record.py`（满载等 30s）、`test_ai_sdk_bridge.py`（清理耗时边距）；
  单跑均绿（`test_ai_sdk_bridge.py` 94 断言 ALL PASS）。
- ~~变异 harness 在 Linux 跳 1 条~~ → **12-22 已修**：注入器原先要求沙箱里
  已有 `runs.jsonl` 与 `logs/watch.log`，缺就跳过（Linux 副本 rsync 排掉了
  `logs/`）。改成缺文件按场景合成后，删掉远端 `logs/watch.log` 单跑实测
  `✅抓住 audit-trail-stops (rc=1, ❌行=2)`，跳过归零。
- 自检 `unverified=1`：`gap_s` 需要一次带跳空的盘内事件才验得到。
- Mac 冷备 7 个 launchd label 全部 disabled（ plist 保留）；
  方案文档 v0.3 里「无任何 label 处于 disabled」的表述已过期。

## 本轮核过、**没有问题**的项

| 检查 | 结论 |
|---|---|
| 密钥入库 | 跟踪文件里没有真 webhook/token（`conf/config.example.json` 是 `REPLACE_WITH_YOUR…` 占位）；`git log --all -S"oapi.dingtalk.com/robot/send?access_token"` 为空 |
| 忽略规则 | `conf/config.json`、`state/`、`logs/`、`agent/state/`、`agent/memory.md`、`.env` 全部不入库 |
| 历史文件增长 | `runlog.py` 按 60%×4MB 截尾（runs.jsonl 3.1M / pushes.jsonl 1.3M，有界） |
| 日志轮转 | `watch.log` 1.5M + `watch.log.1` 2.1M，单代轮转正常；`harden_logs` 名单与实参对得上 |
| 孤儿模块 | `src/*.py` 每个都被 src/tests/agent/tools 引用 |
| TODO 债 | src/agent 里 16 处全是注释里的 `XXX` 占位示例，没有真实 TODO/FIXME |
| 磁盘 | 宿主 / 68%（62G 可用）；容器 /app 同盘 |
| run_all 覆盖 | 测试是 `ls tests/*.py` 自动发现，新增测试不会漏跑（本轮 159 → 160 → 161） |
| 自检告警面 | 最近一次 ⚠️ 只有 4 类：代理不通、截止日过期、窗口上界（本轮行情取数失败的固有提示）、gap_s 未验证 |

## 15:10 上线与一处我自己踩的时序坑

v54（`mw-sdk-20261219.18`）15:10:12 无在途轮次时切换，`healthy`、restarts=0，
启动自检 `RESULT rc=0 fails=0 unverified=1 na=4 at=2026-12-22 15:11:22`；
在生产容器里直接跑降级：

```
IN : > 风险 …半导体、存储芯片与 CPO概念若反弹，宜先减仓、不追高；隔夜金银…贵金属暂以观望为主。
OUT: > 风险 外盘科技硬件偏弱，半导体，存储芯片与 CPO概念；隔夜金银继续下跌。
```
悬空条件与观望都没了 ✓。

**但我改 `.env` 的那次 `MW_PROXY=` 没生效**：`.env` 的 mtime 与容器
created 都在 15:10（我写文件和监视器 `up -d` 撞在同一分钟里），
`docker inspect` 显示容器仍带 `MW_PROXY=socks5h://172.17.0.1:11080`，
自检因此还挂着那条 ⚠️。`docker compose config` 现在渲染出的是 `MW_PROXY: ""`，
所以只差一次重启 —— 记在这里，别以为已经改完了。

## 需要用户拍板的两件事（17:45 更新：只剩 1 件）

1. `deadline_dates` 填什么（或停用「截止提醒」）—— **仍待你给日期**。
   `conf/claude-plan.md` 116-119 写明了：留过期日期是有意为之（留空反而让
   [计划窗口] 报红），开新窗口时替换成新窗口最后一日。
2. ~~`MW_PROXY` 是清掉还是留着等上游恢复~~ → **已处理：空串停用**
   （18:25 的 v57 重启生效，`[网络降级链]` 那条 ⚠️ 随之消失）。

---

## 第二轮（16:00 之后）：换角度查轮次健康与冷备

第一轮查的是代码形状，第二轮改查**运行事实**与**没演练过的假设**。

### 轮次级健康：干净
`[实测]` 生产 `state/history/runs.jsonl`：
- 近 14 天 **error 轮次 = 0**（每天 ok 282~355）；
- 今日 573 条记录，按小时 **36/36/…/36**，16 个小时无空洞；
- `gap_s` 在 analyze 侧 382 条有值（众数 299~300s，正好 5 分钟档），
  collect 侧恒为 None（设计如此：它不写 start）——**这条昨天记的
  "gap_s 未被验证"是误读**：那是 `selfcheck.out` 里 12-20（周日）那一轮的
  历史输出，今天 15:11 那轮 `[执行流水新鲜度]` 已给出实测结论。
  ⚠️ 教训：`selfcheck.out` 是**追加**的，读它必须按最新 `RESULT` 行的行号切段。

### 冷备演练（一次都没做过的事）
`[实测]` 16:05 在 Mac 上手工跑一轮自检（先 `touch state/DRY_RUN` 防推群）：
`RESULT rc=1 fails=16 unverified=2`。16 条 ❌ 里 **12 条是角色必然**
（job 没加载×5、代理隧道、面板没起、槽位漏投、自检漏跑、调研 Agent 陈旧、
预热陈旧、pending 陈旧），**1 条是假告警**，**2 条是真问题**：

1. **假告警（最坏的一种）**：
   `❌ 槽位漏投（滚动 24h 窗）：09:25、10:00、11:30、13:30、14:30、summary、15:00
   —— 读者**没收到这几条**`。事实是读者全收到了（容器推的），本机账本停在 12-14。
   一条断言"读者没看到"的红，会让人去查一个不存在的故障。
2. **真问题 A**：`❌ AI 驱动=sdk 但解释器 /usr/local/opt/python@3.14 无法
   import claude_agent_sdk`。**割接时 SDK 只装进了镜像**，冷备这台机器没有它
   —— 也就是说"Mac 随时能接管"这个假设是**不成立的**，真接管时每一轮 AI
   都会退化。已修：`pip install --user --break-system-packages
   claude-agent-sdk==0.2.165`（与 `Dockerfile.ai` 同钉版）。
3. **真问题 B**：`❌ agent/uv.lock 0o644`（修掉后同段又露出
   `❌ state/claude/plugins/installed_plugins.json 0o644` —— 同一个病：
   判据把"别人落盘的文件"当成我们的 umask 缺陷。两处都按**精确路径/单层子树**
   豁免，并在段尾打 ℹ️ 保持可见，不静默吞） —— 判据把 git 检出工件当成了我们的
   umask 缺陷。git 索引只保存可执行位，`100644` 检出必是 644，所以这条会在
   每次 checkout / 全新 clone 后重新变红。改成**精确路径豁免**（不用 `*.lock`
   通配 —— 我们自己的 `state/*.json.lock`、`mutation.lock` 必须照旧收紧）。

### 修法：给自检一个「部署角色」声明
`state/STANDBY` 存在 = 本机不承担生产。新增 `[部署角色]` 一节说明角色并
**反向核对**：标着冷备、今日却真有成推送记录 → 仍然 ❌（角色声明过期 =
可能两处同时在推）。7 处"因角色必然红"的判据在标记存在时降为 ℹ️ 并计入
**不适用**（按段去重，别让 na 数字虚胖）。

`[实测]` 两轮对照（只差一个 `state/STANDBY`）：
```
无标记  RESULT rc=1 fails=14 unverified=2 na=2
有标记  RESULT rc=1 fails=2  unverified=3 na=9   + 12 条「本机为冷备」ℹ️
剩下的 2 条 ❌：演练时我自己设的 DRY_RUN、以及 claude CLI 的插件注册表权限
```
—— 假告警清零，**真信号一条没丢**（DRY_RUN 与权限这两条不属于角色问题，
所以照旧红）。

安全边界：生产容器里没有 `state/STANDBY`，`_standby_gate()` 恒返回 False ——
它**没有能力**吞掉生产侧告警；这一点由 `tests/test_standby_role.py` ①
钉住，并按协议做了变异验证（把"缺标记→False"改成 True，测试报 4 条失败、
退出码 1；改回即绿）。

### agent stderr 噪声（P3-2）的真相与决定
只读调查（子代理，全程只写自己的 `/tmp/mw-probe/**`）给出两条**对我原判断
的纠正**：

- 告警是 **CLI 侧的名字识别**，不是网关拒绝：`GET $ANTHROPIC_BASE_URL/v1/models`
  返回 200，列表里**就有** `deepseek-v4.1-flash`。我上一轮写的"网关不认这个
  名字"是错的。
- 它是发请求**之前**的目录检查（`[claude-code:unrecognized_model]` 由 CLI
  自己打），所以换网关、改路由都不会让它消失。

官方解法是 settings 里的 `modelOverrides`（本机 `~/.claude/settings.json`
早就在用）。实测矩阵（同版本 2.1.335 + 假网关逐请求落盘）：

| 组 | 告警 | 标题请求 max_tokens | 主链路 |
|---|---|---|---|
| A 现状 | 1 条 | 32000 | system 5513 字符 |
| B 只加 modelOverrides | **0** | 64000 | system **9851** 字符 |
| C 再加 `env.MAX_OUTPUT_TOKENS=32000` | **0** | 32000 | system 9851 |

**决定：不改。** C 能把告警清干净，但 `modelOverrides` 会让 CLI 换一档系统提示
（+约 4.3KB、多一节 `# Communicating with the user`、模型自述从"我是
deepseek-v4.1-flash"变成"我是 Fable 5，exact model ID 是…"、多一行 token 预算）
—— 这是对**推送正文质量**有影响的真实行为变化，而收益只是少 15 行日志噪声。
用 5 行日志换一个不可控的 prompt 变化不值。噪声本身已有归因（`marketlib`
抽取时剥 `[claude-code:` 行、selfcheck 命中该标记提示查 `modelOverrides`），
不影响任何结果。

⚠️ 顺带披露：子代理第一次冒烟时把 `cwd` 设成了用户主目录，CLI 读到本机
`~/.claude/settings.json` 的 `env.ANTHROPIC_BASE_URL`，于是向**真实网关**
发了一轮小 prompt（472 条消息、无写入、少量额度消耗）。发现后已把 `cwd`
固定到临时目录重跑，结论以重跑为准。

---

## 第三轮（12-23 上午）：上线后的实盘复核抓到两个真缺陷

昨天说"明天 09:25/10:00 要核降级文案"，一核就核出两问题：

1. **观望判据假阴性**（`0e9cf8a`）：10:00 推出的
   `…方向未稳前以观望为主。` 没被降级。根因是否定判据在**整个前缀**里 search，
   把「未稳」的「未」当成「未观望」放过。改成紧邻锚定（`$`）。
   教训：昨天我用「贵金属暂以观望为主」这类样本验过就上线，样本里没有一个
   前缀带否定字 —— **判据的假阴性只会出现在你没造样本的形状上**。
2. **AI 归因自相矛盾**（本轮提交）：09:23 一次首字节挂起被写成"模型名被网关拒绝
   → 查模型配置"，而下一行 ERR 又说"与模型配置无关"。根因是把 CLI 每会话必打的
   标题调用自报行当成了拒绝证据（12-22 的取证已经证明它不含主调用信息）。
   修法是**分离噪声与真信号**，不是把判定删掉。

另外两条**不是缺陷**、记录以免明天重复怀疑：
- 09:25 那轮走的是模板兜底（AI 首字节挂起被闸门掐停），推送本身成功、占位内容
  已按规则剔除（`文本中 2 行占位内容已剔除（不仿造行情）`）；同类形态 7 天内
  4 次（12-09/12-17/12-18/12-23），不是这次改动引入的。
- 09:51 事件推送里的「建议观望」**不降级是设计**：早盘事实优先只作用于
  09:25/10:00 两个决策槽（`_ADVICE_SLOTS`），盘中触发提醒允许给操作口径。
