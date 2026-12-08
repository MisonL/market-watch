#!/usr/bin/env python3
"""「未验证」计数的可定位不变量 —— 源码形状守卫（15y2 的同款判据）。

## 为什么要有这条

`src/selfcheck.py` 的结论行会写「另有 N 项本轮未验证 —— grep「未验证」
看是哪几项」。这条指引自洽的前提是**双向配对**：

1. 正向：每个 `_unverified[0] += 1` 所在的最小语句块里，必须有一句含
   「未验证」或「❌」的 print —— 否则那笔计数在输出里定位不到，
   读者 grep 到的行数 < N（2026-11-06 生产实测：AI 冒烟看门狗卡死
   计数了却没打这三个字）；
2. 反向：每个含「未验证」的 print（结论行三种精确措辞除外）所在的
   最小语句块里，必须有 `_unverified` 计数 —— 否则 grep 命中数 > N，
   「未验证」出现在成功/无关路径上。

selfcheck 里自带一个运行时的同款守卫（`15y2` 段）。**2026-12-08 实测
它自己会误红**：`[预热任务]` 新增的「状态文件损坏 vs 不存在」分支写成
`_unverified += 1` 之后跟嵌套 if/else 两个 print —— 计数在**外层**块、
print 在**内层**块，两个方向都不满足配对 → 两条 ❌ → `ok_all=False`，
全新部署的第一轮自检 rc=1、Docker 用户第一天就收到假告警。

本测试把同款判据搬到 run_all 阶段：形状违规在提交前就红，而不是等
生产自检误红（生产自检误红本身就是事故形态）。第 ④ 例把 12-08 那个
被禁的形状钉住 —— 若将来把判据升级成"允许嵌套祖先块配对"，这一例会
红并强制两边的口径一起改。

判据与 selfcheck 里的实现保持同构（最小语句块 = body/orelse/finalbody
/except handler 的**首末语句起始行**区间；结论行豁免 = 三种精确措辞；
守卫自身源码范围按 `15y2)` 标记排除）。
"""
import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_n = 0


def check(cond, msg):
    global _n
    _n += 1
    if not cond:
        raise AssertionError(f"[{_n}] {msg}")
    print(f"PASS {_n} {msg}")


def audit(src):
    """返回 (undoc, noise)：计数无 print 的行号列表、print 无计数的行号列表。

    与 selfcheck.py `15y2` 段同构；self_range 用于排除守卫自身
    （它的诊断消息里也含「未验证」，但不是被测对象）。
    """
    tree = ast.parse(src)
    lines = src.splitlines()

    def text(node):
        return " ".join(a.value for a in ast.walk(node)
                        if isinstance(a, ast.Constant)
                        and isinstance(a.value, str))

    lo, hi = 0, len(lines) + 1
    for i, ln in enumerate(lines, 1):
        if "15y2)" in ln:
            lo = i
            break
    for i in range(lo, len(lines) + 1):
        if i > lo and lines[i - 1].strip() == 'print(f"\\n{\'=\'*40}")':
            hi = i
            break

    suites = []
    for n in ast.walk(tree):
        for attr in ("body", "orelse", "finalbody"):
            lst = getattr(n, attr, None)
            if (isinstance(lst, list) and lst
                    and all(isinstance(s, ast.stmt) for s in lst)):
                suites.append((lst[0].lineno, lst[-1].lineno))
        for h in getattr(n, "handlers", []) or []:
            if h.body:
                suites.append((h.body[0].lineno, h.body[-1].lineno))

    inc = sorted(n.lineno for n in ast.walk(tree)
                 if isinstance(n, ast.AugAssign)
                 and isinstance(n.target, ast.Subscript)
                 and isinstance(n.target.value, ast.Name)
                 and n.target.value.id == "_unverified")
    prints = {}
    for n in ast.walk(tree):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                and n.func.id == "print"):
            prints[n.lineno] = text(n)

    def minimal_suite(i):
        cand = [(a, b) for (a, b) in suites if a <= i <= b]
        return min(cand, key=lambda ab: ab[1] - ab[0]) if cand else None

    undoc = []
    for i in inc:
        s = minimal_suite(i)
        ok = bool(s) and any(
            s[0] <= ln <= s[1] and ("未验证" in tx or "❌" in tx)
            for ln, tx in prints.items())
        if not ok:
            undoc.append(i)

    noise = []
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                and n.func.id == "print"):
            continue
        # ⚠️ `lo` 为 0 表示没找到标记 —— 此时不能排除任何东西：若写成
        # `lo <= lineno` 恒真，会把**所有** print 当"守卫自身"排除，
        # 反向检查静默变空转（本测试第一版就踩了这个坑）。标记缺失
        # 本身由生产树的 ① 号断言兜底。
        if lo and lo <= n.lineno < hi:
            continue
        t = text(n)
        if "未验证" not in t:
            continue
        if ("不代表这些项通过" in t or "有异常，见上" in t
                or "grep「未验证」看是哪几项" in t):
            continue
        s = minimal_suite(n.lineno)
        if not (bool(s) and any(s[0] <= i <= s[1] for i in inc)):
            noise.append(n.lineno)
    return undoc, noise


