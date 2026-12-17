"""盯盘系统路径单一真值源。

历史：扁平目录阶段，11 个模块各自写一遍
`DIR = os.environ.get("MW_DIR") or os.path.expanduser("~/.market-watch")`，
且 `os.path.join(DIR, "state.json")` 这类拼接散布各处。分层后所有路径
决策收敛到本模块 —— 改目录结构只动这里，主模块全部 import。

铁律：`DIR` 受 `MW_DIR` 环境变量覆盖（沙箱纪律）—— 测试必须 `MW_DIR=` 起，
否则 `DIR` 落回生产根，探针写穿线上状态。沙箱根 = 生产根的**完整镜像**，
层子目录在沙箱里同样存在（make_sandbox 负责建）。
"""
import os

# 运行根：生产 ~/.market-watch；沙箱/测试 = MW_DIR 指向的目录。
# ⚠️ 2026-11-05（P2）：原写 `os.environ.get("MW_DIR") or path` —— 空字符串
# （`MW_DIR=` 或 `MW_DIR=$(mktemp -d …)` 取空）被 `or` 吞掉，**静默落回
# 生产根**：你以为在沙箱跑探针，实际在写穿线上 state/logs（沙箱纪律的
# 最坏失效形态）。改为显式 None 判据；给空串则拒绝启动（fail-closed）。
_MW_DIR_ENV = os.environ.get("MW_DIR")
if _MW_DIR_ENV is not None and not _MW_DIR_ENV.strip():
    raise SystemExit(
        "paths: MW_DIR 为空字符串 —— 疑似沙箱变量没取到值；为避免写穿"
        "生产根（~/.market-watch），拒绝启动。unset 它或给一个非空路径。")
DIR = (_MW_DIR_ENV if _MW_DIR_ENV is not None
       else os.path.expanduser("~/.market-watch"))

# ⚠️⚠️ 2026-11-24：**"我是不是在被测试调用"是一等事实，必须在这里算一次。**
#
# 起因：`tests/run_all.sh` 会给每个用例建沙箱 `MW_DIR`，全量跑与 CI 都干净；
# 但**直接跑单个用例**（开发时最常用）走的是生产根 —— 而这些用例调的函数
# 会 `_log(...)`，`_log` 写的是 `MW_DIR/logs/watch.log`。
#
# `[实测]` 单跑一次写入生产 watch.log 的行数：
#     test_split_wall_hang.py        751 行（对几千个随机串调拆行）
#     test_wrap_no_unit_split.py       6 行
#     test_empty_trigger_section.py    6 行
#     test_firecrawl_gateway_cooldown  2 行
#     test_sector_round_share.py       1 行
#
# 危害不只是"日志脏了"：我看到生产日志里 14:25 连着 6 行
# 「无阈值触发段已并入标题」，判断成「生产每轮重复记账、一条推送记 6 次」，
# **排查了一整轮**才想到是自己的测试写的。误判成本远高于日志体积。
#
# 判定方式：看**主脚本路径里有没有 `/tests/`**。
#   · 生产由 launchd 跑 `src/analyze.py` 等 —— 路径含 `/src/`，不命中；
#   · 测试是 `python3 tests/xxx.py` —— 命中。
# ⚠️ 用 `os.path.abspath` 而不用 `argv[0]` 原样：`python3 -c` 时 argv[0]
# 是 `-c`，`abspath("-c")` 落在当前目录，不会误命中 tests/。
IS_TEST_PROCESS = False
try:
    import sys as _sys_probe
    _argv0 = (_sys_probe.argv[0] if _sys_probe.argv else "") or ""
    if _argv0 and _argv0 not in ("-c", "-m", ""):
        _p_abs = os.path.abspath(_argv0)
        IS_TEST_PROCESS = (os.sep + "tests" + os.sep) in _p_abs
except Exception:
    IS_TEST_PROCESS = False

def in_container(environ=None):
    """是否运行在容器里（无 launchd，调度交给 scheduler.py）。

    `MW_CONTAINER=1` 由镜像写死（见 Dockerfile），另外认 docker/podman 的
    运行时标记文件 —— 派生镜像不设 ENV 时也能认出来。

    ⚠️ 放在文件前部：下面 `prod_root()` 要用它，而 2026-12-15 之前它定义在
    尾部，于是判断"生产根"的三处只能硬编码 `~/.market-watch` —— 容器部署
    里那个目录**不存在**，所有"这是不是生产"的判据在容器里恒假：
      · `[沙箱 webhook 隔离]` 报「读不到生产 config.json」→ 未验证
      · `[主链路存活]` 判成"沙箱环境"→ 存活检查在生产里**从没真正跑过**
      · `[调度方式]`/plist 对账一堆项恒"未验证"
    一次迁移（Mac → 容器）把 9 项判据同时变成瞎的，而面板显示"无异常"。
    """
    _env = os.environ if environ is None else environ
    if _env.get("MW_CONTAINER") == "1":
        return True
    return bool(os.path.exists("/.dockerenv")
                or os.path.exists("/run/.containerenv"))


