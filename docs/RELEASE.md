# 发布、回滚与备份

本文件是 market-watch 的发版 runbook。发布前先看 `AGENTS.md` 与
`CONTRIBUTING.md` 的门槛；已发布的 tag 不移动。

## 1. 发布

1. `git status` 干净；没有密钥、生成物、无关改动。
2. `bash tests/run_all.sh` 全绿。
3. `python3 src/selfcheck.py` rc=0。
4. `python3 tests/test_anchor_integrity.py` 0 失配。
5. 大改跑全量变异；没跑要在发布说明里写明范围。
6. 在目标 commit 上跑 CI（push 或 `workflow_dispatch`）并等绿。
7. 打 annotated tag、push tag、发 GitHub Release。

> **TUN / fake-IP 宿主**：本机代理以 TUN 模式接管流量时，`github.com:22`
> 会被解析到 fake-IP 并拒绝连接（`Connection closed by 198.18.x.x`），
> `git fetch/pull` 会失败而 push/`gh`（HTTPS）正常。本仓库的 origin 已把
> **fetch 与 push 统一走 443**（`ssh://git@ssh.github.com:443/...`）；
> 其他机器遇到同现象时：
>
> ```bash
> git remote set-url origin ssh://git@ssh.github.com:443/<owner>/<repo>.git
> ```
>
> 已验证 `ssh -T -p 443 git@ssh.github.com` 可正常认证（退出码与 GitHub
> 提示无关，看回显 `Hi <user>!`）。

## 1b. 生产部署形态：容器（2026-12-14 起）

生产在 `ubuntu-dev-04`（172.16.81.4）的容器里，Mac 是冷备。代码**烤进镜像**，
`state/` `conf/` `logs/` `agent-state/` 是 bind mount —— 所以**改代码必须
重建镜像 + 换 tag**，光 `git pull` 不会生效（这一条是迁移后最容易踩的）。

> ⚠️ **两份 compose 的分工**（2026-12-17 评审 P1）：
> - `docker-compose.yml`（**在仓库**）= 通用可复现那份：named volume、
>   `build: .` 只出**基础层**、不含 secrets。
> - `compose.override.yaml`（**宿主私有，不入库、已在 .gitignore**）= 生产那份：
>   `image:` 指 AI 层、state/logs 换 bind mount、secrets 只读挂载。
>   模板见 `compose.override.example.yaml`。
>
> 所以"照仓库 compose 直接 up"得到的是**没有 AI 层/没有兜底 CLI** 的容器；
> 生产必须带 override。下面每一步里的 `compose.override.yaml` 都是**宿主上那份**。

```bash
# 0) 多环境验证（推荐）：本地 + 远端 Linux 副本 + 生产容器内的 agent 测试
#    为什么是"三处"：本地 state/history 是旧的（扫历史用例只覆盖旧数据）；
#    远端副本缺 agent/.venv（4 条会被判"解释器缺失"跳过）；那 4 条只能在
#    生产容器里跑（镜像装了 SDK）。三条都绿才算真绿。
#    `[实测]` 2026-12-21：本地 159/0、远端 155/0（4 跳过）、容器 4/4。
#    ⚠️ 2026-12-27：本机 `agent/.venv` 会因 **Homebrew 升 openssl 大版本**而断链。
#    `[实测]` 12-23 23:36 brew 把 openssl@3 换成 openssl@4，而 venv 里
#    `cryptography/hazmat/bindings/_rust.abi3.so` 的 LC_LOAD_DYLIB 仍写死
#    `/usr/local/opt/openssl@3/lib/libssl.3.dylib` → `import claude_agent_sdk`
#    dlopen 失败，表现为套件里 5 条 agent 用例突然变红/变跳过（**与代码无关**）。
#    修法二选一：`brew install openssl@3`（没有瓶子，是源码构建，约 10 分钟；装完
#    它仍是 **unlinked** 状态、`/usr/local/opt/openssl@3` 不一定在，要
#    `ln -sfn ../Cellar/openssl@3/<版本> /usr/local/opt/openssl@3` 补上 —— **brew
#    完成后才会清除中间产物，链接要在它跑完之后建**，否则会被再删一次），
#    或 `uv pip install --python agent/.venv/bin/python --reinstall --no-binary :all:
#    cryptography==<锁版本>`（rust 构建 >15 分钟，本机实测 900s 没编完）让它链到 openssl@4。
#    判据：`agent/.venv/bin/python3 -c "import claude_agent_sdk"` 静默返回。
#    第 ④ 步顺手做「生产 src vs HEAD」对账 —— 忘了部署/部署的不是 HEAD 会露出来。
bash tools/verify_multi_env.sh          # 约 12 分钟；SKIP_LOCAL=1 可只跑后两段

