#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""`/api/log` 的日志解析缓存：mtime 变了才重解析，且不改写缓存内容。

## 为什么（复审 2026-12-18 P2）

面板每次刷新都打 `/api/log`，原先每次全量重解析 watch.log(+.1) ——
生产实测 0.15~0.21s/次（2MB、27334 行）。日志只在轮次落笔时增长，
两次刷新之间几乎不变。缓存判据必须是 **mtime_ns/size** 而不是 TTL：
排障场景下"刚写的错误"不能等 TTL 过期才显示。

第二个坑：`parse_log` 改为返回共享对象后，`/api/log` 原先**就地**给
折叠组赋 `rows_total`/截断 `rows` —— 第二次请求会看到已被截成 300 行
的 rows、`rows_truncated` 消失（缓存把一次截断放大成永久失真）。

## 钉死的判据

1. 文件没变 → 两次 parse_log 返回**同一对象**（缓存命中）
2. 文件追加 → 重新解析，且新行可见（mtime 判据，不是 TTL）
3. /api/log 截断不写回缓存：第二次请求的 rows_total/rows 与第一次相同
4. 清空缓存后（模拟新进程）全量解析结果一致
"""
import io
import json
import os
import sys
import tempfile
import time

_ROOT = tempfile.mkdtemp(prefix="mw_logc_")
os.environ["MW_DIR"] = _ROOT
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_ROOT, _d), exist_ok=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


import webui
from paths import p_log

LOG = p_log("watch.log")


def _append(text):
    fd = os.open(LOG, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        f.write(text)


# ---------- ① 文件没变 → 缓存命中（同一对象） ----------
_append("[12-18 21:00:00][FEED] 测试行 A\n")
_d1 = webui.parse_log()
_d2 = webui.parse_log()
check(_d1 is _d2, "① 文件没变时两次 parse_log 应返回同一缓存对象")

# ---------- ② 文件追加 → 重解析，新行可见 ----------
time.sleep(0.02)            # mtime_ns 分辨率足够，但仍隔一拍更稳
_append("[12-18 21:00:01][FEED] 测试行 B\n")
_d3 = webui.parse_log()
check(_d3 is not _d1, "② 文件变了应重新解析（不能是同一对象）")
_msgs = [r["msg"] for r in _d3["lines"]]
check(any("测试行 B" in m for m in _msgs),
      f"② 追加后的新行必须立即可见（排障不能等 TTL），实得 {_msgs[-3:]}")
check(not any("测试行 B" in m for m in (r["msg"] for r in _d1["lines"])),
      "② 旧缓存对象不应包含新行（对象没有被就地改写）")

# ---------- ③ /api/log 截断不写回缓存 ----------
_log_path = os.path.join(_ROOT, "logs", "watch.log")
# 造一个超过 _CAP(300) 行的折叠组：同一 tag 连续 400 行
with open(LOG, "w", encoding="utf-8") as f:
    for i in range(400):
        f.write(f"[12-18 21:01:{i % 60:02d}][ERR] RATE 限流噪音 {i}\n")
    f.write("[12-18 21:02:00][FEED] 正常行\n")
webui._LOGPARSE_CACHE.clear()
_resp1 = webui.api("/api/log", {})
_big = next(f for f in _resp1["folds"] if f["n"] > 1)
check(_big["rows_total"] == 400,
      f"③ 第一次响应 rows_total 应为 400，实得 {_big.get('rows_total')}")
check(_big.get("rows_truncated") == 100,
      f"③ 第一次响应应有 rows_truncated=100，实得 {_big.get('rows_truncated')}")
check(len(_big["rows"]) == 300,
      f"③ 展示 rows 应截到 300，实得 {len(_big['rows'])}")
_resp2 = webui.api("/api/log", {})
_big2 = next(f for f in _resp2["folds"] if f["n"] > 1)
check(_big2["rows_total"] == 400,
      f"③ 第二次请求 rows_total 仍应为 400（截断不得写回缓存），"
      f"实得 {_big2.get('rows_total')}")
check(_big2.get("rows_truncated") == 100,
      f"③ 第二次请求 rows_truncated 仍应为 100，实得 {_big2.get('rows_truncated')}")
check(len(_big2["rows"]) == 300, "③ 第二次展示 rows 仍应为 300")
check(any("正常行" in f["rows"][-1]["msg"]
          for f in _resp2["folds"] if f.get("rows")),
      "③ 尾部正常行不应被折叠组吞掉")

# ---------- ④ 缓存结果与全量解析一致 ----------
webui._LOGPARSE_CACHE.clear()
_d_fresh = webui._parse_log_impl()
_d_cached = webui.parse_log()
check(_d_fresh["stats"]["parsed"] == _d_cached["stats"]["parsed"],
      "④ 缓存结果与全量解析行数一致")
check(_d_fresh["stats"]["folded_away"] == _d_cached["stats"]["folded_away"],
      "④ 缓存结果与全量解析折叠数一致")

print(f"ALL PASS (日志解析缓存 {_ok} 个断言)")
