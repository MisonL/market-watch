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
import subprocess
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
check('_env_proxy = os.environ.get("MW_PROXY")' in _src
      and 'PROXY = _proxy_from_conf()' in _src,
      "PROXY 解析没有「环境变量存在即优先、配置兜底」的接线")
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

# ⑦ 冷却期内跳过不得续期（一次抖动锁到收盘的 P1）
_saved_pf = M._PROXY_FAIL_FILE
_saved_proxy = M.PROXY
try:
    _pf = os.path.join(tempfile.mkdtemp(prefix="mw_pf_"), "proxy_fail.json")
    M._PROXY_FAIL_FILE = _pf
    M.PROXY = "socks5h://127.0.0.1:9"      # 关闭端口；命中冷却分支不会真连
    _until = time.time() + 600
    with open(_pf, "w", encoding="utf-8") as _f:
        json.dump({"h.example": {"n": 3, "until": _until}}, _f)
    for _ in range(3):
        M.proxy_get("http://h.example/x", timeout=1)
    _d = json.load(open(_pf, encoding="utf-8"))["h.example"]
    check(abs(float(_d["until"]) - _until) < 1e-6,
          f"冷却期内跳过把 until 续期了（{_d['until']} vs {_until}）—— "
          f"300s/轮的请求会把代理解锁推迟到收盘")
    check(int(_d.get("n") or 0) == 3,
          f"冷却期内跳过改了失败计数（{_d}）—— 下次到期会直接罚满")
finally:
    M._PROXY_FAIL_FILE = _saved_pf
    M.PROXY = _saved_proxy

# ⑧ probe=True 失败不写代理熔断（与 cj(probe=True) 的承诺一致）
_saved_pf2 = M._PROXY_FAIL_FILE
_saved_proxy2 = M.PROXY
_orig_run = M.subprocess.run
try:
    _pf2 = os.path.join(tempfile.mkdtemp(prefix="mw_pf2_"), "proxy_fail.json")
    M._PROXY_FAIL_FILE = _pf2
    M.PROXY = "socks5h://127.0.0.1:9"

    class _R:
        stdout = b""
        stderr = b""
        returncode = 7

    M.subprocess.run = lambda *a, **k: _R()
    M.proxy_get("http://h2.example/x", timeout=1, probe=True)
    _d = (json.load(open(_pf2, encoding="utf-8"))
          if os.path.exists(_pf2) else {})
    check("h2.example" not in _d,
          f"probe=True 的代理失败写了生产熔断：{_d}")
    M.proxy_get("http://h2.example/x", timeout=1, probe=False)
    _d2 = json.load(open(_pf2, encoding="utf-8"))
    check((_d2.get("h2.example") or {}).get("n") == 1,
          f"非探针失败未记账：{_d2}")
finally:
    M._PROXY_FAIL_FILE = _saved_pf2
    M.PROXY = _saved_proxy2
    M.subprocess.run = _orig_run

# ⑧b `_fallback_get(probe=True)` 必须把 probe 透传到两级云端
_pcalls = []
_orig_px3 = M.proxy_json
_orig_fc3 = M.firecrawl_json
_orig_kc3 = M.keenable_json
try:
    M.set_data_deadline(None)
    M.proxy_json = lambda *a, **k: None
    M.firecrawl_json = lambda *a, **k: (
        _pcalls.append(("fc", k.get("probe"))), None)[1]
    M.keenable_json = lambda *a, **k: (
        _pcalls.append(("kc", k.get("probe"))), None)[1]
    M._fallback_get("http://h4.example/x", host="h4.example", probe=True)
    check(("fc", True) in _pcalls and ("kc", True) in _pcalls,
          f"probe 没有透传到云端兜底：{_pcalls}")
finally:
    M.proxy_json = _orig_px3
    M.firecrawl_json = _orig_fc3
    M.keenable_json = _orig_kc3

# ⑧c `MW_PROBE_NO_CLOUD=1` 时探针不得打云端（变异回归的额度保护）
_pcalls2 = []
_orig_px4 = M.proxy_json
_orig_fc4 = M.firecrawl_json
_orig_kc4 = M.keenable_json
_old_env4 = os.environ.get("MW_PROBE_NO_CLOUD")
try:
    M.set_data_deadline(None)
    M.proxy_json = lambda *a, **k: None
    M.firecrawl_json = lambda *a, **k: (
        _pcalls2.append("fc"), None)[1]
    M.keenable_json = lambda *a, **k: (
        _pcalls2.append("kc"), None)[1]
    os.environ["MW_PROBE_NO_CLOUD"] = "1"
    M._fallback_get("http://h5.example/x", host="h5.example", probe=True)
    check(not _pcalls2,
          f"MW_PROBE_NO_CLOUD=1 时探针仍打了云端：{_pcalls2}")
    M._fallback_get("http://h5.example/x", host="h5.example", probe=False)
    check("fc" in _pcalls2 and "kc" in _pcalls2,
          f"非探针请求不应被 MW_PROBE_NO_CLOUD 拦住：{_pcalls2}")
