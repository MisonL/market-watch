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
_fresh_assign = False
for node in ast.walk(_atree):
    if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "run_with_idle_watchdog":
        argv0 = node.args[0] if node.args else None
        if isinstance(argv0, ast.List):
            for el in argv0.elts:
                if (isinstance(el, ast.Starred)
                        and "_fresh_now" in ast.dump(el.value)):
                    _wired = True
    if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "_fresh_now":
        for _sub in ast.walk(node.value):
            if isinstance(_sub, ast.Call) and getattr(_sub.func, "attr", "") == "ai_fresh_args":
                _fresh_assign = True
check(_wired, "调用点 argv 没拼 _fresh_now 条件（线没接=白写）")
check(_fresh_assign, "_fresh_now 不是由 ai_fresh_args 判定（判定单源被绕开）")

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



# ---------- 7. ai_rot 留痕（12-31 缺陷回归：桥 stderr 成功轮被丢弃）----------
check("ai_rot=bool(_ROUND_AI_ROT[0])" in _asrc, "runs 行没恒写 ai_rot 布尔（升级日判据依赖标记可见）")
check("会话轮换：上轮输入" in _asrc and "_ROUND_AI_ROT[0] = True" in _asrc,
      "analyze 侧无轮换留痕（日志+标志）")
check("_ROUND_AI_ROT[0] = False" in _asrc, "轮首没重置 ai_rot（上一轮残留会造假留痕）")

# ---------- 8. 轮换验收纯函数 ----------
check(M.ai_rotation_health([]) [0] == "none", "空轮应为 none")
check(M.ai_rotation_health([{"ai_in": 20000}, {"ai_in": 101607, "ai_rot": True}], cap=80000)[0] == "ok",
      "正常压回应判 ok")
check(M.ai_rotation_health([{"ai_in": 200000}], cap=80000)[0] == "fail",
      "max_in 超上限+余量必须 fail")
check(M.ai_rotation_health([{"ai_in": 90000, "ai_rot": False}], cap=80000)[0] == "fail",
      "有标记日越阈却无 True 留痕必须 fail（留痕丢失比不轮更难查）")
check(M.ai_rotation_health([{"ai_in": 90000}], cap=80000)[0] == "ok",
      "升级日过渡（越阈但零标记）必须接受而不是假红")
check(M.ai_rotation_health([{"ai_in": 999999}], cap=0)[0] == "ok",
      "停用态不做有效性判定")

# ---------- 9. 日历临期 ----------
import datetime as _dtm
_ok0, _d0 = M.holiday_expiry_status(today=_dtm.date(2026, 12, 31))
check(_ok0 is True, f"当前表覆盖应 ok：{_d0}")
_ok1, _d1 = M.holiday_expiry_status(today=_dtm.date(2027, 9, 1), warn_days=120)
check(_ok1 is False, "临期必须告警（2027-10-07 表尾前 120 天内）")
_ok2, _d2 = M.holiday_expiry_status(today=_dtm.date(2028, 1, 1))
check(_ok2 is False, "过期必须红")

# ---------- 10. 内部口径泄漏封堵（_capped_note 措辞 + 硬要求条款）----------
_fd2 = next(n for n in _atree.body if isinstance(n, ast.FunctionDef) and n.name == "_capped_note")
_ns3 = {}
exec(compile(ast.Module(body=[_fd2], type_ignores=[]), "analyze", "exec"), _ns3)
_note = _ns3["_capped_note"]({"members_capped": ["a"] * 5, "members_cap": 600})
check(_note.startswith("（内部口径") and "不要转述" in _note,
      f"截断脚注未改为内部口径形态: {_note[:60]}")
check("600 只" in _note, "上限数值必须仍然给到模型（弱化措辞要用）")
check("接口上限、成分股数量、抓取方式" in _asrc, "硬要求没有『内部口径一律不转述』总条款")

# ---------- 11. 自检守卫清单含归因账本 + 探针带 probe=True ----------
_ssrc = open(os.path.join(_HERE, "..", "src", "selfcheck.py"), encoding="utf-8").read()
check("_Msc._FB_STATS_FILE]" in _ssrc, "_prod_probe_host_pollution 清单没有 fallback_stats")
check('"http://x.test/a", timeout=20, probe=True' in _ssrc, "keenable 探活调用漏 probe=True（假主机名会污染归因榜首）")
# ---------- 12. 调度器完成回执 + 自检接线 ----------
_psrc = open(os.path.join(_HERE, "..", "src", "scheduler.py"), encoding="utf-8").read()
check("完成 rc=0 用时" in _psrc, "scheduler 没有 rc=0 完成行（docker logs 仍是半盲）")
check('_Msc._FB_STATS_FILE]' in _ssrc and "_prod_probe_host_pollution" in _ssrc,
      "守卫接线断了（清单或调用被删）")
check("ai_rotation_health(_rows_hr)" in _ssrc, "自检没接轮换验收判据")
check("holiday_expiry_status()" in _ssrc, "自检没接日历临期判据")
# ---------- 13. 自检段自身通路（12-31 .53 首启即崩的回归：判据对、通路错）----------
check("_Msc.RL.read" not in _ssrc and "M2.RL.read" not in _ssrc,
      "验收段用了 M.RL.read —— marketlib.RL 是 RateLimiter 实例（无 read），段首启即崩")
check("_RL_hr.read(_RL_hr.RUNS)" in _ssrc, "验收段没有走 import runlog 的正确通路")
check('"ai_fresh_args" in _st_fr' not in _ssrc,
      "接线检查退回旧形态——只认 Starred ai_fresh_args，会把单源 _fresh_now 误报成没接")
check("_fresh_assign" in _ssrc and '"_fresh_now" in _ast_fr.dump' in _ssrc,
      "接线检查缺两形判据（argv 引用 _fresh_now + 赋值单源）")
print(f"ALL PASS（{_ok} 项断言）会话轮换判界与接线")
