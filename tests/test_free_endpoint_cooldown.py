"""免费接口的传输层失败冷却：挂死一次 20s，不冷却就会每轮重复交学费。

[实测] 2026-12-27 生产容器内把 `M._EM_FREE` 指向不可路由地址模拟挂死：
  · 一次成分股请求白等 **20.0s**，一次指数兜底白等 **15.0s**；
  · `hot.MEMBERS_BUDGET = 40s` → **挂两次就把整轮成分股预算吃光**，
    其余板块 `members()` 全返回 None、被踢出候选池（12-01「候选池只剩 1 条、
    推送照写 TOP3」那个病形的另一个入口）；
  · 12-25 一天有 883 个板块走这条免费路。
而这条通道刻意不走 `cj()`（否则免费源一失败就掉进付费兜底），
所以 push2 那套 dead_hosts/熔断/冷却**一概管不到它** —— 必须自带。
"""
import os, sys, ast, json, time, tempfile, atexit, shutil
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

_TMP = tempfile.mkdtemp(prefix="mw_fcool_")
_COOL = os.path.join(_TMP, "em_free_cool.json")
_pdr = os.path.join(_TMP, "perm_dead_warn.json")
_sst = os.path.join(_TMP, "source_stat.json")
_cool0, _pdr0, _sst0, _run0 = (M._FREE_COOL_FILE, M._PERM_DEAD_LOG_FILE,
                              M.SOURCE_STAT_FILE, M.subprocess.run)
M._FREE_COOL_FILE, M._PERM_DEAD_LOG_FILE, M.SOURCE_STAT_FILE = _COOL, _pdr, _sst
M.log = lambda *a, **k: None


class _R:
    def __init__(self, rc=0, out="{}"):
        self.returncode, self.stdout, self.stderr = rc, out, ""


_calls = []
def _set_run(fn):
    def _wrap(argv, **kw):
        _calls.append(argv)
        return fn(argv, kw)
    M.subprocess.run = _wrap


