"""成分股缓存「维护失效」判据（`_members_freshness_verdict`）的行为契约。

背景（2026-12-08 生产告警假红）：自检 [成分股缓存] 原判据「最新一份
>3 天 ⇒ 预热任务可能失效」把正常的 **7 天 TTL 锯齿**当成故障 ——
`hot.members()` 对 TTL 内的缓存直接命中、不重拉不重写，warm 每日跑
但只在缺失/临近 TTL 时才真正发请求（`tools/warm_members.py` 文档写明
「5 天内不必为空打一轮」）。`[实测]` 12-08 09:06：1047/1063 个文件停在
12-03（全部在 TTL 内）、[预热任务] 当晨 rc=0 成功，而自检报 ❌
「最新一份已是 3.0 天前」并把 rc 抬成 1、推了告警。

契约（详见函数 docstring）：
  · empty   = 0 个文件 → 可行动故障（空缓存 = 预热从未成功/目录被清）
  · dead    = 最新 > TTL+1 天宽限 且 期间过了 ≥1 个交易日 → 预热实际失效
  · partial = 过半过期但最新在宽限内 → 退化状态（记未验证，不置红）
  · ok      = 其余（含锯齿内的正常 mtime、长假边界、脏输入）
"""
import os, sys, tempfile, atexit, shutil

if "MW_DIR" not in os.environ:
    _td = tempfile.mkdtemp(prefix="mw_t_")
    os.environ["MW_DIR"] = _td
    atexit.register(shutil.rmtree, _td, ignore_errors=True)

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))

import selfcheck as SF

_TTL = 7 * 86400
_n = 0
def check(cond, msg):
    global _n
    _n += 1
    if not cond:
        raise AssertionError(f"[{_n}] {msg}")
    print(f"PASS {_n} {msg}")

V = SF._members_freshness_verdict

# ---------- ① 12-08 生产实测：3.0 天是健康锯齿，不是故障 ----------
check(V(1063, 0, 3.03 * 86400, _TTL, 1) == "ok",
      "生产实测（最新 3.03 天、TTL 7 天）必须是 ok —— 旧「>3 天」规则"
      "正是对同一个值报 ❌，假红的直接来源")
check((3.03 * 86400) > 3 * 86400,
      "已知答案锚：该实测值确实会触发旧 3 天规则（修的是判据口径，不是数据）")
check(V(1000, 0, 6.9 * 86400, _TTL, 1) == "ok",
      "锯齿高点 6.9 天（TTL 内）仍 ok —— 健康系统 mtime 可合法接近 7 天")

# ---------- ② dead：连 TTL 到期重拉都没发生 ----------
check(V(1000, 1000, 8.2 * 86400, _TTL, 1) == "dead",
      "最新 8.2 天（> TTL+1）且过了交易日 → dead（置红）")
check(V(1000, 1000, 8.0 * 86400, _TTL, 1) == "ok" or
      V(1000, 1000, 8.0 * 86400, _TTL, 1) == "partial",
      "边界：恰好 TTL+1 天不落 dead（判据是严格大于）")
check(V(1000, 1000, 9 * 86400, _TTL, 0) == "partial",
      "长假边界：超 TTL 但 0 个交易日（无从重拉）不落 dead")

# ---------- ③ partial：过半过期但最新在宽限内 ----------
check(V(1000, 900, 7.5 * 86400, _TTL, 2) == "partial",
      "过半过期、最新 7.5 天（宽限内）→ partial（退化提示，不置红）")
check(V(1000, 400, 1 * 86400, _TTL, 1) == "ok",
      "未过半过期 → ok（少量到期文件由运行轮按需重拉）")

# ---------- ④ empty 与脏输入 ----------
check(V(0, 0, None, _TTL, 0) == "empty",
      "空缓存 → empty（可行动故障，置红）")
check(V(None, "x", "y", "z", None) == "ok",
      "脏输入一律 ok（判不了就不报，宁可漏判也不误报）")
check(V(100, 0, "y", _TTL, 1) == "ok",
      "newest_age 非数值按「无法判定」处理，不落 dead")

# ---------- ⑥ 空缓存归因：有完成记录才置红（2026-12-08 Docker 首跑）----------
# 容器/全新部署里 warm 与自检同为 RunAtLoad，首轮自检先到是常态 ——
# 无预热完成记录的空缓存必须是 fresh（未验证），不能报 ❌。
E = SF._empty_cache_verdict
check(E(None) == "fresh",
      "无预热完成记录（首轮 warm 还在跑）→ fresh，不制造首日假红")
check(E("坏形状") == "fresh", "状态文件坏形状按「无记录」处理 → fresh")
check(E(SF._WARM_STATUS_CORRUPT) == "fault",
      "状态文件损坏/不可读（曾跑过、状态丢了）→ fault，不静默成「还没跑过」")
check(E({}) == "fault",
      "有记录（哪怕缺字段）却缓存为空 → fault（warm 假成功/目录被清）")
check(E({"ts": 1.0, "rc": 0}) == "fault",
      "生产形态：rc=0 的完成记录 + 空缓存 = 真故障，仍置红")
# 旧版无代理退出（rc=2、reason="proxy not configured"）是已废弃的部署
# 形态（2026-12-23 起无代理也走免费/直连预热，这条旧状态只在升级窗口
# 里出现）：空缓存不能天天报红。缓存是否失效仍由 TTL/过期判据兜底。
check(E({"ts": 1.0, "rc": 2, "reason": "proxy not configured"})
      == "unprovisioned",
      "未配置代理导致的空缓存 → unprovisioned（ℹ️），配代理后自动恢复")
check(E({"ts": 1.0, "rc": 2, "reason": "proxy-down"}) == "fault",
      "代理配了但坏了（reason 不是 proxy not configured）→ 仍置红")

# ---------- ⑤ 接线：判据真的接进了 [成分股缓存] ----------
_src = open(os.path.join(ROOT, "src", "selfcheck.py"), encoding="utf-8").read()
check("_members_freshness_verdict(" in _src and _src.count(
          "_members_freshness_verdict") >= 2,
      "selfcheck.py 里判据有调用点（定义之外 ≥1 处）")
check("_empty_cache_verdict(" in _src and _src.count(
          "_empty_cache_verdict") >= 2,
      "空缓存归因有调用点（定义之外 ≥1 处）")
check("3 * 86400" not in _src.split("[成分股缓存]")[1].split("[成分股缓存判据]")[0],
      "[成分股缓存] 段内不得再有「3 天」阈值驱动判红（旧口径已移除）")

print(f"\nALL PASS ({_n} 断言)")
