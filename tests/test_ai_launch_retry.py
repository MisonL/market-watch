"""AI 本地启动失败（Popen 抛异常）是**瞬时**故障，必须重试一次再放弃。

`[生产实测]` 2026-11-10 11:32:02，claude 正在被自动更新（包目录
11:31 刚重建），那一刻：

    Popen 失败: [Errno 8] Exec format error: '.../bin/claude'

而同一路径在 11:32:30 就能正常执行 `--version`（2.1.322）。也就是说这是一个
**几十秒的窗口**，却让那一轮直接 `return ""` 退兜底模板 ——
`analyze.py:4276-4278` 的启动失败分支只记日志、**不重试**。

对比：空输出、卡死都有各自的重试/熔断路径，唯独"本地起不来"这条
（进程还没跑起来）零重试。

契约：启动失败后短暂等待再试一次；成功则正常返回正文。
不写熔断（这不是通道故障），重试仍失败才放弃。
"""
import json
import os
import subprocess
import sys
import tempfile
from unittest.mock import patch

_old = os.environ.get("MW_DIR")
os.environ["MW_DIR"] = tempfile.mkdtemp(prefix="mw_exec_")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
import analyze as A

_OK = json.dumps({"type": "assistant",
                  "message": {"content": [{"type": "text", "text": "可用正文OK"}]}})

bad = 0


def check(cond, msg):
    global bad
    if not cond:
        bad += 1
        print(f"  ❌ {msg}")


def _no_breaker(path):
    """熔断文件不存在，或已写成 until=0（清除态）—— 都算「没被当通道故障」。"""
    if not os.path.exists(path):
        return True
    try:
        return float(json.load(open(path, encoding="utf-8")).get("until", 0)) <= 0
    except Exception:
        return False


calls = {"n": 0}
# ⚠️ 2026-11-17（测试提速）：`ai_analyze()` 在启动失败后**真的**
# `time.sleep(2)` 再重试（analyze.py:4800），本文件两个场景各走一次 =
# 固定白等 4 秒，占本测试 4.5s 的九成。
# 这里把 sleep **记下来但不真等**：等待时长本身是契约的一部分
# （「2 秒后重试一次」），所以**断言它确实是 2**，而不是简单跳过。
sleeps = []


def _fake_sleep(sec):
    sleeps.append(sec)


def _wd(*a, **k):
    """第一次模拟 Popen 起不来，第二次正常。"""
    calls["n"] += 1
    if calls["n"] == 1:
        # 与 marketlib 真实包装一致：Popen 异常 -> (None, "", "Popen 失败: ...", False)
        return (None, "", "Popen 失败: [Errno 8] Exec format error: "
                          "'/Users/x/.nvm/versions/node/v24.22.1/bin/claude'", False)
    return (0, _OK + "\n", "", False)


# ⚠️ 桩墙钟（2026-12-07 S2 P2）：普通槽位纳入失效收缩后，slot="11:30"
# 在每天 11:59:35–11:59:40 的收缩带里会把重试压到 <5s 而跳过，本文件
# 三处断言会出现约 4 秒的每日假红窗口。固定 11:30:00（余量充足）。
with patch.object(A.M, "claude_bin", return_value=("/bin/true", None)), \
     patch.object(A.time, "localtime",
                  return_value=A.time.struct_time(
                      (2026, 12, 4, 11, 30, 0, 4, 338, 0))), \
     patch.object(A.M, "run_with_idle_watchdog", side_effect=_wd), \
     patch.object(A.time, "sleep", side_effect=_fake_sleep), \
     patch.object(A.M, "_AI_FAIL_FILE", os.path.join(os.environ["MW_DIR"], "f.json")):
    A._ROUND_AI_MS[:] = []
    sleeps.clear()
    out = A.ai_analyze("事实", [], "", slot="11:30")
    check(calls["n"] >= 2, f"启动失败后没有重试（只调用了 {calls['n']} 次）")
    # 等待时长是契约：写死 2 秒，别让它被悄悄改成 0 或 30
    check(sleeps == [2], f"重试前的等待应为 [2]，实际 {sleeps}")
    check("可用正文OK" in out, f"重试成功却没拿到正文，实际 {out!r}")
    check(not os.path.exists(A.M._AI_FAIL_FILE)
          or _no_breaker(A.M._AI_FAIL_FILE), "启动失败被写成了通道熔断")

