#!/usr/bin/env python3
"""launchd 入口：exec uv run，保持同进程退出码。

⚠️ 启动时先对 StandardOutPath/StandardErrorPath 做 harden_logs（收紧 0600）
与 rotate_logs（单代轮转）—— 与主系统四任务同一标准（launchd 以 umask 022
建 644 文件且每次重启重建，仅 chmod 一次不顶用；无轮转 = agent.out 无界增长，
自检 [状态文件权限]/[定时任务] 两项都会报）。
"""
import os, shutil, signal, subprocess, sys, time

_agent = os.path.dirname(os.path.abspath(__file__))
# ⚠️ 2026-10-31 主系统分层：11 个主模块搬进 `~/.market-watch/src`，
# 主根不再是 `_agent` 的父目录。仍照旧 insert 父目录的话 `import marketlib`
# 直接 ModuleNotFoundError —— 而它是模块级导入，整个 run.py 起不来，
# agent 任务静默全停（与本文件顶部注释里那类故障同族）。
sys.path.insert(0, os.path.join(os.path.dirname(_agent), "src"))
import marketlib as M  # noqa: E402


def _killpg(p, grace: float = 10.0) -> None:
    """先 SIGTERM 整个进程组，grace 期内没退再 SIGKILL。

    为什么要两段：`mw_agent.run()` 的 last_run 回滚挂在异常/ResultMessage
    分支上，SIGTERM 可被 asyncio 事件循环的默认处理器转成正常退出路径；
    直接 SIGKILL 会让当日标记留着，17:55 前的重试轮被闸门挡掉，
    当天**静默跳过**（下一小时重试的承诺落空）。grace 后仍不退说明它
    卡死了，SIGKILL 兜底（标记留着比进程泄漏可控 —— 超时本身就会记 ERR）。
    """
    # ⚠️ 2026-12-03（Codex P1）：**必须先把 pgid 存下来**。`os.getpgid(p.pid)`
    # 在 leader 已退出后抛 ESRCH；下面第二刀如果重新求值，就会永远发不出去，
    # 忽略 SIGTERM 的孙进程（claude CLI/子 agent）继续写 plan.md/pushes。
    try:
        _pgid = os.getpgid(p.pid)
    except (ProcessLookupError, PermissionError, OSError):
        return
    try:
        os.killpg(_pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    _t0 = time.time()
    # ⚠️⚠️2026-11-21（P2）：**leader退出不等于整组退出**。
    #原写法 leader一退就 return，于是组里那些"忽略SIGTERM"的孙进程
    #（claude CLI/子 agent）**永远收不到 SIGKILL**，变成孤儿继续写
    #plan.md/sectors.json并推群 ——与下面 _fwd注释里描述的事故同型，
    #只是触发路径不同。`[实测]` leader在 grace内退出后，
    # descendant仍存活（ALIVE_AFTER_HELPER）。
    #改法：leader退出只**提前结束等待**，SIGKILL仍要发给整个组。
    _leader_gone = False
    while time.time() - _t0 < grace:
        if p.poll() is not None:
            _leader_gone = True
            break
        time.sleep(0.2)
    #无论 leader是否已退，都对**整组**补一刀；用缓存的 pgid —— 重新
    # `os.getpgid(p.pid)` 会在 leader 已退出时抛 ESRCH，第二刀永远不发。
    try:
        os.killpg(_pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    _ = _leader_gone #仅用于说明 leader早退是正常路径，不参与判断


# ⚠️ MW_DIR **原样透传，绝不补默认值**（2026-10-17 修）。
# 外面设了 MW_DIR（测试/演练按铁律都设）→ `dict(os.environ)` 已带上，
# 子进程落沙箱；生产（launchd env 干净）→ 不设 → 子进程按 `__file__`
# 推导出同一个生产根。
# 原实现多了一行 `setdefault("MW_DIR", 生产根)`，后果不是"行为不变"而是
# **把生产翻进沙箱分支**：mw_agent 用「MW_DIR 是否设置」区分生产/沙箱，
# 于是生产的状态写进 agent-state/、记忆写进根 memory.md，与代码注释、
# agent/CLAUDE.md 声明的 agent/state、agent/memory.md 分叉两天
# （10-16/10-17 两轮真实推送都落在错误位置）。
_env_run = dict(os.environ)


def _timeout_s():
    """本轮超时（秒）。默认 `AGENT_TIMEOUT_S`，可用 `MW_AGENT_TIMEOUT_S` 覆盖。

    夹在 600~2900：下界防"误杀正常 5~10 分钟的一轮"，上界防"配大了反而
    顶到 scheduler 的 MAX_RUNTIME(3000)" —— 上界取 2900 而不是 3000，
    是因为两边同点会同时到点，那样先杀人的可能是调度器、丢掉阶段日志。
    """
    try:
        _v = int(os.environ.get("MW_AGENT_TIMEOUT_S") or AGENT_TIMEOUT_S)
    except Exception:
        _v = AGENT_TIMEOUT_S
    return max(600, min(2900, _v))


AGENT_TIMEOUT_S = 2700

M.harden_logs("agent.out", "agent.err")
M.rotate_logs("agent.out", "agent.err")
# ⚠️ 必须带 timeout（2026-10-21 补）：原先裸 `subprocess.run(...)` 无超时，
# 而 `uv run` 首次会装依赖（实测几十秒）、网络差时可能卡在下载。
# 一旦卡住，launchd 每小时的下一轮会被"同一 job 不并发"挡掉 ——
# agent 会**整天只跑那一次且永远不结束**，state/last_run.json 也不会更新。
# 取 **2700s（45 分钟）**（2026-12-16 由 1800s 上调）：正常一轮实测
# 5~10 分钟，但 `[实测]` 2026-12-16 17:50 那轮跑到 30 分钟整点被掐、
# 白白报废一个窗口 —— 收盘后的窗口只有 16:05~17:55，一轮报废就少一次机会。
# 45 分钟仍小于 scheduler 的 MAX_RUNTIME(agent)，也远小于 3600s 的间隔，
# 不会把下一轮挡住。可用 `MW_AGENT_TIMEOUT_S` 临时覆盖（夹在 600~3000）。
# 超时**不抛给 launchd**：记一行 ERR 后按退出码 1 结束，
# 让 `[定时任务]` 的 rc 分类能看到「这轮失败了」而不是「还在跑」。
#
# ⚠️ 子进程输出**显式接**到自己的 fd 1/2（2026-10-23 补，成本为零的保险）：
# 不显式接时输出走的是继承 fd，正常情形下同样落进 launchd 的
# StandardOutPath/StandardErrorPath；显式接只是把落盘路径固定下来，
# 不依赖 uv 是否重开管道。
#   `[实测]` 2026-10-24 复核 agent.err：10-22 17:03 那次的 traceback
#   （`Control request timeout: initialize`）**完整落在 agent.err**（4490 B），
#   并没有丢。所以 2026-10-23 初版注释里「uv 为子进程重开管道 → traceback
#   只进 stdout 管道随进程退出丢弃」这个论断**未经验证、且与证据不符**，
#   不作为本行的理由（错误的安全依据比没有依据更危险，同 runlog 顶部教训）。
#
# 那次的**真实缺口**是失败不可见：traceback 只有翻 agent.err 才看得到，
# watch.log / runs.jsonl 里一个字都没有，`[定时任务]` 的 rc 分类也看不见。
# 现在非零退出时补一行 ERR 到 watch.log（主日志 2MB 单代轮转，每小时最多
# 一行，不会挤掉诊断日志）。runs.jsonl 仍不写：其 status 词表没有 agent
# 专用值，硬塞 "error" 会让 [执行流水] 段的「末条状态」判据把 agent 的
# 失败当成主链路失败。
try:
    # ⚠️ `start_new_session=True` + 超时后 `os.killpg`（2026-10-25 修复 P1）：
    # `subprocess.run(timeout=)` 超时只对**直接子进程**发 SIGKILL，而这里
    # 直接子进程是 `uv`，它下面还挂着 `python -m mw_agent` 与 `claude` CLI
    # 整棵树。原先超时后 uv 被 kill、孙进程**全部变成孤儿继续跑** ——
    # 它们仍持有 SDK 会话，会继续写 plan.md/sectors.json/推群，与下一小时
    # 新起的轮次**并发**改同一批文件（且当日标记被新版覆盖，回滚失效）。
    # 开新会话组后用 killpg 整组带走。SIGTERM 先发（给 mw_agent 的处理器
    # 机会回滚 last_run 并落盘），等待 grace 期后 SIGKILL 兜底。
    # ⚠️⚠️2026-11-21（P2）：uv**不能硬编码路径**。
    #`[实测]`原写法写死 /usr/local/bin/uv ——容器镜像里没有这个路径
    #（Dockerfile不装 uv、也不 COPY agent/），于是调度器每小时只打一行
    #「agent/run.py不存在，跳过」/或 FileNotFoundError rc=1，调研永不发生。
    #现在按 MW_UV环境变量 -> PATH查找 ->常见安装位置依次解析；
    #全找不到时给出**可操作**的错误（而不是一个裸 FileNotFoundError）。
    # ⚠️ 容器形态（2026-12-09，G7）：镜像里预构建了 agent 的 venv 且镜像层
    # 只读 —— `uv run` 可能尝试写 .venv（锁文件/更新校验），在只读层上
    # 直接失败。MW_AGENT_PY 指向预构建 venv 的解释器时**跳过 uv**，
    # 直接 exec `python -m mw_agent`（PYTHONPATH 补 agent/src）。
    # 与 uv 路径共用同一套 start_new_session/killpg/看门狗逻辑，只换命令。
    # 注意：MW_AGENT_PY 模式**不要求 uv 存在**（容器不装 uv）。
    _py = os.environ.get("MW_AGENT_PY")
    if _py and not os.path.exists(_py):
        # 设了却指向不存在的路径：静默回落 uv 会让真因（env 拼错）变成
        # 「找不到 uv」误导排查 —— 这里指名报错。
        print(f"MW_AGENT_PY 指向的解释器不存在: {_py}", file=sys.stderr)
        raise SystemExit(2)
    if not _py:
        _uv = os.environ.get("MW_UV") or shutil.which("uv")
        if not _uv:
            for _cand in ("/usr/local/bin/uv", "/opt/homebrew/bin/uv",
                os.path.expanduser("~/.local/bin/uv"),
                os.path.expanduser("~/.cargo/bin/uv")):
                if os.path.exists(_cand):
                    _uv = _cand
                    break
        if not _uv:
            print("找不到 uv可执行文件 ——请安装 uv，或用 MW_UV指定路径"
                  "（容器形态可改用 MW_AGENT_PY 指向预构建 venv 解释器）",
                file=sys.stderr)
            raise SystemExit(2)
        _cmd = [_uv, "run", "--project", _agent,
                "python", "-m", "mw_agent"]
    else:
        _env_run["PYTHONPATH"] = os.pathsep.join(
            [_p for _p in (os.path.join(_agent, "src"),
                           _env_run.get("PYTHONPATH", "")) if _p])
        _cmd = [_py, "-m", "mw_agent"]
    _p = subprocess.Popen(_cmd, env=_env_run,
                          stdout=sys.stdout, stderr=sys.stderr,
                          start_new_session=True)
    # ⚠️ 本进程自己被杀时也要带走子进程组（2026-11-01 修，P4）。
    # `start_new_session=True` 让子进程**脱离了本进程的进程组**，于是
    # launchd bootout/unload、注销、或人工 `kill <run.py pid>` 时：
    # 子进程组不受影响 → 变成**孤儿**继续跑，而 1800s 看门狗随本进程一起
    # 消失（看门狗是 `_p.wait(timeout=)`，只在 run.py 活着时有效）。
    # 后果与"超时只杀 uv"同族但更隐蔽：孤儿会继续写 plan.md/sectors.json
    # 并推群，且**没有任何上限**。
    # 处置：把收到的 SIGTERM/SIGINT **转发给子进程组**，然后正常退出。
    _child = {"p": None}

    def _fwd(_signum, _frame):
        _cp = _child["p"]
        if _cp is not None and _cp.poll() is None:
            try:
                os.killpg(os.getpgid(_cp.pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                pass
            # 给 mw_agent 的 SIGTERM 处理器 3s 落盘（回滚标记 + last_run_result）
            _t = time.time()
            while time.time() - _t < 3.0:
                if _cp.poll() is not None:
                    break
                time.sleep(0.2)
            if _cp.poll() is None:
                try:
                    os.killpg(os.getpgid(_cp.pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
        raise SystemExit(1)

    for _s in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(_s, _fwd)
        except Exception:
            pass
    _child["p"] = _p
    try:
        _rc = _p.wait(timeout=_timeout_s())
    except subprocess.TimeoutExpired:
        M.log(f"agent 超时（{_timeout_s()}s）—— 终止整个进程组，"
              f"下一小时重新触发", "ERR")
        _killpg(_p)
        _rc = 1
    finally:
        _child["p"] = None
except Exception as _e:
    # Popen 本身失败（可执行不存在/权限）—— 与原先 subprocess.run 抛异常
    # 的语义一致：记一行 ERR 并让 launchd 看到非零 rc。
    M.log(f"agent 启动失败：{type(_e).__name__}: {_e}", "ERR")
    _rc = 1
if _rc != 0:
    # 任务失败时 agent 内部已回滚当日标记（见 mw_agent run()），17:55 前的
    # 下一轮 hourly 会自动重试；这里只负责让失败在 watch.log 可见。
    # ⚠️ 2026-12-03（Codex P1）：回滚是 agent 侧做的，**不能无条件宣称已回滚**
    # —— 硬上界 os._exit 曾绕过回滚。落日志前核对标记是否真的不在了。
    _mw = os.environ.get("MW_DIR")
    _marker = (os.path.join(_mw, "agent", "state", "last_run.json")
               if _mw else os.path.join(_agent, "state", "last_run.json"))
    if os.path.exists(_marker):
        M.log(f"agent 本轮失败 rc={_rc} —— 详见 agent.err"
              f"（⚠️ 当日标记未回滚：{_marker}；17:55 前的重试轮会被闸门挡住，"
              f"需手动删除该文件）", "ERR")
    else:
        M.log(f"agent 本轮失败 rc={_rc} —— 详见 agent.err"
              f"（当日标记已回滚，下一小时重试）", "ERR")
sys.exit(_rc)
