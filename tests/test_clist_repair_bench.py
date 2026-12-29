#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""补取命中率太低 -> 进冷静期，只报不补（省请求，不省披露）。

## 为什么（2026-12-15/16 实测）

每轮每个板块列表出现跨页重复时，最多发 **3 个补取请求**
（换页宽 2 页 + 原页重取 1 次）。回收率：

  · 12-15：20 次里 18 次"新增 0 行"，2 次"+1 行"
  · 12-16 09:32/09:42：换页宽上线后连跑 4 轮，**一次都没补到**

而缺口补扫已把涨跌两端按全市场排序锁死 4/4 方向 —— 缺这 1 行
**不影响榜单正确性**。继续每轮烧 3 个请求是在为一个不影响结论的数字付费。

## 判据

- 连续 `_REPAIR_MIN_ROUNDS` 轮 0 收获 -> 该列表进冷静期 `_REPAIR_BENCH_S`
- 冷静期内：**不发补取请求**，但仍打一行"只报不补"（缺口照旧披露）
- 任何一次补到 -> 计数清零、冷静期取消（机制能自己恢复）
- 记账失败不能影响取数（文件坏了照常取）
"""
import json
import os
import time
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_bench_")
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


FS = "m:90+t:2"

# ---------- ① 初始：可以补 ----------
check(M._repair_bench(FS) == 0, "① 没有记账时不该进冷静期")

# ---------- ② 连续 3 轮 0 收获 -> 进冷静期 ----------
M._repair_note(FS, 0)
check(M._repair_bench(FS) == 0, "② 只 1 轮 0 收获还不该冷静")
M._repair_note(FS, 0)
check(M._repair_bench(FS) == 0, "② 2 轮也不该冷静（要给偶发留机会）")
M._repair_note(FS, 0)
_bench = M._repair_bench(FS)
check(_bench > 0, f"② 连续 {M._REPAIR_MIN_ROUNDS} 轮 0 收获必须进冷静期，实得 {_bench}")
check(_bench <= M._REPAIR_BENCH_S, "② 冷静期不该超过设定上限")

# ---------- ③ 换个列表互不影响 ----------
check(M._repair_bench("m:90+t:3") == 0, "③ 冷静期必须按列表分开记账")

# ---------- ④ 补到一次 -> 立刻解除冷静 ----------
M._repair_note(FS, 1)
check(M._repair_bench(FS) == 0, "④ 补到过行就该解除冷静期（机制能自愈）")
_d = json.load(open(os.path.join(_SANDBOX, "state/cache/clist_repair.json"),
                    encoding="utf-8"))
check(_d[FS]["rounds"] == 0 and _d[FS]["bench_until"] == 0,
      f"④ 补到之后计数应清零，实际 {_d[FS]}")

# ---------- ⑤ 冷静期到期自动恢复 ----------
M._repair_note(FS, 0); M._repair_note(FS, 0); M._repair_note(FS, 0)
check(M._repair_bench(FS) > 0, "⑤ 重新进冷静期")
_path = os.path.join(_SANDBOX, "state/cache/clist_repair.json")
_d = json.load(open(_path, encoding="utf-8"))
_d[FS]["bench_until"] = 1.0                     # 伪造"已过期"
json.dump(_d, open(_path, "w", encoding="utf-8"))
check(M._repair_bench(FS) == 0, "⑤ 冷静期一到就该放行")

# ---------- ⑥ 记账文件坏了不能影响取数 ----------
open(_path, "w", encoding="utf-8").write("{ 这不是 JSON")
check(M._repair_bench(FS) == 0, "⑥ 记账文件半截 -> 当没记账（不抛异常）")
M._repair_note(FS, 0)                            # 不该抛
check(True, "⑥ _repair_note 在坏文件上也必须静默")

# ---------- ⑦ 云端兜底记账（2026-12-16）----------
check(M._fb_report() == {}, "⑦ 没有记账时应返回空 dict（不是 None）")
M._fb_stat("firecrawl", True)
M._fb_stat("firecrawl", True)
M._fb_stat("firecrawl", False)
_r = M._fb_report()
# 逐字段断言，不比整份 dict：`_fb_report` 2026-12-29 起多了一个 `top`
# （按主机归因）。整 dict 相等会让"加一个字段"变成"测试挂掉"，
# 而这里真正要盯的是成功率算得对不对。归因本身的判据在
# tests/test_fallback_host_attribution.py。
_fc = _r.get("firecrawl") or {}
check(_fc.get("ok") == 2 and _fc.get("fail") == 1 and _fc.get("rate") == 66.7,
      f"⑦ firecrawl 2 成 1 败 -> 66.7%，实得 {_fc!r}")
check("keenable" not in _r, "⑦ 没出现过的通道不该被写进去")
M._fb_stat("keenable", True)
_r = M._fb_report()
check(_r["keenable"]["rate"] == 100.0,
      f"⑦ 只成功过 -> 100%，实得 {_r['keenable']!r}")
# 跨天必须清零（否则面板显示的是昨天的成绩）
_p = M._FB_STATS_FILE
_d = json.load(open(_p, encoding="utf-8"))
_d["day"] = "1999-01-01"
json.dump(_d, open(_p, "w", encoding="utf-8"))
check(M._fb_report() == {}, "⑦ 昨天的统计不能当成今天（面板会误导）")
M._fb_stat("firecrawl", True)
check(M._fb_report()["firecrawl"]["ok"] == 1,
      "⑦ 跨天后重新记账应从 1 开始，不能叠加昨天")

# ⚠️ 2026-12-16：**传输层失败也必须进统计**。第一版只在"解析失败"分支
# 记 fail，于是网关 5xx / 超时（当天 48 次）一次都没算，面板恒 100%（假）。
# `_fc_fail_set`（限流/网关）与 `_fc_fail_bump`（未分类）是所有真失败的
# 必经之路，这里直接验"走过它们就记一次 fail"。
_a = M._fb_report()["firecrawl"]
M._fc_fail_set(time.time() + 60)
_b = M._fb_report()["firecrawl"]
check(_b["fail"] == _a["fail"] + 1,
      f"⑦ _fc_fail_set（网关 5xx/限流）必须记一次失败：{_a} -> {_b}")
M._fc_fail_bump()
_c = M._fb_report()["firecrawl"]
check(_c["fail"] == _b["fail"] + 1,
      f"⑦ _fc_fail_bump（未分类失败）必须记一次失败：{_b} -> {_c}")
M._kc_fail_bump()
check(M._fb_report()["keenable"]["fail"] == 1,
      f"⑦ keenable 侧同样要记，实得 {M._fb_report()['keenable']!r}")

print(f"ALL PASS ({_ok} 断言)")
