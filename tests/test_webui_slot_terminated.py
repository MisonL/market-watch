#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""`terminated` 记录必须让面板说出"被信号终止"，而不是退回"没执行"。

## 为什么（2026-12-18 复审 P1）

`src/runlog.py` 加 `terminated` 时写的注释承诺"面板能看到「被终止」"。
实测**没兑现**，而且是**反向**兑现：面板的孤儿轮次判据是
`analyze 的 start 条数 > end 条数`（`webui.build_slots`），被杀轮次补写的
那条 terminated **end 记录把计数补平了** → `_orphan_start` 不再命中 →
归因从「该轮进程已启动但未正常结束（查 OOM/超时/kill）」退回
「该时段窗口内无执行记录」（查 launchd 没触发）。

也就是说：加了这条记录，排查方向反而被引到错误的分支上 ——
比不加更糟。注入"把 terminated 也算进 _n_end"后 `run_all.sh` 全绿，
因为没有任何测试用 terminated 记录跑过 `build_slots`。

本文件用真实 `build_slots` 跑三种数据：
  ① 只有 start（旧行为）        -> 「未正常结束」
  ② start + terminated（新行为）-> 「被信号终止」，且不得说"无执行记录"
  ③ start + 正常 ok end         -> 不该出现"未正常结束/被终止"字样
"""
import datetime as _dt
import json
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(_ROOT, "src")
_D = tempfile.mkdtemp(prefix="mw_slterm_")
os.environ["MW_DIR"] = _D
for _sub in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_D, _sub), exist_ok=True)
sys.path.insert(0, _SRC)

import webui

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


_DAY = _dt.date(2026, 12, 18)


class _FakeDate(_dt.date):
    @classmethod
    def today(cls):
        return _DAY


class _FakeDT(_dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return _dt.datetime(2026, 12, 18, 11, 0, 0)

    @classmethod
    def today(cls):
        return _dt.datetime(2026, 12, 18, 11, 0, 0)


def _slots_from(rows):
    """写一份 runs.jsonl（+ 空 pushes）后跑 build_slots。"""
    with open(webui.PUSHES, "w", encoding="utf-8") as f:
        f.close()
    with open(webui.RUNS, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    _rd, _rdt = _dt.date, _dt.datetime
    webui.datetime.date = _FakeDate
    webui.datetime.datetime = _FakeDT
    try:
        v = webui.build_slots("2026-12-18")
    finally:
        webui.datetime.date = _rd
        webui.datetime.datetime = _rdt
    return {r.get("key"): r for r in ((v or {}).get("slots") or [])}


def _st(t, phase, status, **kw):
    r = {"t": t, "ts": _dt.datetime.strptime(t, "%Y-%m-%d %H:%M:%S")
         .timestamp(), "script": "analyze", "phase": phase,
         "status": status}
    r.update(kw)
    return r


# ---------- ① 只有 start（回归基线：旧行为仍在） ----------
_rows1 = [_st("2026-12-18 09:25:01", "start", "ok")]
_m1 = _slots_from(_rows1).get("09:25") or {}
check(_m1.get("status") == "missed", f"① 仅 start 应为 missed，实得 {_m1}")
check("未正常结束" in str(_m1.get("reason") or ""),
      f"① 归因应为「未正常结束」，实得 {_m1.get('reason')!r}")

# ---------- ② start + terminated：这是本次的核心 ----------
_rows2 = [
    _st("2026-12-18 09:25:01", "start", "ok"),
    _st("2026-12-18 09:26:30", "end", "terminated", note="SIGTERM"),
]
_m2 = _slots_from(_rows2).get("09:25") or {}
check(_m2.get("status") == "missed",
      f"② 被终止的轮次没有推送，槽位仍应是 missed，实得 {_m2}")
_why2 = str(_m2.get("reason") or "")
check("终止" in _why2,
      f"② 归因必须点出「被信号终止」，实得 {_why2!r}")
check("无执行记录" not in _why2,
      f"② 不得退回「该时段窗口内无执行记录」（那会把人引向 launchd，"
      f"而真因是重启/超时被杀）：{_why2!r}")

# ---------- ③ start + 正常 end：不该冒出"被终止" ----------
_rows3 = [
    _st("2026-12-18 09:25:01", "start", "ok"),
    _st("2026-12-18 09:25:40", "end", "ok", slot="09:25"),
    _st("2026-12-18 10:00:01", "start", "ok"),
    _st("2026-12-18 10:00:39", "end", "terminated", note="SIGTERM"),
]
_m3 = _slots_from(_rows3)
_why3 = str((_m3.get("09:25") or {}).get("reason") or "")
check((_m3.get("09:25") or {}).get("status") != "missed"
      or ("终止" in _why3) is False,
      f"③ 正常完成的那轮不该被 10:00 的终止记录牵连：{_m3.get('09:25')}")

print(f"ALL PASS (槽位终止归因 {_ok} 个断言)")
