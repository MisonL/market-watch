#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""免 Key 网页检索（AnySearch / Parallel / Keenable / TinyFish），做**板块背景补充**。

## 定位（2026-12-17 实测后定，别改）

**不是**快讯首选。首选仍是同花顺 7x24（`marketlib.news_ths`）：它是分钟级
实时快讯、每条都有 url、20 条全带时间。检索返回的是**文章**，日精度、
且大量条目没有发布日期。

实测（同一查询「锂电池 板块 异动」，生产宿主出口）：

    渠道          条数  有发布日期的   最新日期
    Parallel       10     10/10      2026-12-16   （匿名 MCP，最完整）
    AnySearch       9      5/9       2026-12-04
    Keenable        5      部分       2026-12-15   （匿名 /v1/search/public）
    TinyFish       10      2/10      2026-12-04
    同花顺          20     20/20     今天 13:0x   <- 首选

所以这里只做一件事：**某个板块在实时快讯里一条都匹配不到时，补 1~2 条
带发布日期的背景文章**，并在正文里标注〔检索〕，让读者知道这不是快讯。

## 三条硬规矩

1. **没有发布日期的条目一律丢弃**。给不出时间就等于判不了新鲜度，
   拿"检索时刻"顶替会让陈旧文章冒充当日消息（与 `_ts_unknown` 同一条
   教训：无法证明新鲜 = 不新鲜）。
2. **只标注、不混入快讯**。返回值里带 `_src`，下游渲染时写明来源渠道。
3. **429 一律冷却**：优先 `Retry-After`，缺省 60s，冷却期内直接返回空，
   不再发请求（匿名额度按公网出口 IP 共享，打冒烟会连累整个部署）。
