"""自检「投递结果」报告日选择（2026-12-03）。

## 现场

定时自检固定 08:4x 跑在开盘前，当日只有 `out_of_window` 轮次。原先
①a/①b/①c 全部按“当日”过滤 runs.jsonl，于是「模板兜底率」在每一次
定时运行里都是「当日尚无真调 AI 的轮次」—— 闸门从未真正评估过任何
一天（12-01/12-02/12-03 连续三次实据）。唯一一次咬人（8/9 轮模板
兜底）是手工下午跑的。

## 判据

① 当日有真调 AI（ai_ms）或兜底（ai_fallback）轮次 -> 选当日
② 否则选最近一个带这两者的更早日期，且文案带日期
③ 周末/节假日/停摆日没有 AI 轮次，自然跳过
④ 完全没有 AI 记录（全新部署）-> (None, None)，不得伪造日期
⑤ 非 dict / 缺 t / t 过短的行一律忽略
"""
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ["MW_DIR"] = tempfile.mkdtemp(prefix="mw_dday_")
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(os.environ["MW_DIR"], _d), exist_ok=True)
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


import selfcheck as SC  # noqa: E402


def _r(t, ai_ms=0, fb=0):
    return {"script": "analyze", "phase": "end", "t": t,
            "status": "ok", **({"ai_ms": ai_ms} if ai_ms else {}),
            **({"ai_fallback": True} if fb else {})}


TODAY = "2026-12-03"

# ① 当日有真调 AI -> 当日
_d, _l = SC._delivery_day_pick(
    [_r("2026-12-03 09:22", ai_ms=38000), _r("2026-12-02 10:00", ai_ms=61000)],
    TODAY)
check((_d, _l) == (TODAY, "当日"), f"当日有 AI 轮次却选了 {_d}/{_l}")

# ② 当日只有 out_of_window（无 ai_ms）-> 最近一个有 AI 的更早日期
_rows = [_r("2026-12-03 00:05"), _r("2026-12-03 08:40"),
         _r("2026-12-02 11:36", ai_ms=48000),
         _r("2026-12-01 10:08", ai_ms=183000)]
_d, _l = SC._delivery_day_pick(_rows, TODAY)
check((_d, _l) == ("2026-12-02", "最近交易日 2026-12-02"),
      f"开盘前应回退到最近交易日，得 {_d}/{_l}")

# ②b 只有 error 行（AI 之前崩溃）的日期也必须被选中
_d, _l = SC._delivery_day_pick(
    [_r("2026-12-03 00:05"),
     {"script": "analyze", "phase": "end", "t": "2026-12-02 09:30",
      "status": "error", "note": "boom"}],
    TODAY)
check((_d, _l) == ("2026-12-02", "最近交易日 2026-12-02"),
      f"只有 error 行的日期未被选中：{_d}/{_l} —— 当天错误会漏报")
_d, _l = SC._delivery_day_pick(
    [{"script": "analyze", "phase": "end", "t": "2026-12-03 10:00",
      "status": "error"}],
    TODAY)
check((_d, _l) == (TODAY, "当日"),
      f"当日只有 error 行时未选当日：{_d}/{_l}")

# ③ 全兜底日（有 ai_fallback、没有 ai_ms）也算“有轮次”
_d, _l = SC._delivery_day_pick(
    [_r("2026-12-03 00:05"), _r("2026-12-02 09:25", fb=1)], TODAY)
check((_d, _l) == ("2026-12-02", "最近交易日 2026-12-02"),
      f"全兜底日未被选中：{_d}/{_l}")

# ④ 周末：周六早上跑，周五有 AI -> 选周五（周六/周日无记录自然跳过）
_d, _l = SC._delivery_day_pick(
    [_r("2026-12-04 14:30", ai_ms=90000),
     _r("2026-12-05 00:05"), _r("2026-12-06 00:05")],
    "2026-12-06")
check((_d, _l) == ("2026-12-04", "最近交易日 2026-12-04"),
      f"周末未回退到周五：{_d}/{_l}")

# ⑤ 没有任何 AI 记录 -> 不得伪造日期
_d, _l = SC._delivery_day_pick(
    [_r("2026-12-03 00:05"), _r("2026-12-02 08:00")], TODAY)
check((_d, _l) == (None, None), f"无 AI 记录却返回了 {_d}/{_l}")

# ⑥ 脏行忽略：非 dict、缺 t、t 过短、未来日期
_d, _l = SC._delivery_day_pick(
    [None, 3, "x", {"t": None}, {"t": "2026"}, _r("2026-12-02 09:00", ai_ms=1)],
    TODAY)
check((_d, _l) == ("2026-12-02", "最近交易日 2026-12-02"),
      f"脏行影响了选择：{_d}/{_l}")
# 当日之后（未来）的记录不得抢走“当日”或更早日期的位置
_d, _l = SC._delivery_day_pick(
    [_r("2026-12-04 09:00", ai_ms=1), _r("2026-12-02 09:00", ai_ms=1)], TODAY)
check((_d, _l) == ("2026-12-02", "最近交易日 2026-12-02"),
      f"未来日期被当成最近交易日：{_d}/{_l}")

# ⑦ 接线：`_delivery_day_pick` 必须真的被投递统计路径调用（AST 级）。
# 纯函数测好了、调用处换回 `(_today_dl, "当日")` 时，原先的用例全绿 ——
# 2026-12-03 审查的 M3 就是这个形态。这里认「赋值给 (_ddl_day, _ddl_label)
# 的那次调用」，注释/文档里出现同名不算。
import ast
_src = open(os.path.join(_ROOT, "src", "selfcheck.py"),
            encoding="utf-8").read()
_t = ast.parse(_src)
_wired = False
for _n in ast.walk(_t):
    if not isinstance(_n, ast.Assign):
        continue
    if not (isinstance(_n.value, ast.Call)
            and isinstance(_n.value.func, ast.Name)
            and _n.value.func.id == "_delivery_day_pick"):
        continue
    for _tg in _n.targets:
        if (isinstance(_tg, ast.Tuple)
                and any(isinstance(_e, ast.Name) and _e.id == "_ddl_day"
                        for _e in _tg.elts)):
            _wired = True
check(_wired, "投递统计没有用 `_delivery_day_pick` 选报告日 —— "
      "闸门会重新变回「每日开盘前无 AI 轮次」的假绿")

print(f"ALL PASS ({_ok} 断言)")