try:
    # ---------- 1. 干净状态：不冷却，正常发请求 ----------
    _set_run(lambda a, k: _R(0, '{"data":{"diff":[{"f12":"600519"}],"total":1}}'))
    check(M._free_cooling() is False, "初始不该在冷却中")
    _j = M._free_http_json("https://data.eastmoney.com/x")
    check(isinstance(_j, dict) and len(_calls) == 1, f"正常路径受影响: {_j} {_calls}")
    check(not os.path.exists(_COOL) or M._free_cool_state()[1] == 0,
          "成功后不该留下失败计数")

    # ---------- 2. 传输层失败 → 武装 300s 冷却 ----------
    _set_run(lambda a, k: _R(28, ""))
    check(M._free_http_json("https://data.eastmoney.com/x") is None, "rc≠0 应返回 None")
    _u, _n = M._free_cool_state()
    check(_n == 1 and _u > time.time() + 290,
          f"首次失败没武装 ~300s 冷却: {(_u, _n)}")

    # ---------- 3. 冷却期间一个字节都不发（这才是要省的 20s） ----------
    _calls.clear()
    check(M._free_http_json("https://data.eastmoney.com/x") is None, "冷却中应空回")
    check(not _calls, f"冷却期间仍发了请求（白等 20s 的老毛病没修掉）: {len(_calls)}")
    _r, _tot = M._em_free_rows("b:BK0800", keys="f12,f14")
    check(_r == [] and _tot is None and not _calls,
          f"冷却中 _em_free_rows 仍尝试取数: {len(_calls)} 次")
    check(M._free_quote_rows(["1.000001"]) == {} and not _calls,
          f"冷却中指数兜底仍尝试取数: {len(_calls)} 次")

    # ---------- 4. 连续失败递增、封顶 900s ----------
    def _expire_and_fail(rc=28):
        _d = json.load(open(_COOL, encoding="utf-8"))
        _d["until"] = time.time() - 1          # 让冷却到期
        json.dump(_d, open(_COOL, "w", encoding="utf-8"))
        _set_run(lambda a, k: _R(rc, ""))
        M._free_http_json("https://data.eastmoney.com/x")
        return M._free_cool_state()

    _u2, _n2 = _expire_and_fail()
    check(_n2 == 2 and _u2 - time.time() > 590,
          f"第 2 次失败应冷却 ~600s（递增）: {(_n2, round(_u2 - time.time()))}")
    _u3, _n3 = _expire_and_fail()
    check(_n3 == 3 and _u3 - time.time() > 890,
          f"第 3 次失败应到封顶 900s: {(_n3, round(_u3 - time.time()))}")
    _u4, _n4 = _expire_and_fail()
    check(_n4 == 4 and 890 < _u4 - time.time() <= 901,
          f"超过封顶后还在线性放大（站点恢复后要等太久）: {(_n4, round(_u4 - time.time()))}")

    # ---------- 5. 成功一次必须清零（否则恢复后被旧连击压着） ----------
    _d = json.load(open(_COOL, encoding="utf-8"))
    _d["until"] = time.time() - 1
    json.dump(_d, open(_COOL, "w", encoding="utf-8"))
    _set_run(lambda a, k: _R(0, '{"data":{"diff":[{"f12":"600519"}],"total":1}}'))
    check(isinstance(M._free_http_json("https://data.eastmoney.com/x"), dict), "恢复失败")
    _u5, _n5 = M._free_cool_state()
    check(_n5 == 0 and _u5 == 0.0, f"成功后计数没清零: {(_n5, _u5)}")
    check(M._free_cooling() is False, "清零后仍在冷却")

    # ---------- 6. 「合法 JSON 但没数据」不算故障（否则一次空查询关掉全天免费路） ----------
    _set_run(lambda a, k: _R(0, '{"rc":102,"data":null}'))
    check(M._free_http_json("https://data.eastmoney.com/x") == {"rc": 102, "data": None},
          "合法 JSON 应原样返回")
    check(M._free_cool_state()[1] == 0, "空数据被当成传输失败并计数了")
    _r6, _t6 = M._em_free_rows("i:a")
    check(_r6 == [] and _t6 is None and M._free_cool_state()[1] == 0,
          f"无数据的结果触发了冷却: {M._free_cool_state()}")

    # ---------- 7. 不是 JSON（HTML 错误页）算传输层失败 ----------
    _set_run(lambda a, k: _R(0, "<html>502 Bad Gateway</html>"))
    M._free_http_json("https://data.eastmoney.com/x")
    check(M._free_cool_state()[1] >= 1, "响应不是 JSON 时没武装冷却")

    # ---------- 8. 名单坏掉/写不进去都不许影响取数 ----------
    _d = open(_COOL, "w", encoding="utf-8"); _d.write("这不是 JSON"); _d.close()
    check(M._free_cooling() is False, "冷却文件损坏时被当成『在冷却』（会把免费路永久关掉）")
    # 值脏（不是数字）也要退化成"不冷却" —— `_load_json` 自己吞异常，
    # 真正会抛到 `except` 的是 `float("坏")` 这种值级脏数据。
    json.dump({"until": "坏", "n": "x"}, open(_COOL, "w", encoding="utf-8"))
    check(M._free_cooling() is False, "冷却文件值是脏数据时被当成『在冷却』")
    _u_bad, _n_bad = M._free_cool_state()
    check(_u_bad == 0.0 and _n_bad == 0, f"脏值的状态读数不对: {(_u_bad, _n_bad)}")
    _set_run(lambda a, k: _R(0, '{"data":{"diff":[{"f12":"600519"}],"total":1}}'))
    check(isinstance(M._free_http_json("https://data.eastmoney.com/x"), dict),
          "冷却文件损坏导致取数失败")
    M._FREE_COOL_FILE = "/proc/nope/em_free_cool.json"
    try:
        _set_run(lambda a, k: _R(7, ""))
        check(M._free_http_json("https://data.eastmoney.com/x") is None,
              "冷却文件写不了时抛异常了（会拖垮取数）")
    finally:
        M._FREE_COOL_FILE = _COOL

    # ---------- 9. 接线：三条免费入口都经过 `_free_http_json` ----------
    _src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                             "src", "marketlib.py"), encoding="utf-8").read()
    _tree = ast.parse(_src)
    _fn = {n.name: n for n in ast.walk(_tree) if isinstance(n, ast.FunctionDef)}
    for _name in ("_em_free_rows", "_free_quote_rows"):
        _c = [n.func.id for n in ast.walk(_fn[_name])
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
        check("_free_http_json" in _c, f"{_name}() 不经过 _free_http_json → 冷却管不到它")
    _c0 = [n.func.id for n in ast.walk(_fn["_free_http_json"])
           if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
    for _need in ("_free_cooling", "_free_cool_trip", "_free_cool_clear"):
        check(_need in _c0, f"_free_http_json 没调 {_need}()（冷却链断了）")
finally:
    M._FREE_COOL_FILE, M._PERM_DEAD_LOG_FILE, M.SOURCE_STAT_FILE = (
        _cool0, _pdr0, _sst0)
    M.subprocess.run = _run0
    shutil.rmtree(_TMP, ignore_errors=True)

print(f"ALL PASS ({_ok} 个断言)")