# ---------- ① 生产树必须两个方向都零违规 ----------
with open(os.path.join(ROOT, "src", "selfcheck.py"), encoding="utf-8") as f:
    _tree_src = f.read()
# 标记在 = 运行时守卫能把自己的源码范围从反向检查里排除；标记丢了，
# selfcheck 里的 `_gv_lo` 会停在 0 并把全部 print 当"自身"排除 ——
# 反向判据静默失效（selfcheck 侧已加缺失即红的兜底，这里双保险）。
check("15y2)" in _tree_src,
      "15y2 自身范围标记不存在（运行时反向判据会静默失效）")
_u, _x = audit(_tree_src)
check(not _u, f"存在计数点找不到配套 print（grep 命中 < N）: {_u}")
check(not _x, f"存在「未验证」print 不在计数分支里（grep 命中 > N）: {_x}")

# ---------- ② 判据本身要有判别力（否则 ① 是空转）----------
# 违规形状必须被抓出来：计数了却没打「未验证」。
_bad1 = 'if a:\n    _unverified[0] += 1\n    print("  ✅ 好了")\n'
check(audit(_bad1)[0] == [2], "计数无 print 的形状没被抓（正向判据空转）")
check(audit(_bad1)[1] == [], "正向样本不该同时报反向违规")

# 反向：打了「未验证」却没计数。
_bad2 = 'if a:\n    print("  ⚠️  x（本轮未验证）")\n'
check(audit(_bad2)[1] == [2], "print 无计数的形状没被抓（反向判据空转）")
check(audit(_bad2)[0] == [], "反向样本不该同时报正向违规")

# ---------- ③ 合规形状必须放行 ----------
_ok1 = ('if a:\n    _unverified[0] += 1\n    print("  ⚠️  x（本项未验证）")\n')
check(audit(_ok1) == ([], []), "计数与 print 同块 → 应零违规")
# f-string 的常量部分同样要能被认出来（生产分支大量用 f-string）。
_ok2 = ('if a:\n    _unverified[0] += 1\n'
        '    print(f"  ⚠️  {msg}（本项未验证）")\n')
check(audit(_ok2) == ([], []), "f-string 里的「未验证」也应被认出来")
# 结论行三种精确措辞豁免。
_ok3 = 'print(f"总体: ⚠️  无异常，但有 {_unverified[0]} 项**本轮未验证**"\n      f" —— 不代表这些项通过（grep「未验证」看是哪几项）")\n'
check(audit(_ok3) == ([], []), "结论行不该被当成噪音（豁免措辞）")

# ---------- ④ 2026-12-08 被禁形状：计数在外、print 嵌在 if/else 里 ----------
# 两个方向的配对都断：计数点的最小块（`else:` 首末语句行）盖不住内层
# print；每个内层 print 的最小块又没有计数。当时的后果是整轮自检误红。
_bad3 = ('if a:\n'
         '    pass\n'
         'else:\n'
         '    _unverified[0] += 1\n'
         '    if b:\n'
         '        print("  ⚠️  状态损坏（本项未验证）")\n'
         '    else:\n'
         '        print("  ⚠️  状态缺失（本项未验证）")\n')
_u3, _x3 = audit(_bad3)
check(_u3 == [4], "嵌套 if/else 拆 print 的形状（12-08 误红根因）应报正向违规")
check(_x3 == [6, 8], "同一形状的两个内层 print 应都报反向违规")
# 修法形状：两个文案收进同一个 print 表达式 → 计数与 print 同块。
_ok4 = ('if a:\n'
        '    pass\n'
        'else:\n'
        '    _unverified[0] += 1\n'
        '    print(("  ⚠️  状态损坏（本项未验证）") if b else\n'
        '          f"  ⚠️  {msg}（本项未验证）")\n')
check(audit(_ok4) == ([], []), "同一 print 里带条件表达式 → 应零违规")

print(f"\nALL PASS ({_n} 断言)")
