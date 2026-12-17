#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""免费板块接口（data.eastmoney.com/dataapi/bkzj）接入 clist 的判据。

## 为什么（2026-12-17）

东财 push2 被出口 IP 封后，板块数据整段走 firecrawl/keenable 云端（实测
459 次/天付费）。同一份东财数据的 `data.eastmoney.com` 这个域名**没被封**，
且一次请求给全量（行业 495 / 概念 576）。已用**已推送的实盘值**校准倍率：
f3/f24/f8/f10/f69/f184 定点 ×100，f6/f62/f66 原始元，f104/f105/f134 计数。

## 钉死的判据

1. 只有**主扫**（pz>=500 且 fid=f62, po=1）才走免费接口 —— 补扫用指定
   fid/po 的排序窗口，免费接口不认 fid/po，顶上去会把"锁死两端"锁错
2. 拿不到（None/形状不对/空）→ 静默落回原链路，不得抛
3. `MW_FREE_SECTORS=0` 可整段关闭（回滚开关）
4. 倍率与 total
"""
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_fs_")
os.environ["MW_DIR"] = _SANDBOX
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_SANDBOX, _d), exist_ok=True)
sys.path.insert(0, os.path.join(_ROOT, "src"))

import marketlib as M

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


# 校准值来自 2026-12-17 14:56 实盘：板块「其他通信设备」推送 +2.74% 等
_ROW = {"f12": "BK1215", "f13": 90, "f14": "通信", "f2": 630261,
        "f3": 160, "f6": 114706266004, "f8": 171, "f10": 93, "f24": -1981,
        "f62": 3596372224, "f66": 2220583424, "f69": 194,
        "f104": 96, "f105": 37, "f128": "汇源通信", "f134": 135, "f184": 314}
_PAYLOAD = {"rc": 0, "data": {"total": 1, "diff": [_ROW]}}

_calls = []
_orig = M._free_http_json
_orig_cj = M.cj


def _stub(url, timeout=15):
    _calls.append(url)
    return _PAYLOAD


M._free_http_json = _stub
try:
    # ---------- ① 主扫走免费接口 + 倍率 ----------
    M._SECTOR_CACHE.clear()
    out, tot = M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=500, fid="f62", po=1,
                       with_total=True)
    check(len(_calls) == 1, f"① 主扫应只调一次免费接口，实得 {len(_calls)}")
    check(tot == 1 and len(out) == 1, f"① 应返回 1 条/total=1，实得 {len(out)}/{tot}")
    r = out[0]
    check(abs(r["f3"] - 1.60) < 1e-9, f"① f3 160 -> 1.60，实得 {r['f3']}")
    check(abs(r["f24"] - (-19.81)) < 1e-9, f"① f24 -1981 -> -19.81，实得 {r['f24']}")
    check(abs(r["f184"] - 3.14) < 1e-9, f"① f184 314 -> 3.14，实得 {r['f184']}")
    check(r["f62"] == 3596372224, f"① f62 是原始元，实得 {r['f62']}")
    check(r["f6"] == 114706266004, f"① f6 是原始元，实得 {r['f6']}")
    check(r["f104"] == 96 and r["f105"] == 37, "① 涨跌家数原样")
    check(r["f14"] == "通信" and r["f12"] == "BK1215", "① 代码/名称原样")

    # ---------- ② 补扫式调用不得走免费 ----------
    _calls.clear()
    M.cj = lambda *a, **k: None
    try:
        M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=100, max_pn=1, fid="f3", po=0)
    except Exception:
        pass
    check(len(_calls) == 0,
          f"② 补扫（pz=100/fid=f3）不该调免费接口，实际调了 {len(_calls)} 次")

    # ---------- ③ 关闭开关 ----------
    os.environ["MW_FREE_SECTORS"] = "0"
    _calls.clear()
    try:
        M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=500, fid="f62", po=1)
    except Exception:
        pass
    check(len(_calls) == 0, f"③ MW_FREE_SECTORS=0 时应完全不调免费接口，实得 {len(_calls)}")

    # ---------- ④ 免费接口拿不到 -> 落回原路径不抛 ----------
    os.environ.pop("MW_FREE_SECTORS", None)
    M._free_http_json = lambda url, timeout=15: None
    try:
        _o = M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=500, fid="f62", po=1)
        check(_o == [] or isinstance(_o, list), "④ 落回路径应返回列表而非抛异常")
    except Exception as e:
        raise SystemExit(f"FAIL: ④ 免费失败时不该抛: {type(e).__name__}: {e}")

    # ---------- ⑤ 形状不对（缺 data/diff） -> None 不抛 ----------
    M._free_http_json = lambda url, timeout=15: {"rc": 0, "data": {}}
    try:
        M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=500, fid="f62", po=1)
    except Exception as e:
        raise SystemExit(f"FAIL: ⑤ 坏形状不该抛: {type(e).__name__}: {e}")
finally:
    M._free_http_json = _orig
    M.cj = _orig_cj
    os.environ.pop("MW_FREE_SECTORS", None)

# ---------- ⑥ 缺"下游真用"的字段才报警；缺 f20/f21/f66 不报 ----------
import datetime as _dt
_sand2 = tempfile.mkdtemp(prefix="mw_fs2_")
os.environ["MW_DIR"] = _sand2
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_sand2, _d), exist_ok=True)
import marketlib as M2

# 造一条**缺 f20/f21/f66** 的行（真实免费接口就是这样）
_row2 = {k: v for k, v in _ROW.items() if k not in ("f20", "f21", "f66")}
_row2.pop("f62")                       # 再删一个**下游真用**的字段
_pay2 = {"rc": 0, "data": {"total": 1, "diff": [_row2]}}
M2._free_http_json = lambda url, timeout=15: _pay2
_logs2 = []
_orig_log = M2.log
M2.log = lambda m, tag="": _logs2.append(m)
try:
    M2._em_free_rows("m:90+t:2")
finally:
    M2.log = _orig_log
_joined = " ".join(_logs2)
check("f20" not in _joined and "f21" not in _joined and "f66" not in _joined,
      f"⑥ 缺 f20/f21/f66 不该报警（下游 0 引用），实际日志 {_logs2}")
check("f62" in _joined,
      f"⑥ 缺下游真用的 f62 必须报警，实际日志 {_logs2}")
check("下游会拿到 None" in _joined, "⑥ 报警文案要说明后果")

# ---------- ⑦ 成分股（b:BKxxxx）也走免费接口 ----------
_calls2 = []
M._free_http_json = lambda url, timeout=15: (_calls2.append(url),
                                             {"rc": 0, "data": {
                                                 "total": 2, "diff": [
                                                     {"f12": "600001", "f14": "A"},
                                                     {"f12": "600002", "f14": "B"}]}})[1]
try:
    M._SECTOR_CACHE.clear()
    _got, _decl = M.clist("b:BK0451", "f12", budget_s=5, with_total=True)
finally:
    M._free_http_json = _orig
check(len(_calls2) == 1 and "code=b:BK0451" in _calls2[0],
      f"⑦ 成分股应走免费接口且带 code=b:…，实得 {_calls2}")
check(_decl == 2 and len(_got) == 2, f"⑦ 应返回 2 条/total=2，实得 {len(_got)}/{_decl}")
check("key=f12,f14" in _calls2[0],
      f"⑦ 成分股只请求需要的列，实得 {_calls2[0][-60:]}")

# ---------- ⑧ 行情类（1.000001）不得走免费接口 ----------
_calls3 = []
M._free_http_json = lambda url, timeout=15: (_calls3.append(url), None)[1]
try:
    M.cj = lambda *a, **k: None
    try:
        M.clist("1.000001", "f12,f14")
    except Exception:
        pass
finally:
    M._free_http_json = _orig
    M.cj = _orig_cj
check(not _calls3, f"⑧ 非板块/非成分股不得走免费接口，实得 {_calls3}")

print(f"ALL PASS ({_ok} 断言)")
