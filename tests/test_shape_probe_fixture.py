"""[采集取数形状] 反向对照的夹具：极端连休 + 动态 σ 漂移 + 只取数板块都必须成立。

[实测] 2026-12-26（周六）10:41 生产自检 `RESULT rc=1`，红在
「正常 q 产出 0 事件（守卫把功能挡掉了）」—— 而守卫什么都没坏：
  ① 基准时刻只按 **A股** 交易日回溯，钉到 12-25（周五），可 12-25 A 股开市、
     **港股圣诞休市**，夹具里的恒生科技事件被 `hk_session_open` 正确挡掉；
  ② 夹具写死上证 f3=-2.5，而 `IDX3S` 是**动态 EWMA σ**
     （`[实测]` 12-24 当日：上证 2.7 / 创业板 6.42 / 科创50 7.83），
     12-26 阈值抬到 2.7 → -2.5 不再触发。
两条叠起来 = 判据没变、夹具变红。本文件把"任何一天跑都得拿到事件"钉成断言，
而不是等下一个周六生产自检自己变红。
"""
import os, sys, datetime, tempfile, atexit, shutil
if "MW_DIR" not in os.environ:
    _td = tempfile.mkdtemp(prefix="mw_t_")
    os.environ["MW_DIR"] = _td
    atexit.register(shutil.rmtree, _td, ignore_errors=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
import marketlib as M
import collect as C
import selfcheck as S

_ok = 0
def check(cond, msg):
    global _ok
    assert cond, "❌ " + msg
    _ok += 1

_WATCH = [("watch", {"code": "90.BK1036", "name": "光模块"}),
          ("watch", {"code": "90.BK0465", "name": "化学制药", "no_trigger": True})]


def _events(today, watch_items=_WATCH):
    """夹具与 evaluate 必须用**同一份** watch 条目。
    不传 watch_items 时 evaluate 会去读真实 config()（沙箱 MW_DIR 里没有
    sectors.json → 空表 → fund 支恒 0），那测的就不是夹具了。"""
    now = S._shape_probe_now(today)
    return now, [e["k"] for e in C.evaluate(S._shape_probe_q(watch_items), None,
                                            now, watch_items=watch_items)]


# ---------- 1. σ 抬到 99 + 港股休市（复刻 12-26 的环境），仍必须出事件 ----------
_原阈值 = M.idx_thresholds
_原hk = M.is_hk_trading_day
try:
    M.idx_thresholds = lambda: {"1.000001": ("上证指数", 99.0)}
    M.is_hk_trading_day = lambda d, warn=True: False
    _now1, _ev1 = _events(datetime.datetime(2026, 12, 26, 10, 41))
    check(any(k.startswith("fund_") for k in _ev1),
          f"港股休市 + σ 爆表时没有任何事件可产出（夹具不可靠）: {_ev1}")
    check("hstech_up" not in _ev1,
          f"港股休市日不该产出恒生科技事件（那是功能正确的开市闸门）: {_ev1}")
    check(M.is_trading_day(_now1.date(), warn=False),
          f"基准日 {_now1} 不是 A 股交易日")
finally:
    M.idx_thresholds = _原阈值
    M.is_hk_trading_day = _原hk

# ---------- 1b. 真实日历下基准日必须两市同开（港股单边休市日要跳过） ----------
_now1b, _ev1b = _events(datetime.datetime(2026, 12, 26, 10, 41))
check(M.is_hk_trading_day(_now1b.date(), warn=False),
      f"基准日 {_now1b} 港股休市 —— 只按 A 股回溯会把恒生科技支正确挡掉，"
      f"夹具就失去了那条独立事件（12-26 假红的成因之一）")
check("hstech_up" in _ev1b, f"基准日港股开市却没拿到恒生科技事件: {_ev1b}")

# ---------- 2. 夹具的上证 f3 必须远超动态阈值 ----------
_q = S._shape_probe_q(_WATCH)
_thrs = [float(t[1]) for t in (M.idx_thresholds() or {}).values()]
check(_thrs, "IDX3S 返回空，本项判据无法成立（环境缺 daily.json？）")
check(abs(_q["1.000001"]["f3"]) > max(_thrs) * 2,
      f"夹具 f3={_q['1.000001']['f3']} 相对动态阈值 {max(_thrs)} 余量不足"
      f"（σ 一抬就静默不触发 = 12-26 假红的另一半）")

# ---------- 3. no_trigger 的只取数板块不能被当夹具 ----------
_qnt = S._shape_probe_q([("watch", {"code": "90.BK0465", "name": "化学制药",
                                    "no_trigger": True})])
check(not any(str(k).startswith("90.BK0465") for k in _qnt),
      f"夹具用了 no_trigger 板块（evaluate 必然跳过 → 假红）: {sorted(_qnt)}")
check("124.HSTECH" in _qnt and "1.000001" in _qnt,
      f"没有可触发 watch 项时应退回指数支: {sorted(_qnt)}")
_now3, _ev3 = _events(datetime.datetime(2026, 12, 24, 10, 0),
                      [("watch", {"code": "90.BK0465", "no_trigger": True})])
check(bool(_ev3), f"只有 no_trigger 板块时基准 {_now3} 拿不到事件: {_ev3}")

# ---------- 4. watch 为空也不许崩、且仍有事件 ----------
_now4, _ev4 = _events(datetime.datetime(2026, 12, 26, 10, 0), [])
check(bool(_ev4), f"watch 列表为空时拿不到事件: {_ev4}")
check(sorted(_ev4) == sorted(set(_ev4)) and _ev4, f"事件键异常: {_ev4}")

# ---------- 5. 极端连休：两市同开的日子在 40 天开外，也必须找到并用得上 ----------
_原A = M.is_trading_day
_anchor = datetime.date(2026, 11, 12)          # 距 12-26 44 天
try:
    M.is_trading_day = lambda d, warn=True: d == _anchor
    _now5 = S._shape_probe_now(datetime.datetime(2026, 12, 26, 10, 0))
    check(_now5.date() == _anchor,
          f"回溯窗口太短，44 天外的唯一交易日没被找到（退回今天 10:00 = 假红）: {_now5}")
finally:
    M.is_trading_day = _原A

print(f"ALL PASS ({_ok} 个断言)")
