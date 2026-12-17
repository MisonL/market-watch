#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""面板鉴权：把"零鉴权面板挂上网卡"这个组合堵死。

## 为什么

`webui.py` 从 2026-11-10 起就写明"面板零鉴权"，当时的护栏是**只绑回环** +
`MW_HOST_ALLOW_REMOTE=1` 才能对外。而那个开关本身没有门槛：一个环境变量就
可以把一个会吐出**推送正文（含 AI 结论）、持仓口径、pushes.jsonl 全部历史**
和 `/api/log` 里 prompt 片段的只读面板挂到所有网卡上。

2026-12-15 收口：要对外必须**同时**给 `MW_PANEL_TOKEN`；给了 token 就逐请求
校验（查询串 `t=` 或头 `X-Panel-Token`，常量时间比较）。回环 + 无 token 的
历史形态保持不变。

## 本文件锁住什么

- ① 绑定判据四象限（回环/非回环 × 有无 allow_remote × 有无 token）
- ② 单请求鉴权：没配 token 恒放行；配了就必须给对（header 或 query）
- ③ 常量时间比较（`hmac.compare_digest`），别写成 `==`
- ④ **接线**：do_GET 里真的拦了（401 分支）、前端 get() 真的带 token、
  自检探针真的带 token（否则面板好好的、自检报红）
