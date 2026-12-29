"""云兜底的按主机归因：谁在烧 firecrawl/keenable，看得见才谈得上优化。

`[实测]` 2026-12-29 早间：`fallback_stats.json` 说 firecrawl 已成功 11 次，
但当天日志里「分时补取」只有 2 次，`em_push2` 是 0（行情快照全走免费）——
剩下 9 次**无从归属**。面板与自检那行只有"N/M（%）"，答不出"是谁在用"，
于是"优先免费渠道"这条就只剩一句口号。

判据盯四件事：
1. 主机名归一（带协议 / 不带协议 / 带路径 必须是同一个键）；
2. 与 `ok/fail` 账本同文件共存，**原地更新**不能把对方清掉
   （`_locked_update` 的 mutate 返回新 dict 会被丢弃 —— 本仓库真踩过）；
3. 主机数有上限（state 文件不能无界增长），留的是用得最多的那几台；
4. 报表与两处渲染（自检行、面板 JS）字段对得上，且没有 ok/fail 时不炸。
"""
import os, re, sys, json, time, tempfile, atexit, shutil

if "MW_DIR" not in os.environ:
    _td = tempfile.mkdtemp(prefix="mw_t_")
    os.environ["MW_DIR"] = _td
    atexit.register(shutil.rmtree, _td, ignore_errors=True)
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "src"))
import marketlib as M

_ok = 0


def check(cond, msg):
    global _ok
    assert cond, "❌ " + msg
    _ok += 1


_TODAY = time.strftime("%Y-%m-%d")
_F = os.path.join(tempfile.mkdtemp(prefix="mw_fb_"), "fallback_stats.json")
_old = M._FB_STATS_FILE
M._FB_STATS_FILE = _F


def _seed(obj):
    json.dump(obj, open(_F, "w", encoding="utf-8"), ensure_ascii=False)


def _hosts(chan="firecrawl"):
    d = json.load(open(_F, encoding="utf-8"))
    return (d.get("hosts") or {}).get(chan) or {}


