#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""`[调度器配置]` 的判据必须真的能红（2026-12-20 新增，容器形态）。

## 背景

容器是**现在唯一的生产形态**，launchd 不存在 → `[定时任务]` 整段记
「不适用」。「脚本在不在 / 该有的 job 在不在 / 节拍对不对」这些判据在
生产上**从来没跑过**。故障形态很安静：`JOBS` 指向不存在的脚本 →
scheduler 每轮 spawn 一个立即 exit≠0 的 python，只有 `logs/<name>.err`
里一行 traceback；`warm` 这种没有新鲜度判据的 job 更是彻底无声。

## 本文件锁住什么

① 干净的仓库 → 判据返回空（不误报）；
② 脚本不存在 → 点名「脚本不存在 <path>」；
③ 必需的 job 被删 → 点名「JOBS 里没有 X job」；
④ 节拍不对 → 点名「调度间隔 30s，应为 300s」；
⑤ 死配置（DAILY_AT / RUN_AT_START 指向不存在的 job）→ 点名；
⑥ 缺 MAX_RUNTIME → 点名；
⑦ 空 JOBS → 点名。
"""
import atexit
import os
import shutil
import sys
import tempfile

if "MW_DIR" not in os.environ:
    _td = tempfile.mkdtemp(prefix="mw_t_sched_")
    os.environ["MW_DIR"] = _td
    atexit.register(shutil.rmtree, _td, ignore_errors=True)

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "src"))

import scheduler as S  # noqa: E402
import selfcheck as SC  # noqa: E402

_ok = 0


def check(cond, msg):
    global _ok
    if cond:
        _ok += 1
    else:
        print(f"  ❌ {msg}")
        sys.exit(1)


_orig = (list(S.JOBS), dict(S.DAILY_AT), set(S.RUN_AT_START), dict(S.MAX_RUNTIME))
try:
    # ① 干净仓库：不误报
    _p = SC._sched_jobs_problems(root=_ROOT)
    check(_p == [], f"干净仓库被误报：{_p}")

    # ② 脚本不存在
    S.JOBS = [(r if r[0] != "watch" else ("watch", "src/analyze_typo.py", 300, False))
              for r in _orig[0]]
    _p = SC._sched_jobs_problems(root=_ROOT)
    check(any("脚本不存在 src/analyze_typo.py" in x for x in _p),
          f"脚本不存在没被点名：{_p}")

    # ③ 必需的 job 被删
    S.JOBS = [r for r in _orig[0] if r[0] != "collect"]
    _p = SC._sched_jobs_problems(root=_ROOT)
    check(any("没有 collect job" in x for x in _p),
          f"缺失的必需 job 没被点名：{_p}")

    # ④ 节拍不对
    S.JOBS = [(r if r[0] != "watch" else ("watch", "src/analyze.py", 30, False))
              for r in _orig[0]]
    _p = SC._sched_jobs_problems(root=_ROOT)
    check(any("调度间隔 30s，应为 300s" in x for x in _p),
          f"错误节拍没被点名：{_p}")

    # ⑤ 死配置：DAILY_AT / RUN_AT_START 指向不存在的 job
    S.JOBS = list(_orig[0])
    S.DAILY_AT = dict(_orig[1]); S.DAILY_AT["warmm"] = (8, 30)
    S.RUN_AT_START = set(_orig[2]) | {"ghost"}
    _p = SC._sched_jobs_problems(root=_ROOT)
    check(any("DAILY_AT 里的 warmm" in x for x in _p)
          and any("RUN_AT_START 里的 ghost" in x for x in _p),
          f"死配置没被点名：{_p}")

    # ⑥ 缺 MAX_RUNTIME
    S.DAILY_AT = dict(_orig[1]); S.RUN_AT_START = set(_orig[2])
    S.MAX_RUNTIME = {k: v for k, v in _orig[3].items() if k != "warm"}
    _p = SC._sched_jobs_problems(root=_ROOT)
    check(any("warm 没有 MAX_RUNTIME" in x for x in _p),
          f"缺 MAX_RUNTIME 没被点名：{_p}")

    # ⑦ 空 JOBS
    S.MAX_RUNTIME = dict(_orig[3])
    S.JOBS = []
    _p = SC._sched_jobs_problems(root=_ROOT)
    check(_p == ["scheduler.JOBS 为空 —— 一个任务都不会跑"],
          f"空 JOBS 的判据不对：{_p}")
finally:
    S.JOBS, S.DAILY_AT, S.RUN_AT_START, S.MAX_RUNTIME = _orig

print(f"ALL PASS (调度器配置判据 {_ok} 个断言)")
