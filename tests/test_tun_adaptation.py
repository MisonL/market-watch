"""TUN/透明代理宿主机适配（2026-12-03）。

## 现场

宿主机开 FlClash TUN（fake-IP 模式）时，直连与云端兜底的连通性会分叉：
`[实测]` 本机 `https://push2` / `https://push2delay` 全被 RST，
`http://push2his` 返回 200，firecrawl 取 clist 成功 496 行。

旧实现的三个问题（都会把"能取到数"误判成"源不可用"）：

1. 站点级连击键只看站点：两台 HTTPS 失败就把明文 HTTP 候选一起判死；
2. 站点短路时连 firecrawl 也跳过 —— 而兜底的出口与本机无关，往往可通；
3. `feeds.health()` 只探前两台（恰好都是 HTTPS）→ 自检报 eastmoney ❌
   并推告警，尽管第三台明文主机一直能取数。

## 判据

· 站点连击按 `协议://站点` 分桶，两种协议互不连累；
· 站点短路只短路**直连**，云端兜底仍试；兜底成功即清零连击；
· `_try_hosts()` 遇到 SITE_DOWN 继续试**另一协议**的候选；
· health 按健康度逐个探、成功即停，并标注"经明文 HTTP 取到"；
· 自检在东财异常时提示本机 DNS 是否落入 fake-IP。
"""
import os
import socket
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_tun_")
os.environ["MW_DIR"] = _SANDBOX
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


import marketlib as M  # noqa: E402
import feeds  # noqa: E402

HTTPS1 = "https://push2.eastmoney.com/api/qt"
HTTPS2 = "https://push2his.eastmoney.com/api/qt"
HTTP1 = "http://push2.eastmoney.com/api/qt"

# ---------------------------------------------------------------------------
# 1. _site_key：协议进键，裸主机名是独立桶
# ---------------------------------------------------------------------------
check(M._site_key("https://push2.eastmoney.com/api/qt") == "https://eastmoney.com",
      f"_site_key 没带协议：{M._site_key(HTTPS1)!r}")
check(M._site_key("http://push2.eastmoney.com/api/qt") == "http://eastmoney.com",
      "_site_key 把 http 与 https 归到了同一个桶")
check(M._site_key("push2.eastmoney.com") == "://eastmoney.com",
      "裸主机名的键没与协议桶分开")
check(M._site_key("") == "" and M._site_key("localhost") == "",
      "空/无点域名不该编造站点键")

