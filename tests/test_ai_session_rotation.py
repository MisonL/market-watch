"""会话轮换（80k 阈值）判界与接线守卫（2026-12-30 调研稿落地）。

调研结论 [实测]：全天 resume 单会话使 ai_in 19,754→303,212、日成本 $11.04，
历史重放按全价计费且网关缓存 TTL 救不回来（双组探针）。修复 = 上轮输入达
上限时本轮由桥开新会话（`--fresh-session`），且**只给本轮首调**——重写必须
续上刚开的新会话。

对应变异（改坏必红）：
  · `ai_rotate_due` 比较方向反 → 第 2 节红
  · `ai_fresh_args` 无视 round_first → 第 3 节红
  · 桥 `_parse` 不认 `--fresh-session` → 第 4 节红
  · analyze 调用点没拼 `*M.ai_fresh_args(...)` → 第 5 节 AST 红
  · digest 的 fresh 分支退化 → 第 6 节红
"""
import os, sys, ast, json, tempfile, atexit, shutil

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
    assert cond, "FAIL: " + msg
    _ok += 1

_TODAY = __import__("time").strftime("%Y-%m-%d")


def _write_runs(rows):
    os.makedirs(os.path.dirname(RL.RUNS), exist_ok=True)
    with open(RL.RUNS, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _set_cfg(val):
    os.makedirs(os.path.join(os.environ["MW_DIR"], "conf"), exist_ok=True)
    with open(os.path.join(os.environ["MW_DIR"], "conf", "config.json"),
              "w", encoding="utf-8") as f:
        if val is _NOFILE:
            _cf = os.path.join(os.environ["MW_DIR"], "conf", "config.json")
            if os.path.exists(_cf):
                os.remove(_cf)
            return
        json.dump({"ai_fresh_session_in": val} if val != "bare" else {}, f)


class _NOFILE:
    pass


# ---------- 1. 阈值：默认 / config 覆盖 / 停用合法 / 坏值退化 ----------
_set_cfg(_NOFILE)
check(M.ai_fresh_threshold() == 80_000, "缺 config 应取默认 80000")
_set_cfg(50_000)
check(M.ai_fresh_threshold() == 50_000, "config 覆盖未生效")
_set_cfg(0)
check(M.ai_fresh_threshold() == 0, "0 是合法停用值，不能被坏值分支吞成默认")
_set_cfg("abc")
check(M.ai_fresh_threshold() == 80_000, "非数字应退化默认而不是崩")
_set_cfg(True)
check(M.ai_fresh_threshold() == 80_000, "bool 不算数值")
_set_cfg(_NOFILE)

# ---------- 2. 上轮读数 + 判界方向 ----------
_write_runs([
    {"t": f"{_TODAY} 09:20", "script": "analyze", "ai_in": 19754},
    {"t": f"{_TODAY} 10:14", "script": "analyze", "ai_in": 97136},
])
check(M.ai_prev_ai_in() == 97136, "应取今天**最近**一条带 ai_in 的轮")
_write_runs([{"t": "2026-01-01 09:20", "ai_in": 999999}])
check(M.ai_prev_ai_in() == 0, "昨天的轮不能触发今天轮换")
_write_runs([{"t": f"{_TODAY} 10:04", "ai_in": "脏"}, {"t": f"{_TODAY} 09:20", "ai_in": 85000}])
check(M.ai_prev_ai_in() == 85000, "脏值应跳过、继续往前找")
_write_runs([])
check(M.ai_prev_ai_in() == 0, "空文件返回 0")
check(M.ai_rotate_due(prev_in=80_000, cap=80_000) is True, "等于上限即轮换（>=）")
check(M.ai_rotate_due(prev_in=79_999, cap=80_000) is False, "差 1 不轮")
check(M.ai_rotate_due(prev_in=9_999_999, cap=0) is False, "cap<=0 停用")

# ---------- 3. argv 参数：只给首调 ----------
_write_runs([{"t": f"{_TODAY} 10:14", "ai_in": 97136}])
check(M.ai_fresh_args(True) == ["--fresh-session"], "超阈首调应带旗标")
check(M.ai_fresh_args(False) == [], "重写/重试绝不带旗标（否则丢本轮新会话历史）")
check(M.ai_fresh_args(False, due=True) == [], "重写轮即使判定到阈也不得带旗标（确定性判据）")
check(M.ai_fresh_args(True, due=True) == ["--fresh-session"], "首调+到阈必带旗标")
check(M.ai_fresh_args(True, due=False) == [], "首调未到阈不带")
_write_runs([{"t": f"{_TODAY} 09:20", "ai_in": 19754}])
check(M.ai_fresh_args(True) == [], "未超阈不带旗标")

# ---------- 4. 桥参数解析：认识新旗标、未知仍拒 ----------
_src = open(os.path.join(_HERE, "..", "src", "ai_sdk_run.py"), encoding="utf-8").read()
_tree = ast.parse(_src)
_fnp = next(n for n in _tree.body if isinstance(n, ast.FunctionDef) and n.name == "_parse")
_ns = {"re": __import__("re"), "SystemExit": SystemExit}
exec(compile(ast.Module(body=[_fnp], type_ignores=[]), "ai_sdk_run", "exec"), _ns)
o = _ns["_parse"](["-p", "--fresh-session", "--tools", "", "正文"])
check(o["fresh"] is True, "--fresh-session 未被解析")
o = _ns["_parse"](["-p"])
check(o["fresh"] is False, "缺省应为 False")
try:
    _ns["_parse"](["--fresh-sessio"])  # 拼错的变体必须仍然报错
    check(False, "未知旗标被静默吞了")
except SystemExit:
    _ok += 1

# ---------- 5. analyze 调用点接线（AST，不数子串） ----------
_asrc = open(os.path.join(_HERE, "..", "src", "analyze.py"), encoding="utf-8").read()
_atree = ast.parse(_asrc)
_wired = False
for node in ast.walk(_atree):
    if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "run_with_idle_watchdog":
        argv0 = node.args[0] if node.args else None
        if isinstance(argv0, ast.List):
            for el in argv0.elts:
                if (isinstance(el, ast.Starred) and isinstance(el.value, ast.Call)
                        and isinstance(el.value.func, ast.Attribute)
                        and el.value.func.attr == "ai_fresh_args"):
                    wired = True
check(wired, "生产调用点没把 ai_fresh_args 拼进 argv（函数加了线没接=白写）")

# ---------- 6. digest fresh 加长 ----------
_dt = ast.parse(_asrc)
_fd = next(n for n in _dt.body if isinstance(n, ast.FunctionDef) and n.name == "_today_push_digest")
os.makedirs(os.path.dirname(RL.PUSHES), exist_ok=True)
with open(RL.PUSHES, "w", encoding="utf-8") as f:
    f.write(json.dumps({"t": f"{_TODAY} 11:30", "ok": True, "slot": "11:30",
                        "text": "午盘：硬件链资金回流\n半导体主力 +12.4 亿，存储同步转正"}, ensure_ascii=False) + "\n")
_ns2 = {"runlog": RL, "json": json, "datetime": __import__("datetime")}
exec(compile(ast.Module(body=[_fd], type_ignores=[]), "analyze", "exec"), _ns2)
plain = _ns2["_today_push_digest"]()
fresh = _ns2["_today_push_digest"](fresh=True)
check("半导体主力" not in plain, "默认仍只取标题行（不撑胖常规轮 prompt）")
check("半导体主力" in fresh, "轮换首轮应多带一行正文")
check(fresh.count("11:30") >= 1, "digest 标题保留")

print(f"ALL PASS（{_ok} 项断言）会话轮换判界与接线")
