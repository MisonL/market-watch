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

## 2. 代码回滚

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
