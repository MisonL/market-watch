#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""板块列表可用性探测必须与 `clist()` 同源：免费接口优先。

## 为什么（2026-12-18）

生产容器里 `push2*.eastmoney.com` 被出口策略挡死（实测 `code=000`），
板块列表 12-17 起改走 `data.eastmoney.com` 免费接口（实测 495/495 全量）。
但 `clist_available()` 仍旧只探测 push2 —— 探测与生产路径脱节：

`[实测]` 2026-12-18 22:11 自检轮：免费接口给 495 行，`clist_available()`
返回 False → 自检报「⚠️ clist 不可用 —— 本项本轮未验证」，`unverified`
从 1 涨到 2；同时每次探测在两台挡死的主机上白等 ~30s。

## 钉死的判据

1. 免费接口有数据 → 可用，source="free"，**不碰**云端探测
2. `MW_FREE_SECTORS=0` → 跳过免费接口，走云端探测（应急开关一致）
3. 免费接口空 → 回退云端探测（不把"免费源坏了"当成"板块列表不可用"）
4. 两路都失败 → False
5. 默认返回 bool（不破坏既有调用方），`with_source=True` 才给元组
"""
import os
import sys
import tempfile

_ROOT = tempfile.mkdtemp(prefix="mw_clav_")
os.environ["MW_DIR"] = _ROOT
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_ROOT, _d), exist_ok=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


import marketlib as M

_orig_free = M._em_free_rows
_orig_hosts = M._https_hosts
_orig_cj = M.cj
_orig_has = M._has_data

trace = {"free": 0, "cj": 0}


def _free(rows):
    def _f(fs, keys=None, budget_s=None):
        trace["free"] += 1
        return rows, len(rows)
    return _f


def _hosts():
    return ["https://push2.eastmoney.com/api/qt"]


def _cj(url, *a, **k):
    trace["cj"] += 1
    return {"data": {"diff": [{"f12": "BK1"}]}}


def _cj_dead(url, *a, **k):
    trace["cj"] += 1
    return None


def _has_data(d, key):
    return bool(isinstance(d, dict) and (d.get("data") or {}).get(key))


M._https_hosts = _hosts
M._has_data = _has_data
try:
    # ---------- ① 免费接口有数据 ----------
    os.environ.pop("MW_FREE_SECTORS", None)
    trace.update(free=0, cj=0)
    M._em_free_rows = _free([{"f12": f"BK{i}"} for i in range(495)])
    M.cj = _cj_dead
    check(M.clist_available() is True, "① 免费接口有数据时应返回 True")
    check(M.clist_available(with_source=True) == (True, "free"),
          "① source 应为 'free'")
    check(trace["cj"] == 0,
          f"① 免费命中后不该再探云端（白等 ~30s），实得 {trace['cj']} 次")

    # ---------- ② 应急开关关掉免费 ----------
    os.environ["MW_FREE_SECTORS"] = "0"
    trace.update(free=0, cj=0)
    M.cj = _cj
    check(M.clist_available() is True, "② 开关关闭后云端可用仍应 True")
    check(trace["free"] == 0, "② 开关关闭时不该调免费接口")
    check(M.clist_available(with_source=True) == (True, "clist"),
          "② 开关关闭后 source 应为 'clist'")
    os.environ.pop("MW_FREE_SECTORS", None)

    # ---------- ③ 免费接口空 → 回退云端 ----------
    trace.update(free=0, cj=0)
    M._em_free_rows = _free([])
    M.cj = _cj
    check(M.clist_available() is True, "③ 免费源空时应回退云端探测")
    check(trace["free"] == 1 and trace["cj"] >= 1,
          f"③ 应先试免费再试云端，实得 free={trace['free']} cj={trace['cj']}")
    check(M.clist_available(with_source=True) == (True, "clist"),
          "③ 回退成功时 source 应为 'clist'")

    # ---------- ④ 两路都失败 ----------
    trace.update(free=0, cj=0)
    M._em_free_rows = _free([])
    M.cj = _cj_dead
    check(M.clist_available() is False, "④ 两路都不可用应返回 False")
    check(M.clist_available(with_source=True) == (False, ""),
          "④ 不可用时 source 应为空串")

    # ---------- ⑤ 免费接口抛异常 → 不影响回退 ----------
    trace.update(free=0, cj=0)

    def _boom(fs, keys=None, budget_s=None):
        trace["free"] += 1
        raise RuntimeError("free boom")

    M._em_free_rows = _boom
    M.cj = _cj
    check(M.clist_available() is True, "⑤ 免费接口异常应回退云端，不应冒泡")
finally:
    M._em_free_rows = _orig_free
    M._https_hosts = _orig_hosts
    M.cj = _orig_cj
    M._has_data = _orig_has

print(f"ALL PASS (板块列表可用性探测 {_ok} 个断言)")
