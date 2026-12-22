# 全项目巡检（2026-12-22）：还剩哪些问题

按「实测证据 → 影响 → 建议」列。分级沿用项目口径（P2 该修、P3 登记即可）。
本轮只读巡检 + 一项主动修复（AI 会话保留期），其余需要用户拍板的列在最后。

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
- 建议：给新的观察期截止日（改 `conf/sectors.json` 后需要重新构建上线，
  或先 `docker cp` 生效、下次构建再固化）；若这个提醒已经不用了，
  就把 `deadline_dates` 留空并让自检走「无截止日」分支。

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

## P3-1 代理层配置指向已下线的上游（保留还是删，需决策）

`MW_PROXY=socks5h://172.17.0.1:11080`，81.4 上 11080 **无监听**
（上游 `mw-socks190.service` → 172.16.81.190 已下线，unit 2026-12-19 停并 disable）。
今天实际开销：3 次「代理连续失败」、4 次「主机判死」、2 个慢轮
（取数 22s / 28s），3 次靠 firecrawl 兜底救回。
现状是**能用但有白烧**：免费渠道（`data.`/`quote.`）承担主力，push2 族被出口封禁。
选项：(a) 留着（哪天上游恢复就有备用通道）；(b) 清空 `MW_PROXY`，
少一次无用尝试、少一条常驻 ⚠️。我倾向 (b)+文档留一句怎么开回来。

## P3-2 agent 的 stderr 有 10 条 unrecognized_model

```
[claude-code:unrecognized_model] {"model":"deepseek-v4.1-flash","query_source":"generate_session_title"}
```
CLI 生成会话标题时拿主模型名去问网关，网关不认。agent 本身没受影响
（`agent/state/last_run_result.json` = rc=0 / push=ok，12-21 17:01:43）。
代价是每次运行几条无用请求 + stderr 噪声。可查 `CLAUDE_CODE_*` 是否有
关掉标题生成的开关；没有就当噪声登记。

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
- 变异 harness 在 Linux 跳 1 条：`audit-trail-stops`（锚点是 macOS 路径形态，
  macOS 单跑已验）；段覆盖仍 109/109。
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

## 需要用户拍板的两件事

1. `deadline_dates` 填什么（或停用「截止提醒」）。
2. `MW_PROXY` 是清掉还是留着等上游恢复。