def prod_root():
    """**本部署**的生产根。

    宿主部署是 `~/.market-watch`；容器部署是镜像里的 `MW_DIR`（`/app`，
    conf/ state/ logs/ 由 compose 挂进去）。`MW_PROD_DIR` 可显式覆盖
    （派生镜像换了目录时用）。
    """
    _explicit = os.environ.get("MW_PROD_DIR")
    if _explicit and _explicit.strip():
        return os.path.abspath(_explicit)
    # ⚠️ 2026-12-17（评审 P2）：容器里原先**硬编码 /app**、不看 `MW_DIR`。
    # 若部署把 `MW_DIR` 设成别的目录（镜像改路径/迁移数据卷），
    # `is_prod_root(DIR)` 会判假 —— 生产被当沙箱：`[主链路存活]` 被跳过、
    # `[沙箱 webhook 隔离]` 反过来报假 ❌。认 MW_DIR，取不到才退 /app。
    if in_container():
        _d = (os.environ.get("MW_DIR") or "").strip() or "/app"
        if os.path.isdir(_d):
            return os.path.abspath(_d)
        if os.path.isdir("/app"):
            return os.path.abspath("/app")
    return os.path.abspath(os.path.expanduser("~/.market-watch"))


def is_prod_root(path=None):
    """`path`（默认 DIR）是不是生产根。

    ⚠️ 判据只能有一份：`_sandbox_live = MW_DIR and MW_DIR != 生产根` 这类
    写法一旦各自硬编码生产根，容器里就会把生产自己判成沙箱。
    """
    _p = path if path is not None else DIR
    return os.path.normpath(os.path.abspath(_p)) == os.path.normpath(prod_root())


# 生产根判据的**唯一入口**是 `prod_root()` / `is_prod_root()`（2026-12-15）。
#
# ⚠️ 原先这里还有一个 `PROD_DIR = expanduser("~/.market-watch")` 常量，被各
# 模块当成"生产根参照"用 —— 容器迁移后它指向一个不存在的目录，于是 9 项
# 检查同时变瞎。常量已删（自检的「死常量」守卫当场抓到它没人引用，
# 说明这次是真的收敛干净了）；要用生产根请调 `prod_root()`，别重新引一个。
IS_PROD_ROOT = is_prod_root(DIR)


def is_writing_through():
    """测试进程 + 落在生产根 = **正在写穿线上**。日志据此自保。"""
    return bool(IS_TEST_PROCESS and IS_PROD_ROOT)


# 本文件所在 = src/（11 个 .py 所在）。SRC 语义：源码目录。
MAIN_ROOT = os.path.dirname(os.path.abspath(__file__))

# 分层子目录（相对 DIR）。迁移后结构：
#   DIR/
#     src/  11 个 .py（本目录，MAIN_ROOT）
#     conf/ config.json sectors.json plan.md claude-plan.md private-notes.md
#     state/ state.json rate.json pending.json hot_cache.json vr_base.json
#            cache/ history/ DRY_RUN
#     logs/  watch.log *.out *.err *.lock
CONF_DIR  = os.path.join(DIR, "conf")
STATE_DIR = os.path.join(DIR, "state")
LOGS_DIR  = os.path.join(DIR, "logs")
CACHE_DIR = os.path.join(STATE_DIR, "cache")
HIST_DIR  = os.path.join(STATE_DIR, "history")

_LAYER_SUBDIRS = {
    "CONF_DIR": ("conf",),
    "STATE_DIR": ("state",),
    "LOGS_DIR": ("logs",),
    "CACHE_DIR": ("state", "cache"),
    "HIST_DIR": ("state", "history"),
}

# 参与「重定根」的模块：凡是 `from paths import …` 拿走常量值、或在模块层
# 用这些常量拼过路径的，都在这里。**不要在别处再维护一份名字清单**。
_RESYNC_MODULES = ("marketlib", "runlog", "hot", "analyze", "collect",
                   "feeds", "alert", "webui")


def _under(path, root):
    """`path` 是否在 `root` 之下 —— **按路径分量**判断，不用裸 startswith。

    `[实测]`2026-11-22：`old_dir="/tmp/mw"` 时 `/tmp/mw-probe/runs.jsonl`
    会被裸 startswith 判成"旧根内的规范路径"并被覆盖 —— 一个**外部桩**
    被抹成部署流水路径，桩后的写入直接落到生产历史里。
    """
    try:
        if not isinstance(path, str) or not path or not root:
            return False
        p = os.path.normpath(path)
        r = os.path.normpath(root)
        return p == r or p.startswith(r + os.sep)
    except Exception:
        return False


