"""空操作对照的**污染诊断**必须能点名翻转段（2026-11-03 修）。

缺陷：`_run_one_mutual(None, …)` 的污染分支读 `_ctrl_res.get("line")`，但返回的
dict 从来没有 `line` 这个键 —— 于是全量回归报「空操作对照被误判」时永远打印
「对照未取得结果」，读者无法知道是**哪一段**的未验证行在负载下翻转，只能另写
探针逐个复跑（本次就是这么查到 `[执行流水新鲜度]` 的墙钟算术的）。
这类"诊断代码读一个不存在的键"属于 [[market-watch-mutation-anchor-drift]]
记的同一类坑：验收代码自身不可达 / 读不到目标。

行为契约：
  · 干净 → status="clean"，line=None
  · 污染 → status="polluted"，line 含**新增段名**与区分「❌ / 未验证」的字样
  · 对照 rc 由 0 变非 0 而输出无新增行 → 同样判污染，line 说明 rc 变化
"""
import os, sys, tempfile, atexit, shutil
# 只在**本文件自己建**临时 MW_DIR 时才注册清理（setdefault 语义）。
if "MW_DIR" not in os.environ:
    _td = tempfile.mkdtemp(prefix="mw_t_")
    os.environ["MW_DIR"] = _td
    atexit.register(shutil.rmtree, _td, ignore_errors=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "src"))
import selfcheck_mutation as SM

_orig_base = SM._base
_orig_run = SM.run
_orig_probe = SM._with_agent_probe


def _with(base, run_out):
    SM._BASE = base
    SM._BASE_OUT = "(fixture)"
    def fake_run(S, skip_ai=True, **_kw):
        return run_out
    # ⚠️ 真探针会追加 `[agent 摘要链路]` 段并可能产 ❌ —— 会污染本用例的
    # 基线比较。恒等替换，让 out 完全可控。
    SM.run = fake_run
    SM._with_agent_probe = lambda _S, _o: _o
    # ⚠️ 2026-11-17（测试提速）：原实现在这里调一次 `SM.make_sandbox()`，
    # 但返回的 S **没有传给任何被测调用** —— `_run_one_mutant()` 内部会
    # 自己再建一个。于是每个用例白做一次完整沙箱复制（源码/配置/日志/
    # history 全拷一遍），4 个用例共 8 次复制 = 22.5s。
    # 这里临时把 `make_sandbox` 换成"只建空目录"，让 `_run_one_mutant`
    # 照常走它自己的完整路径（含创建与清理），只是不再重复外层那次。
    _orig_sandbox = SM.make_sandbox
    SM.make_sandbox = lambda **kw: tempfile.mkdtemp(
        prefix="mw_ctrl_", dir=os.environ["MW_DIR"])
    try:
        return SM._run_one_mutant(None, lambda _t: None)
    finally:
        SM.make_sandbox = _orig_sandbox


def _restore():
    SM.run, SM._with_agent_probe = _orig_run, _orig_probe
    SM._BASE = None
    SM._BASE_OUT = None


# 1) 干净：输出与新基线一致 → clean / line=None
# ⚠️ 夹具用**行首 ❌** 的真实格式（2026-12-07 起失败行判据只认行首标记；
# 旧夹具写的 " x ❌" 是行内简写，真实自检不会那么打，见
# tests/test_fail_line_marker.py）。
r = _with(({("[甲]", "❌ x")}, {("[乙]", "y 未验证")}, 0),
          (0, "[甲]\n ❌ x\n[乙]\n y 未验证\n"))
_restore()
assert r["status"] == "clean", r
assert r["line"] is None, r["line"]
print("PASS 1 clean-has-no-line")

# 2) 污染（新增 ❌ 行）→ polluted，line 点名该段
r = _with((set(), set(), 0),
          (0, "[新坏段]\n ❌ 这行坏的具体内容\n"))
_restore()
assert r["status"] == "polluted", r
assert r["line"] and "新坏段" in r["line"] and "新增 ❌" in r["line"], r["line"]
print("PASS 2 polluted-names-bad-section")

# 3) 污染（新增未验证行）→ polluted，line 点名该段并标「未验证」
r = _with((set(), set(), 0),
          (0, "[假污染段]\n ⏭️ 基线里没有 —— 计入未验证\n"))
_restore()
assert r["status"] == "polluted", r
assert r["line"] and "假污染段" in r["line"] and "新增未验证" in r["line"], r["line"]
print("PASS 3 polluted-names-unv-section")

