#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""面板「总体状态」：容器部署下别再谎报「7 个任务全都没加载」。

## 为什么值得单测

2026-12-14 实盘：生产已经移到 81.4 的容器（调度交给 `scheduler.py`），
而面板仍按 launchd 口径渲染。容器里没有 launchd，`launchctl print` 一个
label 都查不到，于是「总体状态」把 7 格**全部**画成红色的「未加载 / —」——
同一时刻 `docker logs` 里每 5 分钟一条 `collect 启动 / watch 启动`。

更糟的是它把两种相反的情况画成同一屏：
  · 容器部署（环境不适用，程序健康）
  · 真的没人调度（一行推送都不会发）
selfcheck 在 2026-11-18 就用 `state/scheduler.pid` 修过这个坑，
面板这边一直没跟上。

## 本文件锁住什么

- 容器形态：`/api/summary` 带 `scheduler.mode=container` 且 alive 是真布尔；
  launchd 段每条 `applicable=False`（不适用，而不是"未加载"）
- launchd 形态：`scheduler.mode=launchd`、`alive=None`（不适用 ≠ 挂了）、
  每条 `applicable=True`
- **接线守卫**：前端必须真的读 `sum.scheduler` 并按 mode 分支 ——
  这一条是最容易漏的：本仓库已经有 5 次「机制加了没接线」的先例
  （`.chat-ungrounded` CSS、`.num-unverified` 死规则、`turns_truncated`
  只改类型、`_sector_meta` 只进面板、`source_stat.json` 只写不读）。
"""
import os
import re
import sys
import tempfile

_ROOT = tempfile.mkdtemp(prefix="mw_sched_ui_")
os.environ["MW_DIR"] = _ROOT
os.environ["MW_CONTAINER"] = "1"          # 先按生产形态导入
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_ROOT, _d), exist_ok=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

import webui

_ok = 0


def check(cond, msg):
    global _ok
    if cond:
        _ok += 1
    else:
        print(f"  ❌ {msg}")
        sys.exit(1)


def _clear_cache():
    try:
        webui._cache.clear()
    except Exception:
        pass


# ---------- ① 容器形态：launchd 段必须标"不适用" ----------
check(webui._IN_CONTAINER is True, "① MW_CONTAINER=1 时应判为容器形态")
lc = webui.launchd_info()
check(lc, "① 容器形态下仍应返回 job 列表（结构不变，只是标记不适用）")
check(all(v["applicable"] is False for v in lc.values()),
      f"① 容器形态每条都应 applicable=False，实得 "
      f"{ {k: v['applicable'] for k, v in lc.items()} }")
check(all(v["loaded"] is False for v in lc.values()),
      "① loaded 仍应是 False（没探测就别谎称加载）")

_s = webui.scheduler_info()
check(_s["mode"] == "container", f"① scheduler.mode 应为 container，实得 {_s}")
check(isinstance(_s["alive"], bool),
      f"① 容器形态 alive 必须是布尔（这是「有没有人调度」的唯一信号），实得 {_s}")
check("pid" in _s, f"① 要能看出声明的 pid，实得 {_s}")

# ---------- ② /api/summary 与 /api/launchd 都要带上 scheduler ----------
_sum = webui.api("/api/summary", {})
check("scheduler" in _sum, "② /api/summary 必须带 scheduler 字段")
check(_sum["scheduler"]["mode"] == "container",
      f"② /api/summary 的 scheduler.mode 应为 container，实得 {_sum.get('scheduler')}")
check(all(j["applicable"] is False for j in _sum["launchd"]),
      "② /api/summary 的 launchd 段每条都应 applicable=False")
_lcapi = webui.api("/api/launchd", {})
check("scheduler" in _lcapi, "② /api/launchd 也必须带 scheduler（前端两个端点都在打）")

# ---------- ③ launchd 形态：不适用 ≠ 挂了 ----------
_clear_cache()
webui._IN_CONTAINER = False
lc2 = webui.launchd_info()
check(all(v["applicable"] is True for v in lc2.values()),
      "③ launchd 形态每条都应 applicable=True")
_s2 = webui.scheduler_info()
check(_s2["mode"] == "launchd", f"③ scheduler.mode 应为 launchd，实得 {_s2}")
check(_s2["alive"] is None,
      f"③ launchd 形态 alive 必须是 None（不适用），不能报 False（那会被画成挂了），"
      f"实得 {_s2}")
webui._IN_CONTAINER = True
_clear_cache()

# ---------- ④ 接线守卫：前端真的按 mode 分支了吗 ----------
_check_src = ""
for _f in ("webui.py",):
    _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", _f)
    with open(_p, encoding="utf-8") as _fh:
        _check_src += _fh.read()

check("sum.scheduler" in _check_src,
      "④ 前端必须从 /api/summary 读 scheduler（否则后端改了也没人消费）")
check('sched.mode === "container"' in _check_src,
      "④ 前端必须按 mode 分支，容器形态走 scheduler 口径")
check("容器调度（scheduler.py）" in _check_src,
      "④ 前端要有一条属于容器调度的渲染文案")
# 关键：容器分支里绝不能出现「未加载」——那正是这次要消灭的读数错
_m = re.search(r'if\(sched\.mode === "container"\)\{(.*?)\n  \} else \{',
               _check_src, re.S)
check(_m is not None, "④ 找不到容器分支的 if/else 结构（渲染被改坏了？）")
check("未加载" not in _m.group(1),
      "④ 容器分支里不许出现「未加载」（那是 launchd 口径的读数）")
check("没有任何东西会触发采集与推送" in _m.group(1),
      "④ 调度器真挂掉时要说清后果，不能只画个红点")

print(f"ALL PASS ({_ok} 断言)")
