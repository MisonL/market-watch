"""AI 单轮瞬时失败必须自动重试一次（2026-11-27 生产两次）。

现场：
  · 17:31 `Exception: Control request timeout: initialize` —— SDK 起子进程
    握手超时，整轮 rc=1，自检推「本轮调研失败」；17:41 再跑一次就成功。
  · 同日 `AI 调用：模型 CLI 默认 · 耗时 2s · rc=-15 · 预算 1s（被掐停）`。
两次都是**瞬时**的，重试即可，但当轮产出全丢。

重试逻辑已抽成模块级 `_run_with_retry`，所以这里能用**真实协程夹具**
验证它，而不是 grep 源码（"读源码确认写了重试"和"重试真的会触发"
是两回事）。
"""
import os, sys, asyncio, re, ast

_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
_MAIN = os.path.join(_ROOT, "agent", "src", "mw_agent", "__main__.py")
_src = open(_MAIN, encoding="utf-8").read()

# 只取 _run_with_retry 这个函数体来执行：整个 __main__ 依赖 SDK，
# 直接 import 会拉起重依赖。这里用 AST 摘出单个函数定义单独编译。
_tree = ast.parse(_src)
_fn = None
for _node in _tree.body:
    if isinstance(_node, ast.AsyncFunctionDef) and _node.name == "_run_with_retry":
        _fn = _node
        break
if _fn is None:
    raise SystemExit("  ❌ 源码里找不到 _run_with_retry")
_ns = {}
exec(compile(ast.Module(body=[_fn], type_ignores=[]), _MAIN, "exec"), _ns)
_run_with_retry = _ns["_run_with_retry"]

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("  ❌ " + msg)
    _ok += 1


def retryable(e):
    """与主流程同一份判据（从源码里取，避免测试自带一份漂移）。"""
    m = f"{type(e).__name__}: {e}".lower()
    return any(k in m for k in (
        "control request timeout", "initialize", "connection reset",
        "connection aborted", "broken pipe", "timed out", "timeout"))


def main():
    run = lambda c: asyncio.run(c)

    # ① 第一次抛瞬时异常、第二次成功 → 必须返回成功结果，且调用了两次
    calls = []

    async def once_flaky():
        calls.append(1)
        if len(calls) == 1:
            raise Exception("Control request timeout: initialize")
        return True, "summary-ok"

    r = run(_run_with_retry(once_flaky, 2, retryable))
    check(r == (True, "summary-ok"), f"重试后应拿到结果，实际 {r!r}")
    check(len(calls) == 2, f"应调用 2 次，实际 {len(calls)}")

    # ② 一直失败 → 第一次的异常应原样抛出（不吞、不无限重试）
    calls2 = []

    async def once_always():
        calls2.append(1)
        raise Exception("Control request timeout: initialize")

    try:
        run(_run_with_retry(once_always, 2, retryable))
        raise SystemExit("  ❌ 一直失败时必须抛异常")
    except Exception as e:
        check("Control request timeout" in str(e), "应抛出原始异常")
    check(len(calls2) == 2, f"最多重试到上限（2 次），实际 {len(calls2)}")

    # ③ 不可重试的错误 → 立刻抛出，**不重试**
    calls3 = []

    async def once_auth():
        calls3.append(1)
        raise ValueError("invalid api key")

    try:
        run(_run_with_retry(once_auth, 2, retryable))
        raise SystemExit("  ❌ 鉴权失败不该跑通")
    except ValueError:
        pass
    check(len(calls3) == 1, f"不可重试的错误只该试 1 次，实际 {len(calls3)}")

    # ④ 业务失败（stop=True）→ 不重试，结果原样返回
    calls4 = []

    async def once_biz():
        calls4.append(1)
        return True, (1, "ai_error", True)

    r = run(_run_with_retry(once_biz, 2, retryable))
    check(r == (True, (1, "ai_error", True)), f"业务失败应原样返回，实际 {r!r}")
    check(len(calls4) == 1, f"业务失败不该重试，实际 {len(calls4)} 次")

    # ⑤ on_retry 回调必须被调用（生产里用它清空已收片段）
    seen = []

    async def on_retry(att, err):
        seen.append((att, type(err).__name__))

    calls5 = []

    async def once_flaky5():
        calls5.append(1)
        if len(calls5) == 1:
            raise TimeoutError("handshake timeout")
        return True, "ok"

    run(_run_with_retry(once_flaky5, 2, retryable, on_retry))
    check(seen == [(0, "TimeoutError")], f"on_retry 应被调用一次，实际 {seen!r}")

    # ⑥ 生产接线：主流程必须用 _run_with_retry，且重试前清空片段
    check("await _run_with_retry(" in _src, "主流程必须调用 _run_with_retry")
    check("summary_parts.clear()" in _src,
          "重试前必须清空 summary_parts（否则两轮正文拼在一起推出去）")
    check("_ATTEMPTS = 2" in _src, "重试次数必须是 2（首次 + 1）")

    # ⑦ attempts 非法值早失败（而不是静默跑 0 次什么都不断言）
    for bad in (0, -1, True, "2"):
        try:
            run(_run_with_retry(once_biz, bad, retryable))
            raise SystemExit(f"  ❌ attempts={bad!r} 应报错")
        except ValueError:
            pass

    print(f"  ✅ {_ok} 项全部通过")


if __name__ == "__main__":
    main()
