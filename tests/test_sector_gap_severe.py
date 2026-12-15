#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""板块名单缺口过线时，涨跌榜必须**整段降级**，不能只加一句"名次不完整"。

## 现场（2026-12-15 实盘）

    10:33:11 [FEED] clist(m:90+t:3) 第 4 页失败，但云端兜底（firecrawl/keenable）
                    均不可用，重试无意义，直接放弃该页
    10:33:11 [FEED] clist(m:90+t:3) 名单不完整：已取 300/576 条（缺 276 个）

那轮概念板块只取到 **300/576（缺 48%）**，因为两家云端兜底同时不可用。
而推送里的写法仍是「仅取到 300/576 个板块，名次不完整」+ 照常列出
「今日涨幅 TOP3」三行 —— 读者看的是数字不是标题，那个 TOP1 会被当成
"全市场第一"，实际只是"已取到的 300 个里第一"。当天还有一轮 499/576。

## 判据

- `_sector_gap()`：`(got, total, ratio)`；`got` 缺失返回 None（不拿 pool 冒充）
- 缺口 > 10% 且**两端没被校准** → "本轮板块名次不可用"
- 缺口 > 10% 但 `extremes_f3_ok=True` → **不判严重**：那种情况下涨跌两端
  已按全市场排序各钉了一页，名次本身是准的（2026-12-11 的教训，反向误报）
- `_chg_board()` 在严重缺口时不渲染名次行，只留段头 + 一行说明
  （段头的 `【今日涨幅 TOP3】` 稳定前缀必须保留 —— 自检的段提取以它为锚）
- 小缺口（495/496，0.2%）**行为不变**：照常给名次，只标"不完整"
"""
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_gapsev_")
os.environ["MW_DIR"] = _SANDBOX
sys.path.insert(0, os.path.join(_ROOT, "src"))

import analyze as A

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


def _hot(got, total, extremes=False, state="partial"):
    return {
        "_sector_meta": {"state": state, "got": got, "total": total,
                         "extremes_f3_ok": extremes},
        "top_up": [{"name": "保健品", "chg": 2.24},
                   {"name": "公交", "chg": 1.10}],
        "top_dn": [{"name": "贵金属", "chg": -1.50}],
    }


# ---------- ① 缺口比例 ----------
check(A._sector_gap(_hot(300, 576)) == (300, 576, 276 / 576.0),
      f"① 300/576 的缺口比例算错：{A._sector_gap(_hot(300, 576))}")
check(A._sector_gap(_hot(576, 576))[2] == 0.0, "① 无缺口时比例应为 0")
check(A._sector_gap({"_sector_meta": {"state": "partial", "total": 576}}) is None,
      "① 缺 got 时必须返回 None（不能拿 pool 冒充实取行数）")
check(A._sector_gap({"top_up": []}) is None, "① 没有 _sector_meta 时返回 None")

# ---------- ② 严重判据 ----------
check(A._sector_gap_severe(_hot(300, 576)) is True,
      "② 48% 缺口必须判严重")
check(A._sector_gap_severe(_hot(499, 576)) is True,
      f"② 77/576 = 13.4% 超过一成，应判严重，实得 "
      f"{A._sector_gap_severe(_hot(499, 576))}")
check(A._sector_gap_severe(_hot(495, 496)) is False,
      "② 495/496（0.2%）不该判严重 —— 那是每天的正常小缺口")
check(A._sector_gap_severe(_hot(300, 576, extremes=True)) is False,
      "② 两端已按全市场校准时不判严重（名次本身是准的，判严重是反向误报）")

# ---------- ③ 措辞 ----------
_c = A._sector_coverage(_hot(300, 576))
check("不可用" in _c, f"③ 严重缺口必须写「不可用」，实际 {_c!r}")
check("47.9%" in _c, f"③ 要给出缺口比例（一位小数，别四舍五入成 100%）：{_c!r}")
check("300/576" in _c, f"③ 要给出已取/总数，实际 {_c!r}")
_c2 = A._sector_coverage(_hot(495, 496))
check("不可用" not in _c2 and "不完整" in _c2,
      f"③ 小缺口保持原措辞（不完整、不是不可用），实际 {_c2!r}")

# ---------- ④ 渲染：严重缺口不给名次行 ----------
_rows = A._chg_board(_hot(300, 576), "top_up", "今日涨幅 TOP3")
check(len(_rows) == 2,
      f"④ 严重缺口应只出段头+说明两行，实得 {len(_rows)} 行：{_rows}")
check(_rows[0].startswith("【今日涨幅 TOP3】"),
      f"④ 段头的稳定前缀不能丢（自检靠它提取段落）：{_rows[0]!r}")
check("不可用" in _rows[1], f"④ 说明行要说清不可用：{_rows[1]!r}")
check(not any("保健品" in r for r in _rows),
      f"④ 严重缺口下不许出现名次行：{_rows}")

# ---------- ⑤ 小缺口：行为不变 ----------
_rows2 = A._chg_board(_hot(495, 496), "top_up", "今日涨幅 TOP3")
check(len(_rows2) == 3, f"⑤ 小缺口应照常给 2 行名次（共 3 行），实得 {len(_rows2)}")
check(any("保健品" in r for r in _rows2), f"⑤ 小缺口必须照常渲染名次：{_rows2}")
check("不完整" in _rows2[0], f"⑤ 段头仍要标「不完整」：{_rows2[0]!r}")

# ---------- ⑥ 校准过的大缺口：仍给名次（只标不完整）----------
_rows3 = A._chg_board(_hot(300, 576, extremes=True), "top_up", "今日涨幅 TOP3")
check(len(_rows3) == 3,
      f"⑥ extremes_f3_ok 时名次可用，应照常渲染，实得 {len(_rows3)} 行：{_rows3}")

print(f"ALL PASS ({_ok} 断言)")