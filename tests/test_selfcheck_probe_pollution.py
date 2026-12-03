"""自检不得把夹具主机写进生产网络状态（2026-12-03）。

## 现场

`[预算闸门]` 的 `cj()` 探针用 `http://127.0.0.1:1` 造失败，桩掉了
`_host_dead`（读侧）却没桩 `_mark_dead`（写侧）—— `cj()` 重试耗尽后
照常判死，于是**每次自检都把该主机写进生产** `cache/dead_hosts.json`。
`[实测]` 2026-12-03 10:15 的生产文件里躺着
`{"http://127.0.0.1:1": ..., "http://127.0.0.1:1#n": 3}`。

`[自检对生产状态的副作用]` 的动态层只核对「常量指回生产 + 临时文件已删」，
看不见这类**走正常代码路径**的写入；整文件 sha 比对又会把正常取数写
`host_stat.json` 误报成污染。于是补一条内容级判据：生产诊断文件里出现
回环地址 / RFC 2606 保留域名 / 探针专用主机名，一定是夹具漏出来的。

## 判据

· `_probe_shaped_hosts_in(path)` 只报**探针形状**的键，真实主机原样放行
· `#n` 计数键剥掉后缀再判，且随主键一起报
· 文件缺失 / 坏 JSON / 非 dict 一律返回空（诊断判据不能反过来拖垮自检）
"""
import json
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_probe_pollution_")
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


import selfcheck as SC  # noqa: E402


def _write(obj, name="hosts.json"):
    p = os.path.join(_SANDBOX, name)
    with open(p, "w", encoding="utf-8") as f:
        if isinstance(obj, str):
            f.write(obj)
        else:
            json.dump(obj, f)
    return p


# 1. 探针形状的主机全部被认出（含 #n 计数键、大写域名、带端口回环）
_p = _write({
    "http://127.0.0.1:1": 1.0,
    "http://127.0.0.1:1#n": 3,
    "HTTPS://SHAPE-TEST.EXAMPLE": 1.0,
    "probe.invalid": 2.0,
    "http://localhost:8787": 1.0,
    "https://push2.eastmoney.com": 1.0,
    "http://push2his.eastmoney.com#n": 9,
})
_bad = SC._probe_shaped_hosts_in(_p)
check("http://127.0.0.1:1" in _bad and "http://127.0.0.1:1#n" in _bad,
      "回环地址（含 #n 计数键）没被认出")
check("HTTPS://SHAPE-TEST.EXAMPLE" in _bad, "大写保留域名没被认出")
check("probe.invalid" in _bad, ".invalid 保留域名没被认出")
check("http://localhost:8787" in _bad, "localhost 没被认出")
check(all("eastmoney.com" not in x for x in _bad),
      f"真实主机被误报：{[x for x in _bad if 'eastmoney' in x]}")

# 2. 干净文件必须零误报（push2test 是真实备用主机，不能被当夹具）
_p2 = _write({
    "https://push2.eastmoney.com": 1.0,
    "https://push2.eastmoney.com#n": 52,
    "qt.gtimg.cn": 1.0,
    "https://push2test.eastmoney.com": 1.0,
}, "clean.json")
check(SC._probe_shaped_hosts_in(_p2) == [],
      f"干净文件被误报：{SC._probe_shaped_hosts_in(_p2)}")

# 2b. 接线：三份生产文件喂进来必须形成「文件: 主机」报告
_pol = SC._prod_probe_host_pollution([_p, _p2])
check(any(x.startswith("hosts.json: ") and "127.0.0.1:1" in x for x in _pol),
      "接线后没有报告出污染文件与主机")
check(all("clean.json" not in x for x in _pol), "干净文件进了污染报告")

# 3. 坏输入一律返回空（诊断判据不能自己炸）
_broken = _write("{not json", "broken.json")
check(SC._probe_shaped_hosts_in(_broken) == [], "坏 JSON 没返回空")
_list = _write([1, 2, 3], "list.json")
check(SC._probe_shaped_hosts_in(_list) == [], "顶层非 dict 没返回空")
check(SC._probe_shaped_hosts_in(os.path.join(_SANDBOX, "nope.json")) == [],
      "文件不存在没返回空")

print(f"ALL PASS ({_ok} 断言)")
