#!/bin/bash
# 变异基线前置：把生产快照的最小集同步到本机数据目录。
#
# 为什么需要：`src/selfcheck_mutation.py` 的基线闸门要求自检全绿。冷备机
# （或任何不跑生产的机器）的本机 state 会随时间变陈旧——[采集新鲜度] 判
# pending.json 非当日、[预热任务] 判上次预热超 36h，基线带 ❌ 时闸门按设计
# 拒绝出结论。本脚本把让基线变干净的**最小文件集**从生产宿主同步回来，
# 只读生产（docker cp + scp），不碰容器、配置与生产写入。
#
# 最小集（按 2026-12-10 实测的两个 ❌ 判据确定）：
#   state/pending.json                      [采集新鲜度]
#   state/history/{pushes,runs}.jsonl       [投递结果]/[执行流水新鲜度] 的当日口径
#   state/history/beat.json                 [执行流水新鲜度] 心跳（注意是 .json）
#   state/cache/marketwarm-status.json      [预热任务]
# **不整目录 rsync**：state/ 里各文件各有写入方，混入生产原件反而制造分叉；
# 这里只搬自检新鲜度直接判据的文件。以后新加新鲜度判据时，把它读的文件
# 补进下面的文件清单。
#
# 本地现值先备份到 ${TMPDIR:-/tmp}/mw-snap-bak-<ts>/，覆盖后统一 600。
#
# 用法：
#   bash tools/sync_snapshot.sh <ssh-host> [容器名]
#   bash tools/sync_snapshot.sh --help
#
# 参数：
#   <ssh-host>  免密 ssh 可达的生产宿主（必填）
#   [容器名]    生产容器名，默认 market-watch
# 环境变量：
#   MW_DIR      本地数据根，默认 ~/.market-watch
#
# 退出码：0 成功；非 0 说明远端导出或本地覆盖失败，按输出定位。
set -euo pipefail

HOST="${1:-}"
CONTAINER="${2:-market-watch}"
if [ -z "$HOST" ] || [ "$HOST" = "-h" ] || [ "$HOST" = "--help" ]; then
    sed -n '2,30p' "$0"
    exit 0
fi

MW="${MW_DIR:-$HOME/.market-watch}"
TS=$(date +%Y%m%d-%H%M%S)
BAK="${TMPDIR:-/tmp}/mw-snap-bak-$TS"
mkdir -p "$BAK/history" "$BAK/cache"

echo "== 1) 生产容器导出到宿主临时目录 =="
RTMP=$(ssh -o ConnectTimeout=10 "$HOST" 'mktemp -d /tmp/mwsnap.XXXXXX')
# shellcheck disable=SC2086
ssh -o ConnectTimeout=10 "$HOST" "set -e
  mkdir -p $RTMP/history $RTMP/cache
  docker cp $CONTAINER:/app/state/pending.json $RTMP/pending.json
  for f in pushes.jsonl runs.jsonl beat.json; do
    docker cp $CONTAINER:/app/state/history/\$f $RTMP/history/\$f 2>/dev/null || true
  done
  docker cp $CONTAINER:/app/state/cache/marketwarm-status.json $RTMP/cache/marketwarm-status.json 2>/dev/null || true
  ls -l $RTMP $RTMP/history $RTMP/cache"

echo "== 2) scp 回本机临时区 =="
LOC=$(mktemp -d "${TMPDIR:-/tmp}/mwsnap.XXXXXX")
mkdir -p "$LOC/history" "$LOC/cache"
scp -o ConnectTimeout=10 -q "$HOST:$RTMP/pending.json" "$LOC/pending.json"
for f in pushes.jsonl runs.jsonl beat.json; do
    scp -o ConnectTimeout=10 -q "$HOST:$RTMP/history/$f" "$LOC/history/$f" 2>/dev/null || true
done
scp -o ConnectTimeout=10 -q "$HOST:$RTMP/cache/marketwarm-status.json" "$LOC/cache/marketwarm-status.json" 2>/dev/null || true
ssh -o ConnectTimeout=10 "$HOST" "rm -rf $RTMP" || true

echo "== 3) 备份本机现值到 $BAK =="
for f in pending.json cache/marketwarm-status.json; do
    [ -f "$MW/state/$f" ] && cp -p "$MW/state/$f" "$BAK/$f" || true
done
for f in pushes.jsonl runs.jsonl beat.json; do
    [ -f "$MW/state/history/$f" ] && cp -p "$MW/state/history/$f" "$BAK/history/$f" || true
done

echo "== 4) 覆盖本机快照（600）=="
mkdir -p "$MW/state/history" "$MW/state/cache"
cp -p "$LOC/pending.json" "$MW/state/pending.json"
chmod 600 "$MW/state/pending.json"
for f in pushes.jsonl runs.jsonl beat.json; do
    if [ -f "$LOC/history/$f" ]; then
        cp -p "$LOC/history/$f" "$MW/state/history/$f"
        chmod 600 "$MW/state/history/$f"
    fi
done
if [ -f "$LOC/cache/marketwarm-status.json" ]; then
    cp -p "$LOC/cache/marketwarm-status.json" "$MW/state/cache/marketwarm-status.json"
    chmod 600 "$MW/state/cache/marketwarm-status.json"
fi
rm -rf "$LOC"

echo "== 5) 核对（行数 + 最后一行时间戳）=="
for f in pending.json history/pushes.jsonl history/runs.jsonl history/beat.json cache/marketwarm-status.json; do
    printf '%-32s lines=%-6s last=%s\n' "$f" \
        "$(wc -l < "$MW/state/$f" 2>/dev/null | tr -d ' ')" \
        "$(tail -1 "$MW/state/$f" 2>/dev/null | cut -c1-70)"
done
echo "备份在 $BAK"
echo "提示：随后用 'python3 src/selfcheck.py' 确认基线无 ❌，再启动变异回归。"
