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
    check("**今日涨幅 TOP3**" in fixed, "涨幅榜段头必须保留")
    check("**今日跌幅 TOP3**" in fixed, "跌幅榜段头必须保留")
    check(fixed.count(A._RANK_UNAVAILABLE) == 2,
          f"两段都要标不可用，实际出现 {fixed.count(A._RANK_UNAVAILABLE)} 次")
    # 每个榜底下**分别**断言：错误数字必须消失（原先只查了涨幅榜）
    _up_tail = fixed.split("**今日涨幅 TOP3**")[1].split("**今日跌幅 TOP3**")[0]
    _dn_tail = fixed.split("**今日跌幅 TOP3**")[1]
    check("5.56" not in _up_tail, f"涨幅榜下的错误数字必须删掉，实际：{_up_tail!r}")
    check("5.56" not in _dn_tail, f"跌幅榜下的错误数字必须删掉，实际：{_dn_tail!r}")
    # ⚠ 榜外正文必须**逐字**保留（原先这里写的是 `... or True`，恒真，测不到任何东西）
    check("**盘面** 普涨而非权重独拉" in fixed, "盘面段必须逐字保留")
    check("**热点** 榜上仅公交 +5.56%（主力占比 +7.3%），题材清淡" in fixed,
          "热点段（含那个 5.56%）必须原样保留——它不在榜单里，不该被改")
    check("> 风险：科技链短线过热" in fixed, "建议段必须保留")
    # 段间空行也不许被吞（原先"删到下一个 ** 为止"会吃掉它）
    check("\n\n" in fixed or "　" in fixed, "段间空行/全角空白不许被吞")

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

    # ---- 以下是 Codex 审查（2026-11-27）指出的漏判场景，逐条锁死 ----------

    # ⑩ 段头带后缀（盘前兜底模板是 `**今日涨幅 TOP3**（盘前参考价）`）
    #    整行相等会漏掉整个盘前场景。
    titled = """**今日涨幅 TOP3**（盘前参考价）
公交 +5.56%

**今日跌幅 TOP3**（盘前参考价）
公交 +5.56%
"""
    why10 = A._rank_conflict(titled)
    check(why10 is not None, "段头带「（盘前参考价）」后缀时也必须判出矛盾")
    fixed10 = A._guard_rank_consistency(titled)
    check("5.56" not in fixed10.split("（盘前参考价）")[1].split("**今日跌幅")[0],
          f"盘前涨幅榜下的错误数字必须删掉，实际：{fixed10!r}")

    # ⑪ 标题与首条之间有空行 —— 早先一遇空行就收尾，加个空行就能绕过守卫
    spaced = """**今日涨幅 TOP3**
　
公交 +5.56%

**今日跌幅 TOP3**
　
公交 +5.56%
"""
    check(A._rank_conflict(spaced) is not None,
          "段头后有空行（全角空格）时也必须判出矛盾")
    check(A._guard_rank_consistency(spaced).count(A._RANK_UNAVAILABLE) == 2,
          "有空行时两段仍要各自标不可用")

    # ⑫ 板块名含空格（`AI 应用`、`消费风格`）—— 早先在第一个空格处截断导致整行漏判
    spaced_name = """**今日涨幅 TOP3**
半导体 +15.00%

**今日跌幅 TOP3**
AI 应用 +5.56%
"""
    why12 = A._rank_conflict(spaced_name)
    check(why12 is not None, "板块名含空格时也要能解析并判出矛盾")
    check("AI 应用" in why12, f"名字要完整取到（不能只剩 AI），实际：{why12!r}")

    # ⑬ 全角符号（＋ － ％ ，
    fullwidth = """**今日涨幅 TOP3**
半导体 ＋15.00％

**今日跌幅 TOP3**
白酒 ＋2.93％
"""
    check(A._rank_conflict(fullwidth) is not None, "全角符号也要能解析")

    # ⑭ 千分位逗号 —— **含逗号的条目必须是唯一的错向来源**，
    #    否则它压根没被解析也照样触发矛盾，这条测不到任何东西
    #    （Codex 2026-11-27：原夹具里 `白酒 +2.93%` 自己就能触发）。
    thousand = """**今日涨幅 TOP3**
半导体 +15.00%

**今日跌幅 TOP3**
白酒 +1,234.50%
"""
    check(A._rank_conflict(thousand) is not None, "千分位逗号也要能解析")
    _secs = A._rank_sections(thousand.split("\n"))
    _nums = [pct for s in _secs for (_, _, pct) in s["items"]]
    check(1234.5 in _nums, f"含逗号的数值要解析成 1234.5，实际解析出 {_nums}")

    # ---- Codex 第二轮（2026-11-27）指出的三处误伤，逐条锁死 --------------

    # ⑮ 榜单后接的**引用块**不许被当成条目。
    #    否则 `> 风险 指数 +1.20% 后波动加大。` 会被认成「涨幅 +1.20%」,
    #    把两份正常榜单判成矛盾，还连带删掉风险提示。
    with_quote = """**今日涨幅 TOP3**
半导体 +15.00%
存储芯片 +13.55%

**今日跌幅 TOP3**
白酒 -2.93%
银行 -1.10%

> 风险 指数 +1.20% 后波动加大。
"""
    check(A._rank_conflict(with_quote) is None,
          "榜单后的引用块（含百分比）不许被当成条目")
    check(A._guard_rank_consistency(with_quote) == with_quote,
          "带引用块的正常播报必须逐字原样返回")

    # ⑮b 引用块**不带句读**时也必须挡住。
    #     上面那条其实是被「含句读的行业不是条目」挡下的（双层防护），
    #     所以它验证不到 `>` 边界本身。这条去掉标点，只留 `>` 这一道。
    quote_nodot = """**今日涨幅 TOP3**
半导体 +15.00%

**今日跌幅 TOP3**
白酒 -2.93%

> 指数 +1.20%
"""
    check(A._rank_conflict(quote_nodot) is None,
          "无标点的引用块（> 指数 +1.20%）也不许被当成条目")
    check(A._guard_rank_consistency(quote_nodot) == quote_nodot,
          "无标点引用块时也必须原样返回")

    # ⑯ 符号与数字之间有空格的负数：`白酒 － 2.93 ％`
    #    早先会被读成「名字=白酒 -、数值=+2.93」，跌的变成涨的。
    spaced_minus = """**今日涨幅 TOP3**
半导体 +15.00%

**今日跌幅 TOP3**
白酒 － 2.93 ％
"""
    check(A._rank_conflict(spaced_minus) is None,
          "「白酒 － 2.93 ％」是正常的跌幅条目，不许判成矛盾")
    _s2 = A._rank_sections(spaced_minus.split("\n"))
    _down = [(n, p) for s in _s2 if s["text"] == A._RANK_HDR_DOWN for (_, n, p) in s["items"]]
    check(_down == [("白酒", -2.93)], f"应解析出「白酒 -2.93」，实际 {_down}")

    # ⑰ Markdown 加粗的条目：`银行 **+1.10%**` 必须既参与判定也被删除，
    #    否则「榜单已略去」下面还留着一行上涨数字。
    bold = """**今日涨幅 TOP3**
半导体 +15.00%

**今日跌幅 TOP3**
白酒 +2.93%
银行 **+1.10%**
"""
    check(A._rank_conflict(bold) is not None, "加粗条目也要参与矛盾判定")
    _fb = A._guard_rank_consistency(bold)
    _dn_tail = _fb.split("**今日跌幅 TOP3**")[1]
    check("1.10" not in _dn_tail, f"加粗条目也必须被删掉，实际：{_dn_tail!r}")
    check("2.93" not in _dn_tail, f"普通条目也要删掉，实际：{_dn_tail!r}")
    check(_fb.count(A._RANK_UNAVAILABLE) == 2, "两榜都要标不可用")

    # ---- Codex 第三轮（2026-11-27）指出的四处，逐条锁死 ------------------

    # ⑱ 带**括号副注且副注里有冒号**的条目：`白酒 +2.93%（净额：-4.6 亿）`
    #    早先「含句读就跳过」会把它整行丢掉 → 既查不出错向，
    #    也不会被删除，留在「榜单已略去」下面继续误导。
    note_colon = """**今日涨幅 TOP3**
半导体 +15.00%

**今日跌幅 TOP3**
白酒 +2.93%（净额：-4.6 亿）
"""
    why18 = A._rank_conflict(note_colon)
    check(why18 is not None, "副注含冒号的条目也要参与判定")
    check("白酒" in why18, f"要点名白酒，实际：{why18!r}")
    _f18 = A._guard_rank_consistency(note_colon).split("**今日跌幅 TOP3**")[1]
    check("2.93" not in _f18, f"副注含冒号的条目也必须被删掉，实际：{_f18!r}")

    # ⑲ 带加粗百分比的**说明句**不算条目：
    #    `后续观察 指数 **+1.20%** 后波动加大`（百分比后面还有文字）
    bold_sentence = """**今日涨幅 TOP3**
半导体 +15.00%

**今日跌幅 TOP3**
白酒 -2.93%
银行 -1.10%

后续观察 指数 **+1.20%** 后波动加大
"""
    check(A._rank_conflict(bold_sentence) is None,
          "带加粗百分比但后面还有文字的说明句，不许被当成条目")
    check(A._guard_rank_consistency(bold_sentence) == bold_sentence,
          "含说明句的正常播报必须逐字原样返回")

    # ⑳ `#1 ...` 是编号条目，不是 Markdown 标题，不许截断扫描
    numbered = """**今日涨幅 TOP3**
#1 半导体 +15.00%
#2 存储芯片 +13.55%

**今日跌幅 TOP3**
#1 白酒 +2.93%
#2 银行 -1.10%
"""
    check(A._rank_conflict(numbered) is not None,
          "`#1 白酒 +2.93%` 是编号条目，必须被解析并判出错向")
    _f20 = A._guard_rank_consistency(numbered).split("**今日跌幅 TOP3**")[1]
    check("1.10" not in _f20, f"编号条目里的 `银行 -1.10%` 也要被删掉，实际：{_f20!r}")

    # ㉑ 符号后是**全角空格/制表符**时，float() 不许抛
    weird_ws = """**今日涨幅 TOP3**
半导体 +15.00%

**今日跌幅 TOP3**
白酒 －\u3000 2.93 ％
"""
    try:
        _s21 = A._rank_sections(weird_ws.split("\n"))
        _d21 = [(n, p) for s in _s21 if s["text"] == A._RANK_HDR_DOWN
                for (_, n, p) in s["items"]]
    except ValueError as e:
        raise SystemExit(f"  ❌ 全角空格导致 float() 抛错：{e!r}")
    check(_d21 == [("白酒", -2.93)], f"全角空格后也要解析成 -2.93，实际 {_d21}")

    print(f"  ✅ {_ok} 项全部通过")


if __name__ == "__main__":
    main()
