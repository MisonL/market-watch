"""`tools/warm_members.py` 的翻页/去重判据（2026-12-03）。

云端对 clist 的 pz 有上限（实测 pz=500 只回 100 行），不翻页会少拿
80% 的板块；翻页终止条件写错则会无限请求。这里用假 fetch 锁住：
页码递增、按 total 收工、空页停止、结果去重排序。
"""
import importlib.util
import os

# 2026-12-17：免费板块接口会真打 data.eastmoney.com —— 本文件测的是
# **分页/缺口逻辑**，必须让它走原来的(桩)路径，别引入网络依赖。
os.environ.setdefault("MW_FREE_SECTORS", "0")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "mw_warm_members", os.path.join(_ROOT, "tools", "warm_members.py"))
WM = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(WM)

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


def _page_fetch(total, per=100):
    calls = []

    def _f(url):
        calls.append(url)
        pn = int(url.split("pn=")[1].split("&")[0])
        start = (pn - 1) * per
        n = max(0, min(per, total - start))
        rows = [{"f12": f"BK{i:04d}"} for i in range(start, start + n)]
        return {"data": {"total": total, "diff": rows}}

    return _f, calls


# ⓪ with_meta：取全时 complete=True（供调用方区分“取全/未确认”）
_f, _ = _page_fetch(150)
_codes, _complete = WM._paged_codes(_f, "m:90+t:2", with_meta=True)
check(_codes == WM._paged_codes(_f, "m:90+t:2") and _complete is True,
      "with_meta 的 codes/complete 不一致")

# ⓪b total 缺失：必须翻到短页为止，不能第一页就收工
def _no_total(pages):
    calls = []

    def _f(url):
        calls.append(url)
        pn = int(url.split("pn=")[1].split("&")[0])
        rows = pages[pn - 1] if pn <= len(pages) else []
        return {"data": {"diff": rows}}

    return _f, calls


_rows = ([{"f12": f"BK{i:04d}"} for i in range(0, 100)]
         + [{"f12": f"BK{i:04d}"} for i in range(100, 150)])
_f, _calls = _no_total([_rows[:100], _rows[100:]])
_codes, _complete = WM._paged_codes(_f, "m:90+t:2", with_meta=True)
check(len(_codes) == 150 and _complete is True and len(_calls) == 2,
      f"total 缺失时未翻到短页：codes={len(_codes)} complete={_complete} "
      f"calls={len(_calls)}")

# ① 150 个板块（100 + 50）：翻两页、去重、按 total 收工
_f, _calls = _page_fetch(150)
_codes = WM._paged_codes(_f, "m:90+t:2")
check(len(_codes) == 150, f"应取到 150 个代码，实得 {len(_codes)}")
check(len(_calls) == 2, f"应翻 2 页，实际 {len(_calls)} 次请求")

# ② 恰好 100：一页收工，不空翻第二页
_f, _calls = _page_fetch(100)
check(len(WM._paged_codes(_f, "m:90+t:2")) == 100 and len(_calls) == 1,
      f"100 个应一页收工，实际 {len(_calls)} 次")

# ③ 空页立即停止（total 声明很大但源只回空）
_f, _calls = _page_fetch(0)
check(WM._paged_codes(_f, "m:90+t:2") == [] and len(_calls) == 1,
      "空页未立即停止")

# ④ 重复代码去重（父子板块共用代码/翻页重叠）
def _dup(url):
    return {"data": {"total": 2, "diff": [{"f12": "BK1"}, {"f12": "BK1"},
                                          {"f12": "BK2"}]}}

check(WM._paged_codes(_dup, "m:90+t:2") == ["BK1", "BK2"],
      "重复代码未去重")

# ⑤ 形状坏的行被跳过，不炸
def _bad(url):
    return {"data": {"total": 3, "diff": ["x", None, 3, {"f12": "BK9"},
                                          {"no": "f12"}]}}

check(WM._paged_codes(_bad, "m:90+t:2") == ["BK9"], "坏行未跳过")

# ⑥ 日志轮转：超限 copy+原地截断，未超限不动
import tempfile as _tf
_td = _tf.mkdtemp(prefix="mw_rot_")
_p = os.path.join(_td, "x.out")
with open(_p, "wb") as f:
    f.write(b"A" * 200)
