"""观望类劝退指令必须被早盘降级；资金主语的「观望」是事实，不能删。

`[实测]` 2026-12-22 09:25 生产推送：
    > 风险 外盘科技硬件偏弱…；贵金属暂以观望为主。
修复前 `_advice_hit` 认不出这句（动作词表里没有「观望」），09:25 的
「早盘事实优先」形同虚设。

`[等价性回放]` `/app/state/history/pushes.jsonl` 里含「观望」的 79 个行，
按子句切开后能匹配 `_WATCH_ADVICE_RE` 的 **48 个去重子句里只有 1 个带资金
主语**（「若AI应用资金转负则先观望」），其余全是对读者说的劝退句；
非早盘槽位的 **592 条**推送输出逐字节不变。

契约：
  ① 劝退族（建议观望/宜观望/观望为主/先观望/观望不接…）必须命中；
  ② 同子句有资金/情绪主语 → 事实，不命中；
  ③ 否定形态（不建议观望 / 非观望为主）不命中；
  ④ 09:25 降级后：观望段消失、同行事实逐字保留、幂等；标题行豁免；
  ⑤ 非早盘槽位逐字节原样。
"""
import os
import sys
import tempfile

os.environ["MW_DIR"] = tempfile.mkdtemp(prefix="mw_advw_")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
import analyze as A  # noqa: E402

bad = 0


def check(cond, msg):
    global bad
    if not cond:
        bad += 1
        print(f"  ❌ {msg}")


# ① 劝退族必须命中（全部取自生产真实子句）
_HIT = [
    "科技方向建议观望",
    "宜观望不追高",
    "破位宜观望",
    "相关方向宜观望",
    "贵金属暂以观望为主。",
    "企稳信号出现前以观望为主",
    "先观望收盘能否止跌企稳。",
    "观望不抢反弹。",
    "观望为主不急于接。",
    "落地前建议观望",
    "港股科技与医药方向建议观望",
    "科创50 方向宜观望或逢反弹减仓",
    "方向未稳前以观望为主",     # 2026-12-23 10:00 真实漏网句的核心子句
    "未来方向仍以观望为主",
]
for _c in _HIT:
    check(A._advice_hit(_c) is not None, f"劝退句没命中: {_c!r}")

# ② 资金/情绪主语 = 事实，不得命中
_FACT = [
    "主力资金观望情绪浓",
    "北向资金观望，指数缩量",
    "若AI应用资金转负则先观望",
    "两市成交额萎缩，资金观望待变",
    "机构观望情绪上升",
]
for _c in _FACT:
    check(A._advice_hit(_c) is None, f"资金主语的事实句被误判: {_c!r}")

# ③ 否定形态不得命中
_NEG = ["并不建议观望", "非观望为主", "不是让你观望", "无需观望",
        "不必急着观望", "并未建议观望"]
for _c in _NEG:
    check(A._advice_hit(_c) is None, f"否定形态被误判: {_c!r}")

# ③b ⚠️ 反向：**句子里有个否定字，但那个字不归「观望」管** —— 2026-12-23 的
# 实盘假阴性就是这个形状（`方向未稳前以观望为主` 里的「未」属于"未稳"，
# 判据却把它当成"未观望"放过了，整句原样推出去）。判据必须是**紧邻**。
_FAR_NEG = ["方向未稳前以观望为主", "半导体尚未表态，建议观望",
            "结果未定前宜观望", "量能未见放大，先观望",
            "无异动时建议观望"]
for _c in _FAR_NEG:
    check(A._advice_hit(_c) is not None,
          f"否定字离观望还远却挡住了命中（实盘漏网形态）: {_c!r}")
# 真的紧邻否定，仍要放过
_NEAR_NEG = ["未必要观望", "无需观望", "并不建议观望"]
for _c in _NEAR_NEG:
    check(A._advice_hit(_c) is None, f"紧邻否定被误判: {_c!r}")

# ③c 今天 10:00 的**整行**（生产实际推出去的文案）必须被降级
_REAL_1000 = ("> 风险 CPO概念、印制电路板资金流出与跌幅居前，光刻机、光刻胶"
              "能否带动半导体链跟进仍是未知，方向未稳前以观望为主。")
_o10 = A._advice_lines(_REAL_1000, "10:00")
check("观望" not in _o10, f"10:00 真实句没降级: {_o10!r}")
check("CPO概念" in _o10 and "印制电路板资金流出" in _o10,
      f"同行的资金事实被连带删掉: {_o10!r}")
check(A._advice_lines(_o10, "10:00") == _o10, f"非幂等: {_o10!r}")

# ④ 09:25 真实行的降级形状
_REAL = ("> 风险 外盘科技硬件偏弱，半导体、存储芯片与 CPO概念若反弹，"
         "宜先减仓、不追高；隔夜金银继续下跌，贵金属暂以观望为主。")
_out = A._advice_lines(_REAL, "09:25")
check("观望" not in _out, f"观望段没删掉: {_out!r}")
check("减仓" not in _out and "不追高" not in _out, f"指令没删干净: {_out!r}")
check("外盘科技硬件偏弱" in _out and "隔夜金银继续下跌" in _out,
      f"同行的事实被连带删掉: {_out!r}")
check(A._advice_lines(_out, "09:25") == _out, f"非幂等: {_out!r}")

# ④b 整行都是劝退 → 落到固定提示
_check_line = A._advice_lines("> 风险 今日以观望为主。", "09:25")
check("观望" not in _check_line, f"纯劝退行没降级: {_check_line!r}")
check(A._ADVICE_FIX in _check_line, f"纯劝退行应落到固定提示: {_check_line!r}")

# ④c 标题行豁免（标题里出现「以观望为主」是判断，不是分点建议）
_TITLE = "> **决策时段 · 缩量分化、尾盘以观望为主 · 无阈值触发**"
check(A._advice_lines(_TITLE, "14:30") == _TITLE, f"标题行被改动: {A._advice_lines(_TITLE, '14:30')!r}")

# ⑤ 非早盘槽位逐字节原样
for _slot in ("09:30", "11:30", "13:30", "14:30", "15:00", None):
    if A._advice_lines(_REAL, _slot) != _REAL:
        check(False, f"槽位 {_slot} 不该降级")

assert bad == 0, f"{bad} 处不符合预期"
print("ALL PASS (观望劝退族拦截；资金主语与否定形态放行；降级形状/幂等/槽位边界)")
