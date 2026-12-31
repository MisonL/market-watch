#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""容器内的调度器 —— 替代 macOS 的 launchd。

## 为什么需要它

本项目的调度原本完全依赖 launchd（7 个 plist，见 `conf/launchd.example.plist`）。
容器里**没有 launchd**（Linux 也没有），于是 `collect` / `analyze` / `selfcheck`
/ `agent` / `warm` 全都不会被触发，`webui` 也不会常驻 —— 装起来是个死程序。

替代方案有三种：cron、supervisord、自己写循环。**选自己写**，理由：

- **cron**：容器里要额外跑一个 cron 守护进程，且「每 300 秒」与「每天一次」
  要写 crontab，而 crontab 的时区、日志重定向、SIGTERM 转发都得自己接。
  更麻烦的是 cron 无法表达"上一轮还没跑完就跳过这一轮"——
  而 `analyze` 慢轮能跑十几分钟，这正是 launchd 默认就帮我们做对的事。
- **supervisord**：能管常驻进程，但**不擅长定时**（要配合 cron 或自写 program）。
- **自己写**：一个进程、一张 job 表、一个循环。行为可测、可日志、可 DRY。

## 语义对齐 launchd（关键）

launchd 有**四条**语义必须复现，否则会踩到生产里已经踩过的坑：

① **同一 job 不并发**。launchd 对一个 plist 不会同时起两个实例。
   `analyze` 一轮可能跑十几分钟（`[实测]` 慢轮 241s，AI 超时能到 1800s），
   若调度器每 300 秒无条件再起一个，多份 `analyze` 会抢同一把
   `watch.lock`、抢同一份 `state.json`，还会各自发一次推送。
   所以：**上一轮没结束就跳过本轮**，并记一条日志（这本身是有价值的信号 ——
   说明"慢轮吞掉了调度"）。

② **webui 是常驻进程，不是定时任务**。它挂了要**重启**（launchd 的
   `KeepAlive`），但要有**退避**，否则端口被占时会疯狂重启把日志刷满
   （webui.py 自己的注释记着这个坑）。

③ **日历型任务按墙钟触发**。`warm` 在生产用 `StartCalendarInterval`
   08:30 启动（开盘前刷好成分股缓存）。86400 的 interval 会把它钉在
   容器启动时刻 —— 晚上起的容器永远在晚上预热，"开盘前"这个语义就
   丢了。见 `DAILY_AT`。
   ⚠️ 与 launchd 的一个已知差异：日历槽到点时上一轮**还在跑**，本调度器
   **跳过该槽、不补跑**（launchd 会合并延后补跑一次）。对 warm 无实际
   损失 —— 正在跑的那轮刚做过同样的工作；对 300s 节拍的 job 无影响
   （它们没有日历槽）。

④ **推送语境由调度器注入（仅容器内）**。容器里没有 launchd，
   `XPC_SERVICE_NAME` 天然不存在 —— selfcheck/agent 的生产推送是
   **白名单**闸门，会恒判非生产，告警与摘要**静默不发**。调度器在
   **容器环境**（`MW_CONTAINER=1` 或 dockerenv/containerenv 标记）里
   按 job 注入与 launchd 相同的值（见 `XPC_BY_JOB`）；launchd 主机上
   手工/ cron 启动本调度器**不会**注入（否则手工运行会被当成生产语境，
   agent 会真推摘要）。白名单设计不动，终端手工跑依旧不推。

## 时区

⚠️ 容器默认 **UTC**，而这个程序的一切判断都基于**北京时间**：
`SLOTS`（09:25/10:00/…/15:00）、盘中/盘前判定、`plan.md` 的新鲜度、
日志时间戳。在 UTC 容器里跑，所有时段判断会整体偏 8 小时。

