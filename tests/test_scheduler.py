#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""容器调度器（src/scheduler.py）的单元测试。

## 为什么这个文件是必要的

`scheduler.py` 是容器部署的**唯一调度者** —— 它挂了就一行推送都不会发。
而它实现的是 launchd 的两条隐式语义（同 job 不并发、常驻进程要退避重启），
这两条如果写错，**不会崩溃、只会静默地少推或狂推**。那正是最难发现的形态。

所以这里测的不是"函数返回值"，是**行为契约**：
  · 上一轮没结束 → 本轮跳过，且下一轮不会补跑两次
  · webui 挂了 → 重启，且间隔逐次拉长（不能每 5 秒刷一次日志）
  · 时区不对 → **拒绝启动**（UTC 下能跑但全错，比启动失败难查）

## 测试策略

真起子进程太慢也太脆（要 300 秒）。这里把 `_spawn` / `time.sleep` 换成桩，
直接驱动主循环若干轮，用**假时钟**控制时间推进 —— 这样"300 秒后触发"
在毫秒内可测，而且断言的是调度逻辑本身，不是子进程行为。
"""
import atexit
import os
import shutil
import sys
import re
import tempfile
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
# 沙箱纪律：直接单跑时也把 MW_DIR 指到临时目录，别让 paths/selfcheck 的
# 模块级常量落在生产根上（run_all.sh 会另建沙箱，这里只兜单跑）。
if "MW_DIR" not in os.environ:
    os.environ["MW_DIR"] = tempfile.mkdtemp(prefix="mw_tsched_")
    atexit.register(shutil.rmtree, os.environ["MW_DIR"], ignore_errors=True)

sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "src"))

import scheduler as S  # noqa: E402

_ok = [0]
_skipped = []


def check(cond, msg):
    if cond:
        _ok[0] += 1
        return
    print(f"  ❌ {msg}")
    raise SystemExit(1)


# ---------------------------------------------------------------- 时区
#
# ⚠️ 这条是本次容器化里最容易漏、后果最静默的一项：容器默认 UTC。
# 设成 UTC 时程序**能启动、能跑**，只是所有时段判断偏 8 小时
# （盘中不推、半夜推）。所以它必须是 fail-fast，不是 warning。
def _tz_offset():
    return -time.timezone if not time.daylight else -time.altzone


_orig_tz = os.environ.get("TZ")
try:
    # ① 北京时间 → 放行（不抛）
    os.environ["TZ"] = "Asia/Shanghai"
    time.tzset()
    try:
        S.check_timezone()
        _ok[0] += 1
    except SystemExit:
        check(False, "TZ=Asia/Shanghai 应放行，实际被拒绝")

    # ② UTC → 必须拒绝（exit 2）
    os.environ["TZ"] = "UTC"
    time.tzset()
    _rc = None
    try:
        S.check_timezone()
    except SystemExit as _e:
        _rc = _e.code
    check(_rc == 2, f"TZ=UTC 必须拒绝启动（exit 2），实得 {_rc!r}")

    # ③ 偏移 +9 → 同样拒绝（不能只认字符串 "Asia/Shanghai"，
    #    要按**实际偏移**判 —— 否则 TZ=Japan 会被放行，而它偏 1 小时）
    os.environ["TZ"] = "Asia/Tokyo"
    time.tzset()
    if _tz_offset() == 9 * 3600:
        _rc = None
        try:
            S.check_timezone()
        except SystemExit as _e:
            _rc = _e.code
        check(_rc == 2, "UTC+9 必须拒绝 —— 判据要看实际偏移，不是时区名")
finally:
    if _orig_tz is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = _orig_tz
    time.tzset()


# ---------------------------------------------------------------- job 表
#
# 间隔必须与 plist 一致。collect 与 analyze 尤其必须同间隔 ——
# analyze 读 collect 写的快照，节拍不一致会让"数据滞后一轮"，
# 而这是最难查的一类问题（推送内容看着正常，其实用的是上一轮数据）。
_iv = {n: iv for n, _s, iv, _p in S.JOBS}
check(_iv.get("collect") == 300, f"collect 间隔应为 300s，实得 {_iv.get('collect')}")
check(_iv.get("watch") == 300, f"watch 间隔应为 300s，实得 {_iv.get('watch')}")
check(_iv["collect"] == _iv["watch"],
      "collect 与 watch 必须同间隔（analyze 读 collect 写的快照，"
      "节拍不同会让数据滞后一轮）")
check(_iv.get("agent") == 3600, f"agent 间隔应为 3600s，实得 {_iv.get('agent')}")
check(_iv.get("selfcheck") == 86400,
      f"selfcheck 间隔应为 86400s，实得 {_iv.get('selfcheck')}")

# 每个 job 都必须有单轮上限，否则一个卡死的轮次会永久占住该 job 的位置。
#
# ⚠️ 上限与间隔的正确关系取决于该 job 的**语义**，不能一刀切：
#   · collect / watch —— 间隔 300s，脚本自己只有内部请求超时（curl -m），
#     没有"整轮"看门狗。上限必须**远大于**间隔（一轮正常十几秒，
#     给到分钟级），否则会打断正在正常工作的轮次。
#   · agent —— 间隔 3600s，但 `agent/run.py` **自己有 1800s 看门狗**。
#     这里只是"连它那个都没生效"的兜底，所以 2400s 是对的：
#     刚好比脚本自己的 1800s 宽一点，又远小于 3600s 的间隔。
#     硬套"间隔 × 1.5"会逼我们把上限抬到 5400s —— 那等于**关掉**这层保险。
_SHORT_CYCLE = {"collect", "watch"}
for _n, _s, _iv2, _p in S.JOBS:
    check(_n in S.MAX_RUNTIME,
          f"{_n} 缺 MAX_RUNTIME —— 卡死的轮次会永久占住该 job 位置")
    if _n in _SHORT_CYCLE:
        check(S.MAX_RUNTIME[_n] > _iv2 * 1.5,
              f"{_n} 的 MAX_RUNTIME({S.MAX_RUNTIME[_n]}s) 太小 —— "
              f"不该短于其调度间隔的 1.5 倍，否则会打断正常慢轮")
    else:
        # 自带看门狗的 job：兜底必须比它自己的超时宽，且短于调度间隔
        check(S.MAX_RUNTIME[_n] < _iv2,
              f"{_n} 的 MAX_RUNTIME({S.MAX_RUNTIME[_n]}s) 不该超过调度间隔"
              f"({_iv2}s) —— 那样这层保险永远不会先触发")
        check(S.MAX_RUNTIME[_n] >= 1800,
              f"{_n} 的 MAX_RUNTIME({S.MAX_RUNTIME[_n]}s) 比脚本自己的"
              f"看门狗(1800s)还短 —— 会抢在正常收尾之前动手")


# ---------------------------------------------------------------- 日历型任务（warm）
#
# warm 是唯一的**日历型**任务：生产 launchd 用 StartCalendarInterval
# 08:30（开盘前把成分股缓存刷好）。容器里若只写 86400 的 interval，
# 触发时刻就从**启动时刻**起算 —— 晚上 20:00 起的容器永远在 20:00
# 预热，自检 08:4x 读到的仍是旧状态，[预热任务] 判据形同虚设。
_warm = [j for j in S.JOBS if j[0] == "warm"]
check(len(_warm) == 1,
      "JOBS 里必须恰有一个 warm 任务（容器里没人跑 warm，两个交易日后 "
      "[预热任务] 恒红、[成分股缓存] 空缓存 ❌）")
check(_warm[0][1] == "tools/warm_members.py",
      f"warm 脚本路径不对：{_warm[0][1]}")
check(os.path.exists(os.path.join(os.path.dirname(_HERE), _warm[0][1])),
      "warm 脚本不存在 —— _present_jobs 启动时会把它筛掉，等于没加")
check(S.DAILY_AT.get("warm") == (8, 30),
      "warm 必须 08:30 触发（与 conf/launchd.example.plist 的 "
      f"StartCalendarInterval 一致），实得 {S.DAILY_AT.get('warm')}")
check("warm" in S.RUN_AT_START,
      "warm 必须启动先跑一轮（全新卷立即开始填缓存，warm 自身幂等）")
check("selfcheck" in S.RUN_AT_START, "selfcheck 的 RunAtLoad 语义要保留")
for _n2 in ("collect", "watch", "agent"):
    check(_n2 not in S.RUN_AT_START,
          f"{_n2} 不该首轮即跑（launchd RunAtLoad=false，等一个间隔）")
_job_names = {n for n, _s, _i, _p in S.JOBS}
check(set(S.DAILY_AT) <= _job_names, "DAILY_AT 里有 JOBS 中不存在的孤儿")
check(set(S.RUN_AT_START) <= _job_names, "RUN_AT_START 里有 JOBS 中不存在的孤儿")


def _lt(y, mo, d, hh, mi, ss=0):
    return time.mktime((y, mo, d, hh, mi, ss, 0, 0, -1))


# _next_daily 的墙钟算术（构造值直测 —— 判据与取值分离，纯函数）
check(S._next_daily(_lt(2026, 12, 8, 7, 0), 8, 30) == _lt(2026, 12, 8, 8, 30),
      "07:00 → 当天 08:30（开盘前必须当天触发）")
check(S._next_daily(_lt(2026, 12, 8, 9, 0), 8, 30) == _lt(2026, 12, 9, 8, 30),
      "09:00 → 次日 08:30（错过就等明天，不补跑）")
check(S._next_daily(_lt(2026, 12, 8, 8, 30), 8, 30) == _lt(2026, 12, 9, 8, 30),
      "恰好 08:30:00 → 次日（严格晚于，避免同一时刻反复重触发）")
check(S._next_daily(_lt(2026, 12, 8, 8, 29, 59), 8, 30) ==
      _lt(2026, 12, 8, 8, 30), "08:29:59 → 当天 08:30")
check(S._next_daily(_lt(2026, 12, 31, 9, 0), 8, 30) == _lt(2027, 1, 1, 8, 30),
      "跨年边界 12-31 09:00 → 01-01 08:30")
check(S._advance("warm", 86400, _lt(2026, 12, 8, 9, 0)) ==
      _lt(2026, 12, 9, 8, 30),
      "_advance 对日历型任务必须走墙钟，不是 now+86400")
check(S._advance("collect", 300, _lt(2026, 12, 8, 9, 0)) ==
      _lt(2026, 12, 8, 9, 5),
      "_advance 对 interval 型任务必须是 now+interval")

# 源码接线：主循环**四处**「下次触发」都必须走 _advance —— 留一处写死
# `_t + interval`，日历型任务就会被它覆盖成「启动时刻 + 86400」。
_src_sched = open(os.path.join(os.path.dirname(_HERE), "src", "scheduler.py"),
                  encoding="utf-8").read()
check("next_at[name] = _t + interval" not in _src_sched,
      "还有写死的 _t + interval —— 日历型任务会被它覆盖")
# 2026-12-15：慢轮跳过那处改走 `_held_next`（日历型不推进、留待补跑），
# 其余三处仍直接 `_advance`。判据分开钉：三处直调 + 一处经 _held_next，
# 且 _held_next 内部对间隔型仍回到 _advance（不是自己写 _t + interval）。
check(_src_sched.count("_advance(name, interval, _t)") == 3,
      "主循环其余三处下次触发（超时杀/缺脚本/启动后）都要走 _advance")
_held_body = _src_sched.split("def _held_next")[1].split("\ndef ")[0]
check("return _advance(name, interval, t)" in _held_body,
      "_held_next 对间隔型必须回落到 _advance（别自己写 _t + interval）")
check("if name in RUN_AT_START:" in _src_sched
      and "elif name in DAILY_AT:" in _src_sched,
      "首轮时刻初始化没接 RUN_AT_START / DAILY_AT")
check('_log("jobs: " + ", ".join(_job_desc(n, iv) for n, _s, iv, _p in _jobs)'
      in _src_sched,
      "启动日志没走 _job_desc（日历型任务会显示成误导性的 86400s）")
check(S._job_desc("warm", 86400) == "warm/每天08:30",
      f"日历型任务的日志描述不对：{S._job_desc('warm', 86400)}")
# ⚠️ 2026-12-24：selfcheck 也必须是日历型。它原先只有 `RUN_AT_START` +
# 86400 间隔 → 触发时刻**锚在容器启动那一刻**（实测 12-19 部署 20:07、
# 12-23 部署 20:10，自检就永远 20:11 跑），而 `[数据存活/回退链]` 的判据
# 是「同一小时内有没有成功取数」—— 盘外跑只会记「非盘中，本轮跳过」，
# 等于这条存活检查从上线起没真正执行过一次。槽必须落在**连续竞价时段**。
_sc_slot = S.DAILY_AT.get("selfcheck")
check(_sc_slot is not None,
      "selfcheck 没有日历槽 —— 触发时刻会锚在容器启动那一刻，盘外跑等于"
      "存活检查从不执行")
if _sc_slot:
    _sm = int(_sc_slot[0]) * 60 + int(_sc_slot[1])
    check(9 * 60 + 30 <= _sm < 11 * 60 + 30 or 13 * 60 <= _sm < 15 * 60,
          f"selfcheck 的槽 {_sc_slot[0]:02d}:{_sc_slot[1]:02d} 不在连续竞价时段内"
          " —— [数据存活/回退链] 又会判「非盘中，本轮跳过」")
    check(S._job_desc("selfcheck", 86400) == f"selfcheck/每天{_sc_slot[0]:02d}:{_sc_slot[1]:02d}",
          f"selfcheck 的日志描述不对：{S._job_desc('selfcheck', 86400)}")
    check(S._held_next("selfcheck", 86400, 1798000000.0) is None,
          "selfcheck 槽撞上慢轮时必须保持到期（补跑），不能推到明天")
check(S._job_desc("collect", 300) == "collect/300s",
      f"interval 型任务的日志描述不对：{S._job_desc('collect', 300)}")


# ---------------------------------------------------------------- 主循环驱动
#
# ⚠️ 2026-12-08 Codex 评审 P1 声称：warm 运行跨过 08:30、在结束时会被
# 「直接越过 next_at 再 spawn」，同一天跑第二轮（其结论来自简化状态机
# 转写，未驱动真实循环）。这里用**假时钟 + 桩 _spawn** 驱动真正的
# main() 循环，把 08:30 前后的触发次数钉成可复现判据：
#   · 场景 A（07:59 启动、单轮 90s）：RunAtLoad 一轮 + 08:30 日历槽
#     一轮 —— 恰好 2 次，之后（到 08:40）不再触发；
#   · 场景 B（08:29 启动、首轮跨过 08:30）：08:30 槽被「慢轮跳过」
#     吞掉且**不补跑** —— 恰好 1 次。若评审所述缺陷存在，这里会是 2。
import datetime as _dtm


class _FakeTimeMod:
    """只替换 time()/sleep()，其余委托真实 time（_next_daily 要用）。"""

    def __init__(self, start, until):
        self.now = start
        self.until = until
        self.on_stop = None

    def time(self):
        return self.now

    def sleep(self, d):
        try:
            d = float(d)
        except (TypeError, ValueError):
            d = 1.0
        self.now += max(0.01, d)
        if self.on_stop is not None and self.now >= self.until:
            _cb, self.on_stop = self.on_stop, None
            _cb()

    def localtime(self, *a):
        return time.localtime(*a)

    def mktime(self, *a):
        return time.mktime(*a)

    def strftime(self, *a):
        return time.strftime(*a)


class _FakeSignal:
    SIGTERM = 15
    SIGINT = 2

    def __init__(self):
        self.handlers = {}

    def signal(self, sig, h):
        self.handlers[sig] = h


def _drive(start_hm, until_hm, run_seconds=90, jobs=None):
    """在假时钟上从 start_hm 驱动 main() 到 until_hm，返回 warm 的
    触发时刻列表（unix ts）。不触碰生产 state（PID_FILE 重定向）。"""
    _start = _dtm.datetime(2026, 12, 8, *start_hm).timestamp()
    _until = _dtm.datetime(2026, 12, 8, *until_hm).timestamp()
    _spawns = []
    FT = _FakeTimeMod(_start, _until)

    class _P:
        def __init__(self, end):
            self.end = end
            self.returncode = None
            self.pid = -1

        def poll(self):
            if FT.now >= self.end:
                self.returncode = 0
                return 0
            return None

    _sig = _FakeSignal()
    _saved = {}

    def _patch(attr, val):
        _saved[attr] = getattr(S, attr)
        setattr(S, attr, val)

    try:
        _pidf = os.path.join(os.environ["MW_DIR"], "sched_test.pid")
        os.makedirs(os.path.dirname(_pidf), exist_ok=True)
        _patch("time", FT)
        _patch("signal", _sig)
        _patch("JOBS", jobs or [("warm", "tools/warm_members.py", 86400, False)])
        _patch("WEBUI", ("webui", "src/__no_such_webui__.py"))
        _patch("check_timezone", lambda: None)
        _patch("_kill_group", lambda *a, **k: None)
        _patch("PID_FILE", _pidf)

        def _fake_spawn(name, script, root, env):
            _spawns.append(FT.now)
            return _P(FT.now + run_seconds)

        _patch("_spawn", _fake_spawn)
        FT.on_stop = lambda: _sig.handlers[15](15, None)
        S.main()
    finally:
        for _k, _v in _saved.items():
            setattr(S, _k, _v)
    return _spawns


def _hm8(hh, mm):
    return _dtm.datetime(2026, 12, 8, hh, mm).timestamp()


_sp_a = _drive((7, 59), (8, 40))
check(len(_sp_a) == 2,
      f"07:59 启动应恰好触发 2 次（RunAtLoad + 08:30 日历槽），"
      f"实得 {len(_sp_a)} 次：{_sp_a}")
check(abs(_sp_a[1] - _hm8(8, 30)) <= 1.5,
      f"第二次触发必须落在 08:30 日历槽（实得偏差 "
      f"{_sp_a[1] - _hm8(8, 30):.1f}s）")
# ⚠️ 2026-12-15：这条期望**反过来了**，是有意的行为变更。
#
# 原判据（2026-12-08 按 Codex 评审的结论写）：日历槽撞上在跑的一轮 → 跳过、
# 推到次日，同一天不跑第二次。但那是把「重复执行」当成主要威胁 —— 而
# `warm` 的槽在 08:30，跳过它的代价是**当天开盘前完全不预热**：成分股缓存
# 冷启动，`[成分股缓存]` 随后判 dead 也是这么来的（慢轮上限 3000s，撞上
# 的概率不低）。
#
# 现在改成「合并延后」：槽到点时上一轮还在跑 → **保持到期**，等它结束立刻
# 补跑（`_held_next`）。同一天两次执行的价值不对等：一次预热 vs 一次没有。
# 间隔型 job（collect/analyze）**不受影响** —— 它们照常推进，否则会在慢轮
# 结束后立刻连跑一轮，把 300s 节拍打成 0s（见下面场景 D）。
_sp_b = _drive((8, 29), (8, 35))
check(len(_sp_b) == 2,
      f"08:29 启动（首轮跨过 08:30）现在应跑 **2** 次 —— RunAtLoad 一轮 + "
      f"慢轮结束后补的日历槽。实得 {len(_sp_b)} 次：{_sp_b}"
      f"（若仍为 1，说明补跑逻辑没接上；若为 2 但第二次不在 08:30 之后、"
      f"在首轮结束之前，说明补跑变成了并发）")
check(len(_sp_b) == 2 and _sp_b[1] >= _sp_b[0] + 89,
      f"补跑必须发生在首轮**结束之后**（不能并发起第二个），实得间隔 "
      f"{(_sp_b[1] - _sp_b[0]) if len(_sp_b) > 1 else 'n/a'}s")
# 场景 C —— 反例的另一面（第二轮评审复核点）：首轮在 08:30 **槽位之前**
# （或恰好 tick 时）已结束 → 日历槽**照常触发**。这不是缺陷：launchd 里
# RunAtLoad 轮 + StartCalendarInterval 轮本就是两次；跳过只发生在「槽位
# tick 那一刻还在跑」（场景 B）。判定以 tick 为粒度（≤1s）。
_sp_c = _drive((8, 29), (8, 35), run_seconds=60)
check(len(_sp_c) == 2 and abs(_sp_c[1] - _hm8(8, 30)) <= 1.5,
      f"08:29 启动、首轮 60s 在 08:30 前结束 → 应跑 2 次"
      f"（RunAtLoad + 日历槽，与 launchd 一致），实得 {len(_sp_c)}：{_sp_c}")


# 场景 D —— 间隔型 job 撞上慢轮：**不连跑**（这是场景 B 的对照组）。
# 若把同一套"保持到期"用到 interval 上，慢轮一结束就会立刻再起一轮，
# 300s 节拍打成 0s，日志里立刻出现"慢轮吞掉了调度"的假信号。
# 场景 E —— selfcheck 走日历槽而不是"启动时刻 + 24h"（2026-12-24）。
# 凌晨启动的容器若按间隔语义，下次自检要到次日凌晨；改成日历槽后当天
# 上午的连续竞价时段就该再跑一次。
_sp_e = _drive((1, 30), (11, 0),
               jobs=[("selfcheck", "src/selfcheck.py", 86400, False)])
check(len(_sp_e) == 2,
      f"selfcheck 应触发 2 次（启动即跑 + 上午日历槽），实得 {len(_sp_e)}：{_sp_e}"
      f"（若为 1，说明 selfcheck 又变回了间隔型）")
if len(_sp_e) == 2:
    _sc_at = S.DAILY_AT.get("selfcheck") or (10, 35)
    check(abs(_sp_e[1] - _hm8(*_sc_at)) <= 1.5,
          f"selfcheck 第二个槽必须落在 {_sc_at[0]:02d}:{_sc_at[1]:02d}，实得偏差 "
          f"{_sp_e[1] - _hm8(*_sc_at):.1f}s")

_sp_d = _drive((8, 29), (8, 55), run_seconds=400,
               jobs=[("collect", "src/collect.py", 300, False)])
# 每轮 400s > 节拍 300s → 每次到点都在跑，于是自然地"隔一拍跑一次"
# （08:34→08:44→08:54，间隔 600s）。这里要钉的不是次数，是**没有连跑**。
check(len(_sp_d) >= 2,
      f"collect 在 26 分钟窗口里应至少跑 2 次，实得 {len(_sp_d)}：{_sp_d}")
for _i in range(1, len(_sp_d)):
    _gap_d = _sp_d[_i] - _sp_d[_i - 1]
    check(_gap_d >= 299,
          f"第 {_i} 次与上一次 collect 间隔 {_gap_d:.1f}s < 300s —— "
          f"慢轮结束后连跑了，节拍被打乱：{_sp_d}")

# ---------------------------------------------------------------- XPC 注入
#
# ⚠️ P0（迁移方案 v0.3 G1）：selfcheck 的 `_push_context` 与 agent 的
# `_prod_push_context` 都是**白名单**闸门。容器里没有 launchd，
# XPC_SERVICE_NAME 天然不存在 → 闸门恒判非生产 → rc=1 的 webhook 告警、
# agent 的摘要推送**全部静默不发**（日志只有一行 not_prod）。
# 「容器部署就是生产」→ 调度器按 job 注入与 launchd 相同的值；
# 白名单设计本身不动（终端手工跑依旧不推）。
#
# ⚠️ 2026-12-08 评审 P1（安全）：注入**只能发生在容器里**。launchd 主机
# 上手工/cron 启动调度器若不设防，selfcheck/agent 会把手工运行当成
# 生产语境（agent 真推摘要）。开关是容器自证（MW_CONTAINER=1 或
# dockerenv/containerenv 标记），见 `_container_context`。
check(S._container_context({"MW_CONTAINER": "1"}) is True,
      "MW_CONTAINER=1 必须判定为容器环境（注入开关）")
check(S._container_context({"MW_CONTAINER": "0"})
      == (os.path.exists("/.dockerenv")
          or os.path.exists("/run/.containerenv")),
      "MW_CONTAINER 非 1 时只认运行时标记文件（构造 env 验证分支）")

_base_env = {"PATH": "/usr/bin"}
# —— 非容器（launchd 主机手工跑调度器）：绝不注入 ——
_orig_ctx = S.CONTAINER_CTX
S.CONTAINER_CTX = False
try:
    check(S._job_env("selfcheck", _base_env) is _base_env,
          "非容器环境下 selfcheck 不得带 XPC —— 手工启动调度器不能把"
          "自检变成生产语境")
    check(S._job_env("agent", _base_env) is _base_env,
          "非容器环境下 agent 不得带 XPC —— 否则手工跑会真推摘要")
finally:
    S.CONTAINER_CTX = _orig_ctx

# —— 容器内：按 job 注入 ——
S.CONTAINER_CTX = True
try:
    check(S._job_env("collect", _base_env) is _base_env,
          "非推送 job 必须原样返回共享 env（不能凭空带 XPC）")
    check("XPC_SERVICE_NAME" not in _base_env,
          "_job_env 不得原地修改共享 env —— 否则所有 job 都染上推送语境")
    _e_sc = S._job_env("selfcheck", _base_env)
    check(_e_sc.get("XPC_SERVICE_NAME") == S.XPC_BY_JOB["selfcheck"],
          "selfcheck 子进程没拿到注入的 XPC_SERVICE_NAME")
    check(_e_sc is not _base_env and _e_sc.get("PATH") == "/usr/bin",
          "注入必须是「复制 + 加键」，共享环境变量不能丢")
    check(S._job_env("agent", _base_env).get("XPC_SERVICE_NAME")
          == "com.mison.marketagent",
          "agent 闸门是精确比较，注入值必须恰为 com.mison.marketagent")
finally:
    S.CONTAINER_CTX = _orig_ctx
check(set(S.XPC_BY_JOB) <= {"selfcheck", "agent"},
      "XPC 只该注入有推送闸门的 job（collect/watch 带上它会骗过判据）")
check("env=_job_env(name, env)" in _src_sched,
      "_spawn 没用 _job_env —— 注入写了但没接进子进程")
check("if not _xpc or not CONTAINER_CTX:" in _src_sched,
      "注入没有容器语境闸门 —— 手工启动调度器会把自检/agent 变成生产语境")
check("MW_CONTAINER=1" in open(
    os.path.join(os.path.dirname(_HERE), "Dockerfile"),
    encoding="utf-8").read(),
    "Dockerfile 没设 MW_CONTAINER=1 —— 镜像里的调度器不会注入推送语境，"
    "容器告警/摘要会静默不发")

# 与真实闸门对表：注入值必须被 selfcheck._push_context 认账（返回元组）
import selfcheck as _SF  # noqa: E402
check(_SF._push_context({"XPC_SERVICE_NAME": S.XPC_BY_JOB["selfcheck"]})[0] is True,
      "selfcheck 闸门不认调度器注入的 XPC 值 —— 容器里告警会被静默吞掉")
check(_SF._push_context({"XPC_SERVICE_NAME": "com.mison.marketcollect"})[0]
      is False,
      "闸门必须仍然拒绝非白名单值（注入不是放宽白名单）")

# agent 的闸门在 agent/src/mw_agent/__main__.py（CI 不克隆 agent/，
# 缺席记 SKIP 不静默）
_agent_py = os.path.join(os.path.dirname(_HERE), "agent", "src", "mw_agent",
                         "__main__.py")
try:
    _agent_src = open(_agent_py, encoding="utf-8").read()
except OSError:
    _skipped.append("agent-XPC-注入值对表 (agent/ not cloned)")
else:
    check('"com.mison.marketagent"' in _agent_src,
          "agent 闸门的精确值变了 —— 调度器注入值要同步")


# ---------------------------------------------------------------- 退避
check(S.WEBUI_BACKOFF_MIN >= 1, "退避下限不能是 0（会变成忙等）")
check(S.WEBUI_BACKOFF_MAX > S.WEBUI_BACKOFF_MIN,
      "退避上限必须大于下限，否则没有退避")
check(S.WEBUI_BACKOFF_MAX <= 3600,
      "退避上限超过 1 小时没有意义 —— 那已经不是退避，是放弃")

# ---------------------------------------------------------------- 时区常量
check(S.EXPLICIT_TZ == "Asia/Shanghai",
      "建议时区必须用 IANA 名 Asia/Shanghai —— "
      "`CST` 在 macOS 上能用，但在 Linux/glibc 下有歧义（可能是美国中部时间）")



# ---------------------------------------------------------------- 记忆长度契约
#
# ⚠️⚠️ 这条判据守的是一个**真实发生过、长期丢数据**的缺陷形态：
# 工具 schema 的 `maxLength` 与函数体里的截断阈值必须**一致地**设置 ——
# schema 卡在 600、函数体也写 600 时，schema 先在进入函数体之前把超长输入
# 拒掉，函数体里那行 `if len(text) > 600: text = text[:597]+"…"` 是
# **永远执行不到的死代码**。
#
# 后果不是"少截了几个字"，而是：模型写长了 → 整条被拒 → 重写 → 重写的
# 那条通常丢掉「明日观察点」→ 次日「昨日判断验证」段无料可验。
# `[实测]` 2026-11-19 复核 7 次历史会话，**9 次**提交超 600、全部被拒；
# 2026-11-18 那轮重写没来得及发出，`memory.md` 至今缺一整天。
def _check_memory_contract():
    _p = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "agent", "src", "mw_agent", "__main__.py")
    try:
        _src = open(_p, encoding="utf-8").read()
    except OSError:
        #2026-11-21: must NOT silently return. The old code returned here while
        #the file still printed ALL PASS, so the memory-600-char contract was never
        #verified on CI (agent/ not cloned) yet counted as PASS.
        _skipped.append("memory-600-contract (agent/ not cloned)")
        return
    import re as _re_mc
    # schema：append_memory 的 text.maxLength
    _m1 = _re_mc.search(
        r'"text":\s*\{[^}]*"maxLength":\s*(\d+)[^}]*"description":\s*"记忆正文', _src)
    # 函数体：if len(text) > N: text = text[:M] + "…"
    _m2 = _re_mc.search(r"if len\(text\)\s*>\s*(\d+):\s*\n\s*text = text\[:(\d+)\]", _src)
    if not (_m1 and _m2):
        check(False, "找不到 append_memory 的 schema 上限或截断阈值 —— "
                     "判据失效（改了写法请同步更新本测试）")
    _schema = int(_m1.group(1))
    _cut, _keep = int(_m2.group(1)), int(_m2.group(2))
    check(_schema > _cut,
          f"append_memory 的 schema maxLength({_schema}) 必须**大于**函数体截断阈值"
          f"({_cut}) —— 否则 schema 会先拒掉超长输入，"
          f"函数体里的截断分支是永远执行不到的死代码")
    check(_keep < _cut,
          f"截断保留长度({_keep}) 必须小于阈值({_cut})，否则加不下省略号")


_check_memory_contract()

# ---------- 慢轮挡住日历型 job 时，主循环不许空转（2026-12-16 评审 P2）----------
# `_held_next` 让 `next_at` 停在过去；若睡眠仍取 `min(next_at-now)` 并用
# `max(0.05, …)` 兜底，就会变成 20Hz 空转，最长可持续一整轮（3000s）。
_now = 1000.0
check(S._loop_sleep({"warm": _now - 30, "collect": _now + 120}, now=_now) == 0.5,
      "过去值（= 被挡住）应给 0.5s 复查间隔，不能掉到 0.05s 空转")
check(S._loop_sleep({"collect": _now + 0.2}, now=_now) == 0.5,
      "近期该跑的上限也不小于 0.5s（避免抖动）")
check(abs(S._loop_sleep({"collect": _now + 0.9}, now=_now) - 0.9) < 1e-6,
      "0.5~1s 之间按实际等待值（浮点比较留容差）")
check(S._loop_sleep({"collect": _now + 300}, now=_now) == 1.0,
      "远期的封顶 1s（保持原有语义）")
check(S._loop_sleep({}, now=_now) == 1.0, "空表也要给 1s，不能除零或 None")

#2026-11-21: with any skipped item we must NOT print ALL PASS -- run_all
#judges by the last-line marker and PASS would claim it was verified.
_sep = chr(65307)
if _skipped:
 _todo = _sep.join(_skipped)
 print(f"SKIP (容器调度器 {_ok[0]}项已验 / {len(_skipped)}项未验证: {_todo})")
else:
 # ---------- 慢轮挡住日历型 job 时，主循环不许空转（2026-12-16 评审 P2）----------
 # `_held_next` 让 `next_at` 停在过去；若睡眠仍取 `min(next_at-now)` 并用
 # `max(0.05, …)` 兜底，就会变成 20Hz 空转，最长可持续一整轮（3000s）。
 check(S._loop_sleep({"warm": 1000.0 - 30, "collect": 1000.0 + 120},
                     now=1000.0) == 0.5,
       "过去值（= 被挡住）应给 0.5s 复查间隔，不能掉到 0.05s 空转")
 check(S._loop_sleep({"collect": 1000.0 + 0.2}, now=1000.0) == 0.5,
       "近期该跑的上限也不小于 0.5s（避免抖动）")
 check(abs(S._loop_sleep({"collect": 1000.0 + 0.9}, now=1000.0) - 0.9) < 1e-6,
       "0.5~1s 之间按实际等待值（浮点比较留容差）")
 check(S._loop_sleep({"collect": 1000.0 + 300}, now=1000.0) == 1.0,
       "远期的封顶 1s（保持原有语义）")
 check(S._loop_sleep({}, now=1000.0) == 1.0, "空表也要给 1s，不能除零或 None")
 # ⚠️ 2026-12-16：agent 的超时从 1800 上调到 2700，`MAX_RUNTIME(agent)` 必须
# 跟着**严格大于**它 —— 否则先杀人的是调度器，而它只会记「超过 MAX_RUNTIME」，
# 看不出卡在哪个阶段（run.py 那一档能记「超时」并回滚当日标记）。
_ROOT = os.path.dirname(_HERE)
_agv = open(os.path.join(_ROOT, "agent", "run.py"), encoding="utf-8").read()
_mo = re.search(r"^AGENT_TIMEOUT_S\s*=\s*(\d+)", _agv, re.M)
check(_mo is not None, "agent/run.py 里没找到 AGENT_TIMEOUT_S")
check(S.MAX_RUNTIME["agent"] > int(_mo.group(1)),
      f"MAX_RUNTIME(agent)={S.MAX_RUNTIME['agent']} 必须大于 run.py 的 "
      f"{_mo.group(1)}s（先由 run.py 杀，才留得下阶段信息）")
print(f"ALL PASS (容器调度器 {_ok[0]}个断言)")
