"""钉住的边缘 IP 全灭后要先"不钉"一段时间，别一直钉死在死 IP 上（2026-12-24）。

## 现场

`[实测]` 2026-12-24 09:30 起本机到东财 `push2/push2delay/push2his` 的连接被
上游回绝（curl `000`、连接耗时 0.1s 左右），但裸系统解析在 11:47 仍回过
`200 / 0.14s`。当天生产 `watch.log` 里「边缘 IP 切换」**32 条**，而
`push2.eastmoney.com` 的候选只有一个 `47.112.165.11` —— `_edge_fail` 在
候选全试过一轮后把 `resolved_at` 归零，下次调用重新解析，拿到的往往还是
同一批 IPv4 边缘，于是继续钉死在上面；同时熔断 14 次、firecrawl 26 次、
keenable 10 次（付费兜底）。

## 判据

直接驱动 `marketlib` 的钉住状态机（把 `EDGE_PIN_FILE` 指到沙箱、把
`_resolve_edges` 换成构造值，不发真请求）：

  · 单候选：失败到阈值 → 候选轮回到头 → 置 `bypass_until`，
    `_edge_args()` 返回 `[]`（= 不钉、走系统解析）
  · 多候选：没轮完一轮时**不能**提前不钉（仍要 --resolve 到当前候选）
  · 窗口内 `_edge_pick()` 返回 None；窗口过后自动恢复钉住
  · 不钉日志每天一次、文案说明"走系统解析（含 IPv6）"
"""
import json
import os
import shutil
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_edge_")
os.environ["MW_DIR"] = _SANDBOX
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


import marketlib as M  # noqa: E402

PIN = os.path.join(_SANDBOX, "edge_pins.json")
M.EDGE_PIN_FILE = PIN
M._resolve_edges = lambda host: ["47.112.165.11"]

_daily = []
M._daily_log_once = lambda host, key, msg: _daily.append((host, key, msg))
_logs = []
M.log = lambda msg, *a, **k: _logs.append(msg)


def seed(host, cands, idx=0, fails=0, resolved_at=None, bypass_until=0):
    now = time.time()
    d = {host: {"cands": list(cands), "idx": idx, "fails": fails,
                "resolved_at": now if resolved_at is None else resolved_at,
                "bypass_until": bypass_until}}
    with open(PIN, "w", encoding="utf-8") as f:
        json.dump(d, f)


def state(host):
    with open(PIN, encoding="utf-8") as f:
        return json.load(f).get(host) or {}


URL = "https://push2.eastmoney.com/api/qt/clist/get?pn=1"
HOST = "push2.eastmoney.com"

# 1) 单候选：钉住正常
seed(HOST, ["47.112.165.11"])
check(M._edge_args(URL) == ["--resolve", f"{HOST}:443:47.112.165.11"],
      f"正常情况下没钉住: {M._edge_args(URL)}")

# 2) 失败一轮（EDGE_FAILS_TO_ROTATE=2 次）→ 候选轮回到头 → 进入不钉窗口
for _ in range(M.EDGE_FAILS_TO_ROTATE):
    M._edge_fail(URL)
e = state(HOST)
check(float(e.get("bypass_until") or 0) > time.time() + M.EDGE_BYPASS_S - 60,
      f"候选全灭后没置不钉窗口: {e}")
check(int(e.get("resolved_at") or 0) == 0, "候选全灭后没作废候选列表（不会重新解析）")
check(M._edge_args(URL) == [],
      f"不钉窗口内仍在 --resolve 死 IP: {M._edge_args(URL)}")
check(M._edge_pick(HOST) is None, "不钉窗口内 _edge_pick 还返回 IP")
byp = [x for x in _daily if x[1] == "edge-bypass"]
check(len(byp) == 1 and "系统解析" in byp[0][2] and "IPv6" in byp[0][2],
      f"不钉日志缺失/文案没说清走系统解析: {byp}")
check(M.EDGE_BYPASS_S == 600, "不钉窗口常量被改（与主机级冷却同量级的依据要同步）")

# 3) 窗口过后自动恢复钉住（候选还在就钉回它；候选被作废就重新解析）
seed(HOST, ["1.2.3.4"], idx=0, bypass_until=time.time() - 5)
check(M._edge_args(URL) == ["--resolve", f"{HOST}:443:1.2.3.4"],
      f"不钉窗口过后没恢复钉住: {M._edge_args(URL)}")
seed(HOST, ["1.2.3.4"], idx=0, resolved_at=0, bypass_until=time.time() - 5)
M._resolve_edges = lambda host: ["5.6.7.8"]
check(M._edge_args(URL) == ["--resolve", f"{HOST}:443:5.6.7.8"],
      f"不钉窗口过后没重新解析候选: {M._edge_args(URL)}")

# 4) 多候选：没轮完一轮时不许提前不钉
seed(HOST, ["1.1.1.1", "2.2.2.2"], idx=0, fails=0)
M._edge_fail(URL)                       # fails 1 < 阈值：不动
e = state(HOST)
check(int(e.get("idx")) == 0 and int(e.get("fails")) == 1
      and not e.get("bypass_until"),
      f"单次失败就轮转/进不钉窗口（阈值失效）: {e}")
check(M._edge_args(URL) == ["--resolve", f"{HOST}:443:1.1.1.1"],
      f"没到阈值就不该换候选: {M._edge_args(URL)}")
M._edge_fail(URL)                       # 到阈值 -> idx 1，还没全灭
e = state(HOST)
check(int(e.get("idx")) == 1 and not e.get("bypass_until"),
      f"多候选第一次轮转就进了不钉窗口（过早放弃钉住）: {e}")
check(M._edge_args(URL) == ["--resolve", f"{HOST}:443:2.2.2.2"],
      f"轮转后没钉到下一个候选: {M._edge_args(URL)}")
for _ in range(M.EDGE_FAILS_TO_ROTATE):   # 第二个候选也失败一轮 -> 回到 idx 0
    M._edge_fail(URL)
e = state(HOST)
check(int(e.get("idx")) == 0 and float(e.get("bypass_until") or 0) > time.time(),
      f"多候选全灭后没进不钉窗口: {e}")
check(M._edge_args(URL) == [], "多候选全灭后仍在钉")

# 5) 不钉窗口是"软回退"：窗口内再失败不得覆盖/延长窗口
seed(HOST, ["1.1.1.1"], bypass_until=time.time() + 100)
M._edge_fail(URL)
e = state(HOST)
check(e.get("bypass_until") and abs(float(e["bypass_until"]) - (time.time() + 100)) < 5,
      f"不钉窗口内再失败把窗口改了: {e}")

shutil.rmtree(_SANDBOX, ignore_errors=True)
print(f"ALL PASS (边缘 IP 候选全灭后不钉窗口 {_ok} 个断言)")
