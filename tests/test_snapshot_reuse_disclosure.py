"""快照复用路径的数据时点披露 + 量能行措辞（2026-12-10）。

## 现场（用户实报）

13:12 的触发提醒里「关注板块」8 行全是约 4 分半前的值，消息里没有任何
数据时点标注。根因：analyze.run() 每轮**优先** `_quotes_from_snapshot()`
复用 collect 刚写的 pending.json（≤360s），但该函数不给行打 `_snap_hhmm`
—— 披露机制（`build_brief` 段头、`_ensure_sector_gap` 后置守卫）只认
`_fill_sectors_from_today_snapshot` 打的标记，对这条**主路径**完全不生效。
同一条消息里 TOP3 来自实时扫描所以准确，两段并排时读者只会怀疑整条。

## 判据

① 复用行必须带 `_snap_hhmm`（数据时点）与 `_snap_reuse`（来源），原有
   `_ts` 透传不得回归
② `_ensure_sector_gap` 对复用行只写「（数据截至 HH:MM 快照）」，**不得**
   写「本轮板块源未取到」—— 复用时板块源是正常工作的，那是全缺补齐路径
   的文案；补齐路径的原文案不得丢
③ 幂等：重复调用不叠加
④ `build_brief` 段头随标记自动带时点
⑤ 量能行措辞：比例来自**成交量**（日K 量列），金额是**成交额**（f6）。
   原句「今日至此刻 X亿（成交量为上日全天的 Y%）」把两个口径并排混排，
   读者会把百分比当成前面那个金额的比例 —— 必须各自标明
⑥ 接线：run() 复用成功时留一行含时点的 [FEED] 日志（判据在、接线断 =
   事后排查只能靠猜哪一轮用了多旧的数）
"""
import ast
import datetime
import json
import os
import sys
import tempfile

os.environ["MW_DIR"] = tempfile.mkdtemp(prefix="mw_t_snapreuse_")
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


# 固定配置，避免读真实 sectors.json
_CFG = [("index", {"code": "1.000001", "name": "上证指数"}),
        ("push", {"code": "90.BK1036", "name": "半导体"}),
        ("push", {"code": "90.BK1128", "name": "CPO概念"})]
_saved_cfg = A._cfg_items
A._cfg_items = lambda *segs: [x for x in _CFG if x[0] in segs]

_TODAY = datetime.date.today()
_NOW = datetime.datetime.combine(_TODAY, datetime.time(13, 12))
_YDAY = (_TODAY - datetime.timedelta(days=1)).isoformat()

_SEC = {
    "90.BK1036": {"name": "半导体", "px": 2265.2, "chg": -0.44,
                  "f62": 32.16, "f184": -3.3, "f6": 3454e8},
    "90.BK1128": {"name": "CPO概念", "px": 1800.1, "chg": 0.24,
                  "f62": 21.57, "f184": -2.1, "f6": 2000e8},
}
_IDX = {"1.000001": {"name": "上证指数", "px": 3840.0, "chg": 0.27,
                     "f6": 3999e8}}


def _pending(hhmm):
    with open(M.PENDING, "w", encoding="utf-8") as f:
        json.dump({"date": _TODAY.isoformat(),
                   "time": f"{_TODAY.isoformat()} {hhmm}",
                   "sec": _SEC, "idx": _IDX, "hist": []}, f)


_TXT = ("**关注板块**\n半导体 -0.44%（-32.2 亿）\nCPO概念 +0.24%（-21.6 亿）\n\n"
        "**建议**\n> 风险 测试。")

