#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""`_assert_readonly()` 必须能挡住**字符串拼接**装写处理器。

## 为什么（复审 2026-12-19 P3）

守卫 ④ 原先只认两种参数形态：「字面量字符串」和「裸名字」。于是三种
写法都能让 `_assert_readonly()` 静默放行（`[实测]` 修前逐个验证）：

    setattr(H, "do_" + "POST", fn)      # BinOp 不是 Constant
    H.__dict__["do_" + "POST"] = fn     # 下标切片是 BinOp
    setattr(H, f"do_POS" f"T", fn)      # 相邻 f-string 解析成 JoinedStr

而 ② 的下标分支同样只认 Constant 切片。

## 钉死的判据

1. 真实源码（无污染）不误报
2. 字面量 / 拼接 / 相邻 f-string / 模块常量名 / f-string 内插 五种
   装载写法全部拦下
3. 折不出来的参数**不瞎猜**：合法 `getattr(x, "HOLIDAYS", set())` 与
   普通属性赋值不被拦（守卫的可信度依赖零误报）
4. 折叠器只折叠字面量/`+`/f-string/模块级字符串常量名 —— 变量、函数
   调用折不出来（返回 None，走原判据）
"""
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ["MW_DIR"] = tempfile.mkdtemp(prefix="mw_rof_")
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(os.environ["MW_DIR"], _d), exist_ok=True)
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


import webui

_ORIG = open(os.path.join(_ROOT, "src", "webui.py"), encoding="utf-8").read()
_ORIG_FILE = webui.__file__


def _run_on(extra):
    """在真实源码尾部注入 `extra`，对注入后的源码跑守卫。"""
    p = tempfile.mktemp(suffix=".py")
    try:
        with open(p, "w", encoding="utf-8") as f:
            f.write(_ORIG + extra)
        webui.__file__ = p
        try:
            webui._assert_readonly()
            return None
        except SystemExit as e:
            return str(e)
        except Exception as e:
            return f"{type(e).__name__}: {e}"
        finally:
            webui.__file__ = _ORIG_FILE
    finally:
        try:
            os.unlink(p)
        except OSError:
            pass


def _caught(extra, must_contain):
    msg = _run_on(extra)
    check(msg is not None, f"{must_contain} 未被拦下")
    check(must_contain in (msg or ""), f"拦截文案应含 {must_contain!r}，实得 {msg!r}")


# ---------- ① 真实源码不误报 ----------
check(_run_on("") is None, "① 真实源码不该被守卫误报")

# ---------- ② 各种装载写法都被拦 ----------
_caught('\nsetattr(object, "do_POST", None)\n', "动态装了 do_POST")
_caught('\nsetattr(object, "do_" + "POST", None)\n', "动态装了 do_POST")
_caught('\n_X = {};\n_X.__dict__["do_" + "POST"] = None\n', "下标赋值装了 do_POST")
_caught('\nsetattr(object, f"do_POS" f"T", None)\n', "动态装了 do_POST")
_caught('\n_VERB = "POST"\nsetattr(object, "do_" + _VERB, None)\n',
        "动态装了 do_POST")
_caught('\n_VERB = "POST"\nsetattr(object, f"do_{_VERB}", None)\n',
        "动态装了 do_POST")
# `%` 与 join 两种拼接法（2026-12-19 复审 P3-6）
_caught('\nsetattr(object, "do_%s" % "POST", None)\n', "动态装了 do_POST")
_caught('\nsetattr(object, "".join(["do_", "POST"]), None)\n',
        "动态装了 do_POST")
_caught('\nsetattr(object, "do_" + "".join(["POS", "T"]), None)\n',
        "动态装了 do_POST")

# ---------- ③ 折不出来不瞎猜 ----------
check(_run_on('\n_G = getattr(object, "HOLIDAYS", set())\n') is None,
      "③ 合法 getattr（名字不在 banned 里）不该被拦")
check(_run_on("\nobject.HOLIDAYS = 3\n") is None,
      "③ 普通属性赋值不该被拦")
# 裸变量（`_V = "POST"` 是模块级常量，可折叠成 "POST"）→ 结果不是 banned
# 名，**不得**误报成"装了 do_POST"。原先这里写成
# `is None or "..." in (... or "")` 是恒真断言，等于没测。
_m3 = _run_on('\n_V = "POST"\nsetattr(object, _V, None)\n')
check(_m3 is None,
      f"③ 可折叠但折出来不是 banned 名时不应误报，实得 {_m3!r}")
# 折不出的形态（局部变量 / 函数调用）保持原判据：不臆测成"一定安全"
# 也不硬拦 —— 这里钉住"不会凭空报错"（真都折得出是另一回事）
_m4 = _run_on('\ndef _name():\n    return "do_POST"\n'
              'setattr(object, _name(), None)\n')
check(_m4 is None,
      f"③ 折不出的函数调用实参不应被臆测成 banned，实得 {_m4!r}")
# `!r` 转换的真实值带引号，折叠它会**假阳性** → 必须不折
_m5 = _run_on('\nsetattr(object, f"do_{\'POST\'!r}", None)\n')
check(_m5 is None,
      f"③ 带 !r 转换的 f-string 不该被折成 banned（真实值带引号），"
      f"实得 {_m5!r}")

# ---------- ④ 折叠器本身在**两个**判据里都被用上 ----------
_src = open(os.path.join(_ROOT, "src", "webui.py"), encoding="utf-8").read()
check("def _fold_str(" in _src, "④ 源码里应有 `_fold_str` 折叠器")
check(_src.count("def _fold_str(") == 1,
      "④ 折叠器应唯一定义（别变成能被绕过的多副本）")
# ②（下标切片）与 ④（反射调用）两侧都要用折叠结果，否则拼接仍是绕过路径
_guard_body = _src[_src.index("def _assert_readonly("):
                  _src.index("def _mtime(", _src.index("def _assert_readonly("))]
# 数「调用」不是数「def」：定义行本身也算一次 `_fold_str(`，原先的
# `>= 3` 把定义算进去 → 实际只要求 2 处调用，判据形同虚设。
# 要求：除定义外至少 3 处调用（②下标切片、④反射参数、节点分发里各一处）。
_calls = [ln for ln in _guard_body.splitlines()
          if "_fold_str(" in ln and not ln.lstrip().startswith("def ")]
check(len(_calls) >= 3,
      f"④ 折叠器应至少被调用 3 处（下标/反射分发），实得 {len(_calls)}: "
      f"{_calls}")

print(f"ALL PASS (只读守卫拼接折叠 {_ok} 个断言)")