WM._rotate(_p, limit=100)
check(os.path.getsize(_p) == 0, "超限日志未被原地截断（launchd fd 会继续写旧 inode）")
check(os.path.exists(_p + ".1") and os.path.getsize(_p + ".1") == 200,
      "超限日志没有先 copy 到 .1（顺序错了会在两步之间丢数据）")
check((os.stat(_p + ".1").st_mode & 0o777) == 0o600, ".1 的权限不是 600")

_p2 = os.path.join(_td, "y.out")
with open(_p2, "wb") as f:
    f.write(b"B" * 50)
WM._rotate(_p2, limit=100)
check(os.path.getsize(_p2) == 50 and not os.path.exists(_p2 + ".1"),
      "未超限的日志被轮转了 —— 会白丢历史")

WM._rotate(os.path.join(_td, "nope.out"), limit=100)   # 不抛异常
check(True, "不存在的路径应静默")

# ⑦a `--limit` 截断必须在完整性守卫**之后**（实跑发现：先截断会让
# `--limit 5` 被当成"列表只有 5 个"而中止，调试路径根本走不通）。
# 2026-12-18：截断随 `_warm_all` 抽取移进了共用函数，所以判据变成跨函数：
# `_run` 里的 <900 完整性守卫必须早于 `_warm_all` 的调用（免费路径另有
# 自己的 >=900 判定），而截断本身只在 `_warm_all` 里做。
import ast as _ast2
import inspect as _inspect2
_t2 = _ast2.parse(_inspect2.getsource(WM._run))
_guard_l = [_n.lineno for _n in _ast2.walk(_t2)
            if isinstance(_n, _ast2.Compare)
            and any(isinstance(_c, _ast2.Constant) and _c.value == 900
                    for _c in [_n.left] + list(_n.comparators))]
_call_l = [_n.lineno for _n in _ast2.walk(_t2)
           if isinstance(_n, _ast2.Call)
           and isinstance(_n.func, _ast2.Name) and _n.func.id == "_warm_all"]
_tw = _ast2.parse(_inspect2.getsource(WM._warm_all))
_lim_l = [_n.lineno for _n in _ast2.walk(_tw)
          if isinstance(_n, _ast2.Assign)
          and isinstance(_n.value, _ast2.Subscript)
          and isinstance(_n.value.value, _ast2.Name)
          and _n.value.value.id == "codes"]
check(_guard_l and _call_l and _lim_l,
      f"⑦a 结构变了：守卫={_guard_l} _warm_all 调用={_call_l} 截断={_lim_l}")
# ⚠️ 2026-12-19（复审 P3-8）：原先写成 `min(_guard_l) < max(_call_l)`，
# 而 `_run` 里现在有两处 900 守卫（免费路径 `>=900` / 代理路径 `<900`）和
# 两处 `_warm_all` 调用 —— 这个不等式几乎恒成立，把代理路径的调用挪到
# 它自己的守卫**之前**（正是本项要防的回归）也不会变红。改成成对检查：
# **每一个** `_warm_all` 调用之前都必须已经过一道 900 守卫。
_orphan = [c for c in _call_l if not any(g < c for g in _guard_l)]
check(not _orphan,
      f"⑦a 有 `_warm_all` 调用排在任何完整性守卫之前（调试参数会被误判"
      f"中止 / 半途列表被当成功）：调用行={_orphan} 守卫行={_guard_l}")

# ⑦a2 非交易日跳过判据：只有“非交易日 + 缓存仍新鲜”才跳过
_NOWT = 1_800_000_000.0
check(WM._nontrading_skip(True, _NOWT - 3600, now=_NOWT,
                          trading_days_since=0) is False,
      "交易日不应跳过")
check(WM._nontrading_skip(False, _NOWT - 3600, now=_NOWT,
                          trading_days_since=0) is True,
      "非交易日 + 1h 前缓存且无漏跑交易日应跳过")
check(WM._nontrading_skip(False, _NOWT - 6 * 86400, now=_NOWT,
                          trading_days_since=0) is False,
      "非交易日但缓存 6 天应继续预热（接近 TTL）")
check(WM._nontrading_skip(False, _NOWT - 3600, now=_NOWT,
                          trading_days_since=2) is False,
      "非交易日但期间漏跑过交易日 —— 周末应补跑")
check(WM._nontrading_skip(False, _NOWT - 3600, now=_NOWT,
                          trading_days_since=None) is False,
      "交易日计数不可用时不应跳过")
check(WM._nontrading_skip(False, None, now=_NOWT,
                          trading_days_since=0) is False,
      "缓存缺失时不应跳过")