try:
    # ① 复用行带时点与来源标记（13:07 的快照，13:12 的判定 —— 5 分钟差）
    _pending("13:07")
    _q = A._quotes_from_snapshot(now=_NOW)
    check(isinstance(_q, dict) and "90.BK1036" in _q,
          "快照夹具没被复用（_quotes_from_snapshot 返回空）—— 后续断言空转")
    _r = _q["90.BK1036"]
    check(_r.get("_snap_hhmm") == "13:07",
          f"复用行缺 _snap_hhmm 时点标记：{sorted(_r)}")
    check(_r.get("_snap_reuse"),
          "复用行缺 _snap_reuse 来源标记 —— 守卫无法区分复用与全缺补齐")
    check(str(_r.get("_ts", "")).endswith("13:07:00"),
          f"原有 _ts 透传回归：{_r.get('_ts')!r}")

    # ② 复用行只写时点，不写「板块源未取到」；补齐行保留原文案
    _t1 = A._ensure_sector_gap(_TXT, _q)
    check("数据截至 13:07 快照" in _t1,
          "复用路径的段落没有标注数据时点 —— 读者会把 5 分钟前的值当当前")
    check("本轮板块源未取到" not in _t1,
          "复用路径被写了「本轮板块源未取到」—— 源是正常工作的，这句是错话")
    # ③ 幂等
    _t1b = A._ensure_sector_gap(_t1, _q)
    check(_t1b.count("数据截至 13:07 快照") == 1,
          f"时点标注被重复插入（{_t1b.count('数据截至 13:07 快照')} 次）")
    _qf = {"90.BK1036": {"f2": 2265.2, "f3": -0.44, "_snap_hhmm": "11:08"},
           "90.BK1128": {"f2": 1800.1, "f3": 0.24, "_snap_hhmm": "11:08"}}
    _t2 = A._ensure_sector_gap(_TXT, _qf)
    check("本轮板块源未取到" in _t2,
          "全缺补齐路径的原文案丢了 —— 两种来源的措辞被混成一句")

    # ④⑤ build_brief：段头带时点 + 量能行两个口径各自标明。
    # 用显式打标的 q（不依赖 ①），这样量能措辞在 ① 修好之前也能单独判红。
    _q3 = {"1.000001": {"f2": 3840.0, "f3": 0.27, "f14": "上证指数",
                        "f6": 3999e8},
           "90.BK1036": {"f2": 2265.2, "f3": -0.44, "f14": "半导体",
                         "f62": -32.16e8, "_snap_hhmm": "13:07",
                         "_snap_reuse": True},
           "90.BK1128": {"f2": 1800.1, "f3": 0.24, "f14": "CPO概念",
                         "f62": -21.57e8, "_snap_hhmm": "13:07",
                         "_snap_reuse": True}}
    _saved_kl = A.M._kline_ohlc
    _saved_lv = A.M.levels
    try:
        # 关键位段会逐标的真取日K（写生产配额窗口），本用例只测版式
        A.M.levels = lambda *a, **k: {"cur": 100.0, "h20": 110.0, "l20": 90.0,
                                      "h60": 120.0, "l60": 80.0,
                                      "d20h": -9.1, "d20l": 11.1}
        # 今日量 2000 / 上一交易日全天量 4000 = 50%
        A.M._kline_ohlc = lambda code: [(_YDAY, 1.0, 1.0, 4000.0, 1.0),
                                        (_TODAY.isoformat(), 1.0, 1.0, 2000.0, 1.0)]
        _b = A.build_brief(_q3, None, [], _NOW, hot=None, slot=None)
    finally:
        A.M._kline_ohlc = _saved_kl
        A.M.levels = _saved_lv
    check("【量能对比】" in _b, "量能段没产出 —— 本项空转（桩或配置不对）")
    check("今日至此刻成交额 3999亿" in _b,
          f"量能行没标明「成交额」口径：{[l for l in _b.split(chr(10)) if '亿' in l][:3]}")
    check("成交量相当于上一交易日全天的 50%" in _b,
          f"量能行没标明比例来自成交量：{[l for l in _b.split(chr(10)) if '亿' in l][:3]}")
    check("（成交量为上日全天的" not in _b,
          "旧措辞仍在 —— 成交额与成交量之比并排混排，读者会认错主语")
    _hdr = next((_l for _l in _b.split("\n") if _l.startswith("【关注板块】")), "")
    check("数据截至 13:07 快照" in _hdr,
          f"关注板块段头没带数据时点：{_hdr!r}")
finally:
    A._cfg_items = _saved_cfg

# ⑥ 接线（AST）：run() 复用成功必须留含时点的 [FEED] 日志。
# 只断言字符串存在于函数体 —— run() 里此前没有任何 `_snap_hhmm` 引用，
# 所以这条不是恒真判据（见 test_sector_snapshot_backfill 的接线段）。
_asrc = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "..", "src", "analyze.py"), encoding="utf-8").read()
_at = ast.parse(_asrc)


def _fn_src(_name):
    _fn = next((_n for _n in _at.body
                if isinstance(_n, ast.FunctionDef) and _n.name == _name), None)
    return "" if _fn is None else ast.unparse(_fn)


check("_snap_hhmm" in _fn_src("run"),
      "run() 复用成功时没有留含时点的 [FEED] 日志 —— 事后排查只能靠猜")

print(f"ALL PASS ({_ok} 断言)")
