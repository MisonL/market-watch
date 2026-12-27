"""`_daily_log_once` 的去重名单必须只留今天，否则它只增不减。

[实测] 2026-12-27 看生产 `state/cache/perm_dead_warn.json`：**1755 条 / 75KB**，
最早的条目是 2026-09-30，其中 909 条是 `hit:b:BKxxxx|em_free` 这类**板块级**
每日一次键。而判据写的是 `_h.get(_k) == _today` —— 隔日条目永远不会再命中，
纯死重；代价不只是磁盘：每报一条新日志都要 `flock + 整份读改写` 这 75KB，
12-25 那天 883 次成分股免费取数就是 883 次这种重写。
"""
import os, sys, json, time, tempfile, atexit, shutil, datetime
_td = os.environ.get("MW_DIR") or tempfile.mkdtemp(prefix="mw_t_")
os.environ["MW_DIR"] = _td
atexit.register(shutil.rmtree, _td, ignore_errors=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
import marketlib as M

_ok = 0
def check(cond, msg):
    global _ok
    assert cond, "❌ " + msg
    _ok += 1

_TMP = tempfile.mkdtemp(prefix="mw_pdw_")
M._PERM_DEAD_LOG_FILE = os.path.join(_TMP, "perm_dead_warn.json")
_today = datetime.date.today().isoformat()
_logs = []
M.log = lambda msg, tag="": _logs.append(f"[{tag}] {msg}")


def _seed():
    json.dump({"date": _today, "hosts": {
        "hit:b:BK0001|em_free": "2026-09-30",      # 隔日死重
        "permdead|https://x.example": "2026-12-01",  # 隔日死重
        "hits:idx_weak|collect": _today,             # 今天的，必须留
        "坏值": None,                                 # 非日期值，必须清
    }}, open(M._PERM_DEAD_LOG_FILE, "w", encoding="utf-8"))


# ---------- 1. 报一条新日志时，隔日条目被清掉、今天的留着 ----------
_seed()
M._daily_log_once("em_free", "hit:b:BK0002", "成分股走免费接口")
d = json.load(open(M._PERM_DEAD_LOG_FILE, encoding="utf-8"))
h = d.get("hosts", {})
check(h.get("hit:b:BK0002|em_free") == _today, f"新键没记下: {h}")
check(h.get("hits:idx_weak|collect") == _today, f"今天的其它键被误删: {h}")
check("hit:b:BK0001|em_free" not in h and "permdead|https://x.example" not in h,
      f"隔日条目还在（名单只增不减 → 越写越大的 75KB）: {sorted(h)}")
check("坏值" not in h, f"非日期值的脏条目没被清: {h}")
check(len(_logs) == 1, f"首次上报没打日志: {_logs}")

# ---------- 2. 同一键当天第二次不再打日志（去重语义没被改坏） ----------
_logs.clear()
M._daily_log_once("em_free", "hit:b:BK0002", "成分股走免费接口")
check(not _logs, f"当天重复上报又打了一遍日志（去重失效）: {_logs}")
d2 = json.load(open(M._PERM_DEAD_LOG_FILE, encoding="utf-8"))
check(sorted(d2["hosts"]) == sorted(h), f"第二次调用改写了名单: {sorted(d2['hosts'])}")

# ---------- 3. 跨天后同一条目要能重新报（清理不能顺手把今天也删了） ----------
_logs.clear()
json.dump({"date": "2020-01-01", "hosts": {"hit:b:BK0003|em_free": "2020-01-01"}},
          open(M._PERM_DEAD_LOG_FILE, "w", encoding="utf-8"))
M._daily_log_once("em_free", "hit:b:BK0003", "成分股走免费接口")
check(len(_logs) == 1, f"跨天后没有重新上报: {_logs}")
d3 = json.load(open(M._PERM_DEAD_LOG_FILE, encoding="utf-8"))
check(d3["hosts"].get("hit:b:BK0003|em_free") == _today, f"跨天没刷新成今天: {d3['hosts']}")

# ---------- 4. 名单坏成非 dict 时不影响取数（只留痕/静默） ----------
_logs.clear()
open(M._PERM_DEAD_LOG_FILE, "w", encoding="utf-8").write("[1,2,3]")
try:
    M._daily_log_once("em_free", "hit:b:BK0004", "x")
    _threw = False
except Exception as _e:
    _threw = True
check(not _threw, "名单是列表时 _daily_log_once 抛异常了（会拖垮取数）")
json.dump({"date": _today}, open(M._PERM_DEAD_LOG_FILE, "w", encoding="utf-8"))
try:
    M._daily_log_once("em_free", "hit:b:BK0005", "x")
    _threw2 = False
except Exception:
    _threw2 = True
check(not _threw2, "缺 hosts 键时抛异常了")

shutil.rmtree(_TMP, ignore_errors=True)
print(f"ALL PASS ({_ok} 个断言)")
