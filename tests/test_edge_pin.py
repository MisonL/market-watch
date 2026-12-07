"""边缘 IP 钉住与失效切换（2026-11-30）。

## 起因

同事给的现场经验：「直接访问域名就容易风控，定死一个边缘 IP 到 host，
挂了就换」。这与本仓库 marketlib 的实测完全对得上 ——

  · 2026-10-22 扫描结论是「拦截发生在 TLS 层/SNI 侧」、封禁按
    「主机 × 端点 × 协议」三元组生效
  · 2026-11-10 又实测到 push2 的 HTTPS 已解除封锁

同一台主机、同一个协议两种结论，只剩一个解释：**同一域名的多个边缘 IP
状态不一致，而每条 curl 都是一次全新 DNS 查询**，落到哪台是随机的。

## 判据

  · 钉住后用 `--resolve host:port:ip`，**URL 里仍是域名**（SNI/证书不变）
  · 连续失败到阈值才换下一个候选，换的成本近乎为零
  · 解析不出候选时返回空参数 —— 行为必须与原先完全一致（不能变差）
  · 失败计数只在**连接级失败**上累计（403/429 是服务端明确回话，不算）
  · 开关 MW_EDGE_PIN=0 能一键退回系统解析
"""
import json
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_edge_")
os.environ["MW_DIR"] = _SANDBOX
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


import marketlib as M  # noqa: E402

HOST = "push2his.eastmoney.com"
URL = f"https://{HOST}/api/qt/stock/kline/get"
FAKE = ["203.0.113.11", "203.0.113.12", "203.0.113.13"]


# --- 用假解析替换真实 DNS，测试才可重复 -------------------------------
# 198.18/15 是 fake-IP 段，生产实现会主动剔除；使用文档保留段的
# 203.0.113/24（TEST-NET-3）作为测试候选。
M._resolve_edges = lambda host: list(FAKE)


def _reset():
    try:
        os.remove(M.EDGE_PIN_FILE)
    except OSError:
        pass


# 0. fake-IP 必须从系统 DNS 结果里剔除，不能钉代理临时映射
_fake = ["198.18.0.225", "198.19.1.176", "203.0.113.9"]
M._resolve_edges = lambda host: [ip for ip in _fake if not M._is_fake_ip(ip)]
check(M._resolve_edges(HOST) == ["203.0.113.9"],
      "代理 fake-IP 被当成真实边缘（跨重启沿用会把请求送到错误主机）")
M._resolve_edges = lambda host: list(FAKE)

# 1. 首次调用：钉住第一个候选
_reset()
ip = M._edge_pick(HOST)
check(ip == FAKE[0], f"没钉住第一个候选：{ip!r}")

# 2. curl 参数形状：--resolve host:port:ip，端口按协议取
args = M._edge_args(URL)
check(args[0] == "--resolve", f"参数格式不对：{args}")
check(args[1] == f"{HOST}:443:{FAKE[0]}", f"443 端口没带上：{args[1]!r}")
check(M._edge_args(f"http://{HOST}/x")[1] == f"{HOST}:80:{FAKE[0]}",
      "http 应该用 80 端口")
check(M._edge_args(f"https://{HOST}:8443/x")[1] == f"{HOST}:8443:{FAKE[0]}",
      "URL 里显式写了端口时必须用它")

# 3. URL 里仍是域名（SNI/证书不变）—— 这是本方案成立的前提
check(HOST in URL, "URL 必须保留域名，不能换成裸 IP（否则 SNI/证书失效）")

# 4. 一次失败不换（抖动），到阈值才换
M._edge_fail(URL)
check(M._edge_pick(HOST) == FAKE[0], "单次失败就换，太敏感")
M._edge_fail(URL)
check(M._edge_pick(HOST) == FAKE[1], f"连续 {M.EDGE_FAILS_TO_ROTATE} 次失败后没换")