"""
from __future__ import annotations

import datetime
import email.utils
import json
import re
import time
import urllib.error
import urllib.request

_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
       "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36")
_COOL_S = 60          # 429 之后的默认冷却
_TIMEOUT = 12

# 渠道顺序：Parallel 日期覆盖最全，其次 AnySearch
ENGINES = ("parallel", "anysearch", "keenable", "tinyfish")

_COOL: dict[str, float] = {}      # 进程内冷却（不落盘：重启即重置，与插件同策略）


def _cooling(eng, now=None):
    _n = time.time() if now is None else now
    return _COOL.get(eng, 0.0) > _n


def _set_cool(eng, seconds):
    _COOL[eng] = time.time() + max(1.0, float(seconds))


def _retry_after(hdr, default=_COOL_S):
    """`Retry-After` -> 秒。支持整数秒与 HTTP 日期，解析不出用默认值。"""
    try:
        _v = (hdr or "").strip()
        if not _v:
            return default
        if _v.isdigit():
            return float(_v)
        _dt = email.utils.parsedate_to_datetime(_v)
        return max(1.0, (_dt - datetime.datetime.now(_dt.tzinfo)).total_seconds())
    except Exception:
        return default


def _post_json(url, payload, headers=None, timeout=_TIMEOUT):
    """POST JSON，返回 (status, headers, text)。**不抛**（失败返回 None）。"""
    try:
        _h = {"content-type": "application/json",
              "accept": "application/json, text/event-stream",
              "user-agent": _UA}
        _h.update(headers or {})
        _req = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"), headers=_h,
            method="POST")
        with urllib.request.urlopen(_req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read(4000000).decode(
                "utf-8", "replace")
    except urllib.error.HTTPError as e:      # 4xx/5xx 也要读头（Retry-After）
        try:
            return e.code, dict(e.headers or {}), ""
        except Exception:
            return e.code, {}, ""
    except Exception:
        return None, {}, ""


_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def _parse_date(v):
    """各种日期形态 -> datetime（**只看日期，时区一律当本地**）；不行返回 None。

    实测见过的形态：`2026-12-16`、`2026-12-15T02:22:03Z`、`Mar 21, 2023`。
    """
    if v is None:
        return None
    if isinstance(v, (int, float)):
        # ⚠️ 0 / 负数 / 1970 之前一律当**没有日期**：上游把 `position`、
        # 空占位符之类的数字塞进日期字段时，`fromtimestamp(0)` 会给出
        # 1970-01-01，看着像个有效日期，实则比任何文章都"新鲜度不足"。
        try:
            _f = float(v)
        except Exception:
            return None
        if _f <= 0:
            return None
        try:
            _d = datetime.datetime.fromtimestamp(_f)
            return _d if _d.year >= 2000 else None
        except Exception:
            return None
    _s = str(v).strip()
    if not _s:
        return None
    m = _DATE_RE.search(_s)
    if m:
        try:
            return datetime.datetime(int(m.group(1)), int(m.group(2)),
                                     int(m.group(3)))
        except Exception:
            return None
    # "Mar 21, 2023"（TinyFish 用这个形态）/ "March 21, 2023, 10:00 AM"
    # ⚠️ 不能先 `re.sub(r",.*$")` 去掉逗号后半 —— 那把年份也一起去掉了，
    # 于是 `%b %d, %Y` 永远解析失败（第一版就是这么错的）。
    _m2 = re.search(r"([A-Za-z]{3,9})\s+(\d{1,2}),\s*(\d{4})", _s)
    if _m2:
        for _fmt in ("%b %d %Y", "%B %d %Y"):
            try:
                return datetime.datetime.strptime(
                    f"{_m2.group(1)} {_m2.group(2)} {_m2.group(3)}", _fmt)
            except Exception:
                continue
    return None


def _sse_json(text):
    """MCP 可能回 SSE（`event: message` / `data: {...}`）——取最后一条 data。"""
    _last = None
    for _ln in (text or "").splitlines():
        if _ln.startswith("data:"):
            _last = _ln[5:].strip()
    return _last


def _mcp_payload(status, hdr, text):
    """MCP 响应 -> 内层结果 dict（JSON 或 SSE，`content[0].text` 再解一层）。"""
    if status != 200 or not text:
        return None
    _raw = _sse_json(text) if text.lstrip().startswith("event:") or \
        "\ndata:" in text[:200] else text
    try:
        d = json.loads(_raw)
    except Exception:
        return None
    if isinstance(d, dict) and d.get("error"):
        return None
    try:
        _c = d["result"]["content"][0]["text"]
        return json.loads(_c) if isinstance(_c, str) else None
    except Exception:
        return None


def _search_parallel(q, n):
    st, hdr, txt = _post_json(
        "https://mcp.parallel.ai/mcp",
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": "web_search",
                    "arguments": {"objective": q, "search_queries": [q]}}})
    if st == 429:
        _set_cool("parallel", _retry_after(hdr.get("Retry-After")))
        return []
    d = _mcp_payload(st, hdr, txt)
    out = []
    for x in (d or {}).get("results") or []:
        if not isinstance(x, dict):
            continue
        out.append({"title": str(x.get("title") or "").strip(),
                    "url": str(x.get("url") or "").strip(),
                    "summary": " ".join(str(x.get("excerpts") or "").split())[:300],
                    "time": _parse_date(x.get("publish_date"))})
    return out[:n]


def _search_anysearch(q, n):
    st, hdr, txt = _post_json("https://api.anysearch.com/v1/search",
                              {"query": q, "count": max(n, 5)})
    if st == 429:
        _set_cool("anysearch", _retry_after(hdr.get("Retry-After")))
        return []
    if st != 200:
        return []
    try:
        d = json.loads(txt)
    except Exception:
        return []
    out = []
    for x in ((d.get("data") or {}).get("results") or []):
        if not isinstance(x, dict):
            continue
        out.append({"title": str(x.get("title") or "").strip(),
                    "url": str(x.get("url") or "").strip(),
                    "summary": " ".join(str(x.get("snippet") or
                                           x.get("content") or "").split())[:300],
                    "time": _parse_date(x.get("published_at"))})
    return out[:n]


def _search_keenable(q, n):
    st, hdr, txt = _post_json(
        "https://api.keenable.ai/v1/search/public",
        {"query": q, "max_results": max(n, 5)},
        {"X-Keenable-Title": "market-watch"})
    if st == 429:
        _set_cool("keenable", _retry_after(hdr.get("Retry-After")))
        return []
    if st != 200:
        return []
    try:
        d = json.loads(txt)
    except Exception:
        return []
    out = []
    for x in (d.get("results") or []):
        if not isinstance(x, dict):
            continue
        out.append({"title": str(x.get("title") or "").strip(),
                    "url": str(x.get("url") or "").strip(),
                    "summary": " ".join(str(x.get("description") or
                                           x.get("snippet") or "").split())[:300],
                    "time": _parse_date(x.get("published_at"))})
    return out[:n]


def _search_tinyfish(q, n):
    st, hdr, txt = _post_json(
        "https://agent.tinyfish.ai/mcp",
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": "search", "arguments": {"query": q}}},
        {"X-TinyFish-Access-Mode": "keyless"})
    if st == 429:
        _set_cool("tinyfish", _retry_after(hdr.get("Retry-After")))
        return []
    d = _mcp_payload(st, hdr, txt)
    out = []
    for x in (d or {}).get("results") or []:
        if not isinstance(x, dict):
            continue
        out.append({"title": str(x.get("title") or "").strip(),
                    "url": str(x.get("url") or "").strip(),
                    "summary": " ".join(str(x.get("snippet") or "").split())[:300],
                    "time": _parse_date(x.get("date"))})
    return out[:n]


_FETCH = {"parallel": _search_parallel, "anysearch": _search_anysearch,
          "keenable": _search_keenable, "tinyfish": _search_tinyfish}


def _ok_url(u):
    u = (u or "").strip()
    return u if re.match(r"^https?://[^\s]+$", u) else ""


def search(query, max_results=5, engines=None, max_age_days=7, now=None):
    """检索 -> [{title,url,summary,time,_src}]，**只保留有发布日期的**。

    按 `engines` 顺序试，第一个返回"可用条目非空"的渠道就采纳（不合并：
    合并会让同一轮多付几倍延迟，而这里要的只是"补一两条背景"）。
    `max_age_days`：超过这个天数的算陈旧，丢掉（默认 7 天）。
    """
    _q = (query or "").strip()
    if not _q:
        return []
    _now = datetime.datetime.now() if now is None else now
    _cut = _now - datetime.timedelta(days=max(1, int(max_age_days)))
    for _e in tuple(engines or ENGINES):
        if _e not in _FETCH or _cooling(_e):
            continue
        try:
            _raw = _FETCH[_e](_q, max_results)
        except Exception:
            _raw = []
        _good = []
        for _it in _raw:
            _u = _ok_url(_it.get("url"))
            _t = _it.get("time")
            if not (_u and _it.get("title") and isinstance(_t, datetime.datetime)):
                continue                 # 无日期/无 url -> 丢弃（见模块说明第 1 条）
            if _t < _cut:
                continue
            _good.append({"title": _it["title"][:120], "url": _u,
                          "summary": _it.get("summary") or "",
                          "time": _t, "_src": _e})
        if _good:
            _good.sort(key=lambda x: x["time"], reverse=True)
            return _good[:max_results]
    return []
