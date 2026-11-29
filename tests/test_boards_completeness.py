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
_write(_rows({"_sector_meta": {"complete": False, "total": 496}}))
r = webui.api("/api/boards", {})
check(r.get("complete") is False, f"名单不完整没有透传出来：{r.get('complete')!r}")
check(r.get("total") == 496, f"总数丢了：{r.get('total')!r}")
check(r["rows"]["top_up"][0]["name"] == "公交", "榜单本身不该被影响")

# 2) 完整：True
_write(_rows({"_sector_meta": {"complete": True, "total": 496}}))
check(webui.api("/api/boards", {})["complete"] is True, "完整时没标 True")

# 3) 老缓存（没有 _sector_meta）：必须是 None，**不能假装完整**
_write(_rows())
check(webui.api("/api/boards", {})["complete"] is None,
      "缺完整度字段时应为 None（未知），不许当成 True")

# 4) 坏形状：当未知
_write(_rows({"_sector_meta": {"complete": "yes", "total": "496"}}))
r = webui.api("/api/boards", {})
check(r["complete"] is None, f"坏 complete 被当成真值：{r['complete']!r}")
check(r["total"] is None, f"坏 total 被当成真值：{r['total']!r}")

# 5) 面板模板必须用上它（否则 API 修了、界面还是不说）
_src = open(os.path.join(_ROOT, "src", "webui.py"), encoding="utf-8").read()
check("const inc = boards.complete === false" in _src,
      "面板没有读 complete —— API 修了界面也不会说")
check("部分名单，名次仅供参考" in _src, "面板没有给不完整榜单加限定语")
check('今日涨幅 TOP3${incTag}' in _src, "涨幅榜标题没带限定语")
check('今日跌幅 TOP3${incTag}' in _src, "跌幅榜标题没带限定语")

shutil.rmtree(_SANDBOX, ignore_errors=True)
print(f"ALL PASS (板块榜完整度 {_ok} 个断言)")
