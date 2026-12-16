#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""板块源状态的独立落盘（state/sector_health.json）与面板读取。

## 为什么需要这个文件（2026-12-02 实测）

降级轮 `hot.analyze()` 返回 `pool=0`，`analyze_cached` **不写 hot_cache**
（刻意：避免缓存降级结果、源恢复后仍被推送复用）。于是东财整段不可达时，
面板读到的还是几小时前的旧缓存 —— `/api/boards` 显示"部分名单"而不是
"已降级到新浪行业"，归因误导。`hot.fetch_sectors()` 每轮落盘这个小文件，
`/api/boards` 的 `live` 字段据此说清**当前**数据源状态。

## 本文件锁住什么

① 降级轮：写入 state=degraded / source=sina / total=N
② 正常轮：写入 state=complete，且不带 source
③ 写盘失败**不能**影响取数（可观测性不许拖垮主链路）
④ webui.live_sector_health() 逐字段守卫：坏形状一律当未知、不抛
"""
import json
import os
import sys
import tempfile

os.environ.setdefault("MW_DIR", tempfile.mkdtemp(prefix="mw_t_sechealth_"))

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "src"))

import hot
import webui
from paths import p_state

_ok = 0


def check(cond, msg):
    global _ok
    if cond:
        _ok += 1
    else:
        print(f"  ❌ {msg}")
        sys.exit(1)


_PATH = p_state("sector_health.json")
_rows = [{"f12": "new_blhy", "f14": "玻璃行业", "f3": 1.0, "f6": 1e8,
          "_src": "sina", "_degraded": True, "_flow_missing": True}]

# ---------- ① 降级轮 ----------
_sv = (hot.M.sector_rows, hot._write_sector_health)
_sv_fb = getattr(__import__("feeds"), "sina_sector_rows")
hot.M.sector_rows = lambda fs, **k: ([], None, False)
__import__("feeds").sina_sector_rows = lambda: [dict(x) for x in _rows]
try:
    hot.fetch_sectors()
finally:
    hot.M.sector_rows = _sv[0]
    __import__("feeds").sina_sector_rows = _sv_fb

_d = json.loads(open(_PATH, encoding="utf-8").read())
check(_d.get("state") == "degraded", f"降级轮 state 应为 degraded: {_d}")
check(_d.get("source") == "sina", f"降级轮 source 应为 sina: {_d}")
check(_d.get("total") == 1, f"降级轮 total 应为 1: {_d}")
check(_d.get("sina_total") == 1 and _d.get("concept_rows") == 0,
      f"降级轮分源计数错误: {_d}")
check(isinstance(_d.get("ts"), int) and _d["ts"] > 0, "缺 ts")

# 面板读到的"当前状态"必须是降级
_live = webui.live_sector_health()
check(_live["state"] == "degraded" and _live["source"] == "sina",
      f"webui live 没读到降级状态: {_live}")
check(isinstance(_live["age_s"], int) and _live["age_s"] >= 0,
      f"webui live age_s 异常: {_live}")

# ---------- ② 正常轮 ----------
hot.M.sector_rows = lambda fs, **k: (
    [{"f12": f"BK{1000 + i}", "f14": f"板块{i}", "f3": 1.0}
     for i in range(496)], 496, True)
try:
    hot.fetch_sectors()
finally:
    hot.M.sector_rows = _sv[0]

_d2 = json.loads(open(_PATH, encoding="utf-8").read())
check(_d2.get("state") == "complete", f"正常轮 state 应为 complete: {_d2}")
check(_d2.get("source") == "eastmoney", f"正常轮 source 应为 eastmoney: {_d2}")
check(_d2.get("total") == 992, f"正常轮 total 应为两段之和 992: {_d2}")
check(_d2.get("sina_total") == 0, f"正常轮 sina_total 应为 0: {_d2}")

# ---------- ③ 写盘失败不影响取数 ----------
os.unlink(_PATH)
# 父路径是一个**普通文件**：`_atomic_write_json` 的 makedirs 必然失败，
# 这才是真实的"写不进去"（用不存在的目录不行——它会自动创建）。
_block = os.path.join(tempfile.mkdtemp(), "blocker")
open(_block, "w", encoding="utf-8").write("x")
_saved_const = hot.SECTOR_HEALTH
hot.SECTOR_HEALTH = os.path.join(_block, "sector_health.json")
hot.M.sector_rows = lambda fs, **k: (
    [{"f12": f"BK{1000 + i}", "f14": f"板块{i}", "f3": 1.0}
     for i in range(496)], 496, True)
try:
    _out3 = hot.fetch_sectors()
finally:
    hot.M.sector_rows = _sv[0]
    hot.SECTOR_HEALTH = _saved_const

# ⚠️ 2026-12-16：夹具自洽后每段回 496 行（原先各回 1 行），所以这里按
# "两段共 992 行"断言；顺带把失败信息改成只报条数 —— 原先把 992 行整个
# dump 出来，日志会被它刷掉。
check(isinstance(_out3, list) and len(_out3) == 992,
      f"写盘失败时 fetch_sectors 结果被影响（应有 992 行，实得 "
      f"{len(_out3) if isinstance(_out3, list) else type(_out3).__name__}）")
check(not os.path.exists(os.path.join(_block, "sector_health.json")),
      "写失败路径不应凭空造出文件")

# ---------- ④ webui 读取的逐字段守卫 ----------
for _bad, _name in (
        (None, "None"),
        ([1, 2], "list"),
        ({"state": "bogus", "ts": "x", "total": "y", "source": 3}, "全坏字段"),
        ({"state": "degraded", "ts": float("inf")}, "ts=inf"),
        ({"state": "degraded", "ts": 10 ** 400}, "ts=超大整数"),
):
    open(_PATH, "w", encoding="utf-8").write(json.dumps(_bad, allow_nan=True))
    try:
        _r = webui.live_sector_health()
    except Exception as _e:
        check(False, f"坏数据 {_name} 让 live_sector_health 抛了 {_e!r}")
    check(_r["state"] in (None, "degraded"), f"{_name}: state 未守卫 {_r}")

# 半截 JSON
open(_PATH, "w", encoding="utf-8").write('{"state": "deg')
try:
    _r = webui.live_sector_health()
    check(_r["state"] is None, f"半截 JSON 应回落未知: {_r}")
except Exception as _e:
    check(False, f"半截 JSON 让 live_sector_health 抛了 {_e!r}")

print(f"ALL PASS (板块源状态落盘与面板读取 {_ok} 个断言)")
