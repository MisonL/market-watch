#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""云端兜底的超时也必须被"本轮剩余预算"封顶（评审 P1，2026-12-17）。

## 现场

`_fallback_get` 先把 `timeout` 钳到剩余预算，紧接着又写
`min(FIRECRAWL_TIMEOUT, max(5, int(timeout) * 2))` —— **乘 2 把刚钳好的值
又放大了**。桩实测：`data_left=10` → proxy=10、firecrawl=20、keenable=20；
`data_left=3` → 3/6/6；`data_left=0.5` → 1/5/5。

一条请求链最坏能花掉约 2 倍剩余预算（三层叠加更多），直接违反本函数
上方「只把它的超时压到剩余多久」的承诺 —— 那一轮 AI 拿不到时间。

## 判据

`_cloud_timeout(base, cap)`：`min(cap, max(5, base*2))` 再与剩余预算取小
（至少 1s）；预算读不到（None）时保持老行为。**接线**用行为验：桩掉
`firecrawl_json` 记录它收到的 timeout。
"""
import os
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_cloudto_")
os.environ["MW_DIR"] = _SANDBOX
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_SANDBOX, _d), exist_ok=True)
sys.path.insert(0, os.path.join(_ROOT, "src"))

import marketlib as M

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


# ---------- ① 纯函数 ----------
M.set_data_deadline(None)
check(M._cloud_timeout(20, 90) == 40, "① 无预算约束时保持老行为（20*2=40）")
check(M._cloud_timeout(2, 90) == 5, "① 老行为里的 5s 下限仍在")
M.set_data_deadline(time.time() + 10)
_t = M._cloud_timeout(10, 90)
check(_t <= 10, f"① 剩余 10s 时云端超时不得超过 10s，实得 {_t}")
M.set_data_deadline(time.time() + 3)
_t = M._cloud_timeout(3, 90)
check(_t <= 3, f"① 剩余 3s 时不得超过 3s（旧写法会给出 6s），实得 {_t}")
check(_t >= 1, f"① 但也不能压到 0，实得 {_t}")

# ---------- ② 接线：firecrawl_json 真收到被钳过的值 ----------
_seen = []
_orig_fc = M.firecrawl_json
_orig_kc = M.keenable_json
M.set_data_deadline(time.time() + 4)
M.firecrawl_json = lambda url, timeout=None, probe=False: (_seen.append(("fc", timeout)),
                                                            None)[1]
M.keenable_json = lambda url, timeout=None, probe=False: (_seen.append(("kc", timeout)),
                                                           None)[1]
try:
    M._fallback_get("https://example.invalid/api", timeout=4)
finally:
    M.firecrawl_json = _orig_fc
    M.keenable_json = _orig_kc
    M.set_data_deadline(None)
check(_seen, "② 桩没被调用 —— 接线断了")
for _k, _to in _seen:
    check(_to is not None and _to <= 4,
          f"② {_k} 收到的超时 {_to}s 必须 <= 剩余预算 4s")

print(f"ALL PASS ({_ok} 断言)")
