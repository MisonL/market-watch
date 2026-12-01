"""来源分布必须可查，不能只看状态码（2026-12-01，同行复盘）。

## 起因

对方的原话：

    降级链会掩盖问题：接口一直 200，但 source 从 eastmoney 变成 tencent，
    精度悄悄下降（金额 2077842937.27 → 2077840000）。
    要监控 source 分布，不能只看状态码。

本仓库有同一类事实的更重版本：`push2test` 是**测试环境**，同一批板块的
f62 与真主机差 30 倍、f3 **符号相反**，而它看起来完全健康
（有限正数、时间戳新鲜、无跳变）—— `_valid_quotes` 与新鲜度闸门都拦不住。

本仓库原先只有"首选失败时打一行日志"。而日志会轮转、会被淹
（`[实测]` 2026-09-30 单日 99 行「em_test 顶上」占 FEED 的 98%）。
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

# 2. 空名字忽略（不应污染统计）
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

print(f"ALL PASS ({_ok} 断言)")
