#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「历史日回退」这条检查：分清"本部署没有对象"与"该验没验成"。

## 为什么（2026-12-16）

`unverified` 在容器里长期顶着一个常数（2 项），其中一项是「历史日回退路径
未验证：日志里找不到任何可用日期」。而容器 `watch.log` 是 2MB 单代轮转 ——
日志覆盖的最早日期迟早会**晚于** `pushes.jsonl` 的起点，那时这条检查在
结构上就永远验不了。一个恒定的"未验证"数字没有信号：读它的人分不清
"今天真出问题了"还是"这项天生如此"。

判据：日志覆盖的最早日期 **早于** 推送记录起点 → 有对象、值得验；
否则 → 不适用（本部署无对应机制）。注意起点必须从 `pushes.jsonl` 实测，
不能硬编码日期（硬编码过一次，日期被轮掉就在基线报红）。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "src"))
os.environ.setdefault("MW_DIR", "/tmp/mw_hfo")

import selfcheck as S

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


# ---------- ① 日志够得到埋点前 -> 有对象 ----------
check(S._history_fallback_object(["2026-09-20", "2026-09-21"], "2026-09-23")
      is True, "① 日志最早日期早于推送起点，应该去验")
check(S._history_fallback_object(["2026-09-22"], "2026-09-23") is True,
      "① 差一天也算早于")
# ---------- ② 日志够不到 -> 无对象 ----------
check(S._history_fallback_object(["2026-12-10", "2026-12-11"], "2026-09-23")
      is False, "② 日志最早日期不早于起点 -> 结构上验不了，记不适用")
check(S._history_fallback_object(["2026-09-23"], "2026-09-23") is False,
      "② 刚好等于起点也不算（那天已有推送记录，不再是「埋点前」）")
# ---------- ③ 空日志 -> 不是"无对象"，而是"没验成"（保守返回 True）----------
# ⚠️ 2026-12-17（复评 P3）：`log_dates` 为空也可能是 watch.log 缺失/读不到，
# 那是"该验没验成"（记未验证），不能洗成"本部署没有这个机制"（记不适用）。
check(S._history_fallback_object([], "2026-09-23") is True,
      "③ 日志读不到时应保守按「有对象」走未验证")
# ---------- ④ 起点未知时保守按有对象 ----------
check(S._history_fallback_object(["2026-09-20"], "") is True,
      "④ 读不出推送起点时不能直接判不适用（那会把该验的洗成不适用）")
check(S._history_fallback_object(["2026-09-20"], None) is True,
      "④ 起点为 None 同理")

print(f"ALL PASS ({_ok} 断言)")
