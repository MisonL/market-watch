#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""股票名「我爱我家」被 PRON_RE 当第一人称拦下 —— 整条推送发不出去。

## 实测漏报

`[实测]` 2026-12-07 14:36:25 生产日志（AI 被预算掐停后的模板兜底文本）：

    BLOCKED hit='我' :: '> **决策时段 · CPO概念资金流出居前 · 无阈值触发** …'
    state/history/pushes.jsonl -> kind=blocked, ok=False, note=hit=我

模板里有「[超跌] 龙头我爱我家」—— 我爱我家（000560）是真实 A 股。
PRON_RE 的排除表原本就为真实股票名设过（「我武」= 我武生物，参见
marketlib 注释），但漏了 我+爱/乐 这两个名称首字。整条播报被拦、标记
回滚重试，17 分钟后才靠新数据里龙头换人送出；期间白烧两轮取数 +
两轮 220s AI 调用。

## 修法

PRON 判定前把含「我」的真实股票名**整名剔除**（`_WO_STOCK_NAMES`）。
按首字排除行不通：「我爱我家」的第二个「我」后面是「家」，若把「家」
也排除，「我家仓位」这类真·人称会一起放行。剔除只作用于判定副本，
命中串仍取自原文；「我武生物」由既有「武」排除覆盖，无需入表。

## 双向守卫

只验"股票名放行"会让闸门形同虚设（把整张表放开也能过）；只验"个人口吻
仍拦"看不出漏报已修。两个方向都要钉。
"""
import os
import sys
import tempfile

os.environ.setdefault("MW_DIR", tempfile.mkdtemp(prefix="mw_t_wo_"))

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


# ---------- ① 含「我」的真实股票名 / 机构自称必须放行 ----------
_ALLOW = (
    "[超跌] 龙头我爱我家",                 # 2026-12-07 14:36 实际被拦的模板行
    "我爱我家涨停，地产链走强",
    "我乐家居 2 连板",                     # 另一只「我」字头 A 股（603326）
    "我武生物放量",                        # 既有排除（回归）
    "我国央行降准",                        # 机构自称（既有排除，回归）
)
for _t in _ALLOW:
    _s, _hit = M.safe(_t)
    check(_s is True,
          f"股票名/机构自称被人称闸门拦下（命中 {_hit!r}）：{_t} —— "
          f"`[实测]` 2026-12-07 14:36 整条「决策时段」模板推送就是这么被拦的")

# ---------- ② 真·第一人称必须仍被拦 ----------
# 纯人称样例钉**精确命中词**（证明是 PRON_RE 在拦）；
# 带仓位词的样例只钉"被拦"（更具体的仓位规则先命中，命中串是整段匹配，
# 不断言具体串 —— 否则测的是规则顺序而不是人称闸门）。
_BLOCK = (
    ("我认为明天会涨", "我"),
    ("我们看好后市", "我们"),
    ("建议你关注", "你"),
    ("请您关注", "您"),
    ("我已减仓至三成", None),
)
for _t, _w in _BLOCK:
    _s, _hit = M.safe(_t)
    if _w is None:
        check(_s is False,
              f"仓位口吻没有拦住（实得 {_hit!r}）：{_t}")
    else:
        check(_s is False and _hit == _w,
              f"第一人称没有拦住（期望命中 {_w!r}，实得 {_hit!r}）：{_t}")

print(f"ALL PASS (我字头股票名 vs 人称闸门 {_ok} 个断言)")
