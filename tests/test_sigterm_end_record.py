#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""被 SIGTERM 杀掉的轮次必须留下 `terminated` 的 end 记录。

## 为什么（2026-12-17 ~ 12-18）

`docker compose up -d` 换镜像会向同进程组的子进程发 SIGTERM。此前
analyze/collect 没挂处理器 → 默认立即终止 → 写的 `end` 记录没机会执行，
`runs.jsonl` 留下只有 `start` 的孤儿。

`[实测]` 全历史 7085 条 start 里 2 条孤儿，正是 2026-12-17 两次重启
（11:33 那次让自检把 11:30 槽位判成漏投，排查只能靠"start 有了 end 没有"
人肉反推）。

## 判据（超时给到 30s：全量跑时 4 份并发 + 满载 CPU，平时 4ms 就退出的
收尾会被锁竞争 + 调度饿拉长；实测满载下 15s 会误报）


1. `runlog.STATUS` 含 `terminated`（`is_status` 认它；不然 `_coerce_status`
   会收敛成 error，等于没加）
2. analyze 进程真的在收 SIGTERM 后写出一条 `terminated` 的 end 记录，
   且退出码是被信号杀死的非零（不是 0）
3. collect 同样
4. **不会重复写**：收尾之后（_ROUND_ENDED 已置位）再来 SIGTERM 不该多写一条
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(_ROOT, "src")
_OK = 0
# ⚠️ 2026-12-22：等的是「子进程收尾完成」，测的是协议行为不是速度。
# 原来的 30s 在并行 run_all 抢 CPU 时会误杀成 TimeoutExpired（本机是共享机、
# 1 分钟负载常年 10~40×核数，今天实测复现；空载单跑必过）。与 2026-12-17
# 把 stub 窗口抬到 60s 同源，统一走 _WAIT，可用 MW_TERM_WAIT 覆盖。
_WAIT = int(os.environ.get("MW_TERM_WAIT", "60"))


def check(cond, msg):
    global _OK
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _OK += 1


def _runs(sandbox):
    p = os.path.join(sandbox, "state", "history", "runs.jsonl")
    if not os.path.exists(p):
        return []
    out = []
    for ln in open(p, encoding="utf-8"):
        ln = ln.strip()
        if ln:
            out.append(json.loads(ln))
    return out


# ---------- ① STATUS 含 terminated ----------
sys.path.insert(0, _SRC)
os.environ["MW_DIR"] = tempfile.mkdtemp(prefix="mw_sig1_")
import runlog
check("terminated" in runlog.STATUS, "① runlog.STATUS 必须含 terminated")
check(runlog.is_status("terminated"),
      "① is_status('terminated') 必须为真（否则 _coerce 会收敛成 error）")

# ---------- ② analyze：SIGTERM → terminated end 记录 ----------
_SB = tempfile.mkdtemp(prefix="mw_sig2_")
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_SB, _d), exist_ok=True)
_CODE = r'''
import sys, os, time
sys.path.insert(0, {src!r})
os.environ["MW_DIR"] = {sb!r}
import analyze

def _fake_main():
    # 模拟 run() 已经写了 start（标志位是它置的）
    analyze._ROUND_STARTED[0] = True
    analyze._ROUND_ENDED[0] = False
    print("READY", flush=True)
    time.sleep(60)

analyze.main = _fake_main
analyze._boot()
'''
_p = subprocess.Popen(
    [sys.executable, "-B", "-c", _CODE.format(src=_SRC, sb=_SB)],
    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    cwd=_ROOT)
_line = _p.stdout.readline()
if "READY" not in _line:
    _p.kill()
    raise SystemExit(f"FAIL: ② 子进程没进入 fake_main（实得 {_line!r}，"
                     f"stderr={_p.stderr.read()[-300:]!r}）")
_p.send_signal(signal.SIGTERM)
try:
    _p.wait(timeout=_WAIT)
except subprocess.TimeoutExpired:
    _p.kill()
    raise SystemExit("FAIL: ② analyze 收到 SIGTERM 后 30s 没退出")
check(_p.returncode != 0,
      f"② 被信号杀死的退出码应非 0，实得 {_p.returncode}")
_rows = _runs(_SB)
_ends = [r for r in _rows if r.get("script") == "analyze"
         and r.get("phase") == "end" and r.get("status") == "terminated"]
check(len(_ends) == 1,
      f"② 应恰好一条 analyze/terminated end 记录，实得 {_rows}")
check("SIGTERM" in str(_ends[0].get("note")),
      f"② note 应记信号名，实得 {_ends[0].get('note')!r}")

