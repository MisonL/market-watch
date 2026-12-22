"""冷备角色判据：`state/STANDBY` 的存在/内容决定 7 项降级，且**不能吞生产告警**。

`[实测]` 2026-12-22 在 Mac 上手工跑了一轮冷备演练：`RESULT rc=1 fails=16`，
其中 `❌ 槽位漏投（滚动 24h 窗）… 读者没收到这几条` 是**假告警**（读者收到了，
是 81.4 的容器推的；本机账本停在 12-14）。而同一轮里那条**真**缺陷
（`AI 驱动=sdk 但解释器 import 不了 claude_agent_sdk`）被淹在 16 条噪音里。
全红的自检等于没有自检，所以加了角色声明：标了冷备 → 因角色必然红的判据记
「不适用」；没标 → 一切照旧。

契约（都是行为级，不看源码字符串）：
  ① 无标记 → `_standby_gate` 返回 False（**这条最重要**：生产容器里没有标记，
     任何告警都不许被它吞掉）；
  ② 有标记 → 返回 True、打印 ℹ️、且每段只计一次「不适用」；
  ③ 标记的 mtime 参与天数计算（新鲜/陈旧可区分）；
  ④ 账本里今日 `ok:true` 计数正确；非 JSON 行、别的日期、`ok:false` 不计；
  ⑤ 账本读不到 → 返回 None（判「矛盾」要保守，宁可不说，不可乱说）；
  ⑥ 7 个降级点确实接了线（漏接线 = 该段仍然红）。
"""
import io
import os
import sys
import tempfile
import time

S = tempfile.mkdtemp(prefix="mw-standby-")
os.makedirs(os.path.join(S, "state", "history"), exist_ok=True)
os.makedirs(os.path.join(S, "conf"), exist_ok=True)
os.environ["MW_DIR"] = S
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "src"))
import selfcheck as SC  # noqa: E402

bad = 0


def check(cond, msg):
    global bad
    if not cond:
        bad += 1
        print(f"  ❌ {msg}")


def _mk_marker(age_s=0):
    p = os.path.join(S, "state", "STANDBY")
    with open(p, "w", encoding="utf-8") as f:
        f.write("cold standby since 2026-12-14; producer = 172.16.81.4 container\n")
    _t = time.time() - age_s
    os.utime(p, (_t, _t))
    return p


# ── ① 无标记时绝不降级（生产侧安全线）──
assert not os.path.exists(os.path.join(S, "state", "STANDBY"))
_buf = io.StringIO()
_real = sys.stdout
sys.stdout = _buf
try:
    _r1 = SC._standby_gate("投递结果", "测试用")
finally:
    sys.stdout = _real
check(_r1 is False, "没有 state/STANDBY 却返回 True —— 会吞掉生产侧告警")
check(_buf.getvalue() == "", f"未标记时不该打印任何东西，实际 {_buf.getvalue()!r}")
check(SC._standby_info()[0] is False, "_standby_info 在缺标记时不该为真")

# ── ② 有标记时降级、打印、na 每段只计一次 ──
_mk_marker(age_s=86400 * 3)
_na0 = SC._na[0]
_buf = io.StringIO()
sys.stdout = _buf
try:
    _r2 = SC._standby_gate("投递结果", "3 条投递判据")
    _r3 = SC._standby_gate("投递结果", "重复的同一段")
    _r4 = SC._standby_gate("预热任务", "另一段")
finally:
    sys.stdout = _real
check((_r2, _r3, _r4) == (True, True, True), "标记存在时三条都应降级")
_out = _buf.getvalue()
check(_out.count("本机为冷备") == 3, f"三次调用应有三条 ℹ️：{_out!r}")
check("ℹ️" in _out, "降级输出必须是 ℹ️（不能伪装成 ✅ 通过）")
check(SC._na[0] - _na0 == 2,
      f"「不适用」应按段计数（期望 2，实际 {SC._na[0] - _na0}）"
      "—— 同一件事不该把 na 数字吹大，否则信号又被淹")

# ── ③ mtime 参与新鲜度 ──
_mk_marker(age_s=86400 * 10)
_on, _age = SC._standby_info()
check(_on is True and 9.5 < _age < 10.5, f"标记年龄算错：{_age!r}")

# ── ④ 今日推送计数 ──
_day = "2026-12-22"
_ledger = os.path.join(S, "state", "history", "pushes.jsonl")
with open(_ledger, "w", encoding="utf-8") as f:
    f.write('{"t":"%s 09:25:01","slot":"09:25","ok":true}\n' % _day)
    f.write('{"t":"%s 10:00:02","slot":"10:00","ok":false}\n' % _day)
    f.write('{"t":"2026-12-14 15:02:54","slot":"15:00","ok":true}\n')
    f.write("not-json\n")
    f.write("\n")
    f.write('{"t":"%s 11:30:00","slot":"11:30","ok":true}\n' % _day)
check(SC._standby_push_today_count(day=_day) == 2,
      "今日成功推送应为 2（ok:false / 别的日期 / 脏行都不算）")

# 标着冷备却真在推 → [部署角色] 必须置红；这里核的是**取值**（打印在 main 里）
check(SC._standby_push_today_count(day="2026-12-14") == 1,
      "按日过滤失效（12-14 应有 1 条）")

# ── ⑤ 账本缺失 → None（保守，不据此判矛盾）──
os.remove(_ledger)
check(SC._standby_push_today_count(day=_day) is None,
      "账本读不到时不该返回 0 —— 返回 0 会把「读不到」说成「没有矛盾」")

# ── ⑥ 接线：7 个降级点必须都调用 `_standby_gate` ──
_src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "..", "src", "selfcheck.py"), encoding="utf-8").read()
_n = _src.count("_standby_gate(")
check(_n >= 8, f"_standby_gate 调用点只有 {_n}（1 处定义 + 7 处降级 = 至少 8）")
for _sec in ("定时任务", "WebUI 应答", "投递结果", "自检漏跑", "调研 Agent",
             "采集新鲜度", "预热任务"):
    check(f'"{_sec}"' in _src or f'"{_sec}",' in _src.replace("（", "("),
          f"段名 {_sec} 没出现在任何降级调用里（那段仍然会假红）")
check("_SB_COUNTED" in _src, "按段去重的计数器没接上（na 会被吹大）")

assert bad == 0, f"{bad} 处不符合预期"
print("ALL PASS (冷备降级行为：未标记不吞告警；标记后按段计 na；年龄与推送计数；"
      "账本缺失保守返回 None；7 段已接线)")
