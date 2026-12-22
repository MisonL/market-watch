#!/bin/bash
# 多环境验证：本地 + 远端 Linux 副本 + 生产容器内（一条命令跑三处）。
#
# 为什么需要（2026-12-20/21 的教训）：
#   · 本地（macOS 冷备）的 state/history 是旧的 → 扫真实历史的用例只能覆盖
#     旧数据（12-15 那条「不宜逢跌买入」只在生产历史里，Mac 上漏过）；
#   · 远端 Linux 副本能覆盖生产平台差异，但缺 agent/.venv → 4 条 agent
#     测试被 run_all 判「解释器缺失」跳过；
#   · 那 4 条只能在**生产容器**里跑（镜像装了 SDK），跳过 ≠ 未验证。
# 所以「全绿」的判据是：本地 159/0、远端 154/0（4 跳过）、容器内 4/4。
#
# 已知偶发（满载/网络导致，单跑通常通过）：
#   test_kline_jump_threshold.py  真实网络取科创50 日K（腾讯风控/慢）
#   test_sigterm_end_record.py    等 SIGTERM 30s（满载饿死）
#   test_ai_sdk_bridge.py         清理耗时断言（满载超 8s）
# 本脚本对「失败清单全是这些」的情况会**单跑复核一次**：过了就降级为警告。
#
# 用法：
#   bash tools/verify_multi_env.sh                                  # 三处全跑（约 12 分钟）
#   SKIP_LOCAL=1 bash tools/verify_multi_env.sh                     # 只跑远端 + 容器
#   SKIP_REMOTE=1 SKIP_CONTAINER=1 bash tools/verify_multi_env.sh   # 只跑本地
#   MW_REMOTE=qdm@host MW_REMOTE_DIR=/path MW_CONTAINER=name bash tools/verify_multi_env.sh
#
# 安全边界：只读代码；往远端副本同步 src/ 与 tests/；往容器 /app/tests 放
# 测试文件（跑完删除）。不碰生产 state/conf，不重启容器，不删业务数据。
set -u

ROOT=$(cd "$(dirname "$0")/.." && pwd) || exit 1
REMOTE="${MW_REMOTE:-qdm@172.16.81.4}"
RDIR="${MW_REMOTE_DIR:-/home/qdm/mw-mut}"
CONT="${MW_CONTAINER:-market-watch}"
LOG_LOCAL="${MW_LOG_LOCAL:-/tmp/mw_verify_local.log}"
LOG_REMOTE="${MW_LOG_REMOTE:-/tmp/mw_verify_remote.log}"
LOG_CONT="${MW_LOG_CONT:-/tmp/mw_verify_container.log}"
LOG_DEPLOY="${MW_LOG_DEPLOY:-/tmp/mw_verify_deploy.log}"
AGENT_TESTS="test_agent_summary_quality.py test_agent_memory_seed.py test_agent_summary_market_terms.py test_threshold_fallback_sync.py"
KNOWN_FLAKY="test_kline_jump_threshold.py test_sigterm_end_record.py test_ai_sdk_bridge.py"
FAIL=0
FLAKY_OK=0

say() { printf '\n=== %s ===\n' "$*"; }
ok()  { printf '  [ok] %s\n' "$*"; }
warn(){ printf '  [warn] %s\n' "$*"; }
bad() { printf '  [FAIL] %s\n' "$*"; FAIL=1; }

# 从 run_all 的「失败清单：」行取出失败测试名
failed_of() { sed -n 's/^失败清单： *//p' "$1" 2>/dev/null | tr ' ' '\n' | sed '/^$/d'; }

# 结论行判绿：`通过 N / 跳过 M / 失败 0`（**不看退出码** —— run_all 在有
# 「跳过（解释器缺失）」时也会返回非 0，那是提醒不是失败）
suite_green() { grep -qE '^通过 [0-9]+ / 跳过 [0-9]+ / 失败 0$' "$1" 2>/dev/null; }

# 失败是否**全部**属于已知偶发
only_known_flaky() {
  _out=$1; _any=0
  for _t in $(failed_of "$_out"); do
    _any=1
    case " $KNOWN_FLAKY " in
      *" $_t "*) ;;
      *) return 1 ;;
    esac
  done
  [ "$_any" = "1" ]
}

# 单跑复核：已知偶发项逐个跑一遍，全过才算"偶发"
recheck_flaky() {
  _out=$1; _env=$2; _badlist=""
  for _t in $(failed_of "$_out"); do
    if [ "$_env" = "local" ]; then
      python3 "$ROOT/tests/$_t" >"/tmp/mw_recheck_$_t.log" 2>&1 || _badlist="$_badlist $_t"
    else
      ssh -o BatchMode=yes "$REMOTE" "cd '$RDIR' && timeout 300 python3 tests/$_t" \
        >"/tmp/mw_recheck_$_t.log" 2>&1 || _badlist="$_badlist $_t"
    fi
  done
  [ -z "$_badlist" ] && return 0
  warn "单跑复核仍红：$_badlist"
  return 1
}

