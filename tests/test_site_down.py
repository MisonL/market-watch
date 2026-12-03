"""站点级不可达：别把取数预算烧在注定失败的请求上（2026-12-01）。

## 现场

`[实测]` 2026-12-01 09:55–11:10：东财对本站出口实施封禁 ——
`push2` 与 `push2delay` **同时**返回 000 空响应，而腾讯/新浪/百度全部 200。

主机级熔断（`_host_dead`）是**按主机**计的，挡不住这个形态：
两台主机轮流失败，`clist` 每翻一页都要把两台各试一遍、再试 firecrawl 兜底。
那一轮取数 **136s**（自身上限 120s），而取数预算正是从 AI 的 240s 里扣的
—— AI 只剩地板值，退模板兜底。

## 判据

· 同站点 **不同主机** 连续失败到阈值 -> 本进程内短路该站点
· 任一台成功后清零（说明站点是通的，之前只是单台问题）
· 短路时返回 `SITE_DOWN` 哨兵，**必须与"主机给了空数据"可区分**
  （否则 `_mark_dead` 会把主机判死，恢复后还多等一个 DEAD_TTL）
· 只在进程内、不落盘：进程一退就忘，下一轮重新试，自愈及时
"""
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_sitedown_")
os.environ["MW_DIR"] = _SANDBOX
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


import marketlib as M  # noqa: E402

H1 = "push2.eastmoney.com"
H2 = "push2delay.eastmoney.com"

# 1. 站点归并：两台主机必须归到同一个站点
check(M._site_of(H1) == M._site_of(H2) == "eastmoney.com",
      f"站点归并失败：{M._site_of(H1)} vs {M._site_of(H2)}")
check(M._site_of("qt.gtimg.cn") == "gtimg.cn", "腾讯应归到 gtimg.cn")
check(M._site_of("") == "" and M._site_of("localhost") == "",
      "空/无点域名不该编造站点")

# 2. 只有一台主机失败时**不**判站点不可达（那是主机级，由主机熔断负责）
M._SITE_STRIKES.clear()
for _ in range(20):
    M._site_strike(H1)          # 同一台反复失败
check(not M._site_down(H1),
      f"单台主机失败 {20} 次就判站点不可达 —— 单台故障该由主机级熔断处理，"
      "连累同站其它主机是误伤")

# 3. **第二台不同主机**也失败 -> 判定站点不可达（今天的形态：两台同时 000）
M._site_strike(H2)
check(M._site_down(H1), "两台不同主机都失败后仍判可达")
check(M._site_down(H2),
      "同站点另一台没被短路 —— 那它就还会被逐页重试，正是要避免的")

# 3b. **带端口的主机名必须归并到同一站点**（2026-12-01 自查）：
#     不剥端口的话两台主机一个归 eastmoney.com、一个归 eastmoney.com:8443，
#     熔断永远凑不齐"两台不同主机"。
check(M._site_of(H1 + ":8443") == "eastmoney.com",
      f"带端口的主机名没归并到同一站点：{M._site_of(H1 + ':8443')!r}")
check(M._site_of(H1) == M._site_of(H1 + ":8443"),
      "同一台主机带不带端口应归并到同一个站点")

# 3c. IPv4 / IPv6：无站点可言，不应参与同站归并
check(M._site_of("111.222.33.44") == "", "IPv4 address leaked into a site key")
check(M._site_of("2001:db8::1") == "" or ":" in M._site_of("2001:db8::1"),
      "IPv6 leak")

# 3d. **跨过阈值只留痕一次**（2026-12-03）：站点短路后 `_fallback_get` 仍会
#     继续累计（TUN 宿主机上兜底要保留），原实现每次累计都打一行，
#     实测单秒刷出 10+ 行同样的「累计 N 次」。
M._SITE_STRIKES.clear()
_logs = []
_orig_log = M.log
M.log = lambda msg, tag="": _logs.append(msg)
try:
    M._site_strike("https://h1.eastmoney.com")
    M._site_strike("https://h2.eastmoney.com")   # 跨阈值：留痕
    M._site_strike("https://h3.eastmoney.com")   # 不应再留痕
    M._site_strike("https://h1.eastmoney.com")
finally:
    M.log = _orig_log
check(sum(1 for _x in _logs if "站点" in _x) == 1,
      f"站点不可达留痕打了 {sum(1 for _x in _logs if '站点' in _x)} 行"
      "（应只在跨过阈值时打 1 行）")

# 4. 别的站点不受影响
check(not M._site_down("qt.gtimg.cn"), "把东财的故障算到了腾讯头上")

# 5. 同协议内任一台成功即清零
M._site_reset(H2)
check(not M._site_down(H1), "主机成功后站点连击没清零")

