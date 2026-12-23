#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""没配代理时预热必须**照跑**（走免费/直连），而不是 rc=2 退出。

## 为什么（2026-12-23）

`tools/warm_members.py` 里写着「本工具只走代理，不拿本机 IP 空撞东财」，
无代理就 `return 2`。这句话已经被实测推翻：

`[实测]` 2026-12-23 12:38 生产容器内（`MW_PROXY=''`，完全直连）随机 30 个板块
跑 `hot._clist("b:BKxxxx","f12")` → **30/30 有数据，均 0.18s、p95 0.33s**，
1047 个板块按此速率全量约 3 分钟。而 `marketlib.clist()` 对 `b:BKxxxx`
**本来就先走免费源**、代理只是兜底（12-19 复审 P3-11 只订正了注释，代码没跟着改）。

`[实测]` 后果：12-22 15:10 代理下线后 `state/cache/members/` **零写入**
（`find -newermt "2026-12-22 15:15"` = 0 个文件），而 `MEMBERS_TTL = 7 天`
→ 12-29 起成分股全面过期，热点榜退化成子集，`[预热任务]` 每天报 ❌。

## 钉死的判据

1. `MW_PROXY=""` → rc **不是 2**，仍调用 `_warm_all`（代码数量 = 免费列表数）
2. 无代理时**不得**把 `M.cj` 改写成 `M.proxy_json`（那等于把免费通道关掉）
3. 无代理时列表兜底翻页传的是**当前 cj**（直连），不是 `proxy_json`
4. 有代理时行为不变：`M.cj is M.proxy_json`（预热一次批量，不付直连失败）
5. 两条路径都要清掉单轮取数截止（`set_data_deadline(None)`）
"""
import importlib.util
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
bad = 0


def check(cond, msg):
    global bad
    if not cond:
        bad += 1
        print(f"  ❌ {msg}")


os.environ["MW_FREE_SECTORS"] = "1"
os.environ["MW_WARM_STATUS_FILE"] = tempfile.mktemp(
    prefix="mw_warmst_", suffix=".json")
_spec = importlib.util.spec_from_file_location(
    "mw_warm_np", os.path.join(_ROOT, "tools", "warm_members.py"))
WM = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(WM)

sys.path.insert(0, os.path.join(_ROOT, "src"))
import marketlib as M

_orig = {"free": M._em_free_rows, "paged": WM._paged_codes,
         "warm": WM._warm_all, "nt": WM._nontrading_skip,
         "sd": WM._same_day_skip, "oktd": WM._status_ok_today,
         "cj": M.cj, "deadline": M.set_data_deadline}
WM._nontrading_skip = lambda *a, **k: False
WM._same_day_skip = lambda *a, **k: False
WM._status_ok_today = lambda *a, **k: False

_trace = {"paged_cj": [], "warm": None, "deadline": 0, "proxy_calls": 0}


def _mk_rows(n, prefix):
    return [{"f12": f"{prefix}{i:04d}", "f14": f"板块{i}"} for i in range(n)]


def _stub(free_counts):
    seq = list(free_counts)
    idx = [0]

    def _fake_free(fs, keys=None, budget_s=None):
        i = idx[0]
        idx[0] += 1
        n = seq[i] if i < len(seq) else seq[-1]
        return _mk_rows(n, "BK" if i == 0 else "BC"), n

    def _fake_paged(fetch, fs, **kw):
        _trace["paged_cj"].append(fetch)
        c = ["BKF%04d" % i for i in range(950)]
        return (c, True) if kw.get("with_meta") else c

    def _fake_warm(codes, workers, limit=0, incomplete=False):
        _trace["warm"] = (list(codes), workers, limit, incomplete)
        return 0

    def _fake_deadline(v):
        _trace["deadline"] += 1

    def _fake_proxy(url, **kw):
        _trace["proxy_calls"] += 1
        return {}

    M._em_free_rows = _fake_free
    M.proxy_json = _fake_proxy
    WM._paged_codes = _fake_paged
    WM._warm_all = _fake_warm
    M.set_data_deadline = _fake_deadline


try:
    # ---------- ①②③⑤ 无代理：照跑、不改 cj、兜底用直连、清截止 ----------
    os.environ["MW_PROXY"] = ""                      # 显式空 = 不用代理
    _cj_before = M.cj
    _trace.update(paged_cj=[], warm=None, deadline=0, proxy_calls=0)
    _stub([500, 576])                                # 免费列表 1076 ≥900
    _rc = WM._run(["--workers", "2", "--limit", "5"])
    check(_rc != 2, f"① 无代理仍按『退出 2 = 没配代理』处理（rc={_rc}）")
    check(_rc == 0, f"① rc 应为 0，实得 {_rc}")
    check(_trace["warm"] is not None, "① 无代理时必须调用 _warm_all")
    if _trace["warm"]:
        _codes = _trace["warm"][0]
        check(len(_codes) == 1076,
              f"① 预热的板块数应为免费列表 1076，实得 {len(_codes)}")
    check(M.cj is _cj_before,
          "② 无代理时 M.cj 被改成了 proxy_json —— 等于把免费/直连通道关掉")
    check(_trace["deadline"] >= 1, "⑤ 没清掉单轮取数截止（批量预热会被半路掐）")

    # ③ 免费列表不足 → 兜底翻页必须用当前 cj（直连），不是 proxy_json
    _trace.update(paged_cj=[], warm=None)
    _stub([100, 120])                                # <900，触发回退
    _rc2 = WM._run(["--workers", "2", "--limit", "5"])
    check(_trace["paged_cj"], "③ 免费列表不足时没有回退到翻页")
    if _trace["paged_cj"]:
        check(_trace["paged_cj"][0] is not M.proxy_json,
              "③ 无代理时兜底翻页仍把 proxy_json 当取数函数（死路）")
        check(_trace["paged_cj"][0] is _cj_before,
              "③ 兜底翻页应传当前 cj（直连/免费）")
    check(_rc2 == 0, f"③ rc 应为 0，实得 {_rc2}")

    # ---------- ④ 有代理：行为一字不变 ----------
    os.environ["MW_PROXY"] = "socks5h://127.0.0.1:9"
    _trace.update(paged_cj=[], warm=None, proxy_calls=0)
    _stub([500, 576])
    _rc3 = WM._run(["--workers", "2", "--limit", "5"])
    check(_rc3 == 0, f"④ 有代理时 rc 应为 0，实得 {_rc3}")
    check(M.cj is M.proxy_json,
          "④ 有代理时必须继续强制走代理（这条机制不该被顺手删掉）")
finally:
    M._em_free_rows = _orig["free"]
    WM._paged_codes = _orig["paged"]
    WM._warm_all = _orig["warm"]
    WM._nontrading_skip = _orig["nt"]
    WM._same_day_skip = _orig["sd"]
    WM._status_ok_today = _orig["oktd"]
    M.cj = _orig["cj"]
    M.set_data_deadline = _orig["deadline"]
    for k in ("MW_PROXY", "MW_FREE_SECTORS", "MW_WARM_STATUS_FILE"):
        os.environ.pop(k, None)

assert bad == 0, f"{bad} 处不符合预期"
print("ALL PASS (无代理照跑免费通道；cj 不被改写；兜底翻页用直连；有代理行为不变)")
