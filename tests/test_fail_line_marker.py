"""❌ 失败行的判据必须是**行首标记**，不是"行内出现"（2026-12-07 实测）。

缺陷：`selfcheck.py` 的 [投递结果] 段在"当日有结构缺段轮"时会打印一行
ℹ️ 说明，正文里带「不置❌」字样：

    ℹ️  结构缺段：当日 1/13 轮（8%）—— …（设计内取舍，不置❌）

所有"按含 ❌ 收集失败行"的代码都把它当成一条失败行：

  · 变异基线闸门（`_fail_lines`）：rc=0 的干净基线被判「❌ 行数=2」——
    ℹ️ 行本身，加上紧随其后的 ✅ 槽位投递行被当成它的缩进续行 ——
    整轮回归当场中止（实测 2026-12-07 16:00 全量那次）；
  · 自检告警（`_current_run_fail_lines`）：rc=1 时「首个失败」与去重
    指纹会取到这条 ℹ️ 文案而不是真缺陷 —— [投递结果] 段之后还有
    [检查项可失败性]/[主链路存活] 等段，槽位漏投的 ❌ 也排在该 ℹ️ 行
    之后，正好是最需要告警讲清楚的日子。

修法：❌ 是**行首机器标记**（自检所有真失败行格式都是 `  ❌ …`，生产
模块从不向自检输出打印 ❌），判定只认 `strip().startswith("❌")`；
散文引用不再计数。同时把 ℹ️ 文案里的 ❌ 字样换成「不算失败」——告警
正文本身就叫用户 `grep ❌` 定位，非失败行不得携带该字形。
"""
import os, sys, tempfile, atexit, shutil, hashlib, re

if "MW_DIR" not in os.environ:
    _td = tempfile.mkdtemp(prefix="mw_t_")
    os.environ["MW_DIR"] = _td
    atexit.register(shutil.rmtree, _td, ignore_errors=True)

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))

import selfcheck_mutation as SM

_n = 0
def check(cond, msg):
    global _n
    _n += 1
    if not cond:
        raise AssertionError(f"[{_n}] {msg}")
    print(f"PASS {_n} {msg}")

# ---------- ① 变异框架：散文引用 ❌ 不是失败行 ----------
_prose = (
    "[投递结果]\n"
    "  ℹ️  结构缺段：当日 1/13 轮（8%）—— 重写空产出时回退了首版，"
    "消息比完整稿少一个必带段（设计内取舍，不置❌）\n"
    "  ✅ 槽位投递：滚动 24h 窗内此刻尚无槽位到达应推时刻"
    "（开盘前/盘前时段属预期）\n"
)
check(SM._fail_lines(_prose, "❌") == set(),
      "ℹ️/✅ 行正文引用 ❌ 不得计为失败行（基线闸门误判的直接来源）")
check(SM.bad_sections(_prose) == set(),
      "bad_sections 不得把含散文 ❌ 的段记为命中段")
check(SM._first_fail_detail(_prose) == "",
      "散文 ❌ 行不得被当成「首条失败明细」")
check(SM._n_fail_lines(_prose) == 0,
      "真正的 ❌ 失败行数为 0")

# ---------- ② 真失败行仍按行首标记计数（含缩进续行合并） ----------
_genuine = (
    "[常量一致性]\n"
    "  ❌ 常量漂移\n"
    "      兜底副本过期 _FALLBACK_MAX_PUSH: analyze=10 vs 兜底=6\n"
    "  ℹ️  说明行引用 ❌ 不算失败\n"
)
_h = SM._fail_lines(_genuine, "❌")
check(("[常量一致性]", "❌ 常量漂移") in _h,
      "行首 ❌ 的真失败行必须被收集")
check(("[常量一致性]",
       "兜底副本过期 _FALLBACK_MAX_PUSH: analyze=10 vs 兜底=6") in _h,
      "失败行的缩进续行仍并入同一失败项（2026-11-16 判据）")
check(len(_h) == 2, f"散文行不得额外计入（实得 {len(_h)} 项）")
check(SM.bad_sections(_genuine) == {"[常量一致性]"},
      "真失败仍归到所属段")
check(SM._first_fail_detail(_genuine) == "❌ 常量漂移",
      "首条失败明细仍取行首 ❌ 行")
check(SM._n_fail_lines(_genuine) == 1,
      "真失败行计数只数行首标记")

# ---------- ③ 自检告警：首个失败与去重指纹只认行首 ❌ ----------
import selfcheck as SF

_f = os.path.join(os.environ["MW_DIR"], "sc_fixture.out")
with open(_f, "w", encoding="utf-8") as _fh:
    _fh.write(
        "=== 盯盘系统自检 · 2026-12-07 09:04:00 ===\n"
        "[投递结果]\n"
        "  ℹ️  结构缺段：当日 1/13 轮（8%）—— 重写空产出时回退了首版"
        "（设计内取舍，不算失败）\n"
        # ⚠️ 历史文案回归样例（2026-12-07 S1 复评 P3）：现行文案已去掉
        # ❌ 字形，但判据不能依赖文案——这里故意放一条**带散文 ❌ 的
        # ℹ️ 行**，回退成"行内含 ❌"判定时本文件必须变红。
        "  ℹ️  结构缺段（旧文案样例）：当日 1/13 轮 —— 设计内取舍，不置❌\n"
        "  ✅ 槽位投递：滚动 24h 窗内此刻尚无槽位到达应推时刻\n"
        "[检查项可失败性]\n"
        "  ❌ 3 处检查项无法失败\n"
        "总体: ⚠️  有异常，见上\n")

_cur = SF._current_run_fail_lines(_f)
check(_cur == ["❌ 3 处检查项无法失败"],
      f"「本轮失败行」只能含行首 ❌ 行（实得 {_cur!r}）")
_msg = SF._alert_msg(1, _cur)
check("❌ 3 处检查项无法失败" in _msg and "结构缺段" not in _msg,
      "告警正文的「首个失败」必须是真缺陷，不是 ℹ️ 说明行")
_sig = SF._alert_sig(1, _f)
_norm = re.sub(r"\d+", "N", "❌ 3 处检查项无法失败")
check(_sig == "1:" + hashlib.sha1(_norm.encode("utf-8")).hexdigest()[:12],
      "去重指纹必须按真缺陷行计算（ℹ️ 行会让同一缺陷换键或不同缺陷同键）")

# ---------- ④ 自检文案：非失败行不得携带 ❌ 字形 ----------
_src_sc = open(os.path.join(ROOT, "src", "selfcheck.py"),
               encoding="utf-8").read()
check("不置❌" not in _src_sc,
      "自检文案仍含「不置❌」—— 该字形已被多处机器判据占用，"
      "非失败行不得携带")
check("设计内取舍，不算失败" in _src_sc,
      "结构缺段的 ℹ️ 文案缺少「不算失败」措辞（人类读者要知道这不是缺陷）")

print(f"\nALL PASS ({_n} 断言)")
