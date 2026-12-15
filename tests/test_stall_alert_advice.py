#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""停摆告警里的「该查什么」必须按**部署形态**给。

## 为什么值得单测

`_maybe_stall_alert()` 是"主链路已经不行了"时唯一会发出的告警。它的
**建议**一行原先写死：

    建议 查 `launchctl print gui/$(id -u)/com.mison.marketwatch` 与 `logs/watch.log` 末尾

而 2026-12-14 起生产在容器里，7 个 launchd label 全 disabled —— 照着这句
去 print/kickstart 一个不存在的 label，是把人引到死胡同（正是今天修的
`prod_root` 那类"迁完一个环境、整套指导仍是旧口径"的同一个坑）。

## 本文件锁住什么

- ① 容器形态：建议里出现 `docker logs`，且**不出现** `launchctl`
- ② 宿主形态：建议里仍有 `launchctl print`（那条路径对冷备/主站仍然对）
- ③ 告警本身照发（不能因为改文案把告警改没了）
- ④ 反面控制：把 `_in_container` 判据写死成 False，① 必须红
"""
import datetime
import json
import os
import sys
import tempfile
import time

_ROOT = tempfile.mkdtemp(prefix="mw_stall_")
os.environ["MW_DIR"] = _ROOT
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_ROOT, _d), exist_ok=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

# 告警正文里要读 webhook；给一个假地址（subprocess 被桩，绝不会真发）
with open(os.path.join(_ROOT, "conf", "config.json"), "w", encoding="utf-8") as f:
    json.dump({"webhook": "http://127.0.0.1:9/never-called"}, f)

import collect as C
import runlog as RL

_ok = 0


def check(cond, msg):
    global _ok
    if cond:
        _ok += 1
    else:
        print(f"  ❌ {msg}")
        sys.exit(1)


# ---- 固定"现在"= 交易日盘中，否则函数在盘外直接 return ----
_REAL_DT = datetime.datetime


class _FixedDT(_REAL_DT):
    @classmethod
    def now(cls, tz=None):
        return _REAL_DT(2026, 12, 15, 13, 45, 0)


datetime.datetime = _FixedDT

# ---- 心跳写成很旧（超阈值） ----
with open(RL.BEAT_FILE, "w", encoding="utf-8") as f:
    json.dump({"analyze": time.time() - 2000}, f)

# ---- 桩掉 curl：抓请求体，绝不真发 ----
_captured = {}


class _FakeProc:
    returncode = 0
    stdout = '{"errcode":0}'
    stderr = ""


def _fake_run(args, input=None, **kw):
    _captured["body"] = input
    return _FakeProc()


_orig_sub = C.M.subprocess
C.M.subprocess = type("S", (), {"run": staticmethod(_fake_run)})
_orig_td = C.M.is_trading_day
C.M.is_trading_day = lambda d=None, warn=True: True
_orig_in_container = C._in_container


def _run_once(container_flag):
    """跑一轮 `_maybe_stall_alert`，返回告警正文。"""
    _captured.clear()
    # 每次跑之前清掉按天去重，否则第二次会直接 return
    try:
        os.unlink(C.M.p_cache("stall_alert_date.json"))
    except Exception:
        pass
    C._in_container = lambda: container_flag
    C._maybe_stall_alert()
    return (_captured.get("body") or b"").decode("utf-8", "replace")


# ---------- ① 容器形态 ----------
_txt = _run_once(True)
check(bool(_txt), "① 告警没发出来（桩没拿到请求体）—— 文案改坏了告警本身")
check("docker logs" in _txt,
      f"① 容器形态的建议里应出现 docker logs，实际 {_txt[:400]!r}")
check("launchctl" not in _txt,
      f"① 容器形态的建议里**不该**出现 launchctl（那 label 是 disabled 的），"
      f"实际 {_txt[:400]!r}")

# ---------- ② 宿主形态 ----------
_txt2 = _run_once(False)
check(bool(_txt2), "② 宿主形态的告警没发出来")
check("launchctl print" in _txt2,
      f"② 宿主形态仍应给出 launchctl print（冷备/主站路径对），实际 {_txt2[:400]!r}")
check("docker logs" not in _txt2,
      f"② 宿主形态不该出现 docker logs，实际 {_txt2[:400]!r}")

# ---------- ③ 文案之外的东西不变 ----------
check("主链路疑似停摆" in _txt and "分钟没有过认领" in _txt,
      f"③ 告警主体（现象/影响）被改坏了：{_txt[:300]!r}")

# 恢复
C._in_container = _orig_in_container
C.M.subprocess = _orig_sub
C.M.is_trading_day = _orig_td
datetime.datetime = _REAL_DT

print(f"ALL PASS ({_ok} 断言)")