# ---------- ① 本地 ----------
if [ "${SKIP_LOCAL:-0}" = "1" ]; then
  say "① 本地全量测试：跳过（SKIP_LOCAL=1）"
else
  say "① 本地全量测试（$(uname -s)）"
  bash "$ROOT/tests/run_all.sh" > "$LOG_LOCAL" 2>&1 || true
  if suite_green "$LOG_LOCAL"; then
    grep -E '^通过 ' "$LOG_LOCAL" | tail -1
    if grep -q "本地推送历史只到" "$LOG_LOCAL"; then
      warn "本地推送历史陈旧：本轮的绿没覆盖最新生产数据（见 docs/process/2026-12-20-advice-negation.md）"
    fi
    ok "本地全量"
  elif only_known_flaky "$LOG_LOCAL" && recheck_flaky "$LOG_LOCAL" local; then
    grep -E '^通过 ' "$LOG_LOCAL" | tail -1
    warn "本地失败的只有已知偶发项，单跑复核通过（不计失败）"
    FLAKY_OK=$((FLAKY_OK+1))
  else
    bad "本地全量（日志 ${LOG_LOCAL}）"
    tail -20 "$LOG_LOCAL"
  fi
fi

# ---------- ② 远端 Linux 副本 ----------
if [ "${SKIP_REMOTE:-0}" = "1" ]; then
  say "② 远端 Linux 副本：跳过（SKIP_REMOTE=1）"
else
  say "② 远端 Linux 副本（${REMOTE}:${RDIR}）"
  if ! ssh -o BatchMode=yes -o ConnectTimeout=10 "$REMOTE" "test -d '$RDIR'" 2>/dev/null; then
    bad "远端副本目录不存在：${RDIR}（参见 docs/process/2026-12-19-mutation-regression-env.md）"
  else
    # 只同步代码与测试；不碰远端副本的 state/conf（那是生产快照，回归要用）
    _sync_ok=1
    rsync -az --exclude '.run_all.lock' --exclude '*.log' \
      "$ROOT/src/" "$REMOTE:$RDIR/src/" || _sync_ok=0
    rsync -az --exclude '.run_all.lock' --exclude '*.log' \
      "$ROOT/tests/" "$REMOTE:$RDIR/tests/" || _sync_ok=0
    ssh -o BatchMode=yes "$REMOTE" \
      "cd '$RDIR' && timeout 1500 bash tests/run_all.sh" > "$LOG_REMOTE" 2>&1 || true
    # ⚠️ 同步失败时不能因为「跑出来的结果恰好是绿」就放行：那绿是旧代码跑的。
    if [ "$_sync_ok" != "1" ]; then
      bad "同步 src/tests 到远端副本失败（${REMOTE}:${RDIR}）"
    elif suite_green "$LOG_REMOTE"; then
      grep -E '^通过 ' "$LOG_REMOTE" | tail -1
      ok "远端全量"
    elif [ -s "$LOG_REMOTE" ] && only_known_flaky "$LOG_REMOTE" \
         && recheck_flaky "$LOG_REMOTE" remote; then
      grep -E '^通过 ' "$LOG_REMOTE" | tail -1
      warn "远端失败的只有已知偶发项，单跑复核通过（不计失败）"
      FLAKY_OK=$((FLAKY_OK+1))
    else
      bad "远端全量（日志 ${LOG_REMOTE}）"
      tail -20 "$LOG_REMOTE" 2>/dev/null
    fi
  fi
fi

# ---------- ③ 生产容器内的 agent 测试 ----------
if [ "${SKIP_CONTAINER:-0}" = "1" ]; then
  say "③ 生产容器内 agent 测试：跳过（SKIP_CONTAINER=1）"
else
  say "③ 生产容器内 agent 测试（${CONT}）"
  if ! ssh -o BatchMode=yes "$REMOTE" "docker inspect '$CONT' >/dev/null 2>&1"; then
    bad "容器不存在或不可达：${CONT}"
  else
    : > "$LOG_CONT"
    for f in $AGENT_TESTS; do
      # 先传到宿主机 /tmp，再 docker cp 进容器（容器内不装 scp/rsync）
      if ! scp -q "$ROOT/tests/$f" "$REMOTE:/tmp/$f"; then
        bad "上传失败：${f}"
        continue
      fi
      if ssh -o BatchMode=yes "$REMOTE" \
          "docker exec '$CONT' sh -c 'mkdir -p /app/tests' \
           && docker cp '/tmp/$f' '$CONT:/app/tests/' >/dev/null \
           && docker exec -u root '$CONT' chmod 0644 '/app/tests/$f' \
           && docker exec -u root '$CONT' chown mw:mw '/app/tests/$f' \
           && docker exec -w /app '$CONT' python3 'tests/$f'" \
           >> "$LOG_CONT" 2>&1; then
        printf '  [ok] %s\n' "$f"
      else
        bad "容器内失败：${f}"
        tail -8 "$LOG_CONT" 2>/dev/null
      fi
    done
    ssh -o BatchMode=yes "$REMOTE" \
      "docker exec -u root '$CONT' rm -rf /app/tests >/dev/null 2>&1; rm -f /tmp/mw_verify_container.out"
  fi