try:
    # ---------- 1. 主机名归一 ----------
    for h in ("https://push2delay.eastmoney.com", "push2delay.eastmoney.com",
              "http://push2delay.eastmoney.com/api/qt/stock/trends2/get"):
        M._fb_host_bump("firecrawl", h, True)
    _h = _hosts()
    check(len(_h) == 1 and _h.get("push2delay.eastmoney.com", {}).get("ok") == 3,
          f"协议/路径没归一，同一主机被拆成多键: {_h}")

    # ---------- 2. 空/脏主机名退化成"未知主机"，不许抛 ----------
    for bad in (None, "", "   ", 123):
        M._fb_host_bump("firecrawl", bad, False)
    _h = _hosts()
    check(_h.get("未知主机", {}).get("fail") == 4,
          f"脏主机名没归到「未知主机」: {_h}")

    # ---------- 3. 与 ok/fail 账本同文件共存：原地更新，别把对方清了 ----------
    # （`_locked_update` 的 mutate 若写成 `d = {...}` 再返回，新字典会被丢弃，
    #   表现是"归因写进去了但 ledger 没了"或反之 —— 静默丢状态。）
    _seed({"day": _TODAY, "firecrawl": {"ok": 40, "fail": 3, "last": "09:27:41"}})
    M._fb_host_bump("firecrawl", "push2his.eastmoney.com", True)
    _d = json.load(open(_F, encoding="utf-8"))
    check(_d.get("firecrawl", {}).get("ok") == 40
          and _d["firecrawl"].get("fail") == 3
          and _d["firecrawl"].get("last") == "09:27:41",
          f"写归因时把通道账本清掉了（mutate 没原地改）: {_d.get('firecrawl')}")
    check(_d["hosts"]["firecrawl"]["push2his.eastmoney.com"]["ok"] == 1,
          "归因没写进去")

    # ---------- 4. 主机数上限，且留的是最常用的 ----------
    _seed({"day": _TODAY, "firecrawl": {"ok": 1, "fail": 0}})
    for i in range(20):
        M._fb_host_bump("firecrawl", f"h{i:02d}.em.com", True)
    for _ in range(3):
        M._fb_host_bump("firecrawl", "h19.em.com", True)
    _h = _hosts()
    check(len(_h) <= M._FB_HOST_KEEP,
          f"主机数没设上限（state 文件会无界增长）: {len(_h)}")
    check("h19.em.com" in _h and int(_h["h19.em.com"]["ok"]) == 4,
          f"裁剪时把最常用的主机丢了: {_h.get('h19.em.com')}")
    # 关键一条：正在用的这台**次数最少**时也绝不能被踢（按总数排序截断的
    # 写法会把它当"最没用的一台"立刻清掉，于是新出现的主机永远上不了榜）
    _seed({"day": _TODAY})
    for i in range(M._FB_HOST_KEEP):
        for _ in range(5):
            M._fb_host_bump("firecrawl", f"big{i}.em.com", True)
    M._fb_host_bump("firecrawl", "brandnew.em.com", True)
    _h = _hosts()
    check("brandnew.em.com" in _h,
          f"刚用的这台被踢掉了（它只有 1 次，按计数截断必然被清）: {sorted(_h)}")
    check(len(_h) <= M._FB_HOST_KEEP, f"踢人后仍超上限: {len(_h)}")
    # 方向判据：填满到上限后 bump 一台**新**主机，必须踢掉"最少用"的那台。
    # （把排序键写成负数时，被踢的会是 `big8`＝用得最多的那台，实测漏网过一次）
    _seed({"day": _TODAY})
    for i in range(1, M._FB_HOST_KEEP + 1):
        for _ in range(i):
            M._fb_host_bump("firecrawl", f"s{i}.em.com", True)
    check(len(_hosts()) == M._FB_HOST_KEEP, f"填满失败: {sorted(_hosts())}")
    M._fb_host_bump("firecrawl", "s99.em.com", True)
    _h = _hosts()
    check("s1.em.com" not in _h,
          f"没踢掉最少用的那台（s1，1 次）: {sorted(_h)}")
    check("s8.em.com" in _h and int(_h["s8.em.com"]["ok"]) == 8,
          f"最常用的那台被误删/计数丢了（方向反了）: {_h.get('s8.em.com')}")
    check(int(_h.get("s99.em.com", {}).get("ok") or 0) == 1,
          f"新用的这台没保住: {_h.get('s99.em.com')}")

    # ---------- 5. 跨日必须清零 ----------
    _seed({"day": "2020-01-01", "firecrawl": {"ok": 99, "fail": 9},
           "hosts": {"firecrawl": {"old.em.com": {"ok": 9}}}})
    M._fb_host_bump("firecrawl", "new.em.com", True)
    _d = json.load(open(_F, encoding="utf-8"))
    check(_d["day"] == _TODAY and "old.em.com" not in _d["hosts"]["firecrawl"]
          and _d["hosts"]["firecrawl"].get("new.em.com", {}).get("ok") == 1,
          f"跨日没重置: {_d}")

    # ---------- 6. 报表：排序 / 截前 3 / 老文件兼容 / 脏条目 ----------
    _seed({"day": _TODAY, "firecrawl": {"ok": 12, "fail": 2},
           "hosts": {"firecrawl": {
               "a.em.com": {"ok": 6, "fail": 1}, "b.em.com": {"ok": 4},
               "c.em.com": {"ok": 3}, "d.em.com": {"ok": 2},
               "坏条目": "不是dict", "e.em.com": {"ok": None, "fail": "x"}}}})
    _r = M._fb_report()
    check(_r["firecrawl"]["ok"] == 12 and _r["firecrawl"]["rate"] == 85.7,
          f"通道账本读错: {_r['firecrawl']}")
    check(_r["firecrawl"]["top"] == "a.em.com 7 / b.em.com 4 / c.em.com 3",
          f"归因排序/截断不对: {_r['firecrawl']['top']}")
    _seed({"day": _TODAY, "keenable": {"ok": 0, "fail": 0, "top": None},
           "hosts": {"keenable": {"z.em.com": {"ok": 5}}}})
    _r = M._fb_report()
    check(_r.get("keenable", {}).get("top") == "z.em.com 5",
          f"只有归因没有 ok/fail 的通道被丢掉了: {_r}")
    check("rate" not in _r["keenable"],
          f"0 次成功率的通道不该硬算 rate（面板会显示 NaN%）: {_r['keenable']}")
    _seed({"day": _TODAY, "firecrawl": {"ok": 3, "fail": 1}})   # 老结构，无 hosts
    _r = M._fb_report()
    check(_r["firecrawl"]["top"] == "", "老文件（没有 hosts 段）读崩或凭空造数")
    _seed({"day": "2020-01-01", "firecrawl": {"ok": 3, "fail": 0}})
    check(M._fb_report() == {}, "跨日后还在报昨天的兜底")

    # ---------- 7. 写不进盘时不许影响取数 ----------
    M._FB_STATS_FILE = "/proc/nope/fallback_stats.json"
    try:
        M._fb_host_bump("firecrawl", "x.em.com", True)
        check(True, "")
    except Exception as e:
        check(False, f"归因写盘失败时抛异常了（它只是统计，不能拖垮取数）: {e}")
    _ok -= 1          # 上面那个 check(True,"") 只为记数
