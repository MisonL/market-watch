#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""取数阶段的**全局**时间上限（2026-11-20，P1）。

## 它治的那个结构性缺陷

`AI_ROUND_BUDGET`(240s) 是**减去取数耗时**再给 AI 的：

    _budget = AI_ROUND_BUDGET − (取数耗时 + 已用 AI 耗时)

而取数阶段原先**没有总数**，只有各数据源自己的预算，三者可叠加：

    hot.fetch_sectors 的 clist   60s
    hot.MEMBERS_BUDGET           40s
    hot.VR_BUDGET                80s
    ─────────────────────────── 180s

取数一旦吃到 172s，AI 只剩 68s —— 而成功轮 AI 耗时的 P90 是 140s、
最长 210s，**结构性必死**。`[实测]` 11-18 14:54（取数 172s / AI 上限
68s / 退模板）、11-19 09:23（108s / 132s / 退模板）都是这个形态。

近 20 天 986 轮 `data_ms`：P50=0.1s P90=13.6s P99=75s 最大 171.8s；
>60s 只占 1.6%。故 120s 作硬上界 —— 截掉长尾，P99 的正常轮不受影响。

## 本文件锁住什么

① `data_cap` 的四种组合（自身／全局／取小／都为 None）
② **默认不生效**：没调 `set_data_deadline` 时 `data_cap(60)` 仍是 60
   （否则等于给所有数据源平白加了 120s 上限，改了原有语义）
