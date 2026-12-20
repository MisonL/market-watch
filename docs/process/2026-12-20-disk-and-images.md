# 宿主机磁盘被构建产物吃满（2026-12-20 实测）

## 现场

`ubuntu-dev-04`（`172.16.81.4`，生产容器所在宿主）：

```
/dev/sda2  197G  180G  8.2G  96%  /
```

`docker system df`：镜像总占用 **117.7 GB**，其中可回收 88.87 GB。
按仓库数：`market-watch:*` 镜像 **72 个** —— 36 个 `mw-*`（各 215 MB）+
36 个 `mw-sdk-*`（各 ~2.04 GB）。另有 42 个 `/home/qdm/mw-build-vN/`
目录合计 7.9 GB。

成因：**每天多次「改一行 → 构建 → 部署」**。每构建一次就多一个
`mw-YYYYMMDD.N` + `mw-sdk-YYYYMMDD.N`，旧的不删。12-20 这一天我做了
7 次构建，粗算 ~15 GB。

## 处置（只动市场监控自己的产物）

保留三类，其余 69 个 `market-watch:*` 镜像全删（0 失败）：

1. 正在跑的那个（`mw-sdk-20261219.14`）；
2. 上一版 `mw-sdk-20261219.13`（回滚用）；
3. 对应的 base 镜像（`mw-20261219.14`，`Dockerfile.ai` 的 `FROM` 用它，
   留着下次只重建 SDK 层）；
4. `*:rollback-*`（任何库的 rollback 快照一律不碰，别的项目也可能用）。

同时删掉除最近 3 个（v48/v49/v50）以外的 `/home/qdm/mw-build-vN/`。

结果：**96% → 63%，可用 8.2 GB → 72 GB**；`market-watch` 镜像 72 → 3。
其它仓库的镜像一个没动（`docker system df` 里剩下的 56.8 GB 主要是
别的项目 —— 这是共享宿主机，不能用 `docker system prune -a`）。

## 防复发

新增 `/home/qdm/mw-img-clean.sh`（幂等，只匹配 `^market-watch:`），
并把它挂到构建脚本模板 `b38.sh` 的成功分支上（未来的 `bNN.sh` 都是
从它 `sed` 出来的，自动继承）：

```
bash "$HOME/mw-img-clean.sh" >> "$LOG" 2>&1 || true
```

判据：跑完保留 5 项（current / 上一版 sdk / base / 两个 rollback），
其余删除；`df -h /` 打进构建日志，便于回溯"这次构建吃掉多少"。

## 教训

- "改一行 → 构建 → 部署"在共享宿主机上**不是零成本**，每次 ~2 GB；
- 判断能不能清，先看 `docker system df` 的 **reclaimable**，再看哪些镜像
  有容器在用（`docker ps -a --format '{{.Image}}'`），别一把
  `prune -a`；
- 回滚能力靠**保留上一版镜像**而不是靠"重建"—— 真出事时重建要几分钟，
  而这几分钟正是故障窗口。
