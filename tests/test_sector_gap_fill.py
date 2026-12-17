#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""板块名单缺口补扫：残缺轮用**服务端排序**把榜单两端钉死。

## 为什么值得单测（2026-12-11 用户实报）

连续多日推送出现「仅取到 743/1063 个板块，名次不完整」。根因不是源挂了，
而是主扫按 f62 降序翻页时**尾页失败**（每页服务端硬上限 100 行，行业 496
+ 概念 567 要 11 页）。被丢的恰好是「流出最猛」「涨/跌两端」—— 榜单真正
要用的板块。clist 是服务端排序的：一页「按 f3 排好序的头 100」只需一次
请求就能把任意一端钉死，不依赖翻页运气。

## 本文件锁住什么

- 主扫残缺 -> 四个方向（f3 降/升、f62 升、f6 降）各补一页并并入、去重；
- 主扫完整 -> **一次补扫都不发**（正常轮零额外请求）；
- 预算耗尽 -> 不补扫、如实留痕；补扫失败的方向 -> 端状态为 False；
- 退避：重试之间必须真睡（2s/6s），预算放不下时放弃并留痕；
- 口径：partial + 两端锁定时，名次注记不再说「名次不完整」。
"""
import os

# 2026-12-17：免费板块接口会真打 data.eastmoney.com —— 本文件测的是
# **分页/缺口逻辑**，必须让它走原来的(桩)路径，别引入网络依赖。
os.environ.setdefault("MW_FREE_SECTORS", "0")
import sys
import tempfile

# 必须在 import marketlib/hot/analyze 之前定好数据目录：新增的
# analyze_cached 旧缓存用例要读/写 hot_cache.json，不能碰生产 state。
os.environ.setdefault("MW_DIR", tempfile.mkdtemp(prefix="mw_gapfill_"))

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "src"))

import marketlib as M

_ok = 0


def check(cond, msg):
    global _ok
    if cond:
        _ok += 1
    else:
        print(f"  ❌ {msg}")
        sys.exit(1)


TOTAL = 554          # 概念板块真实 total（2026-11-23 实测）
PAGE = 100           # 服务端硬页大小（pz=500 也被截到 100，2026-12-11 实测）
FAIL_PN = 6          # 主扫失败的尾页


def _mk_page(pn, total=TOTAL, size=PAGE, fid="f62"):
    start = (pn - 1) * size
    rows = []
    for i in range(start, min(start + size, total)):
        rows.append({"f12": f"BK{1000 + i}", "f14": f"板块{i}",
                     "f3": -1.0 - i * 0.01, "f6": 1e10 - i,
                     "f62": -1e9 + i, "f184": -5.0,
                     "_fid": fid, "_pn": pn})
    return {"rc": 0, "data": {"total": total, "diff": rows}}


class _Harness:
    """cj / 主机 / 日志 / 预算 / 退避 全桩，完全不离网、不真睡。"""

    def __init__(self, fail_pn=FAIL_PN, fill_rows=None, budget_left=90.0):
        self.calls = []           # [(fid, po, pn)]
        self.fill_events = []     # 补扫请求 [(fs, fid, po)]
        self.logs = []
        self.sleeps = []
        self.fail_pn = fail_pn    # 主扫该页起全部失败；None = 主扫完整
        self.fill_rows = fill_rows    # 补扫页内容；None = 默认完整一页
        # budget_left：常量，或按调用顺序消费的列表（末项会重复返回，
        # 用来验证「逐方向检查剩余预算」而不是只看起始值）。
        self.budget_left = budget_left
        self._budget_seq = (list(budget_left)
                            if isinstance(budget_left, (list, tuple))
                            else None)
        # 第一个补扫请求之后把全局剩余打到 drop_to 秒（验证「逐方向检查」用；
        # 只有显式打开 drop_budget_after_first_fill 的用例才需要设它）。
        self.drop_budget_after_first_fill = False
        self.drop_to = 0.0

    def __enter__(self):
        M.sector_round_reset()
        self.orig = (M.cj, M._https_hosts, M.log, M.data_left,
                     M._fc_fail_get, M._kc_fail_get, M._retry_sleep)
        M.cj = self._cj
        M._https_hosts = lambda: ["https://stub.invalid/api/qt"]
        M.log = lambda msg, kind=None: self.logs.append(str(msg))
        M.data_left = self._data_left
        M._fc_fail_get = lambda: 0.0
        M._kc_fail_get = lambda: 0.0
        M._retry_sleep = self.sleeps.append
        return self

    def __exit__(self, *a):
        (M.cj, M._https_hosts, M.log, M.data_left,
         M._fc_fail_get, M._kc_fail_get, M._retry_sleep) = self.orig
        return False

    def _data_left(self):
        if self._budget_seq:
            return (self._budget_seq.pop(0) if len(self._budget_seq) > 1
                    else self._budget_seq[0])
        return self.budget_left

    def _cj(self, url, **kw):
        fid = url.split("fid=")[1].split("&")[0]
        po = int(url.split("po=")[1].split("&")[0])
        pn = int(url.split("pn=")[1].split("&")[0])
        fs = url.split("fs=")[1].split("&")[0]
        self.calls.append((fid, po, pn))
        if not (fid == "f62" and po == 1):
            self.fill_events.append((fs, fid, po))
        if self.drop_budget_after_first_fill and not (fid == "f62" and po == 1):
            self.drop_budget_after_first_fill = False
            self.budget_left = self.drop_to
        if fid == "f62" and po == 1:
            # 主扫
            if self.fail_pn is not None and pn >= self.fail_pn:
                return {}          # 尾页瞬时失败（真实形态：空包）
            if (pn - 1) * PAGE >= TOTAL:
                return {"rc": 0, "data": {"total": TOTAL, "diff": []}}
            return _mk_page(pn)
        # 补扫（max_pn=1，只可能是 pn=1）
        if self.fill_rows is not None:
            rows = self.fill_rows(fid, po)
            if rows is None:
                return {}
            return {"rc": 0, "data": {"total": TOTAL, "diff": rows}}
        # ⚠️ 默认补扫页 = **完整一页 100 行**（服务端排序首页；覆盖度
        # 校验要求满页才允许记「锁定」）。内容刻意以**主扫已有的行**为主
        # （BK1000..BK1098，第 1/2 页的板块）再混 1 条新板块：
        #   · 去重断言必须能对「生产端 _seen 守卫被删」变红（2026-12-11
        #     评审 P3 实测：fixture 全是新 f12 时，删掉守卫测试依然 PASS）；
        #   · 服务端 total=554 是**去重后的板块总数**，fixture 不能凭空
        #     造出比它更多的板块，否则「补扫凑满 -> complete」会被误触发。
        _pg = []
        for _i in range(99):
            _pg.append({"f12": f"BK{1000 + _i}", "f14": f"主扫行{_i}",
                        "f3": 0.5, "f6": 1e9, "f62": -1e9,
                        "_fid": fid, "_po": po})
        _pg.append({"f12": f"BK9{fid}{po}", "f14": f"补扫{fid}{po}",
                    "f3": 9.9 if po else -9.9, "f6": 5e10, "f62": 1e9,
                    "_fid": fid, "_po": po})
        return {"rc": 0, "data": {"total": TOTAL, "diff": _pg}}


# ---------- ①主扫残缺 -> 四方向补扫并入、去重、端状态记录 ----------
with _Harness(fail_pn=FAIL_PN) as h:
    rows, total, complete = M.sector_rows("m:90+t:3", budget_s=180)
check(total == TOTAL, f"total 应 {TOTAL}，实得 {total}")
check(complete is False, "尾页失败后 complete 不得为 True（静默截断）")
_fids = {(c[0], c[1]) for c in h.calls if c[0] != "f62" or c[1] != 1}
check(_fids == {("f3", 1), ("f3", 0), ("f62", 0), ("f6", 1)},
      f"补扫方向不全：{_fids} —— 缺哪一端都会让对应榜单继续残缺")
_ids = [r["f12"] for r in rows if isinstance(r, dict)]
check(len(_ids) == len(set(_ids)), f"并入后 f12 重复：{len(_ids)} vs {len(set(_ids))}")
check(any(str(r.get("f12", "")).startswith("BK9") for r in rows),
      "补扫行没有并入 rows —— 榜单仍然只有主扫那部分")
# quiet 语义（2026-12-11 评审 P3）：主扫出口的「名单不完整」必须留，
# 补扫的四页（设计内部分取数）不得各刷一条。
_gap_logs = [s for s in h.logs if "名单不完整" in s]
check(len(_gap_logs) == 1,
      f"名单不完整日志应恰好 1 条（主扫），实得 {len(_gap_logs)} 条 —— "
      f"quiet 语义坏了：{_gap_logs}")
_ext = M.sector_extremes("m:90+t:3")
check(_ext == {"f3_hi": True, "f3_lo": True, "f62_out": True, "f6_hi": True},
      f"端状态应四向全 True，实得 {_ext}")
check(any("缺口补扫" in s for s in h.logs),
      f"补扫没有留痕：{h.logs}")
# Codex 评审 P1 的接线：f3 补扫行必须带窗口标记，否则 hot 的「过滤后
# 校准判定」永远数不到窗口行，两端会静默退回「名次不完整」。
# 标记是**布尔双键**（复审 P3-3）：同一板块出现在两个方向页时可同时置位。
_byk = {r.get("f12"): r for r in rows if isinstance(r.get("f12"), str)}
check(_byk.get("BK9f31", {}).get("_ext_f3_hi") is True
      and not _byk.get("BK9f31", {}).get("_ext_f3_lo"),
      "f3_hi 补扫行缺 _ext_f3_hi 标记（或方向打反）")
check(_byk.get("BK9f30", {}).get("_ext_f3_lo") is True
      and not _byk.get("BK9f30", {}).get("_ext_f3_hi"),
      "f3_lo 补扫行缺 _ext_f3_lo 标记（或方向打反）")
check("_ext_f3_hi" not in _byk.get("BK9f620", {})
      and "_ext_f3_lo" not in _byk.get("BK9f620", {}),
      "f62/f6 补扫行不该带 f3 窗口标记（只有 f3 两端参与涨跌榜校准）")
check(_byk.get("BK1000", {}).get("_ext_f3_hi") is True,
      "主扫已有的行也出现在补扫页时，没给它补上窗口标记 —— "
      "「本来就没缺」的板块会被校准计数漏掉")

# ---------- ②主扫完整 -> 零补扫请求 ----------
with _Harness(fail_pn=None) as h:
    rows2, total2, complete2 = M.sector_rows("m:90+t:3", budget_s=180)
check(complete2 is True, "主扫完整应 complete=True")
_extra = [c for c in h.calls if c[0] != "f62" or c[1] != 1]
check(not _extra, f"完整轮不该发补扫请求，实发 {_extra}")
check(M.sector_extremes("m:90+t:3") ==
      {"f3_hi": False, "f3_lo": False, "f62_out": False, "f6_hi": False},
      "完整轮的端状态应为全 False（从未补扫，不是'锁定'）")

# ---------- ③预算耗尽 -> 不补扫、留痕 ----------
with _Harness(fail_pn=FAIL_PN, budget_left=0.5) as h:
    rows3, total3, complete3 = M.sector_rows("m:90+t:3", budget_s=180)
_extra3 = [c for c in h.calls if c[0] != "f62" or c[1] != 1]
check(not _extra3, f"预算耗尽仍发补扫：{_extra3}")
check(any("补扫止于预算" in s for s in h.logs),
      f"预算止步没有留痕：{h.logs}")

# ---------- ③b富余不足地板 -> 不补扫（2026-12-14 地板 40s->8s）----------
# 补扫只花「剩余 − 8s」的富余；剩 8s 触发地板止步。40s 旧地板在 12-14
# 生产上把「主扫吃 ~100s、剩 8~19s」的轮次全部挡死 —— 那正是数据已到
# 1064~1070/1072 却仍报「名次不完整」的原因。
with _Harness(fail_pn=FAIL_PN, budget_left=8.0) as h:
    M.sector_rows("m:90+t:3", budget_s=180)
_extra3b = [c for c in h.calls if c[0] != "f62" or c[1] != 1]
check(not _extra3b, f"剩余 8s 仍补扫 —— 会吃穿地板：{_extra3b}")
check(any("补扫止于预算" in s for s in h.logs),
      f"地板止步没有留痕：{h.logs}")

# 地板下沿钉死：剩 9s 过地板、富余恰为 `_FILL_MIN_S`(1s) —— 门槛必须放行。
# 桩侧剩余是常量 9s，所以四方向齐发；生产上 9s 的预算是每个方向 1s、
# 直连 0.1~0.2s/页，通常只有第一个方向真正发出。本用例钉的是「门槛
# 允许 9s 起发」，与 8s 用例合起来把地板从两侧钉住（地板回退到 12/15
# 时这条变红）。
with _Harness(fail_pn=FAIL_PN, budget_left=9.0) as h:
    M.sector_rows("m:90+t:3", budget_s=180)
_extra3b1 = [c for c in h.calls if c[0] != "f62" or c[1] != 1]
check(len(_extra3b1) == 4,
      f"剩余 9s（富余恰 1s）应允许补扫四方向，实得 {_extra3b1}")

# 现场回归（12-14 推送轮实测：主扫吃剩 ~19s）：必须允许补扫四方向。
with _Harness(fail_pn=FAIL_PN, budget_left=19.0) as h:
    M.sector_rows("m:90+t:3", budget_s=180)
_extra3b2 = [c for c in h.calls if c[0] != "f62" or c[1] != 1]
check(len(_extra3b2) == 4,
      f"剩余 19s 应允许补扫四方向（直连快则几乎零成本），实得 {_extra3b2}")

# 生产调用链形态（第五轮复评 P3）：alert 先逐段补 f62_out、hot 再补
# f3 两端与成交额头部。19s 下八个方向（2 + 2×3）都要发得出去 ——
# 10~11s 窄带曾被 2s 最小预算挡掉第二段 f62_out，正是此用例防的形态。
# 假时钟按 1s/请求推进：轮级记账是真实累加值（不是即时桩下的空断言）；
# 真正的 24s 截断证据在 ⑰（8s/页）与 ⑭。
with _Harness(fail_pn=FAIL_PN, budget_left=19.0) as h:
    _now19 = [0.0]
    _oc19 = M._FILL_CLOCK
    _ocj19 = M.cj

    def _fc19():
        return _now19[0]

    def _sc19(url, **kw):
        _now19[0] += 1.0
        return _ocj19(url, **kw)

    M._FILL_CLOCK = _fc19
    M.cj = _sc19
    try:
        M.sector_rows("m:90+t:2", budget_s=180, fill_order=("f62_out",))
        M.sector_rows("m:90+t:3", budget_s=180, fill_order=("f62_out",))
        M.sector_fill_gaps("m:90+t:2")
        M.sector_fill_gaps("m:90+t:3")
        _ev19 = list(h.fill_events)
        _spent19 = M._FILL_SPENT[0]
    finally:
        M._FILL_CLOCK = _oc19
        M.cj = _ocj19
check(_ev19 == [("m:90+t:2", "f62", 0), ("m:90+t:3", "f62", 0),
                ("m:90+t:2", "f3", 1), ("m:90+t:2", "f3", 0),
                ("m:90+t:2", "f6", 1),
                ("m:90+t:3", "f3", 1), ("m:90+t:3", "f3", 0),
                ("m:90+t:3", "f6", 1)],
      f"19s 下生产调用链的补扫顺序/数量不符：{_ev19}")
check(abs(_spent19 - 8.0) < 1e-6,
      f"八个 1s/请求的补扫应记账 8s，实得 {_spent19}")
check(_spent19 <= 24.0,
      f"19s 调用链的轮级记账超出上限：{_spent19}s")

# ---------- ③c剩余 50s -> 允许补扫（预留 8s，单方向封顶 20s）----------
# 本用例不负责地板判别（8/9/19s 三条已负责），只钉「大富余时四方向齐发」。
with _Harness(fail_pn=FAIL_PN, budget_left=50.0) as h:
    M.sector_rows("m:90+t:3", budget_s=180)
_extra3c = [c for c in h.calls if c[0] != "f62" or c[1] != 1]
check(len(_extra3c) == 4,
      f"剩余 50s 应有富余补扫四方向（预留 8s），实得 {_extra3c}")

# ---------- ③d预算逐方向检查，不是只看起始值 ----------
# 第一个补扫请求发出后把剩余打到 8.5s：仍高于 8s 地板，但富余 0.5s
# 低于 `_FILL_MIN_S`(1s)，第二方向必须重新检查并止步。
with _Harness(fail_pn=FAIL_PN, budget_left=90.0) as h:
    h.drop_budget_after_first_fill = True
    h.drop_to = 8.5
    M.sector_rows("m:90+t:3", budget_s=180)
_extra3d = [c for c in h.calls if c[0] != "f62" or c[1] != 1]
check(len(_extra3d) == 1,
      f"预算应在第二个方向前重新检查并止步，实发 {_extra3d}")

# ---------- ③e最小可用值下沿：8.9s -> 停，9s -> 放行 ----------
# 8.9s（富余 0.9s）必须止步；与 9s 用例的放行合起来把 `_FILL_MIN_S`
# 收进 (0.9, 1.0]，防 1s 被静默改回 0.9 或其他更小值。
with _Harness(fail_pn=FAIL_PN, budget_left=90.0) as h:
    h.drop_budget_after_first_fill = True
    h.drop_to = 8.9
    M.sector_rows("m:90+t:3", budget_s=180)
_extra3e = [c for c in h.calls if c[0] != "f62" or c[1] != 1]
check(len(_extra3e) == 1,
      f"剩余 8.9s（富余 0.9s < 1s）应在第二方向前止步，实发 {_extra3e}")

# ---------- ④补扫失败的方向 -> 端状态 False，但其他方向不受影响 ----------
def _full_fill(fid, po):
    # 每个方向都给「足以证明是头部页」的极值（_page_has_extreme）：
    # f3 降页带全市场最大涨幅、f3 升页带最大跌幅、f62 升页带最小流入、
    # f6 降页带最大成交额。否则覆盖度/头部校验会拒绝锁定。
    _f3 = 9.9 if (fid, po) == ("f3", 1) else (
        -9.9 if (fid, po) == ("f3", 0) else 0.0)
    _f62 = -1e9 if fid == "f62" else 1e9
    _f6 = 5e10 if fid == "f6" else 1e9
    return [{"f12": f"F{fid}{po}_{i}", "f14": "x", "f3": _f3,
             "f6": _f6, "f62": _f62, "_fid": fid, "_po": po}
            for i in range(PAGE)]


def _fill_but_f3hi_dead(fid, po):
    if fid == "f3" and po == 1:
        return None     # 这一端失败
    return _full_fill(fid, po)


with _Harness(fail_pn=FAIL_PN, fill_rows=_fill_but_f3hi_dead) as h:
    M.sector_rows("m:90+t:3", budget_s=180)
_ext4 = M.sector_extremes("m:90+t:3")
check(_ext4["f3_hi"] is False and _ext4["f3_lo"] is True,
      f"失败端应单独记 False，实得 {_ext4}")

# ---------- ④c短页 -> 不锁定、不打窗口标记（复审 P2-2）----------
# 限流/截断返回的不足一页的包可能不是服务端排序头部，不能当「窗口」。
def _short_fill(fid, po):
    return [{"f12": f"S{fid}{po}", "f14": "短页", "f3": 1.0,
             "f6": 1e10, "f62": 1e9, "_fid": fid, "_po": po}]


with _Harness(fail_pn=FAIL_PN, fill_rows=_short_fill) as h:
    rows_s, _tot_s, _c_s = M.sector_rows("m:90+t:3", budget_s=180)
check(M.sector_extremes("m:90+t:3") ==
      {"f3_hi": False, "f3_lo": False, "f62_out": False, "f6_hi": False},
      "短页被当成了服务端排序首页并记为锁定 —— 会再次过度宣称校准")
check(any(str(r.get("f12", "")).startswith("S") for r in rows_s),
      "短页的行也应并入名单（它们仍是真实板块）")
check(any("短页未锁定" in s for s in h.logs),
      f"短页没有留痕：{h.logs}")

# ---------- ④d满页但不是头部 -> 同样不锁定（复审 P2-2）----------
# 100 行只是"没被截断"，不代表服务端排序的头部。页内极值低于池内极值
# 时（这里所有行都是普通值），校准窗口不成立。
def _nonhead_fill(fid, po):
    return [{"f12": f"N{fid}{po}_{i}", "f14": "非头部", "f3": -5.0,
             "f6": 0.0, "f62": 0.0, "_fid": fid, "_po": po}
            for i in range(PAGE)]


with _Harness(fail_pn=FAIL_PN, fill_rows=_nonhead_fill) as h:
    M.sector_rows("m:90+t:3", budget_s=180)
check(M.sector_extremes("m:90+t:3") ==
      {"f3_hi": False, "f3_lo": False, "f62_out": False, "f6_hi": False},
      "满页但非头部的包被记为锁定 —— 页内极值校验没有生效")

# ---------- ④b 补扫凑满 -> complete 重算为 True（评审 P3：原无覆盖）----------
# 主扫 5 页 500 条（total 554，缺 54），补扫四方向各返回含新行的页，
# 只要新增行 ≥54 就应重新判定 complete=True。
def _fill_big(fid, po):
    base = 5000 + (1 if po else 0) * 200 + {"f3": 0, "f62": 2, "f6": 3}[fid] * 40
    _f3 = 9.9 if (fid, po) == ("f3", 1) else (
        -9.9 if (fid, po) == ("f3", 0) else 0.0)
    return [{"f12": f"BK{base + i}", "f14": "x", "f3": _f3,
             "f6": (5e10 if fid == "f6" else 1e10),
             "f62": (-1e9 if fid == "f62" else 1e9),
             "_fid": fid, "_po": po}
            for i in range(60)]


with _Harness(fail_pn=FAIL_PN, fill_rows=_fill_big) as h:
    _r5, _t5, _c5 = M.sector_rows("m:90+t:3", budget_s=180)
check(_c5 is True,
      f"补扫后行数已 ≥total，complete 应重算为 True，实得 {_c5}"
      f"（rows={len(_r5)} total={_t5}）—— 若重算行被删，本断言应变红")

# ---------- ⑤退避：重试之间真睡 2s/6s ----------
with _Harness(fail_pn=2) as h:
    M.clist("m:90+t:3", "f12", pz=500, max_pn=3, fid="f62",
            budget_s=180)
check(h.sleeps[:2] == [2.0, 6.0],
      f"第 2 页两次重试的退避应为 [2.0, 6.0]，实得 {h.sleeps[:2]} —— "
      "零等待三连击正是「重试 2 次仍失败」的形态")

# ---------- ⑥退避放不下预算 -> 放弃重试并留痕（不得真睡）----------
with _Harness(fail_pn=1) as h:
    h.budget_left = 1.2      # 剩 1.2s < 退避 2s + 一次尝试
    got = M.clist("m:90+t:3", "f12", pz=500, max_pn=3, fid="f62",
                  budget_s=None)
check(h.sleeps == [], f"预算放不下仍睡了：{h.sleeps}")
check(any("退避放不下" in s or "预算已耗尽" in s for s in h.logs),
      f"预算放弃没有留痕：{h.logs}")

# ---------- ⑦口径：partial + 两端锁定 -> 不再说「名次不完整」 ----------
import analyze as A


def _note(meta_extra, unseen=0, pool=743):
    hot = {"_sector_meta": dict({"state": "partial", "total": 1063},
                                **meta_extra),
           "pool": pool, "members_unseen": unseen}
    return A._sector_coverage(hot)


_n1 = _note({"extremes_f3_ok": True})
check("名次不完整" not in _n1,
      f"两端已锁定时仍报「名次不完整」（反向误报）：{_n1}")
check("校准" in _n1, f"两端锁定的注记应说明已校准：{_n1}")
_n2 = _note({"extremes_f3_ok": False, "got": 1058})
check("名次不完整" in _n2 and "1058" in _n2,
      f"两端未锁定却不再提「名次不完整」或丢失实取分子：{_n2}")
# 旧缓存缺 `got`：实取行数不可核实，**不写数字** —— 拿 pool 冒充实取行数
# 正是用户实报「743/1063」的成因（Codex 评审 P2）。
_n6 = _note({"extremes_f3_ok": False}, pool=743)
check("743" not in _n6 and "个板块" not in _n6,
      f"缺 got 的旧缓存仍把 pool 冒充分子：{_n6}")
_n3 = _note({"extremes_f3_ok": True}, unseen=5)
check("成分股未取全" in _n3,
      f"成分股未评估的板块不进排序，注记必须保留那一层：{_n3}")
# 分子口径（2026-12-11）：注记要写**实取行数**（meta.got），不能拿 pool
# （过滤后的候选数）冒充 —— 用户看到的「仅取到 743/1063」正是这两个口径
# 混排的产物（743=pool，实际取到 1058）。
_n4 = _note({"extremes_f3_ok": True, "got": 1058}, pool=743)
check("1058" in _n4 and "743" not in _n4,
      f"注记分子必须用实取行数而不是池大小：{_n4}")
_n5 = _note({"extremes_f3_ok": False, "got": 1058}, pool=743)
check("1058" in _n5 and "743" not in _n5,
      f"未校准分支同样要用实取行数：{_n5}")
# 两个子句必须**同时**出现：主扫缺口与成分股缺口是两层独立的不全
# （复审 P3-5：原夹具 got 与 unseen 从不同时出现，这条没被锁住）。
_n7 = _note({"extremes_f3_ok": True, "got": 1058}, unseen=5)
check("1058" in _n7 and "成分股未取全" in _n7 and "名次仅供参考" in _n7,
      f"名单缺口与成分股缺口必须同时披露：{_n7}")

# ---------- ⑧hot.fetch_sectors 把端状态接进 _sector_meta ----------
import hot as H


class _SectorStub:
    def __init__(self, complete, ext):
        self.complete = complete
        self.ext = ext
        self.fill_flags = []      # fetch_sectors 传给 sector_rows 的 fill
        self.filled = []          # sector_fill_gaps 被调用的 fs
        self.seq = []             # 调用顺序 [("rows"|"fill", fs)]

    def sector_rows(self, fs, max_pn=8, fill=True, fill_order=None):
        self.seq.append(("rows", fs))
        self.fill_flags.append(fill)
        rows = [{"f12": "BK0001", "f14": "半导体", "f3": 1.0, "f6": 1e10,
                 "f62": 1e9, "f184": 5.0, "f24": 1.0}]
        return rows, 1, self.complete

    def sector_fill_gaps(self, fs, order=None):
        self.seq.append(("fill", fs))
        self.filled.append(fs)
        return None

    def sector_extremes(self, fs):
        return dict(self.ext)


for _tag, _fs, _complete, _ext, _want in (
        ("ind", "m:90+t:2", True, {}, None),        # 完整段天然满足
        ("con", "m:90+t:3", False,
         {"f3_hi": True, "f3_lo": True, "f62_out": True, "f6_hi": True},
         True),                                      # 残缺但四向补齐
        ("con", "m:90+t:3", False,
         {"f3_hi": True, "f3_lo": False, "f62_out": True, "f6_hi": True},
         False)):                                    # 缺 f3_lo -> 未锁定
    _orig_sr, _orig_se = M.sector_rows, M.sector_extremes
    _orig_sf = M.sector_fill_gaps
    _orig_de = M.data_expired
    _orig_ws = H._write_sector_health
    _stub = _SectorStub(_complete, _ext)
    M.sector_rows, M.sector_extremes = _stub.sector_rows, _stub.sector_extremes
    M.sector_fill_gaps = _stub.sector_fill_gaps
    M.data_expired = lambda: True      # 不进新浪降级分支
    H._write_sector_health = lambda meta: None
    try:
        H.fetch_sectors()
    finally:
        M.sector_rows, M.sector_extremes = _orig_sr, _orig_se
        M.sector_fill_gaps = _orig_sf
        M.data_expired = _orig_de
        H._write_sector_health = _orig_ws
    if _want is None:
        continue
    _got = H._LAST_SECTOR_META.get("extremes_f3_ok")
    check(_got is _want,
          f"fetch_sectors 的 extremes_f3_ok 应 {_want}，实得 {_got}"
          f"（ext={_ext}）")
check(H._LAST_SECTOR_META.get("extremes_f3_ok") is False,
      "两段合计判定：最后一段缺 f3_lo，全局必须未锁定")
# 两段主扫与补扫必须分两遍（复审 P2-4）：sector_rows 一律 fill=False，
# 补扫在 fetch_sectors 里对两个 fs 统一调用 —— 行业段的补扫不能挤占
# 概念段主扫的预算。
check(_stub.fill_flags and not any(_stub.fill_flags),
      "fetch_sectors 仍在 sector_rows 里就地补扫（fill=True）—— "
      "行业段会挤占概念段主扫预算")
check(set(_stub.filled) >= {"m:90+t:2", "m:90+t:3"},
      f"fetch_sectors 没有对两段统一补扫：{_stub.filled}")
# got 口径（评审 P3）：两段各 1 行 -> meta.got 必须等于 2（实取行数求和），
# 而不是 pool 或别的什么。
check(H._LAST_SECTOR_META.get("got") == 2,
      f"meta.got 应为两段实取行数之和 2，实得 {H._LAST_SECTOR_META.get('got')}")
# 调用顺序（复审 P3）：补扫必须发生在**两段主扫都结束之后** —— 把补扫
# 挪回第一段循环（旧的 P2-4 形态）时这里立刻变红。
_first_fill = next(i for i, e in enumerate(_stub.seq) if e[0] == "fill")
_rim_before = {e[1] for e in _stub.seq[:_first_fill] if e[0] == "rows"}
check({"m:90+t:2", "m:90+t:3"} <= _rim_before,
      f"补扫先于两段主扫完成：{_stub.seq[:6]}… —— "
      f"行业段补扫会挤占概念段主扫")

# ---------- ⑨webui 透传严格性（源码接线断言，评审 P3）----------
import pathlib
_w_src = pathlib.Path(__file__).resolve().parent.parent.joinpath(
    "src", "webui.py").read_text(encoding="utf-8")
check("extremes_f3_ok" in _w_src,
      "webui 没有透传 extremes_f3_ok —— 面板与推送口径会分叉")
check("ext_f3_gate" in _w_src and
      '_m.get("ext_f3_gate") is True' in _w_src,
      "webui 必须要求证据字段 ext_f3_gate（旧缓存缺键 -> 保守未锁定）")
check("members_unseen" in _w_src and "&& !unseen" in _w_src,
      "webui 未把 members_unseen 纳入 calib —— 会与推送「名次仅供参考」分叉")
check("涨跌两端已按全市场排序校准" in _w_src and
      "不代表全市场" in _w_src,
      "webui 卡片缺少 calib/非 calib 两档文案之一")

# ---------- ⑩ 过滤后的校准判定（复审 P1/P3-5）----------
# 补扫页只保证「服务端排序的头 100 原始行」在池里；涨跌榜排的是过滤后的
# kept_all。窗口行被成交额/成分股/去重过滤掉后若不足展示名额，第 3 名就
# 可能来自窗口之外 —— 「两端已校准」不再成立，必须降级。


def _gate_rows(n_up=3, up_tag=3, n_dn=3, dn_tag=3, low_amt=(), extra_up=0):
    out = []
    for i in range(n_up):
        out.append(dict(f12="BKU%d" % i, f14="涨%d" % i, f3=9.0 - i,
                        f6=(1e7 if i in low_amt else 5e8),
                        f62=1e8, f184=5.0, f24=-5.0, f10=1.0,
                        f8=1.0, f104=60, f105=5, f128="", f134=100,
                        _tag="ind",
                        _ext_f3_hi=(True if i < up_tag else None)))
    # 未标记的「主扫行」：排在窗口行之后、涨幅更低 —— 过滤/去重把窗口行
    # 挤掉后，它就会顶进 TOP3（这正是必须降级的形态）。
    for j in range(extra_up):
        out.append(dict(f12="BKE%d" % j, f14="涨E%d" % j,
                        f3=9.0 - n_up + 0.5 - 0.1 * j, f6=5e8,
                        f62=1e8, f184=5.0, f24=-5.0, f10=1.0,
                        f8=1.0, f104=60, f105=5, f128="", f134=100,
                        _tag="ind", _ext_f3_hi=None))
    for i in range(n_dn):
        out.append(dict(f12="BKD%d" % i, f14="跌%d" % i, f3=-9.0 + i,
                        f6=5e8, f62=1e8, f184=-5.0, f24=-5.0, f10=1.0,
                        f8=1.0, f104=5, f105=60, f128="", f134=100,
                        _tag="ind",
                        _ext_f3_lo=(True if i < dn_tag else None)))
    return out


def _gate(members_shared=(), **kw):
    _orig = (H.fetch_sectors, H.members, M.data_cap)
    H.fetch_sectors = lambda: _gate_rows(**kw)

    # 成分股集合默认彼此不重叠（hot 按成员重叠率去重，全同会被去成 1 条）；
    # members_shared 里的代码共用同一个集合，用来构造「去重合并窗口行」。
    def _mem(c):
        if c in members_shared:
            return set(range(100, 120))
        _b = sum(ord(ch) for ch in c) * 30
        return set(range(_b, _b + 20))

    H.members = _mem
    M.data_cap = lambda own, what="": -9        # 量比预算一进门就耗尽
    H._LAST_SECTOR_META.update({"state": "partial", "total": 1063,
                                "extremes_f3_ok": True, "got": 9})
    try:
        _r = H.analyze(top=8)
    finally:
        H.fetch_sectors, H.members, M.data_cap = _orig
        H._LAST_SECTOR_META.update({"state": "unknown", "total": 0})
    return _r["_sector_meta"].get("extremes_f3_ok")


check(_gate() is True,
      "窗口内三个涨幅 + 三个跌幅行都存活，校准判定应保持 True")
check(_gate(up_tag=2) is False,
      "涨幅窗口只剩 2 行存活仍宣称已校准 —— 第 3 名可能来自窗口之外")
check(_gate(dn_tag=2) is False,
      "跌幅窗口同理：存活不足 3 行必须降级")
check(_gate(n_up=2, up_tag=2) is False,
      "单边只有两个涨幅板块时不再宣称「两端已校准」—— 固定要求两端各 3 条"
      "窗口证据（Codex 复审 P1：min(3,len) 在空侧恒真）")
check(_gate(n_up=0, up_tag=0) is False,
      "涨幅侧为空仍宣称「两端已校准」—— 单边榜必须降级")
# 判别力（复审 P3-5）：若判定数的是**构造过滤前**的 rows，下面两条会变红。
check(_gate(n_up=4, up_tag=4, low_amt=(2, 3), extra_up=1) is False,
      "窗口行被成交额门槛滤掉、第 3 名由未标记行补位，仍宣称已校准 —— "
      "判定没看过滤后的池")
check(_gate(members_shared=("BKU1", "BKU2"), extra_up=1) is False,
      "窗口行被成分股去重合并后仍宣称已校准 —— 去重没有计入判定")

# ---------- ⑪ 旧缓存证据校验（复审 P2-1）----------
# 本批之前写下的 hot_cache 带 extremes_f3_ok=true 却没有过滤后判定；
# 部署后 TTL 窗口内读到旧缓存必须就地降级，不能等 300s 过期。
import json as _json
import time as _time
from pathlib import Path

os.makedirs(os.path.dirname(H.HOT_CACHE), exist_ok=True)


def _write_cache(gate):
    _m = {"state": "partial", "total": 100, "extremes_f3_ok": True,
          "got": 5}
    if gate is not None:
        _m["ext_f3_gate"] = gate
    Path(H.HOT_CACHE).write_text(_json.dumps({
        "ts": _time.time(),
        "data": {"strong": [], "start": [], "top_up": [],
                 "top_dn": [], "pool": 5, "_sector_meta": _m}}),
        encoding="utf-8")


def _read_cache():
    _o = H.analyze
    H.analyze = lambda top=8: (_ for _ in ()).throw(
        AssertionError("命中缓存却重算了"))
    try:
        return H.analyze_cached()
    finally:
        H.analyze = _o


_write_cache(gate=None)      # 旧缓存：无证据字段
_c_old = _read_cache()
check(_c_old["_sector_meta"]["extremes_f3_ok"] is False,
      "旧缓存缺 ext_f3_gate 仍带着「已校准」—— 部署后首个 TTL 窗口会误报")
check(_c_old.get("_cached") is not None, "旧缓存应命中并降级，而不是重算")
_write_cache(gate=True)      # 新缓存：证据字段齐全
_c_new = _read_cache()
check(_c_new["_sector_meta"]["extremes_f3_ok"] is True,
      "带证据字段的新缓存被误降级 —— 正常校准结果会被丢掉")

# ---------- ⑫ 补扫窗口行优先拉成分股（复审 P2-3）----------
# 窗口行 append 在各段 rows 末尾，原先预算耗尽时最先被丢，校准证据被
# 自己饿死。analyze 现在优先处理带标记的行。


def _prio_rows():
    out = []
    for i in range(6):          # 未标记行先出现
        out.append(dict(f12="U%d" % i, f14="普%d" % i, f3=-1.0 + i * 0.1,
                        f6=5e8, f62=1e8, f184=1.0, f24=-5.0, f10=1.0,
                        f8=1.0, f104=40, f105=20, f128="", f134=100,
                        _tag="ind"))
    for i in range(3):          # 窗口行在末尾
        out.append(dict(f12="W%d" % i, f14="窗%d" % i, f3=9.0 - i,
                        f6=5e8, f62=1e8, f184=5.0, f24=-5.0, f10=1.0,
                        f8=1.0, f104=60, f105=5, f128="", f134=100,
                        _tag="ind", _ext_f3_hi=True))
    return out


_calls = {"n": 0}


def _mem_short(c):
    _calls["n"] += 1
    if _calls["n"] > 6:
        return None             # 预算只够 6 个板块
    _b = sum(ord(ch) for ch in c) * 30
    return set(range(_b, _b + 20))


_o = (H.fetch_sectors, H.members, M.data_cap)
H.fetch_sectors, H.members = _prio_rows, _mem_short
M.data_cap = lambda own, what="": -9
H._LAST_SECTOR_META.update({"state": "partial", "total": 9,
                            "extremes_f3_ok": True, "got": 9})
try:
    _rp = H.analyze(top=8)
finally:
    H.fetch_sectors, H.members, M.data_cap = _o
    H._LAST_SECTOR_META.update({"state": "unknown", "total": 0})
check(any(x.get("_ext_f3_hi") for x in _rp["top_up"]),
      "成分股预算只够 6 个时窗口行没被优先处理 —— 校准证据被预算饿死")

# ---------- ⑬ 补扫方向按调用方排序 + 每 (fs,方向) 只补一次（复审 P1）----------
# 生产里 alert 比 hot 先跑（analyze 的 should_alert 在 analyze_cached 前）：
# alert 要 f62_out（主扫按 f62 降序，被截掉的正是流出尾部），hot 要 f3
# 两端（校准证据）。轮级预算有限，先试谁决定谁拿得到名额；两个调用方按
# (fs,方向) 记账，不重复请求对方已补过的方向。
with _Harness(fail_pn=FAIL_PN, budget_left=300.0) as h:
    M.sector_rows("m:90+t:2", budget_s=280,
                  fill_order=("f62_out", "f3_hi"))
    _alert_fills = [(c[0], c[1]) for c in h.calls
                    if not (c[0] == "f62" and c[1] == 1)]
check(_alert_fills[:2] == [("f62", 0), ("f3", 1)],
      f"alert 顺序下补扫应恰为 f62_out -> f3_hi，实得 {_alert_fills}")
check(("f3", 0) not in _alert_fills and ("f6", 1) not in _alert_fills,
      f"fill_order 之外的方向也被补了：{_alert_fills}")
check(M.sector_extremes("m:90+t:2").get("f3_hi") is True,
      "alert 顺序下 f3_hi 页满足覆盖度却没被锁定")

with _Harness(fail_pn=FAIL_PN, budget_left=300.0) as h:
    M.sector_rows("m:90+t:2", budget_s=280,
                  fill_order=("f62_out", "f3_hi"))
    _n_alert = len(h.calls)
    M.sector_fill_gaps("m:90+t:2")          # hot 的默认顺序
    _hot_fills = [(c[0], c[1]) for c in h.calls[_n_alert:]]
check(set(_hot_fills) == {("f3", 0), ("f6", 1)},
      f"hot 阶段应只补未试过的方向，实得 {_hot_fills} —— "
      f"重复补扫白花轮级预算，漏补则 f3 两端锁不住")

# ---------- ⑭ 8s/页（云兜底实测）下轮级上限不再饿死 f62_out（复审 P1 回归）----------
# 旧上限 12s：f3_hi+f3_lo 各 8s 已吃满，f62_out（alert 的流出尾部）永远
# 轮不到。用假时钟按 8s/请求记账，断言 24s 内第三方向能轮到、第四方向止步。
with _Harness(fail_pn=FAIL_PN, budget_left=300.0) as h:
    _now = [0.0]
    _orig_clock2 = M._FILL_CLOCK
    _orig_cj2 = M.cj

    def _fake_clock():
        return _now[0]

    def _slow_cj(url, **kw):
        _now[0] += 8.0
        return _orig_cj2(url, **kw)

    M._FILL_CLOCK = _fake_clock
    M.cj = _slow_cj
    try:
        M.sector_rows("m:90+t:3", budget_s=280)
    finally:
        M._FILL_CLOCK = _orig_clock2
        M.cj = _orig_cj2
    _dirs = [(c[0], c[1]) for c in h.calls
             if not (c[0] == "f62" and c[1] == 1)]
check(("f62", 0) in _dirs,
      f"8s/页下 f62_out 仍被饿死：{_dirs} —— alert 流出尾部会静默缺失")
check(("f6", 1) not in _dirs,
      f"轮级上限没起作用（f6_hi 也发了）：{_dirs}")
check(M._FILL_SPENT[0] <= 24.0,
      f"轮级记账超出上限：{M._FILL_SPENT[0]}s")

# ---------- ⑮ 主扫整段为空时不做第二次完整重扫（复审 P2）----------
# marketlib 只缓存成功结果；hot 第二遍若对空段"重取缓存"，实际会再翻最多
# 8 页 —— 源已失败的轮次里白烧预算并推迟 members。
_sr_calls = []
_fill_calls = []
_orig_all = (M.sector_rows, M.sector_fill_gaps, M.sector_extremes,
             M.data_expired, H._write_sector_health)


def _sr15(fs, budget_s=None, max_pn=8, fill=True, fill_order=None):
    _sr_calls.append((fs, fill))
    if fs == "m:90+t:2":
        return ([{"f12": "BK0001", "f14": "半导体", "f3": 1.0,
                  "f6": 1e10, "f62": 1e9, "f184": 5.0, "f24": 1.0}],
                1, True)
    return ([], None, False)      # 概念段整段空（限流/空包）


def _fg15(fs, order=None):
    _fill_calls.append(fs)


M.sector_rows, M.sector_fill_gaps = _sr15, _fg15
M.sector_extremes = lambda fs: {"f3_hi": False, "f3_lo": False,
                                "f62_out": False, "f6_hi": False}
M.data_expired = lambda: True
H._write_sector_health = lambda meta: None
try:
    H.fetch_sectors()
finally:
    (M.sector_rows, M.sector_fill_gaps, M.sector_extremes,
     M.data_expired, H._write_sector_health) = _orig_all
_con_rows = [c for c in _sr_calls if c[0] == "m:90+t:3"]
check(len(_con_rows) == 1,
      f"概念段空结果被重扫了 {len(_con_rows)} 次（只该有第一遍那次）—— "
      f"源失败轮会白烧一整轮翻页")
check("m:90+t:3" not in _fill_calls,
      "空结果段仍进了补扫（没有缓存可补，纯浪费）")
check(len([c for c in _sr_calls if c[0] == "m:90+t:2"]) == 2,
      f"正常段的第二遍重取缓存没了：{_sr_calls}")

# ---------- ⑯ 双键标记经 hot_cache 落盘投影/JSON 往返后保持（复审 P3）----------
import json as _json
_proj = H._slim_for_cache(
    {"top_up": [{"f12": "BK1", "_ext_f3_hi": True, "_ext_f3_lo": False,
                 "mem": {3, 1, 2}}]})
_rt = _json.loads(_json.dumps(_proj, ensure_ascii=False))
_r0 = _rt["top_up"][0]
check(_r0.get("_ext_f3_hi") is True and _r0.get("_ext_f3_lo") is False,
      f"双键标记经落盘投影/JSON 往返丢了：{_r0}")
check(_r0.get("mem") == [1, 2, 3],
      f"mem 集合没有投影成排序列表：{_r0.get('mem')!r}")

# ---------- ⑰ alert 先跑时第二段 fs 的 f62_out 不能被饿死（第三轮复评 P1）----------
# alert 逐 fs 扫描（先行业后概念），只补 f62_out；8s/页时两段共 16s，
# 仍在 24s 轮级上限内。旧行为（alert order 含 f3）下第一个 fs 就吃满
# 24s，概念段的 f62_out 一次都不会发 —— 概念主扫按 f62 降序，被截掉的
# 正是最大流出尾部。
with _Harness(fail_pn=FAIL_PN, budget_left=300.0) as h:
    _now4 = [0.0]
    _oc4 = M._FILL_CLOCK
    _ocj4 = M.cj

    def _fc4():
        return _now4[0]

    def _sc4(url, **kw):
        _now4[0] += 8.0
        return _ocj4(url, **kw)

    M._FILL_CLOCK = _fc4
    M.cj = _sc4
    try:
        M.sector_rows("m:90+t:2", budget_s=280, fill_order=("f62_out",))
        M.sector_rows("m:90+t:3", budget_s=280, fill_order=("f62_out",))
        M.sector_fill_gaps("m:90+t:2")      # hot 的默认顺序（f3 优先）
        M.sector_fill_gaps("m:90+t:3")
    finally:
        M._FILL_CLOCK = _oc4
        M.cj = _ocj4
    _ev = list(h.fill_events)
check(("m:90+t:2", "f62", 0) in _ev and ("m:90+t:3", "f62", 0) in _ev,
      f"两段的 f62_out 没有都补到：{_ev} —— 第二段的流出尾部仍会静默缺失")
check([e for e in _ev if e[0] == "m:90+t:2" and e[1] == "f3"] == [("m:90+t:2", "f3", 1)],
      f"16s 后应只够 ind 再补一个 f3 方向，实得 {_ev}")
check(M._FILL_SPENT[0] <= 24.0,
      f"轮级记账超出上限：{M._FILL_SPENT[0]}s")
# alert.py 的接线本身（行为用例走的是 sector_rows 直调，管不到调用点）
_a_src = pathlib.Path(__file__).resolve().parent.parent.joinpath(
    "src", "alert.py").read_text(encoding="utf-8")
check('fill_order=("f62_out",)' in _a_src,
      "alert 的补扫方向不是仅 f62_out —— 8s/页时第二个 fs 会被饿死")

# ---------- ⑱ fill_order 去重/未知键/裸字符串防御（第三轮复评 P3）----------
with _Harness(fail_pn=FAIL_PN, budget_left=300.0) as h:
    M.sector_rows("m:90+t:2", budget_s=280,
                  fill_order=("f62_out", "f62_out", "bogus", "f3_hi"))
    _fills18 = [(c[0], c[1]) for c in h.calls
                if not (c[0] == "f62" and c[1] == 1)]
check(_fills18 == [("f62", 0), ("f3", 1)],
      f"重复/未知方向键应去重+忽略，实得 {_fills18}")
with _Harness(fail_pn=FAIL_PN, budget_left=300.0) as h:
    M.sector_rows("m:90+t:2", budget_s=280, fill_order="f62_out")
    _fills18b = [(c[0], c[1]) for c in h.calls
                 if not (c[0] == "f62" and c[1] == 1)]
check(_fills18b == [("f62", 0)],
      f"裸字符串 fill_order 被拆成字符吃掉了：{_fills18b}")

print(f"PASS sector_gap_fill ({_ok} 断言)")