# 1) 本机：全绿 + 打 tag（同第 1 节）
bash tests/run_all.sh && python3 src/selfcheck.py; echo rc=$?
# 2) 把源码同步到 81.4 的构建目录（不带 .git/state/logs/密钥类 conf）
#    ⚠️ 2026-12-24：`agent/.venv/` 与 `agent/memory.md` 必须排掉。漏掉它们
#    时构建目录从 6.4MB 涨到 265MB（实测 mw-build-v60），而 `Dockerfile.ai`
#    只 COPY agent/src、agent/run.py、agent/uv.lock、pyproject.toml ——
#    传过去的 156MB 虚拟环境和写过的 memory.md 一个都用不上，纯属白送。
rsync -az --exclude '.git/' --exclude 'state/' --exclude 'logs/' \
  --exclude '__pycache__/' --exclude 'agent/state/' \
  --exclude 'agent/.venv/' --exclude 'agent/memory.md' \
  --exclude 'conf/config.json' --exclude 'conf/plan.md' \
  ~/.market-watch/ 172.16.81.4:/home/qdm/mw-build-<sha>/
# 3) 在 81.4 上构建 —— 顺序已经入仓，别再手抄 bNN.sh
cd ~/mw-build-<sha>
bash tools/build_images.sh <YYYYMMDD>.N ~/mw-build-<批次>.log   # 成功会打 AI-BUILD-OK
#    它按 deps → app → sdk 三条命令走（Dockerfile.ai 的 pip/npm 需要代理 build-arg）：
#      docker build --target deps -t market-watch:mw-<V>-deps .
#      docker build --target app  -t market-watch:mw-<V>      .
#      docker build -f Dockerfile.ai --build-arg DEPS=... --build-arg BASE=... \
#          -t market-watch:mw-sdk-<V> .
#    ⚠️ 2026-12-28（构建缓存治理）：以前 `Dockerfile.ai` 是 `FROM 应用镜像`，于是
#    **每次改了 src** 都把 node/npm(claude-code 642.6MB)/keenable/pip/uv 全链路
#    重跑重缓存一遍 —— 45 次构建后 `docker system df` 报 Build Cache 66.39GB
#    （本项目 47GB）、磁盘 82%。现在 AI 层的父镜像是**只随 requirements.txt 变**的
#    deps，源码在末尾用 `COPY --from=appimg /app /app` 落地，改代码只失效最后两三层。
#    顺序是判据：`tests/test_dockerfile_cache_stability.py`（74 断言，23 组变异全红）。
#    ⚠️ 命门：**deps 不能每次重建**。`[实测]` deps 即使每条层都命中缓存，重新
#    build 一次产出的镜像 ID 也会变（config 带 `created` 时间戳），而 BuildKit 认
#    `FROM <本地镜像>` 就按这个 ID → AI 段 apt/node/npm/keenable/pip/uv 全跑
#    （第一版实测 3m12s 白建）。所以 deps 按 `sha256(requirements.txt + deps 段)`
#    打 tag、**存在即复用**（`FORCE_DEPS=1` 强制重建），清理脚本必须留全部
#    `mw-deps-*`。`[实测]` 对照：同父层连建两次 sdk → 11 层 CACHED、0 层重跑。
#    宿主侧 `~/mw-img-clean.sh` 已改成薄壳，真身在 `tools/img_clean.sh`：保留
#    CUR / rollback-* / 最新 2 个 mw-sdk-* / 最新 2 个 mw-2* / **全部 mw-deps-***，
#    并把 Build Cache 按**闲置时长**回收（`--filter until=336h`；实测 `--max-used-space`
#    不兜上限、`--filter unused=true` 是空操作），只在涨过 CEIL_GB=30 时才收全部未引用。
# 4) 换 tag 并重建容器（compose 只认 compose.override.yaml 里的 image 行）
#    ⚠️ 2026-12-22：这一段已经有脚本版 —— `tools/safe_redeploy.sh`（拷到宿主
#    `/home/qdm/safe_redeploy.sh` 后用）。它把下面 4)~5) 全包住，并且强制执行
#    三条我靠脑子记容易漏的边界：**无在途 analyze/collect 才动手**、
#    **16:05-17:55 代理窗口拒绝重启**（FORCE_WINDOW=1 才越过）、
#    **等不到 healthy 自动回滚成原 tag 并再起一次**。
#      bash /home/qdm/safe_redeploy.sh market-watch:mw-sdk-<新>      # 换镜像
#      bash /home/qdm/safe_redeploy.sh --recreate                    # 只重启（改完 .env 用）
#      bash /home/qdm/safe_redeploy.sh --dry-run market-watch:mw-sdk-<新>
#    手工步骤仍然照下面走，脚本出问题时对照用。
cd ~/market-watch
cp compose.override.yaml compose.override.yaml.bak-$(date +%Y%m%d-%H%M)
sed -i 's|image: market-watch:mw-sdk-<旧>|image: market-watch:mw-sdk-<新>|' \
  compose.override.yaml
