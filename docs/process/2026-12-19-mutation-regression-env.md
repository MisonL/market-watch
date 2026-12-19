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

## 已知未决：空操作对照（null control）会被误判

本次 22:11 起的那轮，基线是干净的，但**空操作对照被判"误判"**
（`❌空操作对照被误判 (rc=0, ❌行=0)`）→ 按脚本规则本轮结论作废
（退出码 3、不回写基线）。

判据是"相对基线新增了 ❌ 行或未验证行"。对照与基线相隔几分钟，且与
3 个变异体**并行**跑（`MW_JOBS=3`），此时依赖时钟/网络的检查项可能翻转
（脚本文档里记过两次同类事故：2026-10-31 的"实测毫秒数漂移"、
2026-11-16 的"并发把时钟相关分支走成另一条"）。等这轮跑完，脚本报错
段落会打印**具体新增了哪几行**（`_ctrl_res["line"]`），据此再决定：
- 若是某个网络/时钟项偶发 → 串行复跑（`MW_JOBS=1`，代价是十几小时）；
- 若是某类文本漂移 → 给 `_fail_lines()` 的归一化补一条规则。

**别在基线不干净时硬跑**：脚本已经明确"基线带 ❌ 时，判据（相对增量）
会把「真漏网」也判成「抓住」，于是「漏网 0」这条结论失去意义"。
