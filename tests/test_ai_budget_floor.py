#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 预算地板：**行为级**验证，不能只查源码里有没有那行。

## 为什么要行为级

地板那段代码是 `if _budget < AI_MIN_CALL and not _ROUND_AI_MS: _budget = ...`，
纯静态判据（grep 到这一行就算过）抓不住三类真实失效：

· 判据写了但 `_budget` 没被真正传给看门狗（「函数对、接线断」）
· 条件写反（`>=` 而不是 `<`）—— 静态看代码是"有的"
· 上一轮的 `_ROUND_AI_MS` 没清，守卫恒假 —— 地板从来不生效

所以桩掉 `run_with_idle_watchdog`，**真调 `ai_analyze`**，直接看它
传下去的 `total_limit` 是多少。

## 实测依据（250 轮）

    取数 <45s（188 轮）   AI 耗时 P80 = 222s
    取数 ≥100s（14 轮）   AI 实测 39/60/76/102s —— 全是被掐停
    2026-11-24 14:54     取数 133s -> AI 只剩 107s -> 掐停、零产出、退模板

## 本文件锁住什么

① 取数 133s 时，传给看门狗的上限是**地板（AI_MIN_CALL）**，不是 107s
② 取数超自己预算（133 > 120）的部分不计入扣减
③ 本轮**已调过** AI 时不给地板（否则重写各拿一份，一轮 360s）
④ 本轮没取数（data_ms=0）时走正常算式，地板不干扰
"""
import datetime
import os
import sys
import tempfile
import time

os.environ.setdefault("MW_DIR", tempfile.mkdtemp(prefix="mw_t_floorbeh_"))

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "src"))

import analyze as A
import marketlib as M

_ok = 0


def check(cond, msg):
    global _ok
    if cond:
        _ok += 1
    else:
        print(f"  ❌ {msg}")
        sys.exit(1)


_SAVED = (A._ROUND_AI_MS, A._ROUND_DATA_MS, M.run_with_idle_watchdog,
          A.ai_analyze.__dict__.get("_x"), A.CLI_BACKOFF_FILE
          if hasattr(A, "CLI_BACKOFF_FILE") else None)
_AIMS = A._ROUND_AI_MS
_args_seen = []
_fail_calls = []          # ai_fail_set 的调用记录（断言"跳过不写熔断"）


def _run_round(data_ms, ai_ms_list, slot="14:30"):
    """跑一次 ai_analyze，返回**每次**调用传给看门狗的 total_limit 列表。

    ⚠️⚠️ 必须返回**列表**，不能只返回最后一个。
    `[实测]` 第一版只记最后一次，断言取数 133s 时应得 180s —— 实得 119.99s，
    看上去像"地板没生效"。真相是：桩返回空正文 → 触发**结构重写** →
    第二次调用时 `_ROUND_AI_MS` 已非空，守卫正确地把地板关掉了。
    **地板本来就是只给第一次的**，是断言取错了那次调用。
    """
    _AIMS.clear()
    if hasattr(A, "_ROUND_AI_FIN"):
        A._ROUND_AI_FIN.clear()
    for _v in ai_ms_list:
        _AIMS.append(_v)
    A._ROUND_DATA_MS = data_ms
    _caps = []
    _args_seen.clear()

    def _fake_wd(args, **kw):
        _caps.append(kw.get("total_limit"))
        _args_seen.append(list(args))
        return (0, "", "", False)        # rc=0 但无正文 -> 走兜底/重写

    # ⚠️⚠️ 三个桩必须**在这个函数里**装拆，不能靠外层。
    # 第一版只在外层 try 里桩 `claude_bin` / `ai_fail_*`，`finally` 一恢复，
    # 第 ⑥ 段（不限制模式）就回到「CI 无 CLI → 提前 return」→
    # `_caps` 为空 → 报「地板把这条路径弄崩了」。
    # 而那根本不是地板的问题，是**夹具没跟着用例走**。
    # CI py3.13 精确报出了这条：
    #     ❌ 不限制模式（AI_ROUND_BUDGET=None）下看门狗没被调用
    _sv = (M.run_with_idle_watchdog, M.ai_fail_get, M.ai_fail_set,
           M.claude_bin)
    M.run_with_idle_watchdog = _fake_wd
    M.ai_fail_get = lambda: 0
    M.ai_fail_set = lambda *_a, **_k: _fail_calls.append(_a)
    M.claude_bin = lambda: (sys.executable, "")
    try:
        A.ai_analyze("【指数】x", [], "", slot=slot)
    finally:
        (M.run_with_idle_watchdog, M.ai_fail_get, M.ai_fail_set,
         M.claude_bin) = _sv
    return _caps


# `_run_round` 自带全部桩（见其内部注释），这里只留一个还原锚。
_orig_wd = M.run_with_idle_watchdog
_orig_fail_get, _orig_fail_set = M.ai_fail_get, M.ai_fail_set
# ⚠️⚠️ 必须**同时**桩掉 AI 熔断。
# 桩返回空正文 = 「通道不可用」→ `ai_fail_set` 武装 10 分钟熔断 →
# 第二轮 `ai_analyze` 在入口就被挡回，看门狗一次都不调用（`_caps` 为空）。
# `[实测]` 第一版没桩，只有第一组断言能跑，后面四组全部 `None` +
# TypeError（`abs(None - 180)`）。这是**夹具串味**：一个用例的副作用
# 污染了同文件后续用例，而报错形态是 TypeError 不是断言失败 ——
# 看起来像代码坏了。
M.ai_fail_get = lambda: 0
M.ai_fail_set = lambda *_a, **_k: None
# ⚠️⚠️ 还必须桩掉 `claude_bin()`。
# 它失败时**在到达 `_invoke` 之前**就 `return ""`，看门狗一次都不会被调用。
# CI 上没有 claude CLI → 本文件在 CI 上必红：
#     ❌ 看门狗一次都没被调用 —— 接线断了
# 那是**假红**：接线是好的，只是探针没跑起来。本仓库反复踩的就是这个
# （`[实测]` 2026-10-02 自检里「缺失标注未进入 prompt」同因）——
# **「探针没跑」与「功能坏了」必须分开报**，否则归因直接跑偏。
# 这里返回一个**必然存在的**可执行文件即可（`run_with_idle_watchdog` 已桩，
# 不会真执行它）。
_orig_cb = M.claude_bin
M.claude_bin = lambda: (sys.executable, "")
_orig_exec = getattr(A, "CLI_BACKOFF_FILE", None)
try:
    # ⚠️ 桩掉墙钟（2026-12-07 W1 P2 配套）：普通槽位纳入失效收缩后，
    # 默认 slot="14:30"（失效 15:00）在每天 14:55:40–15:00 的收缩带里
    # 上限会被压到地板以下 -> ① 等断言出现约 4 分 20 秒的每日假红窗口。
    # 固定 10:00:00：所有普通槽位余量充足、收缩不生效；收盘槽位用例
    # 各自另有桩（保存/恢复的就是这里这个 lambda）。
    _sv_t0 = A.time.localtime
    A.time.localtime = lambda *a: time.struct_time(
        (2026, 12, 4, 10, 0, 0, 4, 338, 0))
    # ---------- ① 取数越界 -> 拿地板 ----------
    _caps = _run_round(133000, [])
    # ⚠️ 空 `_caps` 有**两种**原因，必须分开报：
    #   · `claude_bin()` 返回 None（CI 没 CLI）-> 探针根本没跑到 _invoke
    #   · 真的没把 _budget 传给看门狗 -> 接线断了
    # 混报会让归因跑偏（本仓库反复的形态）。`claude_bin` 已桩成必然成功，
    # 所以走到这里为空就真是接线问题 —— 但仍要把这句话写出来，
    # 免得下次有人删掉桩。
    check(bool(_caps),
          "看门狗一次都没被调用。两种可能：① `claude_bin()` 返回了 None"
          "（CI 无 CLI，探针没跑 —— 本文件已桩，不该发生）；"
          "② 真的没接上（接线断了）")
    _t = _caps[0]
    check(_t is not None,
          "首次调用时 total_limit 是 None —— 地板算出来了却没传给看门狗"
          "（「函数对、接线断」）")
    check(abs(_t - A.AI_MIN_CALL) < 0.5,
          f"取数 133s 时**首次**调用上限是 {_t}s —— 应为地板 "
          f"{A.AI_MIN_CALL}s。107s（=240-133）就是 11-24 那轮被掐停的值")

    # ---------- ①b effort 参数必须真的进了 argv（不是只存在于源码） ----------
    # ⚠️ 2026-12-04 评审：observability 的 AST 检查只证明"调用了一次
    # ai_effort_args"，若漏写 `*`（拼成嵌套 list），Popen 会直接 TypeError、
    # 所有 AI 调用失败，而 AST 仍绿。这里用行为断言钉住扁平展开。
    if M.AI_EFFORT:
        check("--effort" in _args_seen[0],
              f"传给看门狗的 argv 里没有扁平的 --effort（漏写 * 展开？）："
              f"{_args_seen[0]!r}")
        _ei = _args_seen[0].index("--effort")
        check(_args_seen[0][_ei + 1] == M.AI_EFFORT,
              f"argv 里 --effort 的值是 {_args_seen[0][_ei + 1]!r} —— "
              f"应为 {M.AI_EFFORT!r}")
    else:
        check("--effort" not in _args_seen[0],
              "AI_EFFORT 为空（default/none）时不得传 --effort")

    # ---------- ② 超预算部分不计入扣减 ----------
    # 取数 133s 但按 120s 计 -> 240-120=120s，仍低于地板 -> 按地板给。
    # 若超预算部分照样全额扣，会算出 107s（低于地板，也落到地板值）——
    # 两者在地板生效时**看不出来**。所以这条单独用「取数刚好到预算」验：
    # 取数 120s -> 240-120=120s -> 按地板给。
    _caps2 = _run_round(120000, [])
    _t2 = _caps2[0] if _caps2 else None
    check(abs(_t2 - A.AI_MIN_CALL) < 0.5,
          f"取数正好 120s 时 AI 上限 {_t2}s，应为地板 {A.AI_MIN_CALL}s")

    # ---------- ③ 已调过 AI 时不给地板 ----------
    # 场景：首调跑了 60s，重写时取数 100s -> 240-(60+100)=80s。
    # 必须拿到 80s（不再补到地板），否则一轮连吃三份地板（660s+）。
    _caps3 = _run_round(100000, [60000])
    _t3 = _caps3[0] if _caps3 else None
    check(_t3 is not None and abs(_t3 - 80.0) < 0.5,
          f"本轮已调过 AI（60s）时，重写的上限是 {_t3}s —— "
          f"应为 240-(60+100)=80s，**不能**再给地板"
          f"（否则一轮连吃三份地板，必然吞掉后续调度）")

    # ---------- ③b 同轮后续调用剩余 <5s：直接跳过（2026-12-07 实测） ----------
    # 10:00 那轮首调 224s 成功后，结构重写只剩 ~0.4s 预算，仍然拉起了一次
    # CLI、立刻被掐：必然零产出，日志里还留下误导性的「AI 终止」。守卫阈值
    # 是严格 <5s；1s / 4.9s / 5.0s / 6s 四个探针把边界钉死，且 40s 级收盘
    # 尾部重写的既定语义（④i）不受影响。
    A._ROUND_AI_STALL.clear()
    _fail_calls.clear()
    _caps3b = _run_round(0, [239000])          # 剩 1s -> 必须跳过
    check(not _caps3b,
          f"同轮重写只剩 1s 预算时仍启动了 CLI 调用：{_caps3b!r} —— "
          f"连启动开销都不够，必然零产出，必须跳过")
    # 返回标记是 load-bearing 的（2026-12-07 评审 P2）：`_invoke` 靠
    # "[budget-exhausted " 前缀把它归因为 budget 且**不写熔断**。标记若被
    # 改掉，上面那条仍绿，而生产会落到通用空输出分支 -> 熔断 10 分钟 +
    # 归因 exit（2026-10-27 同型缺陷）。用归因与熔断调用两路钉死。
    check(A._ROUND_AI_STALL == ["budget"],
          f"跳过调用的归因是 {A._ROUND_AI_STALL!r} —— 带 AI 已用时间的"
          f"重写被挤掉必须记成 ['budget']（budget-skip 的语义是「压根没"
          f"发起」，混用会误导归因展示；空列表 = 标记没被消费方识别）")
    check(not _fail_calls,
          f"跳过调用写了 AI 熔断（ai_fail_set 被调 {len(_fail_calls)} 次）—— "
          f"预算主动跳过不是通道故障，写熔断会让后续 10 分钟全退模板")
    _caps3b2 = _run_round(0, [235100])         # 剩 4.9s -> 仍必须跳过
    check(not _caps3b2,
          f"同轮重写剩 4.9s 预算时仍启动了 CLI 调用：{_caps3b2!r} —— "
          f"阈值是 5s，4.9s 属于跳过侧（与 ③d 的 5.0s 构成边界对）")
    check(not _fail_calls,
          f"4.9s 探针也写了熔断（ai_fail_set 被调 {len(_fail_calls)} 次）—— "
          f"跳过路径任何时候都不许写熔断")
    A._ROUND_AI_STALL.clear()

    # ---------- ③e budget-skip 臂的归因钉值（2026-12-07 S2 P3） ----------
    # `_stall_record(..., "budget" if _ROUND_AI_MS else "budget-skip")` 的
    # 空列表臂在地板生效时不可达（首调必被地板抬到 >=AI_MIN_CALL）；把
    # 地板与整轮预算同时压小，构造出「首调就耗尽」，专测归因 token。
    _sv_fl, _sv_bg = A.AI_MIN_CALL, A.AI_ROUND_BUDGET
    try:
        A.AI_MIN_CALL = 0.0
        A.AI_ROUND_BUDGET = 100
        A._ROUND_AI_STALL.clear()
        _caps3e = _run_round(120000, [])
        check(not _caps3e and A._ROUND_AI_STALL == ["budget-skip"],
              f"首调即耗尽时应记 ['budget-skip'] 且不发起调用，实得 "
              f"caps={_caps3e!r} stall={A._ROUND_AI_STALL!r}")
    finally:
        A.AI_MIN_CALL, A.AI_ROUND_BUDGET = _sv_fl, _sv_bg
    A._ROUND_AI_STALL.clear()
    _caps3c = _run_round(0, [234000])          # 剩 6s -> 允许
    _t3c = _caps3c[0] if _caps3c else None
    check(_t3c is not None and abs(_t3c - 6.0) < 0.5,
          f"同轮重写剩 6s 预算时没放行（cap={_t3c}）—— 守卫是 <5s，"
          f"6s 应照常尝试")
    _caps3d = _run_round(0, [235000])          # 剩 5.0s -> 边界，允许
    _t3d = _caps3d[0] if _caps3d else None
    check(_t3d is not None and abs(_t3d - 5.0) < 0.5,
          f"同轮重写剩 5.0s 预算时被跳过（cap={_t3d}）—— 阈值是严格 "
          f"<5s，5.0s 属于允许侧（与 ③b 的 1s 构成判别间隙）")

    # ---------- ④ 无取数时正常算式 ----------
    _caps4 = _run_round(0, [])
    _t4 = _caps4[0] if _caps4 else None
    check(_t4 is not None and abs(_t4 - float(A.AI_ROUND_BUDGET)) < 0.5,
          f"没取数时 AI 上限是 {_t4}s —— 应为整轮预算 "
          f"{A.AI_ROUND_BUDGET}s，地板不该干扰正常轮")

    # ---------- ④b 收盘槽位用更高的最终地板 ----------
    # 与 ai_final_floor 取齐而不是断言常量：该函数按「距失效时刻的
    # 剩余时间」收缩，测试若恰好跑在收缩带内（summary 15:08:40 后、
    # 15:00 15:30:40 后），取值每秒步进 1.0s。
    # ⚠️ 不能"两边各取实时钟 + 容差 0.5"：同源≠同刻，跨秒秒界即
    # 假红（2026-12-05 复评）。用调用**前后**两次采样夹住实际值，
    # 允许 ±1s 采样抖动；错接线的最小偏差是 240-220=20s，判别力不丢。
    _fin4b_before = A.ai_final_floor("summary")
    _caps4b = _run_round(133000, [], slot="summary")
    _fin4b_after = A.ai_final_floor("summary")
    _t4b = _caps4b[0] if _caps4b else None
    check(_t4b is not None
          and min(_fin4b_before, _fin4b_after) - 1.0 <= _t4b
          <= max(_fin4b_before, _fin4b_after) + 1.0,
          f"summary 取数越界时 AI 上限是 {_t4b}s —— 应在调用前后两次 "
          f"ai_final_floor 采样 {_fin4b_before}/{_fin4b_after}s 的邻域"
          f"（14:52 的 227s 掐停实测）；收缩规则本身由 ④e 钉死")

    # ---------- ④c 15:00 同样吃最终地板（12-04 实测正是它被 204s 掐停） ----------
    # 与 ④b 同理用前后两次采样夹住，避免宽限收缩带跨秒假红。
    _fin4c_before = A.ai_final_floor("15:00")
    _caps4c = _run_round(133000, [], slot="15:00")
    _fin4c_after = A.ai_final_floor("15:00")
    _t4c = _caps4c[0] if _caps4c else None
    check(_t4c is not None
          and min(_fin4c_before, _fin4c_after) - 1.0 <= _t4c
          <= max(_fin4c_before, _fin4c_after) + 1.0,
          f"15:00 取数越界时 AI 上限是 {_t4c}s —— 应在调用前后两次 "
          f"ai_final_floor 采样 {_fin4c_before}/{_fin4c_after}s 的邻域")

    # ---------- ④d 最终地板同样只给**第一次**调用 ----------
    # 删掉 `not _ROUND_AI_MS` 时本用例会红：已调过 60s AI 后 summary 轮
    # 会再拿一份 240s，一轮最坏 120+240+240≈600s，越过 15:13 失效时刻。
    # ⚠️ 必须桩时钟（2026-12-07 评审 P2）：`_run_round` 真调 ai_analyze，
    # 应用层的 `elif _budget > _fin` 会按**真实墙钟**取 ai_final_floor(
    # "summary")。每天 15:11:21–15:12:39 落在收缩带（剩余 100s→20s），
    # _fin 低于 80 时会把 80s 压低 → 断言必红，CI（UTC）与本地（CST）
    # 各自有一个约 80 秒的每日假红窗口（④f–④i 都已桩，唯独本段漏了）。
    # 14:52 固定值：距 15:13 余量充足，_fin=240 不干扰 80s 断言。
    _sv_4d = A.time.localtime
    try:
        A.time.localtime = lambda *a: time.struct_time(
            (2026, 12, 4, 14, 52, 0, 4, 338, 0))
        _caps4d = _run_round(100000, [60000], slot="summary")
    finally:
        A.time.localtime = _sv_4d
    _t4d = _caps4d[0] if _caps4d else None
    check(_t4d is not None and abs(_t4d - 80.0) < 0.5,
          f"summary 轮已调过 AI（60s）时上限是 {_t4d}s —— 应为 "
          f"240-(60+100)=80s，**不能**再给最终地板")

    # ---------- ④e 最终地板取值：正常窗口满额，15:00 宽限尾部收缩 ----------
    check(A.AI_MIN_CALL_FINAL > A.AI_MIN_CALL,
          f"最终地板 {A.AI_MIN_CALL_FINAL}s 不大于普通地板 "
          f"{A.AI_MIN_CALL}s —— 相等时 15:00 分支退化成 no-op")

    # 2026-12-07 按实际使用把普通地板从 180 上调到 220（依据见
    # analyze.py `AI_MIN_CALL` 的注释：当日 4 轮退模板里 3 轮首调在
    # 180/193s 被掐，同日 224s/226s 预算的调用成功产出）。这条钉死取值：
    # 以后再调必须连同本文件的 160.0 字面量与 selfcheck.py 的
    # ai_final_floor 已知答案锚一起复核 —— 它们曾与 180 巧合耦合。
    check(abs(A.AI_MIN_CALL - 220.0) < 0.5,
          f"普通地板是 {A.AI_MIN_CALL}s —— 2026-12-07 已按实际使用定为 "
          f"220s；改它须同步复核本文件 160.0 字面量与 selfcheck 的 "
          f"ai_final_floor 已知答案锚")

    def _at(h, m, s=0):
        return time.struct_time((2026, 12, 4, h, m, s, 4, 338, 0))

    check(abs(A.ai_final_floor("summary", _at(14, 52))
              - A.AI_MIN_CALL_FINAL) < 0.5,
          "summary 正常窗口必须给满最终地板（14:52 起跑距 15:13 余量充足）")
    # ⚠️ 断言用字面量 160.0 而不是 `AI_MIN_CALL - AI_FINAL_MARGIN`
    # （2026-12-07）：15:10→15:13 的剩余恰好是 180s，旧写法与当时的
    # AI_MIN_CALL=180 巧合相等；地板调到 220 后该表达式会算成 200，
    # 而正确值始终是“剩余 180s - 余量 20s = 160”。
    check(abs(A.ai_final_floor("summary", _at(15, 10)) - 160.0) < 0.5,
          "数据阶段超支把 summary 推到 15:10 才起跑时只剩 180s：必须"
          "压到 160s（剩余 - 20s 余量）—— 给满会越过 15:13 被复检"
          "整条丢弃（发模板优于什么都不发）")
    check(abs(A.ai_final_floor("15:00", _at(15, 0, 30))
              - A.AI_MIN_CALL_FINAL) < 0.5,
          "15:00 正常窗口必须给满最终地板")
    check(abs(A.ai_final_floor("15:00", _at(15, 31)) - 220.0) < 0.5,
          "15:31 认领时距失效（15:35）只剩 240s，扣 20s 余量应为 220s")
    # 同理（15:32→15:35 剩余 180s - 20s 余量 = 160），字面量见上。
    check(abs(A.ai_final_floor("15:00", _at(15, 32)) - 160.0) < 0.5,
          "15:32 认领时只剩 180s：必须压到 160s（剩余 - 20s 余量）—— "
          "尾部带宽不足普通地板时，保住投递余量优先：AI 掐停还有模板，"
          "给满普通地板（220s）会越过 15:35 被失效复检整条丢弃（第七轮审查 P1）")
    check(abs(A.ai_final_floor("15:00", _at(15, 34)) - 40.0) < 0.5,
          "15:34 认领时只剩 60s，扣 20s 余量应为 40s —— 收缩可以低于"
          "普通地板（发模板优于什么都不发）")
    check(abs(A.ai_final_floor("15:00", _at(15, 40))
              - A.AI_MIN_CALL) < 0.5,
          "起跑已临/已过失效时仍给普通地板（低 effort 快完成仍可能"
          "送达；跑满则与模板同弃 —— 既有取舍，测试钉住）")
    # deadline 与 summary/15:00 同一失效家族（失效 15:00、认领窗止于
    # 14:45；2026-12-07 评审 P3）：正常窗口给满，数据超支到 14:56 起跑
    # 时只剩 240s，必须压到 220s，否则越过 15:00 被复检整条丢弃。
    check(abs(A.ai_final_floor("deadline", _at(14, 52))
              - A.AI_MIN_CALL_FINAL) < 0.5,
          "deadline 正常窗口必须给满最终地板（14:45 认领窗内余量充足）")
    check(abs(A.ai_final_floor("deadline", _at(14, 56)) - 220.0) < 0.5,
          "deadline 数据超支到 14:56 才起跑时只剩 240s，扣 20s 余量"
          "应为 220s（给满 240s 会越过 15:00 被整条丢弃）")

    # ---------- ④f 应用层双向：晚认领 + 快取数必须被**压**回收缩值 ----------
    # 2026-12-05 复评 P1：原实现只抬不压（`if _budget < _fin`），快取数轮
    # `_budget≈238 > _fin(220/160)` 时收缩恒不生效，15:00 宽限尾部的
    # 防护空转 —— AI 跑满照样越过 15:35 被推送前复检整条丢弃。
    _sv_lt = A.time.localtime
    try:
        A.time.localtime = lambda *a: _at(15, 31)
        _caps4f = _run_round(2000, [], slot="15:00")
    finally:
        A.time.localtime = _sv_lt
    _t4f = _caps4f[0] if _caps4f else None
    check(_t4f is not None and abs(_t4f - 220.0) < 0.5,
          f"15:31 认领 + 取数 2s 时 AI 上限是 {_t4f}s —— 必须被压到 "
          f"220s（只抬不压会保留 238s，越过 15:35 被整条丢弃）")
    # 反方向不受影响：快取数 + 15:00 早段仍是满额 240s
    try:
        A.time.localtime = lambda *a: _at(15, 0, 30)
        _caps4g = _run_round(2000, [], slot="15:00")
    finally:
        A.time.localtime = _sv_lt
    _t4g = _caps4g[0] if _caps4g else None
    check(_t4g is not None and abs(_t4g - 240.0) < 0.5,
          f"15:00:30 认领 + 取数 2s 时 AI 上限是 {_t4g}s —— 应为满额 240s")

    # 尾部（剩余 < 普通地板 + 余量）：应用层必须用 sub-普通地板的收缩值。
    # 这是第七轮审查 P1 的场景 —— 15:33 认领只剩 120s，扣 20s 余量
    # 给 100s；给满普通地板（220s）会越过 15:35 被整条丢弃，什么都发不出去。
    try:
        A.time.localtime = lambda *a: _at(15, 33)
        _caps4h = _run_round(2000, [], slot="15:00")
    finally:
        A.time.localtime = _sv_lt
    _t4h = _caps4h[0] if _caps4h else None
    check(_t4h is not None and abs(_t4h - 100.0) < 0.5,
          f"15:33 认领 + 取数 2s 时 AI 上限是 {_t4h}s —— 应为 100s"
          f"（尾部必须保住 20s 投递余量，给满普通地板（220s）会越过 15:35）")

    # ---------- ④i 尾部**重写**调用同样不能越过失效时刻 ----------
    # 首调 40s 被掐停后，禁用词/结构重写会二次进 ai_analyze；第二次
    # 若不受尾部上限约束（旧实现只在 not _ROUND_AI_MS 时接线），
    # 15:34 起还能跑 ~198s，越过 15:35 被复检整条丢弃（第七轮复评 P1）。
    try:
        A.time.localtime = lambda *a: _at(15, 34)
        _caps4i = _run_round(2000, [40000], slot="15:00")
    finally:
        A.time.localtime = _sv_lt
    _t4i = _caps4i[0] if _caps4i else None
    check(_t4i is not None and abs(_t4i - 40.0) < 0.5,
          f"15:34 尾部的第二次 AI 调用上限是 {_t4i}s —— 应被压到 40s"
          f"（整轮剩余 198s，但不允许越过 15:35 失效时刻）")

    # ---------- ④k 墙钟推进不许把重写上限抬回首调之上 ----------
    # 2026-12-07 评审 P1（Codex）：15:34:00 首调 cap=40s；首调跑满 40s 后
    # 重写已在 15:34:40，ai_final_floor 落入「剩余 ≤ 余量」回落到普通
    # 地板，旧实现 `elif _budget > _fin` 于是放行它，重写越过 15:35 被
    # 推送前复检整条丢弃。现在后续调用与首调上限取 min，第二次及以后
    # 必须仍 ≤ 40s。
    _seq4k = [_at(15, 34, 0)] + [_at(15, 34, 40)] * 50
    _sv_4k = A.time.localtime
    try:
        A.time.localtime = lambda *a: (_seq4k.pop(0) if _seq4k
                                       else _at(15, 34, 40))
        _caps4k = _run_round(2000, [], slot="15:00")
    finally:
        A.time.localtime = _sv_4k
    check(bool(_caps4k)
          and all(c is not None and c <= 40.5 for c in _caps4k),
          f"15:34 尾部重写被墙钟推进抬回首调之上：{_caps4k!r} —— 首调 "
          f"cap=40s，第二次及以后不得再超过 40s（旧实现会放行普通地板，"
          f"越过 15:35 被整条丢弃）")

    # ---------- ④l 普通槽位也按失效时刻收缩（2026-12-07 W1 P2 修复） ----------
    # 复现案例：10:00 槽宽限尾 10:30:30 认领 + 取数 61s -> AI 10:31:31
    # 起跑；旧行为给 220s 会跑到 10:35 之后被推送前复检整条丢弃，收缩后
    # 上限 = (10:35 - 10:31:31) - 20s 余量 = 189s，恰好赶在失效前收口。
    check(abs(A.ai_final_floor("10:00", _at(10, 31, 31)) - 189.0) < 0.5,
          f"普通槽位 10:31:31 的收缩值实得 "
          f"{A.ai_final_floor('10:00', _at(10, 31, 31))}s —— 应为 189s")
    _sv_4l = A.time.localtime
    try:
        A.time.localtime = lambda *a: _at(10, 31, 31)
        _caps4l = _run_round(61000, [], slot="10:00")
    finally:
        A.time.localtime = _sv_4l
    _t4l = _caps4l[0] if _caps4l else None
    check(_t4l is not None and abs(_t4l - 189.0) < 0.5,
          f"普通槽位尾段首调上限 {_t4l}s —— 应被收缩到 189s"
          f"（240-61=179 抬到地板 220，再压到 189）")
    # 只压不抬：窗口充足时地板/算式原值保留（不被抬到 240）
    _sv_4l2 = A.time.localtime
    try:
        A.time.localtime = lambda *a: _at(9, 25, 30)
        _caps4l2 = _run_round(5000, [], slot="09:25")
    finally:
        A.time.localtime = _sv_4l2
    _t4l2 = _caps4l2[0] if _caps4l2 else None
    check(_t4l2 is not None and abs(_t4l2 - 235.0) < 0.5,
          f"普通槽位余量充足时首调上限 {_t4l2}s —— 应为算式值 235s，"
          f"只压不抬不许抬到 240s")
    # 重写（后续调用）同样受收缩与首调上限双重约束：10:31:31 起跑拿
    # 189s，墙钟推进到 10:33:40 后重试只能拿 60s（距 10:35 失效剩 80s，
    # 再扣 20s 余量）。
    _seq4l = [_at(10, 31, 31)] + [_at(10, 33, 40)] * 50
    _sv_4l3 = A.time.localtime
    try:
        A.time.localtime = lambda *a: (_seq4l.pop(0) if _seq4l
                                       else _at(10, 33, 40))
        _caps4l3 = _run_round(2000, [40000], slot="10:00")
    finally:
        A.time.localtime = _sv_4l3
    check(len(_caps4l3) >= 2 and abs(_caps4l3[0] - 189.0) < 0.5
          and all(c is not None and abs(c - 60.0) < 0.5
                  for c in _caps4l3[1:]),
          f"普通槽位调用上限序列 {_caps4l3!r} —— 第一次应为 189s"
          f"（10:31:31 收缩），后续重试应钉在 60s（10:33:40 收缩值）"
          f"（2026-12-07 S1/S2 P3：上界 80.5 会把漏扣余量的实现放行）")
    # ④l4 跨失效边界：首调 189s 后墙钟越过 10:35 失效时刻，floor 回落
    # 普通地板，但首调上限钉子必须继续压制 —— 重写不许反弹回 220。
    _seq4l4 = [_at(10, 31, 31)] + [_at(10, 35, 30)] * 50
    _sv_4l4 = A.time.localtime
    try:
        A.time.localtime = lambda *a: (_seq4l4.pop(0) if _seq4l4
                                       else _at(10, 35, 30))
        _caps4l4 = _run_round(2000, [], slot="10:00")
    finally:
        A.time.localtime = _sv_4l4
    check(len(_caps4l4) >= 2 and abs(_caps4l4[0] - 189.0) < 0.5
          and all(c is not None and c <= 189.5 for c in _caps4l4[1:]),
          f"普通槽位跨失效边界上限序列 {_caps4l4!r} —— 首调 189s 后，"
          f"越过 10:35 的重写不得反弹回普通地板 220s"
          f"（2026-12-07 S2 P3-2）")

    # ---------- ⑤ 地板不越过整轮预算 ----------
    _caps5 = _run_round(500000, [])
    _t5 = _caps5[0] if _caps5 else None
    check(_t5 is not None and _t5 <= max(float(A.AI_ROUND_BUDGET),
                                         A.AI_MIN_CALL) + 0.5,
          f"取数远超预算时 AI 上限 {_t5}s —— 超过了地板与整轮预算的较大者")
finally:
    M.run_with_idle_watchdog = _orig_wd
    M.ai_fail_get, M.ai_fail_set = _orig_fail_get, _orig_fail_set
    M.claude_bin = _orig_cb
    A.time.localtime = _sv_t0
    A._ROUND_AI_MS.clear()
    A._ROUND_DATA_MS = 0

# ---------- ⑥ 空白守卫：地板不能把「预算已耗尽」那条路彻底堵死 ----------
# 地板生效后 `_budget > 0` 恒成立（= AI_MIN_CALL），于是「预算已耗尽 → 直接用模板」
# 那个分支**不可达**了。这不是缺陷（地板本意如此），但必须确认
# `AI_ROUND_BUDGET=None`（不限制模式）时地板不去干扰 —— 那种模式
# 下 `_budget` 是 None，`None < AI_MIN_CALL` 在 Python 3 会抛 TypeError。
_src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "..", "src", "analyze.py"), encoding="utf-8").read()
_i = _src.find("if _budget < AI_MIN_CALL and not _ROUND_AI_MS:")
check(_i > 0, "找不到地板判据")
# 往前找最近的 `if AI_ROUND_BUDGET is not None:` 包裹
_outer = _src.rfind("if AI_ROUND_BUDGET is not None:", 0, _i)
_inner = _src.find("else:", _i)
check(_outer > 0,
      "地板不在 `if AI_ROUND_BUDGET is not None:` 之内 —— 不限制模式下 "
      "`_budget` 是 None，`None < AI_MIN_CALL` 会抛 TypeError（整轮直接崩）")

_orig_b = A.AI_ROUND_BUDGET
try:
    A.AI_ROUND_BUDGET = None
    _capsn = _run_round(133000, [])
    check(bool(_capsn),
          "不限制模式（AI_ROUND_BUDGET=None）下看门狗没被调用 —— "
          "地板把这条路径弄崩了")
    check(_capsn and _capsn[0] is None,
          f"不限制模式下 total_limit 应为 None（不给上限），实得 "
          f"{_capsn[0] if _capsn else '?'}")
    # 收盘槽位也要在 None 守卫内：若最终地板被挪出
    # `AI_ROUND_BUDGET is not None`，`None < AI_MIN_CALL_FINAL` 会
    # TypeError、整轮崩，而默认 slot 的 ⑥ 抓不到（2026-12-05 复评）。
    _capsnf = _run_round(133000, [], slot="summary")
    check(bool(_capsnf) and _capsnf[0] is None,
          f"不限制模式下 summary 槽位也要不给上限，实得 "
          f"{_capsnf[0] if _capsnf else '?'}")
finally:
    A.AI_ROUND_BUDGET = _orig_b

print(f"ALL PASS (AI 预算地板 · 行为级 {_ok} 个断言)")
