#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""clist() 分页边界：别去打不存在的页；缺口按**真因**补与报。

## 为什么值得单测

`[实测]` 2026-12-14 生产每轮都出现这三行（`logs/watch.log`）：

    [FEED] clist(m:90+t:2) 第 6 页重试 2 次仍失败（…已取 495 条）
    [FEED] clist(m:90+t:2) 名单不完整：已取 495/496 条（缺 1 个）

容器内只读探针实测（`m:90+t:2`，`fid=f62`，`po=1`）：

    pn=1..4: 100 行   pn=5: 96 行   pn=6: 0 行   total=496   跨页重复=0

496 条只有 5 页，**第 6 页起始偏移 500 已越过 total，服务端必然回空**。
原实现照发、把空包判成"这页失败"、走满 2 次重试（2s+6s 退避），每轮每类
板块白烧 8s，日志还写成「重试 2 次仍失败」，读起来像源故障。

而 495/496 的真因是**跨页重复**：按 `fid` 排序且存在并列值时，同一行可能
落到相邻两页 —— 去重丢一条、另一条被挤出窗口。

## 2026-12-15 的顺序调整

当天 20 次定向补取里 **18 次"新增 0 行"**：同一 URL 重取基本拿到同一批
重复行。所以补取顺序改成**先换页宽**（挪动并列边界）**、再退回原页重取**。

## 本文件锁住什么

