#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""云端兜底取回的 JSON 被 markdown 围栏包住时，必须先剥再解析。

## 现场（2026-12-15 生产日志，共 7 次）

    [12-15 12:55:30][FEED] keenable 返回非 JSON:
      '```json\n{"rc":0,"rt":6,"svr":177622158,…'  —— 第 1 次连续失败，冷却 120s

内容本身是好的（`{"rc":0,"data":{…}}` 一应俱全），只是被 `` ```json `` 和
收尾的 `` ``` `` 包住了。原实现直接 `json.loads` → 失败 → **武装 120s 冷却**。
于是"兜底就在手里，我们自己把它扔了"，而那几轮恰好是主源被出口 DPI 拦、
最需要兜底的时候（10:33 那轮 300/576 的成因之一）。

## 判据

- 只剥"首行是 ``` 或 ```json、末行是 ```"这一种；剥离后仍非法则照旧失败
- 不碰裸 JSON；不碰 ```html/```text 之类（那种里几乎不可能装的是东财 JSON）
- `keenable_json` / `firecrawl_json` 两条路径都要走这个剥离
"""
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_fence_")
os.environ["MW_DIR"] = _SANDBOX
sys.path.insert(0, os.path.join(_ROOT, "src"))

import marketlib as M

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


_JSON = '{"rc":0,"data":{"total":576,"diff":[]}}'
_FENCED = "```json\n" + _JSON + "\n```"

# ---------- ① 剥离本身 ----------
check(M._strip_fence(_FENCED) == _JSON, "① ```json 围栏应被剥成裸 JSON")
check(M._strip_fence("```\n" + _JSON + "\n```") == _JSON,
      "① 无语言标记的 ``` 围栏也要剥")
check(M._strip_fence(_JSON) == _JSON, "① 裸 JSON 必须原样返回")
check(M._strip_fence("  " + _FENCED + "  ") == _JSON,
      "① 前后空白不影响（日志里就是带空白的）")
check(M._strip_fence("```html\n<b>x</b>\n```") == "```html\n<b>x</b>\n```",
      "① ```html 不剥（那不是我们的 JSON 载体）")
check(M._strip_fence("```json\n{broken\n```") == "{broken",
      "① 剥离只负责去壳；内容非法与否交给 json.loads")
check(M._strip_fence("```json\n" + _JSON) == "```json\n" + _JSON,
      "① 只有一个开头围栏、没有收尾 ``` -> 不动（半截围栏不算）")
check(M._strip_fence("") == "" and M._strip_fence(None) is None,
      "① 空值与 None 不能抛异常")
check(M._strip_fence("plain text") == "plain text", "① 普通文本不动")
# ⚠️ 这条钉的是"**首行**必须是围栏"这个前置判据：只判语言标记 + 末行
# 的话，一段恰好以 ``` 结尾的普通文本会被误剥掉首行。
check(M._strip_fence("note\nbody\n```") == "note\nbody\n```",
      "① 以 ``` 结尾但首行不是围栏 -> 一字不动（否则会吃掉首行）")
# ⚠️ 更刁的：首行恰好是 `json`（没有反引号）—— 只判 `_head[3:]` 会把它
# 当成 ` ```json ` 剥掉首行。必须先确认真的以 ``` 开头。
# 真正会咬的是"首行恰好三个字符"：`_head[3:]` 为空串，语言标记判据放行，
# 于是首行被吃掉。必须先确认真的以 ``` 开头。
check(M._strip_fence('abc\n{"a":1}\n```') == 'abc\n{"a":1}\n```',
      "① 首行是三字符普通文本 + 末行 ``` -> 不能被吃掉首行")

# ---------- ② 端到端：keenable_json 走通围栏 ----------
_orig_kc = M.keenable_get
M.keenable_get = lambda url, timeout=None, probe=False: _FENCED
try:
    _d = M.keenable_json("https://example.invalid/api")
finally:
    M.keenable_get = _orig_kc
check(isinstance(_d, dict) and _d.get("rc") == 0,
      f"② keenable 返回围栏包着的 JSON 时必须解析成功，实得 {_d!r}")

# ---------- ③ 端到端：firecrawl_json 同样 ----------
_orig_fc = M.firecrawl_get
M.firecrawl_get = lambda url, timeout=None, _gw_retry=True, probe=False: _FENCED
try:
    _d2 = M.firecrawl_json("https://example.invalid/api")
finally:
    M.firecrawl_get = _orig_fc
check(isinstance(_d2, dict) and _d2.get("rc") == 0,
      f"③ firecrawl 侧同样要能吃围栏，实得 {_d2!r}")

# ---------- ④ 反面：真坏的内容不许被"救活" ----------
M.keenable_get = lambda url, timeout=None, probe=False: "```json\n<502 page>\n```"
try:
    _bad = M.keenable_json("https://example.invalid/api", probe=True)
finally:
    M.keenable_get = _orig_kc
check(_bad is None, f"④ 剥完仍不是 JSON -> 必须返回 None，实得 {_bad!r}")

print(f"ALL PASS ({_ok} 断言)")