def _rebase(path, old_dir, new_dir):
    """把旧根下的路径改挂到新根；算不出相对路径就原样返回。"""
    try:
        rel = os.path.relpath(os.path.normpath(path),
            os.path.normpath(old_dir))
        return os.path.join(new_dir, rel)
    except Exception:
        return path


def _resync(old_dir, new_dir):
    """把所有**仍落在旧根下**的模块级路径常量重定根到新根。

    ## 为什么是"扫描"而不是"名字清单"

    原先这里维护 `_RESYNC_TARGETS`，只列了 `runlog.{HIST_DIR,RUNS,PUSHES}`
    与 `marketlib.{CACHE_DIR,LOGS_DIR}`。实际漏了**派生常量**：
    `runlog.BEAT_FILE`、`marketlib.DCACHE_FILE`、`hot.CACHE_DIR` ——
    它们同样在 import 时用 paths 常量拼好、同样被值拷贝固化。

    后果：换成新沙箱后流水迁走了，**心跳与行情缓存仍写旧根**。
    同一个「闸门在 ≠ 闸门生效」，只是换了一层。
    `[实测]`2026-11-22：A→B 之后 `runlog.RUNS` 在新根，而
    `runlog.BEAT_FILE` / `marketlib.DCACHE_FILE` / `hot.CACHE_DIR` 仍在 A。

    所以改成**扫描** `_RESYNC_MODULES` 里每个模块的模块级 str 属性，
    凡落在旧根下的一律重定根。名单从"逐个名字"退化成"哪些模块"，
    新增派生常量不必再回来改这里（这一类漏改就不会再发生）。

    ## 契约

    ·只改**落在旧根下**的值：指向别处（外部桩、临时探针）的原样不动；
    ·边界按路径分量判断（见 `_under`）；
    ·值相同不赋值 —— 自检[桩泄漏]用 `is` 对账，重建 str 会假报未还原；
    ·失败静默，绝不抛异常。
    """
    import sys as _sys
    if not old_dir or not new_dir:
        return
    try:
        if os.path.normpath(old_dir) == os.path.normpath(new_dir):
            return
    except Exception:
        return
    for _name in _RESYNC_MODULES:
        _m = _sys.modules.get(_name)
        if _m is None:
            continue
        for _attr, _cur in list(vars(_m).items()):
            if not _under(_cur, old_dir):
                continue
            try:
                _new_v = _rebase(_cur, old_dir, new_dir)
                if _new_v != _cur:
                    setattr(_m, _attr, _new_v)
            except Exception:
                pass


def refresh(new_dir=None):
    """按 `MW_DIR`（或显式 `new_dir`）重算全部路径常量，并同步已导入方。

    ## 为什么要这个函数

    `DIR` 及五个子目录常量原先**只在 import 时算一次**。各模块写的
    `from paths import HIST_DIR, CACHE_DIR …` ——那是**值拷贝**，
    之后 `paths.DIR` 再变也不会跟着变。

    于是「先 import paths、后设 MW_DIR」的顺序会**静默写穿生产根**。
    `[实测]`2026-11-22：设 `MW_DIR` 到临时目录后
    `analyze.p_hist("pushes.jsonl")` 仍返回生产路径，一次 `push()`
    就往生产流水追加了一条合成记录。`run_all.sh` 每个测试独立子进程
    并**先设** `MW_DIR`，所以批量跑不暴露；单独跑就会写穿。

    ## 契约

    ·只改变量，不动已有文件 ——绝不创建/删除任何路径；
    ·幂等：重复调用结果相同；
    ·**空值/空白一律拒绝**（与 import 期同一套 fail-closed，见文件头）；
    ·派生常量走 `_resync` 扫描重定根；
    ·不抛其它异常（调用点在测试/启动路径上）。
    """
    global DIR, CONF_DIR, STATE_DIR, LOGS_DIR, CACHE_DIR, HIST_DIR
    _new = new_dir
    if _new is None:
        _new = os.environ.get("MW_DIR")
        if _new is None:
            _new = os.path.expanduser("~/.market-watch")
    # ⚠️2026-11-22：与文件头 import 期**同一套** fail-closed 判据。
    # 原实现收下空串后"静默保留旧根"（你以为换了沙箱，其实还在生产根），
    # 收下纯空白后把它当根 —— `p_state()` 于是返回**相对路径**，
    # 写入落到当前工作目录。两种都是"沙箱没生效但不报错"。
    if not isinstance(_new, str) or not _new.strip():
        raise SystemExit("paths.refresh: MW_DIR 为空/空白 —— 拒绝切换到未定义根，会写穿到当前目录或静默留在旧根。")
    _new = os.path.abspath(os.path.expanduser(_new))
    try:
        _old_dir = DIR
        DIR = _new
        _vals = {"DIR": DIR}
        for _name, _parts in _LAYER_SUBDIRS.items():
            _vals[_name] = os.path.join(DIR, *_parts)
        CONF_DIR = _vals["CONF_DIR"]
        STATE_DIR = _vals["STATE_DIR"]
        LOGS_DIR = _vals["LOGS_DIR"]
        CACHE_DIR = _vals["CACHE_DIR"]
        HIST_DIR = _vals["HIST_DIR"]
        _resync(_old_dir, DIR)
        return DIR
    except Exception:
        return DIR


