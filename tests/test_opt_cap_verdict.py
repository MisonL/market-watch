"""可选能力（云端兜底 / AI CLI）缺失时的红绿判据 —— `_opt_cap_verdict`。

背景（2026-12-08，Docker 首跑实测）：容器/新用户从没装过 firecrawl /
keenable / claude CLI。原自检「缺了就 ❌」：
  · 新用户第一天起 rc=1，且每日告警常亮 —— 对**从未部署**的可选件，
    这不是故障，是部署形态（与同段「未配置代理 → ℹ️」同级）；
  · 但一律不红又会把 2026-10-23 那类事故（nvm 升级把 firecrawl 路径
    整个带走、云端兜底静默报废）藏起来。
判据：**有使用痕迹才置红**（evidence = FIRECRAWL_API_KEY / 失败记录、
keenable 用量文件、~/.claude / ANTHROPIC_API_KEY），从未部署 → 灰。
"""
import os, sys, tempfile, atexit, shutil

_TD = tempfile.mkdtemp(prefix="mw_t_ocv_")
os.environ["MW_DIR"] = _TD          # paths/marketlib 的缓存路径落沙箱
atexit.register(shutil.rmtree, _TD, ignore_errors=True)

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))

import selfcheck as SF
import marketlib as ML

_n = 0
def check(cond, msg):
    global _n
    _n += 1
    if not cond:
        raise AssertionError(f"[{_n}] {msg}")
    print(f"PASS {_n} {msg}")

V = SF._opt_cap_verdict

# ---------- ① 纯判据：两边的边界 ----------
check(V(True, False) == "ok", "在位（无痕迹）→ ok")
check(V(True, True) == "ok", "在位 + 有痕迹 → ok")
check(V(False, True) == "red",
      "缺失但有使用痕迹 → red（nvm 升级事故形态：用过、后来坏了）")
check(V(False, False) == "info",
      "缺失且无任何痕迹 → info（从未部署，与「未配置代理」同级）")
check(V(False, "x") == "red", "evidence 为真值串同样置红（truthiness 口径）")

# ---------- ② 证据判定：firecrawl（失败/成功记录、API key、凭据目录）----------
# 沙箱里 marketlib 的 _FC_FAIL_FILE 就在 MW_DIR 下，可控；凭据目录在
# HOME 下，必须把 HOME 也指到空目录（否则本机真实凭据会让「无证据」恒绿——
# run_all 环境下实测过）。
check(os.path.abspath(ML._FC_FAIL_FILE).startswith(os.path.abspath(_TD)),
      "沙箱纪律：_FC_FAIL_FILE 必须落在临时 MW_DIR 内")
_ff = ML._FC_FAIL_FILE
os.makedirs(os.path.dirname(_ff), exist_ok=True)
_old_key = os.environ.pop("FIRECRAWL_API_KEY", None)
_h_fc = tempfile.mkdtemp(prefix="mw_home_fc_", dir=_TD)
_old_home_fc = os.environ.get("HOME")
os.environ["HOME"] = _h_fc
try:
    check(SF._opt_cap_evidence("firecrawl") is False,
          "无记录、无 API key、无凭据目录 → 无证据（容器/新用户）")
    open(_ff, "w").write("{}")
    check(SF._opt_cap_evidence("firecrawl") is True,
          "存在失败记录文件 → 有证据（至少真实调用过）")
    os.unlink(_ff)
    os.environ["FIRECRAWL_API_KEY"] = "x"
    check(SF._opt_cap_evidence("firecrawl") is True,
          "显式配置 FIRECRAWL_API_KEY → 有证据")
    del os.environ["FIRECRAWL_API_KEY"]

    # 成功调用也留证据（2026-12-08 Codex 评审 P1：原实现"成功只清计数、
    # 从不建文件"→ 用过 firecrawl 但从没失败的机器，在 nvm 升级丢 CLI 后
    # 会被判 info 静默降级）。`_fc_ok` 现在成功也落盘。
    ML._fc_ok()
    check(os.path.exists(_ff) and SF._opt_cap_evidence("firecrawl") is True,
          "成功的 firecrawl 调用必须留使用证据（_fc_ok 落盘 ok_ts）")
    os.unlink(_ff)

    # CLI 自己的凭据配置目录同样是证据（凭据常驻这里而非环境变量）
    os.makedirs(os.path.join(_h_fc, "Library", "Application Support",
                             "firecrawl-cli"))
    check(SF._opt_cap_evidence("firecrawl") is True,
          "CLI 凭据目录存在（~/Library/Application Support/firecrawl-cli）"
          " → 有证据")
