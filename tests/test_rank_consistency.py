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
        raise SystemExit("FAIL: " + msg)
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
    """判据只有一条：**同一板块同时出现在涨幅榜和跌幅榜**。

    为什么不再检查「涨幅榜必须有正数/跌幅榜必须有负数」：
    四次 Codex 评审证明那类检查与自然语言无法共存——副注里的负号、
    榜单后的风险引用、加粗的说明句、全角符号，每轮都能找到新的误伤形态，
    结果是把**正常**播报整段删掉。误伤比漏放严重：漏放只是没修好，
    误伤是主动删正确内容。

    这里锁两件事：
      ① 同名板块两榜同现（真实缺陷形态）必须被抓到
      ② 各种正常播报一个字都不许动
    """

    # ① 实推原文（15:02 那条）：两榜都是「公交 +5.56%」
    why = A._rank_conflict(REAL_BAD)
    check(why is not None, "实推原文（涨幅跌幅都是公交 +5.56%）必须判为矛盾")
    check("公交" in why, f"原因里要点名那个板块，实际：{why!r}")

    # ② 矛盾时两段都被换成「不可用」，且**不许残留误导数字**
    fixed = A._guard_rank_consistency(REAL_BAD)
    check("**今日涨幅 TOP3**" in fixed, "涨幅榜段头必须保留")
    check("**今日跌幅 TOP3**" in fixed, "跌幅榜段头必须保留")
    check(fixed.count(A._RANK_UNAVAILABLE) == 2,
          f"两段都要标不可用，实际出现 {fixed.count(A._RANK_UNAVAILABLE)} 次")
    _up_tail = fixed.split("**今日涨幅 TOP3**")[1].split("**今日跌幅 TOP3**")[0]
    _dn_tail = fixed.split("**今日跌幅 TOP3**")[1].split("**建议**")[0]
    check("5.56" not in _up_tail, f"涨幅榜下的错误数字必须删掉，实际：{_up_tail!r}")
    check("5.56" not in _dn_tail, f"跌幅榜下的错误数字必须删掉，实际：{_dn_tail!r}")
    # 榜外正文**逐字**保留（早先这里写过 `... or True`，恒真，什么也测不到）
    check("**盘面** 普涨而非权重独拉" in fixed, "盘面段必须逐字保留")
    check("**热点** 榜上仅公交 +5.56%（主力占比 +7.3%），题材清淡" in fixed,
          "热点段（含那个 5.56%）必须原样保留——它不在榜单里，不该被改")
    check("> 风险：科技链短线过热" in fixed, "建议段必须保留")

    # ③ 正常榜单一个字都不动
    check(A._rank_conflict(GOOD) is None, "正常榜单不该判为矛盾")
    check(A._guard_rank_consistency(GOOD) == GOOD, "正常榜单必须原样返回")

    # ④ 同一板块、符号都对（一涨一跌）→ 仍是结构性矛盾
    same = """**今日涨幅 TOP3**
半导体 +15.00%

**今日跌幅 TOP3**
半导体 -15.00%
"""
    check(A._rank_conflict(same) is not None, "同一板块同时在两榜必须判为矛盾")

    # ⑤ 只有单边榜单 / 无榜单 → 一律不动
    only_up = """**今日涨幅 TOP3**
半导体 +15.00%
存储芯片 +13.55%
"""
    check(A._rank_conflict(only_up) is None, "只有单边榜单时不许误报")
    check(A._guard_rank_consistency(only_up) == only_up, "单边榜单必须原样返回")
    plain = "**盘面** 今天普涨\n"
    check(A._guard_rank_consistency(plain) == plain, "无榜单时原样返回")

    # ⑥ 空 / None / 非字符串不许抛
    for v in ("", None, 123):
        try:
            A._guard_rank_consistency(v)
        except Exception as e:
            raise SystemExit(f"FAIL: 守卫对 {v!r} 抛了异常：{e!r}")

    # ---- 以下是四轮 Codex 评审指出的「误伤」形态，全部必须原样放行 ------
    # 每一条都是"看着像榜单条目、其实不是"，都曾让守卫删掉正确内容。

    # ⑦ 带括号副注（副注里有负号、有冒号）
    with_note = """**今日涨幅 TOP3**
半导体 +15.00%（+236.1 亿）
CPO概念 +12.68%（+309.2 亿）

**今日跌幅 TOP3**
白酒 -2.93%（净额：-4.6 亿）
"""
    check(A._rank_conflict(with_note) is None, "带负号/冒号副注的正常榜单不许误报")
    check(A._guard_rank_consistency(with_note) == with_note, "带副注时原样返回")

    # ⑧ 榜单后接风险引用（含百分比、含句号）
    with_quote = """**今日涨幅 TOP3**
半导体 +15.00%

**今日跌幅 TOP3**
白酒 -2.93%

> 风险 指数 +1.20% 后波动加大。
"""
    check(A._rank_conflict(with_quote) is None, "榜单后的风险引用不许当成条目")
    check(A._guard_rank_consistency(with_quote) == with_quote, "带引用块时原样返回")

    # ⑨ 引用块不带标点
    quote_nodot = """**今日涨幅 TOP3**
半导体 +15.00%

**今日跌幅 TOP3**
白酒 -2.93%

> 指数 +1.20%
"""
    check(A._rank_conflict(quote_nodot) is None, "无标点的引用块不许当成条目")

    # ⑩ 加粗的说明句（百分比后面还有文字）
    bold_sentence = """**今日涨幅 TOP3**
半导体 +15.00%

**今日跌幅 TOP3**
白酒 -2.93%

后续观察 指数 **+1.20%** 后波动加大
"""
    check(A._rank_conflict(bold_sentence) is None, "带加粗百分比的说明句不许当成条目")
    check(A._guard_rank_consistency(bold_sentence) == bold_sentence, "含说明句时原样返回")

    # ⑪ 符号与数字之间有全角空格
    spaced_minus = """**今日涨幅 TOP3**
半导体 +15.00%

**今日跌幅 TOP3**
白酒 － 2.93 ％
"""
    check(A._rank_conflict(spaced_minus) is None, "「白酒 － 2.93 ％」是正常跌幅条目")

    # ⑫ `###收盘回顾`（无空格的 Markdown 标题）后面的指数值
    heading_tail = """**今日涨幅 TOP3**
半导体 +15.00%

**今日跌幅 TOP3**
白酒 -2.93%

###收盘回顾
指数 +1.20%
"""
    check(A._rank_conflict(heading_tail) is None,
          "无空格标题后的指数值不许被算进跌幅榜")
    check(A._guard_rank_consistency(heading_tail) == heading_tail, "含标题时原样返回")

    # ---- 结构性矛盾的各种变体都必须抓到 --------------------------------

    # ⑬ 条目带编号：`#1 半导体` 与 `半导体` 是同一个板块
    numbered_same = """**今日涨幅 TOP3**
#1 半导体 +15.00%

**今日跌幅 TOP3**
#2 半导体 -1.10%
"""
    check(A._rank_conflict(numbered_same) is not None,
          "编号不同但板块相同，也算两榜同现")

    # ⑭ 一侧带加粗、一侧没有
    bold_same = """**今日涨幅 TOP3**
**半导体** +15.00%

**今日跌幅 TOP3**
半导体 -1.10%
"""
    check(A._rank_conflict(bold_same) is not None, "一侧加粗不影响同名判定")

    # ⑮ 副注不同但板块相同
    note_same = """**今日涨幅 TOP3**
半导体 +15.00%（+236.1 亿）

**今日跌幅 TOP3**
半导体 -1.10%（净额：-4.6 亿）
"""
    check(A._rank_conflict(note_same) is not None, "副注不同不影响同名判定")

    # ⑯ 段头带「（盘前参考价）」后缀时也要能识别
    titled_same = """**今日涨幅 TOP3**（盘前参考价）
公交 +5.56%

**今日跌幅 TOP3**（盘前参考价）
公交 +5.56%
"""
    check(A._rank_conflict(titled_same) is not None,
          "段头带「（盘前参考价）」后缀时也必须判出矛盾")
    _f16 = A._guard_rank_consistency(titled_same)
    check("5.56" not in _f16.split("（盘前参考价）")[1].split("**今日跌幅")[0],
          f"盘前涨幅榜下的错误数字必须删掉，实际：{_f16!r}")

    # ⑰ 段头与首条之间有空行（全角空格）
    spaced_hdr = """**今日涨幅 TOP3**
　
公交 +5.56%

**今日跌幅 TOP3**
　
公交 +5.56%
"""
    check(A._rank_conflict(spaced_hdr) is not None, "段头后有空行时也必须判出矛盾")
    check(A._guard_rank_consistency(spaced_hdr).count(A._RANK_UNAVAILABLE) == 2,
          "有空行时两段仍要各自标不可用")

    # ⑱ 板块名含空格
    spaced_name = """**今日涨幅 TOP3**
AI 应用 +5.56%

**今日跌幅 TOP3**
AI 应用 -1.10%
"""
    why18 = A._rank_conflict(spaced_name)
    check(why18 is not None, "板块名含空格时也要能解析并判出矛盾")
    check("AI 应用" in why18, f"名字要完整取到（不能只剩 AI），实际：{why18!r}")

    # ---- 末尾说明段：锁「不误伤」这个**行为**，不锁边界的**实现** ----------
    # 说明：判据收窄成「同名板块两榜同现」之后，`>` 与 `#` 边界其实已经
    # 冗余——整行锚定的条目正则本来就匹配不到带尾随文字的句子，而
    # `> 半导体 +1.20%` 这种整行形态，名字里带着 `>` 前缀，不会与榜单同名。
    # 注入验证也证实：去掉 `>` 边界，本文件全部通过。
    # 保留这两条断言的意义在于**行为回归**：一旦将来有人放宽判据
    # （比如重新加回"符号方向"检查）或把名字归一改成剥掉 `>`/`#`，
    # 这两条会立刻变成有效守卫。代码里对应位置已注明"防御性"。

    # ⑲ 风险引用里提到涨幅榜上的同一个板块
    quote_same_name = """**今日涨幅 TOP3**
半导体 +15.00%

**今日跌幅 TOP3**
白酒 -2.93%

> 风险 半导体 +1.20% 后回落
"""
    check(A._rank_conflict(quote_same_name) is None,
          "风险引用里的同名板块不许被算进跌幅榜")
    check(A._guard_rank_consistency(quote_same_name) == quote_same_name,
          "含同名引用时正常播报必须原样返回")

    # ⑳ Markdown 标题后提到跌幅榜上的同一个板块
    heading_same_name = """**今日涨幅 TOP3**
半导体 +15.00%

**今日跌幅 TOP3**
白酒 -2.93%

###收盘回顾
白酒 +0.50%
"""
    check(A._rank_conflict(heading_same_name) is None,
          "标题后的同名板块不许被算进涨幅榜")
    check(A._guard_rank_consistency(heading_same_name) == heading_same_name,
          "含同名标题段时正常播报必须原样返回")

    # ㉑ 加粗条目在段首：`**半导体** +15.00%` 不能被当成下一个段头
    bold_first = """**今日涨幅 TOP3**
**半导体** +15.00%

**今日跌幅 TOP3**
半导体 -1.10%
"""
    check(A._rank_conflict(bold_first) is not None,
          "段首的加粗条目必须被解析（否则漏掉同名冲突）")

    print(f"PASS: {_ok} checks")


if __name__ == "__main__":
    main()
