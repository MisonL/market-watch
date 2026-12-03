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

⚠️ 判据 1 的例外：被 `.gitignore` **精确列出**的运行时文件（README 教
用户从 `.example` 模板复制而来，如 `conf/config.json`、`conf/plan.md`）
在干净 checkout 里只有模板 —— 这类路径通过且仅通过"模板存在"来校验。
（2026-12-03：此前直接查真实文件，本机全绿、CI 从 12-01 起每次 push
都红 —— 本机有这两个 gitignore 文件，干净 checkout 没有。）

⚠️ 只检查"能机械判定"的形态。文档里讲的道理、示例代码、外部 URL
一律不查 —— 那需要理解语义，硬查只会产生噪音。
"""
import os
import re
import shutil
import sys
import tempfile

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


def _ignored_exact(rel, root=None):
    """`rel` 是否被 `.gitignore` 以**精确路径**排除（只读、不调 git）。

    ⚠️ 2026-12-03：本测试必须在"干净 checkout"里与本机工作区得出同一结论。
    README 让用户 `cp conf/config.example.json conf/config.json` 生成运行时
    文件，而这些文件被 `.gitignore` 排除 —— 本机有、CI 没有，于是同一份
    文档在 CI 里被判 3 处漂移，`test` 从 12-01 起每次 push 都红。

    只认整行精确路径与目录前缀（`dir/`），**刻意不实现 glob**：
    `*.json` 这类模式会把整类文件放行，守卫就形同虚设。

    `.gitignore` 缺失时返回 False（宁严勿松）。
    """
    try:
        with open(os.path.join(root or _ROOT, ".gitignore"), encoding="utf-8") as _f:
            _lines = _f.read().splitlines()
    except OSError:
        return False
    _n = rel.strip().replace("\\", "/").lstrip("/")
    while _n.startswith("./"):
        _n = _n[2:]
    for _ln in _lines:
        _s = _ln.strip().replace("\\", "/").lstrip("/")
        if not _s or _s.startswith("#"):
            continue
        if _s.startswith("./"):
            _s = _s[2:]
        if _s.endswith("/"):
            if _n.startswith(_s):
                return True
        elif _s == _n:
            return True
    return False


def _resolve(rel, root=None):
    """文档引用路径的落点：真实文件，或 gitignore 运行时文件的模板。

    返回命中的绝对路径；找不到返回 None。搜索目录与原先一致
    （仓库根 / src / conf / tests / docker），以兼容只写文件名的引用
    （如 README 里的 `plan.md`，实际落点是 `conf/plan.md`）。

    ⚠️ 模板兜底（`conf/plan.md` -> `conf/plan.example.md`）**只对
    `.gitignore` 精确列出的路径生效** —— 否则任何"文档写了、文件没建、
    但旁边恰好有同名 .example"的漂移都会被放行。
    """
    _r = root or _ROOT
    for _b in ("", "src", "conf", "tests", "docker"):
        _rel = (_b + "/" + rel) if _b else rel
        _q = os.path.join(_r, _rel)
        if os.path.exists(_q):
            return _q
        _stem, _ext = os.path.splitext(_q)
        _tpl = _stem + ".example" + _ext
        if _ignored_exact(_rel, root=_r) and os.path.exists(_tpl):
            return _tpl
    return None


for _d in DOCS:
    _txt = open(os.path.join(_ROOT, _d), encoding="utf-8").read()
    for _p in sorted(set(_PATH_RE.findall(_txt))):
        if _p.startswith(_ALLOW_ABS):
            continue
        check(_resolve(_p) is not None,
              f"{_d}: 引用了不存在的路径 `{_p}`")

# ---------- 1b. 「模板兜底」自己的守卫 ----------
# 兜底不能退化成"什么缺失都放行"。用临时目录把四种形态各钉一个断言：
#   · gitignore 列出的运行时文件 + 模板  -> 必须放行
#   · 有模板但**没被** gitignore 列出      -> 必须拦截
#   · 两者都没有                          -> 必须拦截
#   · 真实存在的文件                      -> 必须放行
_td = tempfile.mkdtemp(prefix="mw_doc_contract_")
try:
    os.makedirs(os.path.join(_td, "conf"))
    with open(os.path.join(_td, ".gitignore"), "w", encoding="utf-8") as _f:
        _f.write("conf/runtime.json\n")
    with open(os.path.join(_td, "conf", "runtime.example.json"), "w",
              encoding="utf-8") as _f:
        _f.write("{}")
    with open(os.path.join(_td, "conf", "orphan.example.json"), "w",
              encoding="utf-8") as _f:
        _f.write("{}")
    check(_resolve("conf/runtime.json", root=_td)
          == os.path.join(_td, "conf", "runtime.example.json"),
          "守卫自检：gitignore 运行时文件应回落到 .example 模板")
    check(_resolve("conf/orphan.json", root=_td) is None,
          "守卫自检：有模板但未被 gitignore 的缺失路径不得放行")
    check(_resolve("conf/absent.json", root=_td) is None,
          "守卫自检：无文件无模板的缺失路径不得放行")
    check(_resolve("README.md") is not None,
          "守卫自检：真实存在的文件应可解析")
finally:
    shutil.rmtree(_td, ignore_errors=True)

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

print(f"ALL PASS ({_ok} 项检查全部通过)")