docker compose up -d
# 5) 验证（三条缺一不可）
docker inspect market-watch --format '{{.State.Health.Status}}'
# 面板**要带令牌**（容器绑 0.0.0.0，故必须设 MW_PANEL_TOKEN；见下）
TOK=$(grep '^MW_PANEL_TOKEN=' /home/qdm/market-watch/.env | cut -d= -f2)
curl -s -m 4 -o /dev/null -w '%{http_code}\n' \
  -H "X-Panel-Token: $TOK" http://127.0.0.1:8787/
# 没带令牌必须是 401（不是 200）—— 这条是"鉴权真的生效了"的判据
curl -s -m 4 -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8787/
docker exec market-watch grep '^RESULT ' /app/logs/selfcheck.out | tail -1
```

`RESULT` 行的 `rc` 取值（**别只读退出码**，取最后一条 `^RESULT ` 才是本轮）：

| rc | 含义 | 该怎么处理 |
|----|------|-----------|
| 0 | 本轮跑完，无 ❌ | 正常 |
| 1 | 本轮跑完，**有异常** | 按 ❌ 行排查 |
| 2 | 自检**自己崩了**（本轮结论无效） | 看 stderr，本轮没有可信结论 |
| 3 | **让位**：已有另一个自检在跑，本轮没跑 | 不是故障；**上一轮的 `RESULT` 才是当前状态** |

rc=3 与 rc=1 分开是 2026-12-19 复审的要求：让位复用 rc=1 会把"没跑"
读成"自检失败"，而这两种情况的处置方向相反。

**面板令牌**：容器里 `MW_HOST=0.0.0.0`，而新判据要求"非回环绑定必须给
token"，所以 `.env` 里必须有 `MW_PANEL_TOKEN`（`compose.override.yaml` 用
`${MW_PANEL_TOKEN:?…}` 映射，缺了直接启动失败 —— fail-closed）。浏览器侧
只需**第一次**用 `http://127.0.0.1:8787/?t=<token>` 打开：服务端会下发
`mw_panel_tok` cookie 并 302 到不含 token 的地址，之后正常访问即可。
令牌只存在宿主 `.env`（600）里，不进镜像层；换令牌 = 改 `.env` 后
`docker compose up -d`（cookie 会失效，重新用 `?t=` 打开一次）。

⚠️ 两个必踩的坑（2026-12-15 实测，合计让面板挂了 4 分钟）：

- **健康检查探针也要带令牌**，否则 `curl -f` 拿 401 → 容器恒 unhealthy
  （面板本身 401/200/302 全对，只有 healthcheck 在报失败，很容易看错方向）；
- **健康检查只许有一份定义**：`Dockerfile` 的 `HEALTHCHECK` 与
  `docker-compose.yml` 的 `healthcheck` 会互相覆盖 —— 这次是镜像改了、
  运行中的容器仍按 compose 的旧定义跑。现在 `Dockerfile` 不再自带。

**切换时机**：避开推送槽位（09:25 / 10:00 / 11:30 / 13:30 / 14:30 / 15:00）、
正在跑的那一轮，**以及调研 Agent 的窗口（16:05~17:55）**。

`[实测]` 2026-12-15 16:13：在 agent 窗口里重建容器，SIGTERM 掐掉了正在跑的
调研轮，`last_run_result` 记成 `rc=1 push=sigterm`，自检随即报
「调研 Agent 当日调研失败（rc=1）」—— 这是**真实告警，不是假红**（机制正常），
但要等下一小时的重试轮跑成才恢复。agent 会自己回滚当日标记，所以只损失
一个窗口，不会漏掉整天。

最稳的窗口：某条推送落地之后 → 下一个槽位之前（例如 10:05~11:25、
13:40~14:25），或收盘后（15:10 之后，避开 16:05 起的 agent 窗口用 15:10~16:00）。
容器重启会掐断在跑的一轮：`collect`/`analyze` 下一轮自动续，agent 回滚标记后
下一小时重试。

**回滚**：把 `compose.override.yaml` 换回上一行 `image:`（备份文件就在旁边），
`docker compose up -d`。旧镜像都留着，秒级可回；**不要**去 Mac 上改工作树
+ kickstart launchd —— 那套 label 在生产里是 disabled 的。

## 2. 代码回滚（**宿主部署口径**：Mac / 冷备机的 launchd 主站）

> 容器部署的回滚见上面 1b 末尾三行（换 compose 的 `image:` 再 `up -d`）。
> 下面这套针对 launchd 主站：工作树直接跑代码，`analyze`/`collect` 下一轮
> 自动用新代码，常驻的 `webui` 要 kickstart。**在容器是生产时不要走这套**
> —— 那边 7 个 label 是 disabled 的，kickstart 不起任何作用。

