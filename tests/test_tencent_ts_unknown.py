#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""腾讯备用源在时间戳缺失时必须打 `_ts_unknown`（否则陈旧价以"现价"进推送）。

## 为什么（2026-12-17 评审 P1）

`from_tencent` 只写 `"_ts": p[30] if len(p) > 30 else ""`。而下游
`marketlib._row_stale()` 的语义是：

    _ts_unknown 为真 -> **判陈旧、丢这一行**（fail-closed）
    连 `_ts` 都没有 -> 直接 `return False` **放行**

于是腾讯在休市/限流时返回**上一交易日**的价、`p[30]` 为空 → 时间戳空、
没有 `_ts_unknown` → 闸门放行 → 昨天的收盘价配上今天的涨跌幅写进推送。
同文件新浪简版（`_ts_unknown: True`）与百度都打了这个标记，只有腾讯漏了。

## 判据

- `p[30]` 非空 -> 正常行，**不带** `_ts_unknown`
- `p[30]` 为空 / 字段不够 -> 必须带 `_ts_unknown: True`，且 `_ts` 为空串
- 下游 `_row_stale` 对这两种行的判定不同（这正是本修复的意义）
"""
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_tcts_")
os.environ["MW_DIR"] = _SANDBOX
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_SANDBOX, _d), exist_ok=True)
sys.path.insert(0, os.path.join(_ROOT, "src"))

import feeds

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


def _line(code, ts):
    """造一行腾讯行情（`~` 分隔，至少 35 段）。"""
    p = [""] * 40
    p[0] = code
    p[1] = "上证指数"
    p[3] = "3000.00"
    p[4] = "2900.00"
    p[30] = ts
    p[32] = "1.00"
    p[33] = "3010.00"
    p[34] = "2890.00"
    return 'v_%s="%s";' % (code, "~".join(p))


_orig_curl = feeds._curl
try:
    # ---------- ① 有 ts -> 不带 _ts_unknown ----------
    feeds._curl = lambda url: _line("sh000001", "20261217101500")
    out = feeds.from_tencent(["sh000001"])
    _r = out.get("sh000001") or {}
    check(_r.get("_ts") == "20261217101500",
          f"① 有时间戳时要保留，实得 {_r.get('_ts')!r}")
    check(not _r.get("_ts_unknown"),
          f"① 有时间戳时不该打 _ts_unknown，实得 {_r}")

    # ---------- ② 无 ts -> 必须打 _ts_unknown ----------
    feeds._curl = lambda url: _line("sh000001", "")
    out = feeds.from_tencent(["sh000001"])
    _r = out.get("sh000001") or {}
    check(_r.get("_ts") == "", f"② 时间戳为空，实得 {_r.get('_ts')!r}")
    check(_r.get("_ts_unknown") is True,
          f"② 时间戳为空必须打 _ts_unknown（否则陈旧价被放行），实得 {_r}")

    # ---------- ③ 下游确实据此丢行（真调纯函数，不是 hasattr）----------
    import marketlib as M
    import time as _t
    _now = _t.time()
    _with = {"px": 3000.0, "_ts": "", "_ts_unknown": True}
    _without = {"px": 3000.0, "_ts": ""}
    check(M._row_stale_verdict(_with, _now) is True,
          "③ 带 _ts_unknown 的行必须判陈旧（会被丢）")
    check(M._row_stale_verdict(_without, _now) is False,
          "③ 无标记无时间戳的行仍放行（主路径 f124 缺失，方向不变）")
finally:
    feeds._curl = _orig_curl

print(f"ALL PASS ({_ok} 断言)")
