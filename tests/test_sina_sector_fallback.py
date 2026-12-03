#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""板块列表的**源级降级**（新浪行业）—— 对齐缅A竞技场的两条硬约束：

    「多源适配器 + 显式降级链：主源失败自动切备用源，结果里带 source」
    「gap 不是 0：缺数据说明原因，绝不用 0 占位」

## 为什么要有这个文件

本仓库原来的"降级"只在**传输层**（代理 / firecrawl），源仍然是东财 ——
东财整站不可达时（2026-12-01~02 实况），`clist` 依旧全空，热点榜与
涨跌榜整段消失。竞技场的做法是**换源**：行业板块切新浪 `newSinaHy`，
并明确标注"降级源、无主力净流入"。

## 覆盖边界（本文件钉住，防止后来人扩大用途）

新浪只有 49 个**行业粗分类**，没有概念板块、没有 f62/f184（主力资金）、
没有 f104/f105（涨跌家数）、没有 f24（60 日涨幅）。因此降级行：

· 只允许进**涨跌榜**（纯当日涨跌幅）；
· 不允许进热点/启动榜（依赖 f24/量比/成分股/资金）；
· 缺失字段必须是 `None`，**不能补 0** —— 补 0 = 把「没数据」伪装成
  「资金持平/位置为零」；
