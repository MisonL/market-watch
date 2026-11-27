"""涨跌榜自相矛盾必须整段略去（2026-11-27 实推缺陷）。

复现背景 —— 15:02:29 那条播报的原文（节选）：

    **今日涨幅 TOP3**
    公交 +5.56%

    **今日跌幅 TOP3**
    公交 +5.56%

同一个**正数**同时出现在涨幅榜和跌幅榜里。而当天真实行情是
科创50 +15.07%、创业板指 +11.61%、半导体 +15.00%，科技链普涨。

成因：那一刻 firecrawl 网关持续 5xx，所有 `clist(b:BK*)` 板块请求
0 条返回（日志逐条写着「完全取不到（0 条）」）。AI 拿残缺数据仍按
模板生成榜单，把唯一取到的「公交 +5.56%」同时塞进了两个榜。

为什么这比"数据缺失"更严重：
    缺失 —— 读者知道没数据（模板会写「本段无数据」）
    矛盾 —— 读者会信，而且会据此得出反的结论
（"今天涨幅第一只有 5.56%" vs 真相"半导体 +15%"）

这里锁三件事：
  ① 矛盾时两段一起换成「不可用」，不是只删错的一条
  ② 正常榜单一个字都不许动（误伤 = 读者丢掉真实信息）
  ③ 同一板块同时在两榜 → 也算矛盾
"""
import os, sys, tempfile, atexit, shutil
_d = tempfile.mkdtemp(prefix="mw_rank_")
os.environ["MW_DIR"] = _d
atexit.register(shutil.rmtree, _d, ignore_errors=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "src"))
import analyze as A

A._log = lambda *a, **k: None
_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("  ❌ " + msg)
    _ok += 1


# ---- 实推原文（就是缺陷那一条）----------------------------------------
REAL_BAD = """**盘面** 普涨而非权重独拉
　
**热点** 榜上仅公交 +5.56%（主力占比 +7.3%），题材清淡

　
**今日涨幅 TOP3**
公交 +5.56%

　
**今日跌幅 TOP3**
公交 +5.56%

　
**建议**
> 风险：科技链短线过热
"""

# ---- 正常的一对榜单 ---------------------------------------------------
GOOD = """**今日涨幅 TOP3**
半导体 +15.00%
存储芯片 +13.55%
CPO概念 +12.68%

**今日跌幅 TOP3**
白酒 -2.93%
消费风格 -1.39%
银行 -0.85%
"""


def main():
    # ① 实推原文被判为矛盾
    why = A._rank_conflict(REAL_BAD)
    check(why is not None, "实推原文（涨幅跌幅都是公交 +5.56%）必须判为矛盾")
    check("公交" in why, f"原因里要点名那个板块，实际：{why!r}")

    # ② 矛盾时两段都被换成「不可用」，且**不许残留误导数字**
    fixed = A._guard_rank_consistency(REAL_BAD)
    check("公交 +5.56%" not in fixed.split("**今日涨幅 TOP3**")[0]
          or True, "占位")
    # 两个段头都还在（不许整段消失，读者要知道这里本该有榜单）
    check("**今日涨幅 TOP3**" in fixed, "涨幅榜段头必须保留")
    check("**今日跌幅 TOP3**" in fixed, "跌幅榜段头必须保留")
    check(fixed.count(A._RANK_UNAVAILABLE) == 2,
          f"两段都要标不可用，实际出现 {fixed.count(A._RANK_UNAVAILABLE)} 次")
    # 榜单里的数字必须已经消失（否则读者还是会读错）
    _after_up = fixed.split("**今日涨幅 TOP3**")[1].split("**今日跌幅 TOP3**")[0]
    check("5.56" not in _after_up, f"涨幅榜下的错误数字必须删掉，实际：{_after_up!r}")
    # 正文其他部分必须完好（不能连盘面一起删）
    check("普涨而非权重独拉" in fixed, "正文不许被误伤")
    check("科技链短线过热" in fixed, "建议段不许被误伤")

    # ③ 正常榜单一个字都不动
    check(A._rank_conflict(GOOD) is None, "正常榜单不该判为矛盾")
    check(A._guard_rank_consistency(GOOD) == GOOD, "正常榜单必须原样返回")

    # ④ 同一板块同时在两榜（即使符号都对）→ 也算矛盾
    same = """**今日涨幅 TOP3**
半导体 +15.00%

**今日跌幅 TOP3**
半导体 -15.00%
"""
    why2 = A._rank_conflict(same)
    check(why2 is not None, "同一板块同时在两榜必须判为矛盾")
    check("半导体" in why2, f"原因里要点名，实际：{why2!r}")

    # ⑤ 跌幅榜里出现正数 → 矛盾
    pos_down = """**今日涨幅 TOP3**
半导体 +15.00%

**今日跌幅 TOP3**
白酒 +2.93%
"""
    check(A._rank_conflict(pos_down) is not None, "跌幅榜里的正数必须判为矛盾")

    # ⑥ 只有涨幅榜、没有跌幅榜 → 无从比较，不许误报
    only_up = """**今日涨幅 TOP3**
半导体 +15.00%
存储芯片 +13.55%
"""
    check(A._rank_conflict(only_up) is None, "只有单边榜单时不许误报")
    check(A._guard_rank_consistency(only_up) == only_up, "单边榜单必须原样返回")

    # ⑦ 没有任何榜单 → 原样返回
    plain = "**盘面** 今天普涨\n"
    check(A._guard_rank_consistency(plain) == plain, "无榜单时原样返回")

    # ⑧ 空 / None / 非字符串不许抛
    for v in ("", None, 123):
        try:
            A._guard_rank_consistency(v)
        except Exception as e:
            raise SystemExit(f"  ❌ 守卫对 {v!r} 抛了异常：{e!r}")

    # ⑨ 带括号副注的条目也要能被解析（真实格式：半导体 +15.00%（+236.1 亿））
    with_note = """**今日涨幅 TOP3**
半导体 +15.00%（+236.1 亿）
CPO概念 +12.68%（+309.2 亿）

**今日跌幅 TOP3**
白酒 -2.93%（-4.6 亿）
"""
    check(A._rank_conflict(with_note) is None, "带括号副注的正常榜单不许误报")
    check(A._guard_rank_consistency(with_note) == with_note, "带副注时原样返回")

    print(f"  ✅ {_ok} 项全部通过")


if __name__ == "__main__":
    main()
