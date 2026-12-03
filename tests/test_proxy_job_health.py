"""代理隧道任务健康判据（2026-12-04）。

marketproxy 是 ssh 命令行任务，不在 selfcheck `_jobs` 的脚本名/调度间隔
对账表里；原先它未加载/未运行没有任何信号，只能靠每日源健康检查间接
发现。这里只判 loaded + running，出口可用性仍由 [网络降级链] 覆盖。
"""
import ast
import os
import sys
import tempfile

os.environ["MW_DIR"] = tempfile.mkdtemp(prefix="mw_pxj_")
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(os.environ["MW_DIR"], _d), exist_ok=True)
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "src"))

import selfcheck as SC  # noqa: E402

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


check(SC._proxy_job_verdict(False, False, False)[0] == "skip",
      "未配置代理时应 skip，不能制造假红")
check(SC._proxy_job_verdict(True, False, False)[0] == "fail"
      and "未加载" in SC._proxy_job_verdict(True, False, False)[1],
      "配置了代理但任务未加载应 fail")
check(SC._proxy_job_verdict(True, True, False)[0] == "fail"
      and "未运行" in SC._proxy_job_verdict(True, True, False)[1],
      "任务已加载但没有进程应 fail")
_s, _m = SC._proxy_job_verdict(True, True, True)
check(_s == "ok" and "运行中" in _m, f"正常状态应 ok：{_s}/{_m}")

# 接线：`_main` 里必须有真正的 Call（注释掉会变红）
_src = open(os.path.join(_ROOT, "src", "selfcheck.py"),
            encoding="utf-8").read()
_main = next((n for n in ast.parse(_src).body
              if isinstance(n, ast.FunctionDef) and n.name == "_main"), None)
check(_main is not None, "selfcheck.py 里找不到 _main")
_calls = [n for n in ast.walk(_main)
          if isinstance(n, ast.Call)
          and isinstance(n.func, ast.Name)
          and n.func.id == "_proxy_job_verdict"]
check(_calls, "自检没有调用 `_proxy_job_verdict` —— 隧道任务健康无人看")

print(f"ALL PASS ({_ok} 断言)")
