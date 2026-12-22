"""AI 会话原文保留期：该删的删、账本在用的永不删、别的目录一个都不碰。

`[实测]` 生产容器 `state/claude/projects` 14M + `state/claude-agent/projects`
8.6M，每交易日固定 +1.3~1.4MB（12-16/17/21/22 当日会话分别是
1.42M/1.42M/1.32M/1.35M），项目里**从来没有保留期** —— 一年 400~500MB，
且跟着 state 卷走，容器重建也不清。

`marketlib.prune_ai_sessions()` 的四条硬约束（逐条钉住）：
  ① 超过保留期（mtime）的会话 `.jsonl` 删掉；
  ② 账本 `ai_session*.json` 里在用的 session_id **永不删**（哪怕很旧）；
  ③ 只进 `claude*/projects/**`，`claude/backups`、`claude/sessions` 等
     同名 `.jsonl` 一律不碰；
  ④ 单个文件出错（权限等）只记日志、不抛给调用方，且幂等。
"""
import json
import os
import sys
import tempfile
import time

S = tempfile.mkdtemp(prefix="mw_prune_")
for sub in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(S, sub), exist_ok=True)
os.environ["MW_DIR"] = S
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
import marketlib as M  # noqa: E402

bad = 0


def check(cond, msg):
    global bad
    if not cond:
        bad += 1
        print(f"  ❌ {msg}")


ST = os.path.join(S, "state")        # prune 的根是 state 目录本身


def _mk(rel, name, age_days, size=2048):
    p = os.path.join(ST, rel, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write("x" * size)
    t = time.time() - age_days * 86400
    os.utime(p, (t, t))
    return p


# ① 过期删、未过期留
old = _mk("claude/projects/-home-mw", "OLDSESSION.jsonl", M.AI_SESSION_KEEP_DAYS + 2)
fresh = _mk("claude/projects/-home-mw", "FRESHSESSION.jsonl", 1)
# ② 账本在用（跨日没换 id 的形态）：30 天也必须留
ledger = _mk("claude/projects/-home-mw", "LEDGERED.jsonl", 30)
# 其它 scope 的账本
other = _mk("claude-agent/projects/-home-mw", "AGENTSESS.jsonl", 20)
agent_ledgered = _mk("claude-agent/projects/-home-mw", "AGENTCUR.jsonl", 40)
# ③ 同名目录但不该碰：backups / sessions / 非 projects 子树
keep_outside = _mk("claude/backups", "OLDSESSION.jsonl", 99)
keep_sessions = _mk("claude/sessions", "OLDSESSION.jsonl", 99)
keep_other_ext = _mk("claude/projects/-home-mw", "notes.txt", 99)

with open(os.path.join(ST, "ai_session.json"), "w", encoding="utf-8") as f:
    json.dump({"date": "2026-12-22", "session_id": "LEDGERED"}, f)
with open(os.path.join(ST, "ai_session_smoke.json"), "w", encoding="utf-8") as f:
    json.dump({"date": "2026-12-22", "session_id": "AGENTCUR"}, f)

n, b = M.prune_ai_sessions(state_dir=ST)
check(os.path.exists(fresh), "未过保留期的会话被误删")
check(not os.path.exists(old), "过期会话没删")
check(not os.path.exists(other), "claude-agent 下的过期会话没删（只清了 claude）")
check(os.path.exists(ledger), "账本在用的 session_id 被删（resume 会当场失效）")
check(os.path.exists(agent_ledgered), "另一 scope 账本（ai_session_smoke.json）没被认成在用")
check(os.path.exists(keep_outside), "claude/backups 被越界删除")
check(os.path.exists(keep_sessions), "claude/sessions 被越界删除")
check(os.path.exists(keep_other_ext), "非 .jsonl 文件被删")
check(n == 2 and b == 2 * 2048, f"返回值不对: {(n, b)}")

# ④ 幂等：再跑一次什么都不删
n2, b2 = M.prune_ai_sessions(state_dir=ST)
check((n2, b2) == (0, 0), f"不幂等：第二次又删了 {(n2, b2)}")

# ④b 账本坏了（非 JSON / 缺 session_id）不能导致误删或抛错
with open(os.path.join(ST, "ai_session.json"), "w", encoding="utf-8") as f:
    f.write("{not json")
n3, _ = M.prune_ai_sessions(state_dir=ST)
check(n3 == 0, f"账本损坏时行为异常：又删了 {n3} 个")

# ④c 没有 state/账本目录也不该抛
empty = tempfile.mkdtemp(prefix="mw_prune_empty_")
check(M.prune_ai_sessions(state_dir=empty) == (0, 0), "空目录应当 (0,0)")

# ④d 单个文件删不掉（权限）只跳过、不抛
locked_dir = os.path.join(ST, "claude", "projects", "-home-mw", "locked")
os.makedirs(locked_dir, exist_ok=True)
locked = os.path.join(locked_dir, "STILL.jsonl")
with open(locked, "w", encoding="utf-8") as f:
    f.write("y" * 10)
os.utime(locked, (time.time() - 99 * 86400, time.time() - 99 * 86400))
os.chmod(locked_dir, 0o500)
try:
    M.prune_ai_sessions(state_dir=ST)          # 不得抛
    check(os.path.exists(locked), "只读目录里的文件被删了（不可能，说明删错目标）")
except OSError as e:
    check(False, f"清理把 OSError 抛给了调用方：{e!r}")
finally:
    os.chmod(locked_dir, 0o700)

assert bad == 0, f"{bad} 处不符合预期"
print("ALL PASS (过期删/账本保护/不越界/幂等/坏账本/权限失败不抛)")
