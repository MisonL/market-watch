"""AI token 用量记账：`原始 N 字符` 不是规模，`usage` 才是。

[实测] 2026-12-28 生产日志 `AI 调用：… 耗时 103s · 原始 796018 字符` ——
这个 79.6 万是 **stream-json 事件流的长度**（正文被拆成逐字 delta 事件），
既不是输入 token 也不是输出 token。项目里**从来没有**任何地方解析过
`result` 事件的 `usage`（grep `input_tokens` 全库 0 命中），所以「每轮 AI
到底吃掉多少 token、prompt 是否在膨胀」完全无数据可看 —— 而这是要按 token
付钱的一条链。本文件钉住：解析器容错、用量在 `ai_extract_text` **之前**取、
runs.jsonl 落字段、取不到用量时不写 0 冒充。
"""
import os, sys, ast, json, tempfile, atexit, shutil, datetime
if "MW_DIR" not in os.environ:
    _td = tempfile.mkdtemp(prefix="mw_t_")
    os.environ["MW_DIR"] = _td
    atexit.register(shutil.rmtree, _td, ignore_errors=True)
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "src"))
import marketlib as M
import runlog as RL

_ok = 0
def check(cond, msg):
    global _ok
    assert cond, "❌ " + msg
    _ok += 1

# ---------- 1. 解析器：正常/缺字段/脏值 ----------
_STREAM = "\n".join([
    '{"type":"system","subtype":"init","model":"deepseek-v4.1-flash"}',
    '{"type":"stream_event","event":{"delta":{"text":"上"}}}',
    '{"type":"stream_event","event":{"delta":{"text":"证"}}}',
    '{"type":"assistant","message":{"content":[{"type":"text","text":"上证 3552"}]}}',
    '{"type":"result","is_error":false,"result":"上证 3552","session_id":"s1",'
    '"usage":{"input_tokens":1240,"output_tokens":312,'
    '"cache_read_input_tokens":90240,"cache_creation_input_tokens":1800},'
    '"total_cost_usd":0.0132,"num_turns":1}',
])
_u = M.ai_extract_usage(_STREAM)
check(_u.get("input_tokens") == 1240 and _u.get("output_tokens") == 312,
      f"没从 result 事件取出 usage: {_u}")
check(_u.get("total_cost_usd") == 0.0132, f"成本没带出来: {_u}")
check(M.ai_usage_totals(_u) == (1240, 312, 90240, 1800, 0.0132),
      f"归一化结果不对: {M.ai_usage_totals(_u)}")
# CLI 原生形态里键间带空格（`"type": "result"`）也要认
check(M.ai_extract_usage('{ "type": "result", "usage": {"input_tokens": 5} }')
      .get("input_tokens") == 5, "带空格的 result 行没认出来（CLI 驱动形态）")
for _bad, _why in (
        ("", "空输出"),
        ("不是 JSON\n{}#", "整段不是 JSONL"),
        ('{"type":"result","usage":"坏"}', "usage 不是 dict"),
        ('{"type":"result"}', "result 里没有 usage"),
        ('{"type":"assistant","usage":{"input_tokens":9}}', "非 result 行的 usage 不该认"),
):
    check(M.ai_extract_usage(_bad) == {}, f"{_why} 时不该返回用量")
check(M.ai_extract_usage('{"type":"result", 截断的 JSON}').get("x", None) is None,
      "脏行抛异常了（可观测性不能反过来弄挂取正文的路径）")

# ---------- 2. 归一化对脏值退化 ----------
check(M.ai_usage_totals(None) == (0, 0, 0, 0, 0.0), "None 用量没退化成零")
check(M.ai_usage_totals({"input_tokens": "1200", "output_tokens": None,
                         "cache_read_input_tokens": True,
                         "cache_creation_input_tokens": "x",
                         "total_cost_usd": "0.5"}) == (1200, 0, 0, 0, 0.0),
      f"脏字段没逐个退化: {M.ai_usage_totals({'input_tokens': '1200'})}")
check(M.ai_usage_totals({"input_tokens": 1.9, "output_tokens": 2}) == (1, 2, 0, 0, 0.0),
      f"浮点输入没取整: {M.ai_usage_totals({'input_tokens': 1.9})}")

# ---------- 2b. 成本是**会话累计**，必须差分（否则一轮轮相加虚高几倍） ----------
# [实测] 2026-12-28 同会话连续两次真调用：call1 in=37370/out=53/cache读=1088 →
# cost $0.3775；call2 in=85/out=3/cache读=38400 → cost **$0.4169**
# （= 上次 + 本次的增量）。token 三项是单次读数，不用差分。
check(M.ai_extract_usage(_STREAM).get("session_id") == "s1",
      f"usage 里没带 session_id（差分要靠它认是不是同一会话）: {M.ai_extract_usage(_STREAM)}")
