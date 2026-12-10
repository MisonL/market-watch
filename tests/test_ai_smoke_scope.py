"""自检 AI 冒烟的会话隔离参数必须按驱动取值（2026-12-10）。

## 现场（P5 演练实锤）

演练最后一轮自检 ❌「AI 空输出（0.5s）stderr="error: unknown option
'--session-scope'"」。`--session-scope` 是 SDK 桥（`ai_sdk_run.py`）的
专属参数，冒烟调用点原先**无条件**拼接 —— cli 驱动前缀只有 claude 本体，
参数落到 CLI 头上快速失败。生产 analyze 不传该参数，冷备生产路径不受
影响，坏的只是冒烟判据本身（把「冷备 AI 可用」误报成故障）。

## 判据

① `marketlib.ai_smoke_scope_args()`：sdk → ['--session-scope', 'smoke']；
   cli → []
② selfcheck 的冒烟 argv 必须**接线**到该函数（删接线 = cli 下再次把
   未知参数传给 claude）
③ selfcheck 源码不得再出现裸拼的字面量（回归形态）
"""
import os
import sys
import tempfile

os.environ["MW_DIR"] = tempfile.mkdtemp(prefix="mw_t_smokescope_")
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(os.environ["MW_DIR"], _d), exist_ok=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "src"))

import marketlib as M

_ok = 0


def check(cond, msg):
    global _ok
    if cond:
        _ok += 1
    else:
        print(f"  ❌ {msg}")
        sys.exit(1)


_saved = M.AI_DRIVER
try:
    M.AI_DRIVER = "sdk"
    check(M.ai_smoke_scope_args() == ["--session-scope", "smoke"],
          f"sdk 驱动必须带会话隔离参数，实得 {M.ai_smoke_scope_args()}")
    M.AI_DRIVER = "cli"
    check(M.ai_smoke_scope_args() == [],
          "cli 驱动不得带 --session-scope —— claude 不认识这个参数，"
          f"会 0.5s 报 unknown option；实得 {M.ai_smoke_scope_args()}")
finally:
    M.AI_DRIVER = _saved

_src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "..", "src", "selfcheck.py"), encoding="utf-8").read()
check("ai_smoke_scope_args" in _src,
      "selfcheck 冒烟没有接线 ai_smoke_scope_args —— "
      "cli 驱动下会再次把未知参数传给 claude")
check('"--session-scope", "smoke"' not in _src,
      'selfcheck 仍在裸拼 `"--session-scope", "smoke"` 字面量（回归形态）')

print(f"ALL PASS ({_ok} 断言)")
