#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""clist() 分页边界：**别去打不存在的页**，缺口要按真因补与报。

## 为什么值得单测

`[实测]` 2026-12-14 生产每轮都出现这三行（`logs/watch.log`）：

    [FEED] clist(m:90+t:2) 第 6 页重试 2 次仍失败（缺口由出口处统一报…已取 495 条）
    [FEED] clist(m:90+t:2) 名单不完整：已取 495/496 条（缺 1 个）
    [FEED] sector_rows(m:90+t:2) 缺口补扫…新增 0 行，并入后 495/496

当时在容器里对同一接口做了只读探针（`m:90+t:2`，`fid=f62`，`po=1`）：

    pn=1..4: 100 行   pn=5: 96 行   pn=6: 0 行   total=496   跨页重复=0

也就是说：**496 条只有 5 页，第 6 页起始偏移 500 已经越过 total，
服务端必然回空**。原实现照发这个请求，空包又被"还没取够 total"判成
「这一页失败」→ 走满 2 次重试（含 2s+6s 退避）→ 每轮每类板块白烧 8s，
日志还写成「重试 2 次仍失败」，读起来像源故障。

而 495/496 的真实成因是**跨页重复**：服务端按 `fid` 排序且存在并列值
（大量 f62=0.00 的板块）时，同一行可能落到相邻两页 —— 去重丢掉一条，
另一条被挤出窗口。这时再打下一页毫无意义（没有下一页），
正确的做法是**定向补取重复出现的那一页**。

## 本文件锁住什么

