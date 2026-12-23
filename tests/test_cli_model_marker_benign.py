"""CLI 的「标题小模型自报」噪声 ≠ 模型名被拒（AI 归因不能拿它当证据）。

`[实测]` 2026-12-22 在 2.1.335 上逐请求落盘（假网关、生产同款 env）：每开一个
会话，CLI 都会为 `generate_session_title` 打一行
`[claude-code:unrecognized_model] {"model":...,"query_source":"generate_session_title"}`，
而**主链路请求发出去的 model 仍是配置的那个名字**（网关 `/v1/models` 里有，200）。
CLI 又按「模型名+进程」去重，标题调用先抢名额 —— 于是这行既不是拒绝的证据，
也无法用它区分"主调用被拒"。

后果在 2026-12-23 09:23 生产现形：一次只是 150s 没吐正文的调用被写成
「模型名被网关拒绝（unrecognized_model）后仍未产出 —— 查模型配置/网关渠道」，
紧接着一行 ERR 又说「与模型配置无关」，自相矛盾地把人往错方向带。

契约：
  ① 只剩标题行 → 判"无拒绝标记"，且该行被剥掉、其它行原样；
  ② 真拒绝（别的 query_source）→ 仍判"有"，**原机制不许被削弱**；
  ③ 混合 → 剥标题行、留真标记；
  ④ 非 str / 无标记 → 原样返回（纯函数惯例）；
  ⑤ `_ai_fallback_verdict` 在"标题噪声 + 首字节闸门"下要说**通道级故障**，
     不再建议去查 modelOverrides；
  ⑥ `_stall_kind` 的真拒绝形态仍返回 model-reject；
  ⑦ 看门狗确实调用了这个判据（接线断言）。
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "src"))
import marketlib as M  # noqa: E402
import analyze as A    # noqa: E402

bad = 0


def check(cond, msg):
    global bad
    if not cond:
        bad += 1
        print(f"  ❌ {msg}")


_TITLE = ('[claude-code:unrecognized_model] {"model":"deepseek-v4.1-flash",'
          '"query_source":"generate_session_title"}')
_REAL = ('[claude-code:unrecognized_model] {"model":"glm-5.3-flash",'
         '"query_source":"sdk"}')
_OTHER = "some other cli noise\n"

# ① 只剩标题行
_s1 = M.strip_cli_title_model_markers(_TITLE + "\n" + _OTHER)
check(_TITLE not in _s1 and _OTHER in _s1, f"标题噪声没被剥掉: {_s1!r}")
check(M.has_model_reject_marker(_TITLE + "\n" + _OTHER) is False,
      "只剩标题自报行时被判成模型名拒绝（12-23 09:23 的误归因形态）")

# ② 真拒绝必须照旧成立
check(M.has_model_reject_marker(_REAL) is True,
      "非标题来源的 unrecognized_model 被一起放过（削弱了 2026-10-21 的机制）")
check(M.strip_cli_title_model_markers(_REAL) == _REAL, "真标记被剥了")

# ③ 混合
_mix = _TITLE + "\n" + _REAL + "\n"
_s3 = M.strip_cli_title_model_markers(_mix)
check(_TITLE not in _s3 and _REAL in _s3, f"混合形态没分开处理: {_s3!r}")
check(M.has_model_reject_marker(_mix) is True, "混合形态丢了真拒绝信号")

# ④ 边界
check(M.strip_cli_title_model_markers(None) is None, "None 不该被改写")
check(M.strip_cli_title_model_markers(123) == 123, "非 str 应原样返回")
check(M.strip_cli_title_model_markers("普通 stderr") == "普通 stderr",
      "无标记文本被改动")
check(M.has_model_reject_marker("") is False, "空串不该判成拒绝")
# 标题与真标记同处**一行**的极端形状（CLI 若改行格式）：宁可当真拒绝
check(M.has_model_reject_marker("x unrecognized_model generate_session_title y " + _REAL)
      is True, "同行混合形态被误判为纯噪声")

# ⑤ 归因文案
_fb = "[first-byte-gate 150s 触发，非 idle 闸门] "
_v = A._single_fail_verdict(_fb + _TITLE + "\n")
check("通道级故障" in _v and "modelOverrides" not in _v,
      f"标题噪声下的归因仍然指向模型配置: {_v[:80]!r}")
_v2 = A._single_fail_verdict("[first-byte-gate-after-model-reject 150s 触发] " + _REAL)
check("回退默认模型仍无产出" in _v2, f"真拒绝的归因被改掉: {_v2[:80]!r}")

# ⑥ 类型标记
check(A._stall_kind(_fb + _TITLE, timed_out=True) == "first-byte",
      "标题噪声 + 首字节闸门应归为 first-byte（不是 model-reject）")
check(A._stall_kind("[first-byte-gate-after-model-reject 150s 触发] " + _REAL,
                    timed_out=True) == "model-reject",
      "真拒绝形态的 `_stall_kind` 返回值变了")

# ⑦ 接线
_mktxt = open(os.path.join(_HERE, "..", "src", "marketlib.py"),
              encoding="utf-8").read()
_i = _mktxt.index("def run_with_idle_watchdog")
check("has_model_reject_marker(" in _mktxt[_i:],
      "看门狗没调用剥噪判据（`_reject_ts` 仍会被标题噪声点亮）")
_axtx = open(os.path.join(_HERE, "..", "src", "analyze.py"), encoding="utf-8").read()
check(_axtx.count("M.strip_cli_title_model_markers(") >= 2,
      "归因入口没接剥噪（_stall_kind / _ai_fallback_verdict 至少各一处）")

assert bad == 0, f"{bad} 处不符合预期"
print("ALL PASS (标题噪声与真拒绝分开；剥行不误伤；归因/类型标记/接线各自核对)")
