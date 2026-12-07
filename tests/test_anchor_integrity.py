#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""所有变异体的注入锚点必须能在源码里逐字找到。

⚠️ 为什么必须有这个测试（2026-11-17）：
    `selfcheck_mutation.py` 的锚点是**逐字匹配**。改源码时忘了同步锚点，
    后果不是"测试报错"，而是**回归静默变成假漏网** —— 锚点找不到 →
    注入不生效 → 变异体写成"漏网"，但你不知道是真漏网还是锚点漂了。
    实测当天：改 `cj()` 的熔断键（`host=host` → `host=_bare_host`），
    漏掉了 `fallback-chain-cut` 一条，跑了一小时才发现。

    这个检查把"锚点完整性"从**跑完全量回归才知道**，提前到**秒级**。

用法：
    python3 tests/test_anchor_integrity.py
退出码 0 = 全部匹配；1 = 有失配（打印名单）。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))


def main():
    import selfcheck_mutation as M
    bad, dup, skipped = [], [], 0
    for m in M.MUTANTS:
        name, fname, old = m[0], m[1], m[2]
        # 特殊注入器用 `__XXX__` 占位，自己找注入位置；不是源码锚
        if not old or str(old).startswith("__"):
            skipped += 1
            continue
        path = (os.path.join(ROOT, fname) if "/" in fname else os.path.join(ROOT, "src", fname))
        if not os.path.exists(path):
            skipped += 1
            continue
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        if old not in src:
            bad.append(name)
        elif src.count(old) != 1:
            # ⚠️ 2026-12-07 评审 P2：`apply_mutant` 对非唯一锚点**拒绝注入**，
            # 运行时只记一行「锚点未匹配，跳过」，不计漏网 —— 那条变异体
            # 从此静默失效，而只查 `old in src` 的完整性测试照样全绿。
            # 实测 `hkclosed-wording-lost-earlyreturn` 的 old 在 analyze.py
            # 出现 2 次，自 12-03 起从未真正注入。锚点必须唯一。
            dup.append((name, src.count(old)))

    total = len(M.MUTANTS)
    # ⚠️ 输出必须以 `ALL PASS` 结尾 —— `tests/run_all.sh` 靠这个标记判通过，
    # 只打 ✅ 会被记成「rc=0 但输出无 PASS/SKIP 标记」而算失败（2026-11-17 踩过）。
    print(f"锚点完整性：{total} 条变异体 · {skipped} 条特殊注入器跳过 · "
          f"{len(bad)} 条失配 · {len(dup)} 条不唯一")
    if bad:
        print("\n❌ 以下变异体的注入锚在源码里找不到（锚点漂移）：")
        for n in bad:
            print(f"   - {n}")
        print("\n→ 改过对应源码的话，请同步更新 `selfcheck_mutation.py` 里的")
        print("   `old` / `new` 两侧字面量（必须逐字一致，含缩进与换行）。")
        return 1
    if dup:
        print("\n❌ 以下变异体的注入锚在源码里出现多次（运行时会被静默跳过）：")
        for n, c in dup:
            print(f"   - {n}（出现 {c} 次）")
        print("\n→ 给 `old` 加上足以唯一定位的上下文（通常再带一行注释/前一条语句）。")
        return 1
    print(f"ALL PASS ({total - skipped}条锚点实际匹配，{skipped}条跳过未校验)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
