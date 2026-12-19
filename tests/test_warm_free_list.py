#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""预热工具的板块列表优先走免费接口（不依赖代理/云端）。

## 为什么（2026-12-18）

出口机 `.190` 没了之后 `MW_PROXY` 指向的 socks 隧道不可用，预热每天
`rc=1`（`没取到任何板块代码（代理不可用？）`），自检跟着红
「上次预热 rc=1（list/members incomplete）」。

而免费接口 `data.eastmoney.com` 在生产容器里稳定全量（495/495、576/576），
预热却还在用自己那份 `_paged_codes(M.proxy_json, ...)` —— 典型的
「机制加了没接线」：analyze 走免费列表了，warm 没接。

## 钉死的判据

1. 免费接口取到 >=900 个代码 → 用它预热，**不碰**代理翻页
2. 免费接口只取到 <900（半途/失败）→ 回退代理翻页（不静默丢数据）
3. `MW_FREE_SECTORS=0` → 直接走代理翻页（应急开关仍有效）
4. 免费路径也走 `_warm_all`（`--limit`/失败判据同一份，不分叉）
"""
import importlib.util
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ["MW_FREE_SECTORS"] = "1"
os.environ["MW_PROXY"] = "socks5h://127.0.0.1:9"   # 必填，但不该被真的连
os.environ["MW_WARM_STATUS_FILE"] = tempfile.mktemp(
    prefix="mw_warmst_", suffix=".json")

_spec = importlib.util.spec_from_file_location(
    "mw_warm_members_fl", os.path.join(_ROOT, "tools", "warm_members.py"))
WM = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(WM)

sys.path.insert(0, os.path.join(_ROOT, "src"))
import marketlib as M

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


_orig_free = M._em_free_rows
_orig_paged = WM._paged_codes
_orig_warm = WM._warm_all
_orig_proxy = M.proxy_json
# ⚠️ 2026-12-19：`_run` 里有两条**日期相关**的早退：
#   · 非交易日 + 缓存 <5 天 → 跳过（`_nontrading_skip`）
#   · 今天已成功刷过 → 跳过（`_same_day_skip` + `_status_ok_today`）
# 本用例测的是「列表走免费接口」的接线，不该随墙钟/机器上真实缓存文件
# 变红：`[实测]` 2026-12-19 00:20（周六）全量跑 ① 报「非交易日…跳过」
# —— 缓存读的是仓库真实 `state/cache/members`（`_run` 里写死 `_ROOT`）。
# 这里把两条跳过判据钉成 False，只保留被测路径。
_orig_skip_nt = WM._nontrading_skip
_orig_skip_sd = WM._same_day_skip
_orig_ok_td = WM._status_ok_today
WM._nontrading_skip = lambda *a, **k: False
WM._same_day_skip = lambda *a, **k: False
WM._status_ok_today = lambda *a, **k: False

_trace = {"paged": 0, "warm": None, "proxy": 0}


def _mk_rows(n, prefix="BK"):
    return [{"f12": f"{prefix}{i:04d}", "f14": f"板块{i}"} for i in range(n)]


def _stub(free_counts, paged_codes=None):
    """让 _em_free_rows 按调用次数返回指定行数（各次用不同前缀保证不重叠）。"""
    seq = list(free_counts)
    _idx = [0]

    def _fake_free(fs, keys=None, budget_s=None):
        i = _idx[0]
        _idx[0] += 1
        n = seq[i] if i < len(seq) else seq[-1]
        pref = ("BK" if i == 0 else "BC")
        return _mk_rows(n, prefix=pref), n

    def _fake_paged(fetch, fs, **kw):
        _trace["paged"] += 1
        _c = paged_codes or ["BKP%04d" % i for i in range(950)]
        return (_c, True) if kw.get("with_meta") else _c

    def _fake_proxy(url, **kw):
        _trace["proxy"] += 1
        return {}

    def _fake_warm(codes, workers, limit=0, incomplete=False):
        _trace["warm"] = (list(codes), workers, limit, incomplete)
        return 0

    M._em_free_rows = _fake_free
    M.proxy_json = _fake_proxy
    WM._paged_codes = _fake_paged
    WM._warm_all = _fake_warm


try:
    # ---------- ① 免费接口 >=900：走免费，不碰代理翻页 ----------
    _trace.update(paged=0, warm=None, proxy=0)
    _stub([500, 576])
    _rc = WM._run(["--workers", "2", "--limit", "5"])
    check(_rc == 0, f"① rc 应为 0，实得 {_rc}")
    check(_trace["paged"] == 0,
          f"① 免费接口已取全时不该再走代理翻页，实得 {_trace['paged']} 次")
    check(_trace["warm"] is not None, "① 应调用 _warm_all")
    _codes, _workers, _limit, _inc = _trace["warm"]
    check(len(_codes) == 1076 and
          any(c.startswith("BK") for c in _codes) and
          any(c.startswith("BC") for c in _codes),
          f"① 传给 _warm_all 的代码应来自两个免费 fs（500+576），"
          f"实得 {len(_codes)}")
    check(_limit == 5, f"① --limit 应透传，实得 {_limit}")
    check(_inc is False, "① 免费路径的 incomplete 应为 False")

    # ---------- ② 免费接口半途（95 < 900）：回退代理翻页 ----------
    _trace.update(paged=0, warm=None, proxy=0)
    _stub([95, 0])
    _rc2 = WM._run(["--workers", "2"])
    check(_trace["paged"] >= 1,
          f"② 免费接口只给 <900 时应回退代理翻页，实得 {_trace['paged']} 次")
    check(_trace["warm"] is not None and len(_trace["warm"][0]) >= 900,
          f"② 回退后应预热代理翻页拿到的代码，实得 {_trace['warm']}")

    # ---------- ③ 开关 MW_FREE_SECTORS=0：不碰免费接口 ----------
    _calls = []
    _stub([500, 576])

    def _fake_free3(fs, keys=None, budget_s=None):
        _calls.append(fs)
        return _mk_rows(500), 500

    M._em_free_rows = _fake_free3
    _trace.update(paged=0, warm=None, proxy=0)
    os.environ["MW_FREE_SECTORS"] = "0"
    try:
        WM._run(["--workers", "2"])
    finally:
        os.environ["MW_FREE_SECTORS"] = "1"
    check(not _calls,
          f"③ MW_FREE_SECTORS=0 时不该调免费接口，实得 {_calls}")
    check(_trace["paged"] >= 1, "③ 开关关闭后应走代理翻页")

    # ---------- ④ 免费路径也走 _warm_all（--limit 截断同一处） ----------
    _trace.update(paged=0, warm=None, proxy=0)
    _stub([500, 576])
    _rc4 = WM._run(["--limit", "3"])
    check(_trace["warm"] is not None and _trace["warm"][2] == 3,
          f"④ 免费路径的 --limit 应经 _warm_all，实得 {_trace['warm']}")
    check(_rc4 == 0, f"④ rc 应为 0，实得 {_rc4}")

    # ---------- ⑤ 免费列表行数少于服务端 total：完整性判据必须咬住 ----------
    # ⚠️ 2026-12-19（复审 P2-2）：免费路径原先只靠 ">=900" 魔数，丢了与
    # 代理路径同款的 total 完整性判据。t:3 服务端说 576 行、实际只回 450
    # 行时，495+450=945 仍 >=900 → 报成功但约 126 个板块没预热。
    # 契约：有 total 且对不上 → 仍预热已取到的部分，但 incomplete=True（rc 按失败）。
    _trace.update(paged=0, warm=None, proxy=0)

    def _fake_free5(fs, keys=None, budget_s=None):
        if fs == "m:90+t:2":
            return _mk_rows(495, prefix="BK"), 495
        return _mk_rows(450, prefix="BC"), 576      # 少 126 行

    M._em_free_rows = _fake_free5
    _rc5 = WM._run(["--workers", "2"])
    check(_trace["warm"] is not None,
          "⑤ 仍应走免费路径预热已取到的部分")
    _w5 = _trace["warm"]
    check(_w5 and _w5[3] is True,
          f"⑤ total 对不上时 incomplete 必须为 True（否则残缺被报成成功），"
          f"实得 codes={len(_w5[0]) if _w5 else 0} incomplete="
          f"{_w5[3] if _w5 else None}")

    # total 对得上 → incomplete=False（别永远置 True）
    _trace.update(paged=0, warm=None, proxy=0)

    def _fake_free6(fs, keys=None, budget_s=None):
        if fs == "m:90+t:2":
            return _mk_rows(495, prefix="BK"), 495
        return _mk_rows(576, prefix="BC"), 576

    M._em_free_rows = _fake_free6
    WM._run(["--workers", "2"])
    check(_trace["warm"] and _trace["warm"][3] is False,
          f"⑤ total 对得上时 incomplete 应为 False，实得 {_trace['warm']}")
finally:
    M._em_free_rows = _orig_free
    M.proxy_json = _orig_proxy
    WM._paged_codes = _orig_paged
    WM._warm_all = _orig_warm
    WM._nontrading_skip = _orig_skip_nt
    WM._same_day_skip = _orig_skip_sd
    WM._status_ok_today = _orig_ok_td

print(f"ALL PASS (预热免费列表 {_ok} 个断言)")
