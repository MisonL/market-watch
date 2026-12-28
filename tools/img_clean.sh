#!/bin/bash
# market-watch 镜像与构建缓存治理（2026-12-28 入仓）
#
# 用法:  bash tools/img_clean.sh
#        宿主的 `~/mw-img-clean.sh` 只是调它（薄壳）。
#
# ## 为什么也放进仓库
#
# 与构建顺序同一个教训：这脚本以前只有宿主那一份，靠人记得改。`[实测]`
# 12-20 定的清理规则在 b55~b60 手抄时被整段漏掉，4 天积到 23 个镜像 / 磁盘 73%。
# 现在 deps 镜像**必须存活**（被删掉就会重建 → 镜像 ID 变 → AI 段全部层重跑，
# 缓存治理直接失效），所以这条规则也得有测试盯着，不能只活在宿主上。
#
# ## 保留规则
#
#   - 正在运行的镜像（CUR）
#   - 所有 `:rollback-*`（回滚位，别的一个项目也用它）
#   - 最新 2 个 `mw-sdk-*`
#   - 最新 2 个 `mw-2*`（应用镜像，非 sdk）
#   - **所有 `mw-deps-*`**（依赖层：删了就等于毁掉下游缓存，见上面说明）
# 其余 `market-watch:*` 删除。其它仓库的镜像一律不碰（共享宿主机）。
#
# ## 构建缓存上限
#
# BuildKit 默认 GC 只有「保留 60 天」的时长策略、没有大小上限 ——
# `[实测]` 45 次构建后 66.39GB / 磁盘 82%。这里按 LRU 收到 16GB（留得下
# deps+node+npm+pip+uv 这条完整链，约 3~4GB，余量给共享机器上其它项目）。
set -u

KEEP_GB=${KEEP_GB:-16}

CUR=$(docker inspect market-watch --format '{{.Config.Image}}' 2>/dev/null || true)
KEEP_FILE=$(mktemp)
{
  [ -n "${CUR:-}" ] && echo "$CUR"
  docker images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | grep ':rollback-' || true
  # 依赖层全留：删掉就会重建，重建就换镜像 ID，AI 段缓存随之全废
  docker images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null \
    | grep '^market-watch:mw-deps-' || true
  docker images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null \
    | grep '^market-watch:mw-sdk-' | sort -V | tail -2
  docker images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null \
    | grep -E '^market-watch:mw-20' | grep -v 'mw-sdk-' | sort -V | tail -2
} | sort -u > "$KEEP_FILE"

echo "[clean] 保留："
sed 's/^/  /' "$KEEP_FILE"

if ! grep -q '^market-watch:mw-deps-' "$KEEP_FILE"; then
  echo "[clean] ⚠️ 没有任何 mw-deps-* 镜像：下次构建会重建依赖层，" \
       "AI 段（node/npm/keenable/pip/uv）会全部重跑一遍（约 3 分钟）。"
fi

N=0
for img in $(docker images --format '{{.Repository}}:{{.Tag}}' | grep '^market-watch:'); do
  grep -qxF "$img" "$KEEP_FILE" && continue
  if docker rmi "$img" >/dev/null 2>&1; then N=$((N + 1)); fi
done
echo "[clean] 删除 $N 个陈旧镜像"
rm -f "$KEEP_FILE"

# 构建缓存上限（LRU）。`[实测]` 这版 Docker 29.6 的参数名是 --max-used-space，
# 老写法 --keep-storage 不存在；而 `--filter unused=true` 对本 driver 是空操作
# （实测报 Total: 0B，什么都没收）。
docker builder prune --max-used-space "${KEEP_GB}GB" -f >/dev/null 2>&1 || true
docker system df | sed -n '1p;5p'
df -h / | tail -1
