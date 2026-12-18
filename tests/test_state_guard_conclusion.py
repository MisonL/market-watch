#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""state 守卫拦截后，结论行必须与 ❌/RESULT 一致（不再"总体 ✅"）。

## 为什么（复审 2026-12-17 P2 → 修 12-18）

state 守卫（拦「探针把夹具 state 写进生产 state.json / 共享缓存」）的
❌ 是在 `_main()` **返回之后**才打的：`_main` 全程没发现问题，已经打了
一行「总体: ✅ 正常」。守卫随后补 ❌、把 `_rc` 置 1、RESULT 写 `rc=1`。

同一份输出里同时存在：

    总体: ✅ 正常
    ❌ 自检探针把夹具 state 写进了生产 state.json（…）
    RESULT rc=1 fails=N …

只读结论行的人会以为全通过 —— 与"❌ 在场"直接矛盾。

## 钉死的判据（桩掉 `_main`，不跑全量自检）

1. `_main` 未报异常（打 ✅、返回 0）但守卫抓到一次写生产 state →
   输出里必须有**纠正后的**「总体: ⚠️  有异常」，且出现在 ❌ 之后
2. RESULT 为 rc=1、fails=1，且生产 state.json **没被真的写**（被拦截）
3. 无守卫触发时输出保持原样（✅ + RESULT rc=0）
"""
import io
import json
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_sgc_")
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_SANDBOX, _d), exist_ok=True)
os.environ["MW_DIR"] = _SANDBOX
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


import selfcheck as S
import marketlib as M
from paths import p_state

_orig_main = S._main
_orig_out = sys.stdout


def _run_main(fake):
    global _ok
    S._main = fake
    buf = io.StringIO()
    sys.stdout = buf
    try:
        rc = S.main()
    finally:
        sys.stdout = _orig_out
        S._main = _orig_main
    return rc, buf.getvalue()


# ---------- ① 守卫触发：✅ 结论必须被纠正为 ⚠️ 有异常 ----------
def _clean_then_guard(ok_all):
    print("总体: ✅ 正常（全部检查项均已验证）")
    # 模拟某检查项漏了桩，直接把夹具写进生产 state.json → 守卫拦截
    M._atomic_write_json(p_state("state.json"), {"fired": ["probe"]})
    return 0


_rc1, _out1 = _run_main(_clean_then_guard)
check(_rc1 == 1, f"① 守卫拦截后 rc 应为 1，实得 {_rc1}")
check("夹具 state 写进了生产 state.json" in _out1,
      f"① 应打出守卫 ❌ 行，实得输出尾部：{_out1[-300:]!r}")
_i_guard = _out1.find("❌ 自检探针把夹具 state")
_i_correct = _out1.rfind("总体: ⚠️  有异常")
check(_i_guard > 0, "① 守卫 ❌ 行缺失")
check(_i_correct > _i_guard,
      f"① 纠正结论必须在 ❌ 之后（否则读者先看到 ✅ 后看到 ❌ 仍是矛盾）；"
      f"i_guard={_i_guard} i_correct={_i_correct}")
check("自检探针写生产状态被守卫拦截" in _out1,
      f"① 纠正结论应标明原因，实得尾部：{_out1[-200:]!r}")
check("RESULT rc=1" in _out1 and "fails=1" in _out1,
      f"① RESULT 应为 rc=1 fails=1，实得尾部：{_out1[-200:]!r}")
check(_out1.rfind("RESULT ") > _i_correct,
      "① RESULT 应在纠正结论之后（机读行最后）")
check(not os.path.exists(p_state("state.json")),
      "① 生产 state.json 不应被真的写出来（守卫要拦截）")

# ---------- ② 无守卫：结论保持 ✅ + RESULT rc=0 ----------
def _clean(ok_all):
    print("总体: ✅ 正常（全部检查项均已验证）")
    return 0


_rc2, _out2 = _run_main(_clean)
check(_rc2 == 0, f"② 正常路径 rc 应为 0，实得 {_rc2}")
check("总体: ✅ 正常" in _out2, "② 正常路径应有 ✅ 结论")
check("RESULT rc=0 fails=0" in _out2, f"② RESULT 应为 rc=0 fails=0，实得 {_out2[-120:]!r}")
check("自检探针写生产状态被守卫拦截" not in _out2,
      "② 正常路径不该出现纠正行")

# ---------- ③ _main 自己已报异常：不重复纠正行 ----------
def _bad(ok_all):
    print("总体: ⚠️  有异常，见上")
    M._atomic_write_json(p_state("state.json"), {"fired": ["probe"]})
    return 1


_rc3, _out3 = _run_main(_bad)
check(_rc3 == 1, f"③ _main 自己报异常时 rc 应为 1，实得 {_rc3}")
check("自检探针写生产状态被守卫拦截" not in _out3,
      "③ _main 已打「有异常」时不该再补一条纠正行（避免重复/措辞打架）")
check(_out3.count("总体: ⚠️  有异常") >= 1, "③ 应保留 _main 的异常结论")

print(f"ALL PASS (state 守卫结论 {_ok} 个断言)")