# 4) 输出全同、仅 rc 变 → polluted，line 说明 rc 变化
r = _with((set(), set(), 0),
          (2, "[甲]\n 正常行\n"))
_restore()
assert r["status"] == "polluted", r
assert r["line"] and "rc" in r["line"], r["line"]
print("PASS 4 polluted-rc-only")

# 6) 仅**临时路径**不同 → 仍算干净（2026-12-19 Linux 实测：HOT_TTL 判据的
#    FileNotFoundError 把沙箱路径原文带进未验证行，每次运行目录名都不同 →
#    差集把它当成「新增未验证行」→ 空操作对照被误判、整轮回归作废）
# 基线集必须**由 `_fail_lines()` 生成**（生产里就是这样：基线与对照两侧
# 都过同一套归一化；手写原文会绕过归一化，那是测试自身造出来的差异）。
_base_txt = ("[甲]\n ⚠️ 判据无法完成: FileNotFoundError: "
             "'/tmp/mw_mut_aaa/LaunchAgents/x.plist' 未验证\n")
_ctrl_txt = ("[甲]\n ⚠️ 判据无法完成: FileNotFoundError: "
             "'/tmp/mw_mut_bbb/LaunchAgents/x.plist' 未验证\n")
_r = _with((set(), SM._fail_lines(_base_txt, "未验证"), 0),
           (0, _ctrl_txt))
_restore()
assert _r["status"] == "clean", _r
assert _r["line"] is None, _r["line"]
print("PASS 6 tmp-path-drift-is-not-pollution")

# 7) 沙箱根不同但**相对路径/文件名不同** → 仍必须判新增失败（不能把
#    整条路径都抹掉、把有判别力的内容归一化没了。2026-12-20 评审 P2-2）
_b7 = "[甲]\n ⚠️ 打不开 '/tmp/mw_mut_aaa/LaunchAgents/x.plist' 未验证\n"
_c7 = "[甲]\n ⚠️ 打不开 '/tmp/mw_mut_bbb/LaunchAgents/other.plist' 未验证\n"
_r7 = _with((set(), SM._fail_lines(_b7, "未验证"), 0), (0, _c7))
_restore()
assert _r7["status"] == "polluted", _r7
assert _r7["line"] and "新增未验证" in _r7["line"], _r7["line"]
print("PASS 7 relative-path-diff-still-pollutes")

# 8) 沙箱根不同、相对路径相同 → 仍判干净（路径漂移不算新增）
_b8 = "[甲]\n ⚠️ 打不开 '/var/folders/ab/cd/T/mw_mut_aaa/LaunchAgents/x.plist' 未验证\n"
_c8 = "[甲]\n ⚠️ 打不开 '/var/folders/ab/cd/T/mw_mut_bbb/LaunchAgents/x.plist' 未验证\n"
_r8 = _with((set(), SM._fail_lines(_b8, "未验证"), 0), (0, _c8))
_restore()
assert _r8["status"] == "clean", _r8
print("PASS 8 mac-tmpdir-root-drift-is-clean")

# 5) `_INJECTORS_SRC` 注册必须真被 apply_mutant 分派（2026-12-07 实测回归）
# 缺陷：apply_mutant 的分派原为**硬编码 3 个名字的元组**，新注入器注册进
# `_INJECTORS_SRC` 后从未被调用 —— apply 落到裸逐字替换返回 True，注入器
# 追加的夹具从未写进沙箱，变异体空转（planmd-pct-read-as-threshold 在
# v5 全量里因此假漏网：单测直接调用注入器通过、框架管线 rc=0 零 ❌）。
# 契约：分派按**注册表成员**判断，注册即生效。
_S5 = tempfile.mkdtemp(prefix="mw_t5_")
atexit.register(shutil.rmtree, _S5, ignore_errors=True)
os.makedirs(os.path.join(_S5, "src"))
open(os.path.join(_S5, "src", "x.py"), "w").write("old = 1\n")
_calls5 = []
def _sentinel5(S, name, old, new, p, sc):
    _calls5.append((name, old, new, sc))
    return "CALLED"
SM._INJECTORS_SRC["__dispatch_probe__"] = _sentinel5
try:
    r = SM.apply_mutant(_S5, "x.py", "old", "new", name="__dispatch_probe__")
finally:
    del SM._INJECTORS_SRC["__dispatch_probe__"]
assert r == "CALLED", (
    f"_INJECTORS_SRC 注册的注入器未被分派（r={r!r}）—— "
    f"分派硬编码名字元组时，注册进表的注入器不生效但 apply 返回 True")
