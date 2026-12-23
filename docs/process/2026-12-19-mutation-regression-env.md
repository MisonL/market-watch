# 全量变异回归的可复现环境（2026-12-19 夜里跑通）

## 为什么需要这份

项目文档要求"大改跑全量变异（2~6 小时）"。这次真跑时踩了五个坑，逐个
记在这里 —— 下次直接照做，不用重新推一遍。

## 结论先说

**回归要放在远端构建机（`ubuntu-dev-04`）跑，不要放在 Mac 上。**

`[实测]` Mac 是一台**共享机**（当晚 `uptime` 负载 692、`top` 显示 287 个
运行中的进程，另有 codex / Orca 的会话在跑）。把 426 条变异体放那儿跑：
37 分钟才跑完 15 条（≈0.4 条/分 → 全量要 15 小时以上），而且**负载会拖垮
别的会话**。同一台远端机器当时 `load average: 0.59` —— 空着。

## 五个坑（按踩到的顺序）

1. **`ROOT` 是硬编码的 `~/.market-watch`**
   （`src/selfcheck_mutation.py:12`：`ROOT = os.path.expanduser("~/.market-watch")`）。
   远端上仓库副本叫 `/home/qdm/mw-mut/`，于是锁文件路径
   `~/.market-watch/state/cache/mutation.lock` 的父目录不存在 → `os.open`
   抛 `ENOENT` → 脚本报"❌ 已有一个变异测试实例在跑（pid=?）"，
   **完全误导**（实际一个实例都没有）。修法：远端建软链
   `ln -sfn /home/qdm/mw-mut /home/qdm/.market-watch`。

2. **基线脏 → 整轮中止**（脚本报"沙箱基线不干净 —— 本次回归的结论不可信"）。
   基线要求 `rc=0` 且 0 个 ❌，本次在 Mac 上被两项挡住：
   - `[plan.md 新鲜度]`：Mac 仓库里的 `conf/plan.md` 停在 **2026-12-08**
     （落后 8 个交易日；生产那份是 12-18）→ 把生产的同步回仓库即可
     （**顺带修掉一个真问题**：仓库副本过期 = 从仓库新装的部署会带着
     过期市场认知进 AI prompt）。
   - `[预热任务]`：冷备机上一次 warm 是 125.7h 前 → 把生产的
     `state/cache/marketwarm-status.json` 同步回冷备机。

2b. **`[采集新鲜度]` 脏**（2026-12-22 复现）：`state/pending.json` 还是
   12-14 的 → 基线报 `❌ pending.json 是 2026-12-14 的`。和上一条同源：
   变异沙箱**只拷 `state/*.json`**，所以冷备机的陈状态会直接污染基线。
   刷新办法（只读拷贝，不动生产）：
   ```bash
   ssh 172.16.81.4 'docker cp market-watch:/app/state/pending.json /tmp/p.json \
     && rm -rf /tmp/cc && mkdir -p /tmp/cc && docker cp market-watch:/app/state/cache/. /tmp/cc/'
   scp -q -p 172.16.81.4:/tmp/p.json ~/.market-watch/state/pending.json
   rsync -az 172.16.81.4:/tmp/cc/ ~/.market-watch/state/cache/
   ```
   刷新后单跑 `MW_ONLY=perm-checkout-exempt-dropped` 实测
   `✅空操作对照干净 (rc=0, ❌行=0)` + `✅抓住 (rc=1, ❌行=1, 段=[状态文件权限])`。

3. **`[成分股缓存]` 脏**：沙箱要继承"已预热"的成分股缓存 → 从容器
   `docker cp market-watch:/app/state/cache/. <repo>/state/cache/`。

4. **两个 CLI 必须能在宿主机被找到**（自检的 `[网络降级链]` 段会查）：
   - firecrawl：宿主机 npm 的代理配置（`~/.npmrc` 指向
     `http://172.16.84.251:7890`）已经失效（ECONNREFUSED），`npm i -g`
     装不上 → **直接从容器复制**：
     `docker exec market-watch tar -cf - -C /usr/local/lib/node_modules firecrawl-cli`
     解到宿主 nvm 的 `lib/node_modules/`，再把
     `package.json` 的 bin（`dist/launcher.js`）软链到 nvm 的 `bin/firecrawl`。
   - keenable：`marketlib._KEENABLE_CLI` 只认 `/usr/local/bin`、
     `~/.local/bin`、`/opt/homebrew/bin`（**不认 nvm 的 bin**）→ 把容器里
     的 `/usr/local/bin/keenable` 放到宿主的 `~/.local/bin/`。
   - 两者都只查"文件在不在"，`MW_NO_CLOUD=1` 下不会真发请求。