# 连续失败 → 放弃但不熔断
calls["n"] = 0
with patch.object(A.M, "claude_bin", return_value=("/bin/true", None)), \
     patch.object(A.time, "localtime",
                  return_value=A.time.struct_time(
                      (2026, 12, 4, 11, 30, 0, 4, 338, 0))), \
     patch.object(A.M, "run_with_idle_watchdog",
                  return_value=(None, "", "Popen 失败: [Errno 8] Exec format error", False)), \
     patch.object(A.time, "sleep", side_effect=_fake_sleep), \
     patch.object(A.M, "_AI_FAIL_FILE", os.path.join(os.environ["MW_DIR"], "f2.json")):
    A._ROUND_AI_MS[:] = []
    sleeps.clear()
    out2 = A.ai_analyze("事实", [], "", slot="11:30")
    check(out2 == "", f"一直起不来应返回空串，实际 {out2!r}")
    check(not os.path.exists(A.M._AI_FAIL_FILE), "持续启动失败被写成了通道熔断")

# 重试返回错误正文（非 Popen 失败）→ 必须走 is-error 熔断，不能当产出
calls["n"] = 0


def _wd_err(*a, **k):
    calls["n"] += 1
    if calls["n"] == 1:
        return (None, "", "Popen 失败: Exec format error", False)
    return (0, "API Error: insufficient quota for this token", "", False)


with patch.object(A.M, "claude_bin", return_value=("/bin/true", None)), \
     patch.object(A.time, "localtime",
                  return_value=A.time.struct_time(
                      (2026, 12, 4, 11, 30, 0, 4, 338, 0))), \
     patch.object(A.M, "run_with_idle_watchdog", side_effect=_wd_err), \
     patch.object(A.time, "sleep", side_effect=_fake_sleep), \
     patch.object(A.M, "_AI_FAIL_FILE", os.path.join(os.environ["MW_DIR"], "f3.json")):
    A._ROUND_AI_MS[:] = []
    out3 = A.ai_analyze("事实", [], "", slot="11:30")
    check(out3 == "", f"重试返回 API Error 却被当正文采用: {out3!r}")
    check(not _no_breaker(A.M._AI_FAIL_FILE),
          "重试返回 API Error 没有写熔断 —— 持续配额错误会每轮照烧两次")


# 槽位收缩带里的启动重试被 <5s 守卫跳过 → 归因必须记 budget、不写熔断
# （2026-12-07 S2 P3-1）：11:59:36 起跑首调 cap 只有 4s，首调 Popen 失败
# 后重试再被墙钟收缩到 2s，`_invoke` 直接跳过返回 budget-exhausted 标记。
# 若不消费该标记，会落进通用分支记 budget-skip 并熔断 10 分钟。
calls["n"] = 0


def _wd_fail(*a, **k):
    calls["n"] += 1
    return (None, "", "Popen 失败: Exec format error", False)


with patch.object(A.M, "claude_bin", return_value=("/bin/true", None)), \
     patch.object(A.time, "localtime",
                  return_value=A.time.struct_time(
                      (2026, 12, 4, 11, 59, 36, 4, 338, 0))), \
     patch.object(A.M, "run_with_idle_watchdog", side_effect=_wd_fail), \
     patch.object(A.time, "sleep", side_effect=_fake_sleep), \
     patch.object(A.M, "_AI_FAIL_FILE", os.path.join(os.environ["MW_DIR"], "f4.json")):
    A._ROUND_AI_MS[:] = []
    A._ROUND_AI_STALL.clear()
    out4 = A.ai_analyze("事实", [], "", slot="11:30")
    check(out4 == "", f"收缩带重试被跳过后应返回空串，实际 {out4!r}")
    check(calls["n"] == 1,
          f"收缩带里重试仍被发起（看门狗被调 {calls['n']} 次）—— <5s 守卫失效")
    check(A._ROUND_AI_STALL == ["budget"],
          f"收缩带重试跳过的归因应为 ['budget']，实际 {A._ROUND_AI_STALL!r}"
          f"（budget-skip = 标记没被 launch-retry 分支消费）")
    check(not os.path.exists(A.M._AI_FAIL_FILE),
          "收缩带重试跳过被写成了通道熔断 —— 预算跳过不是故障")
    A._ROUND_AI_STALL.clear()

assert bad == 0, f"{bad} 处不符合预期"
print("ALL PASS (启动失败会重试；成功取到正文；不误写熔断；收缩带跳过归因 budget)")