assert _calls5 and _calls5[0][3] == "old = 1\n", _calls5
print("PASS 5 injectors-src-dispatch-registry")

# 6) 注入器两张表与变异体名单的一致性（2026-12-08 独立评审 P3）
# 与本次根因同型：`_INJECTORS_SRC` 的注册曾因分派硬编码而静默失效。
# 这里锁住三条不变量：名单无重名；同一名字不得同时出现在两张注入器表
# （`_INJECTORS` 先查，会把 `_INJECTORS_SRC` 的注册吞掉）；注册不得有
# 名单里不存在的孤儿（改名后忘删注册 = 一段永不执行的死代码）。
_names6 = [m[0] for m in SM.MUTANTS]
assert len(_names6) == len(set(_names6)), "变异体名单有重名"
_overlap6 = set(SM._INJECTORS) & set(SM._INJECTORS_SRC)
assert not _overlap6, (
    f"同一名字同时注册 _INJECTORS 与 _INJECTORS_SRC: {sorted(_overlap6)}"
    f" —— _INJECTORS 先查，后者会静默失效")
_orphan6 = (set(SM._INJECTORS) | set(SM._INJECTORS_SRC)) - set(_names6)
assert not _orphan6, (
    f"注入器表里注册了 MUTANTS 名单中不存在的名字: {sorted(_orphan6)}")
print("PASS 6 injector-tables-consistent")

# 7) ✅ 行不是失败证据；仅毫秒数漂移不得产生「新增未验证」（2026-12-10）
# 现场：全量 422 条全抓住，但空操作对照被误判 —— 基线「✅ AI 计时口径自洽
# （桩调用记下 4ms…）」、对照「…0ms…」。该段里先有一条「未验证」行，续行
# 归并（只判「首字符是空白」）把后面**每条**缩进 ✅ 行都逐行收进命中集合，
# 数字一漂移就差集成「新增未验证行」→ 整轮判废且不回写基线（另一根因见 8）。
_out7a = ("[甲]\n ⚠️ 某检查本轮未验证（a）\n ✅ 桩调用记下 0ms，量级正常\n")
_s7a = SM._fail_lines(_out7a, "未验证")
assert ("[甲]", "⚠️ 某检查本轮未验证（a）") in _s7a, _s7a
assert not any(_t.startswith("✅") for _s, _t in _s7a), (
    f"✅ 结论行被收进失败命中集合（续行归并过宽）：{sorted(_t for _s, _t in _s7a)}")
_out7b = _out7a.replace("0ms", "4ms")
assert SM._fail_lines(_out7b, "未验证") == _s7a, (
    "仅毫秒数漂移（4ms vs 0ms）就产生了「新增未验证」条目 —— "
    "空操作对照会再次被误判")
# 对照的基线失控形态：✅ 行紧随 ⚠️ 未验证行，在旧实现里整段被扫入
assert SM._fail_lines("[甲]\n ⏭️ y 未验证\n ✅ z\n", "未验证") == {
    ("[甲]", "⏭️ y 未验证")}, "✅ 行仍在续行归并里"
print("PASS 7 verdict-not-evidence")

# 8) 时长归一化必须覆盖毫秒（2026-12-10 根因二）
assert SM._DUR_RE.sub("<时长>", "记下 4ms") == "记下 <时长>", (
    "ms 未归一化 —— 实测毫秒数每轮都不同")
assert SM._DUR_RE.sub("<时长>", "记下 120 毫秒") == "记下 <时长>", (
    "毫秒（中文单位）未归一化")
assert SM._DUR_RE.sub("<时长>", "静默 382 分钟") == "静默 <时长>", (
    "原有分钟归一化回归")
print("PASS 8 dur-ms-normalized")

# 9) 反向保护：跨行锚依赖的**明细续行归并**不得被 7 的排除误伤
# （2026-11-16 修复：must_contain 常驻明细行里，如 [常量一致性] 的
#  「兜底副本过期 _FALLBACK_MAX_PUSH: analyze=10 vs 兜底=6」）
_s9 = SM._fail_lines("[甲]\n ❌ 标题（明细见下）：\n     兜底副本过期 X: a=10 vs b=6\n",
                     "❌")
assert ("[甲]", "兜底副本过期 X: a=10 vs b=6") in _s9, (
    f"明细续行没被收进命中集合 —— 2026-11-16 的跨行锚修复被误伤：{_s9}")
print("PASS 9 continuation-detail-still-merged")

print("\n全部通过")
