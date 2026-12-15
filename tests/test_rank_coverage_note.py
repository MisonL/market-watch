#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""涨跌榜段头的「名单完整度/降级源」标注：AI 路径必须与兜底路径同口径。

## 实测背景（2026-12-02）

`_sector_coverage` 的标注早就写进了 brief（`_chg_board`）与兜底模板，
但 **AI 路径从不转述**：`state/history/pushes.jsonl` 363 条推送里
`名次仅供参考` 出现 **0 次**。板块源降级那几轮，读者看到
「今日涨幅 TOP3 / 玻璃行业 +2.45%」—— 不知道名次来自新浪 48 个粗分类。

11-30 用户实报的也是同一件事（pool=2 时"涨幅第一"其实只是仅有的两个）。

## 本文件锁住什么

① 降级源：两个榜的段头都补上「降级自新浪行业 … 名次仅供参考」
② 部分名单：补「名次不完整」
③ 名单完整且全部评估过（标注为空串）→ 输出**逐字不变**
④ 兜底文本已带标注 → 不重复补
⑤ 盘前标注（`（盘前参考价）`）在前、完整度标注在后，与兜底模板同序
⑥ 行首缩进保留；非榜单文本（事件推送）逐字不变
"""
import os
import sys
import tempfile

os.environ.setdefault("MW_DIR", tempfile.mkdtemp(prefix="mw_t_rankcov_"))

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "src"))

import analyze as A

_ok = 0


def check(cond, msg):
    global _ok
    if cond:
        _ok += 1
    else:
        print(f"  ❌ {msg}")
        sys.exit(1)


_TEXT = """\
**建议**
> 风险 测试。

**今日涨幅 TOP3**
玻璃行业 +2.45%
开发区 +2.40%
电子信息 +1.10%

**今日跌幅 TOP3**
水泥行业 -0.72%
金融行业 -0.59%
船舶制造 -0.53%"""

_DEG = {"_sector_meta": {"state": "degraded", "total": 48}, "pool": 0}
_PART = {"_sector_meta": {"state": "partial", "total": 496, "got": 2},
         "pool": 2}
_FULL = {"_sector_meta": {"state": "complete", "total": 496}, "pool": 496,
         "members_unseen": 0}

try:
    # ---------- ① 降级源：两个段头都补 ----------
    _t1 = A._ensure_rank_cov(_TEXT, _DEG)
    check(_t1.count("降级自新浪行业 48 个粗分类") == 2,
          f"降级标注没补到两个段头: {_t1.count('降级自新浪行业')}")
    check("**今日涨幅 TOP3**（板块名单降级自新浪行业" in _t1,
          "涨幅榜段头后没有紧跟降级标注")
    check("**今日跌幅 TOP3**（板块名单降级自新浪行业" in _t1,
          "跌幅榜段头后没有紧跟降级标注")
    check("名次仅供参考" in _t1, "标注缺「名次仅供参考」")
    # 条目数字一个字不能动
    check("玻璃行业 +2.45%" in _t1 and "水泥行业 -0.72%" in _t1,
          "补标注时改动了条目行")

    # ---------- ② 部分名单 ----------
    # ⚠️ 2026-12-15：2/496 是 99.6% 缺口，属于「名次不可用」那一档
    # （见 `_sector_gap_severe`）—— 本条的意图是「两个段头都要补上
    # 同口径标注」，不锁定具体措辞，所以这里按严重档断言。
    _t2 = A._ensure_rank_cov(_TEXT, _PART)
    check("不可用" in _t2 and _t2.count("不可用") == 2,
          f"部分名单（严重档）标注没补到两个段头: {_t2!r}")
    check("2/496" in _t2, f"部分名单标注要带已取/总数: {_t2!r}")
    # 小缺口仍走原措辞（这条把两档的分界钉住）
    _PART2 = {"_sector_meta": {"state": "partial", "total": 496, "got": 495},
              "pool": 495}
    _t2b = A._ensure_rank_cov(_TEXT, _PART2)
    check("名次不完整" in _t2b and _t2b.count("名次不完整") == 2,
          f"小缺口（495/496）应仍是「名次不完整」: {_t2b!r}")
    check("不可用" not in _t2b, f"小缺口不该升级成不可用: {_t2b!r}")

    # ---------- ③ 名单完整 -> 逐字不变 ----------
    check(A._ensure_rank_cov(_TEXT, _FULL) == _TEXT,
          "名单完整时输出被改动了（不应凭空加标注）")

    # ---------- ④ 兜底文本已带标注 -> 不重复 ----------
    # ⚠️ 2026-12-03：夹具必须把**两个段头**都标注上。原夹具只标了涨幅榜，
    # 旧实现靠全局 `_cov in txt` 短路整段返回；而那条短路本身是缺陷
    # （标注在别处出现就永远补不上榜段头 —— 审查 P2-12），已删。
    # 现在的逐行判据会把只标了一处的夹具补上第二处，这是**正确**行为；
    # 本条要锁的是"已标注的段头不再重复补"。
    _cov = ("（板块名单降级自新浪行业 48 个粗分类，"
            "无资金/涨跌家数，名次仅供参考）")
    _fb = _TEXT.replace("**今日涨幅 TOP3**", "**今日涨幅 TOP3**" + _cov)
    _fb = _fb.replace("**今日跌幅 TOP3**", "**今日跌幅 TOP3**" + _cov)
    check(A._ensure_rank_cov(_fb, _DEG) == _fb,
          "已有标注的段头又被补了一遍")

    # ---------- ⑤ 盘前标注在前、完整度在后 ----------
    _pre = _TEXT.replace("**今日涨幅 TOP3**", "**今日涨幅 TOP3**（盘前参考价）")
    _t5 = A._ensure_rank_cov(_pre, _DEG)
    _i_tag = _t5.index("（盘前参考价）")
    _i_cov = _t5.index("（板块名单降级自新浪行业")
    check(_i_tag < _i_cov, "完整度标注插到了盘前标注之前（顺序错）")
    check("（盘前参考价）（板块名单降级自新浪行业" in _t5,
          "盘前标注与完整度标注没有相邻")

    # ---------- ⑥ 缩进保留；事件推送逐字不变 ----------
    _ind = _TEXT.replace("**今日涨幅 TOP3**", "  **今日涨幅 TOP3**")
    _t6 = A._ensure_rank_cov(_ind, _DEG)
    check("\n  **今日涨幅 TOP3**（板块名单降级自新浪行业" in _t6,
          "行首缩进被吃掉了")
    _evt = "**触发** 恒生科技跌破 4300。\n\n**建议**\n> 风险 测试。"
    check(A._ensure_rank_cov(_evt, _DEG) == _evt,
          "没有榜单段时文本被改动了")
    check(A._ensure_rank_cov(_TEXT, None) == _TEXT,
          "hot=None 时文本被改动了")
finally:
    pass

print(f"ALL PASS (涨跌榜段头完整度标注 {_ok} 个断言)")
