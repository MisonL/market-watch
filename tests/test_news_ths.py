#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""同花顺 7x24 快讯降级源（2026-12-17）。

## 为什么（现场）

东财按出口 IP 封 —— 出口机 `172.16.81.190` 随底层宿主机重装消失后，直连
TLS 被断（rc=56）、改 HTTP 回 502。而 `fetch_news` 的降级源新浪直播当天
返回 `zhibo: []`（空），于是**资讯段整段断掉**：异动缺佐证、AH 段没内容。

同花顺这条在生产宿主**直连可用**（实测 200 / 34KB / 20 条，字段齐全
`title/digest/url/rtime`），无 key、零成本。

## 判据

- 形状三层都要校验，任一层不对 -> 返回 []（不让脏形状炸整段）
- 逐条隔离：非 dict / 空标题 / 时间不可解析 各自 `_skip`，不影响其它条目
- `within_min` 过滤用 `rtime`（秒），过期条目不进结果
- 空标题必须丢（下游 `related_news` 拿空标题匹配不上，还会推出空标题）
"""
import datetime
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_thsn_")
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


_now = datetime.datetime.now()
_fresh = int(_now.timestamp()) - 60
_stale = int(_now.timestamp()) - 5 * 3600   # 5 小时前 -> within_min=240 之外

_GOOD = {"code": "200", "data": {"list": [
    {"title": "印制电路板主力净流入", "digest": "板块涨幅居前",
     "url": "https://news.10jqka.com.cn/20261217/c1.shtml", "rtime": _fresh},
    {"title": "锂电材料价格回升", "digest": "碳酸锂报价上调",
     "url": "https://news.10jqka.com.cn/20261217/c2.shtml", "rtime": _fresh},
    # 脏条目：空标题 / 非 dict / 旧时间 —— 必须各自跳过，不影响好的
    {"title": "", "digest": "x", "url": "u0", "rtime": _fresh},
    "not-a-dict",
    {"title": "五小时前的旧闻", "digest": "old", "url": "u3", "rtime": _stale},
]}}

_orig = M.cj
try:
    # ---------- ① 正常形状 ----------
    M.cj = lambda url, ref=None, **k: _GOOD
    out = M.news_ths(20, within_min=240)
    check(len(out) == 2, f"① 应只留 2 条有效（空标题/非 dict/过期各丢），实得 {len(out)}")
    check(out[0]["title"] == "印制电路板主力净流入", "① 标题要保留")
    check(out[0]["url"].startswith("https://"), "① url 要保留")
    check(out[0]["summary"] == "板块涨幅居前", "① 摘要要来自 digest")
    check(":" in out[0]["time"], f"① 时间要格式化，实得 {out[0]['time']!r}")

    # ---------- ② 形状不可用 -> 空列表，不抛 ----------
    for _bad in (None, [], "str", {"code": "500"}, {"data": []},
                 {"data": {"list": "x"}}, {"data": {"list": None}}):
        M.cj = lambda url, ref=None, _b=_bad, **k: _b
        check(M.news_ths(20) == [], f"② 坏形状 {type(_bad).__name__} 应返回 []")

    # ---------- ③ 请求参数跟随 limit ----------
    _seen = {}
    def _cj3(url, ref=None, **k):
        _seen["url"] = url
        return _GOOD
    M.cj = _cj3
    M.news_ths(7)
    check("pagesize=7" in _seen.get("url", ""),
          f"③ pagesize 应跟随 limit，实得 {_seen.get('url','')[:80]}")

    # ---------- ④ 降级链顺序：同花顺优先，空才走新浪 ----------
    import news as N
    _calls = []
    M.news_ths = lambda limit, within_min=240: (_calls.append("ths"), [])[1]
    M.news_sina = lambda limit, within_min=180: (_calls.append("sina"),
                                                 [{"time": "x", "title": "t",
                                                   "summary": "", "url": "u"}])[1]
    _r = N._fallback_news(10)
    check(_calls == ["ths", "sina"], f"④ 同花顺空时才降新浪，实得 {_calls}")
    check(_r and _r[0]["title"] == "t", "④ 新浪的结果要透传")
finally:
    M.cj = _orig

print(f"ALL PASS ({_ok} 断言)")
