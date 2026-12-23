#!/bin/bash
# 安全重启/换镜像（在生产宿主上跑）。
#
# 为什么要脚本化（2026-12-22）：部署这件事我这一天手写了两次监视器
# （`deploy54.sh`、`apply_proxy_off.sh`），每次都得自己记得「避开在途轮次、
# 避开 16:05-17:55 代理窗口、改完要等 healthy、自检要读 RESULT、失败要回滚」。
# 这类"人肉 checklist"正是最容易漏的一步 —— 漏了就变成盘中把容器重启掉一轮推送。
#
# 用法（在 81.4 上）：
#   bash /home/qdm/safe_redeploy.sh market-watch:mw-sdk-20261219.18            # 换镜像
#   bash /home/qdm/safe_redeploy.sh --recreate                                 # 不换镜像，只重启（改 .env 后用）
#   bash /home/qdm/safe_redeploy.sh --dry-run market-watch:mw-sdk-20261219.19  # 只看会做什么
#   NOT_BEFORE=1510 bash /home/qdm/safe_redeploy.sh ...                        # 等到某时刻之后再动
#
# 安全边界：
#   · 只在**无在途 analyze/collect** 时动手（每 60s 复查，超过 IDLE_DEADLINE 放弃）；
#   · 16:05-17:55（代理 agent 窗口）内**拒绝动手**，除非 FORCE_WINDOW=1；
#   · compose 校验不过 → 立刻还原备份文件，不留下坏配置；
#   · 重启后等不到 healthy → 自动回滚到原镜像并再起一次，报 FAIL；
#   · 只碰 compose.override.yaml 的 image 行与容器本身，不动 state/logs/conf 数据。
set -u

PROJ="${MW_PROJ:-/home/qdm/market-watch}"
CONT="${MW_CONTAINER:-market-watch}"
OVERRIDE="$PROJ/compose.override.yaml"
IDLE_DEADLINE="${IDLE_DEADLINE:-2330}"      # 最晚等多久（HHMM）
NOT_BEFORE="${NOT_BEFORE:-0}"               # 早于这个时刻（HHMM）先睡到
HEALTH_TRIES="${HEALTH_TRIES:-40}"         # 15s × 40 = 10 分钟
DRY=0
RECREATE=0
NEW=""

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --recreate) RECREATE=1 ;;
    market-watch:*) NEW="$1" ;;
    *) echo "未知参数：$1"; exit 2 ;;
  esac
  shift
done

say() { printf '%s %s\n' "$(date '+%T')" "$*"; }
fail() { say "FAIL: $*"; exit 1; }
_hhmm() { printf '%02d:%02d' $(( $1 / 100 )) $(( $1 % 100 )); }   # ⚠️ 必须先定义再被 fail 的消息用到

[ -f "$OVERRIDE" ] || fail "找不到 $OVERRIDE（在错误的机器上跑？）"
CUR=$(docker inspect "$CONT" --format '{{.Config.Image}}' 2>/dev/null) \
  || fail "容器 $CONT 不存在"
say "当前镜像 $CUR"

if [ -n "$NEW" ]; then
  docker image inspect "$NEW" >/dev/null 2>&1 || fail "本机没有镜像 $NEW（先构建）"
  [ "$NEW" = "$CUR" ] && say "目标与当前一致，等价于 --recreate"
fi

# 16:05-17:55 是代理 agent 的窗口，重启会打断它
_num_in_window() { [ "$1" -ge 1605 ] && [ "$1" -lt 1755 ]; }
_in_agent_window() {
  _now=$(date +%H%M)
  if [ "${FORCE_WINDOW:-0}" != "1" ] && _num_in_window "$_now"; then
    return 0
  fi
  return 1
}
# ⚠️ 「现在就动手」和「等到点再动手」是两件事（17:24 实测被自己拦住）：
# 设了 NOT_BEFORE 且那个时刻**不在**窗口里时，不该拿"现在正处于窗口"拒绝
# 挂监视器 —— 否则傍晚根本没法把下一轮上线排到夜里。窗口保护改由
# **睡完之后那一次**负责（下面等待结束后仍会查，且 NOT_BEFORE 自己落在
# 窗口里时当场拒绝，不睡进去）。
if [ "$NOT_BEFORE" = "0" ]; then
  _in_agent_window && fail "现在 $(_hhmm "$(date +%H%M)") 落在 16:05-17:55 代理窗口内，拒绝重启（FORCE_WINDOW=1 可越过）"
elif _num_in_window "$NOT_BEFORE"; then
  fail "NOT_BEFORE=$NOT_BEFORE 本身落在 16:05-17:55 代理窗口内，换个时刻（FORCE_WINDOW=1 可越过）"
fi

if [ "$DRY" = "1" ]; then
  # ⚠️⚠️ 2026-12-23：这段必须排在**睡到 NOT_BEFORE 之前**。11:06 实测踩过：
  # `--dry-run` 配 `NOT_BEFORE=1825` 时先睡进等待循环，本地 timeout 120s 掐断
  # ssh 之后远端那个 dry-run **还活着**（一直睡到 18:25，得手动 kill）。
  # dry-run 的语义是"只看不做、立刻回话"——睡两小时既不是看也不是做。
  say "dry-run：将把 $OVERRIDE 的 image 从 $CUR 换成 ${NEW:-$CUR}"
  say "dry-run：随后 up -d${RECREATE:+ --force-recreate}，等 healthy（≤$((HEALTH_TRIES * 15))s），失败自动回滚 $CUR"
  [ "$NOT_BEFORE" != "0" ] && say "dry-run：会先睡到 $(_hhmm "$NOT_BEFORE") 再查在途（IDLE_DEADLINE=$(_hhmm "$IDLE_DEADLINE")）"
  say "dry-run：窗口校验已过（16:05-17:55 不动手）"
  exit 0
