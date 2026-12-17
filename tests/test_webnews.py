#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""免 Key 检索的补充源（2026-12-17）：四条通路 + 三条硬规矩。

## 为什么这么写

实测（生产宿主出口，查询「锂电池 板块 异动」）：

    Parallel 10 条全带发布日期、AnySearch 5/9、Keenable 部分、
    TinyFish 2/10；而实时快讯（同花顺）20 条全带时间且是今天。

所以检索只做**板块背景补充**，且规矩必须被测试钉住：

1. 没有发布日期的条目一律丢弃 —— 给不出时间 = 判不了新鲜度，
   拿检索时刻顶替会让陈旧文章冒充当日消息（`_ts_unknown` 同一条教训）
2. 超过 `max_age_days` 的丢掉
3. 429 要冷却并读 `Retry-After`；冷却期内**不再发请求**

另外验：SSE 响应能解析（Parallel/TinyFish 是 MCP，会回 `event: message`）、
渠道顺序（Parallel 优先）、任一渠道抛异常不影响下一个。
"""
import datetime
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_wn_")
os.environ["MW_DIR"] = _SANDBOX
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_SANDBOX, _d), exist_ok=True)
sys.path.insert(0, os.path.join(_ROOT, "src"))

import webnews as W

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


_today = datetime.datetime.now()
_y = (_today - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
_old = (_today - datetime.timedelta(days=90)).strftime("%Y-%m-%d")

# ---------- ① 日期解析 ----------
check(W._parse_date("2026-12-16") == datetime.datetime(2026, 12, 16), "① ISO 日期")
check(W._parse_date("2026-12-15T02:22:03Z") == datetime.datetime(2026, 12, 15),
      "① 带时间的 ISO 取日期部分")
check(W._parse_date("Mar 21, 2023") == datetime.datetime(2023, 3, 21),
      "① 英文日期（TinyFish 用这个格式）")
for _bad in (None, "", "not-a-date", 0.0):
    check(W._parse_date(_bad) is None, f"① 解析不了的要返回 None：{_bad!r}")

# ---------- ② 只收带日期、且不过期的 ----------
_items = [{"title": "无日期", "url": "https://a/1", "summary": "", "time": None},
          {"title": "昨天", "url": "https://a/2", "summary": "s",
           "time": W._parse_date(_y)},
          {"title": "三个月前", "url": "https://a/3", "summary": "",
           "time": W._parse_date(_old)},
          {"title": "无 url", "url": "", "summary": "", "time": W._parse_date(_y)}]
W._COOL.clear()
_orig = W._FETCH["parallel"]
W._FETCH["parallel"] = lambda q, n: _items
try:
    _r = W.search("x", max_results=5, engines=("parallel",))
finally:
    W._FETCH["parallel"] = _orig
check(len(_r) == 1 and _r[0]["title"] == "昨天",
      f"② 应只留「昨天」那一条（无日期/过期/无 url 各丢），实得 {[x['title'] for x in _r]}")
check(_r[0]["_src"] == "parallel", "② 要标注来源渠道")

# ---------- ③ 渠道顺序：Parallel 优先，空了才轮到 AnySearch ----------
_calls = []
W._COOL.clear()
W._FETCH["parallel"] = lambda q, n: (_calls.append("parallel"), [])[1]
W._FETCH["anysearch"] = lambda q, n: (_calls.append("anysearch"),
                                      [{"title": "A", "url": "https://a/9",
                                        "summary": "", "time": W._parse_date(_y)}])[1]
try:
    _r = W.search("x", engines=("parallel", "anysearch"))
finally:
    W._FETCH["parallel"] = _orig
    W._FETCH["anysearch"] = _orig
check(_calls == ["parallel", "anysearch"], f"③ 顺序应为 Parallel 先，实得 {_calls}")
check(_r and _r[0]["_src"] == "anysearch", "③ 应采用 AnySearch 的结果")

# ---------- ④ 任一渠道抛异常 -> 继续下一个 ----------
W._COOL.clear()
def _boom(q, n):
    raise RuntimeError("boom")
W._FETCH["parallel"] = _boom
W._FETCH["anysearch"] = lambda q, n: [{"title": "B", "url": "https://a/8",
                                       "summary": "", "time": W._parse_date(_y)}]
try:
    _r = W.search("x", engines=("parallel", "anysearch"))
finally:
    W._FETCH["parallel"] = _orig
    W._FETCH["anysearch"] = _orig
check(_r and _r[0]["title"] == "B", f"④ 前一个渠道抛异常要能继续，实得 {_r}")

# ---------- ⑤ 429 冷却：读 Retry-After，冷却期内不再发请求 ----------
W._COOL.clear()
_hits = []
def _post_429(url, payload, headers=None, timeout=12):
    _hits.append(url)
    return 429, {"Retry-After": "30"}, ""
_orig_post = W._post_json
W._post_json = _post_429
try:
    W._FETCH["parallel"]("q", 3)
    check(W._cooling("parallel"), "⑤ 429 之后该渠道要进冷却")
    check(abs(W._COOL["parallel"] - (datetime.datetime.now().timestamp() + 30)) < 5,
          "⑤ 冷却时长应来自 Retry-After=30")
    _before = len(_hits)
    W.search("q", engines=("parallel",))
    check(len(_hits) == _before, "⑤ 冷却期内不得再发请求")
finally:
    W._post_json = _orig_post
    W._COOL.clear()

check(W._retry_after("") == W._COOL_S, "⑤ 缺 Retry-After 用默认 60s")
check(W._retry_after("120") == 120.0, "⑤ 整数秒")
check(W._retry_after("garbage") == W._COOL_S, "⑤ 非法值回落默认")

# ---------- ⑥ SSE 解析（MCP 会回 event: message） ----------
_sse = ('event: message\n'
        'data: {"jsonrpc":"2.0","id":1,"result":{"content":'
        '[{"type":"text","text":"{\\"results\\":[{\\"title\\":\\"T\\"}]}"}]}}\n\n')
_d = W._mcp_payload(200, {}, _sse)
check(isinstance(_d, dict) and _d["results"][0]["title"] == "T",
      f"⑥ SSE 里的内层 JSON 要解出来，实得 {_d}")
check(W._mcp_payload(200, {}, '{"jsonrpc":"2.0","error":{"code":-1}}') is None,
      "⑥ JSON-RPC 错误要当失败")
check(W._mcp_payload(500, {}, "x") is None, "⑥ 非 200 要当失败")

print(f"ALL PASS ({_ok} 断言)")
