"""板块行全缺时用当日快照补齐渲染数据，并强制标注数据时点（2026-12-03）。

## 现场（用户实报）

11:30「上午小结」推送里「关注板块」只有「数据暂缺」，而 11:08 的成功快照
里 12 个板块齐全 —— collect 因板块源整段失败跳过整轮，analyze 自取也只
拿到指数/港股。数据不是没有，是 22 分钟前的。

## 判据

① 只有**全部**关注板块都缺时才补（部分缺失仍走"另有 N 个"披露，不混新旧）
② 快照必须是**当日**且 ≤1h，否则宁可继续写「数据暂缺」
③ 补齐行必须：px→f2、chg→f3、f62 亿→元、带 `_snap_hhmm`、写短码镜像键
④ 补出来的 q 只在渲染层使用：**原 q 不被就地修改**
⑤ 段落必须自报数据时点（「数据截至 HH:MM 快照」），且重复调用不叠加
"""
import datetime
import json
import os
import sys
import tempfile

os.environ["MW_DIR"] = tempfile.mkdtemp(prefix="mw_t_snapbf_")
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(os.environ["MW_DIR"], _d), exist_ok=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "src"))

import analyze as A
import marketlib as M

_ok = 0


def check(cond, msg):
    global _ok
    if cond:
        _ok += 1
    else:
        print(f"  ❌ {msg}")
        sys.exit(1)


# 固定两个关注板块，避免读真实 sectors.json
_CFG = [("push", {"code": "90.BK1036", "name": "半导体"}),
        ("push", {"code": "90.BK1128", "name": "CPO概念"})]
_saved_cfg = A._cfg_items
A._cfg_items = lambda *segs: [x for x in _CFG if x[0] in segs]

_NOW = datetime.datetime(2026, 12, 3, 11, 30)


def _pending(date, hhmm, rows):
    with open(M.PENDING, "w", encoding="utf-8") as f:
        json.dump({"date": date, "time": f"{date} {hhmm}", "sec": rows,
                   "idx": {}, "hist": []}, f)


_ROWS = {
    "90.BK1036": {"name": "半导体", "px": 2265.2, "chg": -0.44,
                  "f62": 32.16, "f184": -3.3, "f6": 3454e8},
    "90.BK1128": {"name": "CPO概念", "px": 1800.1, "chg": 0.24,
                  "f62": 21.57, "f184": -2.1, "f6": 2000e8},
}
_Q_LIVE = {"1.000001": {"f2": 3661.6, "f3": -0.17}}


