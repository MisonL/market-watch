#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""量比自算的 K 线取数**不得**走付费云端（`cloud=False`）。

## 现场（2026-12-18）

容器出口被封后 `http://push2his.eastmoney.com`（量比 K 线唯一主机）必判死，
判死后 `cj` 按主数据链的设计走代理→firecrawl→keenable：每次 5~9 秒、付费。

    10:03 那一轮：22 个板块逐个烧
      「量比取数预算耗尽（剩 1.0s），板块 BKxxxx 放弃自算」  ×22

而这 22 次付费调用**最后全部白费** —— 量比本来就有免费的接口 `f10` 兜底
（`analyze` 的三态 `_vr_src`）。所以这类"有了更好、没有也有真值"的精算
不该按主数据链的强度兜底。

## 钉死的判据

1. `cj(cloud=False)` 在主机判死 / 站点判死 / 直连重试用尽时，**一次都不许**
   调用 `_fallback_get`（那是代理+云端的入口）
2. 默认 `cloud=True` 行为不变（否则就是静默降级主数据链）
3. `hot.kline_stats` 真的把 `cloud=False` 传下去了（防"参数加了没接线"）
"""
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_knc_")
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


_URL = "http://push2his.eastmoney.com/api/qt/stock/kline/get?secid=90.BK0451"

# ---------- ① 默认行为：仍然走兜底（反向控制） ----------
_calls = []


def _fake_fb(url, ref=None, host=None, timeout=20, probe=False):
    _calls.append((url, host))
    return {"data": {"klines": ["x"]}}


_orig_fb = M._fallback_get
try:
    M._fallback_get = _fake_fb
    # 不桩 `_mark_dead`：判死状态要真的落进沙箱（`MW_DIR` 是临时目录），
    # 否则 `_host_dead()` 恒 False，② 就落到了函数末尾那个兜底点、
    # 测不到「主机判死」这一支（变异测试暴露过：删掉该支判断仍全绿）。
    _calls.clear()
    _r = M.cj(_URL, retries=0, timeout=1)
    check(_calls, "① 默认 cloud=True 必须仍走兜底（反向控制：否则本用例测不到东西）")
    check(_r is not None, "① 默认路径应拿到兜底结果")

    # ---------- ② 主机判死 + cloud=False：一次都不许兜底 ----------
    # 必须**只**让主机判死生效：`_site_down()` 会让站点级闸抢先截住（那条
    # 分支返回 SITE_DOWN 而非 None），那样本用例就测不到主机判死分支了。
    _orig_site_down = M._site_down
    M._site_down = lambda h: False
    try:
        # 判死键是 `_host_key()`（协议+主机名），不是裸主机名
        M._mark_dead(M._host_key(_URL))
        _calls.clear()
        _r2 = M.cj(_URL, retries=0, timeout=1, cloud=False)
        check(_r2 is None, f"② 判死且 cloud=False 应返回 None，实得 {_r2!r}")
        check(not _calls, f"② 判死且 cloud=False **不许**调 _fallback_get，实得 {len(_calls)} 次")
    finally:
        M._site_down = _orig_site_down

    # ---------- ③ 站点级判死 + cloud=False：SITE_DOWN，且不兜底 ----------
    # `cj` 的站点闸用的是 `_site_down()`；桩掉主机判死，让站点闸独占生效。
    _orig_site_down = M._site_down
    M._site_down = lambda h: True
    try:
        _calls.clear()
        _r3 = M.cj(_URL, retries=0, timeout=1, cloud=False)
        check(_r3 is M.SITE_DOWN,
              f"③ 站点判死且 cloud=False 应返回 SITE_DOWN，实得 {_r3!r}")
        check(not _calls, f"③ 站点判死时 cloud=False 也不许兜底，实得 {len(_calls)} 次")
    finally:
        M._site_down = _orig_site_down
    # ---------- ③b 直连重试用尽 + cloud=False：None，不兜底 ----------
    # 这条才是线上 22 次白烧的**实际路径**：主机没被判死、站点没被判死，
    # 直连逐次失败（容器里 000 / 连接被拒），最后落到函数末尾那个兜底点。
    class _FakeRun:
        returncode = 0
        stdout = ""
        stderr = ""

    _orig_run = M.subprocess.run
    _orig_sd3 = M._site_down
    _orig_hd = M._host_dead
    try:
        M.subprocess.run = lambda *a, **k: _FakeRun()
        M._site_down = lambda h: False
        M._host_dead = lambda h, half_open=True: False
        _calls.clear()
        _r3b = M.cj(_URL, retries=0, timeout=1, cloud=False)
        check(_r3b is None, f"③b 直连失败且 cloud=False 应返回 None，实得 {_r3b!r}")
        check(not _calls, f"③b 直连重试用尽后**不许**兜底，实得 {len(_calls)} 次")
    finally:
        M.subprocess.run = _orig_run
        M._site_down = _orig_sd3
        M._host_dead = _orig_hd
finally:
    M._fallback_get = _orig_fb

# ---------- ④ hot.kline_stats 真的传了 cloud=False ----------
# ⚠️ 2026-12-19：必须显式传 `now=`（盘中时刻）—— `kline_stats` 在开盘
# 30 分钟内/收盘后直接早退（`hm <= 9:30` / `elapsed < 15`），不传 now
# 就依赖当前墙钟：半夜或周末跑全量时一次请求都不发，④ 假红。
# `[实测]` 2026-12-19 00:20 全量跑：②③ 绿、④「应至少发一次 K 线请求」红。
import datetime as _dt
import hot

_seen = []


def _fake_cj(url, **kw):
    _seen.append(kw)
    return {}


_orig_hot_cj = hot._cj
try:
    hot._cj = _fake_cj
    hot._VR_BASE.clear()
    hot.kline_stats("BK9999", 1e8, now=_dt.datetime(2026, 12, 18, 10, 30),
                    budget_s=5)
finally:
    hot._cj = _orig_hot_cj

check(_seen, "④ kline_stats 应至少发一次 K 线请求（否则测不到传参）")
check(all(kw.get("cloud") is False for kw in _seen),
      f"④ kline_stats 必须传 cloud=False，实得 {_seen}")

print(f"ALL PASS ({_ok} 断言)")
