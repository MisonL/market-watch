"""自检入口的全局「每日一次」名单屏蔽：自检不许消耗生产 perm_dead_warn.json 的当日键。

[实测] 2026-12-27：`hit|em_free_quote` 键被 11:19 与 13:33 两次启动自检写掉，
而 watch.log / selfcheck.out 里一行「指数行情走免费接口」都没有 ——
`M.LOG = os.devnull` 只挡了文字，而 `_daily_log_once()` 是"先写注册表、再打日志"。
后果落在最要紧的那天：盘中 push2 真挂了、免费兜底顶上，10:35 的自检先把当日键
吃掉并吞掉文字，白天那条唯一的诊断行就永远不出现。
"""
import os, sys, ast, json, time, hashlib, tempfile, atexit, shutil, datetime
_td = os.environ.get("MW_DIR") or tempfile.mkdtemp(prefix="mw_t_")
os.environ["MW_DIR"] = _td
atexit.register(shutil.rmtree, _td, ignore_errors=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
import marketlib as M
import selfcheck as SC

_ok = 0
def check(cond, msg):
    global _ok
    assert cond, "❌ " + msg
    _ok += 1

_TMP = tempfile.mkdtemp(prefix="mw_dos_")
try:
    # 把"生产"名单放进临时目录并预置一条今日键（模拟真实生产状态）
    _prod = os.path.join(_TMP, "perm_dead_warn.json")
    _today = datetime.date.today().isoformat()
    json.dump({"date": _today, "hosts": {"hit|em_free_quote": _today}},
              open(_prod, "w", encoding="utf-8"))
    _prod_sha = hashlib.sha256(open(_prod, "rb").read()).hexdigest()
    _orig_file = M._PERM_DEAD_LOG_FILE
    M._PERM_DEAD_LOG_FILE = _prod

    # ---------- 1. 屏蔽生效：名单指到临时文件，且路径带 pid（并发安全） ----------
    _logs = []
    _orig_log = M.log
    M.log = lambda msg, tag="": _logs.append(msg)
    _path = SC._daily_once_shield(M)
    try:
        check(_path and _path != _prod, f"屏蔽没改路径: {_path!r}")
        check(str(os.getpid()) in _path, f"临时名单没带 pid（并发自检会互踩）: {_path}")
        check(M._PERM_DEAD_LOG_FILE == _path, "常量没指到临时名单")
        check(SC.PDW_SHIELD_PATH[0] == _path, "PDW_SHIELD_PATH 没记下路径（副作用判据认不到账）")

        # ---------- 2. 屏蔽期间写键：生产逐字节不变，临时名单有键 ----------
        M._daily_log_once("em_free_quote", "hit", "指数行情走免费接口")
        check(hashlib.sha256(open(_prod, "rb").read()).hexdigest() == _prod_sha,
              "屏蔽期间生产 perm_dead_warn.json 被改了（自检吃掉了当日键）")
        _d = json.load(open(_path, encoding="utf-8"))
        check(_d.get("hosts", {}).get("hit|em_free_quote") == _today,
              f"临时名单没记下键: {_d}")
        check(_logs == ["指数行情走免费接口"], f"屏蔽期间日志仍打出来了: {_logs}")
    finally:
        M.log = _orig_log
        SC._daily_once_unshield(M, _path)

    # ---------- 2b. 上一轮被 SIGKILL 留下的陈旧临时名单要清掉 ----------
    _tdir = os.path.dirname(_path)
    _stale = os.path.join(_tdir, "_sc_daily_once_99999999.json")
    _fresh = os.path.join(_tdir, "_sc_daily_once_99999998.json")
    for _f in (_stale, _fresh):
        open(_f, "w", encoding="utf-8").write("{}")
    _old = time.time() - 2 * 86400
    os.utime(_stale, (_old, _old))
    _p2 = SC._daily_once_shield(M)
    try:
        check(not os.path.exists(_stale), "24h 前的陈旧临时名单没被清掉（/tmp 只增不减）")
        check(os.path.exists(_fresh), "刚写的临时名单被误删了（还在用）")
    finally:
        SC._daily_once_unshield(M, _p2)
        for _f in (_fresh, _fresh + ".lock"):
            try:
                os.remove(_f)
            except OSError:
                pass

    # ---------- 3. 还原：路径指回生产，临时文件与 .lock 都删掉 ----------
    check(M._PERM_DEAD_LOG_FILE == _prod,
          f"还原后没指回生产: {M._PERM_DEAD_LOG_FILE}")
    check(SC.PDW_SHIELD_PATH[0] is None, f"PDW_SHIELD_PATH 没清: {SC.PDW_SHIELD_PATH[0]}")
    check(not os.path.exists(_path), f"临时名单没删: {_path}")
    check(not os.path.exists(_path + ".lock"), "临时名单的 .lock 侧车没删")
    check(hashlib.sha256(open(_prod, "rb").read()).hexdigest() == _prod_sha,
          "还原动作改到了生产名单")
    M._PERM_DEAD_LOG_FILE = _orig_file

    # ---------- 4. 接线：main() 的入口与 finally 必须真的调这两个 helper ----------
    # 只测 helper 不测接线 = 屏蔽写好了没人调、照样吃键（本仓库反复踩的"机制加了没接线"）。
    _src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                             "src", "selfcheck.py"), encoding="utf-8").read()
    _tree = ast.parse(_src)
    _main_fn = next(n for n in ast.walk(_tree)
                    if isinstance(n, ast.FunctionDef) and n.name == "main")
    _calls = [n.func.id for n in ast.walk(_main_fn)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
    check("_daily_once_shield" in _calls, "main() 没调 _daily_once_shield（屏蔽没接线）")
    check("_daily_once_unshield" in _calls, "main() 没调 _daily_once_unshield（不还原/不删临时文件）")
    # ---------- 4b. 三态判据逐态驱动（"指向生产"恰恰是要报的那一态） ----------
    _prod = SC._prod_perm_dead_path()
    _tmp2 = "/tmp/_sc_daily_once_test.json"
    check(SC._pdw_verdict(_tmp2, _tmp2, _prod) is None,
          "屏蔽在位（指向临时名单）被误报")
    _v_prod = SC._pdw_verdict(_prod, _tmp2, _prod)
    check(_v_prod and "未生效" in _v_prod,
          f"屏蔽没生效（仍指生产）没被报出来: {_v_prod!r}")
    _v_other = SC._pdw_verdict("/tmp/some_probe.json", _tmp2, _prod)
    check(_v_other and "没还原" in _v_other,
          f"探针漏还原（指向别的路径）没被报出来: {_v_other!r}")
    check(SC._pdw_verdict(_prod, None, _prod) and "未生效" in SC._pdw_verdict(_prod, None, _prod),
          "屏蔽函数返回 None 时也算「在位」了")
    # 接线：_main() 必须真的调这个判据（判据抽出来了没人调 = 没测）
    _main_fn = next(n for n in ast.walk(_tree)
                    if isinstance(n, ast.FunctionDef) and n.name == "_main")
    _m_calls = [n.func.id for n in ast.walk(_main_fn)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
    check("_pdw_verdict" in _m_calls, "_main() 没调 _pdw_verdict（三态判据没接线）")

    # ---------- 4c. 桩泄漏检查要**条件**豁免它（否则每天误报） ----------
    # [实测] 不看这一步的话 `[桩泄漏]` 会打「有 1 个符号被桩掉后未还原：
    # ['marketlib._PERM_DEAD_LOG_FILE']」—— 而它是入口全局重定向、由 finally
    # 还原的设计行为。豁免必须带条件（只在"仍指向本轮临时名单"时），
    # 否则 12 处探针真漏还原也查不出来。
    _cond = any(isinstance(_if, ast.If)
                and "PDW_SHIELD_PATH" in ast.unparse(_if.test)
                and "_leak" in ast.unparse(_if)
                for _if in ast.walk(_main_fn))
    check(_cond, "_leak 没有按 PDW_SHIELD_PATH 做条件豁免 —— 自检会每天误报桩泄漏")

    # ---------- 5. 生产路径还原助手不依赖探针常量 ----------
    check(SC._prod_perm_dead_path().endswith("perm_dead_warn.json"),
          f"还原路径不对: {SC._prod_perm_dead_path()}")
    check(SC._prod_perm_dead_path() == SC.p_cache("perm_dead_warn.json"),
          "还原路径与 p_cache 口径不一致")
finally:
    shutil.rmtree(_TMP, ignore_errors=True)

print(f"ALL PASS ({_ok} 个断言)")