"""
import os
import sys
import tempfile

_ROOT = tempfile.mkdtemp(prefix="mw_auth_")
os.environ["MW_DIR"] = _ROOT
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_ROOT, _d), exist_ok=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

import webui

_ok = 0


def check(cond, msg):
    global _ok
    if cond:
        _ok += 1
    else:
        print(f"  ❌ {msg}")
        sys.exit(1)


# ---------- ① 绑定判据四象限 ----------
check(webui._bind_verdict(True, False, "") is None,
      "① 回环 + 无 token 应允许启动（历史形态）")
check(webui._bind_verdict(True, True, "") is None,
      "① 回环 + allow_remote + 无 token 仍只绑回环，允许启动")
check(webui._bind_verdict(True, False, "x" * 32) is None,
      "① 回环 + 有 token 应允许启动")
check(webui._bind_verdict(False, False, "") is not None,
      "① 非回环 + 没 allow_remote 必须拒绝（原判据）")
_v = webui._bind_verdict(False, True, "")
check(_v is not None, "① 非回环 + allow_remote 但**没 token** 必须拒绝")
check("MW_PANEL_TOKEN" in (_v or ""),
      f"① 拒绝原因要点到 MW_PANEL_TOKEN（否则读者不知道缺什么），实际 {_v!r}")
check(webui._bind_verdict(False, True, "x" * 32) is None,
      "① 非回环 + allow_remote + 有 token 应允许启动")

# ---------- ② 单请求鉴权 ----------
check(webui._auth_verdict("", None, None) is True,
      "② 没配 token 时必须恒放行（不能让历史部署突然 401）")
check(webui._auth_verdict("", "随便", "随便") is True,
      "② 没配 token 时给了值也放行")
check(webui._auth_verdict("s3cr3t", "s3cr3t", None) is True,
      "② 头里给对 token 应放行")
check(webui._auth_verdict("s3cr3t", None, None, "s3cr3t") is True,
      "② cookie 里给对 token 应放行（日常访问靠它）")
check(webui._auth_verdict("s3cr3t", None, "wrong", "s3cr3t") is True,
      "② 多个候选里只要有一个对就放行")
check(webui._auth_verdict("s3cr3t", None, "s3cr3t") is True,
      "② 查询串给对 token 应放行")
check(webui._auth_verdict("s3cr3t", "wrong", None) is False,
      "② 错 token 必须拒绝")
check(webui._auth_verdict("s3cr3t", None, None) is False,
      "② 一个都没带必须拒绝")
check(webui._auth_verdict("s3cr3t", "", "") is False,
      "② 空串不等于 token（空串必须拒，不能当通配）")

# ---------- ②b cookie 解析 ----------
class _H:
    def __init__(self, v):
        self._v = v

    def get(self, k):
        return self._v if k == "Cookie" else None


check(webui._cookie_token(_H("a=1; mw_panel_tok=abc; b=2")) == "abc",
      "②b 能从多个 cookie 里取出 mw_panel_tok")
check(webui._cookie_token(_H("a=1")) == "",
      "②b 没有该 cookie 时返回空串（不能返回 None 之类的假值）")
check(webui._cookie_token(_H(None)) == "",
      "②b 没有 Cookie 头时返回空串")

# ---------- ②c 凭证候选：页面不认 ?t=、API 认 ----------
check(webui._auth_candidates("/", "T", "C", "H") == ["C", "H"],
      "②c 页面路径的候选里不能有 ?t=（否则不下发 cookie，下次打开 401）")
check(webui._auth_candidates("/api/health", "T", "", "") == ["", "", "T"],
      "②c API 路径必须认 ?t=（文档与 401 的 hint 都这么教）")
check("T" in webui._auth_candidates("/api/x", "T", "C", "H"),
      "②c API 候选要包含 ?t=，同时保留 cookie/头")
check(webui._auth_candidates(None, "T", "C", "H") == ["C", "H"],
      "②c path 为空时按页面处理，不抛异常")
check(webui._auth_verdict("T", *webui._auth_candidates("/api/x", "T", "", ""))
      is True, "②c 串起来：API + 只有 ?t= 时必须放行")
check(webui._auth_verdict("T", *webui._auth_candidates("/", "T", "", ""))
      is False, "②c 串起来：页面 + 只有 ?t= 时先不放行（走 302 下发 cookie）")

# ---------- ②e 回环判据必须按 IP 判；对外令牌要有最小长度（2026-12-17 评审）----------
check(webui._is_loopback("127.evil.com") is False,
      "②e `127.evil.com` 不是回环（原先 startswith('127.') 会误判）")
check(webui._is_loopback("127.0.0.2") is True,
      "②e 127.0.0.2 是回环（整个 127/8）")
check(webui._is_loopback("") is False, "②e 空串不是回环")
_v_short = webui._bind_verdict(False, True, "a")
check(_v_short is not None and "太短" in _v_short,
      f"②e 非回环 + 1 字符令牌必须拒绝启动，实得 {_v_short!r}")
check(webui._bind_verdict(False, True, "x" * 16) is None,
      "②e 16 字符令牌应放行")
check(webui._bind_verdict(True, False, "a") is None,
      "②e 回环 + 短令牌仍可启动（只在本机，不对外）")
check(webui._bind_warning("127.0.0.2", "") is None,
      "②e 127.0.0.2 是回环，不该打'无鉴权'警告")

# ---------- ②d 启动提示必须说真话（2026-12-17）----------
# 原先非回环绑定一律打印"面板无鉴权" —— 有了 MW_PANEL_TOKEN 之后那是假话：
# 容器里鉴权开着，日志却还在喊无鉴权。日志说错话比不说更坏。
check(webui._bind_warning("127.0.0.1", "") is None,
      "②d 回环绑定不必提示")
check(webui._bind_warning("0.0.0.0", "")[0] == "⚠️",
      "②d 非回环且无令牌 -> 必须是 ⚠️（这个组合 webui 其实拒绝启动）")
check("无鉴权" in webui._bind_warning("0.0.0.0", "")[1],
      "②d 无令牌时的提示要明说没有鉴权")
_w = webui._bind_warning("0.0.0.0", "tok")
check(_w[0] == "ℹ️" and "已启用令牌鉴权" in _w[1],
      f"②d 有令牌时必须说已启用鉴权，实得 {_w}")
check("无鉴权" not in _w[1],
      f"②d 有令牌时绝不能再说无鉴权，实得 {_w}")

# ---------- ③ 常量时间比较 ----------
_src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                         "src", "webui.py"), encoding="utf-8").read()
check("hmac.compare_digest" in _src,
      "③ token 比较必须用 hmac.compare_digest（别写成 ==）")

# ---------- ④ 接线 ----------
# ⚠️ 只 grep 401 文案不够：把拦截包进 `if False:` 里也能过（2026-12-15
# 变异验证时发现的假绿 —— 源码在、但不可达）。改用 AST：do_GET 里必须有一个
# `if` 分支，**它的测试表达式里真的调用了 `_auth_verdict`**，且分支体里
# 出现 401。
import ast as _ast_a

_tree = _ast_a.parse(_src)
_doget = None
for _n in _ast_a.walk(_tree):
    if isinstance(_n, _ast_a.FunctionDef) and _n.name == "do_GET":
        _doget = _n
check(_doget is not None, "④ 源码里找不到 do_GET")
_guarded = False
# 先找出"把 `_auth_verdict(...)` 的返回值存进变量"的那些名字（新写法是
# `_known = _auth_verdict(...)`，再由 `if not _known:` 拦 401）。
_auth_vars = set()
for _n in _ast_a.walk(_doget):
    if isinstance(_n, _ast_a.Assign) and isinstance(_n.value, _ast_a.Call) \
            and isinstance(_n.value.func, _ast_a.Name) \
            and _n.value.func.id == "_auth_verdict":
        for _t in _n.targets:
            if isinstance(_t, _ast_a.Name):
                _auth_vars.add(_t.id)

for _n in _ast_a.walk(_doget):
    if not isinstance(_n, _ast_a.If):
        continue
    _test = _n.test
    _calls = [c for c in _ast_a.walk(_test)
              if isinstance(c, _ast_a.Call)
              and isinstance(c.func, _ast_a.Name)
              and c.func.id == "_auth_verdict"]
    # 两种接法都算接线：测试里直接调，或测试里引用 `_auth_verdict` 的结果变量
    if not _calls and not any(isinstance(_c, _ast_a.Name) and _c.id in _auth_vars
                              for _c in _ast_a.walk(_test)):
        continue
    _body_src = _ast_a.unparse(_n)
    if not ("unauthorized" in _body_src or "E401" in _body_src):
        continue
    # ⚠️ 还要防"包进恒假分支"：`if False and not _auth_verdict(...)` 这种写法
    # 源码里判据、401、调用**全都在**，但永远不执行 —— 只 grep 文案会假绿
    # （2026-12-15 变异验证实测：第一版断言就是这么被骗过去的）。
    # 判据：测试表达式里不许有恒假的常量，且必须真的引用 PANEL_TOKEN。
    # 只看**调用之外**的常量：`(q.get("t") or [""])[0]` 里也有空串，
    # 那是参数不是判据 —— 连它一起算会把正确写法也判成恒假。
    def _consts_outside_calls(_node):
        if isinstance(_node, _ast_a.Call):
            return
        if isinstance(_node, _ast_a.Constant):
            yield _node
            return
        for _ch in _ast_a.iter_child_nodes(_node):
            yield from _consts_outside_calls(_ch)

    _has_const_false = any(not _c.value
                           for _c in _consts_outside_calls(_test))
    _refs_token = any(isinstance(_c, _ast_a.Name) and _c.id == "PANEL_TOKEN"
                      for _c in _ast_a.walk(_test)) or bool(_auth_vars)
    _n_args = all(len(_c.args) >= 2 for _c in _calls)
    if _has_const_false or not _refs_token or not _n_args:
        continue
    _guarded = True
    break
check(_guarded,
      "④ do_GET 里没有「按 _auth_verdict 判定 → 401」的可达分支 —— "
      "判据加了没接线（或接线被包进恒假分支）")
check("const _tok = (new URLSearchParams(location.search).get(\"t\")" in _src,
      "④ 前端 get() 没从 location 取 token（设了 token 面板会全 401）")
# 401 的载体区分：页面给人看（HTML 提示），API 给脚本看（JSON）
check("UNAUTH_PAGE" in _src, "④ 缺少 401 提示页常量")
check('return self._send(401, UNAUTH_PAGE, "text/html; charset=utf-8")' in _src,
      "④ 页面请求 401 应回 HTML 提示页，而不是一行 JSON")
check("MW_PANEL_TOKEN" in _src.split("UNAUTH_PAGE = ")[1][:600],
      "④ 提示页要告诉用户去 .env 找 MW_PANEL_TOKEN")

# 自检探针带 token（在 selfcheck.py 里）
_sc = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                        "src", "selfcheck.py"), encoding="utf-8").read()
check('_rq.add_header("X-Panel-Token", _tok15)' in _sc,
      "④ 自检的 [WebUI 应答] 探针没带 token —— 设了 token 就会每个端点 401、"
      "面板好好的却报红")

print(f"ALL PASS ({_ok} 断言)")