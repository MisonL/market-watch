# Linux 沙箱里的 launchd 夹具（2026-12-21）

## 问题

容器是现在唯一的生产形态，但**变异回归是在 Linux 宿主上跑的**，而 Linux 没有
`~/Library/LaunchAgents`：

- `make_sandbox()` 原来是「宿主有 plist 就拷进来」，Linux 上拷不到 → 沙箱里
  一个 plist 都没有；
- 于是 `[定时任务]`（job 加载/rc 分类/日志交叉核对）与 `[调度方式]`
  （StartInterval 节拍、RunAtLoad、ProcessType）**整段零覆盖**；
- 后果：10 条 launchd 变异体在 Linux 上**永远漏网**、4 条 plist 数据注入型
  直接「锚点未匹配，跳过」。此前只能去 macOS 单跑补验（Mac 是共享机，代价高）。

## 修法

`make_sandbox()` 在**宿主没有真 plist 时**按与生产同构的内容合成 6 个
（宿主有真 plist 时不合成，以真的为准 —— macOS 上仍走真 plist）：

| label | 脚本 | StartInterval | RunAtLoad | 日志基名 |
| --- | --- | --- | --- | --- |
| marketwatch | `src/analyze.py` | `analyze.SCHED_INTERVAL`(300) | false | stdout.log / stderr.log |
| marketcollect | `src/collect.py` | `collect.SCHED_INTERVAL`(300) | false | collect.out / collect.err |
| marketwebui | `src/webui.py` | 无（常驻） | true | webui.out / webui.err |
| marketselfcheck | `src/selfcheck.py` | 86400 | **true** | selfcheck.out / selfcheck.err |
| marketagent | `agent/run.py` | 3600 | false | agent.out / agent.err |
| marketproxy | `/usr/bin/ssh -N` | 无 | true | — |

三条容易踩的点（都实测过）：

1. **脚本路径要指进沙箱**：`ProgramArguments[1]` 必须是 `<S>/src/xxx.py`；
   `[调度方式]` 校验它存在、且基名与期望一致。
2. **日志基名必须与各脚本的 `harden_logs(...)` 实参一致、目录必须是 `S/logs`**
   —— `[定时任务]` 3c 会拿 plist 的 StandardOut/ErrorPath 去和脚本里的
   `harden_logs`/`rotate_logs` 实参做交叉核对。
3. **代理隧道那条 plist 不能漏**：沙箱 `conf/config.json` 里带
   `socks5h://…`（provenance），`[定时任务]` 的 `_proxy_job_verdict` 于是
   要求它「已加载」；缺了就报「代理隧道未加载」，基线当场脏。

另外修掉一个**既有**缺陷：拷来的 plist 若是别处的绝对路径（例如把 macOS 的
plist 放到 Linux 副本上），原先的重写只取 basename → `<S>/analyze.py`，
把 `src/` 丢了 → `[调度方式]` 报「脚本不存在」。现在按 `/src/`、`/agent/`、
`/tools/` 子目录重建。

## 结果（Linux 单跑，空操作对照干净）

- **10 条 launchd 变异体 10/10 全抓住**（段 `[定时任务]` / `[调度方式]` /
  `[鲁棒性守卫]`）；
- **4 条 plist 注入型 4/4 全抓住**（此前是「锚点未匹配，跳过」）；
- 段覆盖 **107/109 → 109/109**，这两个段不再零覆盖；
- 只剩 `audit-trail-stops` 一条在 Linux 上因锚点对不上而跳过（macOS 单跑已验）。

## 前提：副本的 state 要新鲜

沙箱从副本的 `state/` 拷快照。**交易日**跑回归时，若副本的 `pending.json`/
`marketwarm-status.json` 停在几天前，基线会报「采集器可能没跑」「上次预热 42h
前」→ 整轮被基线闸门拦住（2026-12-21 首次实测就撞上）。
跑之前先同步一份最新状态（只读从生产容器拷，不写生产）：

```bash
docker cp market-watch:/app/state/pending.json      /home/qdm/mw-mut/state/pending.json
docker cp market-watch:/app/state/cache/.           /home/qdm/mw-mut/state/cache/
docker cp market-watch:/app/state/history/.         /home/qdm/mw-mut/state/history/
```

## 全量回归结果（2026-12-21 19:00，Linux，MW_FULL=1，MW_JOBS=3）

```
抓住 429 / 漏网 0 / 跳过 1
空操作对照干净
检查段覆盖：109 段，被变异体命中 109 段，零覆盖 0 段
```

- 唯一跳过的是 `audit-trail-stops`（Linux 上锚点对不上，macOS 单跑已验）。
- 对照上一轮（12-20，同样 Linux 全量）：**411 抓住 / 10 漏网 / 5 跳过** ——
  本轮把 10 条 launchd 漏网与 4 条 plist 注入型跳过全部收口，并且新增 2 条
  数据注入型变异体（`members-cache-wiped` / `warm-status-rc1-alarm`）。
- 段覆盖从 105/109（两次补丁后 107/109）到 **109/109**。