finally:
    M.proxy_json = _orig_px4
    M.firecrawl_json = _orig_fc4
    M.keenable_json = _orig_kc4
    if _old_env4 is None:
        os.environ.pop("MW_PROBE_NO_CLOUD", None)
    else:
        os.environ["MW_PROBE_NO_CLOUD"] = _old_env4

# ⑧d `MW_NO_CLOUD=1` 时**所有**云端出口都必须直接闭门
#     （2026-12-19：变异回归 426 轮 × 每轮 1~3 次云端调用 = 白烧几百次
#      额度，还会让 firecrawl 撞"11 req/min"限流、把基线判脏）
_cl3 = []
_old_env5 = os.environ.get("MW_NO_CLOUD")
_orig_run3 = subprocess.run
try:
    os.environ["MW_NO_CLOUD"] = "1"

    def _spy_run3(*a, **k):
        _cl3.append(a[0] if a else "?")
        raise OSError("MW_NO_CLOUD=1 时不该发云端请求")

    subprocess.run = _spy_run3
    check(M.firecrawl_get("https://nc.example/a") is None,
          "MW_NO_CLOUD=1 时 firecrawl_get 仍返回了内容")
    check(M.firecrawl_json("https://nc.example/a") is None,
          "MW_NO_CLOUD=1 时 firecrawl_json 仍返回了内容")
    check(M.keenable_get("https://nc.example/a") is None,
          "MW_NO_CLOUD=1 时 keenable_get 仍返回了内容")
    check(M.keenable_json("https://nc.example/a") is None,
          "MW_NO_CLOUD=1 时 keenable_json 仍返回了内容")
    check(not _cl3,
          f"MW_NO_CLOUD=1 时仍发起了云端子进程：{_cl3}")
finally:
    subprocess.run = _orig_run3
    if _old_env5 is None:
        os.environ.pop("MW_NO_CLOUD", None)
    else:
        os.environ["MW_NO_CLOUD"] = _old_env5

# ⑨ 预算耗尽后本地代理有每进程次数上限
_orig_pj2 = M.proxy_json
try:
    M._budget_proxy_calls[0] = 0
    M.set_data_deadline(time.time() - 1)
    M.proxy_json = lambda *a, **k: None
    for _ in range(12):
        M._fallback_get("http://h3.example/x", host="h3.example", probe=True)
    check(M._budget_proxy_calls[0] == M._BUDGET_PROXY_MAX,
          f"预算耗尽后代理尝试 {M._budget_proxy_calls[0]} 次，"
          f"应封顶 {M._BUDGET_PROXY_MAX} —— 黑洞代理会拖长整轮")
finally:
    M.proxy_json = _orig_pj2
    M._budget_proxy_calls[0] = 0
    M.set_data_deadline(None)

# ⑩ 环境变量存在即优先（MW_PROXY="" 可显式关闭代理）
_src3 = open(os.path.join(_ROOT, "src", "marketlib.py"), encoding="utf-8").read()
# ⑪ 无参调用走 `$MW_DIR/conf/config.json` —— 生产进程没有环境变量时
# 就靠这条路径；只测传参分支的话，默认路径改成读别处也不会红。
_conf_default = os.path.join(os.environ["MW_DIR"], "conf", "config.json")
with open(_conf_default, "w", encoding="utf-8") as _f:
    json.dump({"proxy": "socks5h://10.9.8.7:1080"}, _f)
check(M._proxy_from_conf() == "socks5h://10.9.8.7:1080",
      f"无参 _proxy_from_conf() 没读到 MW_DIR/conf/config.json："
      f"{M._proxy_from_conf()!r}")

check("_env_proxy is None" in _src3 and "_proxy_from_conf()" in _src3,
      "PROXY 解析没有区分“未设置”与“空串” —— MW_PROXY= 无法停用代理")

# ⑫ 默认 config.json 坏 JSON：返回 ""、按日留痕一次（review P2）
with open(_conf_default, "w", encoding="utf-8") as _f:
    _f.write('{"proxy": "socks5h://x",}')      # 尾逗号 = 坏 JSON
_orig_log = M.log
_logs = []
M.log = lambda m, tag="": _logs.append((m, tag))
try:
    check(M._proxy_from_conf() == "", "坏 config.json 应返回空代理")
    check(len(_logs) == 1 and _logs[0][1] == "CFG"
          and "解析失败" in _logs[0][0],
          f"坏 config.json 没有按日留痕：{_logs}")
    M._proxy_from_conf()                          # 同日第二次不应重复记
    check(len(_logs) == 1, f"同日重复记了 {len(_logs)} 次")
