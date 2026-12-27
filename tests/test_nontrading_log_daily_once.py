"""`analyze.main()` 的「非交易日」日志改成每日一条，但每轮流水照旧留痕。

[实测] 2026-12-27（周日）生产 watch.log 共 172 行，其中 **163 行（94%）**
是同一句「非交易日」（watch 每 300s 一轮 → 288 行/天、一个周末 ≈ 580 行）。
它本来也不是唯一的存活证据：`state/history/runs.jsonl` 每轮都写
`status=not_trading_day`（12-26 当天 576 条）。
"""
import os, sys, json, tempfile, atexit, shutil, datetime
_td = os.environ.get("MW_DIR") or tempfile.mkdtemp(prefix="mw_t_")
os.environ["MW_DIR"] = _td
atexit.register(shutil.rmtree, _td, ignore_errors=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
import analyze as A
import marketlib as M

_ok = 0
def check(cond, msg):
    global _ok
    assert cond, "❌ " + msg
    _ok += 1

# 隔离：每日去重名单指向临时文件；不联网；不推任何东西
_PDW = os.path.join(_td, "perm_dead_warn.json")
M._PERM_DEAD_LOG_FILE = _PDW
_logs = []
M.log = lambda msg, tag="": _logs.append(f"[{tag}] {msg}")
# 也要接住 `analyze._log`：它是导入时按名绑定的 `marketlib.log`，
# 只桩 `M.log` 挡不住它 —— 那样"退回每轮一行"这个变异体会在**第一条**
# 断言就红（因为一条都没抓到），而不是在"同一天第二轮又打了一遍"上红。
# 判据要红在正确的地方，否则以后有人把消息改回 `_log()` 也看不出差别。
A._log = lambda msg, tag="", *a, **k: _logs.append(f"[{tag}] {msg}")
A.trading = lambda d: False           # 「今天休市」——要在确定性条件下测

def _n_nontrading():
    return sum(1 for l in _logs if "非交易日" in l)

def _runs_not_trading():
    p = A._rl.RUNS
    n = 0
    if os.path.exists(p):
        for ln in open(p, encoding="utf-8"):
            try:
                if json.loads(ln).get("status") == "not_trading_day":
                    n += 1
            except Exception:
                pass
    return n

# ---------- 1. 第一次：打一条「非交易日」 ----------
A.main()
check(_n_nontrading() == 1, f"首轮非交易日日志条数不对: {_logs}")
check(_runs_not_trading() >= 1, "首轮没写 runs.jsonl 的 not_trading_day（存活证据丢了）")

# ---------- 2. 当天第二轮：不再重复打，但流水照旧 ----------
A.main()
check(_n_nontrading() == 1, f"同一天第二轮又打了一遍（288 行/天的老毛病）: {_logs}")
check(_runs_not_trading() >= 2, "第二轮没留流水 —— 每日一条的日志不能替掉逐轮流水")

# ---------- 3. 跨天：重新允许打一条 ----------
_d = json.load(open(_PDW, encoding="utf-8"))
for k in list(_d.get("hosts", {})):
    _d["hosts"][k] = "2020-01-01"
json.dump(_d, open(_PDW, "w", encoding="utf-8"))
A.main()
check(_n_nontrading() == 2, f"跨天后没重新打: {_logs}")

# ---------- 4. 去重键记的是「今天」，且没污染别的键 ----------
_d2 = json.load(open(_PDW, encoding="utf-8"))
_today = datetime.date.today().isoformat()
check(_d2.get("hosts", {}).get("non-trading-day|watch") == _today,
      f"去重键不是今天: {_d2.get('hosts')}")

# ---------- 5. 当天再跑一轮仍是静默（写键之后不许再打） ----------
_logs.clear()
A.main()
check(_n_nontrading() == 0, f"当天第三轮又打了日志: {_logs}")
check(not any("非交易日" in l and "FEED" in l for l in _logs),
      f"换标签打出来了: {_logs}")

print(f"ALL PASS ({_ok} 个断言)")
