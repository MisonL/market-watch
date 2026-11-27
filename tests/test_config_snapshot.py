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
            #
            # 两个板块给**不同**的占比，用来做正反例断言：
            #   BK0001 = 6.0%  -> 低于旧阈值 7.0，不触发
            #   BK0002 = 7.5%  -> 高于旧阈值 7.0、低于代码兜底 8.0，触发
            # 为什么旧阈值取 7.0 而不是 8.0：8.0 恰好等于 `threshold()` 的
            # **代码兜底**，那样"读到了配置"和"退回兜底"结果一样，区分不了。
            # 取 7.0 + 7.5% 后：真用配置才会触发，退回兜底(8.0)则一条都不触发。
            "collect._quotes = lambda req: {s: {'f2': 100.0, 'f3': 1.0,\n"
            "                                 'f14': s, 'f62': 1.2e9,\n"
            "                                 'f184': (6.0 if s.endswith('BK0001') else 7.5)}\n"
            "                                for s in req}\n"
            "collect._trend = lambda s: None\n"
            "collect._news = lambda *a, **k: []\n"
            "collect._log = lambda *a, **k: None\n"
            # ---- 关键：让 config() **每次调用都返回不同版本** --------------
            # 不能只 stub _cfg_items/threshold —— 那样注入"去掉 cfg= "
            # 仍然看不出差别（stub 自己的返回值不变）。真正的风险是
            # `config()` 按 mtime 重载：两次调用之间文件一变就不同版本。
            # 所以这里 stub `config()` 本身，让第 1 次返回旧版、之后返回新版；
            # `_cfg_items` / `threshold` 一律用**真实实现**。
            "_n = {'cfg': 0, 'reload': 0, 'thr_reload': 0}\n"
            "def _mk(v):\n"
            "    return {'watch': ([{'code': '90.BK0001'}, {'code': '90.BK0002'}]\n"
            "                      if v == 1 else [{'code': '90.BK0099'}]),\n"
            "            'thresholds': {'watch_fund_pct': 7.0 if v == 1 else 4.0}}\n"
            "def _config(reload=False):\n"
            "    _n['cfg'] += 1\n"
            "    return _mk(1 if _n['cfg'] == 1 else 2)\n"
            "ML.config = _config\n"
            "collect.config = _config\n"
            # 计数：**没传 cfg=** 的 watch 读取与阈值读取各发生几次
            "_orig_items = ML._cfg_items\n"
            "def _items(*sec, cfg=None):\n"
            "    if 'watch' in sec and cfg is None:\n"
            "        _n['reload'] += 1\n"
            "    return _orig_items(*sec, cfg=cfg)\n"
            "ML._cfg_items = _items\n"
            "collect._cfg_items = _items\n"
            "_orig_thr = ML.threshold\n"
            "def _thr(k, d=None, cfg=None):\n"
            "    if k == 'watch_fund_pct' and cfg is None:\n"
            "        _n['thr_reload'] += 1\n"
            "    return _orig_thr(k, d, cfg=cfg)\n"
            "ML.threshold = _thr\n"
            "collect.threshold = _thr\n"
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

    # (0) 本轮必须真的**采集成功**：否则下面所有检查都会因为 rc != ok
    #    被跳过，测了个寂寞（Codex 2026-11-27 实测：忽略阈值传参仍 7 项全过）。
    check(got.get("rc") == "ok",
          f"本轮采集应成功（rc=ok），实际 {got.get('rc')!r} —— "
          f"夹具不完整会让后续断言全部空转")

    # 落盘事件必须按**旧阈值 8%** 判：夹具的 6% 达不到 8%，所以
    # 一条 fund 事件都不该有。若阈值被重读成新的 4%，6% 就会触发 ——
    # 这条断言直接区分"阈值取自哪一版"，而不只是看读了几次配置。
    _ev = got.get("events") or []
    _evk = " ".join(str(e.get("k", "")) for e in _ev if isinstance(e, dict))
    # 正反例：BK0002(7.5%) 越过旧阈值 7.0 必须落盘；BK0001(6.0%) 不许落盘。
    # 同时排除两种"看起来对"的错误：退回代码兜底 8.0（两条都不触发）、
    # 或用上新阈值 4.0（两条都触发）。
    check("BK0002" in _evk,
          f"7.5% 应越过旧阈值 7.0 并落盘；没有说明阈值退回了兜底 8.0：{_ev!r}")
    check("BK0001" not in _evk,
          f"6.0% 不该越过旧阈值 7.0；出现说明用了新阈值 4.0：{_ev!r}")
    check("BK0099" not in _evk,
          f"事件里不许出现热更新后的新板块，实际 {_ev!r}")

    # (1) 请求必须用**第一次**读到的名单（BK0001/BK0002），不是后来的 BK0099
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
    # 判据：watch 名单与阈值**都不许绕过快照去重读配置**
    # （每绕过一次就多一个"名单/阈值来自不同版本"的窗口）
    check(got["calls"]["reload"] == 0,
          f"watch 名单不许重读配置（应全部走快照），实际重读 "
          f"{got['calls']['reload']} 次")
    check(got["calls"]["thr_reload"] == 0,
          f"watch_fund_pct 阈值不许重读配置，实际重读 "
          f"{got['calls']['thr_reload']} 次 —— 会出现旧名单配新阈值")

    print(f"PASS: {_ok} checks")


if __name__ == "__main__":
    main()
