#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""容器部署的「生产根」判据 —— 一处迁移把 9 项检查同时变成瞎的。

## 为什么值得单测

2026-12-14 生产从 Mac 迁到 81.4 的容器（调度交给 `scheduler.py`、
`MW_DIR=/app`、conf/state/logs 由 compose 挂进去）。而"这是不是生产根"
的判据到处硬编码 `~/.market-watch` —— 容器里那个目录**不存在**，于是：

  · `[沙箱 webhook 隔离]` 报「读不到生产 config.json」→ 未验证
    （而容器里的变异沙箱恰恰**是从 /app/conf 拷的** config，最该防的
    那个场景反而成了盲区）
  · `[主链路存活]` 把生产自己判成「沙箱环境」→ 存活检查**一次都没真跑过**
  · `[调度方式]` / plist 对账 / HOT_TTL 间隔 / MW_AI_EFFORT 对账 → 恒"未验证"

`selfcheck.out` 于是恒定打出「9 项未验证」，数字一恒定就没有信号
（2026-12-15 我本人就因为这个数字去翻 selfcheck.out，把历史轮次的 ❌
读成了本轮的）。

## 本文件锁住什么

- ① `in_container()` 认 ENV 与运行时标记
- ② `prod_root()` 在容器里给 `/app`、宿主给 `~/.market-watch`、
  `MW_PROD_DIR` 可显式覆盖（容器里跑沙箱时用它指回真正的生产根）
- ③ `is_prod_root()` 与 `prod_root()` 同源（沙箱判据不再各写一份）
- ④ `_sched_watch_interval()` 真能给出 watch 的间隔（HOT_TTL 的容器真值源）
- ⑤ 「不适用」与「未验证」分开计数
- ⑥ **接线守卫**：selfcheck 里那两处生产参照必须走 `prod_root()`，
  不许回到硬编码 `~/.market-watch`
