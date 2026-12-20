"""自检探针不得污染云端兜底的生产状态（2026-12-19 P1）。

## 现场

`[实测]` 2026-12-19 生产容器（`ubuntu-dev-04`）：

· `keenable_usage.json` 当日 n=3，正好等于 3 轮自检（00:38 / 08:30 / 10:43）
  —— 生产取数**一次都没调用 keenable**（firecrawl 都成功了）；
· `keenable_fail.json` n=11（连续失败计数），`until` 被推到 now+900s
  → **每轮自检后 keenable 第三级兜底被按停 15 分钟**；
· `fallback_stats.json`：`keenable fail=3`、`firecrawl fail=3`（各有一轮自检
  写进来的假失败）→ 面板/自检打印的「云端兜底健康度」是假数字。

根因两条：

1. `[JSON 形状契约]` 的 502 探针只桩了 `proxy_get` / `firecrawl_get`，
   漏了第三级 `keenable_get` —— 假 502 页走到 keenable 的失败记账：
   `_kc_usage_take()` 扣当日额度、`_kc_fail_bump()` 武装 900s 冷却、
   `_fb_stat("keenable", False)` 写假 fail；
2. `[跨进程冷却]` 的探针调 `M._fc_fail_set(time.time()+12345)` 时只重定向了
   `_FC_FAIL_FILE`，没管 `_fc_fail_set` 里那句 `_fb_stat("firecrawl", False)`
   → 每轮自检往生产 `fallback_stats.json` 写一条假 firecrawl 失败。

## 判据（测试驱动两个探针的**新抽出的模块级行为函数**）

· 跑之前先做对照：直接调 `keenable_get` 会写出那三份文件（证明沙箱能抓到污染）；
· 跑 `_probe_shape_502` / `_probe_cooldown` 后：三份生产云端状态**零新增**、
  探针文件无残留、常量指回生产；
· 探针本身仍非空转（`_probe_shape_502` 真调了 subprocess、返回空问题清单）；
· 探针期间**不得真的进入**三个云端 getter（用例装 spy 验证）；
· 行为级绊线 `_cloud_state_guard()`：不看常量、只看结果 —— 生产那四份
  云端状态文件在探针前后必须逐字节一致；故意写生产文件时绊线点名那个文件；
· AST 接线：`_main` 真的调用这两个函数、`_probe_shape_502` 里有三条重定向、
  两个探针函数体里都调了 `_cloud_state_guard()`。
"""
import ast
import json
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_sc_cloud_")
os.environ["MW_DIR"] = _SANDBOX
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_SANDBOX, _d), exist_ok=True)
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


import marketlib as M  # noqa: E402
import selfcheck as SC  # noqa: E402

_CACHE = os.path.join(_SANDBOX, "state", "cache")
_STATE = os.path.join(_SANDBOX, "state")
_HIST = os.path.join(_SANDBOX, "state", "history")
# 与源码 `_PROD_STATE_FILES` 同口径（缓存目录 + 状态目录 + 流水目录）。
_CLOUD_FILES = (("cache", "fallback_stats.json"),
                ("cache", "firecrawl_fail.json"),
                ("cache", "keenable_fail.json"),
                ("cache", "keenable_usage.json"),
                ("cache", "none_ts.json"),
                ("cache", "ai_fail.json"),
                ("state", "feed_health.json"),
                ("state", "pending.json"),
                ("hist", "runs.jsonl"),
                ("hist", "pushes.jsonl"),
                ("hist", "beat.json"))
_CACHE_NAMES = tuple(_n for _k, _n in _CLOUD_FILES if _k == "cache")


def _path(kind, name):
    return os.path.join({"cache": _CACHE, "state": _STATE,
                         "hist": _HIST}[kind], name)


def _snap():
    out = {}
    for _kind, _n in _CLOUD_FILES:
        _p = _path(_kind, _n)
        if os.path.exists(_p):
            with open(_p, "rb") as _f:
                out[_n] = _f.read()
    return out


def _leftovers():
    return sorted(f for f in os.listdir(_CACHE)
                  if f.startswith("_sc_") or "probe" in f)


# keenable_get 开头的 CLI 存在性检查必须通过，否则「没桩 keenable_get」这个
# 缺陷在沙箱里根本走不到记账分支（测试会变成空转）。
_FAKE_CLI = os.path.join(_SANDBOX, "fake-keenable")
with open(_FAKE_CLI, "w", encoding="utf-8") as _f:
    _f.write("#!/bin/sh\nexit 0\n")
