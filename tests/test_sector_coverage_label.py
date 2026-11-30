"""板块名单残缺时，推送里必须标出来（2026-11-30 用户实报）。

## 现场

13:33 那条推送：

    关注板块：存储芯片 +5.21%（+69.7 亿）、半导体 +4.85%（+82.2 亿）…
    今日涨幅 TOP3：保健品 +2.24%

同一条消息里两套数据自相矛盾。真相是那一轮 `clist(m:90+t:3)` 完全取不到
（0 条）、行业只取到 2 条，候选池 `pool=2` —— "涨幅第一"其实只是"仅有的
两个板块里较高的那个"。而推送里一个字都没说。

`_sector_meta`（state/total）2026-11-29 就加好了，但**只有面板读了它**，
推送文案一次都没读。用户真正看的是推送 —— 于是这个能力在生产里等于不存在。

## 判据

  · `complete` -> 不加任何标注（不能每条推送都塞一句废话）
  · `partial`  -> 必须写出已取/总数
  · `unknown`/缺键 -> 必须说"未确认"（否则和"确定完整"长得一样）
  · 形状坏（`_sector_meta` 是 str/None）-> 不抛异常
"""
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_cov_")
os.environ["MW_DIR"] = _SANDBOX
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


from analyze import _chg_board, _sector_coverage  # noqa: E402


def _hot(state, total, pool):
    d = {"strong": [{"name": "保健品", "chg": 2.24}],
         "top_up": [{"name": "保健品", "chg": 2.24}],
         "top_dn": [{"name": "公交", "chg": -0.07}],
         "pool": pool}
    if state is not _MISSING:
        d["_sector_meta"] = {"state": state, "total": total}
    return d


class _MISSING_TYPE:
    pass


_MISSING = _MISSING_TYPE()


# 1. 完整时闭嘴
check(_sector_coverage(_hot("complete", 496, 496)) == "",
      "complete 时不该加标注（会变成每条推送一句废话）")

# 2. 部分：必须给出两个数字
_out = _sector_coverage(_hot("partial", 496, 2))
check("2" in _out and "496" in _out, f"partial 没写出已取/总数：{_out!r}")
check("不完整" in _out or "仅供参考" in _out, f"partial 没说明含义：{_out!r}")

# 3. 未知 / 缺键：也要说
for _st in ("unknown", None, _MISSING):
    _o = _sector_coverage(_hot(_st, 0, 0))
    check(bool(_o), f"state={_st!r} 时没有任何提示 —— "
                    "读者无法区分「确定完整」和「根本不知道」")

# 4. 段头真的带上了
_lines = _chg_board(_hot("partial", 496, 2), "top_up", "今日涨幅 TOP3")
check(bool(_lines), "涨跌榜没出内容")
check("496" in _lines[0], f"段头没带完整度：{_lines[0]!r}")

# 5. 形状坏不许抛
for _bad in ({}, {"_sector_meta": None}, {"_sector_meta": "x"},
             {"_sector_meta": {"state": "partial"}}, None, [], "s"):
    _sector_coverage(_bad)     # 抛异常即失败

print(f"ALL PASS ({_ok} 断言)")
