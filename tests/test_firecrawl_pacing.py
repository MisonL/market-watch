#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""firecrawl 必须节流：额度 11 req/min，而一轮扫描突发 19 次请求。

## 2026-11-24 实测的账

限流原文（`logs/watch.log` 里 firecrawl CLI 的 stderr）：

    Consumed (req/min): 11, Remaining (req/min): 0

而一轮完整扫描需要：

    行业 m:90+t:2   496 个 / pz=100 硬上限 = 5 页
    概念 m:90+t:3   554 个 / 100           = 6 页
    clist_extremes  两方向各 ≤2 页         = ≤8 页
    合计                                    11~19 次

这些请求是**背靠背**发出的 —— `firecrawl_get` 里一次 `time.sleep` 都没有。
于是第 12 次撞上限 → 套 60s 限流冷却 → 本轮剩下的分页全部在 0.0s 内空回。

当日后果：22 次限流、84 个 clist 分页被直接放弃，
板块列表长期停在 **200/496**（只取到前 2 页）。按 f62 降序时缺的正是
**排在最后的那些** —— 也就是流出最猛的板块。

## 关键判断

根因不是"总量太大"（300s 一轮 vs 12 req/min，总量绰绰有余），
而是**瞬间太密**。所以修法是**打散**，不是砍页数。

## 本文件锁住什么

① 间隔必须压在上限之下：`60 / FIRECRAWL_MIN_INTERVAL <= 12`
② 间隔不能大到把 DATA_BUDGET（120s）撑爆：11 次 ≤ 120s
③ **跨进程**有效（两个进程共享同一个时间戳文件）——
   生产里 marketwatch 与 marketcollect 是两条独立进程
④ 接线：`firecrawl_get` 真的调了节流，且**在可用性闸门之后**
   （冷却期与缺二进制的分支已提前返回，不该白等）