# ---------- ③ collect：SIGTERM → terminated end 记录 ----------
_SB2 = tempfile.mkdtemp(prefix="mw_sig3_")
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_SB2, _d), exist_ok=True)
_CODE2 = r'''
import sys, os, time
sys.path.insert(0, {src!r})
os.environ["MW_DIR"] = {sb!r}
import collect

def _fake_main():
    print("READY", flush=True)
    time.sleep(60)

collect.main = _fake_main
collect._boot()
'''
_p2 = subprocess.Popen(
    [sys.executable, "-B", "-c", _CODE2.format(src=_SRC, sb=_SB2)],
    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    cwd=_ROOT)
_line2 = _p2.stdout.readline()
if "READY" not in _line2:
    _p2.kill()
    raise SystemExit(f"FAIL: ③ 子进程没进入 fake_main（实得 {_line2!r}，"
                     f"stderr={_p2.stderr.read()[-300:]!r}）")
_p2.send_signal(signal.SIGTERM)
try:
    _p2.wait(timeout=_WAIT)
except subprocess.TimeoutExpired:
    _p2.kill()
    raise SystemExit("FAIL: ③ collect 收到 SIGTERM 后 30s 没退出")
_rows2 = _runs(_SB2)
_ends2 = [r for r in _rows2 if r.get("script") == "collect"
          and r.get("phase") == "end" and r.get("status") == "terminated"]
check(len(_ends2) == 1,
      f"③ 应恰好一条 collect/terminated end 记录，实得 {_rows2}")

# ---------- ④ 收尾后不再重复写 ----------
_SB3 = tempfile.mkdtemp(prefix="mw_sig4_")
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_SB3, _d), exist_ok=True)
# 走**真实的 main() 收尾**（不手工置标志）：桩掉 `trading` 让本轮在
# "非交易日"早退，main() 的 finally 照常写 end 记录并置 `_ROUND_ENDED`。
# 手工置位测不到「main 的 finally 有没有把标志置上」——变异删掉那行时
# 用例仍会绿（已实测）。
_CODE3 = r'''
import sys, os, time
sys.path.insert(0, {src!r})
os.environ["MW_DIR"] = {sb!r}
import analyze

_orig_main = analyze.main        # 先抓原件，否则递归调自己

def _fake_main():
    analyze.trading = lambda *a, **k: False
    _orig_main()
    print("READY", flush=True)
    time.sleep(60)                               # 收尾已写完，模拟"进程还活着"

analyze.main = _fake_main
analyze._boot()
'''
_p3 = subprocess.Popen(
    [sys.executable, "-B", "-c", _CODE3.format(src=_SRC, sb=_SB3)],
    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    cwd=_ROOT)
_START3 = time.time()
_line3 = _p3.stdout.readline()
if "READY" not in _line3:
    _p3.kill()
    raise SystemExit(f"FAIL: ④ 子进程没进入 fake_main（实得 {_line3!r}，"
                     f"stderr={_p3.stderr.read()[-300:]!r}）")
_p3.send_signal(signal.SIGTERM)
try:
    _p3.wait(timeout=_WAIT)
except subprocess.TimeoutExpired:
    _diag = (f"READY 用时 {time.time() - _START3 - 2:.1f}s; "
             f"stderr 尾部 {_p3.stderr.read()[-300:]!r}")
    _p3.kill()
    raise SystemExit("FAIL: ④ analyze 收到 SIGTERM 后 30s 没退出 —— " + _diag)
_rows3 = _runs(_SB3)
_ends3 = [r for r in _rows3 if r.get("phase") == "end"]
_terms3 = [r for r in _ends3 if r.get("status") == "terminated"]
check(len(_ends3) == 1,
      f"④ 应只有 main() 自己那一条 end（not_trading_day），实得 {_ends3}")
check(not _terms3,
      f"④ 已写过 end 的轮次不该多写一条 terminated，实得 {_terms3}")

# ---------- ⑤ 心跳锁被持有时，收尾路径不得去等 beat 的 10s 锁 ----------
# 复审 P2-1 现场：处理器里调 `_rl.run(...)`，而 `run()` 先 `beat()`；
# `beat()` 对 `beat.json.lock` 的等待上限是 **10s**，恰好等于调度器
# `_kill_group` 的宽限 —— 持锁时处理器会被 SIGKILL 抢掉、terminated 写不进。
# 契约：`with_beat=False` 跳过心跳（只剩 `_append` 的 3s 共享锁等待），
# 且 analyze/collect 的信号处理器都必须这么传。
import fcntl as _fc5
import ast as _ast5
import runlog as _rl5

_bf5 = _rl5.BEAT_FILE + ".lock"
os.makedirs(os.path.dirname(_bf5), exist_ok=True)
_fd5 = os.open(_bf5, os.O_CREAT | os.O_RDWR, 0o600)
_fc5.flock(_fd5, _fc5.LOCK_EX)          # 测试进程自己持锁（同进程另一 fd 也会被挡）
try:
    _before5 = len(_runs(os.environ["MW_DIR"]))
    _t5 = time.monotonic()
    _rl5.run("analyze", "terminated", phase="end", with_beat=False,
             note="test")
    _cost5 = time.monotonic() - _t5
