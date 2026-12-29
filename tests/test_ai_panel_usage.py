"""面板上的「AI 用量（今日）」：汇总口径 + 接线 + 前端字段对得上。

`.35` 上线了 token 账本，但只落在 `watch.log` 与 `runs.jsonl` 里。今天
（2026-12-29）把它接上面板，盯三件事：

1. **「有 `ai_in` 键才算一次」不能抄成「按行数算」** —— runlog 的约定是
   没用量就**不写键**（模板轮/失败轮根本没有 AI 调用），按行数算会把一天
   几百轮全算成 AI 调用，成本虚高几十倍。
2. **脏值口径与 `ai_usage_totals` 一致**：`bool` 不是数值、数值字符串要收、
   非 dict 的行不能抛（面板 500 是本仓库反复踩的同一类缺陷）。
3. **前端引用的字段名必须真的存在于汇总结果** —— 抄错一个键名，那一行就
   静默显示 `undefined`，而面板看着"有数"。
"""
import os, sys, json, tempfile, atexit, shutil, re
if "MW_DIR" not in os.environ:
    _td = tempfile.mkdtemp(prefix="mw_t_")
    os.environ["MW_DIR"] = _td
    atexit.register(shutil.rmtree, _td, ignore_errors=True)
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "src"))
import marketlib as M

_ok = 0


def check(cond, msg):
    global _ok
    assert cond, "❌ " + msg
    _ok += 1


_KEYS = {"rounds", "in", "out", "cache_read", "cost", "max_in",
         "max_in_slot", "last"}

# ---------- 1. 空表 ----------
_r = M.ai_usage_rollup([], "2026-12-29")
check(set(_r) == _KEYS, f"汇总字段不齐/多了: {sorted(_r)}")
check(_r["rounds"] == 0 and _r["in"] == 0 and _r["cost"] == 0.0,
      f"空表应给全 0（不返回 None，前端直接渲染）: {_r}")

# ---------- 2. 没有用量键的行绝不能算一次（按行数算 = 成本虚高几十倍） ----------
_tpl = [{"t": f"2026-12-29 0{i}:00:00", "status": "ok", "ai_ms": 0} for i in range(6)]
_r = M.ai_usage_rollup(_tpl, "2026-12-29")
check(_r["rounds"] == 0, f"纯模板轮被算成 AI 调用: {_r['rounds']}")

# ---------- 3. 正常混合 ----------
_rows = [{"t": "2026-12-29 09:25:11", "slot": "09:25", "ai_in": 38175,
          "ai_out": 759, "ai_cache_read": 94016, "ai_cost": 0.3121},
         {"t": "2026-12-29 10:00:02", "status": "ok"},
         {"t": "2026-12-29 15:04:05", "slot": "15:00", "ai_in": 296457,
          "ai_out": 3006, "ai_cache_read": 151424, "ai_cost": 1.6331}]
_r = M.ai_usage_rollup(_rows, "2026-12-29")
check(_r["rounds"] == 2, f"轮次不对: {_r}")
check(_r["in"] == 38175 + 296457 and _r["out"] == 759 + 3006
      and _r["cache_read"] == 94016 + 151424, f"累加不对: {_r}")
check(abs(_r["cost"] - 1.9452) < 1e-9, f"成本累加/取整不对: {_r['cost']}")
check(_r["max_in"] == 296457 and _r["max_in_slot"] == "15:00",
      f"最大单次输入没盯住（面板那行就是为它加的）: {_r}")
check(_r["last"] == "15:04", f"最后一次时间不对: {_r['last']}")

# ---------- 4. 脏值口径 ----------
_d = M.ai_usage_rollup([{"t": "2026-12-29 09:30:00", "ai_in": True, "ai_out": False,
                         "ai_cache_read": "1234", "ai_cost": True},
                        {"t": "2026-12-29 09:35:00", "ai_in": "5000", "ai_cost": "2.5"},
                        {"t": "2026-12-29 09:40:00", "ai_in": None, "ai_cost": "abc"},
                        "坏行", None, 42], "2026-12-29")
check(_d["rounds"] == 3, f"轮次判定不对（有键就算一次，非 dict 行忽略）: {_d}")
check(_d["in"] == 5000, f"bool 被当成数值、或数值字符串没收: {_d}")
check(_d["cache_read"] == 1234, f"cache_read 字符串没转: {_d}")
check(abs(_d["cost"] - 2.5) < 1e-9, f"bool/脏成本没退化: {_d['cost']}")

# ---------- 5. 按天过滤 ----------
check(M.ai_usage_rollup(_rows, "2026-12-28")["rounds"] == 0,
      "日期过滤失效（会把昨天的量算进今天）")
check(M.ai_usage_rollup(_rows)["rounds"] == 2, "day=None 时应统计全部行")

# ---------- 6. 接线：/api/summary 送出 ai 段 ----------
_src = open(os.path.join(_HERE, "..", "src", "webui.py"), encoding="utf-8").read()
check('"ai": _ai_usage(),' in _src, "/api/summary 没送出 ai 段")
_f = _src[_src.index("def _ai_usage()"):]
_f = _f[:_f.index("def _cloud_stats()")]
check("import marketlib as M" in _f and "M.ai_usage_rollup(" in _f,
      "_ai_usage 没走 marketlib 单源口径（自己再解析一遍必然漂移）")
check("except Exception" in _f and "return {}" in _f,
      "_ai_usage 读失败没退化成空 dict（诊断数据不该拖垮面板）")

# ---------- 7. 前端：字段名必须与汇总结果对得上 ----------
_js = _src[_src.index("const _ai = sum.ai || {};"):]
_js = _js[:_js.index("/* ---- 1b.")]
_used = set(re.findall(r"_ai\.([a-z_]+)", _js))
check(_used and _used <= _KEYS,
      f"前端引用了汇总里不存在的字段（会静默显示 undefined）: {_used - _KEYS}")
check("rounds" in _used and "max_in" in _used, f"关键字段没渲染: {_used}")
check(re.search(r"\(_ai\.rounds\|\|0\) > 0", _js),
      "没按 rounds>0 就渲染（没有 AI 调用的日子会显示一整行 0）")
check("esc(_ai.max_in_slot" in _js, "max_in_slot 没转义就拼进 HTML")

print(f"ALL PASS ({_ok} 个断言)")