os.chmod(_FAKE_CLI, 0o755)
M._KEENABLE_CLI = _FAKE_CLI

# 0. 对照：沙箱里的「生产路径」确实可写 —— 直接调 keenable_get 应当产出
#    usage/fail/stats 三份文件，证明下面的「零新增」断言有牙齿。
M.keenable_get("https://control-test.example/x", timeout=5)
_ctl = _snap()
check("keenable_usage.json" in _ctl and "keenable_fail.json" in _ctl,
      f"对照组没写出 keenable 状态（沙箱不可检测污染）：{sorted(_ctl)}")
check("fallback_stats.json" in _ctl
      and "keenable" in json.loads(_ctl["fallback_stats.json"]),
      f"对照组没写出 fallback_stats：{sorted(_ctl)}")
for _kind, _n in _CLOUD_FILES:
    try:
        os.remove(_path(_kind, _n))
    except OSError:
        pass
M._kc_calls[0] = 0
check(_snap() == {}, f"对照组清理失败：{_snap()}")
check(_leftovers() == [], f"对照组留下文件：{_leftovers()}")

# 1. 装 spy：探针期间三个云端 getter 一个都不该被真的调用（必须被桩掉）
_calls = {"proxy": 0, "firecrawl": 0, "keenable": 0}
_orig = {}


def _spy(name):
    def _f(*a, **k):
        _calls[name] += 1
        return None
    return _f


for _k, _attr in (("proxy", "proxy_get"), ("firecrawl", "firecrawl_get"),
                  ("keenable", "keenable_get")):
    _orig[_attr] = getattr(M, _attr)
    setattr(M, _attr, _spy(_k))

# 2. [JSON 形状契约] 的行为探针
_bad = SC._probe_shape_502(M)
check(isinstance(_bad, list), f"形状探针返回值不对：{_bad!r}")
check(_bad == [], f"形状探针在沙箱里报问题：{_bad}")
check(_calls == {"proxy": 0, "firecrawl": 0, "keenable": 0},
      f"形状探针仍然调用了云端通道（没桩掉）：{_calls}"
      f" —— 假 502 页会走进真实额度/冷却/统计记账")
_after = _snap()
check(_after == {},
      f"形状探针污染了生产云端状态：{sorted(_after)}")
check(_leftovers() == [], f"形状探针留下临时文件：{_leftovers()}")
check(M._FB_STATS_FILE == os.path.join(_CACHE, "fallback_stats.json")
      and M._KC_FAIL_FILE == os.path.join(_CACHE, "keenable_fail.json")
      and M._KC_USAGE_FILE == os.path.join(_CACHE, "keenable_usage.json"),
      "形状探针跑完后云端状态常量没还原到生产路径")

# 3. [跨进程冷却] 的行为探针
_calls.update({"proxy": 0, "firecrawl": 0, "keenable": 0})
_cd = SC._probe_cooldown(M)
check(isinstance(_cd, list) and _cd == [],
      f"冷却探针在沙箱里报问题：{_cd}")
_after = _snap()
check("fallback_stats.json" not in _after,
      "冷却探针把假 firecrawl 失败写进了生产 fallback_stats.json"
      f"：{_after}")
check(_after == {}, f"冷却探针污染了生产云端状态：{sorted(_after)}")
check(_leftovers() == [], f"冷却探针留下临时文件：{_leftovers()}")
check(M._FC_FAIL_FILE == os.path.join(_CACHE, "firecrawl_fail.json")
      and M._FB_STATS_FILE == os.path.join(_CACHE, "fallback_stats.json"),
      "冷却探针跑完后常量没还原到生产路径")

# 还原 spy
for _attr, _v in _orig.items():
    setattr(M, _attr, _v)

# 3b. 行为级绊线 `_cloud_state_guard()`：只看生产文件动没动
_g0 = SC._cloud_state_guard()
check(_g0.check() == [], f"生产文件未改动时绊线误报：{_g0.problems}")

#   故意改一次生产 fallback_stats：绊线必须点名那个文件
_sentinel = os.path.join(_CACHE, "fallback_stats.json")
with open(_sentinel, "w", encoding="utf-8") as _f:
    _f.write('{"day": "2026-12-19", "sentinel": 1}')
_g1 = SC._cloud_state_guard()
with open(M._FB_STATS_FILE, "w", encoding="utf-8") as _f:
    _f.write('{"day": "2026-12-19", "sentinel": 1, "firecrawl": {"fail": 1}}')
