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
    _p.wait(timeout=30)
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
    _p2.wait(timeout=30)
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
    _p3.wait(timeout=30)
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

print(f"ALL PASS (SIGTERM 收尾 {_OK} 个断言)")
