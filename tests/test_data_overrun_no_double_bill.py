#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""取数超预算不该**再次**罚 AI —— 两个预算从未检查过能否相加。

## 实测算术

两个预算各自独立定，从来没有一行代码检查它们相加是否可行：

    DATA_BUDGET      = 120s   按取数耗时分布定的（P99=75s）
    AI_ROUND_BUDGET  = 240s   按调度间隔 300s 留 60s 余量定的
    ───────────────────────── 相减 → 取数吃满时 AI 只剩 **120s**

而 250 轮实测里 **AI 成功轮耗时的 P80 是 195s**。也就是说：取数一旦吃满，
AI 只有约一半概率写完 —— 不是"偶发慢轮"，是**算术必死**。

`[实测]` 2026-11-24 14:54 那一轮：

    取数 133s（已超自己的 120s 上限 13s）
    → AI 只剩 107s
    → 15:09「收盘定局」被掐停在 110s、**零产出**、退模板
    → 当天模板兜底 5/10 轮

## 为什么这是"二次惩罚"

取数超标是取数自己的账：它的页级超时（单页最长 45s）挡不住"预算只剩
3s 但这一页要 45s"，于是必然越界一点。而越界的那 13s 又被从 AI 的
预算里扣掉一次 —— 同一笔超支罚两遍。

更糟的是**归因被带偏**：那种轮次的日志写的是「AI 终止（单轮 AI 预算
耗尽）—— 跑得太慢，不是卡死」，把排查方向引到 AI 上，而真因是取数越界。

## 修法

扣减**封顶到 `DATA_BUDGET`**：超出部分照旧留在日志里（取数那侧已有
「clist 总耗时超预算 45s」的痕），但不进 AI 的账。

## 本文件锁住什么

① 取数超预算时，AI 预算按 `DATA_BUDGET` 封顶扣减，不是按实际耗时
② 真的越界时必须**留痕**（不能悄悄抹掉一笔超支）
③ 没越界时行为与之前**逐字一致**（不能顺手改动正常轮）
④ 常量关系（地板/整轮预算/最终地板）见正文 —— 注意 `DATA_BUDGET +
   AI 的 P80 <= AI_ROUND_BUDGET` **不成立也不该成立**，修法是地板，
   不是调大整轮预算