launchd 每次启动新进程，`analyze`/`collect` 下一轮会自动使用工作树里的
旧代码；常驻的 `webui` 需要重启后才会加载旧代码。`agent` 在下一小时唤醒
时生效。

```bash
cd ~/.market-watch

# 1) 现场必须干净，避免把未提交改动带进回滚
git status --short

# 2) 找到上一个发布 tag
git tag --sort=-creatordate | head -5

# 3) 切到上一个 tag（不要用 force-push 改历史）
git checkout <previous-release-tag>

# 4) 只有常驻进程需要重启；analyze/collect 下一轮自动生效
launchctl kickstart -k gui/$(id -u)/com.mison.marketwebui

# 5) 回滚后自检
python3 src/selfcheck.py
```

不要用 `git reset --hard` 回滚生产工作树；不要移动已发布的 tag。回滚若
需要长期保留，重新提交一个修复 commit，并在下个日期 tag 发布。

### 冷备机现状（2026-12-22 演练后更新）

Mac 上的 7 个 `com.mison.market*` label **全部 disabled**（plist 文件保留，
作为回退入口），`state/` 停更在 **2026-12-14**。也就是说：

- 它不是"随时可接管"的备用机，而是一份**过期快照**：`pushes.jsonl`、
  `pending.json`、去重记账、`rate.json` 都停在 12-14
- 真要拿它顶上去，必须**先反向同步**容器里的 `state/ conf/ agent-state/`
  （否则 pending/rate/去重会回退到 12-14，接管当轮可能重复推送）
- 本仓库**不做定时备份**（2026-12-15 经确认撤销），所以没有自动的
  "冷备自动追平"这回事 —— 要顶就是手工同步一次

**12-22 第一次真跑演练**（`touch state/DRY_RUN` 之后手工跑一轮自检）暴露了
一个当时没被注意到的硬前提：割接时 `claude_agent_sdk` **只装进了镜像**，
Mac 的解释器里没有它 —— 直接接管的话每个 AI 时段都会退化。已按
`Dockerfile.ai` 同版本补装（`0.2.165`）：

```bash
/usr/local/bin/python3 -m pip install --user --break-system-packages claude-agent-sdk==0.2.165
/usr/local/bin/python3 -c "import claude_agent_sdk; print('ok')"   # 必须 import 得动
```

接管清单（顺序不能换，第 1 步不做会**两处同时推**）：

1. **先停生产**：`ssh 172.16.81.4 'cd ~/market-watch && docker compose stop'`
2. 反向同步数据：`docker compose cp` 出容器的 `state/ conf/ agent-state/`，
   覆盖 Mac 仓库里的同名目录（去重记账在 `state/history/`，缺了会重复播报）
3. **删掉 `state/STANDBY`** —— 它是"本机不承担生产"的声明；留着的话自检会把
   7 项投递/调度判据记成"不适用"，接管后真故障也看不见（见 CONFIGURATION.md）
4. 删 `state/DRY_RUN`（若演练时建过），否则推送全被静默吞掉
5. 加载 job：`launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.mison.market*.plist`
6. 立刻手工跑一轮 `python3 src/selfcheck.py`：`fails=0` 才算接管完成

把它当应急手段可以，别当它一直活着 —— 上面的 SDK 就是"以为活着"的代价。

## 3. 数据备份

状态与配置是运行数据，不属于 git：

- `state/history/`：推送历史、runs.jsonl（排障与投递统计）
- `state/cache/`：行情缓存、成员缓存、熔断/用量状态
- `conf/config.json`：webhook key 与代理配置（600）
- `conf/sectors.json`、`conf/plan.md`：关注板块与计划

备份到**仓库外**的位置（外置盘、NAS 或独立目录），不要放在 `state/`
里面：

```bash
BACKUP="$HOME/Backups/market-watch/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BACKUP"
rsync -a --exclude '*.lock' \
  ~/.market-watch/state ~/.market-watch/conf "$BACKUP"/
chmod -R go-rwx "$BACKUP"
```

恢复前先确认相关 launchd job 不会同时写这些文件（必要时人工暂停 job，
这是需要明确授权的操作）；恢复后跑一次自检并核对最近一条推送。

## 4. 发布失败 / 回滚决策

- **CI 红**：修代码，用新 commit 和新 tag；不要移动已推送 tag。
- **线上行为错但代码可回退**：按第 2 节切回上一个 tag，保留现场日志；
  修复后再发新日期 tag。
- **数据被写坏**：先停写（人工确认），从备份恢复 `state/`，再启动；
  不要用生产数据直接试迁移。
- **GitHub Release 说明有误**：编辑 Release 说明；tag 指向不变。
