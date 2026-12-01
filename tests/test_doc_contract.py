"""文档契约：文档里写的路径 / 环境变量 / 测试入口必须真的存在（2026-12-01）。

## 为什么加这条（来自同行复盘的经验）

对方的做法是「文档即代码」：每篇带 frontmatter，`code_anchor` 必须指向
真实存在的路径，CI 跑 `check_docs.py` 校验文档里写的表名/事件名/工具名
与代码一致，漂移就红。

本仓库没有 frontmatter，但有同一类漂移风险，而且**已经发生过性质相同的
事故**：`hot.brief()` 在文档与注释里被当成"真正在用的格式化函数"，
实际全库零调用点 —— 修正写进了死代码，永远不生效。

## 判据（全部只读、不联网）

1. 文档里反引号包住的**仓库内路径**必须存在
2. 文档里提到的 `MW_*` 环境变量必须在源码里真的被读
3. 文档里提到的测试入口 `tests/xxx.py` 必须存在
4. 文档里提到的方法名 `mod.func()` 必须真的在源码里定义

判据 4 是针对 `hot.brief()` 那次的：**文档说它有用，实际是死代码**。

⚠️ 只检查"能机械判定"的形态。文档里讲的道理、示例代码、外部 URL
一律不查 —— 那需要理解语义，硬查只会产生噪音。
"""
import os
import re
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_ok = 0
_bad = []


def check(cond, msg):
    global _ok
    if not cond:
        _bad.append(msg)
    else:
        _ok += 1


DOCS = [p for p in ("README.md", "CONTRIBUTING.md")
        if os.path.exists(os.path.join(_ROOT, p))]
check(len(DOCS) >= 1, "找不到任何文档（README.md / CONTRIBUTING.md）")

# ---------- 收集源码里的标识符 ----------
_src_all = ""
_defs = set()
for _dir, _sub, _files in os.walk(os.path.join(_ROOT, "src")):
    for _f in _files:
        if not _f.endswith(".py"):
            continue
        try:
            _t = open(os.path.join(_dir, _f), encoding="utf-8").read()
        except Exception:
            continue
        _src_all += _t
        _defs.update(re.findall(r"^\s*def\s+(\w+)", _t, re.M))

# ---------- 1. 反引号里的仓库内路径 ----------
_PATH_RE = re.compile(r"`([A-Za-z0-9_][A-Za-z0-9_./-]*\.(?:py|sh|json|yaml|yml|md))`")
_ALLOW_ABS = ("/app", "~/.market-watch")     # 文档里讲部署容器/安装目录，不是仓库内路径
for _d in DOCS:
    _txt = open(os.path.join(_ROOT, _d), encoding="utf-8").read()
    for _p in sorted(set(_PATH_RE.findall(_txt))):
        if _p.startswith(_ALLOW_ABS):
            continue
        # 支持 `plan.md` 这种只写文件名的（README 里与 `conf/plan.md` 并列出现）
        _hit = (os.path.exists(os.path.join(_ROOT, _p))
                or os.path.exists(os.path.join(_ROOT, "src", _p))
                or os.path.exists(os.path.join(_ROOT, "conf", _p))
                or os.path.exists(os.path.join(_ROOT, "tests", _p))
                or os.path.exists(os.path.join(_ROOT, "docker", _p)))
        check(_hit, f"{_d}: 引用了不存在的路径 `{_p}`")

# ---------- 2. MW_* 环境变量必须真的被读 ----------
_ENV_RE = re.compile(r"\bMW_[A-Z0-9_]+\b")
for _d in DOCS:
    _txt = open(os.path.join(_ROOT, _d), encoding="utf-8").read()
    for _v in sorted(set(_ENV_RE.findall(_txt))):
        check(_v in _src_all,
              f"{_d}: 提到环境变量 {_v}，但源码里没有任何地方读它")

# ---------- 3. 文档里的 tests/xxx.py 必须存在 ----------
_TEST_RE = re.compile(r"\btests/([A-Za-z0-9_]+\.py)\b")
for _d in DOCS:
    _txt = open(os.path.join(_ROOT, _d), encoding="utf-8").read()
    for _t in sorted(set(_TEST_RE.findall(_txt))):
        check(os.path.exists(os.path.join(_ROOT, "tests", _t)),
              f"{_d}: 提到测试 tests/{_t}，但文件不存在")

# ---------- 4. 文档里的 mod.func() 必须真的定义过 ----------
# 这条是针对 `hot.brief()` 那次的：文档说它有用，实际全库零调用点。
# 只查 `xxx.name()` 形态，且只要求"该名字在某个源码里被 def 过"，
# 不要求调用点（"有没有人调用"是另一条判据，会误报）。
_CALL_RE = re.compile(r"\b([a-z][a-z0-9_]*)\.([a-z][a-z0-9_]*)\(")
_SKIP_MODS = {"os", "sys", "json", "re", "time", "datetime", "requests",
              "subprocess", "pathlib", "str", "list", "dict", "self"}
for _d in DOCS:
    _txt = open(os.path.join(_ROOT, _d), encoding="utf-8").read()
    for _m, _f in sorted(set(_CALL_RE.findall(_txt))):
        if _m in _SKIP_MODS:
            continue
        check(_f in _defs,
              f"{_d}: 提到 {_m}.{_f}()，但源码里没有任何函数叫 {_f}")

if _bad:
    print(f"文档契约：{len(_bad)} 处漂移")
    for _b in _bad:
        print("  ❌ " + _b)
    sys.exit(1)

print(f"ALL PASS ({_ok} 条文档引用全部对得上代码)")
