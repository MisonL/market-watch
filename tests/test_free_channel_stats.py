"""免费渠道的日用量必须进 `source_stat.json`，不能只留在会轮转的日志里。

[实测] 2026-12-27 看 12-25 那天：`成分股走免费接口 data.eastmoney.com` 打了
**883 行**（免费源扛了当天几乎全部成分股取数），而 `source_stat.json` 的
12-25 一行只有 `em / em_push2 / em_push2_http / em_his_http` 四个键 ——
「今天有多少取数其实来自免费接口」这个数**账上根本查不到**，
面板与自检的 `[取数来源]` 只能显示走了哪台付费主机。
本仓库自己的教训也写着：日志会被噪音淹掉，计数不会（见 `_source_bump` 的注释）。
"""
import os, sys, json, tempfile, atexit, shutil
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

# 全部旁路都隔离到临时文件，桩掉网络
_bumps = []
M._source_bump = lambda name, n=1: _bumps.append((name, int(n)))
M._daily_log_once = lambda *a, **k: None
M.log = lambda *a, **k: None
M._ordered_em_hosts = lambda *a, **k: ["https://push2.eastmoney.com/api/qt/clist/get"]
M._fetch = lambda *a, **k: None
# ⚠️ 免费分支落空时 `clist()` 会照旧往下打付费主机 —— 本文件只判记账，
#    必须把 `cj` 也桩死，否则用例会真的去联网重试（实测卡满超时）。
M.cj = lambda *a, **k: None
os.environ["MW_FREE_SECTORS"] = "1"

# ---------- 1. 成分股走免费 → 记 em_free_members ----------
_rows = [{"f12": f"6{i:05d}", "f14": f"股{i}"} for i in range(83)]
M._em_free_rows = lambda fs, keys=None, budget_s=None: (_rows, 83)
got = M.clist("b:BK0451", "f12", with_total=True)
check(got and len(got[0]) == 83, f"免费成分股没接上: {got}")
check(("em_free_members", 83) in _bumps, f"成分股没记用量: {_bumps}")

# ---------- 2. 板块列表走免费 → 记 em_free_sectors ----------
_bumps.clear()
_big = [{"f12": f"BK{i:04d}", "f14": f"板块{i}", "f62": i} for i in range(576)]
M._em_free_rows = lambda fs, keys=None, budget_s=None: (_big, 576)
out = M.clist("m:90+t:2", "f12,f14,f62", pz=600, fid="f62", po=1)
check(out and len(out) == 576, f"免费板块列表没接上: {len(out) if out else out}")
check(("em_free_sectors", 576) in _bumps, f"板块列表没记用量: {_bumps}")

# ---------- 3. 没走免费就不许记（否则统计会说谎） ----------
_bumps.clear()
M._em_free_rows = lambda fs, keys=None, budget_s=None: (None, None)
M.clist("b:BK0451", "f12", with_total=True)
check(not _bumps, f"免费接口没拿到东西却记了用量: {_bumps}")

_bumps.clear()
os.environ["MW_FREE_SECTORS"] = "0"          # 关掉免费优先开关
M._em_free_rows = lambda fs, keys=None, budget_s=None: (_rows, 83)
M.clist("b:BK0451", "f12", with_total=True)
check(not _bumps, f"开关关掉后仍记了免费用量: {_bumps}")
os.environ["MW_FREE_SECTORS"] = "1"

# ---------- 4. 定向补扫（非主扫形状）不该被算成免费板块列表 ----------
_bumps.clear()
M._em_free_rows = lambda fs, keys=None, budget_s=None: (_rows, 83)
M.clist("m:90+t:2", "f12,f14,f62", pz=100, fid="f3", po=0)   # pz<500 且形状不对
check(not any(k == "em_free_sectors" for k, _ in _bumps),
      f"补扫形状被当成免费主扫记账: {_bumps}")

# ---------- 5. 指数行情兜底 → 记 em_free_quote ----------
_bumps.clear()
_logs = []
M.log = lambda msg, tag="": _logs.append(msg)
M._free_quote_rows = lambda ids: {ids[0]: {"f12": ids[0][-6:], "f2": 3583.72,
                                           "f3": 0.5, "_ts": "x" * 14}}
M._fetch = lambda *a, **k: None
M._ordered_em_hosts = lambda *a, **k: ["https://push2.eastmoney.com/api/qt/ulist.np/get"]
import feeds
feeds.backup_quotes = lambda codes: {}
q = M.quotes(["1.000001"], allow_backup=True)
check("1.000001" in q, f"指数免费兜底没接上: {q}")
check(("em_free_quote", 1) in _bumps, f"指数免费兜底没记用量: {_bumps}")

print(f"ALL PASS ({_ok} 个断言)")
