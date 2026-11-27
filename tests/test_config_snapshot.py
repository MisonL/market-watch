"""取数、分母、异动判断必须用**同一份**配置快照（2026-11-27）。

Codex 指出：`_main()` 里原先
  · 请求用 `watch_secids()`（读盘第 1 次）
  · 分母用 `watch_secids()`（读盘第 2 次）
  · `evaluate()` 里 `_cfg_items("watch")`（读盘第 3 次）
  · `evaluate()` 里 `threshold("watch_fund_pct")`（读盘第 4 次）

取数期间热更新 `sectors.json`，四份就会不一致。实测形态：名单里
`BK1036` 被移出、阈值从 8% 降到 4%，但它 +6% 的行情**仍被记成异动**，
而且这条记录会留到下一轮；分母还会按旧名单算出 12/12「完整」。

⚠️ 为什么必须跑**真正的 `_main()`**：
    仅断言 `evaluate()` 的签名（`watch_items` 在不在参数里）什么也证明不了
    —— 把 `_main` 里的传参删掉、或让 `evaluate` 收下参数却仍自己重读，
    签名断言照样通过（Codex 在隔离副本里两种都试过，全过）。
    判据只能是**行为**：配置在取数期间变了，请求/分母/事件用的是哪一份。
"""
import os, sys, tempfile, atexit, shutil, subprocess, json

_D = tempfile.mkdtemp(prefix="mw_cfg_")
atexit.register(shutil.rmtree, _D, ignore_errors=True)
_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