_probs = _g1.check()
check(len(_probs) == 1 and "fallback_stats.json" in _probs[0],
      f"绊线没抓到生产 fallback_stats 被改：{_probs}")

#   种下生产哨兵后再跑两个探针：哨兵必须逐字节不变（这是"重定向清单漏了"
#   也兜得住的那一层：不看常量，只看文件）
for _kind, _n in _CLOUD_FILES:
    try:
        os.remove(_path(_kind, _n))
    except OSError:
        pass
with open(_sentinel, "w", encoding="utf-8") as _f:
    _f.write('{"day": "2026-12-19", "firecrawl": {"fail": 0}}')
with open(os.path.join(_CACHE, "keenable_usage.json"), "w",
          encoding="utf-8") as _f:
    _f.write('{"date": "2026-12-19", "n": 5}')
_seed = _snap()
_sh_probs = SC._probe_shape_502(M)
_cd_probs = SC._probe_cooldown(M)
check(_sh_probs == [] and _cd_probs == [],
      f"有生产哨兵时探针报问题：{_sh_probs} / {_cd_probs}")
check(_snap() == _seed,
      f"探针改动了生产云端状态哨兵：{ {k: v[:80] for k, v in _snap().items()} }")
for _kind, _n in _CLOUD_FILES:
    try:
        os.remove(_path(_kind, _n))
    except OSError:
        pass

# 3b-2. `MW_NO_CLOUD=1` 不能让冷却探针空转（变异回归实测踩到：
#      沙箱用它挡付费调用 → firecrawl_get 在冷却判断之前就返回 None →
#      "冷却期内不得发包"的行为判据变空转 → `fc-fail-not-persisted` 变异体
#      在沙箱里漏网）。判据：把 `_fc_fail_set` 桩成不落盘（= 那个变异体），
#      探针**必须**报"冷却期内仍发起了 N 次 firecrawl 调用"。
_orig_fcset = M._fc_fail_set
_saved_nc = os.environ.get("MW_NO_CLOUD")
try:
    os.environ["MW_NO_CLOUD"] = "1"
    M._fc_fail_set = lambda *a, **k: None      # 变异体：冷却不落盘
    _cd_nc = SC._probe_cooldown(M)
    check(any("冷却期内仍发起了" in _x for _x in _cd_nc),
          f"MW_NO_CLOUD=1 时冷却探针对「不落盘」变异体空转了：{_cd_nc}")
finally:
    M._fc_fail_set = _orig_fcset
    if _saved_nc is None:
        os.environ.pop("MW_NO_CLOUD", None)
    else:
        os.environ["MW_NO_CLOUD"] = _saved_nc

# 3b-3. 异常路径不得把 `MW_NO_CLOUD` 丢在探针里（2026-12-20 评审 P2-1）：
#      pop 必须在 `try:` 紧前 —— 之前它在 ast 解析块之前，那几步抛异常
#      不会走 finally → 沙箱随后失去云端关闭标志、可能真发付费请求。
import builtins as _bi
_orig_bopen = _bi.open


def _boom_open(*_a, **_k):
    if _a and str(_a[0]).endswith("marketlib.py"):
        raise OSError("simulated open failure")
    return _orig_bopen(*_a, **_k)


_saved_nc3 = os.environ.get("MW_NO_CLOUD")
try:
    os.environ["MW_NO_CLOUD"] = "1"
    _bi.open = _boom_open
    try:
        SC._probe_cooldown(M)
    except OSError:
        pass
    check(os.environ.get("MW_NO_CLOUD") == "1",
          "冷却探针在异常路径把 MW_NO_CLOUD 丢了（finally 没覆盖到 pop）")
finally:
    _bi.open = _orig_bopen
    if _saved_nc3 is None:
        os.environ.pop("MW_NO_CLOUD", None)
    else:
        os.environ["MW_NO_CLOUD"] = _saved_nc3