③ 钳到了必须**留痕**（每源每轮一次）—— 降级不可见是本仓库反复的缺陷
④ 三处接线真的接上了（clist / members / 量比），不是加了函数没人调
⑤ `analyze.run()` 每轮都会设截止，且用的是本轮起点 `_t0`
"""
import datetime
import os
import re, sys
import time
import tempfile
import atexit
import shutil
import ast

_d = tempfile.mkdtemp(prefix="mw_t_dbud_")
os.environ["MW_DIR"] = _d
atexit.register(shutil.rmtree, _d, ignore_errors=True)
_src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")
sys.path.insert(0, _src)

import marketlib as M

_ok = 0


def check(cond, msg):
    global _ok
    if cond:
        _ok += 1
    else:
        print(f"  ❌ {msg}")
        sys.exit(1)


_logs = []
M.log = lambda m, tag="": _logs.append(m)

# ---------- ② 默认不生效（最重要的一条）----------
M.set_data_deadline(None)
_ok_before = _ok
check(M.data_left() is None, "未设截止时 data_left() 应为 None")
check(M.data_cap(60) == 60,
      f"未设截止时 data_cap(60) 必须是 60（不限制），实得 {M.data_cap(60)}")
check(M.data_cap(None) is None, "未设截止时 data_cap(None) 应为 None")
check(not _logs, f"未设截止时不该记任何日志，实得 {_logs}")

# ---------- ① 四种组合 ----------
M.set_data_deadline(time.time() + 30)
check(abs(M.data_cap(60) - 30) < 2,
      f"全局 30s 更紧时应取 30，实得 {M.data_cap(60)}")
M.set_data_deadline(time.time() + 90)
check(abs(M.data_cap(60) - 60) < 2,
      f"自身 60s 更紧时应取 60，实得 {M.data_cap(60)}")
M.set_data_deadline(time.time() + 45)
check(abs(M.data_cap(None) - 45) < 2,
      f"自身 None 时应用全局 45，实得 {M.data_cap(None)}")
# 已超时：返回**正的最小预算**（2026-12-01 改）。
#
# 原断言是 `data_cap(60) < 0`，理由写着「调用方自己加下限」。但真实调用方
# `clist` 并**没有**加下限 —— 它判 `time.monotonic() - _t0 > budget_s`，
# `0 > -15` 恒真，于是**第一页都不翻，直接返回空列表**。
# 生产实测（2026-12-01 10:05）：「members 自身预算 40s 被压到 -15s」，
# 那一轮成分股一个都没拉到，候选池缩到 1 个。
#
# "负值是约定、调用方补"这种设计只有在**每个调用方都真的补**时才成立；
# 一旦漏一个，就把"预算超了"变成"取不到任何东西"，而且没有任何日志。
# 改由 `data_cap` 直接给下限：约定写在会执行的那一层。
M.set_data_deadline(time.time() - 5)
_c = M.data_cap(60)
check(0 < _c <= 5,
      f"已超时时应返回小的正预算（不是负数、也不是自己的 60），实得 {_c}")

# ---------- ③ 钳到必须留痕，且每源每轮只记一次 ----------
_logs.clear()
M.set_data_deadline(time.time() + 10)
for _ in range(3):
    M.data_cap(80, "量比")
_cap_logs = [x for x in _logs if "量比" in x]
check(len(_cap_logs) == 1,
      f"同一数据源一轮内只该记 1 条降级日志，实得 {len(_cap_logs)}")
check("取数全局上限生效" in _cap_logs[0],
      f"降级日志要能被 grep（含「取数全局上限生效」），实得 {_cap_logs[0]!r}")
M.data_cap(80, "members")
check(len([x for x in _logs if "members" in x]) == 1,
      "不同数据源应各自留痕")
# 新一轮（重设截止）后去重集清空
_logs.clear()
M.set_data_deadline(time.time() + 10)
M.data_cap(80, "量比")
check(len(_logs) == 1, f"新轮次应重新留痕，实得 {_logs}")

# 没被钳（自身更紧）时**不该**留痕 —— 否则日志噪音淹没真降级
_logs.clear()
M.set_data_deadline(time.time() + 999)
M.data_cap(60, "clist")
check(not _logs, f"未被钳时不该留痕，实得 {_logs}")

M.set_data_deadline(None)

# ---------- ④ 三处接线（读生产源码，不是读副本）----------
_tree_ml = ast.parse(open(os.path.join(_src, "marketlib.py"),
                          encoding="utf-8").read())
_tree_hot = ast.parse(open(os.path.join(_src, "hot.py"),
                           encoding="utf-8").read())
_tree_an = ast.parse(open(os.path.join(_src, "analyze.py"),
                          encoding="utf-8").read())


def _calls_in(tree, names):
    """返回树里所有 `X.name(...)` / `name(...)` 的 attr/id 名单。"""
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            if isinstance(n.func, ast.Attribute):
                out.append(n.func.attr)
            elif isinstance(n.func, ast.Name):
                out.append(n.func.id)
    return [x for x in out if x in names]


_ml_caps = _calls_in(_tree_ml, {"data_cap"})
_hot_caps = _calls_in(_tree_hot, {"data_cap"})
_an_sets = _calls_in(_tree_an, {"set_data_deadline"})

check(_ml_caps, "marketlib.clist 没接 data_cap —— 全局上限对板块列表无效")
check(len(_hot_caps) >= 2,
      f"hot.py 应有 ≥2 处 data_cap（members + 量比），实得 {len(_hot_caps)}")
check(_an_sets, "analyze.run() 没调 set_data_deadline —— 全局上限永不生效")

# ⑤ run() 设截止必须用 _t0（与本轮耗时同源），不能重新取时钟
_found_t0 = False
for _n in ast.walk(_tree_an):
    if (isinstance(_n, ast.Call) and isinstance(_n.func, ast.Attribute)
            and _n.func.attr == "set_data_deadline"):
        _txt = ast.unparse(_n)
        if "_t0" in _txt and "DATA_BUDGET" in _txt:
            _found_t0 = True
check(_found_t0,
      "set_data_deadline 必须以 `_t0 + DATA_BUDGET` 调用（与 _ROUND_DATA_MS "
      "同源，否则「取数没超预算」这句话会自相矛盾）")

# ⑥ 常量本身要覆盖实测 P99（75s）又不至于形同废除
check(90 <= M.DATA_BUDGET <= 180,
      f"DATA_BUDGET={M.DATA_BUDGET} 不在合理区间 [90,180]："
      f"太小会截掉正常轮次（P99=75s），太大等于没设")



# ==================== 新增：编排层预算闸（2026-11-20，P1）====================
#
# `[实测]` 2026-11-20 11:42 那轮 300s 的构成：
#     0~138s   quotes/trend/detect（静默，一条日志都没有）
#     138~151s clist/members（已被 120s 上限钳住 → 立即放弃）
#     151~300s **news**（含 11:40:20 的 17s curl 超时）
# 代价极不对称：news 只影响 brief 里几行"相关快讯"，
# 而它跑满让 AI 拿到 0s —— 那轮 AI 完全没跑，推送只剩 406 字残稿
# （「热点」段头下空无一字），还饿死 1 次触发（starved_slots=1）。
#
# 所以在**编排层**（analyze）加闸：预算耗尽就跳过 trend 补取与 news 取数。
# 刻意**不动 cj()** 的单次超时 —— 把 20s 压到 3s 会让本来能成功的请求
# 失败，是另一类错误（同 `data_cap` 定义处的取舍）。
_an = open(os.path.join(_src, "analyze.py"), encoding="utf-8").read()

# ① 两处闸门都真的存在，且用的是**同一个** `data_left()` 时钟
check(_an.count("M.data_left()") >= 2,
      f"analyze 应至少有 2 处 data_left() 闸（trend + news），"
      f"实得 {_an.count('M.data_left()')}")

# ② news 闸必须真的把 ns 置空，而不是只打日志
_idx_ns = _an.find("跳过快讯取数")
check(_idx_ns > 0, "缺少「跳过快讯取数」日志 —— news 闸没接上")
_after = _an[_idx_ns:_idx_ns + 400]
check("ns = []" in _after,
      f"news 闸打日志后必须真的把 ns 置空，实得 {_after[:160]!r}")

# ③ trend 闸：条件必须真的能被求值左右（AST 级别，不是看源码形状）
#
# ⚠️⚠️ 这条判据我写坏过一次，记在这里：第一版是"源码里有没有
# `_trend(`、缩进够不够"—— 把条件是 `if _dl is not None and _dl <= 0:`
# 改成 `if False:`，**断言照样全绿**（`_trend(` 还在 else 里、缩进也没变）。
# 那测的是"这段代码长这样"，不是"闸门会生效"。
# 现在改成解析 AST：取含「跳过分时补取」的那个 If 节点，
# 断言它的 test **真的引用了 data_left/_dl**、body 里有跳过日志、
# orelse 里有 `_trend` 调用。三样缺一即失败。
_tree_an = ast.parse(_an)


def _find_if_with(marker, tree):
    """取**最内层**含 `marker` 的 if。

    ⚠️ 不能"第一个匹配"：外层 `if not isinstance(sg, dict):` 的 body 里
    就嵌着内层那个闸门，`ast.unparse(外层)` 自然含 marker，
    于是"第一个"永远返回外层 —— 判的就不是闸门本身。
    取节点数最少的那个 = 最内层 = 真正包住日志的那一层。
    """
    _cands = []
    for _n in ast.walk(tree):
        if isinstance(_n, ast.If) and marker in ast.unparse(_n):
            _cands.append((sum(1 for _ in ast.walk(_n)), _n))
    if not _cands:
        return None
    _cands.sort(key=lambda x: x[0])
    return _cands[0][1]


_if_tr = _find_if_with("跳过分时补取", _tree_an)
check(_if_tr is not None, "找不到「跳过分时补取」的 if 闸门")
if _if_tr is not None:
    _test_src = ast.unparse(_if_tr.test)
    check(("data_left" in _test_src or "_dl" in _test_src),
          f"trend 闸的条件必须真的求值预算（含 data_left/_dl），"
          f"实得 test = {_test_src!r}")
    check(_if_tr.orelse,
          "trend 闸必须有 else 分支 —— 否则预算充足时分时永远不取")
    _else_src = ast.unparse(ast.Module(body=_if_tr.orelse, type_ignores=[]))
    # 2026-12-29：else 分支改走 `_trend_cached`（15 分钟 TTL 复用壳）。
    # 判据两半：① else 里仍有取分时的动作；② 用壳时，壳的**内部**必须真调
    # `_trend` —— 否则把壳里的取数删了，闸照样绿，分时会静默消失。
    check("_trend(" in _else_src or "_trend_cached(" in _else_src,
          f"trend 闸的 else 分支必须真的取分时，实得 {_else_src[:120]!r}")
    check("_trend_cached(" not in _else_src
          or re.search(r"def _trend_cached\(.*?_trend\(", _an, re.S),
          "_trend_cached 壳里没有 _trend —— TTL 复用把真取数丢了")

# ③b news 闸同样用 AST 判（条件 + 置空 + else 取数）
_if_ns = _find_if_with("跳过快讯取数", _tree_an)
check(_if_ns is not None, "找不到「跳过快讯取数」的 if 闸门")
if _if_ns is not None:
    _t2 = ast.unparse(_if_ns.test)
    check(("data_left" in _t2 or "_dl2" in _t2),
          f"news 闸的条件必须真的求值预算，实得 test = {_t2!r}")
    _body2 = ast.unparse(ast.Module(body=_if_ns.body, type_ignores=[]))
    check("ns = []" in _body2 or "ns=[]" in _body2,
          f"news 闸 body 必须真的把 ns 置空，实得 {_body2[:160]!r}")
    _else2 = ast.unparse(ast.Module(body=_if_ns.orelse, type_ignores=[]))
    check("fetch_news" in _else2,
          f"news 闸 else 必须仍调 fetch_news，实得 {_else2[:120]!r}")

# ④ 空 news 列表下游必须安全（否则跳过会炸整轮）
sys.path.insert(0, _src)
import news as _NEWS
check(_NEWS.related_news("半导体", [], within_min=120, max_n=2) == [],
      "related_news([]) 必须返回空列表，不能抛异常")
check(_NEWS.macro_news([], within_min=120, max_n=2) == [],
      "macro_news([]) 必须返回空列表，不能抛异常")


# ---------- ⑤ 行为级：直接执行生产源码里的闸门语句 ----------
#
# ⚠️⚠️ 为什么还要这一层：上面 ③③b 的 AST 判据只看"条件里有没有 data_left"，
# 把条件改成 `if False:` 能抓住，但改成 `if True:` 或 `if _dl is not None
# and _dl > 9999:` 这类"形式对、语义错"的写法仍然全绿。
# 这里把**生产源码里那两条真实语句**取出来 `exec` 一遍（不抄副本），
# 用两头夹：预算耗尽必须跳、预算充足必须取。少了任何一头，
# "闸门在 ≠ 闸门生效"就会重新溜过去。
_tree_b = ast.parse(_an)


def _gate_block(marker):
    """取包含该 if 的真实语句块（连同前面 `_dl = M.data_left()` 的赋值）。"""
    _c = []
    for _n in ast.walk(_tree_b):
        if isinstance(_n, ast.If) and marker in ast.unparse(_n):
            _c.append((sum(1 for _ in ast.walk(_n)), _n))
    if not _c:
        return None
    _c.sort(key=lambda x: x[0])
    _tgt = _c[0][1]
    for _n in ast.walk(_tree_b):
        for _f in ("body", "orelse"):
            _b = getattr(_n, _f, None)
            if isinstance(_b, list) and _tgt in _b:
                _i = _b.index(_tgt)
                _j = _i - 1 if _i > 0 and isinstance(_b[_i - 1], ast.Assign) else _i
                return _b[_j:_i + 1]
    return [_tgt]


class _FakeM:
    def __init__(self, left):
        self.left = left

    def data_left(self):
        return self.left

    def log(self, *a, **k):
        pass


class _TrendCachedStub():
    """`_trend_cached` 的计数控桩：壳被调一次 = 取到一次分时。"""

    def __init__(self):
        self.n = 0

    def __call__(self, *a, **k):
        self.n += 1
        return {"open": 1.0, "high": 1.0, "low": 1.0, "last": 1.0}


class _Cnt:
    def __init__(self):
        self.n = 0

    def __call__(self, *a, **k):
        self.n += 1
        return {}


def _exec_gate(marker, left, extra):
    _blk = _gate_block(marker)
    check(_blk is not None, f"取不到「{marker}」闸门的真实语句块")
    if _blk is None:
        return {}
    # ⚠️ 闸门 if 块里引用 `time`（如 news 闸上方的 `_dl2` 计算段，
    # 或某些块的日志时间戳），exec 的作用域必须自带 time，
    # 否则会抛 NameError —— 那会让"行为判据"变成"环境判据"。
    _ns = {"M": _FakeM(left), "time": time}
    # 2026-12-29：trend 闸的 else 改调 `_trend_cached`（15 分钟 TTL 壳）。
    # exec 的作用域必须自带这个名字，否则行为判据变成 NameError 环境判据。
    # 给个计数控桩：壳被调一次 = "取到一次分时"。
    class _TrendCachedStub:
        def __init__(self):
            self.n = 0

        def __call__(self, *a, **k):
            self.n += 1
            return {"open": 1.0, "high": 1.0, "low": 1.0, "last": 1.0}
    _ns["_trend_cached"] = _TrendCachedStub()
    # 壳要传 `now`（落盘时点），闸门 exec 作用域同样得有
    _ns["now"] = getattr(time, "struct_time", None) and datetime.datetime(2026, 1, 1, 10, 0, 0)
    _ns.update(extra)
    _code = "\n".join(ast.unparse(_x) for _x in _blk)
    exec(compile(_code, "<gate>", "exec"), _ns)   # noqa: S102
    return _ns


# trend 闸：耗尽跳过 / 充足取数（两头夹）
_c1 = _Cnt()
_exec_gate("跳过分时补取", -30, {"_trend": _c1})
check(_c1.n == 0, f"预算耗尽(left=-30s)时 _trend 仍被调用 {_c1.n} 次 —— 闸门没生效")
_c2 = _Cnt()
# 2026-12-29：else 改调 `_trend_cached`（TTL 壳）—— "正常轮次会取分时"的
# 行为判据跟着换成数壳的调用次数（壳内部真调 `_trend` 由上面的源码判据钉住）。
_tc2 = _TrendCachedStub()
_exec_gate("跳过分时补取", 60, {"_trend": _c2, "_trend_cached": _tc2})
check(_tc2.n == 1,
      f"预算充足(left=+60s)时应取一次分时（经 _trend_cached），实得 {_tc2.n} —— "
      f"闸门把正常轮次也跳过了")

# news 闸：耗尽必须置空且不取数 / 充足取数
class _NewsStub:
    def __init__(self, c):
        self.c = c

    def fetch_news(self, *a, **k):
        self.c.n += 1
        return []


_c3 = _Cnt()
_ns3 = _exec_gate("跳过快讯取数", -30, {"ns": None, "NEWS": _NewsStub(_c3)})
check(_c3.n == 0, f"预算耗尽时 fetch_news 仍被调用 {_c3.n} 次")
check(_ns3.get("ns") == [], f"预算耗尽时 ns 必须置空，实得 {_ns3.get('ns')!r}")
_c4 = _Cnt()
_exec_gate("跳过快讯取数", 60, {"ns": None, "NEWS": _NewsStub(_c4)})
check(_c4.n == 1, f"预算充足时 fetch_news 应被调用 1 次，实得 {_c4.n}")

# 边界：left 恰为 0 必须跳过（<=0 而不是 <0）
_c5 = _Cnt()
_exec_gate("跳过分时补取", 0, {"_trend": _c5})
check(_c5.n == 0, "left 恰为 0 时必须跳过（判据是 <=0），否则边界上会多跑一次取数")

# 未设截止（data_left()=None，collect 等场景）不得跳过
_tc6 = _TrendCachedStub()
_exec_gate("跳过分时补取", None, {"_trend_cached": _tc6})
check(_tc6.n == 1,
      "data_left()=None（本轮未设截止）时必须照常取数，实得跳过 —— "
      "会把 collect 等无截止场景一起误伤")


# ---------- ⑦ 慢取数必须留痕（2026-11-20，P1 可观测性）----------
#
# `[实测]` 11:42 那轮 300s 里，前 143s 全花在 quotes/trend/detect，
# 而日志从 11:35:47 到 11:38:05 **完全空白** —— 只能靠后面 clist 那行
# 「本轮已用 143s」反推"前面吃掉了 143s"，**是哪一步吃的、为什么吃，
# 一点线索都没有**。我当时先误判成"news 占 149s"，翻出 clist 那行才纠正。
#
# 这类"慢但无声"的段落，事后排查成本远高于当初加两行日志。
# 这里锁两件事：① 两处耗时日志都在；② 慢的时候真的会打（假时钟测，不 sleep）。
_an7 = _an
check(_an7.count("取数耗时：行情") == 1,
      f"缺「取数耗时：行情」日志（实得 {_an7.count('取数耗时：行情')} 处）"
      f"—— 慢轮无法归因")
check(_an7.count("取数耗时：分时补取") == 1,
      f"缺「取数耗时：分时补取」日志（实得 {_an7.count('取数耗时：分时补取')} 处）")

# 行为级：用假 time 模块把"耗时 6.1s"喂进去，确认日志真的产生
class _FakeTime:
    """可控时钟：time() 依次返回 t0, t0+6.1，制造"这一步花了 6.1s"。"""
    def __init__(self):
        self.t = 1000.0
        self.step = 0.0

    def time(self):
        v = self.t
        self.t += self.step if self.step else 0.0
        return v

    def sleep(self, s):
        pass


import analyze as _A7
import marketlib as _M7
_ft = _FakeTime()
_ft.step = 6.1
_save_time = _A7.time
_save_q = _A7._quotes_from_snapshot
_save_qs = _A7._quotes
_save_log7 = _M7.log
_logs7 = []


def _cap(m, lv=None):
    _logs7.append(str(m))


try:
    _A7.time = _ft
    _M7.log = _cap
    _A7.M.log = _cap
    _A7._quotes_from_snapshot = lambda now=None: {}     # 强制走实时取数
    _A7._quotes = lambda ids: {}
    import datetime as _dt7
    _now7 = _dt7.datetime.now()
    try:
        _A7.run(_now7, force=True, dry=True,
                hm=_now7.hour * 60 + _now7.minute)
    except Exception:
        pass          # 后面缺数据会早退，只要日志产生即可
finally:
    _A7.time = _save_time
    _A7._quotes_from_snapshot = _save_q
    _A7._quotes = _save_qs
    _M7.log = _save_log7
    _A7.M.log = _save_log7

_hit7 = [x for x in _logs7 if "取数耗时" in x]
check(_hit7,
      f"行情慢 6.1s 时没产生「取数耗时」日志（捕捉到 {len(_logs7)} 条日志）—— "
      f"日志代码在 ≠ 日志会打")
check(any("行情" in x for x in _hit7), f"耗时日志里没有行情段：{_hit7[:2]}")


# ---------- ⑧ 取数入口必须在预算耗尽时零发包（2026-11-21，P1）----------
#
# `data_cap` 只管 clist/members/量比三路，`quotes`（行情/港股/备用源）
# **完全不受约束**。`[实测]` 11:42 那轮 300s 里 143s 花在 quotes/trend，
# AI 因此拿到 0s 预算、整轮推模板。
#
# ⚠️ 这里有个必须锁死的**副作用**要求：零发包必须同时"不判主机死亡"。
# 若只让 `cj()` 在预算耗尽时返回 None，`_try_hosts` 会把主机
# `_mark_dead` —— 零发包却盖 30 分钟死亡戳（本仓库记录过两次假故障）。
# 所以闸门放在**调用方**（发起之前跳过），而不是让 `cj` 返回空。
import marketlib as _M8

# ⚠️⚠️ 原始引用必须**在这里（模块导入时）**存一次，不能放进 `_stub8()` 里。
# 第一版就是放进去的：`_stub8()` 被调用 3 次，每次都把**已被替换成 stub 的**
# 当前值当"原始值"存进 `_save8`，于是 `_unstub8()` 恢复出来还是 stub ——
# 后续用例看到 cj 是假的、发包数恒为 0，报"闸门把正常重试也拦了"的假 ❌。
# 这类"stub 套 stub"的测试污染极难从现象反推，只能靠纪律：快照与替换分离。
_save8 = {"cj": _M8.cj, "hk": _M8._hk_quotes_via_tencent,
          "log": _M8.log, "dlo": _M8._daily_log_once,
          # ⚠️ 2026-12-28：A 股指数现在免费优先（`quotes()` 先问
          # data.eastmoney.com）—— 本文件的用例数的是「主机/备用源发了几个包」，
          # 不桩空免费那条就会真发 curl（实测这一项从 2s 涨到 39s）。
          "free": _M8._free_quote_rows}
import feeds as _fd8
_save8["backup"] = _fd8.backup_quotes


def _stub8():
    """把外发全部换成计数器，避免任何真实网络（**只替换，不存快照**）。"""
    _c = {"cj": 0, "hk": 0, "backup": 0}
    _M8.cj = lambda *a, **k: (_c.__setitem__("cj", _c["cj"] + 1), None)[1]
    _M8._hk_quotes_via_tencent = lambda s: (
        _c.__setitem__("hk", _c["hk"] + 1), {})[1]
    _M8.log = lambda m, lv=None: None
    _M8._daily_log_once = lambda *a, **k: None
    _M8._free_quote_rows = lambda ids: {}
    _fd8.backup_quotes = lambda codes: (
        _c.__setitem__("backup", _c["backup"] + 1), {})[1]
    return _c


def _unstub8():
    _M8.cj = _save8["cj"]
    _M8._hk_quotes_via_tencent = _save8["hk"]
    _M8.log = _save8["log"]
    _M8._daily_log_once = _save8["dlo"]
    _M8._free_quote_rows = _save8["free"]
    _fd8.backup_quotes = _save8["backup"]
    _M8.set_data_deadline(None)


# ① data_expired 三态
_M8.set_data_deadline(None)
check(_M8.data_expired() is False, "未设截止时 data_expired 必须为 False")
_M8.set_data_deadline(time.time() + 60)
check(_M8.data_expired() is False, "剩 60s 时 data_expired 必须为 False")
_M8.set_data_deadline(time.time() - 1)
check(_M8.data_expired() is True, "已过期时 data_expired 必须为 True")
_M8.set_data_deadline(time.time())
check(_M8.data_expired() is True, "恰好 0 时 data_expired 必须为 True（<=0 判据）")

# ② 预算耗尽 → quotes 零发包，且不增加死主机
try:
    _c8 = _stub8()
    _dead_before = len(getattr(_M8, "_HOST_DEAD", {}) or {})
    _M8.set_data_deadline(time.time() - 1)
    _out8 = _M8.quotes(["1.000001", "100.HSI", "124.HSTECH"])
    _total8 = sum(_c8.values())
    check(_total8 == 0,
          f"预算耗尽时 quotes 仍发了 {_total8} 个包"
          f"（cj={_c8['cj']} 港股={_c8['hk']} 备用={_c8['backup']}）")
    _dead_after = len(getattr(_M8, "_HOST_DEAD", {}) or {})
    check(_dead_after == _dead_before,
          f"预算耗尽时死主机数 {_dead_before}→{_dead_after} —— "
          f"零发包不得判主机死亡（假故障）")
    check(isinstance(_out8, dict), "预算耗尽时 quotes 必须仍返回 dict（空或部分）")

    # ③ 未设截止 → 必须照常取数（collect/webui 等场景不能被误伤）
    _c8 = _stub8()
    _M8.set_data_deadline(None)
    _M8.quotes(["1.000001", "100.HSI"])
    check(sum(_c8.values()) > 0, "未设截止时 quotes 竟不发包 —— 误伤了无截止场景")

    # ④ 预算充足 → 必须照常取数
    _c8 = _stub8()
    _M8.set_data_deadline(time.time() + 60)
    _M8.quotes(["1.000001", "100.HSI"])
    check(sum(_c8.values()) > 0, "预算充足时 quotes 竟不发包 —— 闸门过紧")
finally:
    _unstub8()

# ⑤ cj 的重试/兜底链必须被预算拦住（但不能拦首次尝试）
_save8b = {"run": _M8.subprocess.run, "fb": _M8._fallback_get,
           "dead": _M8._host_dead, "pdead": _M8.PERMANENTLY_DEAD,
           "wait": _M8.RL.wait, "fail": _M8.RL.fail, "ok": _M8.RL.ok,
           "log": _M8.log, "dlo": _M8._daily_log_once}


class _R8:
    stdout = ""


def _net8():
    _n = [0]

    def _fake_run(*a, **k):
        _n[0] += 1
        raise ValueError("empty")      # 空响应：会走到重试/兜底
    _M8.subprocess.run = _fake_run
    _M8._fallback_get = lambda *a, **k: (_n.__setitem__(0, _n[0] + 1), None)[1]
    _M8.PERMANENTLY_DEAD = set()
    _M8._host_dead = lambda h: False
    _M8.RL.wait = lambda h: True
    _M8.RL.fail = lambda h: None
    _M8.RL.ok = lambda: None
    _M8.log = lambda m, lv=None: None
    _M8._daily_log_once = lambda *a, **k: None
    return _n


try:
    _M8.set_data_deadline(time.time() + 120)
    _n8 = _net8()
    _M8.cj("https://example.test/api", retries=3, timeout=1)
    check(_n8[0] == 4,
          f"预算充足时 cj 应发 3 次重试 + 1 次兜底 = 4 个包，实得 {_n8[0]} —— "
          f"闸门把正常重试也拦了")

    _M8.set_data_deadline(time.time() - 1)
    _n8 = _net8()
    _M8.cj("https://example.test/api", retries=3, timeout=1)
    check(_n8[0] == 1,
          f"预算耗尽时 cj 应只放行首次尝试 = 1 个包，实得 {_n8[0]} —— "
          f"重试/兜底链（最坏再拖 175s）没被拦住")
finally:
    _M8.subprocess.run = _save8b["run"]
    _M8._fallback_get = _save8b["fb"]
    _M8._host_dead = _save8b["dead"]
    _M8.PERMANENTLY_DEAD = _save8b["pdead"]
    _M8.RL.wait = _save8b["wait"]
    _M8.RL.fail = _save8b["fail"]
    _M8.RL.ok = _save8b["ok"]
    _M8.log = _save8b["log"]
    _M8._daily_log_once = _save8b["dlo"]
    _M8.set_data_deadline(None)


# ---------- ⑨ 兜底链超时不得超过剩余预算（2026-11-21，P1）----------
#
# 代理 25s + firecrawl（`timeout*2` 上限 90s）是整条链最贵的尾巴，而它只在
# "直连已失败"之后才走 —— 那时预算往往所剩无几。
# `[实测]` 11:42：11:40:20 直连超时 17s 后一路拖到 11:42:10 的 firecrawl
# TimeoutExpired，白烧 90s，整轮 300s 里 AI 一分钱没拿到。
#
# ⚠️ 用**钳制**而不是直接跳过：全量日志里 firecrawl 兜底**成功 12 次**
# （无输出 29 / 非 JSON 9，成功率约 24%），一刀切会白丢这 24%。
_save9 = {"proxy": _M8.proxy_json, "fc": _M8.firecrawl_json,
          "kc": _M8.keenable_json, "log": _M8.log,
          "dlo": _M8._daily_log_once,
          "pdead": _M8.PERMANENTLY_DEAD}


def _capture9(left):
    """在给定剩余预算下调用 _fallback_get，返回 (proxy超时, firecrawl超时)。"""
    _cap9 = {}
    # ⚠️ 2026-12-04：`_budget_proxy_calls` 是**每进程**累计的，前面几个小节
    # 在预算耗尽路径上可能已经试过代理；轮到本项时若已到 8 次上限，
    # `_fallback_get` 会在调代理前直接返回，用例就得到 None —— 这是
    # 测试顺序依赖，不是钳制逻辑坏了。每次快照并清零，结束恢复。
    _bpc9 = _M8._budget_proxy_calls[0]
    _M8._budget_proxy_calls[0] = 0
    _M8.proxy_json = lambda url, ref=None, timeout=20, **kw: (
        _cap9.__setitem__("proxy", timeout), None)[1]
    _M8.firecrawl_json = lambda url, timeout=90, **k: (
        _cap9.__setitem__("fc", timeout), None)[1]
    # 第三级也必须桩掉，否则会真实打 keenable（2026-12-03 审查 P1）
    _M8.keenable_json = lambda url, timeout=60, **k: (
        _cap9.__setitem__("kc", timeout), None)[1]
    _M8.log = lambda m, lv=None: None
    _M8._daily_log_once = lambda *a, **k: None
    _M8.PERMANENTLY_DEAD = set()
    _M8.set_data_deadline(None if left is None else time.time() + left)
    try:
        _M8._fallback_get("http://x.test/a", timeout=20)
    finally:
        _M8.set_data_deadline(None)
        _M8._budget_proxy_calls[0] = _bpc9
    return _cap9


try:
    # 未设截止：不钳（原有的 20 / 40 必须原样）
    _c9 = _capture9(None)
    check(_c9.get("proxy") == 20, f"未设截止时 proxy 超时被改了：{_c9.get('proxy')}")
    check(_c9.get("fc") == 40, f"未设截止时 firecrawl 超时被改了：{_c9.get('fc')}")

    # 预算充足（120s > 20s）：同样不钳
    _c9 = _capture9(120)
    check(_c9.get("proxy") == 20, f"预算充足时不应钳制，实得 {_c9.get('proxy')}")

    # 预算不足（4s）：必须收紧到剩余量级
    _c9 = _capture9(4)
    check(_c9.get("proxy") is not None and _c9["proxy"] <= 4,
          f"剩 4s 时 proxy 超时仍为 {_c9.get('proxy')}s —— 会越过预算 20s")
    check(_c9.get("fc") is not None and _c9["fc"] <= 80,
          f"剩 4s 时 firecrawl 仍用 {_c9.get('fc')}s —— 90s 的尾巴没被压住")

    # 极小剩余（0.5s）：不能被 int() 截成 0（curl --max-time 0 = 不限制！）
    _c9 = _capture9(0.5)
    check(_c9.get("proxy") is not None and _c9["proxy"] >= 1,
          f"剩 0.5s 时 proxy 超时变成 {_c9.get('proxy')!r} —— "
          f"int(0.5)=0 会让 curl 变成「不限制」，比不钳更糟")

    # 已耗尽：只允许**本地代理**再试一次（0.2s、不耗外部额度），
    # 云兜底（firecrawl/keenable）一步都不发起。
    # ⚠️ 2026-12-03：原实现连代理一起跳过，于是"直连重试烧光预算 →
    # 代理根本没轮到"（13:27 clist 只取到 94/1058）。
    _c9 = _capture9(-1)
    check(_c9.get("proxy") is not None and _c9["proxy"] <= 5,
          f"预算耗尽时代理超时未收紧到 ≤5s（实得 {_c9.get('proxy')!r}）")
    check("fc" not in _c9 and "kc" not in _c9,
          f"预算耗尽时仍发起了 firecrawl/keenable 云兜底（{_c9}）")
finally:
    _M8.proxy_json = _save9["proxy"]
    _M8.firecrawl_json = _save9["fc"]
    _M8.keenable_json = _save9["kc"]
    _M8.log = _save9["log"]
    _M8._daily_log_once = _save9["dlo"]
    _M8.PERMANENTLY_DEAD = _save9["pdead"]
    _M8.set_data_deadline(None)

print(f"ALL PASS (取数上限 + 编排闸 + 慢取数留痕 + 入口零发包 + 兜底钳制 {_ok} 个断言)")