# ---------------------------------------------------------------------------
# 2. _try_hosts：HTTPS 全部 SITE_DOWN 时，明文 HTTP 候选仍要取到数
# ---------------------------------------------------------------------------
_orig_fetch = M._fetch
_orig_order = M._ordered_em_hosts
_orig_expired = M.data_expired
_orig_le = M._ordered_real_em_hosts
try:
    M._ordered_em_hosts = lambda: [HTTPS1, HTTPS2, HTTP1]
    M.data_expired = lambda: False
    # ⚠️ 2026-12-28：A 股指数现在**免费优先**（`quotes()` 先问
    # data.eastmoney.com），本段要测的是「HTTPS 全 SITE_DOWN 时明文 HTTP
    # 候选仍取得到」那条主机路径 —— 所以把免费那条桩空，否则 `_src` 会
    # 是 `em_free`、取不到数也不经过 HTTP1，本段就测不到它要测的东西。
    _tun_saved_free = M._free_quote_rows
    M._free_quote_rows = lambda ids: {}

    def _fake_fetch(host, codes, fields):
        if host.startswith("https://"):
            return M.SITE_DOWN        # TUN 宿主机：HTTPS 全被 RST
        return {c: {"f2": 3500.0, "f3": 1.0} for c in codes}

    M._fetch = _fake_fetch
    _out = M.quotes(["1.000001", "1.000300"], allow_backup=False)
    check("1.000001" in _out and "1.000300" in _out,
          f"HTTPS 站点短路后没有继续试明文 HTTP 候选 —— 取到 {sorted(_out)}")
    check(all(_out[c].get("_src", "").endswith("_http")
              for c in ("1.000001", "1.000300")),
          "数据来源没标成明文 HTTP 主机（_src 错了，事后无法回放）")
    # 免费优先那条单独一句：开着免费源时 A 股指数**不该**再走主机
    M._free_quote_rows = lambda ids: {i: {"f2": 3500.0, "f3": 1.0, "f12": i[-6:]}
                                      for i in ids}
    _out_f = M.quotes(["1.000001", "1.000300"], allow_backup=False)
    check(all(_out_f[c].get("_src") == "em_free" for c in ("1.000001", "1.000300")),
          f"A 股指数没走免费优先（应是 em_free）: {_out_f}")
    M._free_quote_rows = _tun_saved_free

    # -----------------------------------------------------------------------
    # 3. _fallback_get：兜底成功必须清零站点连击，否则直连失败会把兜底关掉
    # -----------------------------------------------------------------------
    _orig_proxy = M.proxy_json
    M._SITE_STRIKES.clear()
    M._site_strike("https://push2.eastmoney.com")
    M._site_strike("https://push2delay.eastmoney.com")
    check(M._site_down("https://push2.eastmoney.com"), "前置条件：HTTPS 桶应为不可达")
    M.proxy_json = lambda url, ref=None, timeout=None, **kw: {
        "data": {"diff": [{"f2": 3500.0}]}}
    _d = M._fallback_get("https://push2.eastmoney.com/api/qt/x",
                         host="push2.eastmoney.com")
    check(_d is not None, "兜底桩没生效")
    check(not M._site_down("https://push2.eastmoney.com"),
          "兜底成功后站点连击没清零 —— 直连的失败会攒到阈值，"
          "把后续请求的云端兜底一起关掉（TUN 宿主机上这是唯一可用通道）")
    M.proxy_json = _orig_proxy

    # -----------------------------------------------------------------------
    # 4. health：前两台 HTTPS 失败时继续探第三台明文主机，并标注 http_only
    # -----------------------------------------------------------------------
    _orig_cj = M.cj
    _orig_tx = feeds.from_tencent
    _orig_sn = feeds.from_sina
    _orig_th = feeds.from_ths
    _orig_bd = feeds.from_baidu
    _healthy = {"sh000001": {"px": 3500.0}}
    M._ordered_real_em_hosts = lambda: [HTTPS1, HTTPS2, HTTP1]
    _probed = []

    def _fake_cj(url, **kw):
        _probed.append(url)
        if url.startswith("http://push2."):
            return {"data": {"diff": [{"f2": 3500.0}]}}
        return None

    M.cj = _fake_cj
    feeds.from_tencent = lambda codes: dict(_healthy)
    feeds.from_sina = lambda codes: dict(_healthy)
    feeds.from_ths = lambda codes: dict(_healthy)
    feeds.from_baidu = lambda codes: dict(_healthy)
    _h = feeds.health()
    check(_h.get("eastmoney") is True,
          "前两台 HTTPS 失败后 health 仍报 eastmoney ❌ —— "
          "明文备用主机就在第三台，自检会推假告警")
    check(_h.get("eastmoney_http_only") is True,
          "health 没标注「经明文 HTTP 取到」")
    check(len(_probed) >= 3,
          f"health 只探了 {len(_probed)} 台就收工（应探到成功为止）")
    check(_h.get("eastmoney_backup") is True, "备用主机顶上没记录")
    M.cj = _orig_cj
    feeds.from_tencent = _orig_tx
    feeds.from_sina = _orig_sn
    feeds.from_ths = _orig_th
    feeds.from_baidu = _orig_bd
finally:
    M._fetch = _orig_fetch
    M._ordered_em_hosts = _orig_order
    M.data_expired = _orig_expired
    M._ordered_real_em_hosts = _orig_le

# ---------------------------------------------------------------------------
# 4b. cj(probe=True)：死主机冷却中仍直连；失败不写死亡戳、不记连击
# ---------------------------------------------------------------------------
import json as _json  # noqa: E402
import types as _types  # noqa: E402

_orig_sub = getattr(M, "subprocess")
_orig_fb = M._fallback_get
_orig_ea = M._edge_args
_orig_eok = M._edge_ok
_orig_efail = M._edge_fail
_orig_rlwait = M.RL.wait
_orig_rlok = M.RL.ok
_orig_rlfail = M.RL.fail
_H = "https://push2.eastmoney.com"
_URL = _H + "/api/qt/ulist.np/get?secids=1.000001&fields=f2"


def _fake_run(out):
    def _r(cmd, **kw):
        return _types.SimpleNamespace(stdout=out, returncode=0)
    return _r


