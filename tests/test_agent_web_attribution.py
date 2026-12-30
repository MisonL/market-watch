"""agent 联网调用必须进归因榜「mw-agent」桶（2026-12-30 记账盲区收口）。

背景：12-30 实测调研 Agent 一天 19 次 tool_use（web_search×12 等）全部
绕过兜底账本 —— 面板归因榜看不见 agent 在烧 firecrawl/keenable。修复
点在 `_run_cli` 的三个出口统一走 `_fb_account`。

判据用**真实调用**验证（exec 出函数、注入假 marketlib 记账），不是 grep
源码。对应变异：删 `_run_cli` 里任一处 `_fb_account` 调用、把 ok 写反、
删通道过滤，都应有用例变红。
"""
import ast, os, sys, types

_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
_MAIN = os.path.join(_ROOT, "agent", "src", "mw_agent", "__main__.py")
if not os.path.exists(_MAIN):
    print("SKIP（agent 源文件不在本 checkout）")
    sys.exit(0)

_tree = ast.parse(open(_MAIN, encoding="utf-8").read())
_want = {"_run_cli", "_fb_account"}
_fns, _assigns = [], []
for node in _tree.body:
    if isinstance(node, ast.FunctionDef) and node.name in _want:
        _fns.append(node)
    if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "_FB_CHANNELS":
        _assigns.append(node)
if len(_fns) != 2 or len(_assigns) != 1:
    raise SystemExit("FAIL: 源码里找不到 _run_cli/_fb_account/_FB_CHANNELS")

_ok = 0


def check(cond, msg):
    global _ok
    if cond:
        _ok += 1
    else:
        print(f"FAIL: {msg}")
        sys.exit(1)


class Boom(Exception):
    pass


def make_ns(run_impl, marketlib_broken=False):
    """独立执行环境：假 subprocess + 假 marketlib（记录 bump）。"""
    rec = []
    fake_ml = types.ModuleType("marketlib")

    def _bump(chan, host, ok):
        rec.append((chan, host, ok))
    fake_ml._fb_host_bump = _bump
    sub = types.ModuleType("subprocess")
    sub.run = run_impl
    sub.TimeoutExpired = TimeoutError
    ns = {"subprocess": sub, "_env": {}}
    code = ast.Module(body=_assigns + _fns, type_ignores=[])
    if marketlib_broken:
        sys.modules.pop("marketlib", None)
        real = sys.modules.get("marketlib")
        import builtins
        _real_import = builtins.__import__

        def _fail(name, *a, **k):
            if name == "marketlib":
                raise ImportError("no marketlib here")
            return _real_import(name, *a, **k)
        builtins.__import__ = _fail
        try:
            exec(compile(code, _MAIN, "exec"), ns)
        finally:
            builtins.__import__ = _real_import
        return ns, rec
    sys.modules["marketlib"] = fake_ml
    exec(compile(code, _MAIN, "exec"), ns)
    return ns, rec


def done(stdout="", rc=0):
    def _run(*a, **k):
        return types.SimpleNamespace(stdout=stdout, returncode=rc, stderr="x")
    return _run


# 1) firecrawl 成功 → (firecrawl, mw-agent, True)
ns, rec = make_ns(done(stdout="  搜索结果  "))
out = ns["_run_cli"](["firecrawl", "search", "q"], 30)
check(rec == [("firecrawl", "mw-agent", True)], f"成功应记 True，得 {rec}")
check(out == "搜索结果", f"成功返回值应原样，得 {out!r}")

# 2) keenable 成功
ns, rec = make_ns(done(stdout="ok"))
ns["_run_cli"](["keenable", "fetch", "https://x"], 30)
check(rec == [("keenable", "mw-agent", True)], f"keenable 成功记账错 {rec}")

# 3) rc0 空输出 → False，返回值仍是 (exit N) 兜底串
ns, rec = make_ns(done(stdout="   ", rc=0))
out = ns["_run_cli"](["firecrawl", "scrape", "u"], 30)
check(rec == [("firecrawl", "mw-agent", False)], f"空输出应记 False {rec}")
check(out.startswith("(exit 0)"), f"空输出返回形态变了 {out!r}")

# 4) rc 非 0 → False（即便有 stdout）
ns, rec = make_ns(done(stdout="partial", rc=2))
ns["_run_cli"](["keenable", "search", "q"], 30)
check(rec == [("keenable", "mw-agent", False)], f"rc2 应记 False {rec}")

# 5) 超时 → False
def _boom_timeout(*a, **k):
    raise TimeoutError()
ns, rec = make_ns(_boom_timeout)
out = ns["_run_cli"](["firecrawl", "search", "q"], 30)
check(rec == [("firecrawl", "mw-agent", False)], f"超时应记 False {rec}")
check("超时" in out, f"超时返回串变了 {out!r}")

# 6) 其他异常 → False
def _boom(*a, **k):
    raise Boom("binary missing")
ns, rec = make_ns(_boom)
out = ns["_run_cli"](["keenable", "fetch", "u"], 30)
check(rec == [("keenable", "mw-agent", False)], f"异常应记 False {rec}")
check("异常" in out, f"异常返回串变了 {out!r}")

# 7) 非兜底通道（claude/rg 等）不进账
ns, rec = make_ns(done(stdout="x"))
ns["_run_cli"](["rg", "pattern", "."], 10)
check(rec == [], f"非通道 CLI 不该记账 {rec}")

# 8) 空 args 守卫
ns, rec = make_ns(done(stdout="x"))
ns["_run_cli"]([], 10)
check(rec == [], f"空 args 不该记账 {rec}")

# 9) marketlib 不可得 → 搜索照常返回，记账静默降级（fail-open 不影响主流程）
ns, rec = make_ns(done(stdout="  result  "), marketlib_broken=True)
out = ns["_run_cli"](["firecrawl", "search", "q"], 30)
check(out == "result", f"marketlib 坏时返回值不能变 {out!r}")
check(rec == [], "marketlib 坏时不该有记录")

print(f"ALL PASS（{_ok} 项断言）agent web 归因记账")
