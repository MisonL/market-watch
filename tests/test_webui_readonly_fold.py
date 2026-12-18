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

# ---------- ③ 折不出来不瞎猜 ----------
check(_run_on('\n_G = getattr(object, "HOLIDAYS", set())\n') is None,
      "③ 合法 getattr（名字不在 banned 里）不该被拦")
check(_run_on("\nobject.HOLIDAYS = 3\n") is None,
      "③ 普通属性赋值不该被拦")
check(_run_on('\n_V = "POST"\nsetattr(object, _V, None)\n') is None
      or "动态装了 do_POST" in (_run_on('\n_V = "POST"\nsetattr(object, _V, None)\n') or ""),
      "③ 未常量折叠的裸变量保持原判据（不臆测）")

# ---------- ④ 折叠器本身在**两个**判据里都被用上 ----------
_src = open(os.path.join(_ROOT, "src", "webui.py"), encoding="utf-8").read()
check("def _fold_str(" in _src, "④ 源码里应有 `_fold_str` 折叠器")
check(_src.count("def _fold_str(") == 1,
      "④ 折叠器应唯一定义（别变成能被绕过的多副本）")
# ②（下标切片）与 ④（反射调用）两侧都要用折叠结果，否则拼接仍是绕过路径
_guard_body = _src[_src.index("def _assert_readonly("):
                  _src.index("def _mtime(", _src.index("def _assert_readonly("))]
check(_guard_body.count("_fold_str(") >= 3,
      f"④ 折叠器应同时用于下标切片与反射参数（实得 "
      f"{_guard_body.count('_fold_str(')} 处）")

print(f"ALL PASS (只读守卫拼接折叠 {_ok} 个断言)")
