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

# 4. 别的站点不受影响
check(not M._site_down("qt.gtimg.cn"), "把东财的故障算到了腾讯头上")

# 5. 任一台成功即清零
M._site_reset(H2)
check(not M._site_down(H1), "主机成功后站点连击没清零")

# 6. 短路时必须返回 SITE_DOWN 哨兵（不是空 dict、不是 None）
M._SITE_STRIKES.clear()
M._site_strike(H1)
M._site_strike(H2)
_r = M.cj(f"https://{H1}/api/qt/clist/get?pn=1")
check(_r is M.SITE_DOWN,
      f"站点不可达时返回了 {type(_r).__name__} 而不是 SITE_DOWN 哨兵 —— "
      "空 dict 会被 `_mark_dead` 当成主机故障，恢复后多等一个 DEAD_TTL")

# 7. 哨兵必须 falsy（所有 `if d and d.get(...)` 的消费方才能自然降级）
check(not M.SITE_DOWN, "SITE_DOWN 是 truthy —— 会让 `if d and ...` 穿透并抛异常")

# 8. 不落盘（进程内生效，进程退出即忘）
check(not os.path.exists(os.path.join(_SANDBOX, "state", "cache", "site_strikes.json")),
      "站点连击被落盘了 —— 一次瞬时封禁会变成跨进程的长时间盲区")

print(f"ALL PASS ({_ok} 断言)")
