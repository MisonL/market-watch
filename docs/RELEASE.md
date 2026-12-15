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

```bash
# 1) 本机：全绿 + 打 tag（同第 1 节）
bash tests/run_all.sh && python3 src/selfcheck.py; echo rc=$?
# 2) 把源码同步到 81.4 的构建目录（不带 .git/state/logs/密钥类 conf）
rsync -az --exclude '.git/' --exclude 'state/' --exclude 'logs/' \
  --exclude '__pycache__/' --exclude 'agent/state/' \
  --exclude 'conf/config.json' --exclude 'conf/plan.md' \
  ~/.market-watch/ 172.16.81.4:/home/qdm/mw-build-<sha>/
# 3) 在 81.4 上分两层构建（Dockerfile.ai 的 pip/npm 需要代理 build-arg）
cd ~/mw-build-<sha>
docker build -t market-watch:mw-<YYYYMMDD>.N .
docker build -t market-watch:mw-sdk-<YYYYMMDD>.N -f Dockerfile.ai \
  --build-arg BASE=market-watch:mw-<YYYYMMDD>.N \
  --build-arg HTTP_PROXY=http://10.0.90.200:7890 \
  --build-arg HTTPS_PROXY=http://10.0.90.200:7890 .
# 4) 换 tag 并重建容器（compose 只认 compose.override.yaml 里的 image 行）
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

## 3. 数据备份

状态与配置是运行数据，不属于 git：

- `state/history/`：推送历史、runs.jsonl（排障与投递统计）
- `state/cache/`：行情缓存、成员缓存、熔断/用量状态
- `conf/config.json`：webhook key 与代理配置（600）
- `conf/sectors.json`、`conf/plan.md`：关注板块与计划

备份到**仓库外**的位置（外置盘、NAS 或独立目录），不要放在 `state/`
里面。容器部署下这些目录都在 81.4 的 `/home/qdm/market-watch/`（bind mount），
**在宿主上直接 rsync 即可**，不用进容器：

```bash
# 在 81.4 上
BACKUP="/home/qdm/backups/market-watch/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BACKUP"
rsync -a --exclude '*.lock' \
  /home/qdm/market-watch/state /home/qdm/market-watch/conf \
  /home/qdm/market-watch/agent-state "$BACKUP"/
chmod -R go-rwx "$BACKUP"

# 冷备（Mac）那份也要同一句，只是路径是 ~/.market-watch/ —— 但**接管前
# 必须先反向同步**：冷备 state 若停更数日，pending/rate/去重记账会回退到
# 那天，接管当轮可能重复推送。配方见 ~/.market-watch-ops/p5-drill.sh。
```

**定时备份（2026-12-15 起已装）**：`tools/market-watch-backup` +
`tools/systemd/market-watch-backup.{service,timer}`，每天 20:30（收盘与 agent
窗口都结束后）拍一份到 `/home/qdm/backups/market-watch/<YYYYmmdd-HHMMSS>/`，
保留 14 份，`last_status.json` 记最近一次的 ok/字节数/路径。

```bash
# 安装（已经装好；换机器或改保留份数时用）
sudo install -m 755 tools/market-watch-backup /usr/local/bin/
sudo install -m 644 tools/systemd/market-watch-backup.service \
                 tools/systemd/market-watch-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now market-watch-backup.timer
systemctl list-timers market-watch-backup.timer
```

两个细节值得记住：

- **必须以 root 跑**：源目录属主是容器用户（uid 10001、700/600），宿主 qdm
  读不了（`p5-drill.sh` 里记着同一件事）。快照拷完再 `chown -R qdm:qdm`，
  于是 qdm 能读能核，可直接当恢复源，权限仍是 600/700。
- **恢复**：`sudo rsync -a --chown=10001:10001 <快照>/state/ /home/qdm/market-watch/state/`
  —— 属主必须对齐容器 UID，否则容器里的 mv 进程写不进去。已用
  `--chown=10001:10001` 拷单文件到 /tmp 演练过。

⚠️ 备份落在**同一台宿主**上：宿主盘坏就一起没了。真正的异地副本（NAS /
另一台机）还没做 —— 见文末"未做"。

恢复前先确认相关 launchd job 不会同时写这些文件（必要时人工暂停 job，
这是需要明确授权的操作）；恢复后跑一次自检并核对最近一条推送。

## 4. 发布失败 / 回滚决策

- **CI 红**：修代码，用新 commit 和新 tag；不要移动已推送 tag。
- **线上行为错但代码可回退**：按第 2 节切回上一个 tag，保留现场日志；
  修复后再发新日期 tag。
- **数据被写坏**：先停写（人工确认），从备份恢复 `state/`，再启动；
  不要用生产数据直接试迁移。
- **GitHub Release 说明有误**：编辑 Release 说明；tag 指向不变。

## 5. 还没做的（2026-12-15 核查）

- **异地备份**：现在的快照落在同一台宿主的 `/home/qdm/backups/`，宿主盘坏
  就一起没了。要真保命得同步到 NAS 或另一台机（`rsync` 一行的事，但目标
  地址没定）。
- **冷备（Mac）state 停更**：冷备机上的 `state/` 停在 2026-12-10。真要接管
  必须先反向同步，否则 `pending`/`rate`/去重记账回退数日，接管当轮可能
  重复推送。配方见 `~/.market-watch-ops/p5-drill.sh`，但**没有常规化**
  （没有"每周同步一次冷备"的定时任务）。