# 5b. **协议分键**（2026-12-03，TUN 宿主机适配）：HTTPS 两台都死了，
#     不代表同站点的明文 HTTP 候选也要被跳过。
#     `[实测]` TUN 宿主机上 https://push2 / https://push2delay 全被 RST，
#     而 http://push2his 返回 200 —— 旧键（只看站点）会把整站判死。
M._SITE_STRIKES.clear()
M._site_strike("https://" + H1)
M._site_strike("https://" + H2)
check(M._site_down("https://" + H1), "HTTPS 两台失败后 HTTPS 桶未判死")
check(not M._site_down("http://" + H1),
      "HTTPS 的失败把同站点的明文 HTTP 候选一起判死了 —— "
      "TUN 宿主机上 HTTPS 被 RST 而 HTTP 可通，两者必须分键")
check(not M._site_down(H1),
      "裸主机名的桶与协议桶混在一起了（协议必须进键）")
# 反向：HTTP 桶独立累计，且成功只清自己的桶
M._site_strike("http://" + H1)
check(not M._site_down("http://" + H1), "HTTP 只有一台失败就判死了")
M._site_reset("http://" + H1)
check(not M._site_down("http://" + H2), "HTTP 桶成功后没清零")
check(M._site_down("https://" + H1),
      "HTTP 成功把 HTTPS 桶也清零了 —— 两条协议路径必须各自判定")

# 6. 短路时必须返回 SITE_DOWN 哨兵（不是空 dict、不是 None）
# ⚠️ 2026-12-03：站点短路现在会**先走云端兜底**（TUN 宿主机上兜底出口
# 与本机不同，常常能取到数）。这里把兜底桩成失败，验证“兜底也失败”时
# 仍返回哨兵；随后再验证“兜底成功”时直接返回数据。
_orig_fb = M._fallback_get
M._SITE_STRIKES.clear()
M._site_strike("https://" + H1)
M._site_strike("https://" + H2)
M._fallback_get = lambda *a, **k: None
_r = M.cj(f"https://{H1}/api/qt/clist/get?pn=1")
check(_r is M.SITE_DOWN,
      f"站点不可达且兜底失败时返回了 {type(_r).__name__} 而不是 SITE_DOWN 哨兵 —— "
      "空 dict 会被 `_mark_dead` 当成主机故障，恢复后多等一个 DEAD_TTL")
M._fallback_get = lambda *a, **k: {"data": {"diff": [{"f2": 3500.0}]}}
_r2 = M.cj(f"https://{H1}/api/qt/clist/get?pn=1")
check(_r2 is not M.SITE_DOWN and isinstance(_r2, dict),
      "站点短路把云端兜底也跳过了 —— TUN/透明代理宿主机上本机路径坏了时，"
      "兜底是唯一能取到数的通道")
M._fallback_get = _orig_fb

# 6b. 明文 HTTP 的候选**不受** HTTPS 站点短路影响：仍会发起直连
#     （这里只验证 `_site_down` 的分键判据，见 5b；真正的取数路径
#     由 test_tun_adaptation.py 的 _try_hosts 用例覆盖）

# 7. 哨兵必须 falsy（所有 `if d and d.get(...)` 的消费方才能自然降级）
check(not M.SITE_DOWN, "SITE_DOWN 是 truthy —— 会让 `if d and ...` 穿透并抛异常")

# 8. 不落盘（进程内生效，进程退出即忘）
check(not os.path.exists(os.path.join(_SANDBOX, "state", "cache", "site_strikes.json")),
      "站点连击被落盘了 —— 一次瞬时封禁会变成跨进程的长时间盲区")

# 9. 探针经**兜底链**失败也不记站点连击（2026-12-03）
#    `cj(probe=True)` 承诺"失败不写死亡戳/不计主机失败/不记站点连击"，
#    但探针直连失败后仍走 `_fallback_get`，原先兜底全败时照样
#    `_site_strike` —— 承诺在兜底这一层是假的。自检探针不该把生产
#    熔断推得更深（本进程内同站点后续请求会被无谓短路）。
_PH = "probe-fallback.example"
_PURL = "http://" + _PH + "/x"
_orig_px, _orig_fc, _orig_kj = (M.proxy_json, M.firecrawl_json,
                                M.keenable_json)
M.proxy_json = lambda *a, **k: None
M.firecrawl_json = lambda *a, **k: None
M.keenable_json = lambda *a, **k: None   # 第三级也必须桩掉（审查 P1）
try:
    M._SITE_STRIKES.clear()
    _pkey = M._site_key(_PURL)
    M._fallback_get(_PURL, host=_PH, probe=True)
    check(_pkey not in M._SITE_STRIKES,
          "probe=True 的兜底失败记了站点连击 —— 自检探针会把生产熔断推得更深")
    M._fallback_get(_PURL, host=_PH, probe=False)
    check(isinstance(M._SITE_STRIKES.get(_pkey), dict)
          and M._SITE_STRIKES[_pkey].get("total") == 1,
          "非探针的兜底失败没记站点连击 —— 判据本身失效了")
finally:
    M.proxy_json, M.firecrawl_json, M.keenable_json = (
        _orig_px, _orig_fc, _orig_kj)

print(f"ALL PASS ({_ok} 断言)")