5. **回归会烧云端额度**（本次新发现，已改）：沙箱里的
   `MW_PROBE_NO_CLOUD=1` 只挡 `probe=True` 的调用，而 `[行情取数]` 调的是
   `M.quotes()`（非探针）——东财直连被出口封禁时它每轮都去打
   firecrawl/keenable。426 轮 × 每轮 1~3 次 = 白烧几百次额度，还会撞
   firecrawl 的「11 req/min」限流把基线判脏。已加 `MW_NO_CLOUD=1`
   （见 `marketlib._cloud_disabled()`），回归沙箱已带上。

## 跑法

```sh
# 远端
ln -sfn /home/qdm/mw-mut /home/qdm/.market-watch
cd /home/qdm/mw-mut
MW_SKIP_AI_PROBE=1 MW_FULL=1 MW_JOBS=3 nohup python3 src/selfcheck_mutation.py \
  > /home/qdm/mw-mut/mut.log 2>&1 &
```

## 空操作对照被误判 —— 根因已查明（不必等整轮跑完）

现象：基线干净（rc=0、❌=0），但对照被判 `❌空操作对照被误判 (rc=0, ❌行=0)`
→ 按脚本规则整轮结论作废（退出码 3、不回写基线）。

**根因：`_fail_lines()` 的比对文本没有归一化"临时路径"。**
`[鲁棒性守卫]` 的 HOT_TTL 判据在非 macOS 宿主机上读不到沙箱 plist，抛的
`FileNotFoundError` 把**沙箱目录名原文**带进了未验证行：

```
⚠️  HOT_TTL 判定无法完成（本轮未验证）: FileNotFoundError: [Errno 2]
    No such file or directory: '/tmp/mw_mut_td8s536p/LaunchAgents/com.mison.marketwatch.plist'
```

每次运行的沙箱目录都不同 → 行文本一字不差、只有路径在变 → 差集把它当成
「新增未验证行」→ 对照必判污染。与 2026-10-31 的"墙钟时长漂移"同型，
**在 Linux 宿主机上是 100% 复现**（Mac 上不会，因为 plist 存在、那行走的是
另一条分支）—— 这也是"以前从没在 Linux 上跑过全量"才会遇到的坑。

修法：`_fail_lines()` 的比对文本同时归一化墙钟时长与临时路径
（`/tmp/…`、`/private/var/folders/…` → 占位符）；
`tests/test_mutation_ctrl_diag.py` 用例 6 守住它（只有路径不同 → 仍判
clean；撤掉归一化即变红）。

### 诊断方法（下次直接照做）

不用等整轮跑完。写个 20 行的脚本复用 harness 自己的部件，把"基线 vs 对照"
的差集直接打出来：

```python
import sys, shutil
sys.path.insert(0, "/path/to/repo/src")
import selfcheck_mutation as M
S = M.make_sandbox(); rc, out = M.run(S); shutil.rmtree(S, ignore_errors=True)
b_bad, b_unv = M._fail_lines(out, "❌"), M._fail_lines(out, "未验证")
S2 = M.make_sandbox(); rc2, out2 = M.run(S2); shutil.rmtree(S2, ignore_errors=True)
print("NEW_BAD:", M._fail_lines(out2, "❌") - b_bad)
print("NEW_UNV:", M._fail_lines(out2, "未验证") - b_unv)
```

⚠️ 跑这个时**必须先把全量回归停掉**：`make_sandbox()` 首次会扫
`/tmp/mw_mut_*` 这类目录，并发时可能把对方的沙箱连 plist 一起删掉，
产出的差集是假证据（本次第一次诊断就是这样，看着像"沙箱被删"）。

## Linux 宿主机上有一批变异体**原理上抓不到**

`[定时任务]`/`[调度方式]` 的 launchd 判据需要沙箱里有生产 plist
（`make_sandbox` 从宿主 `~/Library/LaunchAgents/` 拷）。Linux 宿主机上没有
这个目录 → 这些判据在沙箱里根本不运行 → 针对它们的**源码变异体**报漏网
（实测：`harden-log-underlist`、`harden-log-overlist`、`sched-phantom-job`）。
这是平台形态差异，不是检查项盲区 —— 生产（容器）里这几项同样是"不适用"。
**数据注入型**的那几条（`sched-calendar-dead` / `sched-wrong-script` /
`sched-selfcheck-no-runatload`）不受影响：注入器发现没有 plist 就返回 False
→ 记「锚点未匹配，跳过」而不是漏网 ✅（这个设计是对的）。

