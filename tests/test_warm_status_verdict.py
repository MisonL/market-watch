"""预热任务状态判据（2026-12-04）。

## 现场

`tools/warm_members.py` 失败时只写 stderr 并返回非 0；launchd 不告警，
自检原先只看缓存空/陈旧 3 天 —— warm 连续失败最多静默 3 天（w3 P1）。

现在每次**完整**运行写 `state/cache/marketwarm_status.json`，自检在
08:4x 读它：rc≠0 或 >36h 未跑直接置红，走既有 webhook。

## 判据

① 缺文件/坏形状 -> unverified（不伪造失败）
② 时间戳在未来（时钟回拨）-> unverified
③ >36h 未跑 -> fail（任务未运行/被睡眠错过）
④ rc≠0 -> fail，带原因指向 marketwarm.err
⑤ rc=0 且新鲜 -> ok
⑥ 自检 `_main` 真的调用判据（AST，注释不算）
"""
import ast
import os
import sys
import tempfile
import time

os.environ["MW_DIR"] = tempfile.mkdtemp(prefix="mw_wstv_")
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


_NOW = 1_800_000_000.0


def _v(payload, now=_NOW, **kw):
    return SC._warm_status_verdict(payload, now=now, **kw)


# ① 缺状态/坏形状
check(_v(None)[0] == "unverified", "缺状态应 unverified（不能伪造失败）")
check(_v({})[0] == "unverified", "空 dict 应 unverified")
check(_v({"ts": "x"})[0] == "unverified", "坏时间戳应 unverified")
check(_v({"ts": _NOW, "rc": "x"})[0] == "unverified", "坏 rc 应 unverified")

# ② 未来时间戳
check(_v({"ts": _NOW + 3600, "rc": 0})[0] == "unverified",
      "未来时间戳应 unverified")

# ③ 超过 36h
_s, _m = _v({"ts": _NOW - 37 * 3600, "rc": 0})
check(_s == "fail" and "36h" in _m, f"37h 未跑应 fail：{_s}/{_m}")

# ③b 超过 36h 但期间没有交易日（长假/周末）-> 不判失败
_s, _m = _v({"ts": _NOW - 50 * 3600, "rc": 0}, trading_days_elapsed=0)
check(_s == "ok" and "无交易日" in _m,
      f"长假期间 50h 未跑应放行：{_s}/{_m}")
_s, _m = _v({"ts": _NOW - 50 * 3600, "rc": 0}, trading_days_elapsed=1)
check(_s == "fail", f"期间有 1 个交易日时 50h 未跑应 fail：{_s}/{_m}")
# rc 失败不能被“期间无交易日”放过
_s, _m = _v({"ts": _NOW - 50 * 3600, "rc": 2}, trading_days_elapsed=0)
check(_s == "fail" and "rc=2" in _m,
      f"跨长假的失败状态被放过了：{_s}/{_m}")
# 非交易日跳过的成功状态文案要区分“完整预热”
_s, _m = _v({"ts": _NOW - 3600, "rc": 0,
             "reason": "non-trading-day, cache fresh"})
check(_s == "ok" and "非交易日跳过" in _m,
      f"非交易日跳过的文案不对：{_s}/{_m}")

# ③c 交易日计数：周六到周一 = 1；国庆 10-01..10-07 = 0
import datetime as _dt
_sat = _dt.datetime(2026, 12, 5, 8, 30).timestamp()
_mon = _dt.datetime(2026, 12, 7, 9, 0).timestamp()
check(SC._trading_days_between(_sat, _mon) == 1,
      f"周六到周一应计 1 个交易日：{SC._trading_days_between(_sat, _mon)}")
# 周一 08:35 前，今天的预热还没到点，不能算“错过”
_mon_early = _dt.datetime(2026, 12, 7, 7, 0).timestamp()
check(SC._trading_days_between(_sat, _mon_early) == 0,
      f"周一 07:00 不应把今天算作错过：{SC._trading_days_between(_sat, _mon_early)}")
_mon_late = _dt.datetime(2026, 12, 7, 8, 40).timestamp()
check(SC._trading_days_between(_sat, _mon_late) == 1,
      f"周一 08:40 应把今天算作已到点：{SC._trading_days_between(_sat, _mon_late)}")
_oct1 = _dt.datetime(2026, 10, 1, 8, 30).timestamp()
_oct7 = _dt.datetime(2026, 10, 7, 20, 0).timestamp()
_oct8 = _dt.datetime(2026, 10, 8, 9, 0).timestamp()
check(SC._trading_days_between(_oct1, _oct7) == 0,
      f"国庆 10-01..10-07 不应计交易日：{SC._trading_days_between(_oct1, _oct7)}")
check(SC._trading_days_between(_oct1, _oct8) == 1,
      f"10-08 开市应计 1 个交易日：{SC._trading_days_between(_oct1, _oct8)}")

# ④ rc 非 0
_s, _m = _v({"ts": _NOW - 3600, "rc": 2, "reason": "proxy-down"})
check(_s == "fail" and "rc=2" in _m and "marketwarm.err" in _m,
      f"rc=2 应 fail 并指向日志：{_s}/{_m}")

# ④b 旧版无代理退出（rc=2，reason="proxy not configured"）：2026-12-23 起
# 无代理也走免费/直连通道预热，新版本不再产生这条状态。它是升级窗口里的
# 历史遗留 —— 换镜像时自检可能与新版 warm 同时启动，读到昨天旧版的 rc=2，
# 此时缓存通常还新鲜、新版预热马上覆盖，判红就是自造假告警。
# 所以按已废弃的部署形态放行 ℹ️（skip）；缓存是否失效由 [成分股缓存]
# 的 TTL/过期判据独立兜底。
_pxy = {"ts": _NOW - 3600, "rc": 2, "reason": "proxy not configured"}
_s, _m = _v(_pxy)
check(_s == "skip" and "旧版" in _m and "免费" in _m,
      f"旧版无代理退出状态应 skip/ℹ️：{_s}/{_m}")
# 旧状态放行不能顺带放过真正的代理故障（reason 不同照旧 fail）
_s, _m = _v({"ts": _NOW - 3600, "rc": 2, "reason": "proxy down"})
check(_s == "fail", f"代理坏了（reason 非旧口径）仍应 fail：{_s}/{_m}")
# rc=1（列表/成员不完整）也不能被旧口径放行
_s, _m = _v({"ts": _NOW - 3600, "rc": 1, "reason": "proxy not configured"})
check(_s == "fail", f"rc=1 即使 reason 撞旧口径也应 fail：{_s}/{_m}")

# ⑤ 成功且新鲜
_s, _m = _v({"ts": _NOW - 3600, "rc": 0})
check(_s == "ok" and "成功" in _m, f"rc=0 新鲜应 ok：{_s}/{_m}")

# ⑥ 接线：`_main` 里必须有真正的 Call（注释掉会变红）
_src = open(os.path.join(_ROOT, "src", "selfcheck.py"),
            encoding="utf-8").read()
_t = ast.parse(_src)
_main = next((n for n in _t.body
              if isinstance(n, ast.FunctionDef) and n.name == "_main"), None)
check(_main is not None, "selfcheck.py 里找不到 _main")
_calls = [n for n in ast.walk(_main)
          if isinstance(n, ast.Call)
          and isinstance(n.func, ast.Name)
          and n.func.id == "_warm_status_verdict"]
check(_calls, "自检没有调用 `_warm_status_verdict` —— warm 失败仍只能等缓存陈旧")

print(f"ALL PASS ({_ok} 断言)")