⑤ 只对真的走 firecrawl 的调用计费：直连成功不占额度、不用等
"""
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "src"))

import marketlib as M

# ⚠️⚠️ 配额窗口现在是**全局**文件（`~/.market-watch-firecrawl-pace.json`），
# 因为 firecrawl 额度是**账号级**的：沙箱/自检若各有自己的窗口，
# 它们会凭空吃掉生产的额度而互不可见（实测导致 13:28 生产仍限流，
# 而那几分钟正是我在沙箱里跑 clist）。
# 但正因它是全局的，**测试不能写它** —— 否则跑一次测试就让生产少 9 次额度。
# 用环境变量把它指向临时文件（`_FC_PACE_FILE` 支持该覆盖）。
import tempfile as _tf

_TD_PACE = _tf.mkdtemp(prefix="mw_fcpace_")
os.environ["MW_FC_PACE_FILE"] = os.path.join(_TD_PACE, "pace.json")
M._FC_PACE_FILE = os.environ["MW_FC_PACE_FILE"]

_ok = 0


def check(cond, msg):
    global _ok
    if cond:
        _ok += 1
    else:
        print(f"  ❌ {msg}")
        sys.exit(1)


# ---------- ①② 窗口配额的上下界 ----------
# ⚠️ 判据改过（2026-11-24 第二次修）：第一版是**固定间隔 5.5s**
# = 10.9 req/min，而上限就是 **11/min** —— 余量 0.1 次，等于没有。
# 上线后 12:58 仍然限流，板块列表照旧停在 200/496。
# 现在改成**滑动窗口**：60s 内最多 FC_MAX_PER_WINDOW 次。
_w = M.FC_WINDOW
_n = M.FC_MAX_PER_WINDOW
check(_w == 60.0,
      f"窗口长度 {_w}s 不是 60s —— firecrawl 的额度是**按分钟**算的，"
      f"窗口与它不同源就没有意义")
_cap_seen = 11          # 限流原文 Consumed 11 / Remaining 0
check(_n < _cap_seen,
      f"窗口上限 {_n}/min 不小于实测上限 {_cap_seen} —— 余量为零，"
      f"抖动或重试就会越界（这是第一版栽的地方）")
_margin = (_cap_seen - _n) / _cap_seen
check(_margin >= 0.15,
      f"余量只有 {_margin:.0%}，低于 15%：`feeds.py` 那边还有一条"
      f"**独立的** firecrawl_get 调用点，加上 clist 重试，15% 是下限")
check(_n >= 6,
      f"窗口上限 {_n}/min 太低：一轮最坏 19 页要等 "
      f"{(19 // _n + 1) * 60}s，会挤占 DATA_BUDGET")

# ---------- ③ 行为：**直接驱动生产代码**的 `_fc_pace()` ----------
# ⚠️⚠️ 这一段第一版写的是"在测试里重新实现一遍排票算法再模拟" ——
# 那是自欺：**改生产代码它不会红**。实测确认过，把 `_fc_pace` 换成
# 固定间隔后，模拟照样全绿。
# 现在改成把窗口压到亚秒级（0.6s / 2 次），**真的调用** `_fc_pace()`
# 并量每次的真实返回时刻。这样测的就是生产里跑的那份代码。
import tempfile as _tf
_pace2 = os.path.join(_tf.mkdtemp(), "pace_sim.json")
_orig_file = M._FC_PACE_FILE
_orig_win, _orig_max = M.FC_WINDOW, M.FC_MAX_PER_WINDOW
try:
    M._FC_PACE_FILE = _pace2
    M.FC_WINDOW = 0.6
    M.FC_MAX_PER_WINDOW = 2
    # ⚠️⚠️ 2026-11-24（CI 红）：**量「请求的睡眠时长」，不量墙钟。**
    #
    # 原先量 `time.monotonic()` 前后差，断言「前 2 次 < 0.15s」。
    # CI 上实测：
    #     前 2 次调用的等待是 [0.17, 0.01]，未满窗口却在拖慢
    # 0.17s 不是窗口等待，是**文件锁 + 原子写在慢机器上的耗时**。
    # 而固定间隔退化时每次要等 `0.6/2 = 0.3s` —— 判据区间
    # (0.15, 0.3) 只有 0.15s 宽，必然被 I/O 抖动穿透。
    #
    # 与本仓库反复修的那类缺陷同型：**量的是墙钟，判的是语义**。
    # 改成桩掉 `time.sleep`，直接看 `_fc_pace` "打算睡多久" ——
    # 那是纯语义量，零 I/O 噪声。未来时刻的排票逻辑不受影响
    # （`_fc_pace` 先写盘、再在锁外 sleep）。
    _slept = []
    _orig_sleep = M.time.sleep
    _orig_time = M.time.time
    # ⚠️⚠️ 2026-12-03（CI 3.11 红）：**连 time.time 一起虚拟化**。
    #
    # 上一版只桩了 sleep、时间用真实墙钟。CI 的 3.11 runner 文件 I/O 慢，
    # 前两次调用之间已过 0.44s，第 3 次排票只需再等 0.16s —— 它其实
    # **正确守住了窗口**（第一次时刻在 t0+0.6 才滑出），但断言写死了
    # 「第 3 次 ≥0.3s」，于是被慢机器判红。3.13 恰好没触发。
    #
    # 窗口算法本身就是拿 `time.time()` 算的；把时钟也虚拟化，让"调用间隔"
    # 由测试精确控制：sleep 多少，虚拟时钟就前进多少。这样断言测的是
    # **算法语义**，与机器快慢、文件锁耗时完全无关。
    _clock = [1000.0]

    def _fake_sleep(_s):
        _slept.append(float(_s))
        _clock[0] += float(_s)       # 虚拟时钟随"睡眠"前进

    M.time.sleep = _fake_sleep
    M.time.time = lambda: _clock[0]
    _wait = []                       # **每次调用**请求的等待时长（无等待记 0）
    try:
        for _k in range(6):
            _n0 = len(_slept)
            M._fc_pace()
            _wait.append(sum(_slept[_n0:]))
    finally:
        M.time.sleep = _orig_sleep
        M.time.time = _orig_time

    def _wait_at(_i):
        return _wait[_i] if _i < len(_wait) else 0.0

    # ① 前 2 次不得等待（滑动窗口相对固定间隔的核心优势）
    check(_wait_at(0) < 0.05 and _wait_at(1) < 0.05,
          f"前 2 次请求的等待是 "
          f"{[round(_wait_at(0), 2), round(_wait_at(1), 2)]}s，"
          f"未满窗口却在拖慢 —— 滑动窗口退化成了固定间隔"
          f"（固定间隔每次要等 {M.FC_WINDOW / M.FC_MAX_PER_WINDOW:.1f}s）")
    # ② 第 3 次必须等（窗口已满）
    check(_wait_at(2) >= 0.3,
          f"窗口已满（2/0.6s）但第 3 次只请求等 {_wait_at(2):.2f}s —— "
          f"没拦住，真实上限 11/min 会被打穿")
    # ③ 任意 0.6s 窗口内不超过 2 次（用真实时刻验，不是模拟）
    _ts = M._load_json(_pace2, {}).get("ts") or []
    check(len(_ts) <= 2,
          f"排票后窗口里记着 {len(_ts)} 个时刻，超过上限 2 —— "
          f"文件本身就没守住")
finally:
    M._FC_PACE_FILE = _orig_file
    M.FC_WINDOW, M.FC_MAX_PER_WINDOW = _orig_win, _orig_max

# ---------- ④ 接线（AST） ----------
# 旧写法是 `" _fc_pace()" in 源码`：把调用注释掉、或写在文档字符串里，
# 断言仍然绿（审查 M13）。这里只认真正的 Call 节点和行号顺序。
import ast
import inspect
_src = inspect.getsource(M.firecrawl_get)
_tree = ast.parse(_src)


def _call_lines(_name):
    return [_n.lineno for _n in ast.walk(_tree)
            if isinstance(_n, ast.Call)
            and isinstance(_n.func, ast.Name) and _n.func.id == _name]


_pace_l = _call_lines("_fc_pace")
_cool_l = _call_lines("_fc_fail_get")
_bin_l = [_n.lineno for _n in ast.walk(_tree)
          if isinstance(_n, ast.Name) and _n.id == "_FIRECRAWL_NODE"]
check(_pace_l, "`firecrawl_get` 没有调用 `_fc_pace()` —— 写了不用等于没有")
# 用 min：`_FIRECRAWL_NODE` 在后面的 argv 构造里还会出现一次（那是
# 正常用法），闸门指的是函数开头那处存在性检查。
check(_cool_l and _bin_l and min(_pace_l) > min(_cool_l)
      and min(_pace_l) > min(_bin_l),
      "节流排在冷却/可用性闸门**之前** —— 冷却期里会白等每一页")

# ---------- ③ 跨进程真的生效 ----------
# ⚠️ 必须用**两个独立进程**验，同一进程内的两次调用只能证明进程内节流
# （而这正是 2026-11-10 在请求限流上踩过的坑：进程内变量各记各的，
# 合并后频率翻倍）。
# 窗口上限是 9/min，两个进程远没到上限 —— 所以这里验的不是"会等"，
# 而是**共享同一个窗口文件**：两个进程各调一次后，文件里必须记着 2 次。
_pace = os.path.join(tempfile.mkdtemp(), "pace.json")

CODE = r'''
import json, sys
sys.path.insert(0, {src!r})
import marketlib as M
M._FC_PACE_FILE = {pace!r}
M._fc_pace()
print(M._load_json({pace!r}, {{}}).get("ts"), flush=True)
'''

_seen = []
for _ in range(2):
    _r = subprocess.run([sys.executable, "-c",
                         CODE.format(src=os.path.join(
                             os.path.dirname(os.path.abspath(__file__)),
                             "..", "src"), pace=_pace)],
                        capture_output=True, text=True, timeout=120)
    check(_r.returncode == 0,
          f"子进程跑窗口配额失败：{(_r.stderr or '')[:120]}")
    _seen.append(len(M._load_json(_pace, {}) or {}))

check(_seen[-1] == 1, "窗口文件在子进程里写不出来 —— 跨进程配额无从谈起")
_ts = M._load_json(_pace, {}) or {}
_ts = _ts.get("ts")
check(isinstance(_ts, list) and len(_ts) == 2,
      f"两个独立进程各调一次后，窗口里应记着 2 次，实得 {_ts!r} —— "
      f"跨进程共享没生效（各记各的，合并后频率翻倍）")

# ---------- ⑤ 窗口文件必须是**全局**的，不能跟着 MW_DIR 走 ----------
# 这条是本文件最重要的断言。firecrawl 额度是**账号级**的：
# 沙箱/自检若各有自己的窗口，它们会凭空吃掉生产的额度而互不可见。
# `[实测]` 13:28 生产仍限流，而那几分钟正是我在沙箱里跑 clist 验证的时候
# —— 我一边修配额，一边用自己的调试把配额打爆了，而生产日志里只有
# 「限流」，看不出是谁用的。
_ml = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "..", "src", "marketlib.py"), encoding="utf-8").read()
_i = _ml.find("_FC_PACE_FILE = ")
check(_i > 0, "marketlib 里找不到 `_FC_PACE_FILE` 的定义 —— 判据失效")
_win = _ml[_i:_i + 400]
check("p_state(" not in _win,
      "`_FC_PACE_FILE` 又用 `p_state()` 了 —— 它随 MW_DIR 解析，"
      "沙箱会拿到自己的窗口，而 firecrawl 额度是账号级的")
check("expanduser" in _win or "MW_FC_PACE_FILE" in _win,
      "窗口文件路径既不在用户主目录下、也不支持环境变量覆盖 —— "
      "要么会被 MW_DIR 拆散，要么测试无法隔离（两者都会污染生产）")

# 真的用两个不同 MW_DIR 起进程，确认拿到的是**同一个**路径
_CODE = r'''
import sys
sys.path.insert(0, {src!r})
import marketlib as M
print(M._FC_PACE_FILE, flush=True)
'''
_seen = []
for _d in (None, _tf.mkdtemp(prefix="mw_alt_")):
    _env = dict(os.environ)
    _env.pop("MW_FC_PACE_FILE", None)     # 让它走默认解析
    if _d:
        _env["MW_DIR"] = _d
    _r = subprocess.run([sys.executable, "-B", "-c",
                         _CODE.format(src=os.path.join(
                             os.path.dirname(os.path.abspath(__file__)),
                             "..", "src"))],
                        capture_output=True, text=True, timeout=120, env=_env)
    check(_r.returncode == 0, f"子进程失败：{(_r.stderr or '')[:120]}")
    _seen.append(_r.stdout.strip())
check(_seen[0] == _seen[1],
      f"两个不同 MW_DIR 的进程拿到**不同**的配额窗口：\n"
      f"  生产: {_seen[0]}\n  沙箱: {_seen[1]}\n"
      f"—— 沙箱会凭空吃掉生产的额度且互不可见")

# ---------- ⑥ 测试自身必须隔离全局窗口 ----------
# 上面 ⑤ 证明了窗口路径是全局的；那么 run_all 就必须把它指到沙箱，
# 否则每跑一次套件/变异回归都会真实占用生产额度（审查 P1-3）。
# 这条断言和被测代码无关，防的是「测试基础设施退化」。
_ra = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "run_all.sh"), encoding="utf-8").read()
check(_ra.count('MW_FC_PACE_FILE="$_d/firecrawl_pace.json"') >= 2,
      "run_all 没有给测试进程设置 MW_FC_PACE_FILE —— "
      "套件/变异回归会写生产 firecrawl 配额窗口")

print(f"ALL PASS (firecrawl 跨进程节流 {_ok} 个断言)")