# 3b-4. 没装 firecrawl/node CLI 的宿主上，探针的行为判据也得能走到
#      （2026-12-20 评审 P2-3）：`firecrawl_get` 在冷却判断之后还有一道
#      「CLI 路径存在吗」的闸门 —— 不走真 CLI 的宿主会在这里 return None，
#      于是永远报不出「冷却期内仍发起了」。
_orig_fcset2 = M._fc_fail_set
_orig_node2, _orig_cli2 = M._FIRECRAWL_NODE, M._FIRECRAWL_CLI
try:
    M._fc_fail_set = lambda *a, **k: None      # 变异体：冷却不落盘
    M._FIRECRAWL_NODE = "/nonexistent/node"
    M._FIRECRAWL_CLI = "/nonexistent/firecrawl"
    _cd_nocli = SC._probe_cooldown(M)
    check(any("冷却期内仍发起了" in _x for _x in _cd_nocli),
          f"无 CLI 宿主上冷却探针空转了：{_cd_nocli}")
    check(M._FIRECRAWL_NODE == "/nonexistent/node"
          and M._FIRECRAWL_CLI == "/nonexistent/firecrawl",
          "探针没有还原 _FIRECRAWL_NODE/_FIRECRAWL_CLI")
finally:
    M._fc_fail_set = _orig_fcset2
    M._FIRECRAWL_NODE, M._FIRECRAWL_CLI = _orig_node2, _orig_cli2

# 3c. 绊线覆盖面：不止云端四份 —— none_ts/ai_fail/feed_health/pending
#     这四份在项目历史上都被探针写脏过（2026-10-26 / 10-30 / 12-02），
#     现在也要被绊线看着。
_g2 = SC._cloud_state_guard()
_EXTRA = (("cache", "none_ts.json"), ("cache", "ai_fail.json"),
          ("state", "feed_health.json"), ("state", "pending.json"),
          ("hist", "runs.jsonl"), ("hist", "pushes.jsonl"),
          ("hist", "beat.json"))
for _kind, _n in _EXTRA:
    with open(_path(_kind, _n), "w", encoding="utf-8") as _f:
        _f.write('{"probe": 1}')
_p2 = _g2.check()
_p2txt = " ".join(_p2)
check(len(_p2) == len(_EXTRA)
      and all(_n in _p2txt for _k, _n in _EXTRA),
      f"绊线没覆盖到告警静默戳/AI 熔断/板块源/业务状态/流水：{_p2}")
for _kind, _n in _CLOUD_FILES:
    try:
        os.remove(_path(_kind, _n))
    except OSError:
        pass

# 4. AST 接线：`_main` 真的调用这两个函数（纯函数测试抓不到「没接线」）
_src = open(os.path.join(_ROOT, "src", "selfcheck.py"), encoding="utf-8").read()
_tree = ast.parse(_src)
_main = None
_shape_fn = None
for _n in _tree.body:
    if isinstance(_n, ast.FunctionDef) and _n.name == "_main":
        _main = _n
    if isinstance(_n, ast.FunctionDef) and _n.name == "_probe_shape_502":
        _shape_fn = _n
check(_main is not None and _shape_fn is not None, "selfcheck 源码结构变了")
_calls_in_main = {_n.func.id for _n in ast.walk(_main)
                  if isinstance(_n, ast.Call)
                  and isinstance(_n.func, ast.Name)}
check("_probe_shape_502" in _calls_in_main,
      "没接线：_main 没有调用 _probe_shape_502")
check("_probe_cooldown" in _calls_in_main,
      "没接线：_main 没有调用 _probe_cooldown")
_redir_in_shape = {_n.args[1].value for _n in ast.walk(_shape_fn)
                   if isinstance(_n, ast.Call)
                   and isinstance(_n.func, ast.Name)
                   and _n.func.id == "_redirect"
                   and len(_n.args) >= 2
                   and isinstance(_n.args[1], ast.Constant)}
check({"_FB_STATS_FILE", "_KC_FAIL_FILE", "_KC_USAGE_FILE"} <= _redir_in_shape,
      f"形状探针缺少云端状态重定向：{_redir_in_shape}")
_cooldown_fn = None
for _n in _tree.body:
    if isinstance(_n, ast.FunctionDef) and _n.name == "_probe_cooldown":
        _cooldown_fn = _n
check(_cooldown_fn is not None, "selfcheck 源码结构变了（没有 _probe_cooldown）")
for _fn, _nm in ((_shape_fn, "_probe_shape_502"),
                 (_cooldown_fn, "_probe_cooldown")):
    _wired = any(isinstance(_n, ast.Call)
                 and isinstance(_n.func, ast.Name)
                 and _n.func.id == "_cloud_state_guard"
                 for _n in ast.walk(_fn))
    check(_wired, f"{_nm} 没挂 _cloud_state_guard()（行为级绊线断了）")

print(f"ALL PASS ({_ok} 断言)")
