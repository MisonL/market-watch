"""来源分布必须可查，不能只看状态码（2026-12-01，同行复盘）。

## 起因

对方的原话：

    降级链会掩盖问题：接口一直 200，但 source 从 eastmoney 变成 tencent，
    精度悄悄下降（金额 2077842937.27 → 2077840000）。
    要监控 source 分布，不能只看状态码。

本仓库有同一类事实的更重版本：`push2test` 是**测试环境**，它对同一批板块
给出的 f62 与真主机差 30 倍、f3 **符号相反**。它看起来完全健康
（有限正数、时间戳新鲜、无跳变），`_valid_quotes` 与新鲜度闸门都拦不住。

## 我自己的同类错误（第五次）

第一版只实现了 `_source_bump()` 写 `source_stat.json`，**没有任何读者** ——
这是我反复犯的"机制加了没接线"（前四次：`.chat-ungrounded` CSS、
`.num-unverified` 死规则、`turns_truncated` 只加类型、`_sector_meta` 面板-only）。
写了没人看 = 监控不存在。

所以本测试除了验计数，还**必须验 `/api/summary` 真的吐出它**。
"""
import json
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_srcstat_")
os.environ["MW_DIR"] = _SANDBOX
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


import marketlib as M  # noqa: E402

# 1. 累计计数
M._source_bump("em", 5)
M._source_bump("em", 3)
M._source_bump("em_test", 2)
_d = json.load(open(M.SOURCE_STAT_FILE, encoding="utf-8"))
_day = sorted(_d)[-1]
check(_d[_day]["em"] == 8, f"计数不对：{_d[_day]}")
check(_d[_day]["em_test"] == 2, f"降级源没被单独计数：{_d[_day]}")

# 2. 空名字忽略
M._source_bump("", 3)
_d2 = json.load(open(M.SOURCE_STAT_FILE, encoding="utf-8"))
check("" not in _d2[_day], "空来源名被记进了统计")

# 3. 落盘坏了不许影响取数（旁路计数）
with open(M.SOURCE_STAT_FILE, "w", encoding="utf-8") as f:
    f.write("{ 坏掉的 json")
M._source_bump("em", 1)          # 抛异常即失败
check(True, "")

# 4. 只保留最近 7 天
with open(M.SOURCE_STAT_FILE, "w", encoding="utf-8") as f:
    json.dump({f"2020-01-{i:02d}": {"em": 1} for i in range(1, 21)}, f)
M._source_bump("em", 1)
_d3 = json.load(open(M.SOURCE_STAT_FILE, encoding="utf-8"))
check(len(_d3) <= 8, f"没有裁剪历史，攒了 {len(_d3)} 天")

# 4b. 裁剪边界：非字符串 key 不能让计数静默失效
with open(M.SOURCE_STAT_FILE, "w", encoding="utf-8") as f:
    json.dump({f"2020-01-{i:02d}": {"em": 1} for i in range(1, 10)}, f)
M._source_bump("em", 1)
_d4 = json.load(open(M.SOURCE_STAT_FILE, encoding="utf-8"))
check(len(_d4) <= 8, f"裁剪后应剩 <=8 天，实得 {len(_d4)}")
check(any(str(k).startswith("2020-01") for k in _d4), "不该把旧日期一次删光")

# 5. **必须有消费者**（这是我第五次犯"机制加了没接线"）
import webui as W  # noqa: E402
_src = open(os.path.join(_ROOT, "src", "webui.py"), encoding="utf-8").read()
check('"sources": _source_distribution()' in _src,
      "/api/summary 没吐出来源分布 —— source_stat.json 只写不读 = "
      "监控不存在（我第五次犯'机制加了没接线'）")

# 6. 端到端：写进统计后，API 能读出来
_today = __import__("datetime").date.today().isoformat()
with open(M.SOURCE_STAT_FILE, "w", encoding="utf-8") as f:
    json.dump({_today: {"em": 4, "em_test": 2}}, f)
_summary = W.api("/api/summary", {})
check(isinstance(_summary, dict) and "sources" in _summary,
      "/api/summary 没有 sources 键")
check(_summary.get("sources") == {"em": 4, "em_test": 2},
      f"/api/summary 的 sources 不对：{_summary.get('sources')!r}")

# 7. 坏文件时 API 不崩（诊断信息不该拖垮面板）
with open(M.SOURCE_STAT_FILE, "w", encoding="utf-8") as f:
    f.write("bad json")
check(W._source_distribution() == {}, "坏文件时 _source_distribution 没降级为空")

print(f"ALL PASS ({_ok} 断言)")
