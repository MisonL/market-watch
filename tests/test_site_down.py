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

# 2. 未达阈值前不判死（单台抖动不该连累整个站点）
M._SITE_STRIKES.clear()
for _ in range(M.SITE_FAIL_STRIKES - 1):
    M._site_strike(H1)
check(not M._site_down(H1), "未达阈值就判站点不可达，太激进")
check(not M._site_down(H2), "同站点另一台不该受未达阈值的影响")

# 3. 达阈值后，**同站点的另一台**也被短路（这是核心价值）
M._site_strike(H1)
check(M._site_down(H1), "达阈值后仍判可达")
check(M._site_down(H2),
      "同站点另一台没被短路 —— 那它就还会被逐页重试，正是要避免的")

# 4. 别的站点不受影响
check(not M._site_down("qt.gtimg.cn"), "把东财的故障算到了腾讯头上")

# 5. 任一台成功即清零
M._site_reset(H2)
check(not M._site_down(H1), "主机成功后站点连击没清零")

# 6. 短路时必须返回 SITE_DOWN 哨兵（不是空 dict、不是 None）
M._SITE_STRIKES.clear()
for _ in range(M.SITE_FAIL_STRIKES):
    M._site_strike(H1)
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
