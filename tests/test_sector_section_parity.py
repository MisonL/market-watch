#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「关注板块」缺失披露：AI 路径与兜底路径必须同口径。

## 实测背景（2026-12-02 13:33）

东财板块源整段失效，8 个关注板块**全部**没有数据。AI 路径的推送里
「关注板块」段**整段消失**，而 11:36 那条还有 —— 读者会以为这段被
精简掉了。同一场景兜底模板写的是「数据暂缺」；部分缺失时兜底还会写
「（另有 N 个板块本轮无数据）」，而 AI 路径一个字都不说。

这是 [[market-watch-fallback-path-parity]] 的又一次具体化：**同一个
数据事实，两条渲染路径对读者的交代必须一致**。

## 本文件锁住什么

① 全部缺失 + 无段 → 在「建议」段前补「**关注板块** / 数据暂缺」
② 部分缺失 + 有段 → 段尾补「（另有 N 个板块本轮无数据）」，且只补一次
③ 数据完整 → 输出**逐字不变**（不能凭空加段）
④ 段已存在（兜底文本）→ 不重复补
⑤ 短码（BK1036）与完整码（90.BK1036）两种 q 键都能查到
"""
import os
import sys
import tempfile

os.environ.setdefault("MW_DIR", tempfile.mkdtemp(prefix="mw_t_secpar_"))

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


# 固定配置：两个关注板块，避免读盘与真实 sectors.json 漂移
_CFG = [("push", {"code": "90.BK1036", "name": "半导体"}),
        ("push", {"code": "90.BK1128", "name": "CPO概念"})]
_saved_cfg = A._cfg_items
A._cfg_items = lambda *segs: [x for x in _CFG if x[0] in segs]

_TEXT = """\
> **午后开局 · 测试**


**盘面** 上证 +0.50%。


**关注板块**
半导体 +1.00%（+1.0 亿）


**建议**
> 风险 测试风险。
> 机会 测试机会。"""


def _run(txt, q):
    try:
        return A._ensure_sector_gap(txt, q)
    finally:
        pass


try:
    # ---------- ① 全部缺失 + 无段 ----------
    _nosection = _TEXT.replace("**关注板块**\n半导体 +1.00%（+1.0 亿）\n", "")
    check("**关注板块**" not in _nosection, "测试夹具没去掉关注板块段")
    _t1 = _run(_nosection, {})
    check("**关注板块**" in _t1 and "数据暂缺" in _t1,
          "全部缺失且无段时没有补出「关注板块 / 数据暂缺」")
    check(_t1.index("**关注板块**") < _t1.index("**建议**"),
          "补出的关注板块段不在「建议」之前（顺序错了）")
    check(_t1.count("**关注板块**") == 1, "关注板块段被补了两次")

    # ---------- ② 部分缺失 + 有段 ----------
    _t2 = _run(_TEXT, {"90.BK1036": {"f2": 10.0, "f3": 1.0}})
    check("（另有 1 个板块本轮无数据）" in _t2,
          "部分缺失时没有补出「另有 N 个板块本轮无数据」")
    # 只能出现在关注板块段内（建议段之前）
    check(_t2.index("另有 1 个板块") < _t2.index("**建议**"),
          "缺失说明跑到了别的段里")
    check(_t2.count("另有 1 个板块") == 1, "缺失说明重复了")

    # ---------- ③ 数据完整 -> 逐字不变 ----------
    _t3 = _run(_TEXT, {"90.BK1036": {"f2": 10.0, "f3": 1.0},
                       "90.BK1128": {"f2": 20.0, "f3": -1.0}})
    check(_t3 == _TEXT, "数据完整时输出被改动了（不应凭空加段/加句）")

    # ---------- ④ 兜底文本已带说明 -> 不重复 ----------
    _fb = _TEXT.replace("半导体 +1.00%（+1.0 亿）",
                        "半导体 +1.00%（+1.0 亿）\n（另有 1 个板块本轮无数据）")
    _t4 = _run(_fb, {"90.BK1036": {"f2": 10.0, "f3": 1.0}})
    check(_t4 == _fb, "兜底文本已带缺失说明，又被补了一遍")

    # ---------- ⑤ 短码键也能查到 ----------
    _t5 = _run(_TEXT, {"BK1036": {"f2": 10.0, "f3": 1.0}, "BK1128": {"f2": 20.0, "f3": -1.0}})
    check(_t5 == _TEXT, "短码形式的 q 键没被识别，误报缺失")

    # 全缺但文本里已有空段（兜底形态）-> 不加"另有"
    _fb2 = _TEXT.replace("半导体 +1.00%（+1.0 亿）", "数据暂缺")
    _t6 = _run(_fb2, {})
    check(_t6 == _fb2, "兜底「数据暂缺」形态被重复补段")

    # ---------- ⑦ 形状守卫：q=None / 非 dict 时不抛异常 ----------
    _t7 = A._ensure_sector_gap(_TEXT, None)
    check(_t7 == _TEXT, "q=None 时抛了异常或改动了文本")

    # ---------- ⑧ 只有 f2、没有 f3 不算「有数据」----------
    # prompt ⑥ 要求的是涨跌幅；row() 会跳过只有价格的行，gap 必须同口径。
    _t8 = _run(_TEXT, {"90.BK1036": {"f2": 10.0},
                       "90.BK1128": {"f2": 20.0, "f3": -1.0}})
    check("另有 1 个板块本轮无数据" in _t8,
          "只有价格没有涨跌幅的行被当成有数据，缺口没披露")

    # ---------- ⑨ 无 **建议** 段时，补段不得落到 TOP3 之后 ----------
    _tat = _nosection + "\n\n**今日涨幅 TOP3**\n甲 +2.00%"
    _t9 = _run(_tat, {})
    check("**关注板块**" in _t9 and "数据暂缺" in _t9,
          "无建议段时没有补关注板块段")
    check(_t9.index("**关注板块**") < _t9.index("**今日涨幅 TOP3**"),
          "关注板块段被追加到 TOP3 之后（违反 prompt ⑥b）")
finally:
    A._cfg_items = _saved_cfg

print(f"ALL PASS (关注板块缺失披露口径 {_ok} 个断言)")