· 正常池非空时**不得混排**（东财细分类 vs 新浪粗分类，两套口径）。
"""
import os
import sys
import tempfile

os.environ.setdefault("MW_DIR", tempfile.mkdtemp(prefix="mw_t_sinahy_"))

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "src"))

import analyze as A
import feeds
import hot

# 本文件的夹具只造 2 行，用于解析/降级链断言；默认最小行数阈值另测。
feeds.SINA_HY_MIN_ROWS = 2

_ok = 0


def check(cond, msg):
    global _ok
    if cond:
        _ok += 1
    else:
        print(f"  ❌ {msg}")
        sys.exit(1)


# 真实响应形态（GBK 解码后）：var 赋值 + JSON 对象，每行是逗号分隔串
_RAW = (
    'var S_Finance_bankuai_sinaindustry = {'
    '"new_blhy":"new_blhy,玻璃行业,19,13.44,0.42,3.2121,417720398,'
    '7417136180,sz300395,5.265,70.77,3.54,菲利华",'
    '"new_cbzz":"new_cbzz,船舶制造,8,13.06,-0.04,-0.3269,105591628,'
    '1788879684,sz300123,1.087,3.72,0.04,ST亚光"};'
)

# ---------- ① 解析：JS 赋值 -> clist 形状行 + 降级标记 ----------
_saved_curl = feeds._curl
feeds._SINA_HY_CACHE[0], feeds._SINA_HY_CACHE[1] = 0.0, None
feeds._curl = lambda *a, **k: _RAW
try:
    _rows = feeds.sina_sector_rows()
finally:
    feeds._curl = _saved_curl

check(len(_rows) == 2, f"应解析出 2 行，实得 {len(_rows)}")
_r = _rows[0]
check(_r["f12"] == "new_blhy" and _r["f14"] == "玻璃行业",
      f"代码/名称解析错误: {_r.get('f12')}/{_r.get('f14')}")
check(abs(_r["f3"] - 3.2121) < 1e-6, f"涨跌幅解析错误: {_r.get('f3')}")
check(abs(_r["f6"] - 7417136180.0) < 1, f"成交额解析错误: {_r.get('f6')}")
check(_r.get("_degraded") and _r.get("_flow_missing")
      and _r.get("_src") == "sina", "降级标记缺失 —— 下游无法区分来源")
check("f62" not in _r and "f184" not in _r and "f24" not in _r,
      "降级行补了不存在的字段 —— 下游会把它读成 0（gap 冒充 0）")

# 进程内缓存：60s 内第二次调用**不再打上游**（build_brief + 兜底各调一次）
feeds._curl = lambda *a, **k: "<html>blocked</html>"
try:
    check(len(feeds.sina_sector_rows()) == 2,
          "缓存未生效：第二次调用又打了上游（备用源被请求两遍）")
finally:
    feeds._curl = _saved_curl

# 响应不是预期形态 -> 空列表，不抛异常（先清缓存，否则会命中上面的缓存）
feeds._SINA_HY_CACHE[0], feeds._SINA_HY_CACHE[1] = 0.0, None
feeds._curl = lambda *a, **k: "<html>blocked</html>"
try:
    check(feeds.sina_sector_rows() == [], "非预期响应当返回空列表")
finally:
    feeds._curl = _saved_curl

# 半截响应（行数低于阈值）不得当权威降级源 —— 否则漏掉大半行业还标"已降级"
_seed_min = feeds.SINA_HY_MIN_ROWS
feeds.SINA_HY_MIN_ROWS = 20
feeds._SINA_HY_CACHE[0], feeds._SINA_HY_CACHE[1] = 0.0, None
feeds._curl = lambda *a, **k: _RAW
try:
    check(feeds.sina_sector_rows() == [],
          "只有 2 行时仍被当成降级源 —— 最小行数阈值没生效")
finally:
    feeds._curl = _saved_curl
    feeds.SINA_HY_MIN_ROWS = _seed_min
    feeds._SINA_HY_CACHE[0], feeds._SINA_HY_CACHE[1] = 0.0, None

# ---------- ② fetch_sectors：仅行业整段为空时启用 ----------
_sv_sr = hot.M.sector_rows
_sv_fb = feeds.sina_sector_rows
hot.M.sector_rows = lambda fs, **k: ([], None, False)
feeds.sina_sector_rows = lambda: [dict(x) for x in _rows]
try:
    _out = hot.fetch_sectors()
finally:
    hot.M.sector_rows = _sv_sr
    feeds.sina_sector_rows = _sv_fb

check(len(_out) == 2, f"降级行应为 2 条，实得 {len(_out)}")
check(all(x.get("_tag") == "ind" for x in _out),
      "降级行被标成了概念板块（新浪只有行业）")
_meta = dict(hot._LAST_SECTOR_META)
check(_meta.get("state") == "degraded",
      f"名单状态应为 degraded，实得 {_meta.get('state')!r}")
check(_meta.get("source") == "sina",
      f"source 应标 sina，实得 {_meta.get('source')!r}")
check(_meta.get("total") == 2, f"total 应为 2，实得 {_meta.get('total')!r}")

# ---------- ③ 降级行只进涨跌榜，且缺字段是 None 不是 0 ----------
_sv_fs = hot.fetch_sectors
hot.fetch_sectors = lambda: [dict(x, _tag="ind") for x in _rows]
hot._LAST_SECTOR_META.update({"state": "degraded", "total": 2,
                              "source": "sina"})
try:
    _res = hot.analyze(top=8)
finally:
    hot.fetch_sectors = _sv_fs

check(_res["strong"] == [] and _res["start"] == [],
      "降级行进了热点/启动榜 —— 它们没有 f24/量比/成分股/资金，名次是编的")
check([x["name"] for x in _res["top_up"]] == ["玻璃行业"],
      f"涨幅榜应只有玻璃行业，实得 {[x['name'] for x in _res['top_up']]}")
check([x["name"] for x in _res["top_dn"]] == ["船舶制造"],
      f"跌幅榜应只有船舶制造，实得 {[x['name'] for x in _res['top_dn']]}")
for _b in _res["top_up"] + _res["top_dn"]:
    check(_b.get("pct") is None and _b.get("inflow") is None
          and _b.get("f24") is None and _b.get("up") is None,
          f"降级行把缺失字段补成了 0: {_b.get('name')} "
          f"pct={_b.get('pct')!r} inflow={_b.get('inflow')!r} "
          f"f24={_b.get('f24')!r}")
check(_res["_sector_meta"].get("state") == "degraded",
      "analyze 的结果没带 degraded 状态 —— 推送无法标注")

# ---------- ④ 正常池非空时不混排 ----------
_sv4 = (hot.fetch_sectors, hot.members, hot.kline_stats)
hot.fetch_sectors = lambda: [
    dict(f12="BK1036", f14="半导体", f3=1.0, f6=9e8, f104=10, f105=5,
         f184=2.0, f69=1.0, f10=1.2, f8=1.0, f24=5.0, f62=3e8, f134=100,
         _tag="ind"),
    # 降级行涨得更多（3.21% > 1.0%）—— 若混排，它会抢走涨幅榜第一
    dict(_rows[0], _tag="ind"),
]
hot.members = lambda c: {"a", "b", "c", "d", "e", "f", "g", "h"}
hot.kline_stats = lambda *a, **k: (None, None)
try:
    _res4 = hot.analyze(top=8)
finally:
    (hot.fetch_sectors, hot.members, hot.kline_stats) = _sv4

_names4 = [x["name"] for x in _res4["top_up"]]
check("半导体" in _names4,
      f"正常池的板块没进涨幅榜: {_names4}")
check("玻璃行业" not in _names4,
      "正常池非空时降级行混进了涨跌榜（两套分类口径混排）")

# ---------- ⑤ 推送标注：degraded 必须明写"降级自新浪行业" ----------
_cov = A._sector_coverage({"pool": 0,
                           "_sector_meta": {"state": "degraded", "total": 49}})
check("降级自新浪行业" in _cov and "49" in _cov,
      f"推送标注没写明降级源/粗分类: {_cov!r}")
check("无资金" in _cov, f"推送标注没说明缺资金字段: {_cov!r}")

# ---------- ⑥ 降级行不受正常池 3 亿成交额门槛影响 ----------
# 盘前 f6=0（或极低）是常态；3 亿门槛只适用于东财正常池的微型板块过滤，
# 若先于 _degraded 分流，整条降级链会在盘前静默消失（2026-12-03 Codex P1）。
_sv6 = hot.fetch_sectors
hot.fetch_sectors = lambda: [dict(_rows[0], f6=0.0, _tag="ind"),
                             dict(_rows[1], f6=0.0, _tag="ind")]
try:
    _res6 = hot.analyze(top=8)
finally:
    hot.fetch_sectors = _sv6
_names6 = [x["name"] for x in _res6["top_up"] + _res6["top_dn"]]
check("玻璃行业" in _names6 and "船舶制造" in _names6,
      f"f6=0 的降级行被成交额门槛滤掉了: {_names6}")

print(f"ALL PASS (板块列表源级降级 {_ok} 个断言)")