finally:
    os.close(_fd5)
check(_cost5 < 2.0,
      f"⑤ 心跳锁被持有时 with_beat=False 仍等了 {_cost5:.1f}s"
      " —— 它去等 beat 的 10s 锁了（生产里会被调度器 SIGKILL 抢掉记录）")
_after5 = _runs(os.environ["MW_DIR"])[_before5:]
check(len(_after5) == 1 and _after5[0].get("status") == "terminated",
      f"⑤ 收尾记录没写进去，实得 {_after5}")

# 默认（不带 with_beat=False）必须仍然落心跳 —— 别把心跳一起关了
_beat_calls = []
_ob5 = _rl5.beat
_rl5.beat = lambda job: _beat_calls.append(job)
try:
    _rl5.run("analyze", "terminated", phase="end", with_beat=False)
    check(_beat_calls == [], f"⑤ with_beat=False 仍调了 beat: {_beat_calls}")
    _rl5.run("analyze", "ok", phase="end")
    check(_beat_calls == ["analyze"],
          f"⑤ 默认路径必须仍落心跳，实得 {_beat_calls}")
finally:
    _rl5.beat = _ob5

# 接线：analyze/collect 的 _on_term 里 `_rl.run(... "terminated" ...)` 必须带
# `with_beat=False`（AST 查关键字实参，不是查字面量在不在）
def _term_calls(path):
    _t = _ast5.parse(open(path, encoding="utf-8").read())
    out = []
    for _n in _ast5.walk(_t):
        if isinstance(_n, _ast5.Call) and isinstance(_n.func, _ast5.Attribute)                 and _n.func.attr == "run" and _n.args \
                and isinstance(_n.args[0], _ast5.Constant) \
                and _n.args[0].value in ("analyze", "collect"):
            _lits = [a.value for a in _n.args
                     if isinstance(a, _ast5.Constant)]
            if "terminated" in _lits:
                out.append((_n.args[0].value, {
                    k.arg: (k.value.value if isinstance(k.value, _ast5.Constant)
                            else "<expr>")
                    for k in _n.keywords}, _n.lineno))
    return out


for _f, _sc in ((os.path.join(_SRC, "analyze.py"), "analyze"),
                (os.path.join(_SRC, "collect.py"), "collect")):
    _tc = _term_calls(_f)
    check(len(_tc) == 1,
          f"⑤ {_sc} 里应恰有 1 处 terminated 收尾调用，实得 {_tc}")
    _sc2, _kw, _ln = _tc[0]
    check(_kw.get("with_beat") is False,
          f"⑤ {_sc}:{_ln} 的 terminated 收尾必须传 with_beat=False，实得 {_kw}")

# ---------- ⑥ 没起来过的轮次（import 阶段/未置位）不该写 terminated ----------
# 复审 P3-13：现有用例只覆盖"已开始要写"和"已收尾不重复写"，
# 没覆盖"还没开始就不该写" —— 若判据退化成 `if not _ROUND_ENDED[0]`，
# 每次重启都会凭空多一条 terminated 记录，面板的计数差也会被搅乱。
_SB6 = tempfile.mkdtemp(prefix="mw_sig6_")
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_SB6, _d), exist_ok=True)
_CODE6 = r'''
import sys, os, time
sys.path.insert(0, {src!r})
os.environ["MW_DIR"] = {sb!r}
import analyze
def _fake_main():
    print("READY", flush=True)   # 模拟"还没来得及写 start"
    time.sleep(60)
analyze.main = _fake_main
analyze._boot()
'''
_p6 = subprocess.Popen(
    [sys.executable, "-B", "-c", _CODE6.format(src=_SRC, sb=_SB6)],
    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=_ROOT)
_l6 = _p6.stdout.readline()
check("READY" in _l6,
      f"⑥ 子进程没进入 fake_main（实得 {_l6!r}，"
      f"stderr={_p6.stderr.read()[-300:]!r}）")
_p6.send_signal(signal.SIGTERM)
try:
    _p6.wait(timeout=_WAIT)
except subprocess.TimeoutExpired:
    _p6.kill()
    raise SystemExit("FAIL: ⑥ analyze 收到 SIGTERM 后 30s 没退出")
_rows6 = _runs(_SB6)
check(not _rows6,
      f"⑥ 还没开始（没写 start）的轮次不该留任何收尾记录，实得 {_rows6}")

print(f"ALL PASS (SIGTERM 收尾 {_OK} 个断言)")
