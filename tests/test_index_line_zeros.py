#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""盘面行补齐不得把 f3=0 伪装成方向（2026-12-03 Codex P1）。

三类历史缺陷：
① 盘前六个指数 f3=0，AI 按 prompt ⑤ 合并写「均为 +0.00%」，
   补齐器却逐个再补「+0.00%（盘前参考价）」—— 代码翻转了 prompt；
② f3=0 但有成交额（参考价=昨收、涨跌幅未更新），被补成「+0.00%」，
   绕过 row() 在 2026-11-17 加的同款守卫；
③ 存在性只扫盘面段头一行，AI 把指数写在续行时会重复补齐。
"""
import datetime as dt
import os
import sys
import tempfile

os.environ.setdefault("MW_DIR", tempfile.mkdtemp(prefix="mw_t_idxn_"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "src"))
import analyze as A

_ok = 0


def check(cond, msg):
    global _ok
    if cond:
        _ok += 1
    else:
        print(f"  ❌ {msg}")
        sys.exit(1)


_IDX = [
    ("index", {"code": "1.000001", "name": "上证指数"}),
    ("index", {"code": "0.399001", "name": "深证成指"}),
    ("index", {"code": "0.399006", "name": "创业板指"}),
    ("index", {"code": "1.000688", "name": "科创50"}),
    ("index", {"code": "1.000300", "name": "沪深300"}),
    ("index", {"code": "100.HSTECH", "name": "恒生科技指数"}),
]
_codes = [i["code"] for _, i in _IDX]
_saved = A._cfg_items
A._cfg_items = lambda *segs: [x for x in _IDX if x[0] in segs]


def _q(f3=0.0, f6=0.0):
    return {c: {"f2": 100.0, "f3": f3, "f6": f6} for c in _codes}


try:
    # ① 盘前全零：AI 的合并句合法，补齐器不得再逐个展开
    _now_pre = dt.datetime(2026, 12, 3, 9, 26)
    _t1 = "**盘面** 六个指数涨跌幅均为 +0.00%，尚无当日方向。"
    _o1 = A._norm_index_line(_t1, _q(0.0, 0.0), "09:25", _now_pre)
    check(_o1 == _t1, f"盘前全零被展开成逐个指数: {_o1!r}")
    check("+0.00%" not in _o1.replace("均为 +0.00%", ""),
          f"盘前仍补出了额外的 +0.00%: {_o1!r}")

    # ② 盘中 f3=0 且有成交额：补「涨跌幅未更新」，不得写 +0.00%
    _now_day = dt.datetime(2026, 12, 3, 10, 0)
    _t2 = "**盘面** 上证指数 +0.50%。"
    _qq = _q(1.0, 1e9)
    _qq["1.000688"] = {"f2": 1213.72, "f3": 0.0, "f6": 1.2e11}
    _o2 = A._norm_index_line(_t2, _qq, "10:00", _now_day)
    check("科创50 涨跌幅未更新" in _o2,
          f"f3=0 且有成交额，没有标注未更新: {_o2!r}")
    check("科创50 +0.00%" not in _o2,
          f"f3=0 被补成了 +0.00%（11-17 的缺陷回归）: {_o2!r}")

    # ③ 指数写在盘面续行：不得重复补齐
    _t3 = ("**盘面** 今日分化：\n"
           "上证指数 +0.50%，科创50 +1.00%，恒生科技指数 -0.20%")
    _o3 = A._norm_index_line(_t3, _q(0.5, 1e9), "10:00", _now_day)
    check(_o3.count("科创50") == 1,
          f"续行里的科创50被当成缺失又补了一遍: {_o3!r}")

    # ④ 正常非零仍按原格式补齐
    _t4 = "**盘面** 上证指数 +0.50%。"
    _o4 = A._norm_index_line(_t4, _q(1.0, 1e9), "10:00", _now_day)
    check("科创50 +1.00%" in _o4, f"正常指数没有补齐: {_o4!r}")
finally:
    A._cfg_items = _saved

print(f"ALL PASS (盘面行 f3=0 与续行判定 {_ok} 个断言)")
