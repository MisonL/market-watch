"""全局预算已超时时，不能把负预算传下去（2026-12-01，生产实测）。

## 现场

    取数全局上限生效：members 自身预算 40s 被压到 -15s
    （全局 120s，本轮已用 135s）—— 该源本轮取不全

而 `clist` 判的是 `time.monotonic() - _t0 > budget_s` —— `0 > -15` 恒真，
**第一页都不翻，直接返回空列表**。于是"全局预算已耗尽"变成了
"这个数据源取不到任何东西"，两者的处置完全不同：
前者该少取一点，后者让整段数据消失。

`data_left()` 的注释写着「刻意不钳到 0：钳成 0 会让 `budget_s=0` 变成
'一页都不翻'」—— 但它只保证了"不钳到 0"，返回的仍是负数，
而 `data_cap` 把负数原样传下去。
"""
import os
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_cap_")
os.environ["MW_DIR"] = _SANDBOX
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


import marketlib as M  # noqa: E402

# 1. 未设截止 -> 原样返回自己的预算
M.set_data_deadline(None)
check(M.data_cap(40) == 40, "未设全局截止时不该改自己的预算")
check(M.data_cap(None) is None, "都无限时不该凭空给一个数")

# 2. 还剩 100s -> 取较小者
M.set_data_deadline(time.time() + 100)
check(M.data_left() > 90, "截止时间没生效")
check(M.data_cap(40) == 40, "全局宽松时不该压自己的预算")

# 3. 剩 10s -> 压到 10
M.set_data_deadline(time.time() + 10)
_c = M.data_cap(40)
check(8 <= _c <= 10.5, f"剩余 10s 时应压到 ~10，实得 {_c}")

# 4. **已超时 15s -> 必须给正数**（这是本次修的）
M.set_data_deadline(time.time() - 15)
_c = M.data_cap(40)
check(_c > 0, f"全局已超时仍给出非正预算 {_c} —— clist 会一页都不翻，"
              "把『超时』变成『取不到任何东西』")
check(_c <= 5, f"补救预算过大 {_c}，相当于无视全局上限")

# 5. 自己的预算更小 -> 仍以自己为准
M.set_data_deadline(time.time() - 15)
check(M.data_cap(0.5) == 0.5, "自己的预算更小时不该被放大")

print(f"ALL PASS ({_ok} 断言)")
