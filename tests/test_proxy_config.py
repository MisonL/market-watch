"""代理配置来源：环境变量优先，其次 conf/config.json 的 `proxy`（2026-12-03）。

## 为什么加配置文件这个来源

`MW_PROXY` 必须写进 launchd 的 EnvironmentVariables，而 launchd 在 job
加载时固化 env —— 改完要么 `bootout/bootstrap` 重载 job，要么等重新登录。
写进 `conf/config.json` 后，analyze/collect 每 300s 各起一个新进程，
**下一轮自动生效**，不触碰正在跑的服务。

## 判据

① 字符串才认，首尾空白剥掉；空串/非字符串/缺键/坏 JSON/文件不存在 -> ""
② 环境变量仍然优先（源码级：`os.environ.get("MW_PROXY", "") or ...`）
③ README 写明这个来源，避免下一个维护者以为只能改 plist
"""
import json
import os
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 先隔离 MW_DIR：marketlib 导入时就会解析 PROXY，不能让它读生产 conf
os.environ["MW_DIR"] = tempfile.mkdtemp(prefix="mw_proxyconf_")
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(os.environ["MW_DIR"], _d), exist_ok=True)
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


import marketlib as M  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="mw_pcfg_files_")


def _write(obj, name="config.json"):
    p = os.path.join(_TMP, name)
    with open(p, "w", encoding="utf-8") as f:
        if isinstance(obj, str):
            f.write(obj)
        else:
            json.dump(obj, f)
    return p


# ① 正常值：剥首尾空白
_p = _write({"proxy": "  socks5h://127.0.0.1:1080 \n"})
check(M._proxy_from_conf(_p) == "socks5h://127.0.0.1:1080",
      f"正常值解析错误: {M._proxy_from_conf(_p)!r}")

# ② 无效值一律返回 ""
for _obj, _why in (({"proxy": ""}, "空串"),
                   ({"proxy": "   "}, "纯空白"),
                   ({"proxy": 7890}, "非字符串"),
                   ({"proxy": None}, "None"),
                   ({}, "缺键"),
                   (["not", "dict"], "顶层非 dict")):
    _p = _write(_obj)
    check(M._proxy_from_conf(_p) == "", f"{_why} 没有被忽略")

# 坏 JSON / 文件不存在（诊断判据不能自己炸）
_p = _write("{not json")
check(M._proxy_from_conf(_p) == "", "坏 JSON 未返回空")
check(M._proxy_from_conf(os.path.join(_TMP, "nope.json")) == "",
      "文件不存在未返回空")

# ③ 环境变量优先：源码级锚定（导入期求值，无法在进程内切换环境变量测）
_src = open(os.path.join(_ROOT, "src", "marketlib.py"), encoding="utf-8").read()
check('os.environ.get("MW_PROXY", "") or _proxy_from_conf()' in _src,
      "PROXY 解析没有「环境变量优先、配置兜底」的接线")
# README 写明配置来源
_readme = open(os.path.join(_ROOT, "README.md"), encoding="utf-8").read()
check("conf/config.json" in _readme and "proxy" in _readme,
      "README 未写明 conf/config.json 的 proxy 来源")

# ④ 有代理时东财直连只试 1 次；无代理时保持原重试次数
class _R:
    def __init__(self, out=""):
        self.stdout = out
        self.returncode = 0
        self.stderr = ""


_orig_run = M.subprocess.run
_orig_fb = M._fallback_get
_orig_proxy = M.PROXY
try:
    _calls = [0]

    def _run(*a, **k):
        _calls[0] += 1
        return _R("")            # 空响应 = 连接级失败

    M.subprocess.run = _run
    M._fallback_get = lambda *a, **k: None
    M.set_data_deadline(None)

    M.PROXY = "socks5h://127.0.0.1:1080"
    _calls[0] = 0
    M.cj("https://push2.eastmoney.com/api/qt/ulist.np/get?x=1", retries=3)
    check(_calls[0] == 1,
          f"有代理时东财直连仍试了 {_calls[0]} 次 —— 3 次×20s 会把"
          f"整轮扫描预算烧光（13:27 clist 只取到 94/1058 的原因）")

    # 清掉上一轮留下的站点连击/死亡戳，否则第二次调用直接走兜底分支、
    # 一个直连包都不会发（这正是熔断生效的样子，不是重试策略变了）
    M._SITE_STRIKES.clear()
    try:
        M._clear_dead("https://push2.eastmoney.com")
    except Exception:
        pass
    M.PROXY = ""
    _calls[0] = 0
    M.cj("https://push2.eastmoney.com/api/qt/ulist.np/get?x=1", retries=2)
    check(_calls[0] == 2,
          f"无代理时直连重试次数被误改（应 2 次，实际 {_calls[0]}）")
finally:
    M.subprocess.run = _orig_run
    M._fallback_get = _orig_fb
    M.PROXY = _orig_proxy
    M.set_data_deadline(None)

# ⑤ 预算耗尽时：代理仍可试（且超时收紧），云兜底一律不发起
_orig_pj = M.proxy_json
_orig_fj = M.firecrawl_json
try:
    M.set_data_deadline(time.time() - 1)
    _tos = []
    M.proxy_json = lambda *a, **k: _tos.append(k.get("timeout")) or {"ok": 1}
    _boom = []
    M.firecrawl_json = lambda *a, **k: _boom.append(1) or {"cloud": 1}
    _r = M._fallback_get("https://px.example/x", host="px.example")
    check(_r == {"ok": 1} and not _boom,
          "预算耗尽时没有优先走代理，或仍发起了云兜底")
    check(_tos and _tos[0] is not None and _tos[0] <= 5,
          f"预算耗尽时代理超时未收紧到 ≤5s（实际 {_tos}）")
    M.proxy_json = lambda *a, **k: None
    _r2 = M._fallback_get("https://px.example/x", host="px.example")
    check(_r2 is None and not _boom,
          "预算耗尽且代理失败时仍发起了 firecrawl/keenable 云兜底")
finally:
    M.proxy_json = _orig_pj
    M.firecrawl_json = _orig_fj
    M.set_data_deadline(None)

# ⑥ 代理连续失败到阈值要留痕（冷却生效时，watch.log 能看到"隧道挂了"）
_orig_log = M.log
_orig_daily = M._daily_log_once
try:
    try:
        os.remove(M._PROXY_FAIL_FILE)
    except FileNotFoundError:
        pass
    _msgs = []
    M.log = lambda msg, lv=None: _msgs.append(str(msg))
    M._daily_log_once = lambda host, key, msg: _msgs.append(str(msg))
    for _ in range(M.PROXY_FAIL_THRESHOLD):
        M._proxy_fail_bump("px.example")
    check(any("代理连续失败" in m for m in _msgs),
          "代理连续失败到阈值仍无日志 —— 隧道挂掉只会悄悄退回云端计费")
    _n = sum(1 for m in _msgs if "代理连续失败" in m)
    check(_n == 1, f"阈值日志重复了 {_n} 次（应按日/按次只留一条）")
finally:
    M.log = _orig_log
    M._daily_log_once = _orig_daily

print(f"ALL PASS ({_ok} 断言)")