所以启动时必须校验 `TZ`，不对劲就**大声报错并退出**，而不是静默按 UTC 跑
一天。CN 时区用 `Asia/Shanghai`（`CST` 在 macOS 上能用，但在 Linux/glibc 下
"CST" 有歧义，可能是美国中部时间）。
"""
import os
import signal
import subprocess
import sys
import time

# 与 plist 的 StartInterval 一一对应（见 conf/launchd.example.plist）。
# collect 与 analyze 必须同间隔：analyze 读 collect 写的快照，
# 节拍不一致会让"数据滞后一轮"，而这是最难查的一类问题。
# （warm 是唯一的日历型任务，见 DAILY_AT。）
JOBS = [
    # (名字, 脚本, 间隔秒, 是否常驻)
    ("collect",   "src/collect.py",   300,   False),
    ("watch",     "src/analyze.py",   300,   False),
    ("agent",     "agent/run.py",     3600,  False),
    # 间隔写 86400 只是占位；实际触发时刻由 DAILY_AT 决定（见下）。
    ("selfcheck", "src/selfcheck.py", 86400, False),
    # 预热任务（对齐 launchd 的 StartCalendarInterval 08:30）：不跑则
    # [预热任务] 按停跑置红（旧版无代理 rc=2 状态是废弃部署形态，记 ℹ️）、成分股缓存
    # 吃完 TTL 后 [成分股缓存] 判 dead 置红。
    # 间隔写 86400 只是占位；实际触发时刻由 DAILY_AT 决定（见下）。
    ("warm",      "tools/warm_members.py", 86400, False),
]

# 日历型 job：每天固定在**墙钟**某时刻触发（对齐 launchd 的
# StartCalendarInterval）。键是 job 名，值是 (时, 分)，本地时区（TZ 已在
# 启动时强制 Asia/Shanghai）。不在表里的 job 走 interval 语义。
#
# ⚠️ 为什么不能只用 interval：86400 的 interval 从启动时刻起算，容器
# 20:00 启动就永远 20:00 预热 —— 而 warm 的价值在于**开盘前**（08:30）
# 把成分股缓存刷好，晚间的预热门槛毫无意义（自检 08:4x 读到的仍是旧
# 状态）。launchd 生产 plist 用的就是 StartCalendarInterval 08:30。
#
# ⚠️ 2026-12-24：selfcheck 也进这张表，取 **10:35**，不能只靠 86400 间隔。
# 原先 selfcheck 只有 `RUN_AT_START` + 86400 间隔 —— 触发时刻**锚在容器
# 启动那一刻**：`[实测]` 12-19 部署在 20:07 → 自检永远 20:11 跑，12-23 部署
# 在 20:10 → 还是 20:11。而 `[数据存活/回退链]` 那条判据要的是
# **「同一小时内的成功取数」**，盘外跑必然判「非盘中，存活检查本轮跳过」：
# 生产日志里它每天都是 ℹ️，也就是**这条存活检查从上线起就没真正执行过**
# （selfcheck.py 里自己也写了这句）。盘前 08:30 的 warm 槽同理 —— 但 warm
# 的价值本来就在开盘前，selfcheck 的价值在"当天还在交易时有没有坏"。
# 取 10:35：在 09:30–11:30 连续竞价段内，此时 collect/watch 已跑满一小时、
# 快照与推送记录都齐了，红/未验证才有意义（周末也会跑，只是各段判成盘外）。
DAILY_AT = {"warm": (8, 30), "selfcheck": (10, 35)}

# 启动即跑一轮的 job（对齐 launchd 的 RunAtLoad）：selfcheck 的 86400
# 间隔不该让首轮等一天；warm 首跑让**全新卷**立刻开始填成分股缓存
# （warm 内部有自己的 TTL/非交易日跳过逻辑，重复启动是廉价的）。
RUN_AT_START = {"selfcheck", "warm"}
WEBUI = ("webui", "src/webui.py")

# 期望的时区：必须与 A 股交易时段同一时区。
EXPLICIT_TZ = "Asia/Shanghai"

# webui 退避：端口被占之类的**持续性**错误不能每 10 秒重试一次。
WEBUI_BACKOFF_MIN = 5
WEBUI_BACKOFF_MAX = 300
# ⚠️ 2026-12-17（评审 P2）：退避原先**从不升级** —— spawn 成功后立刻复位
# 到 MIN，`else` 分支每轮又复位一次（注释说"跑够一段时间才算稳定"，
# 但代码没测运行时长）。于是端口占用/配置错误导致 webui 秒退时，
# 它每 5s 重启一次（假时钟实测 120s 内 20 次 spawn），而不是 5→10→…→300。
# 现在只有**连续存活 ≥ 这个时长**才把退避复位。
WEBUI_STABLE_S = 60

# 项目根目录。**在模块层算**，不在 main() 里算 ——
# 自检有一条判据「函数内引用了未绑定的全局名 → 运行期必抛 NameError」，
# 而 `__file__` 在函数体里对它来说就是"未绑定的全局名"（它只扫顶层符号表）。
# 本文件其它兄弟都写在模块层（`analyze.py` 第 51 行等），保持一致。
# `[实测]` 2026-11-18：写在 main() 里被自检当场抓出。
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 单轮最长运行时间（秒）。超了就杀掉，把 job 位置腾出来。
#
# ⚠️ 这是 launchd **没有**的一层，而容器里更需要：
# launchd 下"上一轮没结束"至少还能靠 `launchctl print` 看见；
# 容器里只表现为"这个 job 再也不触发了"，从日志里看不出所以然。
#
# 取值按各自的实际上限：
#   analyze  —— 慢轮实测 241s，AI 超时 1800s（analyze 自己有看门狗）
#   collect  —— 正常 10~30s，取 900s 已极为宽裕
#   agent    —— `agent/run.py` 自己有 1800s 看门狗，这里给 2400s 兜底
#   selfcheck—— 全量约 60~180s，取 1800s
# 刻意**大于**各脚本自己的超时：这层是"总比它自己那份还晚"的最后保险，
# 不该抢在脚本自己的看门狗之前动手（那会打断正在正常收尾的轮次）。
# 调度器 PID 文件（state/ 下，600）。
#
# ⚠️ 为什么需要它：自检要判断"容器里是'没有 launchd 但有人调度'（环境不适用）
# 还是'根本没人调度'（真故障）"。最初用 `pgrep -f src/scheduler.py`，
# 但 `[实测]` 2026-11-18：python:3.12-slim **不含 procps**，`pgrep: not found`
# —— 于是容器里永远判成"没在跑"，本该静默的项变成假红。
# 改用 PID 文件：不依赖任何外部命令，POSIX 通用。
# ⚠️ 2026-12-17（评审 P2）：写这份 pid 的根必须与**读它的自检**同源。
# 自检读 `DIR/state/scheduler.pid`（DIR = MW_DIR 或仓库根），这里原先
# 一律用 `ROOT`（= 代码所在目录）—— 容器里 `MW_DIR=/data` 时两边分叉，
# 自检会判成"没人调度"。用同一个 MW_DIR 覆盖。
_ROOT_PID = (os.environ.get("MW_DIR") or "").strip() or ROOT
PID_FILE = os.path.join(_ROOT_PID, "state", "scheduler.pid")

MAX_RUNTIME = {
    "collect":   900,
    "watch":     3000,
    # > `agent/run.py` 的超时（2026-12-16 起 2700s）—— 差一档是因为
    # 由 run.py 先杀（它能记「超时」并回滚当日标记），调度器只在它
    # 彻底没反应时才兜底，那时看不出阶段。
    "agent":     3000,
    "selfcheck": 1800,
    "warm":      1800,
}

# 按 job 注入的推送语境（XPC_SERVICE_NAME）—— 容器里**唯一**能让
# selfcheck/agent 的「生产语境」闸门认账的手段。
#
# ⚠️ 为什么必须注入（v0.3 方案 G1，P0）：两处推送守卫都是**白名单**——
#   · selfcheck `_push_context`：XPC_SERVICE_NAME 必须等于
#     `<LAUNCHD_PREFIX>selfcheck`（默认 com.mison.marketselfcheck）
#   · agent `_prod_push_context`：必须精确等于 com.mison.marketagent
# 容器里没有 launchd，这两个变量天然不存在 → 闸门**恒判非生产** →
# 自检 rc=1 时的 webhook 告警、agent 的摘要推送**全部静默不发**，
# 日志里只有一行 not_prod。生产语义上"容器部署就是生产"，所以由
# 调度器按 job 注入 —— 与 launchd 拉起时注入的是同一个值。
# 白名单设计本身不动（终端手工跑依旧不推）。
def _xpc_by_job():
    try:
        from paths import LAUNCHD_PREFIX as _p
    except Exception:
        _p = "com.mison.market"
    return {
        "selfcheck": _p + "selfcheck",
        # agent 的闸门是**精确**比较（不认前缀），按它的判据给。
        "agent": "com.mison.marketagent",
    }


XPC_BY_JOB = _xpc_by_job()


# 是否**容器执行环境** —— 决定要不要注入推送语境（见 `XPC_BY_JOB`）。
#
# ⚠️ 2026-12-08 评审 P1（安全）：注入必须只在容器里发生。在 launchd
# 主机上手工/ cron 启动本调度器时，若把 XPC_SERVICE_NAME 注进去，
# selfcheck/agent 的白名单闸门会把**手工运行**当成生产语境 —— agent
# 真的推摘要、selfcheck 真的推告警。"能自证是平台拉起的"不能靠
# "谁跑了 scheduler"来满足。
# 容器自证：镜像里写死 ENV MW_CONTAINER=1（Dockerfile），另外认
# docker/podman 的运行时标记文件（不设 ENV 的派生镜像也能工作）。
def _container_context(environ=None):
    _env = os.environ if environ is None else environ
    if _env.get("MW_CONTAINER") == "1":
        return True
    return (os.path.exists("/.dockerenv")
            or os.path.exists("/run/.containerenv"))


CONTAINER_CTX = _container_context()


def _job_env(name, base):
    """job 子进程的环境：**容器里**按 job 注入推送语境；非容器原样返回。"""
    _xpc = XPC_BY_JOB.get(name)
    if not _xpc or not CONTAINER_CTX:
        return base
    env = dict(base)
    env["XPC_SERVICE_NAME"] = _xpc
    return env


def _next_daily(now_ts, hh, mm):
    """`now_ts` 之后**严格晚于当前时刻**的下一个 hh:mm（本地时区）。

    纯函数（判据与取值分离），供测试用构造值直接验证 —— 与
    `_starved_verdict` 同款做法。返回 unix 时间戳。
    """
    _lt = time.localtime(now_ts)
    _today = time.mktime((_lt.tm_year, _lt.tm_mon, _lt.tm_mday,
                          int(hh), int(mm), 0, 0, 0, -1))
    if _today > now_ts:
        return _today
    return _today + 86400


def _advance(name, interval, t):
    """某 job 本轮结束后的下次触发时刻：日历型用下一个墙钟时刻，
    其余用 interval。"""
    _d = DAILY_AT.get(name)
    if _d:
        return _next_daily(t, _d[0], _d[1])
    return t + interval


def _loop_sleep(next_at, now=None):
    """主循环这一觉醒多久（纯函数，便于测）。

    ⚠️ 2026-12-16（评审 P2）：`_held_next` 让被挡住的日历型 job 的 `next_at`
    **停在过去**，而这里取的是 `min(next_at - now)` —— 负值被原来的
    `max(0.05, …)` 兜成 0.05s，于是"warm 到点但上一轮还没跑完"的整段时间
    （最长一轮 3000s）里，调度循环从 ≤1s 变成 **20Hz 空转**。改动前
    `next_at` 永不落在过去，这条路径压根不存在，属于新引入的资源回归。

    现在把负值当成"稍后再看"（0.5s），其余照旧封顶 1s。
    """
    if now is None:
        now = time.time()
    if not next_at:
        return 1.0
    _waits = []
    for _n in next_at:
        _w = next_at[_n] - now
        # 负值 = 这个 job 到点了却没跑（被慢轮挡住），不是"该立刻再查"
        _waits.append(0.5 if _w < 0 else _w)
    return min(1.0, max(0.5, min(_waits)))


def _held_next(name, interval, t):
    """到点时**上一轮还在跑**，这一轮的 `next_at` 变成什么（返回 None = 不动）。

    ⚠️ 2026-12-15：日历型必须**保持到期**（返回 None），不要推到明天。

    原实现一律 `_advance(...)`：`warm` 的槽在 08:30，若那一刻 `analyze` 的
    慢轮还在跑（单轮上限 3000s），槽被消费掉、推到次日 08:30 —— **当天
    就不预热了**。而 launchd 的 `StartCalendarInterval` 语义是「合并延后跑
    一次」：槽到点时若上一轮还没结束，它会在结束后补跑，不丢当天。
    开盘前没预热 = 成分股缓存冷启动，`[成分股缓存]` 随后判 dead 也是这么来的。

    间隔型则相反：必须照常推进。保持到期会让它在上一轮结束后**立刻连跑
    一轮**，把 300s 节拍打成 0s（紧接着就是"慢轮吞调度"的假信号）。
    """
    if name in DAILY_AT:
        return None
    return _advance(name, interval, t)


def _job_desc(name, interval):
    """启动日志里的一项 job 描述：日历型显示墙钟，其余显示间隔。"""
    _d = DAILY_AT.get(name)
    if _d:
        return f"{name}/每天{_d[0]:02d}:{_d[1]:02d}"
    return f"{name}/{interval}s"


def _log(msg):
    """带时间戳写 stdout —— 容器里 `docker logs` 就是靠这个看。"""
    print(f"[sched {time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def check_timezone():
    """确认容器时区是北京时间；不是就退出。

    为什么 fail-fast：UTC 下程序**能跑**（不会崩），只是所有时段判断静默
    偏 8 小时 —— 盘中不推、半夜推。这种"跑起来了但全错"比启动失败难查得多。
    """
    _tz = os.environ.get("TZ", "")
    try:
        _off = -time.timezone if not time.daylight else -time.altzone
    except Exception:
        _off = 0
    # 北京 = UTC+8 = 28800 秒
    if _off != 8 * 3600:
        _log(f"❌ 时区不是 UTC+8（当前偏移 {_off // 3600} 小时，TZ={_tz or '未设置'}）")
        _log(f"   这个程序的所有时段判断（09:25/10:00/…/15:00、盘中盘前）")
        _log(f"   都基于北京时间。请设置 TZ={EXPLICIT_TZ}")
        _log(f"   例：docker run -e TZ={EXPLICIT_TZ} …")
        sys.exit(2)
    _log(f"时区检查通过（UTC+8，TZ={_tz or '系统默认'})")


def _spawn(name, script, root, env):
    """起一个子进程；stdout/stderr 追加到 logs/<name>.out|err。

    用**追加**而不是覆盖：容器重启后要能接上看之前发生了什么，
    这也与 launchd 的 StandardOutPath 行为一致（launchd 也是追加）。
    """
    _out = os.path.join(root, "logs", f"{name}.out")
    _err = os.path.join(root, "logs", f"{name}.err")
    os.makedirs(os.path.dirname(_out), exist_ok=True)
    # 0600：日志里有行情与配置片段。容器内建文件默认受 umask 影响（常是 644），
    # 与自检的「状态/日志必须 600」判据一致处理。
    _fo = os.open(_out, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    _fe = os.open(_err, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        # 必须赋给具名变量：自检的 [子进程超时] 判据靠"Popen 的接收变量
        # 是否出现过 `.wait(timeout=)`"来判断会不会挂死。写成裸 `return
        # Popen(...)` 时它追踪不到（`[实测]` 2026-11-18 被报 ❌）。
        # 真正的超时处理在 `_kill_group` 里（`proc.wait(timeout=grace)`）。
        proc = subprocess.Popen(
            [sys.executable, "-B", os.path.join(root, script)],
            cwd=root, env=_job_env(name, env),
            stdout=_fo, stderr=_fe,
            stdin=subprocess.DEVNULL,
            # 独立进程组：收 SIGTERM 时能整组杀掉（analyze 会起 curl/claude 子进程）
            start_new_session=True,
        )
        return proc
    finally:
        os.close(_fo)
        os.close(_fe)


def _kill_group(proc, name, grace=10):
    """先 SIGTERM 整组，宽限后 SIGKILL。"""
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except Exception:
        try:
            proc.terminate()
        except Exception:
            return
    try:
        proc.wait(timeout=grace)
        return
    except subprocess.TimeoutExpired:
        pass
    _log(f"{name} 未在 {grace}s 内退出，SIGKILL")
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _present_jobs(root, jobs=None):
    """把调度表里**本部署根本没有的脚本**摘出去，返回 (保留, 缺失名)。

    ⚠️ 2026-11-22：容器镜像**不含** `agent/`（`.dockerignore` 里有 `agent/`，
    它带着本机 agent 的 state/logs），而 `JOBS` 里固定有 `agent/run.py`。
    原实现是每轮循环都 `os.path.exists` 判一次、缺了就 `⚠️ …不存在，跳过`
    —— 于是容器里**每小时**一条 ⚠️、一天 24 条、永不消失。

    这不是偶发故障，而是「这套部署没有这个脚本」的**静态事实**：静态事实
    应该在启动时说一次（`main()` 里报一次），而不是每 3600s 复读一遍。
    复读的真实代价是**告警疲劳** —— 日志里长期存在一条永远为真的 ⚠️ 之后，
    真的告警也一起被忽略。

    保留运行期的存在性检查（脚本可能在运行中被删/被 git checkout 掉），
    但那边改为「每个名字只报一次」（见 `_missing_logged`）。
    """
    _jobs, _absent = [], []
    for _j in (JOBS if jobs is None else jobs):
        if os.path.exists(os.path.join(root, _j[1])):
            _jobs.append(_j)
        else:
            _absent.append(_j[0])
    return _jobs, _absent


def main():
    root = ROOT
    check_timezone()

    # 子进程一律无缓冲输出：容器日志要走管道，缓冲会让日志"卡住不动"
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"

    # 写 PID 文件供自检判断"有没有人在调度"（见 PID_FILE 的说明）
    try:
        _fd = os.open(PID_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(_fd, "w", encoding="utf-8") as _f:
            _f.write(str(os.getpid()))
    except Exception as _e:
        _log(f"⚠️ PID 文件写入失败（不影响调度）: {_e}")

    _log(f"调度器启动 · 根目录 {root}")
    # 缺脚本的 job 在**启动时**筛一次并报一次（原因见 `_present_jobs` 的说明）。
    # 后续每轮循环只看筛过的表，不再为同一个静态缺失复读 ⚠️。
    _jobs, _absent = _present_jobs(root)
    if _absent:
        _log(f"ℹ️ 本部署没有这些脚本，已从调度表移除：{', '.join(_absent)}"
             f"（容器镜像按 .dockerignore 不含 agent/，属预期）")
    _log("jobs: " + ", ".join(_job_desc(n, iv) for n, _s, iv, _p in _jobs)
         + f" + {WEBUI[0]}(常驻)")

    procs = {}        # name -> Popen（只在跑着的 job 里有）
    started_at = {}   # name -> 本轮启动时刻（判 MAX_RUNTIME 用）
    next_at = {}      # name -> 下次触发时刻
    _missing_logged = set()   # 运行期才缺的脚本：每个名字只报一次
    _held_logged = set()      # 日历槽"到点但上一轮未结束"：每槽只记一次
    _now = time.time()
    for name, _script, interval, _persist in _jobs:
        # 三种首轮时刻，对齐 launchd 的三种语义：
        #   · RUN_AT_START（selfcheck/warm）—— RunAtLoad，启动立即跑
        #   · DAILY_AT（warm 若不在 RUN_AT_START 时）—— StartCalendarInterval
        #   · 其余 —— StartInterval，等一个间隔
        if name in RUN_AT_START:
            next_at[name] = _now
        elif name in DAILY_AT:
            next_at[name] = _next_daily(_now, *DAILY_AT[name])
        else:
            next_at[name] = _now + interval

    webui = _spawn(*WEBUI, root, env) if os.path.exists(
        os.path.join(root, WEBUI[1])) else None
    if webui is None:
        _log(f"⚠️ 未找到 {WEBUI[1]}，跳过 webui")
    else:
        _log(f"{WEBUI[0]} 已启动 pid={webui.pid}")
    _webui_backoff = WEBUI_BACKOFF_MIN
    _webui_started_at = time.time()

    stopping = [False]

    def _on_term(signum, _frame):
        stopping[0] = True
        _log(f"收到信号 {signum}，准备退出")

    signal.signal(signal.SIGTERM, _on_term)
    signal.signal(signal.SIGINT, _on_term)

    try:
        while not stopping[0]:
            _t = time.time()

            # ---- 定时 job ----
            for name, script, interval, _persist in _jobs:
                # ① 上一轮还在跑 → 跳过（复现 launchd 的"同 job 不并发"）
                _p = procs.get(name)
                if _p is not None:
                    if _p.poll() is None:
                        # 单轮超上限 → 杀掉。这是最后一道保险，正常情况下
                        # 各脚本自己的看门狗会先动手。
                        _lim = MAX_RUNTIME.get(name)
                        _started = started_at.get(name, _t)
                        if _lim and (_t - _started) > _lim:
                            _log(f"{name} 单轮已跑 {int(_t - _started)}s，"
                                 f"超过上限 {_lim}s → 终止")
                            _kill_group(_p, name)
                            procs.pop(name, None)
                            started_at.pop(name, None)
                            next_at[name] = _advance(name, interval, _t)
                            continue
                        if _t >= next_at[name]:
                            _hold = _held_next(name, interval, _t)
                            if _hold is None:
                                # 日历型：留待这一轮结束后补跑（见 _held_next）。
                                # 每个槽只记一次，否则每 5 分钟刷一条。
                                _slot = (name, time.strftime("%Y-%m-%d",
                                                             time.localtime(_t)))
                                if _slot not in _held_logged:
                                    _held_logged.add(_slot)
                                    _log(f"{name} 到点但上一轮未结束"
                                         f"（pid={_p.pid}）—— 记下待补，"
                                         f"本轮结束后立刻跑（对齐 launchd 的"
                                         f"合并延后语义）")
                            else:
                                _log(f"{name} 上一轮未结束（pid={_p.pid}），"
                                     f"本轮跳过 —— 慢轮吞掉了调度")
                                next_at[name] = _hold
                        continue
                    # 已结束：记退出码。⚠️ rc=0 也要打完成行（2026-12-31）：
                    # 原先成功轮零回执，`docker logs` 视角里"启动 400 行、
                    # 结果 0 行"——健康与看错地方不可分辨（12-31 调研 G3）。
                    _rc = _p.returncode
                    _st0 = started_at.get(name)
                    if _rc not in (0, None):
                        _log(f"{name} 退出 rc={_rc}")
                    else:
                        _dur = (int(_t - _st0) if _st0 else -1)
                        _log(f"{name} 完成 rc=0 用时 {_dur}s")
                    procs.pop(name, None)
                    started_at.pop(name, None)

                if _t < next_at[name]:
                    continue

                if not os.path.exists(os.path.join(root, script)):
                    # 启动时已在场的脚本**运行中消失**才算异常（被删/被
                    # checkout 掉），仍要让用户看见 —— 但只报一次：每分钟
                    # 复读同一条只会把日志刷满，问题本身不会因此更清楚。
                    if name not in _missing_logged:
                        _missing_logged.add(name)
                        _log(f"⚠️ {name}: {script} 运行中消失，本轮起跳过"
                             f"（只报这一次）")
                    next_at[name] = _advance(name, interval, _t)
                    continue
                try:
                    procs[name] = _spawn(name, script, root, env)
                    started_at[name] = _t
                    _log(f"{name} 启动 pid={procs[name].pid}")
                except Exception as _e:
                    _log(f"❌ {name} 启动失败: {type(_e).__name__}: {_e}")
                next_at[name] = _advance(name, interval, _t)

            # ---- webui 常驻 ----
            if webui is not None:
                if webui.poll() is not None:
                    _rc = webui.returncode
                    # ⚠️ 2026-12-17（复评 P2）：升级要发生在这条**主路径**上。
                    # 上一版只在 `_spawn` 抛异常时 *2，而"启动成功、1 秒后
                    # 自己退"（端口占用/配置错）是走这里的 —— 于是 120s 内
                    # 仍然 20 次 spawn、间隔恒 6s，退避等于没做。
                    _ran = time.time() - _webui_started_at
                    if _ran < WEBUI_STABLE_S:
                        _webui_backoff = min(WEBUI_BACKOFF_MAX,
                                             _webui_backoff * 2)
                    else:
                        _webui_backoff = WEBUI_BACKOFF_MIN
                    _log(f"{WEBUI[0]} 退出 rc={_rc}（存活 {int(_ran)}s），"
                         f"{_webui_backoff}s 后重启")
                    # 退避：pid 立刻失败通常意味着端口占用/配置错误，这类
                    # 问题不会在 5 秒内自愈，逐次拉长间隔
                    _wake = _t + _webui_backoff
                    while not stopping[0] and time.time() < _wake:
                        time.sleep(0.5)
                    if stopping[0]:
                        break
                    try:
                        webui = _spawn(*WEBUI, root, env)
                        _log(f"{WEBUI[0]} 已重启 pid={webui.pid}")
                        _webui_started_at = time.time()
                        # 不复位退避：要等它真活过 WEBUI_STABLE_S（见 else 分支）
                    except Exception as _e:
                        _log(f"❌ {WEBUI[0]} 重启失败: {_e}")
                        _webui_backoff = min(WEBUI_BACKOFF_MAX, _webui_backoff * 2)
                else:
                    # 只有**连续存活够久**才算稳定，才把退避复位
                    if time.time() - _webui_started_at >= WEBUI_STABLE_S:
                        _webui_backoff = WEBUI_BACKOFF_MIN

            time.sleep(_loop_sleep(next_at))
    finally:
        try:
            os.unlink(PID_FILE)
        except OSError:
            pass
        _log("正在停止所有子进程…")
        for _name, _p in list(procs.items()):
            _kill_group(_p, _name)
        if webui is not None:
            _kill_group(webui, WEBUI[0])
        _log("已退出")


if __name__ == "__main__":
    main()