def main():
    out = os.path.join(_D, "out.json")
    probe = os.path.join(_D, "probe.py")
    with open(probe, "w", encoding="utf-8") as f:
        f.write(
            "import os, sys, json, datetime as _dt\n"
            "sys.path.insert(0, os.environ['SRC'])\n"
            "import marketlib as ML\n"
            "import collect\n"
            # 固定到交易时段内（否则 _main 直接 out_of_window，什么都不写）
            "class _FDT(_dt.datetime):\n"
            "    @classmethod\n"
            "    def now(cls, tz=None):\n"
            "        return _dt.datetime(2026, 11, 27, 10, 30)\n"
            "collect.datetime = type('_D', (), {\n"
            "    'datetime': _FDT, 'date': _dt.date, 'timedelta': _dt.timedelta})()\n"
            "collect.HOLIDAYS = set()\n"
            "collect.index_secids = lambda: ['1.000001']\n"
            "collect.hk_secids = lambda: []\n"
            # f184 = 主力净占比，板块资金判定的唯一依据；缺了它
            # evaluate() 会直接 continue，一个事件都产不出来。
            # 给 +9.0%：高于旧阈值 8% 也高于新阈值 4%，用来区分"阈值取自哪一版"。
            "collect._quotes = lambda req: {s: {'f2': 100.0, 'f3': 1.0,\n"
            "                                 'f14': s, 'f184': 9.0,\n"
            "                                 'f62': 1.2e9} for s in req}\n"
            "collect._trend = lambda s: None\n"
            "collect._news = lambda *a, **k: []\n"
            "collect._log = lambda *a, **k: None\n"
            # ---- 关键：配置**每次读都不同**，模拟取数期间热更新 ----
            "_n = {'cfg': 0, 'thr': 0}\n"
            "def _cfg_items(seg, cfg=None):\n"
            "    if seg != 'watch':\n"
            "        return []\n"
            "    _n['cfg'] += 1\n"
            "    if _n['cfg'] == 1:\n"
            "        return [('', {'code': '90.BK0001'}), ('', {'code': '90.BK0002'})]\n"
            "    return [('', {'code': '90.BK0099'})]\n"
            "def _threshold(k, d=None, cfg=None):\n"
            "    if k == 'watch_fund_pct':\n"
            "        _n['thr'] += 1\n"
            "        return 8.0 if _n['thr'] == 1 else 4.0\n"
            "    return d\n"
            "ML._cfg_items = _cfg_items\n"
            "collect._cfg_items = _cfg_items\n"
            "ML.threshold = _threshold\n"
            "collect.threshold = _threshold\n"
            # 让 watch_secids 用**真实的**实现（它内部读 ML._cfg_items）
            "collect.watch_secids = ML.watch_secids\n"
            # 记录真正被请求的标的
            "_orig_q = collect._quotes\n"
            "_seen = []\n"
            "def _q(req):\n"
            "    _seen[:] = list(req)\n"
            "    return _orig_q(req)\n"
            "collect._quotes = _q\n"
            "rc = collect._main()\n"
            "json.dump({'rc': rc, 'req': _seen, 'calls': _n,\n"
            "           'health': ML._load_json(collect.FEED_HEALTH, None),\n"
            "           'events': (ML._load_json(collect.OUT, {}) or {}).get('ev', [])},\n"
            "          open(os.environ['OUT'], 'w'))\n")

    env = dict(os.environ, SRC=_SRC, OUT=out, MW_DIR=_D)
    r = subprocess.run([sys.executable, probe], env=env,
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise SystemExit(f"FAIL: probe 崩了：\n{r.stderr[-1500:]}")
    got = json.load(open(out, encoding="utf-8"))

    # ⓪ 本轮必须真的**采集成功**：否则下面所有检查都会因为 rc != ok
    #    被跳过，测了个寂寞（Codex 2026-11-27 实测：忽略阈值传参仍 7 项全过）。
    check(got.get("rc") == "ok",
          f"本轮采集应成功（rc=ok），实际 {got.get('rc')!r} —— "
          f"夹具不完整会让后续断言全部空转")

    # 落盘的异动事件必须用**旧名单 + 旧阈值**（而不是新名单/新阈值）
    _ev = got.get("events") or []
    _evk = " ".join(str(e.get("k", "")) for e in _ev if isinstance(e, dict))
    check("BK0001" in _evk or "BK0002" in _evk,
          f"异动事件应来自首次读到的名单，实际 {_ev!r}")
    check("BK0099" not in _evk,
          f"事件里不许出现热更新后的新板块，实际 {_ev!r}")

    # ① 请求必须用**第一次**读到的名单（BK0001/BK0002），不是后来的 BK0099
    _req = " ".join(got["req"])
    check("BK0001" in _req and "BK0002" in _req,
          f"请求应使用首次读到的名单，实际 {got['req']!r}")
    check("BK0099" not in _req,
          f"请求不许混进热更新后的新板块，实际 {got['req']!r}")

    # ② 分母也是同一份（2 个），不是新名单的 1 个
    _h = got.get("health") or {}
    _sec = (_h.get("sector") or {})
    if got.get("rc") == "ok":
        check(_sec.get("den") == 2,
              f"分母必须是首次读到的 2 个板块，实际 {_sec!r}")
        check(_h.get("states", {}).get("sector") in ("ok", "partial", "failed"),
              f"states 必须被写入，实际 {_h.get('states')!r}")
        # ③ 取数确实发生过（否则上面几条都是空转）
        check(len(got["req"]) >= 2, f"应当真的请求过标的，实际 {got['req']!r}")

    # ④ 配置**只许读一次**（这是本项最精确的判据）。
    #    每多读一次就多一个"请求/分母/判断用了不同名单"的窗口。
    #    实测注入：`evaluate` 改成自己重读 → cfg 变 2；去掉阈值传参 → thr 变 2。
    check(got["calls"]["cfg"] == 1,
          f"_cfg_items('watch') 应恰好读 1 次（请求、分母、判断共用），"
          f"实际 {got['calls']['cfg']} 次 —— 每多一次就多一个不一致窗口")
    check(got["calls"]["thr"] == 1,
          f"watch_fund_pct 阈值应恰好读 1 次，实际 {got['calls']['thr']} 次 ——"
          f"否则会出现'旧名单 + 新阈值'的错误异动")

    print(f"PASS: {_ok} checks")


if __name__ == "__main__":
    main()