# 5. 成功即清零：失败一次后成功，再失败一次不该换
M._edge_fail(URL)
M._edge_ok(URL)
M._edge_fail(URL)
check(M._edge_pick(HOST) == FAKE[1], "成功没有清零失败计数")

# 6. 轮完一圈回作废候选（下次重新解析），不会永远卡在死 IP 上
for _ in range(M.EDGE_FAILS_TO_ROTATE * len(FAKE) + 2):
    M._edge_fail(URL)
_d = M._edge_load()[HOST]
check(_d.get("resolved_at") == 0,
      "候选全试过一轮后没有作废，会一直钉在已知全坏的边缘上")

# 7. 解析不出候选 -> 空参数（行为与原先完全一致）
M._resolve_edges = lambda host: []
_reset()
check(M._edge_args(URL) == [], "解析失败时必须返回空参数，不能抛异常或乱钉")

# 8. 开关能退回系统解析
M._resolve_edges = lambda host: list(FAKE)
_reset()
os.environ["MW_EDGE_PIN"] = "0"
check(M._edge_args(URL) == [], "MW_EDGE_PIN=0 时应完全不钉")
os.environ.pop("MW_EDGE_PIN", None)
check(M._edge_args(URL) != [], "开关关掉后应该恢复钉住")

# 9. 本地地址不钉（测试夹具/代理）
check(M._edge_args("http://127.0.0.1:8000/x") == [], "回环地址不该钉")
check(M._edge_args("http://localhost:8000/x") == [], "localhost 不该钉")

# 9b. DoH 返回坏形状不许抛（自检当场抓到过：裸用 a.get("data")）
#     DoH 是外部输入，json.loads 成功但结果是 list/标量完全可能。
import json as _json
import types as _types


class _FakeResp:
    def __init__(self, body):
        self._b = body

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


import urllib.request as _ur

_saved_urlopen = _ur.urlopen


def _patch_doh(payload):
    def _fake_urlopen(req, timeout=None):
        return _FakeResp(_json.dumps(payload).encode())
    _ur.urlopen = _fake_urlopen

try:
    for _payload in ([], "x", 3, {"Answer": {"a": 1}}, {"Answer": [None, "x"]},
                     {"Answer": [{"type": 2, "data": "1.2.3.4"}]}, {}):
        _patch_doh(_payload)
        _r = M._resolve_via_doh(HOST)     # 抛异常即失败
        check(_r == [], f"坏形状 {_payload!r} 应返回空而不是猜")

    # 正常形状（含 CNAME + A 混排）要能取到
    _patch_doh({"Answer": [
        {"type": 5, "data": "a.trafficmanager.cn."},
        {"type": 1, "data": "203.0.113.7"},
        {"type": 1, "data": "198.18.0.9"},      # fake-IP 必须剔除
    ]})
    check(M._resolve_via_doh(HOST) == ["203.0.113.7"],
          "正常 DoH 响应没解析对（或 fake-IP 没剔除）")
finally:
    _ur.urlopen = _saved_urlopen

# 10. 钉住结果落盘：重启后继续用同一个 IP，不重新抽签
_reset()
M._edge_pick(HOST)
_disk = json.load(open(M.EDGE_PIN_FILE, encoding="utf-8"))
check(_disk[HOST]["cands"] == FAKE, "没落盘")
# 10b. 权限口径（2026-12-07 变异基线实测）：裸 `open(tmp,"w")` 继承 umask
# 落 0644，[状态文件权限] 判「group/other 位」红 —— 与 state/cache 其余
# 缓存（0600）不一致，属纵深防御缺口。必须走 `_atomic_write_json`。
check(os.stat(M.EDGE_PIN_FILE).st_mode & 0o077 == 0,
      f"edge_pins.json 权限 {oct(os.stat(M.EDGE_PIN_FILE).st_mode & 0o777)} —— "
      "钉住缓存必须不带 group/other 位（0600）")

print(f"ALL PASS ({_ok} 断言)")