finally:
    if _old_home_fc is None:
        os.environ.pop("HOME", None)
    else:
        os.environ["HOME"] = _old_home_fc
    if _old_key is not None:
        os.environ["FIRECRAWL_API_KEY"] = _old_key
    try:
        os.unlink(_ff)
    except OSError:
        pass

# ---------- ③ 证据判定：keenable（用量文件）----------
_kf = ML._KC_USAGE_FILE
check(SF._opt_cap_evidence("keenable") is False, "无用量文件 → 无证据")
os.makedirs(os.path.dirname(_kf), exist_ok=True)
open(_kf, "w").write("{}")
try:
    check(SF._opt_cap_evidence("keenable") is True,
          "存在用量文件 → 有证据（该能力曾被真实使用）")
finally:
    os.unlink(_kf)

# ---------- ④ 证据判定：claude（~/.claude / API key）----------
_old_home = os.environ.get("HOME")
_old_ak = os.environ.pop("ANTHROPIC_API_KEY", None)
_home = tempfile.mkdtemp(prefix="mw_home_", dir=_TD)
try:
    os.environ["HOME"] = _home
    check(SF._opt_cap_evidence("claude") is False,
          "空 HOME、无 API key → 无证据（容器默认形态）")
    os.makedirs(os.path.join(_home, ".claude"))
    check(SF._opt_cap_evidence("claude") is True,
          "~/.claude 存在 → 有证据（CLI 曾配置过）")
    shutil.rmtree(os.path.join(_home, ".claude"))
    os.environ["ANTHROPIC_API_KEY"] = "x"
    check(SF._opt_cap_evidence("claude") is True,
          "ANTHROPIC_API_KEY 已配置 → 有证据（AI 是明确意图）")
    del os.environ["ANTHROPIC_API_KEY"]
finally:
    if _old_home is None:
        os.environ.pop("HOME", None)
    else:
        os.environ["HOME"] = _old_home
    if _old_ak is not None:
        os.environ["ANTHROPIC_API_KEY"] = _old_ak

# ---------- ⑤ 接线：三处可选能力都走判据，且判据有判别力块 ----------
_src = open(os.path.join(ROOT, "src", "selfcheck.py"), encoding="utf-8").read()
# 正确接线时 "_opt_cap_verdict(" 出现 5 次 = def 行 + firecrawl/keenable/
# claude 三处 + 判据块构造值循环（评审 P3：门槛低于此值会容错一个缺失接线）
check(_src.count("_opt_cap_verdict(") >= 5,
      "判据出现次数不足（应为 def + 三处接线 + 判据块 = 5）—— "
      "firecrawl/keenable/claude 没都接上")
check("[可选能力判据]" in _src,
      "缺判别力块 [可选能力判据]（变异回归将无射程）")
check("_opt_cap_evidence(\"firecrawl\")" in _src
      and "_opt_cap_evidence(\"keenable\")" in _src
      and "_opt_cap_evidence(\"claude\")" in _src,
      "三个可选能力的证据判定没有各就各位")
check("❌ firecrawl CLI 缺失" in _src and "❌ keenable CLI 缺失" in _src
      and "❌ 未找到 claude CLI" in _src,
      "red 分支的原 ❌ 文案必须保留（有痕迹缺失时仍要能 grep 到）")
# 三个状态写者必须走共享 flock（2026-12-08 复评 P1：无锁读改写会让
# 成功方用旧快照覆盖失败方的 until）。def 1 处 + 调用 3 处。
_ml_src = open(os.path.join(ROOT, "src", "marketlib.py"),
               encoding="utf-8").read()
check(_ml_src.count("_fc_state_update(") >= 4,
      "firecrawl 状态写者没有都走 _fc_state_update —— "
      "成功/失败的并发读改写会丢冷却")

print(f"\nALL PASS ({_n} 断言)")