fi

if [ "$NOT_BEFORE" != "0" ]; then
  while [ "$(date +%H%M)" -lt "$NOT_BEFORE" ]; do sleep 30; done
  # ⚠️ 睡完必须**再查一次**窗口：`NOT_BEFORE=1630` 这种写法会让"等到点再动手"
  # 直接落进代理窗口里重启，等于把这道保护睡过去了。
  _in_agent_window && fail "等待后落在 16:05-17:55 代理窗口内（NOT_BEFORE=$NOT_BEFORE），不动手"
fi

# 等在途轮次结束
_idle=0
while [ "$(date +%H%M)" -lt "$IDLE_DEADLINE" ]; do
  n=$(docker exec "$CONT" sh -c 'for p in /proc/[0-9]*/cmdline; do tr "\0" " " < "$p" 2>/dev/null; echo; done' 2>/dev/null \
      | grep -Ec 'src/(analyze|collect)\.py')
  if [ "${n:-1}" = "0" ]; then _idle=1; say "无在途任务，可以动手"; break; fi
  say "有 $n 个在途任务，等 60s"; sleep 60
done
[ "$_idle" = "1" ] || fail "到 $IDLE_DEADLINE 仍有在途任务，放弃（不动生产）"

BK="/tmp/$(basename "$OVERRIDE").bak-$(date +%Y%m%d-%H%M%S)"
cp -a "$OVERRIDE" "$BK" && say "已备份 $OVERRIDE → $BK"

if [ -n "$NEW" ]; then
  sed -i "s|image: *market-watch:mw-sdk-[0-9.]*|image: $NEW|" "$OVERRIDE"
  grep -q "image: $NEW" "$OVERRIDE" || { cp -a "$BK" "$OVERRIDE"; fail "改 image 行失败（compose 里没匹配到 mw-sdk-*），已还原"; }
fi

if ! (cd "$PROJ" && docker compose config --quiet 2>/dev/null); then
  cp -a "$BK" "$OVERRIDE"; fail "compose 校验不过，已还原 $OVERRIDE"
fi

say "docker compose up -d${RECREATE:+ --force-recreate}"
_t0=$(date '+%Y-%m-%d %H:%M')      # 重启前的分钟：自检 RESULT 必须晚于它
(cd "$PROJ" && docker compose up -d ${RECREATE:+--force-recreate}) 2>&1 | tail -3

_ok=0
for i in $(seq 1 "$HEALTH_TRIES"); do
  s=$(docker inspect "$CONT" --format '{{.State.Health.Status}}' 2>/dev/null)
  [ "$s" = "healthy" ] && { _ok=1; break; }
  sleep 15
done
if [ "$_ok" != "1" ]; then
  say "!! $HEALTH_TRIES×15s 内没等到 healthy，回滚到 $CUR"
  sed -i "s|image: *market-watch:mw-sdk-[0-9.]*|image: $CUR|" "$OVERRIDE"
  (cd "$PROJ" && docker compose up -d --force-recreate) 2>&1 | tail -2
  fail "已回滚到 $CUR（去 docker logs 看为什么起不来）"
fi
say "healthy ✅ $(docker inspect "$CONT" --format '{{.Config.Image}} restarts={{.RestartCount}}')"

# 启动自检：容器起来就会跑一轮，RESULT 是唯一判据
say "等启动自检 RESULT …"
# ⚠️ 只匹配日期不够（18:25 实测踩到）：`at=$(date +%F) "` 会把**当天早些时候**
# 那轮的 RESULT 当成新自检 —— 启动自检要跑 ~1 分钟，旧结果照样匹配。
# 必须要求 `at=` 的时间**不早于重启前那一分钟**，否则等到真的新结果再读。
_t0d=$(date '+%Y-%m-%d %H:%M')
r=""
for i in $(seq 1 30); do
  r=$(docker exec "$CONT" sh -c 'grep "RESULT" /app/logs/selfcheck.out | tail -1' 2>/dev/null)
  case "$r" in
    *"at="*)
      _rt=${r##*at=}; _rt=${_rt:0:16}
      if [[ "$_rt" > "$_t0d" || "$_rt" == "$_t0d" ]]; then break; fi
      ;;
  esac
  sleep 20
done
say "自检 $r"
case "$r" in
  *"at="*)
    _rt=${r##*at=}; _rt=${_rt:0:16}
    if [[ "$_rt" > "$_t0d" || "$_rt" == "$_t0d" ]]; then
      case "$r" in
        *"rc=0 fails=0"*) say "OK：上线后自检 rc=0 fails=0" ;;
        *) say "WARN：自检不是 rc=0/fails=0，看下面的 ❌"; docker exec "$CONT" sh -c 'grep "❌" /app/logs/selfcheck.out | tail -6' 2>/dev/null ;;
      esac
    else
      say "WARN：等不到重启后的新自检结果（还是 $_rt 那轮，重启于 $_t0d）—— 去查 /app/logs/selfcheck.out"
    fi
    ;;
  *) say "WARN：没读到 RESULT 行" ;;
esac
exit 0