# ⑦b 每次完整运行落状态；`--limit` 调试运行不覆盖生产状态
import json as _json
_td_st = _tf.mkdtemp(prefix="mw_wst_")
_sp = os.path.join(_td_st, "status.json")
_orig_run = WM._run
_orig_lim = WM._LAST_LIMIT
_orig_env = os.environ.get("MW_WARM_STATUS_FILE")
os.environ["MW_WARM_STATUS_FILE"] = _sp
try:
    def _fake_ok(argv=None):
        WM._LAST_LIMIT = 0
        return 0
    WM._run = _fake_ok
    check(WM.main([]) == 0, "包装器未透传 rc")
    _st = _json.load(open(_sp, encoding="utf-8"))
    check(_st.get("rc") == 0 and isinstance(_st.get("ts"), float),
          f"完整运行没写成功状态：{_st}")
    check((os.stat(_sp).st_mode & 0o777) == 0o600, "状态文件权限不是 600")

    os.remove(_sp)
    def _fake_lim(argv=None):
        WM._LAST_LIMIT = 5
        return 0
    WM._run = _fake_lim
    WM.main([])
    check(not os.path.exists(_sp),
          "`--limit` 调试运行覆盖了生产状态 —— 会用 rc=0 掩盖当天失败")

    def _fake_raise(argv=None):
        WM._LAST_LIMIT = 0
        raise RuntimeError("boom")
    WM._run = _fake_raise
    try:
        WM.main([])
        check(False, "异常应向上抛")
    except RuntimeError:
        pass
    _st = _json.load(open(_sp, encoding="utf-8"))
    check(_st.get("rc") == 99 and "boom" in str(_st.get("reason")),
          f"异常运行没有落 rc=99：{_st}")

    # 调试运行（--limit）崩了不得改写生产状态（审查复查补）
    os.remove(_sp)
    def _fake_raise_lim(argv=None):
        WM._LAST_LIMIT = 5
        raise RuntimeError("boom")
    WM._run = _fake_raise_lim
    try:
        WM.main([])
        check(False, "异常应向上抛")
    except RuntimeError:
        pass
    check(not os.path.exists(_sp),
          "`--limit` 运行异常覆盖了生产状态 —— 调试崩溃会误报 warm 失败")
finally:
    WM._run = _orig_run
    WM._LAST_LIMIT = _orig_lim
    if _orig_env is None:
        os.environ.pop("MW_WARM_STATUS_FILE", None)
    else:
        os.environ["MW_WARM_STATUS_FILE"] = _orig_env

# ⑦ 维护日志清单：名字与调用两侧都锁住
check(WM._MAINT_LOGS == ("marketwarm.out", "marketwarm.err",
                         "marketproxy.out", "marketproxy.err"),
      f"维护日志清单被改了：{WM._MAINT_LOGS!r}")
import ast as _ast
import inspect as _inspect
_tm = _ast.parse(_inspect.getsource(WM._run))
_used = {_n.id for _n in _ast.walk(_tm) if isinstance(_n, _ast.Name)}
check("_MAINT_LOGS" in _used,
      "main 没使用 `_MAINT_LOGS` —— 轮转清单又变回散落字面量，"
      "删掉一行没人发现")

print(f"ALL PASS ({_ok} 断言)")

# ⑨ 代理解析语义（2026-12-08 Codex 评审 P2）：与 marketlib 同口径 ——
# MW_PROXY 出现即优先（空串 = 显式清空并覆盖 config.json），未设置才读
# config。原实现 `env or cfg` 会让空串回落 config，与 collect/analyze
# 的语义分叉。
check(WM._pick_proxy(None, {"proxy": "http://p:1"}) == "http://p:1",
      "未设置 MW_PROXY 时应读 config.json 的 proxy")
check(WM._pick_proxy("", {"proxy": "http://p:1"}) == "",
      "MW_PROXY 为空串 = 显式清空，不得回落 config（与 collect/analyze 同口径）")
check(WM._pick_proxy("  http://q:2  ", {"proxy": "x"}) == "http://q:2",
      "MW_PROXY 有值时优先并 strip")
check(WM._pick_proxy(None, None) == "" and WM._pick_proxy(None, {}) == ""
      and WM._pick_proxy(123, {}) == "",
      "缺 config / 脏值一律空串（不伪造代理）")

print(f"ALL PASS (预热工具 {_ok} 个断言)")
