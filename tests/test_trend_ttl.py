"""次要分时（90.BK1137）的 TTL 复用：付费兜底从每轮一次降到至多 15 分钟一次。

`[实测]` 2026-12-29：分时补取每轮无条件跑，主机被 DPI 判死时每 5 分钟烧一次
firecrawl/keenable、耗时 18~23s；归因榜显示 push2delay 是付费大头之一。
本判据钉四件事：
  1. 同日、缓存新鲜 → **复用**，绝不发起 `_trend`（一次付费都不该有）；
  2. 过期 / 跨日 / 文件坏 → 重取，且取到结果必须落盘（否则永远复用不上）；
  3. 取不到（None / 空 dict）**不落盘** —— 否则会把失败结果当成好数据反复复用；
  4. 复用路径必须留痕时点（读推送的人得知道「存储芯片日内」是几分钟前的值）。
"""
import os, sys, json, time, tempfile, atexit, shutil

if "MW_DIR" not in os.environ:
    _td = tempfile.mkdtemp(prefix="mw_t_")
    os.environ["MW_DIR"] = _td
    atexit.register(shutil.rmtree, _td, ignore_errors=True)
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "src"))
import marketlib as M
import analyze as A
from datetime import datetime

_ok = 0


def check(cond, msg):
    global _ok
    assert cond, "❌ " + msg
    _ok += 1


_NOW = datetime(2026, 12, 29, 10, 0, 0)
_DAY = "2026-12-29"
_F = A._TREND_CACHE_FILE
_SG = {"open": 100.0, "high": 110.0, "low": 95.0, "last": 105.0}
_calls = []


def _stub_trend(n=1):
    def _f(sid):
        _calls.append(sid)
        return dict(_SG)
    A._trend = _f
    return _f


def _logs():
    # 复用留痕必须能从日志读到（M.log 落 watch.log；测试里直接数日志文件不行，
    # 所以拦截 M.log —— analyze 调的是模块级 `M.log`，替换即可）
    return _LOGS


_orig_log = M.log
_LOGS = []


def _cap_log(msg, ch="FEED"):
    _LOGS.append(msg)


try:
    M.log = _cap_log

    # ---------- 1. 无缓存 → 取数并落盘 ----------
    A._trend = _stub_trend()
    if os.path.exists(_F):
        os.remove(_F)
    _sg = A._trend_cached("90.BK1137", _NOW)
    check(_calls == ["90.BK1137"], f"没走取数: {_calls}")
    check(_sg == _SG, f"返回值不对: {_sg}")
    _d = json.load(open(_F, encoding="utf-8"))
    check(_d.get("date") == _DAY and _d.get("sg") == _SG and "ts" in _d and "t" in _d,
          f"落盘内容缺字段（复用时点从哪来？）: {_d}")

    # ---------- 2. 新鲜缓存 → 复用，零取数 ----------
    _calls.clear(); _LOGS.clear()
    _sg = A._trend_cached("90.BK1137", _NOW)
    check(_calls == [], f"缓存新鲜还去取数（TTL 没生效）: {_calls}")
    check(_sg == _SG, f"复用返回值不对: {_sg}")
    check(any("分时复用" in x and "省一次付费兜底" in x for x in _LOGS),
          f"复用没留痕（读推送的人不知道这是几分钟前的值）: {_LOGS}")

    # ---------- 3. 过期 → 重取 ----------
    time.sleep(1.1)
    _d = json.load(open(_F, encoding="utf-8"))
    _d["ts"] = time.time() - (A._TREND_TTL + 5)
    json.dump(_d, open(_F, "w", encoding="utf-8"))
    _calls.clear()
    A._trend_cached("90.BK1137", _NOW)
    check(_calls == ["90.BK1137"], f"过期了还不重取: {_calls}")

    # ---------- 4. 跨日 → 重取（昨天的分时绝不能复用进今天） ----------
    _d = json.load(open(_F, encoding="utf-8"))
    _d["date"] = "2026-12-28"
    json.dump(_d, open(_F, "w", encoding="utf-8"))
    _calls.clear()
    A._trend_cached("90.BK1137", _NOW)
    check(_calls == ["90.BK1137"], "跨日缓存被复用（昨天的分时进了今天的判定）")

    # ---------- 5. 文件坏 → 当没缓存，重取，不抛 ----------
    open(_F, "w", encoding="utf-8").write("{ 坏")
    _calls.clear()
    _sg = A._trend_cached("90.BK1137", _NOW)
    check(_calls == ["90.BK1137"] and _sg == _SG, "缓存文件坏时没走取数或抛异常")

    # ---------- 6. 取不到（None/空 dict）绝不落盘 ----------
    A._trend = lambda sid: None
    if os.path.exists(_F):
        os.remove(_F)
    _r = A._trend_cached("90.BK1137", _NOW)
    check(_r is None and not os.path.exists(_F),
          "取不到也落盘了 —— 失败结果会被当好数据反复复用")
    A._trend = lambda sid: {}
    _r = A._trend_cached("90.BK1137", _NOW)
    check(not os.path.exists(_F), "空 dict 落盘了")

    # ---------- 7. 接线：调用点必须换成 _trend_cached，且原耗时日志保留 ----------
    _src = open(os.path.join(_HERE, "..", "src", "analyze.py"), encoding="utf-8").read()
    check('sg = _trend_cached("90.BK1137", now)' in _src,
          "分时补取调用点没换成 _trend_cached（还是每轮裸取）")
    check('M.log(f"取数耗时：分时补取 {_ds:.1f}s —— 慢轮据此归因", "FEED")' in _src,
          "慢轮归因日志被动了（selfcheck_mutation 的锚点靠它）")
    check("M.p_cache(\"trend_secondary.json\")" in _src,
          "缓存文件没走 p_cache（路径规则要统一）")
finally:
    M.log = _orig_log

print(f"ALL PASS ({_ok} 个断言)")
