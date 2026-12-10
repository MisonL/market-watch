#!/bin/bash
# ⚠️ 2026-12-03：套件级互斥。两个 run_all 同时跑会互相删对方的固定探针、
# 覆盖 tests/<name>.log；且它们与 selfcheck/mutation 一样共享生产测试目录。
# 用 mkdir 原子锁（macOS 无 flock 命令）；同 PID 存活则拒绝，进程已死则接管。
_LOCKDIR="tests/.run_all.lock"
_acquire_lock() {
    if mkdir "$_LOCKDIR" 2>/dev/null; then
        echo $$ > "$_LOCKDIR/pid"
        return 0
    fi
    _old=$(cat "$_LOCKDIR/pid" 2>/dev/null)
    if [ -n "$_old" ] && kill -0 "$_old" 2>/dev/null; then
        echo "❌ 已有 run_all.sh 在跑（pid $_old）—— 并发会互删探针/覆盖日志"
        exit 2
    fi
    rm -rf "$_LOCKDIR"
    mkdir "$_LOCKDIR" 2>/dev/null && echo $$ > "$_LOCKDIR/pid" && return 0
    echo "❌ 无法获取测试套件锁 $_LOCKDIR"
    exit 2
}
_acquire_lock
trap 'rm -rf "$_LOCKDIR" 2>/dev/null' EXIT
# 上一轮的失败现场不能留到下一轮：否则本地看 tests/*.log 会误以为是
# 刚失败的（GI 上传产物同理）。每个用例只在失败时重写自己的 log。
rm -f tests/*.log
# 统一测试运行器 —— 2026-11-08 加，2026-11-17 加并行执行。
#
# ## 它解决什么问题
#
# 原先我是临时的 for 循环：
#
#     for t in tests/*.py; do
#       MW_DIR=$(mktemp -d) python3 "$t"; rc=$?
#       [ $rc -ne 0 ] && echo "❌ $t"
#     done
#
# 两个真实的坑：
#
# 1. **退出码 0 不等于通过**。`tests/test_agent_summary_market_terms.py`
#    在系统解释器下会打印「请用 agent/.venv/bin/python 运行本文件」然后
#    **exit 0** —— 上面的循环把它显示成 ✅。也就是说「24 个全过」里
#    有一个根本没跑。
# 2. **输出可能读错**。多个后台任务并行时，我对着 tail 的几行下结论，
#    而那段输出未必属于我刚启动的那次。
#
# 修法：判据改成「rc==0 **且** 输出里出现 PASS/SKIP 标记」，并且
# 逐文件打印，最后给明确的计数。SKIP 单独计，不算通过。
#
# ## 并行执行（2026-11-17）
#
# 每个测试用独立的 `MW_DIR` 临时目录、独立子进程，状态互不干扰，
# 所以可以并发跑。并发度**动态决定**（2026-11-17）：
#
#     bash tests/run_all.sh                 # 自动：按机器负载与实测吞吐
#     MW_TEST_JOBS=4 bash tests/run_all.sh  # 显式指定（环境变量永远优先）
#     MW_TEST_JOBS=1 bash tests/run_all.sh  # 退回串行（排查竞态时用）
#
# ⚠️ 为什么不再写死 4 路：这台机器的常态是 load 60~100、CPU 只剩 2~5% 空闲
# （一台常驻虚拟机吃掉 400%+ CPU）。写死 4 路在空闲时太保守、在拥挤时又不
# 肯退让。详见 `src/concurrency.py` 的模块 docstring。
#
# ⚠️ 关键：**输出必须归属到各自的测试文件**。做法是每个测试把 stdout 写进
# 自己的临时文件（`$_TMPDIR/<name>.out` + `.rc`），全部跑完后再逐个读取判定 ——
# 绝不能让多个后台进程往同一个 stdout 写（那正是坑 2 的翻版）。
#
# 需要一个**干净的** MW_DIR / 进程环境；本脚本给每个测试单独建沙箱。
set -u

cd "$(dirname "$0")/.." || exit 1

# ⚠⚠ 2026-11-18（CI 实测发现）：**不能硬编码解释器路径**。
#
# 原写死 `_SYS_PY=/usr/local/bin/python3` —— 那是 macOS Homebrew 的位置。
# 在 Linux（GitHub Actions runner）上它**不存在**，于是每个测试都被判成
# 「解释器缺失」而跳过。`[实测]` 第一次 CI 跑出来是：
#
#     通过 0 / 跳过 48 / 失败 0     ← 48 个测试一个都没执行，却显示"成功"
#
# 这比"跑失败"更糟：它给了一个**全绿但什么都没验**的结论。正是本文件
# 文件头"坑 1"批评的那种元层面失败，只是这次藏在解释器选择里。
#
# 现在按优先级探测，保留 `/usr/local/bin/python3` 优先（macOS 上用户装的
# 3.14 比系统的 3.9 新，本项目要 3.11+），找不到再退回 PATH 里的 `python3`。
# 探测失败时**显式报错退出**，而不是让所有测试静默跳过。
_SYS_PY=""
for _cand in /usr/local/bin/python3 /opt/homebrew/bin/python3 python3 python; do
    # ⚠️ 必须取**绝对路径**：下面 `_run_one` 用 `[ ! -x "$_py" ]` 判断可用性，
    # 而 `command -v python3` 只返回 `python3`（PATH 名），`-x python3` 在当前
    # 目录下找会失败 → 又变成"解释器缺失"。`[实测]` 第一版就是这么漏的：
    # 改了探测逻辑，CI 里仍然 48 个全跳过。
    _abs=$(command -v "$_cand" 2>/dev/null) || continue
    case "$_abs" in /*) ;; *) _abs=$(cd "$(dirname "$_abs")" && pwd)/$(basename "$_abs") ;; esac
    if "$_abs" -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)' 2>/dev/null; then
        _SYS_PY=$_abs; break
    fi
done
if [ -z "$_SYS_PY" ]; then
    echo "❌ 找不到 Python 3.11+（试过 /usr/local/bin、/opt/homebrew/bin、PATH）" >&2
    echo "   本项目需要 3.11+（使用了 typing.NotRequired）。" >&2
    exit 3
fi
_VENV_PY=agent/.venv/bin/python
# 动态并发：环境变量优先，否则按「有效核数 - 当前负载」给初值。
# `concurrency.py` 读不到负载时返回下限（不冒进）。
_JOBS=$(cd "$(dirname "$0")/.." && "$_SYS_PY" -c '
import sys; sys.path.insert(0, "src")
from concurrency import resolve_workers
print(resolve_workers("MW_TEST_JOBS", min_workers=2, max_workers=12))
' 2>/dev/null || echo 4)
case "$_JOBS" in ''|*[!0-9]*) _JOBS=4 ;; esac
[ "$_JOBS" -lt 1 ] && _JOBS=1

# ---------- 单个测试的超时保护 ----------
#
# ⚠️⚠️ 2026-11-19（CI 健壮性）：原先**没有任何超时**。一个测试卡住
# （等锁、等网络、死循环）会让 `run_all.sh` 永久挂起，而 GitHub Actions
# 的默认 job 上限是 **6 小时** —— 那时才发现，日志早滚没了，
# 而且没有任何一层会说清"卡在哪个测试"。
#
# 300s 的取值依据：本机最慢的是 `test_state_backup_recovery.py`（实测约
# 13s，真做 fsync），其次 `test_review_20261111.py` 的并发用例（约 8s，
# 真起 4 个 collect 子进程）。给 300s 是 20 倍余量 —— 目标是抓"挂死"，
# 不是抓"慢"。
#
# `timeout` 不是 POSIX 标准命令：Linux（coreutils）有，macOS 默认没有
# （本机装了 coreutils 才有 `/usr/local/bin/timeout`）。所以探测两个名字，
# 都没有时**退化为无超时**而不是报错 —— 不能因为本地缺命令就让整个测试
# 跑不起来。
_TIMEOUT_BIN=""
for _c in timeout gtimeout; do
    if command -v "$_c" >/dev/null 2>&1; then
        _TIMEOUT_BIN=$(command -v "$_c"); break
    fi
done
_TEST_TIMEOUT=${MW_TEST_TIMEOUT:-300}

# ⚠ 2026-12-03（审查，P2）：超时必须能杀**孙进程**。
# `[实测]` 本机 coreutils timeout 默认就会给整个进程组发信号（子进程里
# `sleep &` 的孙进程会被一并杀掉），但这依赖 `--foreground` **未开启**；
# 若测试的子进程忽略 SIGTERM（或 timeout 是精简实现），孙进程会残留并
# 继续占着端口/锁。加 `-k 10`：TERM 后 10s 仍在就 KILL。
# 没有 timeout 命令的平台用 Python 包装器兜底（start_new_session + killpg），
# 不能像原先那样直接退化成"无超时" —— 那正是挂死整条 CI 的入口。
_TO_KILL=""
if [ -n "$_TIMEOUT_BIN" ] && "$_TIMEOUT_BIN" -k 1 1 true >/dev/null 2>&1; then
    _TO_KILL="-k 10"
fi
# 无 timeout 时的兜底：跑在独立会话里，超时后 TERM 整个进程组、10s 后 KILL。
_PY_TIMEOUT='import os,signal,subprocess,sys
_t=float(sys.argv[1])
_p=subprocess.Popen(sys.argv[2:],start_new_session=True)
try:
    _rc=_p.wait(timeout=_t)
except subprocess.TimeoutExpired:
    _rc=124
    try: os.killpg(_p.pid,signal.SIGTERM)
    except Exception: pass
    try: _p.wait(timeout=10)
    except Exception:
        try: os.killpg(_p.pid,signal.SIGKILL)
        except Exception: pass
        try: _p.wait(timeout=5)
        except Exception: pass
sys.exit(_rc if _rc>=0 else 128-_rc)'

# 每个测试的临时产物集中在一个总目录，便于统一清理与归属
_TMPDIR=$(mktemp -d "${TMPDIR:-/tmp}/mw_runall_XXXXXX") || exit 1
# ⚠ 2026-12-03：这里**覆盖**了文件开头那条 EXIT trap（bash 只保留最后一个）。
# 原先锁目录因此永远不删、每轮留下一个 dead-pid 的 `.run_all.lock/`。
# 合并成一条，两个临时目录都清。
trap 'rm -rf "$_LOCKDIR" "${_TMPDIR:-}"' EXIT

# 启动一个测试：写 <name>.out 与 <name>.rc，返回即表示已派发
_run_one() {
    _t=$1; _base=$(basename "$_t")
    case "$_base" in
        # ⚠️ 2026-11-19：`test_agent_memory_seed.py` 同样 import
        # `claude_agent_sdk`（它要加载 agent 模块本体才能验证自举），
        # 所以也要走 agent 的 venv。漏配这一条时它会用系统解释器跑、
        # 打印 SKIP 退出 0 —— 汇总里显示"跳过 1"，**本项从未真正验证**。
        # ⚠️ 2026-11-25：`test_threshold_fallback_sync.py` 要 import
        # `mw_agent.__main__` 本体（验证 update_threshold 真的调了代码兜底
        # 同步），同样需要 claude_agent_sdk → 必须走 agent 的 venv。
        test_agent_summary_*|test_agent_memory_seed.py|test_threshold_fallback_sync.py) _py=$_VENV_PY ;;
        *)                    _py=$_SYS_PY ;;
    esac
    if [ ! -x "$_py" ]; then
        # 解释器缺失是**环境缺失**，不是失败。具体场景：
        # test_agent_summary_* 需要 agent/.venv；agent/ 源码 2026-12-10 起
        # 随本仓库分发（subtree 并入），但 .venv 在 .gitignore 里 ——
        # 别人克隆和 CI 都没有，构建过 venv 的机器（生产机）才有。
        printf 'SKIPNOENV' > "$_TMPDIR/$_base.rc"
        return
    fi
    _d=$(mktemp -d "$_TMPDIR/sandbox_XXXXXX") || exit 1
    (
        # ⚠️ 超时的退出码会是 124（coreutils 约定）。不能把它与"断言失败"
        # 混为一谈 —— 见下方汇总处对 124 的专门说明。
        if [ -n "$_TIMEOUT_BIN" ]; then
            # ⚠️ 2026-12-03（审查 P1）：firecrawl 的配额窗口是**全局**文件
            # （账号级），必须给每个用例指向沙箱 —— 否则测试/变异回归会
            # 真实占用生产窗口（实测 9 次/套件，变异全量成百上千次）。
            MW_DIR="$_d" MW_FC_PACE_FILE="$_d/firecrawl_pace.json" \
                PYTHONDONTWRITEBYTECODE=1 \
                "$_TIMEOUT_BIN" $_TO_KILL "$_TEST_TIMEOUT" "$_py" -B "$_t" \
                > "$_TMPDIR/$_base.out" 2>&1
        else
            MW_DIR="$_d" MW_FC_PACE_FILE="$_d/firecrawl_pace.json" \
                PYTHONDONTWRITEBYTECODE=1 \
                "$_SYS_PY" -B -c "$_PY_TIMEOUT" "$_TEST_TIMEOUT" \
                "$_py" -B "$_t" > "$_TMPDIR/$_base.out" 2>&1
        fi
        printf '%s' "$?" > "$_TMPDIR/$_base.rc"
    ) &
}

# 派发全部测试：**滚动补位**，而不是按批等待。
#
# ⚠️ 2026-11-17（调度改进）：原先"每 N 个一批、等整批完成再派下一批"有个
# 真实的浪费 —— 批里跑完的槽位要等**最慢那个**跑完才能补新任务。
# `[实测]` 六个最慢的文件（13s/10s/9s/8s/4.6s/4.5s）恰好被排进同几批，
# 仅它们就贡献了约 40s 的关键路径，并行几乎白搭。
#
# 现在改成：始终维持 N 个在跑，任一跑完立刻补下一个。
# ⚠️ 不用 `wait -n` —— macOS 自带 bash 3.2 不支持（`wait: -n: invalid
# option`，实测会静默退化成等全部）。改用「轮询 + `jobs -pr` 数活跃数」，
# 3.2 可用；`sleep 0.05` 的轮询开销相对每个测试几百毫秒可忽略。
_QUEUE=$(ls tests/*.py)
_n_total=$(printf '%s\n' "$_QUEUE" | wc -l | tr -d ' ')
if [ "$_n_total" -eq 0 ]; then
    # 2026-12-03：空队列曾打印「通过 0 / 跳过 0 / 失败 0」并 exit 0，
    # CI 的 rc==0 分支直接报 ✅ —— 典型的"空跑当全绿"。
    echo "❌ tests/*.py 为空（目录不存在/被改名）—— 没有跑任何测试，判失败"
    exit 2
fi
# ⚠️ 2026-12-03（审查 P2-10）：用例数量下限。删除/改名一个测试文件后，
# 其余仍然全绿、汇总照样“通过 N”，CI 看不出少验了什么。改测试时同步改这里。
_MIN_TESTS=128
if [ "$_n_total" -lt "$_MIN_TESTS" ]; then
    echo "❌ 只收集到 $_n_total 个用例（下限 $_MIN_TESTS）—— tests/*.py 被删/改名/漏跑"
    exit 2
fi
_n_dispatched=0
_n_done_prev=0
_t_round=$(date +%s)
_JOBS_START=$_JOBS

# ---------- 运行时自适应（2026-11-17） ----------
#
# 静态公式只能猜一个起点，真正的依据是**这一轮跑得多快**。
# 每 3 秒看一次完成数：
#   · 完成速度够快（≥ 1 个/秒·每 worker 的 1/4）→ 加一路
#   · 明显停滞（连续两轮零完成）               → 减一路
# 加减都只 ±1，避免在边界来回震荡。
#
# ⚠️ 只在**没有**显式设 `MW_TEST_JOBS` 时自适应 —— 使用者写了数字
# 就是要那个数字（排查竞态时常见），不能被"机器看起来很闲"改掉。
_ADAPT=1
[ -n "${MW_TEST_JOBS:-}" ] && _ADAPT=0
_stall=0

_adapt_tick() {
    [ "$_ADAPT" -eq 1 ] || return 0
    _now=$(date +%s)
    # 本轮完成数 = 当前派发数 - 仍在跑的数
    _running=$(jobs -pr | wc -l | tr -d ' ')
    _done=$((_n_dispatched - _running))
    _delta=$((_done - _n_done_prev))
    _el=$((_now - _t_round))
    [ "$_el" -lt 3 ] && return 0
    if [ "$_delta" -le 0 ]; then
        _stall=$((_stall + 1))
        if [ "$_stall" -ge 2 ] && [ "$_JOBS" -gt 2 ]; then
            _JOBS=$((_JOBS - 1)); _stall=0
        fi
    else
        _stall=0
        # 每 3 秒完成 ≥1 个，且当前不到上限 → 加一路
        if [ "$_JOBS" -lt 12 ]; then _JOBS=$((_JOBS + 1)); fi
    fi
    _n_done_prev=$_done
    _t_round=$_now
}

for _t in $_QUEUE; do
    while [ "$(jobs -pr | wc -l | tr -d ' ')" -ge "$_JOBS" ]; do
        _adapt_tick
        sleep 0.05
    done
    _run_one "$_t"
    _n_dispatched=$((_n_dispatched + 1))
done
wait   # 收尾：等最后 N 个跑完
if [ "$_ADAPT" -eq 1 ] && [ "$_JOBS" -ne "$_JOBS_START" ]; then
    echo "ℹ️  并发度 $_JOBS_START 路 → $_JOBS 路（运行时自适应）"
elif [ "$_ADAPT" -eq 1 ]; then
    echo "ℹ️  并发度 $_JOBS 路（自适应，MW_TEST_JOBS 可覆盖）"
fi

# 按文件名顺序汇总，保证输出稳定可读
_n_ok=0; _n_fail=0; _n_skip=0; _failed=""
for _t in tests/*.py; do
    _base=$(basename "$_t")
    _rc=$(cat "$_TMPDIR/$_base.rc" 2>/dev/null || echo 99)
    _out=$(cat "$_TMPDIR/$_base.out" 2>/dev/null)
    _last=$(printf '%s\n' "$_out" | tail -1)

    if [ "$_rc" = "SKIPNOENV" ]; then
        printf "  ⏭️  %-46s 跳过（解释器缺失）\n" "$_base"
        _n_skip=$((_n_skip + 1)); continue
    fi
    if [ "$_rc" = "124" ]; then
        # ⚠️ 124 = 被 timeout 杀掉的约定码。必须**单独报**：
        # 它和"断言失败"的排查方向完全不同（前者查挂死/死锁/等网络，
        # 后者读断言消息就够了）。混成一条会让人去读一个根本不存在
        # 的 AssertionError。
        printf "  ⏱️  %-46s 超时（>%ss 被杀）—— 查挂死/等锁/等网络\n" \
            "$_base" "$_TEST_TIMEOUT"
        _n_fail=$((_n_fail + 1)); _failed="$_failed $_base(TIMEOUT)"
    elif [ "$_rc" -ne 0 ]; then
        printf "  ❌ %-46s rc=%s %s\n" "$_base" "$_rc" \
            "$(printf '%s\n' "$_out" | grep -E 'AssertionError|Error' | tail -1 | cut -c1-52)"
        _n_fail=$((_n_fail + 1)); _failed="$_failed $_base"
    elif printf '%s' "$_last" | grep -qE 'SKIP'; then
        printf "  ⏭️  %-46s %s\n" "$_base" "$(printf '%s' "$_last" | cut -c1-46)"
        _n_skip=$((_n_skip + 1))
    elif printf '%s\n' "$_out" | grep -qE \
            '^(ALL PASS|PASS(: | |$)|PATHS TEST PASS$|全部通过)'; then
        # ⚠ 2026-12-03（审查，P2）：判据从「输出里出现 PASS|通过」收紧为
        # **整行锚定**。原判据是子串：任意一行含「未通过」「PASS 未出现」
        # 之类的诊断文本就会被当成通过标记 —— 与本文件开头「坑 1」同型
        # （退出码 0 不等于真的跑了断言）。rc 已经在上一分支判过，
        # 这里只负责确认"确有通过标记"，整行匹配足够且不再被措辞骗到。
        printf "  ✅ %-46s %s\n" "$_base" "$(printf '%s' "$_last" | cut -c1-44)"
        _n_ok=$((_n_ok + 1))
    else
        # rc=0 但既没通过标记也没跳过标记 —— 最危险：看起来绿，实际没验
        printf "  ❓ %-46s rc=0 但输出无 PASS/SKIP 标记 —— 不计为通过\n" "$_base"
        _n_fail=$((_n_fail + 1)); _failed="$_failed $_base"
    fi
done

# ---------- CI 对等检查：在"没有 claude CLI"的假设下再跑一遍 AI 相关用例 ----------
#
# ⚠️⚠️ 2026-11-21（真实事故）：连续 **5 次** push 的 GitHub Actions 全红
# （`test_ai_observability.py` rc=1），而本地 `run_all` 一直 58/58 全绿。
# 差别只有一处 —— **CI 的 ubuntu 上没装 claude CLI**，于是 `ai_analyze()`
# 在 `_invoke` 之前就 `return ""`，留痕日志一条不出；本地装了 CLI，
# 所以永远复现不出来。
#
# 这就是「本地绿 ≠ CI 绿」的典型形态：判据依赖了**本机环境**，
# 而环境差异只在远端暴露。修测试（桩掉 `claude_bin`）是治本；
# 这一段是**防复发**：每个用例都必须在"没有 CLI"的假设下也能过。
#
# 只跑涉及 AI 的用例，成本约 1s（全套跑两遍要多 40s，不划算）。
if [ -z "${MW_NO_CLAUDE_CLI:-}" ]; then
 _parity_fail=""
 for _t in tests/test_ai_budget_unlimited.py tests/test_ai_launch_retry.py \
 tests/test_ai_observability.py tests/test_ai_round_deadline.py \
 tests/test_ai_stall_attribution.py tests/test_push_layout.py \
 tests/test_slot_advice_rule.py tests/test_empty_text_gate.py; do
 [ -f "$_t" ] || continue
 # ⚠️⚠️三个必须项（2026-11-21审计自查出的自身缺陷，均已实测确认）：
 #① `MW_DIR`沙箱 ——原写法没设，于是这8条落到**生产根**上跑。
 # `test_ai_observability.py`收尾会删 `ROOT/state/cache/ai_fail.json`,
 #而它在沙箱里写的熔断文件走 `MW_DIR` ——结果每跑一次 run_all
 #就删掉一次**生产**的 AI熔断文件，与该用例"不污染生产"的自述相反。
 #② `$_TIMEOUT_BIN` ——原写法直接调裸 `timeout`，macOS无 coreutils
 #时8条全部 rc=127，假报"对等失败"。
 #③ `_failed` ——原写法只加 `_n_fail`（仅用于打印汇总），而退出码
 #只看 `_failed`/`_n_skip`，于是**对等检查失败时 rc仍是0**,CI照样
 #绿 ——这个"防复发闸门"自己就是假绿。
 _pd=$(mktemp -d "$_TMPDIR/parity_XXXXXX") || _pd=""
 if [ -n "$_TIMEOUT_BIN" ]; then
 MW_DIR="$_pd" MW_FC_PACE_FILE="${_pd:-$TMPDIR}/firecrawl_pace.json" \
 MW_NO_CLAUDE_CLI=1 PYTHONDONTWRITEBYTECODE=1 \
 "$_TIMEOUT_BIN" "$_TEST_TIMEOUT" "$_SYS_PY" -B "$_t" \
 >/dev/null 2>&1 || _parity_fail="$_parity_fail $(basename "$_t")"
 else
 MW_DIR="$_pd" MW_FC_PACE_FILE="${_pd:-$TMPDIR}/firecrawl_pace.json" \
 MW_NO_CLAUDE_CLI=1 PYTHONDONTWRITEBYTECODE=1 \
 "$_SYS_PY" -B "$_t" \
 >/dev/null 2>&1 || _parity_fail="$_parity_fail $(basename "$_t")"
 fi
 [ -n "$_pd" ] && rm -rf "$_pd"
 done
 if [ -n "$_parity_fail" ]; then
 echo
 echo "❌ CI对等检查失败（没有 claude CLI时这些用例挂了）：$_parity_fail"
 echo " →它们依赖了「本机装了 CLI」这个前提。CI上必然红，"
 echo "请在用例里桩掉 M.claude_bin（见 test_ai_observability.py）"
 _n_fail=$((_n_fail +1))
 #必须进 `_failed`：否则 rc=0、CI绿 ——闸门形同虚设
 _failed="$_failed parity(no-CLI)"
 else
 echo " ✅ CI对等检查：无 CLI时 AI相关用例全通过"
 fi
fi

echo "通过 $_n_ok / 跳过 $_n_skip / 失败 $_n_fail"

# ---------- 失败时把现场留在 tests/ 下 ----------
#
# ⚠️⚠️ 2026-11-19（CI 实测）：CI 有一个「失败时留档」步骤上传 `tests/*.log`，
# 但 `run_all.sh` **从来不生成任何 `tests/*.log`** —— 每个测试的输出只存在
# `$_TMPDIR` 里，而 `trap ... EXIT` 会把它整个删掉。
#
# 结果：2026-11-18 那次 CI 红灯（`test_ratelimit_crossprocess`）在 GitHub 上
# **零产物**（`artifacts: 0`），想查只能靠 `gh run view --log` 翻那几百行
# 混在一起的控制台输出。留档机制建了、却从来没生效过 —— 与"判定在、射程空"
# 同族。
#
# 现在：只把**失败/超时**那些测试的完整输出各写一份 `tests/<name>.log`。
# 不写全部 —— 通过的那些没有诊断价值，全写会让产物膨胀几十倍。
if [ -n "$_failed" ]; then
    for _t in tests/*.py; do
        _base=$(basename "$_t")
        case "$_failed" in
            *"$_base"*) ;;          # 在失败清单里
            *) continue ;;
        esac
        _rc=$(cat "$_TMPDIR/$_base.rc" 2>/dev/null || echo 99)
        # ⚠️ 必须 600：自检有一条判据「状态/日志/锁文件不得带 group/other 位」，
        # 而 `_sens22()` 对**非 .py 文件**一律视为敏感（`tests/x.py.log` 的
        # basename 是 `x.py.log`，endswith(".py") 为 False）。
        # 裸重定向按 umask 022 会建出 **644** —— `[实测]` 直接让那条判据变红。
        # 用 umask 077 在子 shell 里收紧，比事后 chmod 少一次失败窗口。
        (
            umask 077
            {
                echo "# $_base —— rc=$_rc"
                echo "# 时间: $(date '+%Y-%m-%d %H:%M:%S')"
                echo "# 解释器: $_SYS_PY"
                echo "# ------------------------------"
                cat "$_TMPDIR/$_base.out" 2>/dev/null
            } > "tests/$_base.log" 2>/dev/null
        )
    done
    echo "失败现场已写入 tests/*.log（CI 会作为产物上传）"
fi

if [ -n "$_failed" ]; then
    echo "失败清单：$_failed"
    exit 1
fi
# 有 SKIP 也返回非零：跳过不算验证过，不能让 CI/脚本误以为全绿
if [ "$_n_skip" -ne 0 ]; then
    echo "⚠️  有 $_n_skip 个测试被跳过，未真正验证"
    exit 2
fi
exit 0