要覆盖 launchd 形态，得在 **macOS** 上跑（Mac 的 `~/Library/LaunchAgents/`
里 6 个 plist 齐全）。用 `MW_ONLY=a|b|c` 单跑那几条即可，不必重跑全量。

## 附：`tests/test_kline_jump_threshold.py` 在 Mac 上会偶发失败

它用**真实网络**取科创50 的 130 根日K（`alert._kline_closes("1.000688", 130)`），
再断言 2026-11-27 那天 +15.1% 不被判成坏数据。Mac 的出口把腾讯风控了
（2026-12-08 实测：直连一律 WAF 挑战页）→ 降级链走代理（死）→ 云端
（慢/限额）→ 3 次重试后仍取不到 → `FAIL: 科创50 K线仍取不到（返回 None，
已重试 3 次）`。这是**环境**问题不是代码问题（同一文件单跑常绿，全量并行
时偶发）。容器（生产）里腾讯直连正常 → 那边稳定。

结论：跑全量测试时**别把这一条偶发红当成回归**，看它是不是这条；
真要判死，用容器里的产物或先单跑复核。

## 全量回归结果（2026-12-19 23:35 → 2026-12-20 06:5x，Linux 远端）

- **426 条 + 1 条空操作对照：抓住 409 / 漏网 11 / 跳过 6**；空操作对照**干净**
  （`✅空操作对照干净`，判据未被污染）。
- 检查段覆盖：**108 段，命中 104 段，零覆盖 4 段** —— 零覆盖的全是
  launchd/预热/成分股形态段（`[定时任务]`、`[调度方式]`、`[成分股缓存]`、
  `[预热任务]`），Linux 宿主机上不跑（生产容器里同样是 na）。

### 11 条漏网的归因（全部已定位、无真盲区）

| 变异体 | 归因 | 验证 |
|---|---|---|
| harden-log-underlist / harden-log-overlist / sched-phantom-job / rotate-drop-collect-call / sched-selfcheck-rc1-not-alarm / sched-selfcheck-rc2-alarm / sched-agent-rc1-alarm / sched-agent-rc1-misclassified / sched-resident-rc-forgotten / hot-ttl-exceeds-interval（10 条） | Linux 沙箱没有 launchd plist → `[定时任务]`/`[调度方式]`/`[鲁棒性守卫]` 的 launchd 判据不运行 | **macOS 单跑 10/10 全抓住**（`MW_ONLY=...`，2026-12-20 09:0x 实测） |
| delivery-verdict-hardcoded-fail（1 条） | 锚文本「当日 analyze 已」是**日期依赖**的（休市日变「最近交易日 …」）→ 假漏网 | 改锚为「轮**以 error 结束」后单跑 ✅抓住（`7385d23`） |

### 6 条跳过的归因（全部已归因）

- `sched-calendar-dead` / `sched-processtype-background` / `sched-wrong-script` /
  `sched-selfcheck-no-runatload`：数据注入型，沙箱无 plist 时注入器返回 False
  → 记「锚点未匹配，跳过」✅（设计如此，Linux 上本就无法注入）。
- `audit-trail-stops`：Linux 上锚点未匹配跳过；**macOS 单跑 ✅抓住**
  （`rc=1, ❌行=1, 段=[执行流水新鲜度]`，2026-12-20 09:23 实测）—— 不是盲区，
  是 Linux 沙箱里 runs.jsonl 形态不同导致锚点没对上。
- `ts-drop`：**变异体本身有问题** —— 替换串以 `}` 收尾，而 2026-12-17 在其
  后面加了 `**({"_ts_unknown": True} if …)` 一行 → 替换后语法错误 → 注入被
  拒（`[变异体] ts-drop: 变异后 marketlib.py 语法错误（第 5950 行: unexpected
  indent）`）。已改为「改键名、保留逗号」，单跑复核（2026-12-20）。

## 附：`tests/test_sigterm_end_record.py` 也会偶发超时（同属 Mac 负载）

它起 3 个子进程、等 SIGTERM 后 30s 内退出。Mac 满载时（别的会话 + 34 个
登录用户）偶发 `FAIL: ② analyze 收到 SIGTERM 后 30s 没退出`，单跑
`ALL PASS (SIGTERM 收尾 18 个断言)`。与 kline 那条同属"环境偶发"，
别当回归。要分清：看失败清单里是不是这两条。

## 附：`tests/test_ai_sdk_bridge.py` 在满载 Mac 上也会偶发红

