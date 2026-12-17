#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""容器（Linux）里"启动宽限"必须能算出来（评审 P1，2026-12-17）。

## 现场

`_boot_age_s()` 原先只走 `sysctl -n kern.boottime`（macOS 专有）。容器
（python:3.12-slim，无 procps）里它**恒返回 None** → `_stale_verdict` 落回
`stale` → 启动宽限彻底失效。

后果不是"少个宽限"这么轻：盘中重启容器时 `RUN_AT_START` 立刻跑自检，
而 collect 要等 300s，此时 pending.json 还是前一天的 →
`[采集新鲜度]` 报 ❌「采集器可能没跑」→ rc=1，而容器里注入了 XPC，
**会真的推一条 webhook**。

## 判据

Linux 侧用 `/proc/uptime` 与 PID 1 的 starttime 之差 = **容器启动至今**
（不是宿主机启动至今 —— 宿主机可能开几天，那样宽限永不生效）。
`/proc/[pid]/stat` 的 comm 可能含空格/括号 → 从**最后一个 `)`** 之后切。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "src"))
os.environ.setdefault("MW_DIR", "/tmp/mw_bootage")

import selfcheck as S

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


# /proc/[pid]/stat 去掉 "pid (comm) " 之后是第 3.. 字段；第 22 字段是 starttime
# -> index 19。造一行：starttime = 500 ticks（hz=100 -> 5s）
_f = ["S", "1", "1", "0", "-1", "4194304"] + ["0"] * 13 + ["500"] + ["0"] * 10
_stat = "1 (python3) " + " ".join(_f)
check(S._linux_boot_age(1000.0, _stat, 100) == 995.0,
      f"① uptime=1000s、PID1 启动于 5s 前 -> 995s，实得 "
      f"{S._linux_boot_age(1000.0, _stat, 100)}")

# comm 里带空格与括号 —— 必须从**最后一个** ')' 切
_stat2 = "1 (my (weird) proc) " + " ".join(_f)
check(S._linux_boot_age(1000.0, _stat2, 100) == 995.0,
      "② comm 含空格/括号时也要算对（从最后一个 ) 切）")

# 时钟 tick 不是 100 的机器
check(S._linux_boot_age(1000.0, _stat, 250) == 998.0,
      "③ hz=250 时 500 ticks = 2s -> 998s")

# 极端：starttime 比 uptime 还大（不该发生）-> 不能返回负数
check(S._linux_boot_age(1.0, _stat, 100) == 0.0,
      "④ 算成负数时夹到 0（宽限判断是 < 900，负值同样算「刚启动」）")

# 本机（macOS）仍走 sysctl，应拿到一个正数
_age = S._boot_age_s()
check(isinstance(_age, (int, float)) and _age > 0,
      f"⑤ 本机 _boot_age_s 应返回正数，实得 {_age!r}")

print(f"ALL PASS ({_ok} 断言)")
