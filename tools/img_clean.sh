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

# ---- 构建缓存回收 ----
# `[实测]` 2026-12-28 三条都要记着，否则规则是假的：
#   ① `--filter unused=true` 对本 driver 是空操作（Total: 0B）。
#   ② `--max-used-space 16GB` 也**不兜上限**：缓存 19.27GB 超限时照样 Total: 0B
#      —— 它只在"本来就可回收"的那部分里生效，别把它当硬上限用。
#   ③ 真正可预期的是按闲置时长收：`--filter until=168h` 实测收走 1.057GB。
# 所以：常态只收闲置 > IDLE_H 的（绝不碰刚建好的 deps/node/npm 链，缓存治理的
# 意义就在复用这条链）；只有当缓存涨到硬上限 CEIL_GB 时，才退化成"收掉所有
# 未引用"的紧急制动 —— 代价是下一次构建要重跑 npm（约 4 分钟），
# 比把共享宿主机的盘写满划算。
IDLE_H=${IDLE_H:-336}          # 14 天
CEIL_GB=${CEIL_GB:-30}
docker builder prune --filter "until=${IDLE_H}h" -f >/dev/null 2>&1 || true
_used_gb=$(docker system df --format '{{.Type}}\t{{.Size}}' | awk -F'\t' '/^Build Cache/ {print $2}' \
           | sed -E 's/[^0-9.]//g' | awk '{u=$1; if ($0 ~ /TB/) u=$1*1024; print int(u+0.5)}')
if [ -n "${_used_gb:-}" ] && [ "${_used_gb}" -gt "$CEIL_GB" ]; then
  echo "[clean] Build Cache ${_used_gb}GB > 上限 ${CEIL_GB}GB → 紧急回收全部未引用缓存" \
       "（下一次构建会重跑 node/npm/pip 链，约 4 分钟）"
  docker builder prune -f >/dev/null 2>&1 || true
fi
docker system df | sed -n '1p;5p'
df -h / | tail -1