- ① 偏移已越过 `total` 的页**一个请求都不许发**，也不产生"重试失败"日志
- ② 跨页重复留下的缺口 -> 定向补取该页一次；补到就补齐，日志说重新增几行
- ③ 补取也补不出来 -> 仍如实报缺口，且说明是跨页重复（不是源故障）
- ④ 预算不够时不补取，但要留痕（预算不够 ≠ 源坏了）
- ⑤ 反面控制：把偏移守卫拿掉/把重复记账拿掉，①/② 必须变红
"""
import os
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
    """把 cj / _https_hosts / log 换成确定的桩，完全不离网。"""

    def __init__(self, pages, on_dup_page=None, pages_pz50=None):
        """`pages`：{pn: 行列表}；缺的页返回空。

        `on_dup_page`：`{pn: 第二次请求该页时返回的行}` —— 用来模拟
        "并列窗口每次请求错开"（补取能拿回被挤掉的那一行）。
        """
        self.calls = []
        self.logs = []
        self.pages = pages
        self.on_dup_page = on_dup_page or {}
        # 二级补取用：换页宽（50）时的分页表。None = 服务端忽略 pz（同一批行）
        self.pages_pz50 = pages_pz50
        self.seen = {}
        self._orig = (M.cj, M._https_hosts, M.log, M.data_cap,
                      M._fc_fail_get, M._kc_fail_get, M._retry_sleep)

    def _cj(self, url, *a, **k):
        pn = int(url.split("pn=")[1].split("&")[0])
        pz = int(url.split("pz=")[1].split("&")[0])
        self.calls.append(pn)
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


# ---------- ① 偏移越过 total 的页不许发请求 ----------
with _Harness(_full_pages()) as h:
    out, total = M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=PAGE, max_pn=12,
                         fid="f62", po=1, with_total=True)
check(len(out) == TOTAL, f"① 完整名单应为 {TOTAL} 条，实得 {len(out)}")
check(total == TOTAL, f"① total 应回传 {TOTAL}，实得 {total}")
check(h.calls == [1, 2, 3, 4, 5],
      f"① 不该请求第 6 页（偏移 500 已越过 total 496），实际请求序列 {h.calls}")
check(not any("页重试" in m for m in h.logs),
      f"① 不该出现「重试失败」日志（那是源故障的口径），实际 {h.logs}")
check(not any("名单不完整" in m for m in h.logs),
      f"① 名单是完整的，不该报不完整，实际 {h.logs}")

# ---------- ② 跨页重复留下的缺口 -> 定向补取该页 ----------
# 第 3 页把第 2 页的最后一行的 f12 又发了一次，于是唯一行只有 495。
_dup = _rows(200, 100)
_dup[0] = dict(_rows(199, 1)[0])          # 重复第 2 页的第 100 行
_pages2 = _full_pages()
_pages2[3] = _dup
# 补取第 3 页时服务端错开了并列窗口：不再重复第 2 页那一行，
# 于是窗口里补进了原先被挤掉的 BK299（正好 1 行）
_fix = _rows(200, 100)
with _Harness(_pages2, on_dup_page={3: _fix}) as h:
    out, total = M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=PAGE, max_pn=12,
                         fid="f62", po=1, with_total=True)
check(len(out) == TOTAL,
      f"② 补取后应补齐 {TOTAL} 条，实得 {len(out)}")
check(h.calls.count(3) == 2,
      f"② 应定向补取第 3 页一次（该页共请求 2 次），实际 {h.calls}")
check(6 not in h.calls, f"② 仍不该请求第 6 页，实际 {h.calls}")
check(any("定向补取新增 1 行" in m for m in h.logs),
      f"② 补到 1 行要如实说，实际 {h.logs}")

# ---------- ②b 同一页重取仍补不回 -> **换页宽**补回 ----------
# 实测 13:29 那轮就是这一种：第 4 页重复，重取同一页"新增 0 行"。
# 并列分界由 (页号, 页宽) 共同决定，换 50 行页宽能把边界挪开。
_flat = []
for _pn in range(1, 6):
    _flat.extend(_full_pages()[_pn])
_pages50 = {k: _flat[(k - 1) * 50: k * 50] for k in range(1, 11)}
with _Harness(_pages2, pages_pz50=_pages50) as h:   # 不设 on_dup_page
    out, total = M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=PAGE, max_pn=12,
                         fid="f62", po=1, with_total=True)
check(len(out) == TOTAL,
      f"②b 换页宽补取后应补齐 {TOTAL} 条，实得 {len(out)}")
check(any("换页宽" in m for m in h.logs),
      f"②b 换页宽补取的日志没留痕，实际 {h.logs}")

# ---------- ③ 补取也补不回来 -> 如实报缺口，且说明是跨页重复 ----------
# 服务端忽略换页宽（pages_pz50=None → 仍按 100 行那套返回）→ 两路都补不回
with _Harness(_pages2) as h:
    out, total = M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=PAGE, max_pn=12,
                         fid="f62", po=1, with_total=True)
check(len(out) == TOTAL - 1, f"③ 应停在 {TOTAL - 1} 条，实得 {len(out)}")
check(any("名单不完整" in m for m in h.logs),
      f"③ 缺口必须留痕，实际 {h.logs}")
check(any("跨页重复" in m for m in h.logs),
      f"③ 日志要说清成因是跨页重复（而不是源故障），实际 {h.logs}")
check(not any("页重试" in m for m in h.logs),
      f"③ 不该把跨页重复说成「重试失败」，实际 {h.logs}")

# ---------- ④ 预算不够时不补取，但要留痕 ----------
# 预算 1s：五页都是桩、瞬间返回，翻页跑得完，但补取前只剩 ~1s < 1.5s 门槛
with _Harness(_pages2) as h:
    out, total = M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=PAGE, max_pn=12,
                         fid="f62", po=1, budget_s=1.0, with_total=True)
check(h.calls.count(3) == 1,
      f"④ 预算不够时不该再补取第 3 页，实际 {h.calls}")
check(any("不补取" in m and "预算" in m for m in h.logs),
      f"④ 不补取也必须留痕并说清是预算不够，实际 {h.logs}")
check(len(out) == TOTAL - 1,
      f"④ 这轮应停在 {TOTAL - 1} 条（缺口按实披露），实得 {len(out)}")

# ---------- ⑥ `pz` 和服务端实际页大小不一致时，别提前收工 ----------
#
# `[实测]` 服务端把 `pz=500` 截到 100。偏移守卫若拿调用方传的 `pz` 算，
# 第 2 页就会算出 `500 >= 554` 直接 break —— 554 条只取到 200 条，
# 而且**一行日志都没有**（本轮自测抓到，初始实现真踩了这个）。
class _CapAt100(_Harness):
    """不理会 pz，永远按 100 行分页（真实服务端行为）。"""

    def _cj(self, url, *a, **k):
        pn = int(url.split("pn=")[1].split("&")[0])
        self.calls.append(pn)
        start = (pn - 1) * 100
        rows = _rows(start, min(100, max(0, TOTAL - start)))
        return {"rc": 0, "data": {"total": TOTAL, "diff": rows}}


with _CapAt100(_full_pages()) as h:
    out, total = M.clist("m:90+t:2", M.SECTOR_FIELDS, pz=500, max_pn=12,
                         fid="f62", po=1, with_total=True)
check(len(out) == TOTAL,
      f"⑥ pz=500 被服务端截成 100 时仍须取全 {TOTAL} 条，实得 {len(out)}")
check(h.calls == [1, 2, 3, 4, 5],
      f"⑥ 应恰好翻 5 页后停，实际 {h.calls}")

# ---------- ⑤ 反面控制：把重复记账拿掉，② 必须变红 ----------
_orig_clist_src = None
try:
    import inspect
    _src = inspect.getsource(M.clist)
    check("_dup_at" in _src,
          "⑤ clist 里必须有 _dup_at 记账 —— 没有它就无法定向补取")
    check("(pn - 1) * _pg >= _total" in _src,
          "⑤ clist 里必须有「偏移越过 total 就不请求」的守卫")
except Exception as e:                        # noqa: BLE001
    check(False, f"⑤ 读不到 clist 源码：{type(e).__name__}: {e}")

print(f"ALL PASS ({_ok} 断言)")
