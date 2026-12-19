#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自检遇并发锁让位时，也必须留下一行机读 `RESULT`。

## 为什么（2026-12-18）

`grep '^RESULT ' logs/selfcheck.out | tail -1` 是唯一的机读入口
（`[自检新鲜度]`、排查的人、CI 都读它）。原先锁竞争路径只打三行
中文提示就 `return 1`，**不打 RESULT** —— 于是这一轮在机读视角里
等于"没跑"，和"自检自己崩了"（rc=2，有 RESULT）反而分不清：
前者上一轮结论仍有效，后者本轮结论无效。

## 钉死的判据

1. 锁被占时 `main()` 返回 1，且输出里**有** `^RESULT ` 行
2. 该行 `rc=3 fails=0 unverified=0`（"让位"不是故障，不能污染计数；
   2026-12-19 复审：让位**不再复用 rc=1** —— rc=1 的既有语义是"有异常"，
   混用会让 `grep '^RESULT ' | tail -1` 的人/CI 把"没跑"读成"失败"）
"""
import io
import os
import re
import subprocess
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_sclock_")
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_SANDBOX, _d), exist_ok=True)
os.environ["MW_DIR"] = _SANDBOX
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


import selfcheck as S
from paths import p_log

_lock_path = p_log("selfcheck.lock")

# 用**另一个进程**持锁（flock 是同进程内不互斥的，必须跨进程）
_holder = subprocess.Popen(
    [sys.executable, "-B", "-c",
     f"import fcntl,os,time;"
     f"fd=os.open({_lock_path!r}, os.O_CREAT|os.O_RDWR, 0o600);"
     f"fcntl.flock(fd, fcntl.LOCK_EX); print('HELD', flush=True);"
     f"time.sleep(60)"],
    stdout=subprocess.PIPE, text=True)
_line = _holder.stdout.readline()
check("HELD" in _line, f"持锁进程没起来（实得 {_line!r}）")

try:
    _buf = io.StringIO()
    _old = sys.stdout
    sys.stdout = _buf
    try:
        _rc = S.main()
    finally:
        sys.stdout = _old
    _out = _buf.getvalue()
finally:
    _holder.kill()
    _holder.wait(timeout=10)

check(_rc == 1, f"锁竞争应返回 1，实得 {_rc}")
check("已有另一个自检在运行" in _out, f"该有让位提示，实得 {_out[:200]!r}")
_m = re.search(r"^RESULT rc=(\d+) fails=(\d+) unverified=(\d+)", _out, re.M)
check(_m is not None,
      f"锁竞争路径必须打一行 RESULT（机读消费者要能区分「让位」与"
      f"「崩了」），实得输出尾部：{_out[-200:]!r}")
check(_m.group(1) == "3" and _m.group(2) == "0" and _m.group(3) == "0",
      f"RESULT 应为 rc=3 fails=0 unverified=0（让位），实得 {_m.group(0)!r}")
check(_m.group(1) != "1",
      "让位不得复用 rc=1（有异常的语义），否则人工/CI 读成自检失败")

print(f"ALL PASS (自检锁竞争 {_ok} 个断言)")