def p_conf(name):
    return os.path.join(CONF_DIR, name)


def p_state(name):
    return os.path.join(STATE_DIR, name)


def p_log(name):
    return os.path.join(LOGS_DIR, name)


def p_cache(name):
    return os.path.join(CACHE_DIR, name)


def p_hist(name):
    return os.path.join(HIST_DIR, name)

# ---------- launchd 标签前缀（2026-11-17 开源通用化） ----------
#
# `com.mison.market*` 是作者的本地反向域名前缀，对其他人毫无意义。
# 它散落在 webui.py / collect.py / selfcheck.py。
#
# ⚠️ **为什么不能把字面量全改掉**：`selfcheck_mutation.py` 有 2 条变异体
# （`sched-phantom-job`、`push-guard-launchd-gate-dropped`）的注入锚是
# **逐字等于** selfcheck.py / webui.py 里那几行 `com.mison.market*` 字面量。
# 直接改字面量 → 2 条锚点失配 → 回归报假漏网。
#
# 所以采用**运行时重写**：
#   · webui.py   —— 模块级 `_LAUNCHD_PREFIX`，对 JOBS/_DESIGNED_RC 做替换
#   · collect.py —— 从本常量取值，标签写在提示文字里（无锚点依赖）
#   · selfcheck.py —— 字面量原样保留（锚点所在），prefix 只用于**显示**
# 默认值刻意是 `com.mison.market`：改默认会让已有部署的自检、WebUI 面板、
# 定时任务核对全部指向不存在的 label（`launchctl print` 查不到 → 假红）。
# 新用户按 README 设 `MW_LAUNCHD_PREFIX` 即可。
LAUNCHD_PREFIX = os.environ.get("MW_LAUNCHD_PREFIX", "com.mison.market")


# ---------- 运行形态：这轮到底是谁在调度 ----------
#
# 2026-12-14：容器部署（81.4 上的 market-watch）成了**生产**，Mac 退为冷备。
# 而面板的「总体状态」仍按 launchd 口径渲染：容器里没有 launchd，7 个 label
# 一个都 print 不出来，于是 7 格全部显示「未加载」+ 红色 b-missed ——
# 生产明明每 5 分钟准时跑，面板却说全都没加载。这是**读数错**，不是故障。
#
# 反过来更要命：如果哪天容器里 scheduler.py 真的没起来，面板上看到的
# 仍然是同一排「未加载」，没人能从这一屏分辨"环境不适用"和"真的没人调度"。
#
# 所以把「谁在调度」收敛成本模块的两个事实，webui 与 selfcheck 共用同一份
# 判据 —— 同一真值抄三份是本仓库反复踩过的坑（见 LAUNCHD_PREFIX 的注释）。
def scheduler_pid():
    """容器调度器声明的 PID（读 state/scheduler.pid）；读不到返回 None。

    ⚠️ 只读文件，**不探活** —— 探活见 `scheduler_alive()`。分开是因为面板
    要同时显示「声明了哪个 pid」和「它还活着吗」，这是两条不同的信息。
    """
    try:
        with open(os.path.join(STATE_DIR, "scheduler.pid"),
                  encoding="utf-8") as f:
            _pid = int((f.read() or "").strip())
        return _pid if _pid > 0 else None
    except Exception:
        return None


def scheduler_alive():
    """容器调度器是否在跑。

    ⚠️ 不用 `pgrep -f src/scheduler.py`：`python:3.12-slim` **不含 procps**，
    容器里 `pgrep: not found`，判据会恒假（selfcheck 2026-11-18 踩过）。
    PID 文件 + `kill(pid, 0)` 不依赖任何外部命令；Linux 上再核一次
    `/proc/<pid>/cmdline`，防 PID 被无关进程复用后误判成活。
    """
    pid = scheduler_pid()
    if pid is None:
        return False
    try:
        os.kill(pid, 0)               # 只探活，不发信号
    except PermissionError:
        return True                   # 存在但属于别人 —— 仍是"有进程"
    except OSError:
        return False
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as c:
            return b"scheduler.py" in c.read()
    except FileNotFoundError:
        return False                  # Linux 上 PID 不存在
    except OSError:
        return True                   # 无 /proc（macOS）→ kill(0) 成功即算活

