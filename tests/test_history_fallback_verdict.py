#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「历史日回退」这条检查的**记账接线**：na 与 unverified 不许接反。

`_history_fallback_object` 早就有纯函数测试，但**调用点**没有 ——
注入「把 `_na_hit()` 与 `_unverified[0] += 1` 两个分支对调」后
`tests/run_all.sh` 全绿（2026-12-19 复审 P3）。而对调的后果正是
这条检查当初要修的事：`unverified` 顶着一个恒定常数，读它的人
分不清"今天真出问题"与"这项天生验不了"。

本文件钉两层：
1. `_history_fallback_verdict` 的返回值（纯函数，含原因文案）
2. `_main` 里确实按 `verdict[0] == "na"` 分派到 `_na_hit()` /
   `_unverified[0] += 1`（AST 查接线，不是查字面量存在）
"""
import ast
import inspect
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "src"))
os.environ.setdefault("MW_DIR", "/tmp/mw_hfv")

import selfcheck as S

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


# ---------- ① verdict 本身 ----------
_v = S._history_fallback_verdict(["2026-12-10", "2026-12-11"], "2026-09-23")
check(_v[0] == "na", f"① 日志够不到埋点前应记不适用，实得 {_v[0]!r}")
check("计入不适用" in _v[1], f"① 原因文案应说明计入不适用，实得 {_v[1]!r}")
check("2026-09-23" in _v[1], "① 原因里要带推送记录起点，读者才能自证")

_v2 = S._history_fallback_verdict(["2026-09-20"], "2026-09-23")
check(_v2[0] == "unverified",
      f"② 日志够得到埋点前但取不出可用日期 → 未验证，实得 {_v2[0]!r}")
check("取不出任何可用日期" in _v2[1], f"② 原因文案不对：{_v2[1]!r}")

_v3 = S._history_fallback_verdict([], "2026-09-23")
check(_v3[0] == "unverified", "③ 日志读不到 → 未验证（不能洗成不适用）")
check("读不到任何日志日期" in _v3[1], f"③ 原因文案应指向日志缺失，实得 {_v3[1]!r}")

_v4 = S._history_fallback_verdict(["2026-09-20"], "")
check(_v4[0] == "unverified", "④ 起点未知时保守按未验证，不许记不适用")

# ---------- ② 调用点接线（AST，不看字面量在不在，看谁在哪个分支） ----------
_src = inspect.getsource(S._main)
_tree = ast.parse(_src.replace("def _main(", "def _main(", 1))
_call = [n for n in ast.walk(_tree)
         if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
         and n.func.id == "_history_fallback_verdict"]
check(len(_call) == 1, f"② `_main` 里应恰好调用一次 verdict，实得 {len(_call)}")
_if = [n for n in ast.walk(_tree) if isinstance(n, ast.If)
       and n.lineno >= _call[0].lineno and n.lineno - _call[0].lineno <= 3]
check(len(_if) == 1, f"② verdict 之后应紧跟分派 if，实得 {len(_if)}")
_if = _if[0]


def _names(nodes):
    out = set()
    for n in nodes:
        for sub in ast.walk(n):
            if isinstance(sub, ast.Call):
                f = sub.func
                out.add(getattr(f, "id", None) or getattr(f, "attr", ""))
            if isinstance(sub, ast.AugAssign) and isinstance(sub.target,
                                                            ast.Subscript):
                base = sub.target.value
                out.add("unverified+=1" if getattr(base, "id", "") ==
                        "_unverified" else "")
    return {x for x in out if x}


_then = _names(_if.body)
_else = _names(_if.orelse)
check(("_na_hit" in _then) and ("_na_hit" not in _else),
      f"② `verdict[0] == 'na'` 的 then 分支必须调 `_na_hit()`（实得 "
      f"then={sorted(_then)} else={sorted(_else)}）")
check(("unverified+=1" in _else) and ("unverified+=1" not in _then),
      f"② 否则分支必须 `_unverified[0] += 1`（实得 then={sorted(_then)} "
      f"else={sorted(_else)}）")
# 分派条件必须是 `verdict[0] == "na"`（是 `==` 不是 `!=`/`in` ——
# 把运算符改反后分支结构不变，只有这个断言抓得住）
_t = _if.test
check(isinstance(_t, ast.Compare) and len(_t.ops) == 1
      and isinstance(_t.ops[0], ast.Eq)
      and isinstance(_t.left, ast.Subscript)
      and isinstance(_t.comparators[0], ast.Constant)
      and _t.comparators[0].value == "na",
      f"② 分派条件应是 `verdict[0] == 'na'`，实得 {ast.dump(_t)[:140]}")

print(f"ALL PASS (历史日回退记账接线 {_ok} 个断言)")