_CS = os.path.join(tempfile.mkdtemp(prefix="mw_cost_"), "ai_cost_seen.json")
_old_cs = M._AI_COST_SEEN_FILE
M._AI_COST_SEEN_FILE = _CS
try:
    check(abs(M.ai_cost_delta("s1", 0.3775) - 0.3775) < 1e-9,
          "新会话第一次成本应等于累计值")
    check(abs(M.ai_cost_delta("s1", 0.4169) - 0.0394) < 1e-9,
          f"同会话第二次没差分（会重复计费）: {M.ai_cost_delta('s1', 0.4169)}")
    check(abs(M.ai_cost_delta("s1", 0.50) - 0.0831) < 1e-9,
          "同会话第三次差分不对")
    check(abs(M.ai_cost_delta("s2", 0.20) - 0.20) < 1e-9,
          "换了会话（跨日/重置）仍按旧会话差分 → 少算")
    check(abs(M.ai_cost_delta("s2", 0.05) - 0.05) < 1e-9,
          f"累计值变小（上游重置）算出了负数/错值: {M.ai_cost_delta('s2', 0.05)}")
    check(M.ai_cost_delta("s2", None) == 0.0, "脏累计值没退化成 0")
    check(abs(M.ai_cost_delta("s2", 5.0) - (5.0 - 0.05)) < 1e-9,
          "脏值调用推进了上次读数（下一次差分基准就错了）")
    # 写盘失败不许影响主流程
    M._AI_COST_SEEN_FILE = "/proc/nope/ai_cost_seen.json"
    check(M.ai_cost_delta("s9", 1.0) == 1.0, "差分状态写不了时抛异常了")
finally:
    M._AI_COST_SEEN_FILE = _old_cs
    shutil.rmtree(os.path.dirname(_CS), ignore_errors=True)

# ---------- 3. runs.jsonl：给了就写、没给不写 0 ----------
_RUNS = os.path.join(os.environ["MW_DIR"], "state", "history", "runs.jsonl")
os.makedirs(os.path.dirname(_RUNS), exist_ok=True)
_old = RL.RUNS
RL.RUNS = _RUNS
try:
    RL.run("analyze", "ok", phase="end", ai_in=1240, ai_out=312,
           ai_cache_read=90240, ai_cost=0.0132, with_beat=False)
    RL.run("analyze", "ok", phase="end", with_beat=False)     # 取不到用量的轮次
    rows = [json.loads(l) for l in open(_RUNS, encoding="utf-8") if l.strip()]
    _a, _b = rows[0], rows[1]
    check((_a.get("ai_in"), _a.get("ai_out"), _a.get("ai_cache_read"))
          == (1240, 312, 90240), f"end 记录没落 token 字段: {_a}")
    check(abs(_a.get("ai_cost", 0) - 0.0132) < 1e-9, f"成本没落盘: {_a}")
    check(not any(k in _b for k in ("ai_in", "ai_out", "ai_cache_read", "ai_cost")),
          f"取不到用量时写了 0 冒充「用了 0 token」: {_b}")
    RL.run("analyze", "ok", phase="end", ai_in="坏", ai_out=None, with_beat=False)
    check("ai_in" not in [json.loads(l) for l in
            open(_RUNS, encoding="utf-8") if l.strip()][-1],
          "非数值的用量字段没被丢掉（会污染面板求和）")
finally:
    RL.RUNS = _old

# ---------- 4. 接线：用量必须在抽正文之前取 ----------
_an = open(os.path.join(_HERE, "..", "src", "analyze.py"), encoding="utf-8").read()
_lines = _an.splitlines()


def _line_of(sub, start=0):
    for _i, _l in enumerate(_lines[start:], start):
        if sub in _l:
            return _i
    return -1


_i_usage = _line_of("M.ai_extract_usage(")
_i_text = _line_of("_so = M.ai_extract_text(")
check(_i_usage > 0, "analyze 里没调 ai_extract_usage（用量根本没记）")
check(_i_text > 0 and _i_usage < _i_text,
      f"用量在 ai_extract_text **之后**取（事件流已被换成正文，取不到）: "
      f"usage@{_i_usage} text@{_i_text}")
_i_acc = _line_of('_ROUND_AI_TOK["in"] +=')
check(_i_acc > 0, "没有把用量累加进 _ROUND_AI_TOK（一轮多次调用会漏）")
# 成本差分**每轮只能取一次**：`ai_cost_delta` 会把"上次读数"推进到本次，
# 取两次第二次就是 0（同样的 total 减自己）。日志与累计必须用同一次结果。
_n_delta_calls = _an.count("M.ai_cost_delta(")
check(_n_delta_calls == 1,
      f"ai_cost_delta 被调了 {_n_delta_calls} 次（应为 1 次，第二次必为 0）")
check('_ROUND_AI_TOK["cost"] += _ut_cost' in _an,
      "轮累计用的不是差分后的成本（会直接加会话累计）")
_i_end = _line_of("ai_in=(_ROUND_AI_TOK[")
check(_i_end > 0, "end 流水记录没带 ai_in（面板/事后回放看不到用量）")
# `_main()` 开头必须清零，否则上一轮的用量会串进这一轮
_m_clf = _an.index("def _main(") if "def _main(" in _an else _an.index("def main(")
_blk = _an[_m_clf:_m_clf + 8000]
check('_ROUND_AI_TOK.update({"in": 0' in _blk,
      "轮次开始没清零 token 累计（会把上一轮的量串进来）")
_tree = ast.parse(_an)
check(any(isinstance(n, ast.Name) and n.id == "_ROUND_AI_TOK" for n in ast.walk(_tree)),
      "_ROUND_AI_TOK 没被引用")

# ---------- 5. SDK 桥必须把 usage 带出 stdout ----------
_br = open(os.path.join(_HERE, "..", "src", "ai_sdk_run.py"), encoding="utf-8").read()
check('"usage": getattr(result, "usage", None)' in _br,
      "SDK 桥没转发 ResultMessage.usage —— 上游有数也拿不到")
check('"total_cost_usd": getattr(result, "total_cost_usd", None)' in _br,
      "SDK 桥没转发 total_cost_usd")

print(f"ALL PASS ({_ok} 个断言)")