finally:
    M._FB_STATS_FILE = _old
    shutil.rmtree(os.path.dirname(_F), ignore_errors=True)

# ---------- 8. 接线：兜底链末端两个结果点 + 全部失败也要记 ----------
_ml = open(os.path.join(_HERE, "..", "src", "marketlib.py"), encoding="utf-8").read()
_fb = _ml[_ml.index("def _fallback_get("):]
_fb = _fb[:_fb.index("\ndef ")] if "\ndef " in _fb[10:] else _fb[:6000]
check('_fb_host_bump("firecrawl", _fb_host_eff, True)' in _fb,
      "firecrawl 兜底成功没记归因")
check('_fb_host_bump("keenable", _fb_host_eff, True)' in _fb,
      "keenable 兜底成功没记归因")
check('_fb_host_bump("keenable", _fb_host_eff, False)' in _fb,
      "三条兜底全失败没记归因（那正是最烧额度的一种，必须看得见）")
check('"探针" if probe else' in _fb,
      "探针流量没有单列（自检用 x.test 测试 URL，混进生产归因榜实测发生过）")
check("host or (_host_of(url)" in _fb,
      "host 为空时没有从 URL 现场取主机 —— 归因会落进「未知主机」桶（实测 3 条）")

# ---------- 9. 两处渲染都带 top，且用 .get 容错 ----------
_sc = open(os.path.join(_HERE, "..", "src", "selfcheck.py"), encoding="utf-8").read()
_blk = _sc[_sc.index("_fb_bits =") - 1400: _sc.index("云端兜底（今日）")]
check("_fb_report" in _blk and "主要在" in _sc, "自检那行没渲染归因")
# 行为化：任何 `...['rate']` / `...['ok']` 裸下标都可能 KeyError
# （mutant 写成 `_fb_report()[_ch]['rate']` 时，只查 `_v['rate']` 是抓不到的）
check(not re.search(r"\]\['(rate|ok|fail)'\]", _blk)
      and not re.search(r"_v\['(rate|ok|fail)'\]", _blk),
      "自检仍在裸下标取 rate/ok（只有归因、没有 ok/fail 的条目会让这一行整段炸掉）")
_wb = open(os.path.join(_HERE, "..", "src", "webui.py"), encoding="utf-8").read()
check('主要 ${v.top}' in _wb and _wb.count("v.top") >= 2,
      "面板没把归因渲染进两个分支（有成功率 / 只有归因）")

print(f"ALL PASS ({_ok} 个断言)")
