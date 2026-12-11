"""板块榜必须把「名单完整度」说出来（2026-11-29，Codex 审查发现）。

## 现场

`hot.fetch_sectors()` 一直在算 `complete`/`total`：

    got, _tot, _complete = M.sector_rows(fs, max_pn=8)

但两个值都被 `_` 丢弃 —— 缓存里没有、`/api/boards` 没有、面板更没有。
后果是「今日涨幅 TOP3」可能只在**已取到的部分板块**里排名，而面板上
一个字都不说，看起来和完整时一模一样。

这正是 2026-11-28 用户报的那一类：「公交 +5.56% 同时占了涨幅榜和跌幅榜」。
名单缺一大截时名次必然失真，但界面必须自己说出来 ——
**空/残缺有资格被当成结论，但它必须能被看见**。

## 判据

真跑 `webui.api("/api/boards", {})`，喂两份 hot_cache：
  · `_sector_meta.complete=False` -> 返回 `complete: False` 且带总数
  · `complete=True` / 缺字段 -> 返回 `None`（不谎报"完整"）
  · 形状坏（`"complete": "yes"`）-> `None`（坏值当未知，不猜）
"""
import json
import os
import shutil
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_complete_")
os.environ["MW_DIR"] = _SANDBOX
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


import webui  # noqa: E402

CACHE = os.path.join(_SANDBOX, "state", "hot_cache.json")
os.makedirs(os.path.dirname(CACHE), exist_ok=True)


def _write(data):
    with open(CACHE, "w", encoding="utf-8") as f:
        json.dump({"ts": 1, "data": data}, f, ensure_ascii=False)


def _rows(extra=None):
    """缓存 `data` 的形状：`top_up` 等是**顶层键**（不是嵌套在 rows 里）。"""
    d = {"top_up": [{"name": "公交", "chg": 5.56}],
         "top_dn": [], "strong": [], "start": []}
    if extra:
        d.update(extra)
    return d


# 1) 不完整：必须透传 False + 服务端总数
_write(_rows({"_sector_meta": {"state": "partial", "total": 496}}))
r = webui.api("/api/boards", {})
check(r.get("sector_state") == "partial",
      f"确认不完整没有透传出来：{r.get('sector_state')!r}")
check(r.get("total") == 496, f"总数丢了：{r.get('total')!r}")
check(r["rows"]["top_up"][0]["name"] == "公交", "榜单本身不该被影响")

# 2) 完整：True
_write(_rows({"_sector_meta": {"state": "complete", "total": 496}}))
check(webui.api("/api/boards", {})["sector_state"] == "complete", "完整时没标 complete")

# 2b) **无法确认 ≠ 确认少了**：total 未知时只能是 unknown
_write(_rows({"_sector_meta": {"state": "unknown", "total": 0}}))
check(webui.api("/api/boards", {})["sector_state"] == "unknown",
      "unknown 被吞掉了")

# 3) 老缓存（没有 _sector_meta）：必须是 None，**不能假装完整**
#
# 2026-12-11（Codex 复审发现）：这里原先只断言 `sector_state is None`，
# 而缺 meta 的路径当时会抛 UnboundLocalError（`_unseen` 只在
# `isinstance(_m, dict)` 分支里赋值），被兜底 `except` 吞掉后返回的
# 恰好也是 `sector_state=None` —— 断言绿着，**整块榜单其实被清空了**。
# 兜底值与被测值撞车，等于没测。必须同时钉住「行还在」。
_write(_rows())
r = webui.api("/api/boards", {})
check(r["sector_state"] is None,
      "缺完整度字段时应为 None（未知），不许当成完整")
check(r["rows"]["top_up"] and r["rows"]["top_up"][0]["name"] == "公交",
      "缺 _sector_meta 时榜单被清空了 —— 面板会整块空掉")
check(r.get("members_unseen") is None,
      f"缺 meta 时 members_unseen 应为 None：{r.get('members_unseen')!r}")
check(r.get("extremes_f3_ok") is False,
      "缺 meta 时 extremes_f3_ok 必须为 False（不许猜已校准）")

# 4) 坏形状：当未知
_write(_rows({"_sector_meta": {"state": "yes", "total": "496"}}))
r = webui.api("/api/boards", {})
check(r["sector_state"] is None, f"坏 state 被当成真值：{r['sector_state']!r}")
check(r["total"] is None, f"坏 total 被当成真值：{r['total']!r}")

# 5) 面板模板必须用上它（否则 API 修了、界面还是不说）
_src = open(os.path.join(_ROOT, "src", "webui.py"), encoding="utf-8").read()
check('boards.sector_state === "partial"' in _src,
      "面板没有读 sector_state —— API 修了界面也不会说")
check('boards.sector_state === "unknown"' in _src, "面板没有区分 unknown")
check("名单完整度未确认" in _src, "unknown 没有自己的文案（会跟 partial 混成一句）")
check("部分名单，名次仅供参考" in _src, "面板没有给不完整榜单加限定语")
check('今日涨幅 TOP3${incTag}' in _src, "涨幅榜标题没带限定语")
check('今日跌幅 TOP3${incTag}' in _src, "跌幅榜标题没带限定语")

# 6) **生产链路**必须真的把值传出去（2026-11-29，codex 回归审查指出
#    前一版只测 API 消费端：把 fetch_sectors 的 update 删掉、把
#    analyze_cached 的写入删掉，测试照样全绿 —— 那等于只守住了半条链路）。
import inspect  # noqa: E402
import hot  # noqa: E402

_src_hot = inspect.getsource(hot.fetch_sectors)
check("_LAST_SECTOR_META.update" in _src_hot,
      "fetch_sectors() 没有把完整度写出去 —— 取数端断了，API 再对也没用")
check('"state": _state' in _src_hot,
      "fetch_sectors() 没有区分三态（分段聚合后 state 来自 _state）")

# 2026-12-01：meta 从 `analyze_cached` 挪到了 `analyze()` 本身。
#
# 原先只有 `analyze_cached()` 在拿到返回值后补一行
# `r["_sector_meta"] = dict(_LAST_SECTOR_META)`，于是**任何直接调
# `analyze()` 的路径都缺这个键**，而缺键在标注函数里的语义是
# "这个调用方不参与完整度追踪"（刻意设计，为了不误报手搓夹具）——
# 两者叠加 = 那条路径**静默失去完整度标注**，而它看起来完全正常。
# `[实测]` 2026-12-01 11:30 冷启动：`analyze()` 返回 `_sector_meta=None`，
# 而同一时刻 `fetch_sectors()` 明明算出了 complete/1058。
#
# 断言改成守**更上游的那一层**（analyze 自己带），`analyze_cached` 里的
# 那行降级成幂等兜底，用 setdefault 即可 —— 所以这里只要求两者之一。
_src_analyze = inspect.getsource(hot.analyze)
_src_cached = inspect.getsource(hot.analyze_cached)
check('"_sector_meta"' in _src_analyze,
      "analyze() 的返回值没带 meta —— 直接调 analyze() 的路径会静默失去标注")
check('_sector_meta' in _src_cached,
      "analyze_cached() 也不再兜底 meta —— 缓存里不会有它")

shutil.rmtree(_SANDBOX, ignore_errors=True)
print(f"ALL PASS (板块榜完整度 {_ok} 个断言)")
