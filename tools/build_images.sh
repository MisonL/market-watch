#!/bin/bash
# market-watch 镜像构建（2026-12-28 入仓）
#
# 用法:  bash tools/build_images.sh <版本> [日志路径]
#        例:  bash tools/build_images.sh 20261219.39 ~/mw-build-1228f.log
#
# ## 为什么把构建顺序放进仓库
#
# 原先顺序只存在于宿主机的 `~/bNN.sh`，每个新版本靠 `sed` 手抄上一份。
# `[实测]` 12-20 定下的镜像清理钩子在 b55~b60 的手抄中被漏掉，4 天积到
# 23 个镜像 / 磁盘 73%（12-24 才接回 b64）。拆成 deps/app/sdk 之后顺序更
# 敏感 —— 少跑 `--target deps` 或漏传 `--build-arg DEPS=`，要么直接失败，
# 要么静默退回"每层重做"的旧链。所以顺序钉在这里，宿主脚本只调这一份。
#
# ## 三层链（缓存治理的核心）
#
#   deps  = Dockerfile 的 deps stage：基础镜像(钉 digest) + apt + 用户 +
#           `pip install -r requirements.txt` + mkdir/chown /app +
#           ENV/EXPOSE/ENTRYPOINT/CMD。tag 按 `requirements.txt + deps 段` 的
#           内容哈希（`mw-deps-<hash>`），**存在即复用**（见下面第 1 步的实测说明）。
#   app   = deps + 源码 COPY（发布镜像 `market-watch:mw-<版本>`，可独立跑）。
#   sdk   = Dockerfile.ai：`FROM ${DEPS}` + node/npm(claude-code)/keenable/pip/uv
#           这些重层，**最后**才 `COPY --from=appimg /app /app` 落源码
#           （`market-watch:mw-sdk-<版本>`，生产实际用的镜像）。
#
# `[实测]` 改之前：sdk 是 `FROM 应用镜像`，于是每次部署都把 642.6MB 的 npm 层、
# 256.3MB 的 pip 层重缓存一遍 —— 45 次构建后 Build Cache 66.39GB（本项目 47GB），
# 磁盘 82%。改之后 src 只失效最后两三层。
set -u
VER=${1:?用法: build_images.sh <版本> [日志]}
LOG=${2:-$HOME/mw-build-${VER}.log}
cd "$(dirname "$0")/.." || exit 1

APP_TAG=market-watch:mw-${VER}
SDK_TAG=market-watch:mw-sdk-${VER}

: > "$LOG"

# 1) 公共依赖层 —— **已存在就复用，绝不每次重建**。
# ⚠️ 这是整个缓存治理的命门。`[实测]` 2026-12-28：即使 deps 的每条层都命中
# 缓存（一个字节都没多装），只要重新 build 一次，产出的**镜像 ID 就变**
# （config 里带 `created` 时间戳），而 BuildKit 认 `FROM <本地镜像>` 是按
# 那个 ID 认亲 —— 于是 AI 段的 apt/node/npm/keenable/pip/uv 又全部重跑。
# 第一版我把父层从「应用镜像」换成「每次重建的 deps」，实测照样 3m12s 全重做。
# 结论：deps 必须**按内容哈希打 tag 并复用**。requirements.txt 或 deps 段
# 一改，哈希变 → 自动重建；没改 → 直接复用现成镜像（ID 不变，AI 层才 CACHED）。
if ! DEPS_HASH=$(sha256sum requirements.txt \
      <(sed -n '/AS deps$/,/^FROM deps AS app$/p' Dockerfile) 2>/dev/null | sha256sum | cut -c1-12) \
   || [ -z "$DEPS_HASH" ]; then
  echo "DEPS-HASH-FAILED" >> "$LOG"; exit 13
fi
DEPS_TAG=market-watch:mw-deps-${DEPS_HASH}
if [ "${FORCE_DEPS:-0}" != "1" ] && docker image inspect "$DEPS_TAG" >/dev/null 2>&1; then
  echo "=== deps 复用 $DEPS_TAG（未重建，保住下游层的缓存）===" >> "$LOG"
else
  if ! docker build --target deps -t "$DEPS_TAG" . >> "$LOG" 2>&1; then
    echo "DEPS-BUILD-FAILED" >> "$LOG"; exit 12
  fi
  echo "=== deps build ok $(date +%T) ===" >> "$LOG"
fi

# 2) 应用镜像（无 AI 层的干净产物，回滚/对照用）
if ! docker build --target app -t "$APP_TAG" . >> "$LOG" 2>&1; then
  echo "BASE-BUILD-FAILED" >> "$LOG"; exit 10
fi
echo "=== app build ok $(date +%T) ===" >> "$LOG"

# 3) AI 层。npm 装 claude-code 的原生二进制（420MB 可选依赖）会被静默跳过，
#    所以保留 10 次重试；Dockerfile.ai 里那三层防护是主防线，这里只是别让
#    一次网络抖动毁掉整次部署。
PROXY_ARGS=(--build-arg HTTP_PROXY=http://10.0.90.200:7890
            --build-arg HTTPS_PROXY=http://10.0.90.200:7890
            --build-arg http_proxy=http://10.0.90.200:7890
            --build-arg https_proxy=http://10.0.90.200:7890
            --build-arg NO_PROXY=localhost,127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16
            --build-arg no_proxy=localhost,127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16)
for i in $(seq 1 10); do
  if docker build -t "$SDK_TAG" -f Dockerfile.ai \
       --build-arg DEPS="$DEPS_TAG" --build-arg BASE="$APP_TAG" \
       "${PROXY_ARGS[@]}" . >> "$LOG" 2>&1; then
    echo "AI-BUILD-OK attempt=$i $(date +%T)" >> "$LOG"
    # 镜像治理 + 构建缓存上限（宿主侧脚本，缺失只警告不失败）
    if [ -x "$HOME/mw-img-clean.sh" ] || [ -f "$HOME/mw-img-clean.sh" ]; then
      bash "$HOME/mw-img-clean.sh" >> "$LOG" 2>&1 || true
    else
      echo "WARN: 未找到 ~/mw-img-clean.sh，本轮没做镜像/缓存清理" >> "$LOG"
    fi
    exit 0
  fi
  sleep 20
done
echo "AI-BUILD-FAILED" >> "$LOG"
exit 11