fi

# ---------- ④ 生产代码对账（HEAD vs 容器 /app/src） ----------
#
# ⚠️ 别用 `rsync -c` 做这件事（2026-12-21 实测）：macOS 自带的 rsync 是
# openrsync（protocol 29，rsync 2.6.9 兼容），**静默忽略 `-c`** —— 内容不同
# 的文件一行都不报，于是"逐字节一致"是假的。改用 `diff -rq`（Linux 侧执行，
# 比内容不比 mtime），并把 `git archive HEAD` 的导出推到远端再比。
if [ "${SKIP_DEPLOY_CHECK:-0}" = "1" ]; then
  say "④ 生产代码对账：跳过（SKIP_DEPLOY_CHECK=1）"
else
  say "④ 生产代码对账（容器 ${CONT}:/app/src vs git HEAD）"
  _st=$(ssh -o BatchMode=yes "$REMOTE" \
        "docker inspect '$CONT' --format '{{.State.Health.Status}} {{.RestartCount}}'" 2>/dev/null)
  case "$_st" in
    healthy*) ok "容器状态 ${_st}" ;;
    "")       bad "取不到容器状态（${CONT}）" ;;
    *)        warn "容器状态非 healthy：${_st}" ;;
  esac
  # 用 **HEAD 的导出**比，不用工作区：工作区有未提交改动时差异是预期的，
  # 这条要回答的是「上线那份到底是不是 HEAD」——忘了部署 / 部署了没提交
  # 两种都会露出来。
  _tmp_head=$(mktemp -d /tmp/mw_head_XXXXXX)
  _ok_head=0
  git -C "$ROOT" archive HEAD src 2>/dev/null | tar -x -C "$_tmp_head" 2>/dev/null && _ok_head=1
  if [ "$_ok_head" != "1" ]; then
    warn "导出 HEAD 失败（git archive），跳过对账"
  else
    # rsync 只建目标目录本身、不建缺的上级 → 先 mkdir -p
    ssh -o BatchMode=yes "$REMOTE" "mkdir -p /tmp/mw_head_src/src" >/dev/null 2>&1
    if ! rsync -az "$_tmp_head/src/" "$REMOTE:/tmp/mw_head_src/src/" 2>/dev/null; then
      bad "把 HEAD 源码推到远端失败，跳过对账"
    elif ! ssh -o BatchMode=yes "$REMOTE" \
        "rm -rf /tmp/app_src && mkdir -p /tmp/app_src \
         && docker cp '$CONT:/app/src' /tmp/app_src/src >/dev/null 2>&1 \
         && test -n \"\$(ls -A /tmp/app_src/src 2>/dev/null)\"" 2>/dev/null; then
      bad "从容器取 /app/src 失败（或为空），跳过对账"
    else
      ssh -o BatchMode=yes "$REMOTE" \
        "find /tmp/app_src/src -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null; \
         diff -rq /tmp/mw_head_src/src /tmp/app_src/src" > "$LOG_DEPLOY" 2>&1
      if [ -s "$LOG_DEPLOY" ]; then
        warn "生产 src 与 HEAD 不一致 —— 可能未部署，或部署的不是 HEAD："
        sed 's/^/      /' "$LOG_DEPLOY" | head -12
      else
        ok "生产 src 与 HEAD 一致（diff -rq 无输出）"
      fi
    fi
  fi
  rm -rf "$_tmp_head"
  ssh -o BatchMode=yes "$REMOTE" "rm -rf /tmp/mw_head_src /tmp/app_src" >/dev/null 2>&1
fi

# ---------- 汇总 ----------
say "汇总"
_RAN=""
[ "${SKIP_LOCAL:-0}" = "1" ]     || _RAN="$_RAN 本地"
[ "${SKIP_REMOTE:-0}" = "1" ]    || _RAN="$_RAN 远端Linux"
[ "${SKIP_CONTAINER:-0}" = "1" ] || _RAN="$_RAN 生产容器"
[ "${SKIP_DEPLOY_CHECK:-0}" = "1" ] || _RAN="$_RAN 生产对账"
_SKIPPED=""
[ "${SKIP_LOCAL:-0}" = "1" ]     && _SKIPPED="$_SKIPPED 本地"
[ "${SKIP_REMOTE:-0}" = "1" ]    && _SKIPPED="$_SKIPPED 远端Linux"
[ "${SKIP_CONTAINER:-0}" = "1" ] && _SKIPPED="$_SKIPPED 生产容器"
[ "${SKIP_DEPLOY_CHECK:-0}" = "1" ] && _SKIPPED="$_SKIPPED 生产对账"
printf '  实际跑了:%s\n' "${_RAN:- （无）}"
[ -n "${_SKIPPED}" ] && printf '  跳过了:%s\n' "$_SKIPPED"
if [ "$FAIL" = "0" ]; then
  if [ "$FLAKY_OK" = "0" ]; then
    ok "通过"
  else
    ok "通过（其中 ${FLAKY_OK} 处仅「已知偶发」红，已单跑复核）"
  fi
  exit 0
fi
bad "有环境未通过，见上面的 [FAIL]"
exit 1
