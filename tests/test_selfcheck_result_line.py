#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""selfcheck 的单行机读结论 `RESULT rc=… fails=… unverified=… at=…`。

## 为什么值得单测

`selfcheck.out` 是**追加**的累积文件：容器里同一个文件躺着 12 轮
（12-08 → 12-15）。直接 `grep ❌ logs/selfcheck.out` 会把**历史轮次**的失败
当成本轮的 —— 2026-12-15 10:20 我就这么读错过：把 12-09 那轮的
「调研 Agent 记录停留在 2026-12-08」当成 10:02:35 那轮的结论去汇报，
而 10:02 那轮 `[调研 Agent]` 实际是 ✅（`记录日 2026-12-14 已跑 rc=0 并已推送`）。

`总体: …` 结论行与轮次头 `=== 盯盘系统自检 · <ts> ===` 之间隔着几百行，
归属靠肉眼/正则都抓不住。`RESULT` 行把「本轮的 rc / ❌ 数 / 未验证数 /
时刻」绑成一行：`grep '^RESULT ' logs/selfcheck.out | tail -1` 即当前状态。

## 本文件锁住什么

- ① 纯函数格式：字段名/顺序/类型稳定，一行、无换行、能被正则解析
- ② rc 取值 0/1/2 都如实写进去（2 = 自检自身崩了，不能在这一行里"消失"）
- ③ **接线守卫**：`main()` 里真的打印它（正常返回路径 + 崩溃路径各一处），
  且正常路径的打印在 `_main(ok_all)` 与"补打 ❌"分支**之后**（计数才对）
- ④ 反面控制：把打印删掉 / 挪到 `_main` 之前，本用例必须变红
"""
import inspect
import os
import re
import sys
import tempfile

_ROOT = tempfile.mkdtemp(prefix="mw_schk_res_")
os.environ["MW_DIR"] = _ROOT
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_ROOT, _d), exist_ok=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

import selfcheck as S

_ok = 0


def check(cond, msg):
    global _ok
    if cond:
        _ok += 1
    else:
        print(f"  ❌ {msg}")
        sys.exit(1)


_FMT = re.compile(r"^RESULT rc=(0|1|2) fails=(\d+) unverified=(\d+) "
                  r"na=(\d+) at=(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})$")

# ---------- ① 纯函数格式 ----------
for _rc, _err, _unv in ((0, 0, 0), (0, 0, 9), (1, 3, 0), (1, 2, 5), (2, 0, 0)):
    _line = S._result_line(_rc, _err, _unv, ts="2026-12-15 10:02:35", n_na=2)
    check("\n" not in _line, f"① RESULT 行必须单行，实际 {_line!r}")
    _m = _FMT.match(_line)
    check(_m is not None, f"① 格式不符（字段名/顺序/类型要稳定）：{_line!r}")
    check(_m.group(1) == str(_rc) and _m.group(2) == str(_err)
          and _m.group(3) == str(_unv),
          f"① 字段值写错：期望 rc={_rc} fails={_err} unverified={_unv}，"
          f"实际 {_line!r}")
    check(_m.group(5) == "2026-12-15 10:02:35", f"① 时刻没写对：{_line!r}")

# 默认时刻：不传 ts 时自己取当前时间（格式仍须匹配）
_m0 = _FMT.match(S._result_line(0, 0, 0))
check(_m0 is not None, f"① 不传 ts 时格式也要合法：{S._result_line(0, 0, 0)!r}")

# ---------- ② rc=2 不能在这一行里消失 ----------
check(S._result_line(2, 0, 0, ts="2026-12-15 10:02:35").startswith("RESULT rc=2 "),
      "② 自检自身崩溃（rc=2）必须如实写进 RESULT 行")

# ---------- ③ 接线守卫：main() 真的打印它了吗 ----------
_src = inspect.getsource(S.main)
check("print(_result_line(_rc, _cout.n_err, _unverified[0], n_na=_na[0]))" in _src,
      "③ main() 的正常返回路径没有打印 RESULT 行 —— 机制加了没接线")
check("_result_line(2," in _src,
      "③ main() 的崩溃路径（rc=2）也要留 RESULT 行，否则那一轮在 grep 里是空白")
# 位置：必须在 `_main(ok_all)` 之后、在"补打 ❌"分支之后
_i_main = _src.find("_rc = _main(ok_all)")
_i_fix = _src.find("if _rc == 1 and _cout.n_err == 0:")
_i_res = _src.find("print(_result_line(_rc, _cout.n_err, _unverified[0], n_na=_na[0]))")
check(_i_main != -1 and _i_fix != -1 and _i_res != -1,
      "③ 找不齐 main() 里的三个锚点（_main 调用 / 补打 ❌ 分支 / RESULT 打印）")
check(_i_res > _i_fix > _i_main,
      "③ RESULT 行必须在 _main() 与「补打 ❌」分支**之后**打印 —— "
      "提前打会让 fails 计数漏掉补打的 ❌")

# ④ 反面控制：把打印删掉，③ 的断言必须变红
#    （本用例不自动执行注入，按仓库惯例由提交时的注入验证覆盖：
#      删掉 print(_result_line(...)) -> ③ 失败；
#      把它挪到 _main(ok_all) 之前 -> 「位置」断言失败。）

print(f"ALL PASS ({_ok} 断言)")
