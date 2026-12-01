"""「-0.0 亿」不能上线：缺值必须看起来像缺值（2026-12-01）。

这是同行复盘里那条「**gap 不能冒充 0**」在本仓库的对应物：

    `+0.0` / `-0.0` 是一个**看起来完全正常**的数字 —— 符号在、量级没了。
    读者读成"确实只有这点资金"，而真相可能是"这轮没取到 f62"。
    两者无法区分，而后者更该让人警觉。

## 这次发现的是"同一教训只落实一处"

`_sector_rows` 渲染那处（曾约 8056 行）早就防住了 `-0.0 亿`，
而「机会」段的 `_amt3`（曾约 7951 行）**原样漏掉** —— 两处都是
`f"{v/1e8:+.1f} 亿"`。这正是本仓库反复栽的形态：同一真值抄两份，
改一处漏一处（`PERMANENTLY_DEAD`、`_codes_for_host`、`_host_key` 同族）。

修法不是"再修第二处"，而是抽成 `_fmt_yi()` 让两处共用 ——
只要还有第二份手写实现，就还会有第三次漏。
"""
import io
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_fyi_")
os.environ["MW_DIR"] = _SANDBOX
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


from analyze import _fmt_yi  # noqa: E402

# 1. 绝对值 < 500 万（舍入到 0.0）时必须改用两位小数，不许出现 ±0.0
for _v in (1e6, -2e6, 4.5e6, -4.9e6, 9e5, -1e5):
    _s = _fmt_yi(_v)
    check(_s not in ("+0.0", "-0.0"),
          f"f62={_v:+.0f} 渲染成 {_s!r} 亿 —— 符号在、量级没了，"
          f"读者会当真的只有这么多")
    check(_s is not None and "亿" not in _s, f"不该自带单位: {_s!r}")

# 2. 真为零：写 `0.0` 且**不带符号**（±0 没有方向可言）
check(_fmt_yi(0) == "0.0", f"真零应渲染成 '0.0'（无符号），实得 {_fmt_yi(0)!r}")
for _tiny in (1, -1, 100, -100):
    check(_fmt_yi(_tiny) == "0.0",
          f"几十元这种量级应归为 '0.0'，实得 {_fmt_yi(_tiny)!r}")

# 3. 正常量级保持一位小数，不被这次修改影响
check(_fmt_yi(123456789) == "+1.2", f"1.23 亿应渲染 '+1.2'，实得 {_fmt_yi(123456789)!r}")
check(_fmt_yi(-987654321) == "-9.9", f"-9.88 亿应渲染 '-9.9'，实得 {_fmt_yi(-987654321)!r}")

# 4. 坏输入返回 None（调用方据此不渲染这一段），不抛异常
#    ⚠️ 特别地 nan/inf：浮点格式化不会抛异常，`f"{nan:+.1f}"` = "+nan"
#    —— 会渲染成「(+nan 亿)」进推送。必须显式 isfinite 挡住。
for _bad in (None, "x", "", object(), float("nan"), float("inf"), float("-inf")):
    try:
        _r = _fmt_yi(_bad)
    except Exception as _e:
        raise SystemExit(f"FAIL: _fmt_yi({_bad!r}) 抛了 {type(_e).__name__}")
    # 必须**严格返回 None**。原先写 `_r is None or isinstance(_r, str)`
    # 太松 —— `+nan` 是 str，于是去掉 isfinite 守卫后注入仍然绿，
    # 守卫形同虚设。断言要能区分"正确降级"和"渲染出 +nan 亿"。
    check(_r is None, f"坏输入 {_bad!r} 应返回 None，实得 {_r!r}"
                      + ("（nan/inf 会渲染成 '+nan 亿' 进推送）"
                         if isinstance(_bad, float) else ""))

# 5. **不许再有第二份手写实现**：源码里不能再出现 `:+.1f} 亿` 直接渲染
_src = io.open(os.path.join(_ROOT, "src", "analyze.py"), encoding="utf-8").read()
import re as _re
_manual = _re.findall(r"\{[A-Za-z_][A-Za-z0-9_.\[\]']*: \+?\+?\.1f\} 亿", _src)
_manual = [m for m in _manual if "_fmt_yi" not in m]
check(not _manual,
      f"还有 {len(_manual)} 处手写 `:+.1f 亿` 渲染（{_manual[:3]}）—— "
      f"它们都会在 |v|<500万 时输出 ±0.0 亿")

print(f"ALL PASS ({_ok} 断言)")