try:
    M._edge_args = lambda url: []
    M._edge_ok = lambda url: None
    M._edge_fail = lambda url: None
    M.RL.wait = lambda host=None: True
    M.RL.ok = lambda: None
    M.RL.fail = lambda host=None: None
    M._SITE_STRIKES.clear()

    # (a) 死主机冷却中，probe 仍直连并因成功而清除死亡戳
    M._mark_dead(_H)
    check(M._host_dead(_H, half_open=False), "前置条件：主机应为判死状态")
    M.subprocess = _types.SimpleNamespace(
        run=_fake_run(_json.dumps({"data": {"diff": [{"f2": 3500.0}]}})))
    _d = M.cj(_URL, retries=1, probe=True)
    check(isinstance(_d, dict) and _d.get("data"),
          "probe=True 没有绕过死主机冷却直连 —— 指数退避封顶 1 小时，"
          "源恢复后自检还要盲报 ❌ 一小时")
    check(not M._host_dead(_H, half_open=False),
          "probe 成功后没有清除死亡戳（恢复检测失效）")

    # (b) probe 失败：不重写死亡戳、不记站点连击
    M._SITE_STRIKES.clear()
    M._mark_dead(_H)
    _before = _json.load(open(M.DEAD_HOST_FILE))
    M.subprocess = _types.SimpleNamespace(run=_fake_run(""))
    M._fallback_get = lambda *a, **k: None
    _d2 = M.cj(_URL, retries=1, probe=True)
    check(_d2 is None, "probe 失败应返回 None")
    _after = _json.load(open(M.DEAD_HOST_FILE))
    check(_before == _after,
          "probe 失败重写了 dead_hosts.json —— 每 5 分钟一次的探针会把"
          "指数退避永久钉在最高档")
    check(not M._site_down(_H),
          "probe 失败记了站点连击 —— 探针不该把生产熔断推得更深")

    # (c) 对照：非 probe 的调用仍按判死早退走兜底，不发直连包
    _sentinel = {"data": {"diff": [{"f2": 1.0}]}}
    M._fallback_get = lambda *a, **k: _sentinel
    _calls = []

    def _counting_run(cmd, **kw):
        _calls.append(cmd)
        return _types.SimpleNamespace(stdout="", returncode=0)

    M.subprocess = _types.SimpleNamespace(run=_counting_run)
    _d3 = M.cj(_URL, retries=1)
    check(_d3 is _sentinel, "非 probe 调用没有按判死早退走兜底")
    check(not _calls, f"判死主机上仍发了 {len(_calls)} 个直连包")
finally:
    M.subprocess = _orig_sub
    M._fallback_get = _orig_fb
    M._edge_args = _orig_ea
    M._edge_ok = _orig_eok
    M._edge_fail = _orig_efail
    M.RL.wait = _orig_rlwait
    M.RL.ok = _orig_rlok
    M.RL.fail = _orig_rlfail

# ---------------------------------------------------------------------------
# 5. dns_fake_ip：只认 TUN/fake-IP 网段，且失败绝不抛出
# ---------------------------------------------------------------------------
_orig_ga = socket.getaddrinfo
try:
    socket.getaddrinfo = lambda *a, **k: [
        (socket.AF_INET, 0, 0, "", ("198.18.3.7", 0))]
    M._DNS_FAKE_CACHE.clear()
    check(M.dns_fake_ip("example.invalid") is True,
          "198.18.x.x 没被识别为 fake-IP（TUN 环境提示会失效）")
    socket.getaddrinfo = lambda *a, **k: [
        (socket.AF_INET, 0, 0, "", ("127.0.0.1", 0))]
    M._DNS_FAKE_CACHE.clear()
    check(M.dns_fake_ip("example.invalid") is False,
          "hosts 映射到 127.0.0.1 被误报成 TUN/fake-IP")
    socket.getaddrinfo = lambda *a, **k: (_ for _ in ()).throw(OSError("dns down"))
    M._DNS_FAKE_CACHE.clear()
    check(M.dns_fake_ip("example.invalid") is False,
          "DNS 解析失败时 dns_fake_ip 抛了异常 —— 诊断信息不该影响自检")
finally:
    socket.getaddrinfo = _orig_ga

# ---------------------------------------------------------------------------
# 6. 自检接线：东财异常时提示 fake-IP；元数据键不算源
# ---------------------------------------------------------------------------
with open(os.path.join(_ROOT, "src", "selfcheck.py"), encoding="utf-8") as _f:
    _sc = _f.read()
check('dns_fake_ip("push2.eastmoney.com")' in _sc,
      "自检没有把 fake-IP/TUN 环境提示接到东财异常分支")
check('"eastmoney_http_only"' in _sc,
      "自检把 eastmoney_http_only 当成了数据源（会多打一行 ❌/✅）")

print(f"ALL PASS ({_ok} 断言)")