"""
import os
import sys
import tempfile

os.environ.setdefault("MW_DIR", tempfile.mkdtemp(prefix="mw_t_flr_"))

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "src"))

import marketlib as M

_ok = 0


def check(cond, msg):
    global _ok
    if cond:
        _ok += 1
    else:
        print(f"  ❌ {msg}")
        sys.exit(1)


_SRC = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "..", "src", "analyze.py"), encoding="utf-8").read()

# ---------- ① 扣减必须封顶到 DATA_BUDGET ----------
_i = _SRC.find("_d_bill = min(_d_used, float(M.DATA_BUDGET))")
check(_i > 0,
      "找不到 `_d_bill = min(_d_used, float(M.DATA_BUDGET))` —— "
      "取数超出自身预算的部分又被全额从 AI 里扣了（同一笔超支罚两遍）")
_i2 = _SRC.find("_used += _d_bill")
check(_i2 > _i,
      "累加的不是封顶后的 `_d_bill` —— 封顶算了却没用上")

# ---------- ③ 没越界时行为不变 ----------
# 封顶只在 `_d_used > DATA_BUDGET` 时生效；正常轮（取数 1~14s）走的是
# `min()` 的直通分支，等价于原实现。
check("min(_d_used, float(M.DATA_BUDGET))" in _SRC,
      "封顶写法不对（应为 min，不是 max 或条件分支之外的形态）")

# ---------- ② 越界必须留痕 ----------
_i3 = _SRC.find("超出自身预算")
check(_i3 > 0,
      "取数越界时没有留痕 —— 一笔超支被悄悄抹掉，事后无从解释"
      "「为什么这轮 AI 预算比算出来的宽」")

# ---------- ①b 行为级：封顶真的进了看门狗、超支真的留痕（2026-12-07 W2 P1） ----------
# ⚠️ ①~③ 只查源码字符串 —— W2 实测反例：保留 `_d_bill` 与
# `_used += _d_bill` 再补一笔 `_used += max(0, _d_used - _d_bill)`，把超支
# 重新计入 AI，本文件原 15 个断言仍全绿。这里桩掉看门狗真跑 ai_analyze，
# 直接看它拿到的 total_limit 与超支留痕日志。
import time
import analyze as _a
_orig_wd = M.run_with_idle_watchdog
_orig_fg, _orig_fs = M.ai_fail_get, M.ai_fail_set
_orig_cb = M.claude_bin
_orig_log = M.log
# ⚠️ analyze 的 `_log` 是 `from marketlib import log as _log`（导入时绑定的
# 函数对象），桩 `M.log` 拦不到它 —— 必须同时桩 `_a._log`。
_orig_alog = _a._log
_orig_lt = _a.time.localtime
_caps_ov, _logs_ov = [], []
try:
    # 墙钟钉死：避免普通槽位收缩带（每天 14:55:40–15:00）把 60s 压小
    _a.time.localtime = lambda *x: time.struct_time(
        (2026, 12, 4, 10, 0, 0, 4, 338, 0))

    def _fake_wd_ov(args, **kw):
        _caps_ov.append(kw.get("total_limit"))
        return (0, "", "", False)          # rc=0 空正文 -> 走断流重试

    M.run_with_idle_watchdog = _fake_wd_ov
    M.ai_fail_get = lambda: 0
    M.ai_fail_set = lambda *a, **k: None
    M.claude_bin = lambda: (sys.executable, "")
    M.log = lambda m, tag="": _logs_ov.append(str(m))
    _a._log = lambda m, tag="": _logs_ov.append(str(m))
    _a._ROUND_AI_MS.clear()
    _a._ROUND_AI_MS.append(60000)          # 本轮已用 AI 60s
    _a._ROUND_DATA_MS = 133000             # 取数 133s（超自身预算 13s）
    try:
        _a.ai_analyze("【指数】x", [], "", slot="14:30")
    finally:
        _a._ROUND_AI_MS.clear()
        _a._ROUND_DATA_MS = 0
finally:
    M.run_with_idle_watchdog = _orig_wd
    M.ai_fail_get, M.ai_fail_set = _orig_fg, _orig_fs
    M.claude_bin = _orig_cb
    M.log = _orig_log
    _a._log = _orig_alog
    _a.time.localtime = _orig_lt
_cap_ov = _caps_ov[0] if _caps_ov else None
check(_cap_ov is not None and abs(_cap_ov - 60.0) < 0.5,
      f"行为级：取数 133s（封顶计 120s）+ 已用 AI 60s 时看门狗上限是 "
      f"{_cap_ov}s —— 应为 240-120-60=60s；47s 说明超支部分又被全额"
      f"计入（min(133,120) 没生效）—— 正是本文件要防的二次扣减")
check(any("超出自身预算" in _m for _m in _logs_ov),
      f"行为级：取数越界（133>120）时日志里没有超支留痕 —— "
      f"一笔超支被悄悄抹掉，事后无从解释「为什么这轮 AI 预算比算出来的宽」。"
      f"实得日志 {_logs_ov!r}")

# ---------- ④ 地板必须存在且量级合理 ----------
# ⚠️ 这条是本项真正的价值：把「两个预算各自合理、相加却不可行」这个
# **结构问题**变成一条可执行断言。
#
# 实测（250 轮）：
#     DATA_BUDGET      = 120s
#     AI_ROUND_BUDGET  = 240s   -> 取数吃满时 AI 只剩 120s
#     取数<45s 的 188 轮里 AI 耗时 P80 = **222s**
#     取数>=100s 的 14 轮里 AI 实测 39/60/76/102s —— 全是被掐停
#
# ⚠️ 注意**不能**断言 `DATA_BUDGET + AI_P80 <= AI_ROUND_BUDGET`
# （120+222=342 > 240，那条永不成立），也不能靠调大 AI_ROUND_BUDGET
# 解决 —— 它上面压着 300s 调度间隔。正确的做法是给 AI 一个**地板**：
# 宁可整轮跑过调度间隔（吞掉下一轮），也不能必然送模板。
import analyze as _a
_floor = getattr(_a, "AI_MIN_CALL", None)
check(_floor is not None,
      "缺少 `AI_MIN_CALL` —— 取数吃满时 AI 又会只剩 120s（实测写不完）")
check(_floor >= 150,
      f"AI 地板 {_floor}s 太低：AI 耗时 P50=88s、P70=152s、P80=222s，"
      f"低于 150s 等于没给")
# ⚠️ 2026-12-07（评审 W2 P2）：这里守的是**策略边界**而不是精确值 ——
# 当日已明确接受「慢取数轮整轮 340s、吞一个 300s 调度 tick」的取舍，
# 所以不再拿「不许跑过 300s」当理由（那在 220 下必然不成立）。策略是：
# 普通地板 ≤225 且整轮**计费**最坏 ≤360s（= 收盘槽位已接受的绝对最坏
# 120+240）。精确取值由 test_ai_budget_floor 的 220.0 钉值单独守。
# ⚠️ 两条边界**分开报**（2026-12-07 W2 复审 P2）：合并成一条时
# 任一失败都复用 360s 文案，floor=226 实得 346<360 —— 文案与失败谓词
# 不符，误导排查方向。
check(_floor <= 225,
      f"AI 地板 {_floor}s 超过策略上界 225 —— 2026-12-07 按实际使用"
      f"把上界从 200 放宽到 225（当日慢通道实测 224s 成功产出、预算 "
      f"226s），再高会把「偶尔吞一个调度 tick」变成「稳定吞」")
check(M.DATA_BUDGET + float(_floor) <= 360.0,
      f"AI 地板 {_floor}s 太高：整轮计费最坏 "
      f"{M.DATA_BUDGET + float(_floor):.0f}s 超过策略上限 360s"
      f"（120+240，收盘槽位已接受的绝对最坏）")
if _a.AI_ROUND_BUDGET is not None:
    check(_floor < float(_a.AI_ROUND_BUDGET),
          f"AI 地板 {_floor}s 不小于整轮预算 {_a.AI_ROUND_BUDGET}s —— "
          f"那地板等于取消预算")

# ---------- ⑤ 地板只给**第一次**调用，重写不得再吃一份 ----------
_src2 = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "..", "src", "analyze.py"),
             encoding="utf-8").read()
_i = _src2.find("if _budget < AI_MIN_CALL and not _ROUND_AI_MS:")
check(_i > 0,
      "地板没有「本轮还没调过 AI」的守卫 —— 重写/补写会各拿一份地板，"
      "一轮跑出 360s")

# ---------- ⑥ 地板不得把整轮推过槽位失效时刻 ----------
# 地板让轮总时长变成 `DATA_BUDGET + AI 地板`。若这就超过了槽位的
# 可用窗口，结果是**更糟**的：内容过期复查会把整条推送丢掉 ——
# 「发模板」至少还有盘面事实，「什么都不发」是零。
# 最紧的是 summary / deadline：窗口右端 14:58 / 14:45，失效 15:13 / 15:00
# —— 只有 15 分钟。取数吃满 + 普通地板 = 340s（约 5 分 40 秒），余量约 2.6 倍。
#
# ⚠️ 2026-12-04：收盘槽位（summary/15:00）用更高的最终地板
# `AI_MIN_CALL_FINAL`，这里必须按槽位分别算 —— 否则常量被调到 >330s
# 时窗口余量不变量已破而测试仍绿。两个槽位的**实际** AI 上限还会被
# `ai_final_floor()` 按「距失效时刻的剩余时间」收缩（宽限尾部、数据
# 阶段软预算超支都可能触发，见 test_ai_budget_floor ④e）—— 那只会
# 让实际值更小，所以这里按满额算最坏情况仍然成立。
_final = getattr(_a, "AI_MIN_CALL_FINAL", None)
check(_final is not None and _final > _floor,
      f"AI_MIN_CALL_FINAL（{_final!r}）缺失或不大于普通地板 "
      f"{_floor:.0f}s —— 收盘槽位没有更高上限，204s 掐停会复发")
if _a.AI_ROUND_BUDGET is not None:
    check(_final <= float(_a.AI_ROUND_BUDGET),
          f"AI_MIN_CALL_FINAL {_final}s 大于整轮预算 "
          f"{_a.AI_ROUND_BUDGET}s —— 地板会把单次调用抬过整轮预算"
          f"（当前设计取两者相等，须显式守住）")
for _sl, _end, _valid, _ai in (
        ("summary", 14 * 60 + 58, 15 * 60 + 13, _final),
        ("deadline", 14 * 60 + 45, 15 * 60 + 0, _floor)):
    _worst = M.DATA_BUDGET + _ai
    _room_s = (_valid - _end) * 60
    check(_worst < _room_s,
          f"最坏轮（取数 {M.DATA_BUDGET}s + AI 地板 {_ai:.0f}s = "
          f"{_worst:.0f}s）超过 {_sl} 槽位的可用窗口 {_room_s}s —— "
          f"内容过期复查会把整条推送**丢掉**，比发模板更糟")
    # 至少留 2 倍余量（还有行情/分时/推送等开销）
    check(_worst * 2 <= _room_s,
          f"{_sl} 槽位的余量不足 2 倍（最坏 {_worst:.0f}s vs 可用 "
          f"{_room_s}s）—— 慢轮会被过期复查吃掉")

print(f"ALL PASS (取数超预算不重复罚 AI {_ok} 个断言)")