它量"桥收到 SIGTERM 后清理耗时"，断言 `< AI_KILL_GRACE - 2`（= 8s）。
满载时桩进程的清理路径被 CPU 饿到 32.9s → `❌ 清理耗时 32.9s 距看门狗 10s
不足 2s 余量`；单跑 `ALL PASS (94 断言)`。同 kline / sigterm 两条，
属环境偶发，不是回归。生产机器负载低，这一条在那里稳定。

## 附：Linux 副本跳过的那 4 条测试，已在**生产容器内**跑通（2026-12-20）

远端副本跑全量时 `test_agent_*` / `test_threshold_fallback_sync` 4 条被
`run_all.sh` 按「解释器缺失」跳过 —— 因为它们要 import `claude_agent_sdk`，
走 `agent/.venv`，而那份副本没拷 venv（Mac 的 venv 是 darwin 二进制，不能挪；
远端 `pip install` 又出不去网）。

但它们**不该算"未验证"**：把测试文件拷进生产容器、用容器自己的 python 跑：

```bash
docker cp tests/test_agent_summary_quality.py market-watch:/app/tests/
docker exec -u root market-watch chmod 0644 /app/tests/test_agent_summary_quality.py
docker exec -w /app market-watch python3 tests/test_agent_summary_quality.py
```

`[实测]` 4 条全过（生产镜像里 `Dockerfile.ai` 装了 SDK）：

| 测试 | 结果 |
| --- | --- |
| `test_agent_summary_quality.py` | ALL PASS |
| `test_agent_memory_seed.py` | ALL PASS（21 断言） |
| `test_threshold_fallback_sync.py` | ALL PASS（26 断言） |
| `test_agent_summary_market_terms.py` | ALL PASS（12 放行 + 13 拦下 + 3 中性化） |

跑完 `rm -rf /app/tests`（容器内是临时的，重建即消失）。

结论：这 4 条是**夹具环境**缺口，不是代码缺口；生产平台上的验证以容器内
跑通为准。下次再看到「4 跳过」，知道去哪里补这一刀。

## 第 6 个坑（2026-12-22）：rsync 多源 + 没核对 → 远端跑的是旧代码

`rsync -az --exclude ... src/ tests/ qdm@host:/home/qdm/mw-mut/` 之后远端套件
报 `AttributeError: module 'selfcheck' has no attribute ...` —— **新测试到了、
新源码没到**（`mw-mut/src/selfcheck.py` 的 md5 与本地不一致）。改成**一次同步
一个源目录**并当场核对 md5 / 关键符号计数：
```bash
rsync -az --exclude '__pycache__' src/   qdm@host:/home/qdm/mw-mut/src/
rsync -az --exclude '*.log'      tests/ qdm@host:/home/qdm/mw-mut/tests/
ssh qdm@host "grep -c '_perm_exempt\|_standby_gate' /home/qdm/mw-mut/src/selfcheck.py; md5sum /home/qdm/mw-mut/src/selfcheck.py"
```
同步后重跑：`通过 159 / 跳过 4 / 失败 0`（本地 163 减 4 条 venv 跳过 = 对等）。

### 坑 2c：刷新沙箱 state 时**只覆盖了已存在的文件**（2026-12-23 踩到）

我写的刷新循环是

```sh
for f in /tmp/psh/cache/*.json; do b=$(basename "$f"); [ -f "$TARGET/$b" ] && cp "$f" "$TARGET/$b"; done
```

`[实测]` 结果远端 `mw-mut/state/cache/` 里**根本没有 `marketwarm-status.json`**
（沙箱那份是旧快照里没有的文件），于是 `[预热任务]` 走的是"状态文件缺失"分支，
基线控制跑不干净、全量回归直接中止（`❌ 沙箱基线不干净 —— 本次回归的结论不可信`）。

正确做法：`docker cp market-watch:/app/state/cache /tmp/x/cache` 取**整棵树**
（含 `members/` 目录）再 `rsync -a` 覆盖，别按"目标存在才拷"筛。

### 坑 2d：基线红不一定是环境脏，可能是**生产真会红**（2026-12-23）

同一次中止里还有一条 `[采集新鲜度] ❌`——那是沙箱 state 陈旧（刷新即好）；
但 `[预热任务] ❌ 未配置代理，但成分股缓存非空/不可判` 换成生产容器读也一样会报，
因为它读的是**真实的部署形态**（12-22 把 `MW_PROXY` 清空了）。
区别方法：把同一条判据在**生产容器里**跑一遍看它怎么说，而不是先怀疑沙箱。
这条最后长成了真缺陷：预热工具在无代理时直接 `return 2`，成分股缓存自 12-22 起零写入。