finally:
    M.log = _orig_log

# ⑬ 代理 URL 脱敏：异常文本不得带凭据（2026-12-05 审查 P1）
# `TimeoutExpired` 的 str(e) 会拼进完整 curl argv（含 `-x PROXY`）；
# 代理 URL 可能含 user:pass，原样落盘等于把凭据写进 watch.log（webui 可读）。
import subprocess as _sp_leak  # noqa: E402
_SECRET_PX = "http://alice:ProxySecret@proxy.example:8080"
_saved_proxy = M.PROXY
_saved_run = M.subprocess.run
_secret_logs = []
_sv_log2 = M.log
try:
    M.PROXY = _SECRET_PX

    def _boom(*a, **k):
        raise _sp_leak.TimeoutExpired(a[0], 3)

    M.subprocess.run = _boom
    M.log = lambda m, tag="": _secret_logs.append((tag, str(m)))
    check(M.proxy_get("https://example.com/", timeout=3, probe=True) is None,
          "超时异常时 proxy_get 应返回 None")
finally:
    M.PROXY = _saved_proxy
    M.subprocess.run = _saved_run
    M.log = _sv_log2
_txt_px = " ".join(m for _, m in _secret_logs)
check("ProxySecret" not in _txt_px and "alice" not in _txt_px,
      f"代理凭据出现在日志里：{_txt_px[:160]!r}")
check("proxy.example" in _txt_px,
      f"脱敏后应保留主机名以便排查，实得：{_txt_px[:160]!r}")

# ⑭ 凭据含换行/反斜杠：TimeoutExpired 的 repr 会转义成 `\n`，字符串
# 替换匹配不上、截断后仍漏前缀（2026-12-05 复核实测 P1 形态）。
# 新实现超时分支**不记录 str(e)**，只记目标主机+超时+脱敏代理。
# ⚠️ 必须临时缩短 UA：默认 UA 很长，会把 `-x PROXY` 挤出 200 字截断
# 窗口 —— 测试就复现不到泄漏形态（注入验证时实测过这个坑）。
_SECRET_PX2 = "http://AKIA1234567890\nNewlineSecret@proxy.example:8080"
_saved_proxy2 = M.PROXY
_saved_ua = M.UA
_secret_logs2 = []
_sv_log3 = M.log
try:
    M.PROXY = _SECRET_PX2
    M.UA = "UA"
    M.subprocess.run = _boom
    M.log = lambda m, tag="": _secret_logs2.append((tag, str(m)))
    check(M.proxy_get("https://example.com/", timeout=3, probe=True) is None,
          "超时异常时 proxy_get 应返回 None（换行凭据）")
finally:
    M.PROXY = _saved_proxy2
    M.UA = _saved_ua
    M.subprocess.run = _saved_run
    M.log = _sv_log3
_txt_px2 = " ".join(m for _, m in _secret_logs2)
check("AKIA" not in _txt_px2 and "NewlineSecret" not in _txt_px2,
      f"含换行的代理凭据仍有前缀漏进日志：{_txt_px2[:160]!r}")
check("proxy.example" in _txt_px2,
      f"脱敏后应保留主机名（换行凭据场景），实得：{_txt_px2[:160]!r}")

# ⑮ mask_proxy_url 的统一脱敏形态（2026-12-05 P3：IPv6 字面量必须带回
# 方括号 —— urlparse 的 hostname 会去掉 `[]`，直接拼接得到
# `socks5h://::1:1080`，既歧义又容易被误读成别的端口格式）。
check(M.mask_proxy_url("socks5h://bob:pw@[::1]:1080")
      == "socks5h://[::1]:1080", "IPv6 代理脱敏丢了方括号")
check(M.mask_proxy_url("http://alice:secret@proxy.example:8080")
      == "http://proxy.example:8080", "userinfo 未被剥掉")
check(M.mask_proxy_url("http://proxy.example") == "http://proxy.example",
      "无端口形态不对")
check(M.mask_proxy_url("http://h:99999") == "(已配置，原值不回显)",
      "非法端口应整体回落占位符")
check(M.mask_proxy_url("") == "(已配置，原值不回显)",
      "空串应整体回落占位符")
# 控制字符（ESC 等 C0）不进日志 —— urlsplit 只剥 \t\r\n，
# 其余会原样带进 selfcheck.out/watch.log（第七轮审查 P3）。
check(M.mask_proxy_url("http://ho\x1bst:8080") == "http://host:8080",
      "C0 控制字符没被剥掉")

print(f"ALL PASS ({_ok} 断言)")