- ① 偏移已越过 `total` 的页**一个请求都不许发**，也不产生"重试失败"日志
- ② 跨页重复 -> 先换页宽补；补到就补齐，**并且不再退回原页重取**（省一次请求）
- ②b 换页宽补不到 -> 退回原页重取（它偶尔能撞上不同的排列）
- ③ 两路都补不到 -> 如实报缺口，且说明成因是跨页重复（不是源故障）
- ④ 预算不够时不补取，但要留痕（预算不够 ≠ 源坏了）
- ⑥ `pz` 被服务端截断时不能提前收工
"""
import os

# 2026-12-17：免费板块接口会真打 data.eastmoney.com —— 本文件测的是
# **分页/缺口逻辑**，必须让它走原来的(桩)路径，别引入网络依赖。
os.environ.setdefault("MW_FREE_SECTORS", "0")
import sys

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


TOTAL = 496          # 行业板块的真实 total（实测 2026-12-14）
PAGE = 100


def _rows(base, n):
    return [{"f12": f"BK{base + i}", "f14": f"板块{base + i}",
             "f3": -1.0 - i * 0.01, "f62": -1e9 + i}
            for i in range(n)]


class _Harness:
    """把 cj / _https_hosts / log 换成确定的桩，完全不离网。

    `calls` 记 `(pz, pn)` —— 换页宽补取与主扫的页宽不同，必须分开看。
    """

    def __init__(self, pages, on_dup_page=None, pages_pz50=None):
        self.calls = []
        self.logs = []
        self.pages = pages
        self.on_dup_page = on_dup_page or {}
        self.pages_pz50 = pages_pz50
        self.seen = {}
        self._orig = (M.cj, M._https_hosts, M.log, M.data_cap,
                      M._fc_fail_get, M._kc_fail_get, M._retry_sleep)

    def _cj(self, url, *a, **k):
        pn = int(url.split("pn=")[1].split("&")[0])
        pz = int(url.split("pz=")[1].split("&")[0])
        self.calls.append((pz, pn))
        self.seen[(pz, pn)] = self.seen.get((pz, pn), 0) + 1
        if pz != PAGE and self.pages_pz50 is not None:
            return {"rc": 0, "data": {"total": TOTAL,
                                      "diff": self.pages_pz50.get(pn, [])}}
        if self.seen[(pz, pn)] > 1 and pn in self.on_dup_page:
            rows = self.on_dup_page[pn]
        else:
            rows = self.pages.get(pn, [])
        return {"rc": 0, "data": {"total": TOTAL, "diff": rows}}

    def __enter__(self):
        M.cj = self._cj
        M._https_hosts = lambda: ["https://stub.invalid/api/qt"]
        M.log = lambda msg, kind=None: self.logs.append(str(msg))
        M.data_cap = lambda b, what=None: b
        M._fc_fail_get = lambda: 0.0
        M._kc_fail_get = lambda: 0.0
        M._retry_sleep = lambda s: None
        return self

    def __exit__(self, *exc):
        (M.cj, M._https_hosts, M.log, M.data_cap,
         M._fc_fail_get, M._kc_fail_get, M._retry_sleep) = self._orig
        return False


def _full_pages():
    """真实形态：5 页，100/100/100/100/96，无重复。"""
    return {1: _rows(0, 100), 2: _rows(100, 100), 3: _rows(200, 100),
            4: _rows(300, 100), 5: _rows(400, 96)}


def _flat_all():
    out = []
    for pn in range(1, 6):
        out.extend(_full_pages()[pn])
    return out


def _pages50(flat=None):
    flat = flat if flat is not None else _flat_all()
    return {k: flat[(k - 1) * 50: k * 50] for k in range(1, 11)}


# 第 3 页把第 2 页的最后一行重发了一次 -> 唯一行只有 495
_dup = _rows(200, 100)
_dup[0] = dict(_rows(199, 1)[0])
_pages2 = _full_pages()
_pages2[3] = _dup

# ---------- ① 偏移越过 total 的页不许发请求 ----------
with _Harness(_full_pages()) as h:
    out, total = M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=PAGE, max_pn=12,
                         fid="f62", po=1, with_total=True)
check(len(out) == TOTAL, f"① 完整名单应为 {TOTAL} 条，实得 {len(out)}")
check(total == TOTAL, f"① total 应回传 {TOTAL}，实得 {total}")
check(h.calls == [(PAGE, n) for n in (1, 2, 3, 4, 5)],
      f"① 不该请求第 6 页（偏移 500 已越过 total 496），实际 {h.calls}")
check(not any("页重试" in m for m in h.logs),
      f"① 不该出现「重试失败」日志（那是源故障的口径），实际 {h.logs}")
check(not any("名单不完整" in m for m in h.logs),
      f"① 名单是完整的，不该报不完整，实际 {h.logs}")

# ---------- ② 跨页重复 -> **先换页宽**补回，且不再退回原页 ----------
# 50 行页宽下这一段是完整的（边界挪开了），一次就能补齐。
with _Harness(_pages2, pages_pz50=_pages50()) as h:
    out, total = M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=PAGE, max_pn=12,
                         fid="f62", po=1, with_total=True)
check(len(out) == TOTAL, f"② 换页宽补取后应补齐 {TOTAL} 条，实得 {len(out)}")
check(any("换页宽" in m for m in h.logs),
      f"② 换页宽补取要留痕，实际 {h.logs}")
check(any(("补 1 行" in m) for m in h.logs),
      f"② 补到几行要写清，实际 {h.logs}")
check(h.calls.count((PAGE, 3)) == 1,
      f"② 换页宽已经补到 -> 不该再退回原页重取（省一次请求），"
      f"第 3 页应只请求 1 次，实际 {h.calls}")
check(not any("原页重取" in m for m in h.logs),
      f"② 同上，日志里不该出现「原页重取」，实际 {h.logs}")
check(not any((PAGE, 6) == c for c in h.calls),
      f"② 仍不该请求第 6 页，实际 {h.calls}")

# ---------- ②b 换页宽补不到 -> 退回原页重取 ----------
# 服务端忽略页宽（pages_pz50=None）：宽度那两页带不出新行，退到原页时
# 排列刚好不同（on_dup_page），补到 1 行。
_fix = _rows(200, 100)
with _Harness(_pages2, on_dup_page={3: _fix}) as h:
    out, total = M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=PAGE, max_pn=12,
                         fid="f62", po=1, with_total=True)
check(len(out) == TOTAL, f"②b 原页重取后应补齐 {TOTAL} 条，实得 {len(out)}")
check(any("原页重取补 1 行" in m for m in h.logs),
      f"②b 原页重取补到要留痕，实际 {h.logs}")
check(h.calls.count((PAGE, 3)) == 2,
      f"②b 原页应被请求 2 次（主扫 + 兜底重取），实际 {h.calls}")

# ---------- ③ 两路都补不回来 -> 如实报缺口，且说明成因 ----------
with _Harness(_pages2) as h:
    out, total = M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=PAGE, max_pn=12,
                         fid="f62", po=1, with_total=True)
check(len(out) == TOTAL - 1, f"③ 应停在 {TOTAL - 1} 条，实得 {len(out)}")
check(any("名单不完整" in m for m in h.logs),
      f"③ 缺口必须留痕，实际 {h.logs}")
check(any("跨页重复" in m for m in h.logs),
      f"③ 日志要说清成因是跨页重复（而不是源故障），实际 {h.logs}")
check(any("两种补取都没补到" in m for m in h.logs),
      f"③ 两路都失败也要明说，实际 {h.logs}")
check(not any("页重试" in m for m in h.logs),
      f"③ 不该把跨页重复说成「重试失败」，实际 {h.logs}")

# ---------- ④ 预算不够时不补取，但要留痕 ----------
with _Harness(_pages2) as h:
    out, total = M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=PAGE, max_pn=12,
                         fid="f62", po=1, budget_s=1.0, with_total=True)
check(h.calls.count((PAGE, 3)) == 1,
      f"④ 预算不够时不该再补取第 3 页，实际 {h.calls}")
check(any("不补取" in m and "预算" in m for m in h.logs),
      f"④ 不补取也必须留痕并说清是预算不够，实际 {h.logs}")
check(len(out) == TOTAL - 1,
      f"④ 这轮应停在 {TOTAL - 1} 条（缺口按实披露），实得 {len(out)}")

# ---------- ⑥ `pz` 和服务端实际页大小不一致时，别提前收工 ----------
class _CapAt100(_Harness):
    """不理会 pz，永远按 100 行分页（真实服务端行为）。"""

    def _cj(self, url, *a, **k):
        pn = int(url.split("pn=")[1].split("&")[0])
        pz = int(url.split("pz=")[1].split("&")[0])
        self.calls.append((pz, pn))
        start = (pn - 1) * 100
        rows = _rows(start, min(100, max(0, TOTAL - start)))
        return {"rc": 0, "data": {"total": TOTAL, "diff": rows}}


with _CapAt100(_full_pages()) as h:
    out, total = M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=500, max_pn=12,
                         fid="f62", po=1, with_total=True)
check(len(out) == TOTAL,
      f"⑥ pz=500 被服务端截成 100 时仍须取全 {TOTAL} 条，实得 {len(out)}")
check([n for (_p, n) in h.calls] == [1, 2, 3, 4, 5],
      f"⑥ 应恰好翻 5 页后停，实际 {h.calls}")

# ---------- ⑧ 生产形态：pz=500 + 服务端截成 100 + 跨页重复 ----------
# 两路评审同指的一条 P1：`sector_rows` 传 pz=500、服务端截到 100，
# 而换页宽那步却按 `pz//2 = 250` 取页宽、按 `(pn-1)*500` 算窗口 ——
# 250 会被再截成 100（换宽等于没换），页号也整个错位，补取必然空回。
# 这条用例就是钉那个组合：主扫按 100 行翻页，只有 50 行页宽被尊重。
class _Cap500to100(_Harness):
    def _cj(self, url, *a, **k):
        pn = int(url.split("pn=")[1].split("&")[0])
        pz = int(url.split("pz=")[1].split("&")[0])
        self.calls.append((pz, pn))
        if pz == 50:
            return {"rc": 0, "data": {"total": TOTAL,
                                      "diff": self.pages_pz50.get(pn, [])}}
        return {"rc": 0, "data": {"total": TOTAL,
                                  "diff": self.pages.get(pn, [])}}


with _Cap500to100(_pages2, pages_pz50=_pages50()) as h:
    out, total = M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=500, max_pn=12,
                         fid="f62", po=1, with_total=True)
check(len(out) == TOTAL,
      f"⑧ pz=500 被截成 100 + 跨页重复时，也要靠 50 行页宽补回 {TOTAL} 条，"
      f"实得 {len(out)}")
check(any(p == 50 for (p, _n) in h.calls),
      f"⑧ 换页宽那步必须按**实测页大小的一半**（50）发请求，实际 {h.calls}")
check(not any(p == 250 for (p, _n) in h.calls),
      f"⑧ 不许按调用方 pz//2=250 发请求（会被服务端再截成 100，等于没换宽），"
      f"实际 {h.calls}")
check(any("换页宽（50）" in m for m in h.logs),
      f"⑧ 日志里的页宽要写 50，实际 {h.logs}")

# ---------- ⑨ 补取日志的措辞必须按"实际发过没有"写 ----------
# 2026-12-16 两轮评审各抓到一次：第一版拿预算余量反推，导致常见情形
# （宽页发了、原页被预算跳过）仍会编造"两种都试过"。
check(M._dup_note([], True, True) == "，两种补取都没补到",
      f"⑨ 两步都发过、都没结果 -> 两种都没补到，实得 {M._dup_note([], True, True)!r}")
check("只试了换页宽" in M._dup_note([], True, False),
      f"⑨ 只发了宽页 -> 不许说两种都试过，实得 {M._dup_note([], True, False)!r}")
check("只试了原页重取" in M._dup_note([], False, True),
      f"⑨ 只发了原页 -> 同上，实得 {M._dup_note([], False, True)!r}")
check("一次都没发" in M._dup_note([], False, False),
      f"⑨ 都没发（预算不够）-> 明说，实得 {M._dup_note([], False, False)!r}")
check("补 1 行" in M._dup_note(["换页宽（50）补 1 行"], True, False),
      f"⑨ 补到了就报补了多少，实得 {M._dup_note(['换页宽（50）补 1 行'], True, False)!r}")

# ---------- ⑩ 接线：宽页发了但预算耗尽 -> 原页真被跳过，日志不许编造 ----------
# 复评 P3：⑨ 只测纯函数，标记挪错位置仍会全绿。这条用**真时钟**钉住接线：
# `_cj` 对 50 行页宽各睡 2.6s，budget_s=4.0 -> 宽页两页发完已超预算，
# 原页那步必须看到 `_left3 <= 1.5` 而跳过。
import time as _time


class _SlowWidth(_Harness):
    def _cj(self, url, *a, **k):
        pn = int(url.split("pn=")[1].split("&")[0])
        pz = int(url.split("pz=")[1].split("&")[0])
        self.calls.append((pz, pn))
        if pz == 50:
            _time.sleep(2.6)
            return {"rc": 0, "data": {"total": TOTAL,
                                      "diff": self.pages_pz50.get(pn, [])}}
        return {"rc": 0, "data": {"total": TOTAL,
                                  "diff": self.pages.get(pn, [])}}


# 页宽那两页只回**已见过**的行（BK200..BK298），于是宽页补 0 行，
# 接着原页那步被预算挡住 —— 这才是要验的接线。
# 注意 `_dup` 是把第 3 页首行换成 BK199，被挤出去的是 **BK200**，
# 所以宽页那两页要从 BK201 起才"全已见"（BK200 会给 +1）。
_p50_nonew = {5: _rows(201, 50), 6: _rows(250, 49)}
with _SlowWidth(_pages2, pages_pz50=_p50_nonew) as h:
    out, total = M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=PAGE, max_pn=12,
                         fid="f62", po=1, budget_s=4.0, with_total=True)
check(h.calls.count((PAGE, 3)) == 1,
      f"⑩ 预算被宽页吃光后，原页不该再请求，实际 {h.calls}")
check(any("只试了换页宽" in m for m in h.logs),
      f"⑩ 日志必须说「只试了换页宽」，不能写「两种都没补到」，实际 {h.logs}")

# ---------- ⑪ 冷静期内不发补取请求（2026-12-16）----------
# 连续几轮 0 收获后进入冷静期：只报缺口、不烧请求（命中率实测约 10%）。
for _ in range(M._REPAIR_MIN_ROUNDS):
    M._repair_note("m:90+t:2", 0)
check(M._repair_bench("m:90+t:2") > 0, "⑪ 前置：该列表应已进冷静期")
with _Harness(_pages2, pages_pz50=_pages50()) as h:
    out, total = M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=PAGE, max_pn=12,
                         fid="f62", po=1, with_total=True)
check(len(out) == TOTAL - 1, f"⑪ 冷静期里缺口照实留在 {TOTAL - 1}，实得 {len(out)}")
check(not any(p == 50 for (p, _n) in h.calls),
      f"⑪ 冷静期内不许发换页宽请求，实际 {h.calls}")
check(h.calls.count((PAGE, 3)) == 1,
      f"⑪ 冷静期内也不许发原页重取，第 3 页应只请求 1 次，实际 {h.calls}")
check(any("只报不补" in m for m in h.logs),
      f"⑪ 冷静期必须留一行「只报不补」，实际 {h.logs}")
check(any("名单不完整" in m for m in h.logs),
      f"⑪ 冷静期不影响披露：缺口仍要报，实际 {h.logs}")
M._repair_note("m:90+t:2", 1)          # 补到一次 -> 解除冷静期，别影响后续用例

# ---------- ⑫ 盘中 total 收缩（496 -> 495）不许误报"短页" ----------
# 评审 P2（2026-12-17）：`_total` 原先只在第一页取一次。第一页说 496、
# 后面各页说 495 时，末页 95 行会被 `_page_short` 判成短页 → 每轮重试两次
# 仍"失败" → 报「已取 495/496」，还触发 sector_fill_gaps 为一个不存在的
# 缺口再补扫。
class _ShrinkTotal(_Harness):
    def _cj(self, url, *a, **k):
        pn = int(url.split("pn=")[1].split("&")[0])
        pz = int(url.split("pz=")[1].split("&")[0])
        self.calls.append((pz, pn))
        _tot = 496 if pn == 1 else 495          # 第一页说 496，其余说 495
        start = (pn - 1) * 100
        n = max(0, min(100, 495 - start))
        return {"rc": 0, "data": {"total": _tot, "diff": _rows_at(start, n)}}


def _rows_at(base, n):
    return [{"f12": f"BK{base + i}", "f14": f"板块{base + i}",
             "f3": -1.0, "f62": -1e9 + i} for i in range(n)]


with _ShrinkTotal({}) as h:
    out, total = M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=PAGE, max_pn=12,
                         fid="f62", po=1, with_total=True)
check(len(out) == 495, f"⑫ 应收下 495 条（不是 494），实得 {len(out)}")
check(total == 495, f"⑫ total 应跟到 495，实得 {total}")
check(not any("重试" in m for m in h.logs),
      f"⑫ total 收缩不该被当成短页去重试，实际 {h.logs}")
check(not any("名单不完整" in m for m in h.logs),
      f"⑫ 更不该报名单不完整，实际 {h.logs}")
check(h.calls.count((PAGE, 5)) == 1,
      f"⑫ 第 5 页只该请求一次，实际 {h.calls}")

# ---------- ⑦ 反面控制：源码里那三道判据都还在 ----------
import inspect

_src = inspect.getsource(M.clist)
check("(pn - 1) * _pg >= _total" in _src,
      "⑦ 必须有「偏移越过 total 就不请求」的守卫")
check("_dup_at" in _src, "⑦ 必须有重复页记账（没有它就无法定向补取）")
check("_page_sz=_pz2" in _src, "⑦ 必须有换页宽补取")
check("_pg = _pace or pz" in _src and "_pz2 = max(20, _pg // 2)" in _src,
      "⑦ 换页宽的页宽/窗口必须按实测 `_pace` 算，不能用调用方 `pz`"
      "（pz=500 被截成 100 时，250 会被再截一次，等于没换宽）")
check("_add2 == 0 and len(out) < _total" in _src,
      "⑦ 原页重取必须**只在换页宽没补到**时才跑（顺序即成本）")

print(f"ALL PASS ({_ok} 断言)")