try:
    # ① 当日 22 分钟前的快照：补齐 2 个板块，且原 q 不被改
    _pending("2026-12-03", "11:08", _ROWS)
    _q0 = dict(_Q_LIVE)
    _q1 = A._fill_sectors_from_today_snapshot(_q0, now=_NOW)
    check("90.BK1036" in _q1 and "BK1036" in _q1,
          "补齐后缺完整 secid 或短码镜像键（row() 用短码取值，会渲染不出来）")
    _r = _q1["90.BK1036"]
    check(_r.get("f2") == 2265.2 and _r.get("f3") == -0.44,
          f"px/chg 没映射成 f2/f3：{_r}")
    check(isinstance(_r.get("f62"), (int, float)) and
          abs(_r["f62"] - 32.16 * 1e8) < 1,
          f"f62 没从亿元换算成元：{_r.get('f62')}")
    check(_r.get("_snap_hhmm") == "11:08", "缺 _snap_hhmm 标记")
    check("90.BK1036" not in _q0, "原 q 被就地修改了（应返回新 dict）")

    # ② 昨天的快照 / 超过 1 小时：不补
    _pending("2026-12-02", "14:45", _ROWS)
    check(A._fill_sectors_from_today_snapshot(_Q_LIVE, now=_NOW) is _Q_LIVE,
          "隔日快照被拿来补板块了（会把昨天的资金流当今天）")
    _pending("2026-12-03", "09:00", _ROWS)
    check(A._fill_sectors_from_today_snapshot(_Q_LIVE, now=_NOW) is _Q_LIVE,
          "超过 1 小时的快照被拿来补板块了")

    # ②b 年龄按**交易时间**计，午休不算陈旧（2026-12-03 下午修）：
    #     11:08 → 13:30 墙钟 142 分钟，交易时间只有 52 分钟（22 + 30），
    #     必须仍可补 —— 否则 13:30 槽位在东财故障时会再次写「数据暂缺」。
    _pending("2026-12-03", "11:08", _ROWS)
    _now1330 = datetime.datetime(2026, 12, 3, 13, 30)
    _q2 = A._fill_sectors_from_today_snapshot(_Q_LIVE, now=_now1330)
    check("90.BK1036" in _q2,
          "午休被算进快照年龄：11:08 的快照到 13:30（52 交易分钟）被拒绝补齐")
    # 下午放太久（11:08 → 14:30 = 112 交易分钟）仍要拒绝
    _now1430 = datetime.datetime(2026, 12, 3, 14, 30)
    check(A._fill_sectors_from_today_snapshot(_Q_LIVE, now=_now1430) is _Q_LIVE,
          "11:08 快照到 14:30 已 112 交易分钟，仍被拿来补")
    # 计龄函数本身：11:08→13:30 = 52 分钟；10:00→13:05 = 95 分钟（90 + 5）
    _sa = A._session_age_s(datetime.datetime(2026, 12, 3, 11, 8),
                           datetime.datetime(2026, 12, 3, 13, 30))
    check(abs(_sa - 52 * 60) < 61, f"11:08→13:30 交易秒数应为 3120，得 {_sa}")
    _sb = A._session_age_s(datetime.datetime(2026, 12, 3, 10, 0),
                           datetime.datetime(2026, 12, 3, 13, 5))
    check(abs(_sb - 95 * 60) < 61, f"10:00→13:05 交易秒数应为 5700，得 {_sb}")

    # ③ 已有任一板块行：不补（部分缺失交给"另有 N 个"披露，不混新旧）
    _pending("2026-12-03", "11:08", _ROWS)
    _q_live_sec = {"1.000001": {"f2": 3661.6, "f3": -0.17},
                   "90.BK1036": {"f2": 2266.0, "f3": -0.40}}
    check(A._fill_sectors_from_today_snapshot(_q_live_sec, now=_NOW) is _q_live_sec,
          "部分缺失时也补了旧行 —— 同一段里混新旧数据")

    # ④ 快照行缺 px：不可用，不补
    _pending("2026-12-03", "11:08",
             {"90.BK1036": {"name": "半导体", "chg": -0.44}})
    check(A._fill_sectors_from_today_snapshot(_Q_LIVE, now=_NOW) is _Q_LIVE,
          "缺 px 的残缺行被拿来渲染了")

    # ⑤ 段内时点标注：补齐后 _ensure_sector_gap 必须插入且只插一次
    _pending("2026-12-03", "11:08", _ROWS)
    _qf = A._fill_sectors_from_today_snapshot(_Q_LIVE, now=_NOW)
    _txt = ("**关注板块**\n半导体 -0.44%（-32.2 亿）\nCPO概念 +0.24%（-21.6 亿）\n\n"
            "**建议**\n> 风险 测试。")
    _t1 = A._ensure_sector_gap(_txt, _qf)
    check("数据截至 11:08 快照" in _t1,
          "快照补齐后段落没有标注数据时点 —— 读者会把旧资金流当成当前")
    _t2 = A._ensure_sector_gap(_t1, _qf)
    check(_t2.count("数据截至 11:08 快照") == 1,
          f"时点标注被重复插入（{_t2.count('数据截至 11:08 快照')} 次）")

    # ⑥ 实时数据（无标记）：逐字不变
    _q_live_all = {"90.BK1036": {"f2": 2266.0, "f3": -0.40},
                   "90.BK1128": {"f2": 1801.0, "f3": 0.30}}
    check(A._ensure_sector_gap(_txt, _q_live_all) == _txt,
          "实时数据被凭空加了标注")
finally:
    A._cfg_items = _saved_cfg

# ⑥ 接线（AST）：补齐/时点标注必须真的在渲染链路上被调用。
# 纯函数用例全绿、但调用处被删掉/注释掉时，用户看到的仍是「数据暂缺」——
# 2026-12-03 审查的 M17/M18 就是这个形态。
import ast as _ast
_asrc = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "..", "src", "analyze.py"), encoding="utf-8").read()
_at = _ast.parse(_asrc)


def _fn_calls(_name):
    _fn = next((_n for _n in _at.body if isinstance(_n, _ast.FunctionDef)
                and _n.name == _name), None)
    return _fn, ([] if _fn is None else [
        _n.lineno for _n in _ast.walk(_fn)
        if isinstance(_n, _ast.Call)
        and (isinstance(_n.func, _ast.Name)
             and _n.func.id in ("_fill_sectors_from_today_snapshot",
                                "_ensure_sector_gap", "produce_text")
             or isinstance(_n.func, _ast.Attribute)
             and _n.func.attr in ("_fill_sectors_from_today_snapshot",
                                  "_ensure_sector_gap", "produce_text"))])


_run_fn, _run_calls = _fn_calls("_run_after_inflight")
check(_run_fn is not None, "analyze.py 里找不到 _run_after_inflight")
_run_src = _ast.unparse(_run_fn) if _run_fn is not None else ""
check("_fill_sectors_from_today_snapshot" in _run_src,
      "渲染前没有调用 `_fill_sectors_from_today_snapshot` —— "
      "补齐逻辑成了死代码，缺板块时仍写「数据暂缺」")
_pt_fn, _pt_calls = _fn_calls("produce_text")
check(_pt_fn is not None, "analyze.py 里找不到 produce_text")
_pt_src = _ast.unparse(_pt_fn) if _pt_fn is not None else ""
check("_ensure_sector_gap" in _pt_src,
      "produce_text 没有调用 `_ensure_sector_gap` —— "
      "用旧快照补出来的板块行不会标数据时点")

print(f"ALL PASS ({_ok} 断言)")