"""
import os
import re
import sys
import tempfile

_ROOT = tempfile.mkdtemp(prefix="mw_cprod_")
os.environ["MW_DIR"] = _ROOT
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_ROOT, _d), exist_ok=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

import paths
import selfcheck as S

_ok = 0


def check(cond, msg):
    global _ok
    if cond:
        _ok += 1
    else:
        print(f"  ❌ {msg}")
        sys.exit(1)


# ---------- ① in_container ----------
check(paths.in_container({"MW_CONTAINER": "1"}) is True,
      "① MW_CONTAINER=1 应判为容器")
check(paths.in_container({"MW_CONTAINER": "0"}) is False,
      "① MW_CONTAINER=0 不应判为容器")
# 宿主上（无 /.dockerenv、无 /run/.containerenv）必须为 False ——
# 否则宿主的 launchd 主站会被当成容器，那套判据整个反过来
check(paths.in_container({}) is False,
      "① 无标记文件的宿主环境不应判为容器")

# ---------- ② prod_root ----------
_host_expect = os.path.abspath(os.path.expanduser("~/.market-watch"))
check(os.path.normpath(paths.prod_root()) == os.path.normpath(_host_expect),
      f"② 宿主部署的生产根应为 {_host_expect}，实得 {paths.prod_root()}")

_fake = tempfile.mkdtemp(prefix="mw_fakeprod_")
_old = os.environ.get("MW_PROD_DIR")
try:
    os.environ["MW_PROD_DIR"] = _fake
    check(os.path.normpath(paths.prod_root()) == os.path.normpath(_fake),
          f"② MW_PROD_DIR 必须能覆盖生产根，实得 {paths.prod_root()}")
    # ③ 同源：is_prod_root 跟着 prod_root 走
    check(paths.is_prod_root(_fake) is True,
          "③ is_prod_root(prod_root()) 必须为真（否则沙箱判据失去意义）")
    check(paths.is_prod_root(_ROOT) is False,
          "③ 沙箱目录不得被判成生产根")

    # ④ 容器里的 watch 间隔必须真能取到（HOT_TTL 判据的真值源）
    _iv = S._sched_watch_interval()
    check(_iv == 300, f"④ scheduler 的 watch 间隔应为 300s，实得 {_iv!r}")
finally:
    if _old is None:
        os.environ.pop("MW_PROD_DIR", None)
    else:
        os.environ["MW_PROD_DIR"] = _old

# ---------- ⑤ 「不适用」独立计数 ----------
_u0, _a0 = S._unverified[0], S._na[0]
S._na_hit()
check(S._na[0] == _a0 + 1,
      f"⑤ _na_hit() 应让不适用计数 +1（{_a0} → {S._na[0]}）")
check(S._unverified[0] == _u0,
      "⑤ 「不适用」不得混进「未验证」—— 混在一起容器就恒定 9 项，信号归零")

# ---------- ⑥ 接线守卫：不许回到硬编码生产根 ----------
_with = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                          "src", "selfcheck.py"), encoding="utf-8").read()
check("_prod_dir = os.path.abspath(prod_root())" in _with,
      "⑥ [沙箱 webhook 隔离] 的生产参照必须走 prod_root()")
# ⚠️ 2026-12-16（复评 P2）：这一条原来是 grep 字面量 `_prod_live = ...`，
# 而真正要锁的是**语义**（MW_DIR 未设 = 生产，不是 cwd 拿去和生产根比）。
# 字面量断言在语义仍是错的时候照样绿 —— 换行为断言。
check("_sandbox_live = _sandbox_by_env(os.environ.get(\"MW_DIR\"))" in _with,
      "⑥ [主链路存活] 的沙箱判定必须走 _sandbox_by_env(MW_DIR)")
check(S._sandbox_by_env(None) is False,
      "⑥ 未设 MW_DIR = 本进程就在生产目录 → 不是沙箱（宿主 launchd 的 cwd 是 /，"
      "旧写法会判成沙箱、把生产停摆检查整条跳过）")
check(S._sandbox_by_env("") is False, "⑥ 空串同上（视同未设）")
# ⚠️ 必须**换掉 cwd** 才算数：宿主 launchd 的 cwd 是 `/`，而旧写法是
# `abspath(MW_DIR or "")` = cwd 再拿去和生产根比。不 chdir 的话，
# 旧语义和"未设即生产"在测试进程里恰好同值，这条用例就是假绿。
_cwd0 = os.getcwd()
try:
    os.chdir("/")
    check(S._sandbox_by_env(None) is False,
          "⑥ 未设 MW_DIR 且 cwd=/（launchd 实况）仍然是生产，不是沙箱")
finally:
    os.chdir(_cwd0)
check(S._sandbox_by_env("   ") is False, "⑥ 全空白同上")
check(S._sandbox_by_env(S.prod_root()) is False,
      "⑥ 指向生产根本身 → 不是沙箱（用 prod_root() 取，别用 S.DIR ——"
      " 本用例自己的 MW_DIR 就在临时目录里）")
check(S._sandbox_by_env("/tmp/mw_somewhere_else") is True,
      "⑥ 指向别的目录 → 是沙箱（手跑 MW_DIR=$(mktemp -d) 的情形）")
# ⚠️ 唯一允许出现的是「MW_DIR 未设时的兜底默认值」那一行
# （`DIR = os.environ.get("MW_DIR") or os.path.expanduser(...)`）——
# 那是"本机默认数据目录"，不是"生产根参照"。
_bad_root = [ln for ln in _with.splitlines()
             if 'expanduser("~/.market-watch")' in ln
             and 'os.environ.get("MW_DIR")' not in ln]
check(not _bad_root,
      f"⑥ selfcheck 里不许再有硬编码的生产根（只允许 MW_DIR 兜底那行）："
      f"{_bad_root}")
check("_sched_watch_interval()" in _with,
      "⑥ HOT_TTL 的间隔在容器形态下必须取 scheduler 的真值")
check("in_container()" in _with,
      "⑥ 容器形态必须被真正判进来（不是只写在注释里）")

print(f"ALL PASS ({_ok} 断言)")