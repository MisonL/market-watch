#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
共享底座：常量、网络请求、行情抓取、交易日判断、统一阈值。
所有模块（collect / analyze / hot / alert / news）都从这里导入，
避免重复代码与阈值漂移。
"""
import fcntl
import json, os, re, shutil, subprocess, sys, tempfile, time, datetime, unicodedata
from typing import Any, TypedDict
# ⚠️ `TypeIs` 是 **Python 3.12+** 才有的（PEP 742）。它在本文件里只用于
# **一处返回类型标注**（`isnum` 的 `-> TypeIs[int | float]`），运行时零依赖
# —— 所以缺了它不该让整个系统起不来。
#
# `[实测]` 2026-09-28 23:30:34 真实发生过一次：collect 被一个
# **Python 3.9** 解释器拉起（Xcode 自带的 `/usr/bin/python3` 是 3.9.6，
# 而四个 plist 都指向 `/usr/local/bin/python3`=3.14.7），
# `from typing import TypeIs` 直接抛 ImportError：
#     ImportError: cannot import name 'TypeIs' from 'typing'
# 那一次是**孤立事件**（23:29 与 23:31 两轮都正常），说明是解释器解析
# 在某一刻落到了别的 python3 上（Homebrew 升级窗口、PATH 变动等）。
# 但它暴露的结构性问题是：**代码隐含要求 3.12+，却没有任何地方声明**，
# 也没有启动时的版本检查 —— 一旦真的落到旧解释器，整个盯盘**静默全停**
# （四个 job 全 import 失败），而表现只是 runs.jsonl 里一行 import_fail。
#
# 修法：按可用性降级，优先 typing_extensions（backport，覆盖到 3.8）。
# 两者都没有时退回 `bool` —— 只损失类型收窄能力，运行时行为完全不变
# （`isnum` 的实现体不依赖 TypeIs）。
# ⚠⚠ 2026-11-18（CI 实测发现）：`TypeIs` 是 **3.13+**，不是 3.12+。
#
# PEP 742 在 **Python 3.13** 才进入标准库。3.11 / 3.12 上
# `from typing import TypeIs` 抛 ImportError —— 这没问题（有降级）。
#
# 真正的问题在**降级路径本身写得不能跑**：原兜底是
#
#     TypeIs = bool
#
# 而 `isnum` 的签名是 `-> TypeIs[int | float]`。函数定义时（模块导入期）
# 就会对标注求值 → `bool[int | float]` → **TypeError: type 'bool' is not
# subscriptable**。于是在 3.11/3.12 上，**整个 marketlib 导入即失败**，
# 38 个测试、以及生产里的 collect/analyze 全起不来。
#
# `[实测]` GitHub Actions 的 3.11 job：38 个测试失败，全部是这个错；
# 本机 `/Users/<user>/.local/bin/python3.11` 可完整复现（traceback 指到
# 本文件的 `def isnum` 那一行）。
#
# 修法：兜底用一个**可下标**的代理对象 —— 它被调用时返回第一个参数，
# 也就是"标注按原样透传"，运行时零行为。这样 `TypeIs[int | float]`
# 求值成 `int | float`，函数正常工作。
#
# 注意：这只影响**运行时**。类型检查器（pyright/mypy）看到的是真正的
# TypeIs（它们自带 3.13 的 typing 存根，不受运行解释器版本影响）。
class _TypeIsFallback:
    """`TypeIs` 的运行时替身：`_TypeIsFallback[T]` 求值为 `T` 本身。"""

    def __class_getitem__(cls, item):
        return item


try:
    from typing import TypeIs                      # 3.13+
except ImportError:                                # pragma: no cover
    try:
        from typing_extensions import TypeIs       # backport（覆盖 3.8+）
    except ImportError:
        TypeIs = _TypeIsFallback  # type: ignore[assignment,misc]

# 允许 MW_DIR 覆盖：测试可在沙箱里跑而完全不碰线上状态文件
from paths import p_cache, p_state, p_conf, p_log, CACHE_DIR, LOGS_DIR, DIR
LOG = p_log("watch.log")   # 统一日志：analyze/collect/hot 共用

# ---------- 常量 ----------
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/128.0 Safari/537.36")
UT = "bd1d9ddb04089700cf9c27f6f7426281"
EM = "https://push2delay.eastmoney.com/api/qt"
# 备用行情主机。实测：A股/板块数据与腾讯逐位一致，但港股(f18昨收)陈旧，
# 故港股不走此源，见 quotes() 的分流逻辑。
EM_TEST = "https://push2test.eastmoney.com/api/qt"
HIS = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
# ⚠️ 2026-10-22：`HIS`（HTTPS 的 push2his）实测 **0/8 全端点 rc=52**，
# 而同一主机换 `http://` 明文后 kline **8/8 可用**（见下方主机矩阵）。
# 由于 HTTPS 侧是硬封、明文可用，所有用 HIS 取日K的地方都改走
# `HIS_HTTP`（alert.py 的 _kline_closes 按 HTTP→HTTPS 顺序回退）；
# `HIS` 常量保留只为兼容外部引用与"解封后回切"。
HIS_HTTP = "http://push2his.eastmoney.com/api/qt/stock/kline/get"

# ---------- 明文 HTTP 备用主机（2026-10-22 加）----------
# `[实测]` 2026-10-22 逐主机 × 逐端点 × 两种协议扫描（各 8 轮）：
#
#   主机        HTTPS ulist  HTTPS clist   HTTP ulist   HTTP clist   HTTP kline
#   push2test    8/8          8/8           8/8          8/8          8/8
#   push2delay   0/8          0/8           1/8          0/8          0/8
#   push2        0/8          0/8           8/8          0/8          0/8
#   push2his     0/8          0/8           7/8          0/8          8/8
#
# 即：**封禁是按「主机 × 端点 × 协议」三元组生效的，不是按主机名整体封**。
# HTTPS 下除 push2test 外全部 rc=52（connection reset by peer），而同样的
# 主机换 http:// 明文就能通 —— 说明拦截发生在 TLS 层/SNI 侧。
#
# ⚠️ 但 **clist（板块列表）在 HTTP 下全部被拒**，静默 300s / 600s 后重测
# 仍是 rc=52 —— 不是速率触发，是端点级封锁。故 clist 仍只有 push2test
# 一条路，不要把 HTTP 主机加进 clist 的候选（加了也只是多打两次必然
# 失败的包，白扣配额，且会触发 _mark_dead 的假失败）。
#
# 字段级一致性 `[实测]`（同一 secid 逐字段比对）：
#   · 个股 / 指数：f2 f3 f6 f12 f14 f18 f62 f184 **逐位相同**
#   · 板块 90.BKxxxx：f3 f6 f62 f184 逐位相同，但 **f2/f18 系统性相差
#     约 -1.4%**（BK1030 电机Ⅱ：push2test 2304.54 / HTTP 2273.05）。
#     这不是陈旧 —— f3(涨跌幅) 完全一致，说明是指数**基点重标定**，
#     所有比率型字段都不受影响。但 f2 是绝对点位，混用会让"板块点位"
#     这一列在两次取数之间凭空跳变 1.4%。
#     ⚠️ 故 HTTP 主机**只用于比率型判断**（f3/f62/f6/f184），
#     quotes() 里板块的 f2 一旦来自 HTTP 主机就与另一台的 f2 不可比 ——
#     当前没有代码跨轮比较板块 f2 绝对值（热点榜只用 f3/f6/f62 排序），
#     故可用；将来若要加"板块点位"展示，必须固定用同一台。
EM_HTTP = "http://push2.eastmoney.com/api/qt"
# ⚠⚠ 2026-11-10（生产故障）：`push2` 的 **HTTPS** 也要当候选。
# 原先注释说“push2.eastmoney.com 只有明文可用（HTTPS 全端点 rc=52）”——
# 那是当时的封地状态，**现已解除**。`[2026-11-10 实测]` 三个端点全 200：
#   ulist.np/get、clist/get、stock/kline/get；且板块 f2 与明文逐位一致
#   （90.BK1030 = 2298.39、90.BK0447 = 27275.56）—— 不存在基点差异问题。
# 为什么必须加：板块**只走 HTTPS 主机**，而候选只有
# `push2test`（当日 09:57 起全端点 000 不可达）与 `push2delay`（永久封锁）。
# 两台都挂时，每轮“板块 0/12 → 全源失效”，推送里 8 个板块全是
# `+0.00%（暂无资金数据）`—— 读者会当成真实涨跌幅。
EM_HTTPS = "https://push2.eastmoney.com/api/qt"
EM_HIS_HTTP = "http://push2his.eastmoney.com/api/qt"
REF_EM = "https://quote.eastmoney.com/"
REF_NEWS = "https://kuaixun.eastmoney.com/"

# A股休市日（**法定节假日，不含周末** —— 周末由 is_trading_day 的
# weekday()<5 覆盖）。
#
# ⚠️ 每年 12 月国务院公布次年安排后必须回来更新，否则新的一年会把休市日
# 当成交易日：空跑一整天（每 5 分钟一轮），且若恰有异动触发还会往群里
# 推假消息。2027 年的春节/清明/五一/端午/中秋日期为按农历推算的**预填值**，
# 官方公布后请核对。
HOLIDAYS = {
    # ---- 2026 ----
    #
    # ⚠️ 2026-10-28 修正：原先这里只列了中秋+国庆，注释却写「已核对上交所
    # 公告〔2026〕22 号」—— 声明与内容不符（元旦/春节/清明/劳动/端午全缺，
    # 实测 is_trading_day 对它们全部返回 True）。本系统 2026-09-22 才上线，
    # 那几天已经过去、不会再有调度，所以**没有造成过实际影响**，但表必须
    # 是诚实的真值：补齐**确定**的休市日（农历日期与港股表交叉一致、公历
    # 固定节日），不确定的**宁可留空**（空跑无害、误判交易日更糟）。
    # 口径：本表是**上交所口径**，与港股表（HK_HOLIDAYS）只有春节/中秋/
    # 国庆重叠；列在这里的农历日期都与港股表交叉核对过。
    # ⚠️ 只列工作日；落在周末的（如 2026-04-05 清明恰为周日、
    # 02-21/02-22 周末）由 `weekday() < 5` 覆盖，不必重复列。
    # ⚠️ 标 `[推断]` 的是按"节假日逢周末顺延"惯例推的，官方公告原文未逐条
    # 核对过；这些日期都在系统上线之前，无调度影响，仅作表的完整性。
    "2026-01-01",                                   # 元旦（周四）
    "2026-02-16",                                   # [推断] 除夕（周一）
    "2026-02-17", "2026-02-18", "2026-02-19",       # 農曆年初一~初三（与港股表一致）
    "2026-04-06",                                   # [推断] 清明（4/5 为周日，惯例顺延到周一）
    "2026-05-01",                                   # 劳动节（周五）
    "2026-06-19",                                   # 端午（周五，与港股表一致）
    "2026-09-25",                                   # 中秋
    # ⚠️ 国庆**只到 10-07**，10-08（周四）是**交易日**。
    # 2026 年中秋在 9/25（与国庆相隔一周），两节**不合并**，国庆就是
    # 法定的 7 天（10/1–10/7）。原先这里多写了 "2026-10-08"，会把
    # **节后第一个交易日整天判成休市** —— 不采集、不推送、一条简报都没有，
    # 而那正是最该盯盘的一天。
    # 教训：2025 年中秋落在 10/06（与国庆重叠）故假期是 10/1–10/08 共 8 天；
    # 照抄上一年的日期范围就会多出一天。**每年必须回公告核对，不能沿用**。
    "2026-10-01", "2026-10-02", "2026-10-05",
    "2026-10-06", "2026-10-07",                     # 国庆
    # ---- 2027（预填，待官方核对）----
    "2027-01-01",                                   # 元旦
    "2027-02-05", "2027-02-08", "2027-02-09",
    "2027-02-10", "2027-02-11", "2027-02-12",       # 春节（除夕 2/5）
    "2027-04-05",                                   # 清明（2027 清明为周一）
    # ⚠️ 2026-11-01 删去原预填的 "2027-04-06"：那是照抄 2026 的模式
    # （2026 清明 4/5 恰为**周日**，惯例顺延到周一 4/6）。而 2027 清明
    # 落在**周一** 4/5，法定假日就是当天，4/6（周二）按惯例应为交易日。
    # 本表自己的原则是「不确定的宁可留空 —— 空跑无害、误判交易日更糟」：
    # 留着它一旦判错，那天会整天 `not_trading_day`、零采集零推送。
    # ⚠️ 这条是按惯例的**推断**，2027 官方安排（2026 年 12 月公布）后仍须核对。
    "2027-05-03", "2027-05-04", "2027-05-05",       # 五一
    "2027-06-09",                                   # 端午
    "2027-09-15",                                   # 中秋
    "2027-10-01", "2027-10-04", "2027-10-05",
    "2027-10-06", "2027-10-07",                     # 国庆
}
# 节假日表的覆盖上限。超过此日期说明表已过期，is_trading_day 会
# **保守地按周末规则判断**并写一条告警 —— 宁可漏判一个休市日
# （空跑一轮，无害），也不要静默地把休市日当交易日。
# ⚠️⚠️2026-11-21（P2）：**告警方向反了**。原先只在 d>覆盖上限时才告警，
#而2027整段在本文件里自注「预填/推断、须官方核对」——于是最不可信的
#那一年一条告警都没有，等2028-01-01才开始报，那时错误已经影响整整一年。
#改法：另设「须人工核对」的分界，进入未核对的年份**之前**就提醒。
HOLIDAYS_VERIFY_BY = "2026-12-31"
HOLIDAYS_COVERED_THROUGH = "2027-12-31"
# ⚠️ 原先是**进程内**一次性标志，但 analyze/collect 每轮各起一个**新进程**
# —— 过期后每天约 430 条相同告警，而 watch.log 只有 2MB 单代轮转，
# 真实诊断日志会在数小时内被自身告警刷掉。
# 改为落盘按日去重：同一天只报一次，跨进程有效。
_HOLIDAY_WARN_FILE = p_cache("holiday_warn.json")

# ---------- 港股交易日日历（与 A 股假期表分开） ----------
#
# ⚠️ 为什么必须单开一张表：A 股与港股的公众假期**只有国庆/中秋/春节重叠**，
# 其余完全不同。`HOLIDAYS`（上交所公告口径）里没有重阳、佛诞、耶稣受难节、
# 复活节星期一、圣诞 —— 而这几天港股休市、A 股照常交易。
#
# `[实测]` 2026-10-19（重阳节翌日）：港股全天休市，腾讯/新浪返回的港股行情
# 时间戳停在 **10-16**（上一交易日）。系统的 `_is_ts_stale` 新鲜度闸门把它
# 正确地拦了下来 —— 但**拦下之后没有下文**：`build_brief` 的【指数】
# 【港股】【关键位】段拿不到当日行情，推送里于是出现
# 「恒生指数 数据缺失、恒生科技指数 数据缺失」，兜底模板从 09:48 到 11:46
# 连写 11 轮。读者读到的信息是「数据源坏了」，而事实是「港股今天不开市」——
# 两者对下一步动作的含义完全相反（前者要查系统，后者什么都不用做）。
# 用户当天两次追问「为什么恒生的数据一直缺失」。
#
# 日期来源：香港特区政府一站通（GovHK）宪报公布的公众假期表。
# 2026 表 https://www.gov.hk/tc/about/abouthk/holiday/2026.htm
# 2027 表 https://www.gov.hk/tc/about/abouthk/holiday/2027.htm
# 只列**工作日**的假期：落在周末的（2026-04-04 / 09-26 / 12-26、
# 2027-02-06 / 03-27 / 05-01 / 12-25）港股本就不开市，列上能让本表成为
# 该年的**完整**真值，读表的人不用再查周末。
HK_HOLIDAYS = {
    # ---- 2026 ----
    "2026-01-01",                                   # 元旦
    "2026-02-17", "2026-02-18", "2026-02-19",       # 農曆年初一~初三
    "2026-04-03", "2026-04-04",                     # 耶穌受難節 / 翌日
    "2026-04-06",                                   # 清明節翌日
    "2026-04-07",                                   # 復活節星期一翌日
    "2026-05-01",                                   # 勞動節
    "2026-05-25",                                   # 佛誕翌日
    "2026-06-19",                                   # 端午節
    "2026-07-01",                                   # 香港特區成立紀念日
    "2026-09-26",                                   # 中秋節翌日（周六）
    "2026-10-01",                                   # 國慶日
    "2026-10-19",                                   # 重陽節翌日  ← 本轮事故当天
    "2026-12-25", "2026-12-26",                     # 聖誕節 / 後第一個周日
    # ---- 2027 ----
    "2027-01-01",                                   # 元旦
    "2027-02-06", "2027-02-08", "2027-02-09",       # 農曆年初一/三/四
    "2027-03-26", "2027-03-27",                     # 耶穌受難節 / 翌日
    "2027-03-29",                                   # 復活節星期一
    "2027-04-05",                                   # 清明節
    "2027-05-01",                                   # 勞動節（周六）
    "2027-05-13",                                   # 佛誕
    "2027-06-09",                                   # 端午節
    "2027-07-01",                                   # 香港特區成立紀念日
    "2027-09-16",                                   # 中秋節翌日
    "2027-10-01",                                   # 國慶日
    "2027-10-08",                                   # 重陽節
    "2027-12-25", "2027-12-27",                     # 聖誕節 / 後第一個周日
}
# 覆盖上限与 A 股表同款：过期后保守按周末规则判断（宁可漏判一个休市日
# ——推送里少一句"港股休市"，也不要静默地把休市日当成交易日 ——
# 那会把人引向"查系统"的错误方向）。
HK_HOLIDAYS_COVERED_THROUGH = "2027-12-31"

# 港股**半日市**（平安夜/除夕/农历年除夕）：12:00 收市、无下午盘。
#
# ⚠️ 为什么必须单列（2026-10-28 加，P1）：这类日子 `is_hk_trading_day`
# 返回 True（确实是交易日），但 13:00 之后港股行情时间戳冻结在 12:00
# 前后 → `quotes()` 末尾的新鲜度闸门（`_is_ts_stale`，阈值 20 分钟）
# 把它们整批丢弃 → 推送里写「恒生指数 数据缺失」。读者只会去查系统，
# 而事实是港股上午就收市了 —— 与 2026-10-19 重阳节那次事故
# （见 HK_HOLIDAYS 上方注释）**逐字同型**，只是触发日不同。
# `[实测]` 2026-12-24（周四）13:30 对 12:00 的时间戳判 stale=True、
# in_session=True、is_hk_trading_day=True —— 三个判据全成立，闸门必然误杀。
# 日期来源同 HK_HOLIDAYS（GovHK 宪报）；只列**工作日**的半日市。
HK_HALF_DAYS = {
    "2026-02-16",   # 農曆年除夕（周一；年初一为 2/17）—— 半日市，无下午盘
    "2026-12-24",   # 平安夜（周四）
    "2026-12-31",   # 除夕（周四）
    "2027-02-05",   # 農曆年除夕（周五；年初一为 2/6）—— 半日市，无下午盘
    "2027-12-24",   # 平安夜（周五）
    "2027-12-31",   # 除夕（周五）
}
# ⚠️⚠️ 2026-11-06（全量复核 P1-5）：原先这张表**只有公历**的圣诞/新年除夕，
# 漏了**農曆年除夕** —— 港交所规则里它同样是半日市（早市无延长、下午收盘）。
# `[实测]` 补之前：
#   hk_session_open(2026-02-16 14:00) -> True   ❌（实际 12:00 已收盘）
#   hk_session_open(2027-02-05 14:00) -> True   ❌
# 后果与 2026-10-28 已修的半日市事故同型：下午拿 12:00 的定格收盘价当
# 「午后盘中」判异动，事件键占住当日去重位，真跌破当天反而不报。
# 日期依据：GovHK 2026/2027 公众假期表（農曆年初一分别为 2/17、2/6），
# 除夕为前一自然日；港交所《交易时间》页确认農曆年除夕无下午盘。
# ⚠️ 半日市表**也必须有覆盖上限**（2026-10-29 补，P2）：
# 原先只有 `HK_HOLIDAYS_COVERED_THROUGH` 管整日休市，半日市没有任何
# 到期信号 —— 2028 起 `_is_ts_stale` 会把半日市的下午当普通交易日，
# 12:00 之后的新鲜度闸门重新开始误杀（「恒生指数 数据缺失」）。
# 两张表的覆盖期显式分开：它们是**不同来源**（宪报的整日假 vs 半日市
# 安排），将来可能不同年补齐，共用一个常量会让提前补的那张被误报过期。
HK_HALF_DAYS_COVERED_THROUGH = "2027-12-31"
# 港股假期表过期告警的**进程内**短路（跨进程的按日去重仍靠落盘文件）。
# 本函数每轮被 build_brief / 兜底模板逐项调用 10+ 次，每次都读一遍
# `cache/holiday_warn.json` 是纯浪费。
_HK_WARN_DONE = [False]

# ---------- 统一阈值（唯一真源）----------
class Thresholds(TypedDict):
    """TH 的结构。**这是全库类型误报的主要根源** —— 原先 TH 是个裸 dict，
    取值一律 Any，于是 basedpyright 在每一个 TH[...] / threshold() 的
    下游都报 reportAny / reportArgumentType，把真正的缺陷淹在噪音里。

    ⚠️ total=False：这些键并非全部必需 —— threshold(key, default) 的设计
    就是"缺键时用调用方给的默认值"。标成 total=True 会让 each-key-required
    变成新的噪音源。

    ⚠️ 键名必须与 sectors.json 的 thresholds 段保持一致（那里可覆盖此处）。
    selfcheck 的 [阈值默认值一致性] 会核对字面默认值，但**不核对键集** ——
    加键时记得两处都加。
    """
    # 恒生科技
    hstech_up: float
    hstech_down: float
    hstech_drop: float
    # 存储冲高回落
    storage_fade: float
    # 板块资金异动
    fund_abs: float
    fund_pct: float
    # 半导体（analyze.detect 用）
    semi_fund_out: float
    semi_fund_in: float
    semi_surge: float
    # 指数
    index_weak: float
    hs300_weak: float
    # 贵金属
    gold_up: float
    gold_dn: float
    # 大盘资金（alert.check_market_fund 用）
    market_fund_in: float
    market_fund_out: float
    market_fund_pct: float
    # 板块资金占比（collect.evaluate / analyze.detect 共用）
    watch_fund_pct: float
    # 保护时段与交易时段（元组：起、止，单位「距 0 点的分钟数」）
    guard_open: tuple[int, int]
    guard_mid: tuple[int, int]
    guard_close: tuple[int, int]
    session: tuple[int, int]
    # 整点播报槽位
    hourly: list[str]


TH: Thresholds = {
    # 指数 3σ 阈值（近250日实测）
    # ⚠️ 键必须与 sectors.json 的 index 列表一致（collect.evaluate 会做一次
    # 短码→secid 映射，但映射表就是从 index/hk_stocks 建的 —— 表里没有的
    # 指数拿不到数据，阈值再合理也用不上）。
    # "399001"(深证成指) 原先在这里有阈值，却从未出现在 sectors.json 的
    # index 列表中，即从未被请求 —— 是条死键，已删除。若日后要看深证成指，
    # 往 sectors.json 的 index 里加一条即可（此处同步加回阈值）。
    # "idx_3sigma" 已删除 —— 指数异动阈值统一由 idx_thresholds() 提供
    # （动态 EWMA σ，与 alert.check_index 同源）。原先是张固定 3σ 表，
    # 与 alert 的动态值不一致，导致"推送到群但面板不记"。
    # 恒生科技计划触发线
    # ⚠️ 真值在 `sectors.json` 的 thresholds（改配置即生效）；这里是
    # **配置缺失时的兜底常量**，数值与配置保持一致，避免读代码的人
    # 把兜底值当成现行触发线。
    # ⚠️ 兜底值必须随每次重校准一起改 —— 原先停在 4300/4070，而配置已
    # 改成 3995/3781（2026-10-23），一旦 sectors.json 缺键，触发线会
    # 静默错位 200+ 点。selfcheck 的 [阈值兜底一致性] 守护这条不变量。
    # 重校准史：4450/4300 →(2026-10-10) 4300/4070 →(2026-10-23) 3995/3781
    #           →(2026-10-29) 3995/3737 →(2026-11-05) 4243.65/3737
    #           →(2026-11-18) 4243.65/3695 →(2026-11-19) 4243.65/3630
    #           （11-18：收盘 3736.33 首次落在 3737 下方、盘中低 3695.00，
    #             旧线已高于收盘价、次日会退化为「每日常中」，改锚当日新低）
    #           （11-19：收盘 3646.93 首次收盘跌破 3695、盘中低 3630.46
    #             创 52 周新低，同一原则改锚 3630。⚠️ agency 侧
    #             `update_threshold` 只改 sectors.json 与 plan.md，**不碰
    #             本表与调用点的字面默认值** —— 本次就是漏了这 4 处，
    #             自检 [阈值兜底一致性] 报「2 处已与真值漂移」才发现的。）
    #           （11-05：恒科收盘 4152.37 站上 3995 +3.9%，旧上破线退化为
    #             每日常中；新锚=20 日高 4243.65）
    # ⚠️ 2026-10-29 那次的教训（本行就是补上的）：`update_threshold` 只改
    # sectors.json 与 plan.md，**不碰这里** —— 于是配置当天就变了，兜底
    # 隔天还停在 3781，`[阈值兜底一致性]` 必报 ❌。重校准后必须手工同步
    # 本表 + `threshold("hstech_down", N)` 的三处字面默认值（analyze 2 处、
    # collect 1 处），否则"配置缺键"那一刻触发线会退回一个旧数。
    "hstech_up": 4243.65,
    # 日期专用覆盖：hstech_up_threshold() 会按当日日期动态拼
    # "<键>_MMDD" 并优先取之（如 hstech_up_0925）。机制是通用的，
    # 加一个键即刻生效，无需改代码 —— 所以**不需要**在这里保留
    # 任何已过期的样例键（原先留了 hstech_up_0922 "作格式参考"，
    # 但它永远不会再被读到，只会让审阅者以为是活配置）。
    # 要设置某日的专用触发线，在 sectors.json 的 thresholds 里加即可。
    # ⚠️ 2026-11-20 同步：当日盘中恒科创 52 周新低 3482.43，配置已从
    # 3630 重校准到 3482.43（旧线高于现价会退化成每日常中）。
    # ⚠️ 2026-11-23 再同步：当日盘中再创新低 **3395.38**，配置已从
    # 3482.43 重校准到 3395.38 —— 旧线当日被两次触及后收回（09:38/09:47 报案），
    # 留在上方只会退化成噪声。**这条链已经连续两次重校准**，底下那句
    # "必须手工同步"的结论依然成立：靠人记住是不行的。
    # 本条注释上方的规矩（重校准后必须手工同步本表 + 三处字面默认值）
    # 这次**又被漏做**，是 `[阈值兜底一致性]` 当场抓出来的 ——
    # 说明"靠人记得"这个机制不可靠，但当前结构只能如此（配置是活真值）。
    # ⚠️ 2026-11-25 再同步：盘中再创新低 **3367.15**，配置与本文
    # 已同步到该值（连续第三次重校准，同一规矩再次适用）。
    "hstech_down": 3367.15,
    "hstech_drop": -1.5,      # 恒生科技单日跌幅（原先硬编码在 analyze.py）
    # 存储冲高回落
    "storage_fade": -1.5,     # 自日内高点回落
    # 板块资金异动
    "fund_abs": 50,           # 亿元
    "fund_pct": 15,           # 占成交额比 %
    # 指数保护时段
    "guard_open": (9*60+30, 10*60),
    "guard_mid": (11*60+25, 11*60+30),
    "guard_close": (14*60+55, 15*60+5),
    # 交易时段
    "session": (9*60+25, 15*60+5),
    # 整点播报槽位
    "hourly": ["09:25", "10:00", "11:30", "13:30", "14:30", "15:00"],
}

# hstech_up_threshold() 的**最后一道**兜底值（sectors.json 与 TH 都缺键时
# 才可达）。⚠️ 必须与 `TH["hstech_up"]` 及 sectors.json 的
# `thresholds.hstech_up` 三处同步 —— 它原先写死在函数末行（`return 4300.0`），
# 是**第三个独立真值源**，与另两处各改各的、无人守护。selfcheck 的
# [阈值兜底一致性] 现在断三处相等。
_HSTECH_UP_LAST_RESORT = 4243.65

LOG_MAX = 2 * 1024 * 1024      # 超过 2MB 就轮转，防止无界增长

def _harden(path):
    """把已存在的文件收紧到 0600；不存在则忽略。异常吞掉（纯加固）。"""
    try:
        if os.path.exists(path):
            os.chmod(path, 0o600)
    except Exception:
        pass

def _rotate_log():
    """单代轮转：LOG -> LOG.1。只保留一份，够定位最近问题即可。

    ⚠️ 必须持排他锁（2026-10-25 修 P2）：`log()` 被**五个进程**共用
    （collect / analyze / webui / selfcheck / agent），每写一行都调本函数。
    原实现无锁，两个进程同时看到"超阈值"时：
      · A 先 `os.replace` 成 .1，B 的 replace 再执行一次 —— 此时 LOG 可能
        已不存在（A 刚换走、新文件还没建），B 的 replace 抛 ENOENT 被吞；
      · 更坏：A 换完、还没写新行，B 也判超阈值 → 把 A 刚换出的 .1 覆盖掉，
        **上一代日志整份丢失**（轮转的本意是"留一份好定位问题"）。
    锁文件与 `_locked_update` 同一套 `_open_lockfile` 写法（0o600、不用裸
    open —— umask 022 会建 644，同机他人可 flock 造成 DoS）。
    锁**不长持**：`log()` 每行都要过这里，持锁只覆盖 stat+replace 两个 syscall。
    """
    try:
        with _open_lockfile(LOG + ".lock") as _lk:
            # ⚠ 2026-12-03：拿锁带超时。拿不到就**本轮跳过轮转**（下一行
            # 日志再试）—— 无锁轮转正是上面注释里"上一代整份丢失"的成因，
            # 不能为了"照做"而退回无锁。这里也不能写日志（正处在 log() 内）。
            if not _flock_bounded(_lk, timeout_s=2.0):
                return
            try:
                if os.path.exists(LOG) and os.path.getsize(LOG) > LOG_MAX:
                    os.replace(LOG, LOG + ".1")
                    _harden(LOG + ".1")
            finally:
                try:
                    fcntl.flock(_lk, fcntl.LOCK_UN)
                except Exception:
                    pass
    except Exception:
        pass

def log(m, tag=""):
    # ⚠️⚠️ 2026-11-24：**测试进程不得写穿生产日志**。
    # 判定与理由见 `paths.is_writing_through` 上方（单跑一次可写 751 行）。
    # 这里只拦**日志写入**，不改任何读路径 —— 测试仍读生产 conf/state，
    # 行为与之前一致；只是不再污染线上 watch.log。
    # ⚠️ 不能静默丢弃：打到 stderr，单跑时看得到，也让"日志被抑制"可被发现。
    try:
        import paths as _P
        if _P.is_writing_through():
            import sys as _sys
            _sys.stderr.write(f"[test-suppressed] {m}\n")
            return
    except Exception:
        pass
    try:
        _rotate_log()
        # ⚠️ 必须用 os.open(..., 0o600) 创建。原先 `open(LOG, "a")` 在文件
        # 不存在时按 umask(022) 建成 **644** —— 日志里有行情/配置片段，
        # 同机其他用户可读（2026-10-08 安全审查 P2）。os.open 的 mode 只在
        # **创建**时生效，故每次 append 都显式带上，轮转后重建的文件也是 600。
        fd = os.open(LOG, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.datetime.now():%m-%d %H:%M:%S}]"
                    f"{'['+tag+']' if tag else ''} {m}\n")
    except Exception:
        pass

# ---- AI 会话原文保留期（2026-12-22）------------------------------------
#
# `[实测]` 生产容器里 `state/claude/projects` 14M、`state/claude-agent/projects`
# 8.6M。每个交易日固定 +1.3~1.4MB（12-16/17/21/22 的当日会话文件分别是
# 1.42M/1.42M/1.32M/1.35M）—— CLI 每轮 `--resume` 都把整段对话**追加**进
# 当天那个 jsonl，而项目里**没有任何保留期**：一年就是 400~500MB，且这些
# 文件跟着 state 卷走，容器重建也不清。
#
# 为什么可以删：会话账本 `state/ai_session*.json` 只指向**当天**那个 id
# （08:30 分界跨日换新会话，见 ai_sdk_run.py 的 `_session_key`），所以隔了
# 几天的 jsonl 永远不会被 resume 引用；留 7 天纯粹是给排障留现场
# （今天定位「悬空条件」缺陷就是靠当天那份 jsonl 里的 AI 原文）。
AI_SESSION_KEEP_DAYS = 7


def _state_dir():
    import paths as _P
    return _P.STATE_DIR


def _ai_session_ids(state_dir=None):
    """账本里在用的 session_id 集合，返回 `(ids, unreadable)`。

    `unreadable` 是「账本文件存在但读不出 session_id」的个数 —— 调用方必须
    据此**放弃本轮清理**：账本坏了看不清在用的是哪个 id，照删就会把当天正在
    resume 的那份删掉，症状是下一轮 AI 调用 resume 失败（表现为整轮取数/
    播报失败），而起因是一次毫不相干的磁盘维护。
    没有账本文件（全新部署 / 沙箱）时 `unreadable=0`，正常清理。
    """
    base = state_dir or _state_dir()
    out = set()
    unreadable = 0
    try:
        names = [n for n in os.listdir(base)
                 if n.startswith("ai_session") and n.endswith(".json")]
    except OSError:
        return out, 0
    for n in names:
        sid = None
        try:
            with open(os.path.join(base, n), encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                sid = d.get("session_id")
        except (OSError, ValueError):
            sid = None
        if sid:
            out.add(str(sid))
        else:
            unreadable += 1
    return out, unreadable


def prune_ai_sessions(keep_days=AI_SESSION_KEEP_DAYS, now=None, state_dir=None):
    """删掉超过保留期的 AI 会话原文，返回 `(删除文件数, 释放字节数)`。

    安全边界（三条都是硬约束，测试逐条钉住）：
      · 只碰 `<state>/claude*/projects/**/*.jsonl`，其它文件一律不动
        （backups/sessions/plugins 这些同名目录一个都不进）；
      · 账本里在用的 session_id 永不删；
      · 只按 **mtime** 判旧，且 `keep_days` 之内的绝不删 —— 宁可不删。
    单个文件出错只记一条日志继续，绝不把异常抛给调用方（这是每轮都会跑的
    维护动作，不该因为一次 `PermissionError` 让采集/分析整轮失败）。
    """
    base = state_dir or _state_dir()
    cutoff = (now or time.time()) - keep_days * 86400
    keep_ids, _unreadable = _ai_session_ids(base)
    if _unreadable:
        # 账本读不出 id → 整轮不删（见 `_ai_session_ids` 的说明）
        log(f"AI 会话原文清理跳过：{_unreadable} 份会话账本读不出 session_id"
            f"（宁可不清，也不能把正在 resume 的会话删掉）", "CFG")
        return 0, 0
    n_del = n_bytes = n_err = 0
    for root, dirs, files in os.walk(os.path.join(base), topdown=True):
        # 只进 claude / claude-agent 底下的 projects 子树
        rel = os.path.relpath(root, base)
        parts = rel.split(os.sep)
        if parts[0] == ".":
            dirs[:] = [d for d in dirs if d.startswith("claude")]
            continue
        if not parts[0].startswith("claude"):
            dirs[:] = []
            continue
        if len(parts) == 2 and parts[1] != "projects":
            dirs[:] = []
            continue
        for fn in files:
            if not fn.endswith(".jsonl"):
                continue
            if fn[:-6] in keep_ids:
                continue
            path = os.path.join(root, fn)
            try:
                st = os.stat(path)
                if st.st_mtime >= cutoff:
                    continue
                os.unlink(path)
                n_del += 1
                n_bytes += st.st_size
            except OSError as e:
                n_err += 1
                log(f"会话原文清理跳过 {os.path.basename(path)}："
                    f"{type(e).__name__}: {e}", "ERR")
    if n_del or n_err:
        log(f"AI 会话原文清理：删 {n_del} 个 / 释放 {n_bytes // 1024}KB"
            f"（保留 {keep_days} 天，账本在用 id 已跳过）"
             + (f"，{n_err} 个跳过" if n_err else ""))
    return n_del, n_bytes


def harden_logs(*names):
    """把 launchd 重定向的 stdout/stderr（*.out/*.err）收紧到 0600。

    ⚠️ why：`webui.out`/`webui.err`/`collect.err` 等由 launchd 以
    StandardOutPath 创建，launchd 用 umask 022 → 644，且**每次进程重启
    都会重建**（轮转后新文件同样 644）。仅在部署时 chmod
    现有文件不顶用 —— 下一次重启就回退。故在**进程启动时**调本函数，
    与 `rotate_logs` 同一时机（每次运行各收敛一次）。
    """
    for n in names:
        _harden(os.path.join(LOGS_DIR, n))


# launchd 重定向日志（*.out/*.err）的单代轮转阈值。
ROTATE_MAX = 512 * 1024


def rotate_logs(*names):
    """单代轮转 launchd 重定向出来的日志（*.out/*.err）—— **copy + 原地截断**。

    ⚠️⚠️ 为什么不能用 `os.replace`（本函数/调用点原先就是这么写的，
    2026-10-09 改正）：launchd 在 exec **之前**就按 StandardOutPath/
    StandardErrorPath 打开文件，并把该 fd 交给子进程（探针实测其 flags
    为 `O_RDWR|O_APPEND`）。`os.replace` 只改目录项，**fd 仍指向那个
    inode** —— 于是"轮转"之后所有后续输出**继续写进 `.1`**，而 `.out`
    这个路径**整个消失**。等于既没腾出空间，又把正在看的日志藏了起来。
    `[实测]` 复刻 launchd 语义（O_APPEND fd + rename）：
        os.replace      → base 不存在，gen1 = 旧+新        ❌
        copy+truncate   → base = 只有新内容，gen1 = 旧内容  ✅

    正确做法：先 copy 到 `.1`，再**原地截断**（inode 不变 → fd 继续有效；
    O_APPEND 保证下一次写入落在新 EOF=0，不会留洞）。
    ⚠️ 顺序必须是"先 copy 后 truncate"：反过来的话截断与 copy 之间被 kill
    就丢数据；这个顺序最坏只是 .1 与 base 内容重复，不丢。
    ⚠️ 不是 `os.replace` 那种原子操作，但对日志足够：并发写者只有本进程
    自己，且轮转发生在启动早期（尚无多线程/子进程输出）。

    `watch.log` 走的是另一套（`_rotate_log`，用 `os.replace` 是对的）——
    它的写者是本进程 `os.open(...O_APPEND)` 每次新开 fd，rename 之后下次
    写入自然落到新文件。**两者的区别在 fd 的寿命**，不要"统一"成一种。
    """
    # 先把本进程缓冲刷出去 —— 否则缓冲里的旧内容会在 truncate 之后才落盘，
    # 混进新文件（flush 在前则它被算作"旧内容"一并进 .1）。
    try:
        import sys as _sys
        _sys.stdout.flush()
        _sys.stderr.flush()
    except Exception:
        pass
    for n in names:
        p = os.path.join(LOGS_DIR, n)
        try:
            if not (os.path.exists(p) and os.path.getsize(p) > ROTATE_MAX):
                continue
            shutil.copyfile(p, p + ".1")
            _harden(p + ".1")          # copyfile 按 umask 建 → 得自己收紧
            with open(p, "r+b") as f:
                f.truncate(0)
        except Exception:
            pass
    # 截断后把自己 stdout/stderr 的偏移挪到新末尾。O_APPEND 下是空操作，
    # 万一某个环境不是 O_APPEND（偏移停在旧 EOF），这一步避免写出 NUL 空洞。
    for _fd in (1, 2):
        try:
            os.lseek(_fd, 0, os.SEEK_END)
        except Exception:
            pass


def claude_bin():
    """定位 claude CLI，返回 (可执行路径, 其所在目录)。找不到返回 (None, None)。

    原先三处硬编码一个 nvm 下的 node 具体版本路径。
    nvm 升级 node（版本号一变）会让该路径失效，而调用点都是
    except Exception 吞掉后走兜底模板 —— 表现为"AI 突然只会说套话"，
    极难排查。故改为按优先级探测，并在失败时明确记日志。

    失败时**重试 6 次 × 1s** —— 符号链接在自动更新窗口内悬空是真实存在的
    瞬时状态，单次探测判 False 会给出"CLI 坏了"的错误印象（详见下方
    重试循环的注释）。
    """
    # ⚠️ 缓存必须带 TTL 且**校验仍然可执行**。
    # 原实现缓存了成功结果且永不失效（注释只说"不缓存失败结果"）。
    # claude CLI 自动更新时 ~/.nvm/versions/node/vX/bin/claude 会被替换或
    # 短暂消失（符号链接悬空），此时缓存住的旧路径会让后续调用全部
    # FileNotFoundError -> 走兜底模板。单轮 cron 只活几分钟影响有限，
    # 但 webui.py 是常驻进程，会一直用失效路径。
    #
    # ⚠️ 但**单次探测失败不能直接判"找不到"** —— 符号链接在自动更新窗口内
    # 悬空是**真实存在的瞬时状态**（npm 要写 ~236MB 的 claude.exe，窗口长度
    # 不定）。`[实测]` 2026-10-08：11:09:53 与 14:03:34 两轮各报一次
    # 「未找到 claude CLI」，而同一时段其它轮次全部正常 —— 两次都是
    # 假阳性，代价是**整条推送退化成兜底模板**（14:03 那次还连带丢掉了
    # 前一次 384s 跑出来的可用正文，见 AMT_RE 的假阳性注释）。
    # 这与 `feeds.health()` 对百度风控的处理是同一类问题
    # （见 [[market-watch-baidu-silent-fail]]：单次探测判 False 会给出
    # "源坏了"的错误印象）。
    # 修法：失败时**重试 6 次 × 1s**（与 selfcheck 的 [AI 通道] 段同一判据），
    # 仍失败才记 CFG 日志并返回空。重试只在失败时付代价，正常路径零开销。
    # ⚠️⚠️ 2026-11-21（CI 假绿的教训）：`MW_NO_CLAUDE_CLI=1` 时**直接判"没有 CLI"**。
    #
    # 存在理由不是给生产用的开关，而是**让本地能复现 CI 环境**：
    # `[实测]` 2026-11-21 起连续 5 次 push 的 GitHub Actions 全红，而本地
    # `run_all` 一直 56/56 全绿。差别只有一处 —— **CI 的 ubuntu 上没装
    # claude CLI**，于是 `ai_analyze()` 还没走到 `_invoke` 就 `return`，
    # 留痕日志当然一条不出。本地装了 CLI，所以永远复现不出来。
    #
    # 有了这个开关，`tests/run_all.sh` 可以跑一遍"没有 CLI"的整套测试，
    # 任何**依赖本机 CLI 存在**的用例会当场变红 —— 把一个只在远端出现的
    # 环境差异，变成本地一秒就能验的前置条件。
    # 与 `MW_NO_LOCK` / `MW_SKIP_AI_PROBE` 同族：都是"让测试能在受控环境下
    # 断言真实行为"的钩子，不影响任何调用方的正常路径。
    if os.environ.get("MW_NO_CLAUDE_CLI") == "1":
        return (None, None)
    for _attempt in range(CLI_PROBE_ATTEMPTS + 1):   # 1 次首探 + CLI_PROBE_ATTEMPTS 次重试
        if _attempt:
            time.sleep(CLI_PROBE_DELAY)
        _p, _d = _claude_bin_probe()
        if _p:
            return (_p, _d)
        if _attempt == 0:
            # 清掉可能缓存的失败探测，避免下一次调用直接命中缓存
            _CLAUDE_BIN["v"] = None
    log(f"未找到 claude CLI（重试 {CLI_PROBE_ATTEMPTS} 次 / "
        f"约 {CLI_PROBE_ATTEMPTS * CLI_PROBE_DELAY:.0f}s 仍失败，"
        f"AI 将退化为兜底模板）", "CFG")
    return (None, None)


def _claude_bin_probe():
    """单次探测：返回 (可执行路径, 其所在目录)，找不到返回 (None, None)。

    带 TTL 缓存；缓存命中时校验路径仍然可执行。**不做重试** —— 重试在
    claude_bin() 里统一做，两处各写一遍必然漂移。
    """
    cache = _CLAUDE_BIN.get("v")
    if cache is not None:
        # ⚠️ 缓存里存的是 `((路径, 目录), 探测时刻)` —— 必须按这个**嵌套**结构解包。
        # 原先写 `_c, _ts = cache`，于是 _c 拿到的是**整个 (路径, 目录) 元组**，
        # 下面 os.path.isfile(_c) 收到 tuple 直接 TypeError，被
        # `except Exception: pass` 吞掉，然后走到 _CLAUDE_BIN["v"] = None ——
        # **TTL 缓存从未生效过**：每次调用都重新探测（shutil.which + 列 nvm 目录）。
        # 实测（2026-09-27）：第 2 次调用期间 isfile 被调用 2 次、且其中一次
        # 收到的参数是 tuple，证明缓存被丢弃、走了完整探测路径。
        # 同时 `return cache` 也是错的：它返回 (路径, 探测时刻)，而本函数的
        # 契约（docstring 与所有其它 return）是 **(可执行路径, 其所在目录)** ——
        # 调用方 `binp, bindir = claude_bin()` 会把时间戳当目录拼进 PATH。
        # 由于 isfile 先抛异常，那条 return 实际不可达，所以这个错误从未外泄；
        # 但两处一起修，才能让缓存真正生效且返回值正确。
        (_c, _dir), _ts = cache
        if time.time() - _ts < _CLAUDE_BIN_TTL:
            try:
                if _c and os.path.isfile(_c) and os.access(_c, os.X_OK):
                    return (_c, _dir)
            except Exception:
                pass
        _CLAUDE_BIN["v"] = None      # 过期或已失效 -> 重新探测
    cands = []
    # 1) 环境变量显式指定
    if os.environ.get("CLAUDE_BIN"):
        cands.append(os.environ["CLAUDE_BIN"])
    # 2) PATH 里直接能找到
    w = shutil.which("claude")
    if w: cands.append(w)
    # 3) nvm 各版本目录（取版本号最大的）
    nvm = os.path.expanduser("~/.nvm/versions/node")
    try:
        vs = sorted(os.listdir(nvm), key=lambda s: [int(x) for x in re.findall(r"\d+", s)] or [0])
        for v in reversed(vs):
            cands.append(os.path.join(nvm, v, "bin", "claude"))
    except Exception:
        pass
    # 4) 常见安装位置
    cands += ["/usr/local/bin/claude", "/opt/homebrew/bin/claude",
              os.path.expanduser("~/.claude/local/claude")]
    for c in cands:
        try:
            if c and os.path.isfile(c) and os.access(c, os.X_OK):
                _CLAUDE_BIN["v"] = ((c, os.path.dirname(c)), time.time())
                return _CLAUDE_BIN["v"][0]
        except Exception:
            continue
    # 不缓存失败结果：进程内可能因为临时原因（PATH 尚未就绪、目录刚被
    # 替换）探测失败，缓存住会让后续所有调用都跳过 AI，退化成兜底模板。
    # 找不到时每次重试的代价只是几次 stat，可忽略。
    # ⚠️ 这里**不记 CFG 日志** —— 真正的"找不到"由 claude_bin() 在重试
    # 耗尽后统一记（带"重试 6 次"字样）。若这里也记一次，同一次失败会
    # 在日志里出现两条"未找到 claude CLI"，排查者会误以为是两次独立故障。
    return (None, None)


# 缓存探测结果：{"v": ((路径, 目录), 探测时刻) | None}。
# 标注成 dict[str, Any] 是必需的：写成裸 dict 时 pyright 把它当
# dict[Unknown, Unknown]，于是第 182 行 `_c, _ts = cache` 被报成
# `"Never" is not iterable`（reportGeneralTypeIssues）—— 一个纯粹的
# 推断噪声，却混在真信号里。
_CLAUDE_BIN: dict[str, Any] = {"v": None}
# 缓存有效期。CLI 自动更新窗口内符号链接会短暂失效，过期即重新探测。
_CLAUDE_BIN_TTL = 300
# 抗瞬断重试预算（见 claude_bin 的注释）。写成模块常量是为了让自检能把它
# 调小到 0.01s 做行为测试 —— 硬编码 1.0 会让每次自检白等 2s。
#
# ⚠️ 2026-10-22 实测：6 次 × 1s（约 6s）**盖不住真实的更新窗口**。
#   `[实测]` 10-22 09:31:55 生产报「未找到 claude CLI（重试 6 次 / 约 6s
#   仍失败）」→ 该轮 AI 直接退化成兜底模板并推了一条模板消息；
#   而 09:37 的文件时间戳显示 claude-code 整包（285MB 的 claude.exe）
#   在 09:37 被重装 —— **重装窗口横跨了 09:31 那次探测**。
#   6 秒窗口 vs npm 写 285MB 的实际时长（几十秒），差了一个量级。
#   记忆 [[market-watch-claude-cli-transient]] 早就说过"符号链接在 CLI
#   自动更新窗口内失效"，但重试预算从没按真实窗口长度设过。
#
# 现在的取值：**总窗口约 30s**（10 次 × 3s）。理由：
#   · 正常路径零开销（探测成功即返回，不进重试循环）；
#   · 失败路径多等 30s 换一轮完整的 AI 产出 —— 明显划算（一轮 100~240s）；
#   · 30s 覆盖住 npm 解包 + 写 285MB 的典型窗口；
#   · 上限仍有界：30s 远小于调度间隔 300s，不会因此吞槽位。
CLI_PROBE_ATTEMPTS = 10
CLI_PROBE_DELAY = 3.0


# AI 调用**不设固定超时** —— 只要子进程还在产出，就无限等待。
# 理由：AI 组织一段有判断力的分析需要 100~150s，而实际耗时方差极大
# （实测 2026-09-28 同一台机器上从 15s 到 906s）。固定阈值必然两头都错：
#   · 设小了（140s）—— 每轮都超时，推送全是兜底模板的套话
#   · 设大了（900s）—— 仍会打断真正在工作的慢调用，而超时那一刻
#     进程被 kill，已生成的内容**全部丢弃**，白跑 15 分钟
# 现在改为**空闲看门狗**：只有连续 IDLE_LIMIT 秒**没有任何输出**才判定
# 为真实异常（进程卡死 / 网络挂起）并终止。跑得慢但在产出 -> 一直等。
AI_IDLE_LIMIT = 600          # 秒；连续多久无输出算卡死
AI_KILL_GRACE = 10           # 判定卡死后，留给进程收尾的时间

# 「首字节空闲上限」：stdout+stderr **合计 0 字节**时最多等这么多秒。
# 与 AI_IDLE_LIMIT 的区别：后者管"产出中途停了"，前者管"一个字节都没来"。
# 数据支撑（2026-10-12/13）：deepseek 链 9 次「卡死且无任何产出」全部等满
# 600s 才被杀 —— 挂起时第一字节永远不会来，等满 idle_limit 纯属浪费；
# 而慢但在产出的调用（246~685s 成功）首字节必然早已到达（CLI 启动握手
# 与模型首 token 都在秒级~分钟级）。
# 2026-10-20 复盘下调 360 -> 150：主链当天 4 次零字节挂起全部等满 360s
# 才被杀（watch.log 13:45/14:36/14:53/15:10，每次烧掉一整个调度间隔）。
# 上限的真正约束是**调度间隔**（300s）：150s 的首字节闸门留出 150s 余量，
# 让挂起轮仍能在下一个触发到来前退回兜底模板，不吞掉后续轮次。
# ⚠️ 这段论证原本还提到"主链烧光后备用再等 120s"—— 备用模型机制已于
# 2026-10-22 取消（常量与分支一并删除），那半句随之作废。
#
# ⚠️⚠️ 2026-10-23 实测推翻了下面这段"3.6 倍冗余"的论证，一并改写：
#   原注释写「本机实测主链首字节最长 42s，150s 是 3.6 倍冗余」。那个 42s
#   是在 **text 模式**下测的，而 text 模式的 stdout 是整段缓冲（见
#   `AI_OUTPUT_MODE` 的注释）—— 所谓"首字节"其实是**产物全部生成完的
#   时刻**，它当然接近调用总时长。实测同一条 prompt：text 首字节 114.8s /
#   总 115.7s（read1 全程只触发一次）。
#   于是 2026-10-23 当天 11 轮 AI 调用的耗时挤成
#   `[122,137,137,150,151,152,152,152,152,153,231]`：8 轮卡在 149~155s
#   （闸门致死），唯一成功的 150s 那轮距闸门只剩 0 秒 —— 不是"3.6 倍冗余"，
#   是**零冗余**。上游断流期尤其致命：CLI 一边等上游一边攒缓冲，闸门到点
#   就把一个正在正常工作的调用杀掉。
#   改法不是调大这个数字（那是拿调参掩盖判据错误），而是让 stdout 真的
#   边生成边吐：`AI_OUTPUT_MODE = "stream-json"` 后实测首字节 3.5~10.4s
#   （42KB prompt 也只要 8.4s），150s 重新回到"真·首字节"语义，冗余真实。
#   因此本值**维持 150 不变** —— 变的不是阈值，是它量的是什么。
# 设 0 或 None 关闭（回退到纯 AI_IDLE_LIMIT 语义）。
AI_FIRST_BYTE_LIMIT = 150

# 备用链的首字节上限 —— **已删除**（2026-10-22）。
# 备用模型机制按用户要求取消后，这里一度保留 `AI_BACKUP_FIRST_BYTE_LIMIT = 120`
# 的"废弃常量"，但自检的 [死代码] 段把它判成零引用常量并报 ❌ ——
# 那个判断是对的：留着它只会让人以为备用链还有半条命。机制没了，
# 常量、注释、判据一起删干净。

# AI 分析用的模型 id。
#
# ⚠️ None = **不传 `--model`**，用 claude CLI 自己的默认模型 —— 由本机
# `~/.claude/settings.json` 的 env.ANTHROPIC_MODEL 决定（经 modelOverrides
# 映射到实际上游）。2026-10-08 用户指定从固定 "claude-opus-5" 改为默认模型。
#
# 设为具体 id（如 "claude-opus-5"）即重新钉死某个模型 —— 三处调用点
# （analyze.ai_analyze / selfcheck 的 AI 冒烟）
# 统一经 ai_model_args() 拼参数，改这一处即全部生效，不会漂移。
#
# ⚠️ 本机 Claude Code 配置了**模型映射**：写在这里的 id 会先剥 `[1m]`
# 后缀再查 modelOverrides 表，实际落点由本地配置决定 —— 不要拿环境文档
# 里的 id 列表来"纠正"任何取值。
AI_MODEL = None

# AI 思考强度（claude CLI 的 `--effort`）。
#
# 2026-12-04 实测：同一条 "回复 OK" 冒烟，CLI 默认 effort 125s，
# `--effort medium` 17s、`low` 10s。当天 8 轮盘中推送有 4 轮因 AI
# 空转超过 180~236s 预算、退模板；收盘前汇总用 medium 仍在 229s 被
# 预算掐停，而同口径沙箱 `low` 111s 就产出完整结构（关键位/板块/
# 风险机会齐全）。默认 low，优先保证在 240s 内完成；
# `MW_AI_EFFORT=medium/high/xhigh/max` 可按需提高质量，`default/none`
# 则不传该 flag。
AI_EFFORT_RAW = (os.environ.get("MW_AI_EFFORT", "low") or "").strip().lower()
# 非法值（如拼错的 `hgih`）回落 low，但**必须让它响**：写一行 stderr，
# 并记 AI_EFFORT_INVALID 供自检 [AI 通道] 置红。静默吸收会让操作者
# 以为高 effort 已生效（全局约定：出错要能定位，别静默回退）。
# 空值/纯空白等同未设置（= 默认 low），不算非法。
AI_EFFORT_INVALID = bool(AI_EFFORT_RAW) and AI_EFFORT_RAW not in (
    "low", "medium", "high", "xhigh", "max", "default", "none")
AI_EFFORT = AI_EFFORT_RAW
if AI_EFFORT in ("default", "none"):
    AI_EFFORT = ""
elif AI_EFFORT not in ("low", "medium", "high", "xhigh", "max"):
    AI_EFFORT = "low"
if AI_EFFORT_INVALID:
    # ⚠️ **不回显原始值**（2026-12-05 收官审查 P1）：这个环境变量可能被
    # 误填成 token/AK/连接串，而 stderr 会进日志、自检首条 ❌ 还会进
    # 企微告警正文 —— 全局约定 §7：日志不记录密钥、不回显原始参数。
    # 给「长度 + sha1 指纹」足够定位是哪个值，又不泄漏内容。
    import hashlib as _hl_e
    AI_EFFORT_FP = _hl_e.sha1(
        AI_EFFORT_RAW.encode("utf-8", "replace")).hexdigest()[:8]
    sys.stderr.write(
        f"[WARN] MW_AI_EFFORT 非法值（长度 {len(AI_EFFORT_RAW)}，"
        f"指纹 {AI_EFFORT_FP}）已回落 low"
        f"（可选 low/medium/high/xhigh/max；default/none 表示不传 --effort）\n")
else:
    AI_EFFORT_FP = ""


def ai_effort_args():
    """拼进 CLI 的思考强度参数；空串表示不传（用 CLI 默认）。"""
    return ["--effort", AI_EFFORT] if AI_EFFORT else []

# 备用模型。主模型**拿不到可用产出**（空输出 / 卡死且零产出 / 异常）时，
# ai_analyze 用它再试一次。2026-10-13 用户配置 glm-5.3-flash —— 起因是
# 默认链（new-api → deepseek-v4.1-flash）在 10-12/10-13 两天出现 9 次
# 「AI 卡死（连续 600s 无输出）」，每次都整轮退兜底模板；备用模型走
# 同一个 new-api 网关但上游不同，主模型上游挂起时它多半还活着。
#
# ⚠️ 触发条件刻意**不含**「卡死但有部分产出」与「命中禁用词/结构不合格」：
#   · 部分产出已按既有逻辑保留给 produce_text 判断（有产出不换模型）；
#   · 禁用词/结构问题换模型救不了（同一 prompt 换模型大概率同样踩），那是
#     重写与兜底闸门的职责。备用模型只救「**一个字都没拿到**」的通道故障。
#
# ⚠️ 备用调用**同样不设总时长上限**（同一空闲看门狗）—— 备用模型也可能
# 慢，固定预算会重演「打断认真工作的慢调用」的旧病。代价是单轮最坏
# 耗时翻倍（两个模型各 600s 卡死），但看门狗保证它有界。
#
# 设为 None 关闭备用链。经 ai_model_args(model) 带参拼装，不另设全局状态。
#
# ⚠️ **id 必须取 `~/.claude/settings.json` 里 modelOverrides 认识的名字**
# （2026-10-19 实测）。原先写 "glm-5.3-flash" —— 网关对它的实测回应是
#   [claude-code:unrecognized_model] {"model":"glm-5.3-flash","query_source":"sdk"}
# 并**照常按默认模型把活干完**。于是「切备用」变成了"再跑一遍同一个模型"：
# 主调用卡死 600s 之后，备用再卡 600s，整轮白等 ~20 分钟才退回兜底模板，
# 而备用链一次都没真正救过场。
#
# 生产实证（2026-10-19 watch.log，当天 7 条推送里 5 条退化成兜底模板）：
#   09:38 AI 卡死（连续 600s 无输出，已终止），耗时 364s … 切备用模型 glm-5.3-flash
#   09:48 备用模型 glm-5.3-flash 仍无产出（卡死，耗时 618s）
#   10:44 / 11:46 同型各一次（608s / 606s）
# 当天单轮耗时 983/990/1026/1200s，每次都吞掉 ~3 个 launchd 触发
# （14 个整点槽位里只有「9 次被丢弃」记进了 starved）。
# 更早的迹象：2026-10-16 那次记录已写「备用链 3/4 次 unrecognized_model、
# 主备可能同时零产出」—— 当时按网关抖动理解，实为**永久性**：这个 id 网关
# 从来不认。
#
# ⚠️ **id 分派规则**（2026-10-19 实测）：`--model` 的取值先剥 `[1m]` 后缀，
# 再查 `~/.claude/settings.json` 的 `modelOverrides`；**不在表里的名字一律
# 回 unrecognized_model，并按 CLI 默认模型把活干完**（见
# [[model-overrides-mechanics]]）。所以想让备用走某个具体上游，必须先在
# settings.json 里给它一条映射。
#
# 现状（已在本机 settings.json 加好）：
#   claude-fable-5[1m]  → deepseek-v4.1-flash      ← 主链（AI_MODEL=None，
#                                                    走 ANTHROPIC_MODEL 默认）
#   glm-5.3-flash       → glm-5.3-flash（直连该上游）← 备用链
# 两条链**上游不同**，这正是备用存在的理由：主链 deepseek 侧挂起/限流时
# 备用还在。网关侧 glm-5.3-flash 有 16 条渠道（多条 status=1 启用）。
#
# `[实测]` 2026-10-19 长 prompt（真实形态）对比：glm-5.3-flash 32.2s 产出
# 合格两段中文；默认链 31.7s 同样合格。二者耗时相当，质量均可用。
#
# ⚠️ 之前写 "glm-5.3-flash" 之所以**一次性失效**，是因为当时 settings.json
# 的 modelOverrides 里没有它 → 每次都 unrecognized → 主卡 600s 后备用再卡
# 600s，整轮白等 20 分钟才退兜底（当天 7 条推送 5 条成模板）。
# **改模型名时必须同步确认 settings.json 有对应映射**，
# `[AI 通道]` 的备用模型名守卫会在缺失时报 ❌。
# 备用模型 id —— **已删除**（2026-10-22，用户要求「取消备用模型机制」）。
#
# 历史正是取消它的依据（摘要）：
#   · 网关对 `glm-5.3-flash` 回 unrecognized_model 且**照常按默认模型干活**
#     → "切备用"= 原地重跑同一个模型，一次都没真正救过场；
#   · 主链卡死 600s + 备用再卡 600s = 整轮白等 ~20 分钟，
#     每次吞掉 ~3 个 launchd 触发（10-19 单轮最长 1200s）；
#   · 10-21 全天 7 轮 AI 产出 0/7，全部退化成兜底模板。
#
# 取消后的失败路径：主链零产出 → 归因日志（`_single_fail_verdict`）
# → AI 通道熔断 AI_COOLDOWN，期间直接用兜底模板，到期自动恢复尝试。


def ai_model_args(model=None):
    """拼进 claude CLI 命令行的模型参数。

    不带参（或 None）→ 按 AI_MODEL 拼：None 时空列表（CLI 默认模型），
    具体 id 时 ["--model", id]。显式传 id（备用链用）→ ["--model", id]。
    """
    m = AI_MODEL if model is None else model
    return ["--model", m] if m else []


# claude CLI 的 `-p` 输出模式，与它对应的取正文函数。
#
# ⚠️⚠️ 为什么生产要从 text 改成 stream-json（2026-10-23 实测定案）：
#   text 模式（CLI 默认）的 stdout 是**整段缓冲、进程退出时一次性 flush**。
#   `[实测]` 同一条 42KB prompt：text 模式首字节 +114.8s、总 115.7s ——
#   两步之间只差 0.9s，read1 全程只触发**一次**。
#   stream-json 模式则**边生成边输出**：3.5~10s 出首个 JSONL 事件，此后
#   每秒级持续吐 delta；同一条 prompt 首字节 8.4s、总 109.1s。
#   于是 text 模式下的 `AI_FIRST_BYTE_LIMIT`（首字节闸门）测的根本不是
#   「上游快不快」，而是「CLI 什么时候把整体缓冲 flush 出来」——
#   闸门触发的时机 ≈ 输出总长，与调用死活几乎无关。这解释了
#   `market-watch-ai-firstbyte-margin-exhausted` 记的现象（成功轮 150s、
#   致死轮 152s 挤在一起，余量是假的）：那个"余量"从来就是产物时长。
#
#   代价：stream-json 的 stdout 是事件流，调用方必须解析 JSONL 才能拿到
#   正文 —— 由 `ai_extract_text()` 统一收口，不让每个调用点各写一套。
AI_OUTPUT_MODE = "stream-json"
# 仅支持这两态。第三值会让**参数与解析分叉**：`ai_output_args()` 会把
# 任意值原样传给 CLI（如 `--output-format json`），而 `ai_extract_text()`
# 只认 "stream-json"，其余全按 text 处理 —— 整段 JSON 会被当正文推给闸门。
# 统一走 `ai_output_mode()` 合法化，不在两个消费点各判一次。
_AI_OUTPUT_MODES = ("text", "stream-json")


def ai_output_mode() -> str:
    """`AI_OUTPUT_MODE` 的**唯一合法化入口**：非法值按 `stream-json` 处理并告警一次。

    （2026-12-03 审查，P2-7：原先 `ai_output_args()` 无条件透传、
    `ai_extract_text()` 用 `!= "stream-json"` 判 text —— 两个消费点对
    "第三值"的行为相反，改常量的人无从知道该配套改哪边。）
    """
    _m = AI_OUTPUT_MODE
    if _m in _AI_OUTPUT_MODES:
        return _m
    if not globals().get("_ai_bad_mode_warned"):
        globals()["_ai_bad_mode_warned"] = True
        try:
            log(f"AI_OUTPUT_MODE={_m!r} 不受支持（仅 text/stream-json），"
                f"已按 stream-json 处理 —— 否则 CLI 参数与解析链分叉",
                "ERR")
        except Exception:
            pass
    return "stream-json"
# ---- AI 驱动选择（2026-12-09 用户指令：所有调用 claude code 的地方用 SDK 驱动）----
#
# `MW_AI_DRIVER`:
#   "sdk"（默认）—— argv 前缀换成 [python, -B, src/ai_sdk_run.py, --cli-path <claude>]，
#                    由桥用 claude_agent_sdk 驱动同一个 CLI（见 ai_sdk_run.py）；
#   "cli"         —— 维持直接 exec claude 本体的旧形态（回退开关，一条 env）。
#
# 非法值按 "sdk" 处理并置 AI_DRIVER_INVALID（自检据此报 ❌，不静默）——
# 与 ai_output_mode() 的合法化口径一致：消费点只能有一个判据。
_AI_DRIVERS = ("sdk", "cli")
AI_DRIVER = (os.environ.get("MW_AI_DRIVER") or "sdk").strip().lower()
AI_DRIVER_INVALID = AI_DRIVER not in _AI_DRIVERS
if AI_DRIVER_INVALID:
    AI_DRIVER = "sdk"


def ai_driver() -> str:
    """当前生效的 AI 驱动（"sdk" | "cli"）。"""
    return AI_DRIVER


def ai_bridge_path() -> str:
    """SDK 桥脚本的绝对路径（运行根的 src/ 下）。

    ⚠️ 不能用 `__file__` 推导：本仓库的 [未绑定全局名] 守卫禁止模块函数
    引用 `__file__`（symtable 判据），且沙箱/容器的运行根由 paths.DIR 统一
    管辖（MW_DIR 纪律）—— 桥脚本随 src/ 一起拷贝，跟着 DIR 走才对。
    """
    return os.path.join(DIR, "src", "ai_sdk_run.py")


def ai_driver_prefix_for(driver, binp) -> list[str]:
    """按**给定**驱动值构造前缀（纯函数，自检用它恒定验证 sdk 形态 —
    这样即使运行在 cli 回退模式下，sdk 的接线判据仍然可被判红/判绿）。"""
    if driver == "cli" or not binp:
        return [binp]
    return [sys.executable, "-B", ai_bridge_path(), "--cli-path", binp]


def ai_driver_prefix(binp) -> list[str]:
    """AI 子进程 argv 的**前缀**（到 "-p" 之前）。

    sdk: [python, "-B", 桥, "--cli-path", <claude>]
    cli: [<claude>]

    ⚠️ analyze.py 的调用点必须保持 argv 为**字面 List**（自检 AST 断言按
    `*ai_tools_args()` 的 Starred 节点扫），所以本函数只返回前缀、由调用点
    以 `*ai_driver_prefix(binp)` 展开。
    """
    return ai_driver_prefix_for(ai_driver(), binp)

# stream-json 事件流里"真的开始产出正文"的标志。
#
# ⚠️ 为什么闸门必须认这个、而不是认"任意字节"（2026-10-23 实测）：
#   改成 stream-json 后 stdout **一启动就有字节** —— 实测 `system/hook_started`
#   0.5s、`system/init` 2.7s。若继续用「stdout+stderr 全空」当挂起判据，
#   它**永远不会成立**，挂起轮只能等 idle 600s 才被杀，等于把首字节闸门
#   彻底废掉（比改之前更糟：改之前 text 模式至少能靠"零字节"抓到挂起）。
#   实测挂起形态（模型名被网关拒）：0.5s 起有字节、3.3s 出 `api_retry`，
#   此后 **179 秒零内容**，assistant 事件直到 183s 才来。
#   所以判据改为盯**正文事件**，两者任一出现即算"活着"：
#     · `"type":"assistant"` —— 模型真的开始吐字（实测 20.3s）；
#     · `content_block_delta` —— 带 partial 时的逐 token 增量（实测 13.0s，
#       比 assistant 事件更早，慢链上留出更多余量）。
#   ⚠️ `"type":"result"` **不再算正文**（2026-10-28 修，P2）：
#   它是**收尾事件**，正常调用里它必然排在 assistant 之后，所以不放宽
#   任何真实场景；而异常形态下 CLI 可能先吐一个 `is_error` 的 result
#   再挂住 —— 把它当"正文已到"会让首字节闸门**永久解除**，一次真挂起
#   被记成"跑得慢"，只能等 total_limit 240s 才掐，归因指向错误方向。
#   实测首正文时刻：小 prompt 20.3s、42KB prompt 8.4s —— 全部落在 150s
#   窗口内，余量真实（改之前那个"首字节 114.8s"其实是产物全生成完的时刻，
#   见 AI_FIRST_BYTE_LIMIT 的注释）。
_AI_CONTENT_MARKS = (b'"type":"assistant"', b"content_block_delta")

# ⚠️ 2026-11-05（P1）：纯 thinking 流的**内容类型**判据。
# 上面两个 mark 只问"有没有 content 事件"，而 `content_block_delta` 也用于
# thinking 增量（`delta.type="thinking_delta"`）—— 模型可以一直吐思考、
# 零正文，看门狗误判成"活着"，idle 计时被每次思考刷新，于是在
# AI_ROUND_BUDGET=None（无总时长上限）后**永不终止**。
# 这里只用于**升格**警戒：正文事件出现才把警戒解除，纯思考流最多再给
# 一个 first_byte_limit 窗口，超时即按"零正文挂起"终止。
# 判据按**行**扫（stream-json 每行一个 JSON 事件），两种写法都认：
#   ① content_block_delta 事件里的 `"type":"text_delta"`（正常正文流）；
#   ② assistant 事件里的 `"type":"text"` 内容块（不带 partial 时）。
# 故意不认 `"type":"result"`（收尾事件，见 _AI_CONTENT_MARKS 注释）。
_AI_TEXT_MARKS = (b'"type":"text_delta"', b'"type":"text"')
_AI_THINK_MARKS = (b'"type":"thinking_delta"', b'"thinking"')
# 「有 content 事件但一直没正文」最多再等多久（秒）。设计取舍：
#   · 下限不能太小：2026-10-26 的合法慢调用在 thinking 里逐字数字数、
#     988s 才出正文（prompt 已修，62s 恢复）；291s 的生产长调也曾整段
#     在窗口内正常完成。600s 给这两类真实形态留足余量。
#   · 上限不能没有：AI_ROUND_BUDGET=None 后总时长闸门关闭，若模型进入
#     "无限思考"形态，idle 会被每个 thinking 增量刷新、永不触发 ——
#     只能靠这条"无正文"闸门兜底。超时按挂起终止，缓冲原样返回。
AI_TEXT_WAIT_LIMIT = 600


# 正文载荷的位置标记。stream-json 每行是一个完整 JSON 事件，`text` 字段
# 与类型标记同行，所以按行取载荷是安全的。
_AI_TEXT_PAYLOAD = b'"text":"'


def _ai_stream_kind(buf: bytes) -> str:
    """扫已累积的 stdout 事件流：'text'（**有非空正文**）/ 'thinking' / 'none'。

    ⚠️⚠️ 2026-11-06（全量复核 P1-11）：判据必须是「**非空**正文」。
    原先只要某行出现 `"type":"text"` / `"type":"text_delta"` 就返回 text，
    于是 **空 text 增量**（`"text":""`）也会把正文闸门解除：

        {"type":"content_block_delta","delta":{"type":"text_delta","text":""}}

    这一类事件同时做三件事：把 `_content_ts` 置上（首字节闸门解除）、
    把 `_text_ts` 置上（无正文闸门解除）、刷新 idle（卡死闸门解除）——
    而 `AI_ROUND_BUDGET=None` 后总时长闸门也关着。**四道闸门同时失效**，
    一个持续吐空增量的流可以永远占着调度周期，把后续每个 300s 槽位吃掉。
    这正是本函数下游那道 `AI_TEXT_WAIT_LIMIT` 闸门存在的理由，它不该被
    空载荷绕过。

    注意「类型标记存在但载荷为空」**不能**直接判成 thinking —— 那会把
    `content_block_start`（正文块刚开、内容还没来的合法形态）误判成
    空转。这里只是**不认定已有正文**，继续往后扫；真有正文的增量一行
    就能命中。
    """
    _saw_think = False
    for _ln in buf.split(b"\n"):
        if any(_m in _ln for _m in _AI_TEXT_MARKS):
            _i = _ln.find(_AI_TEXT_PAYLOAD)
            if _i >= 0:
                _rest = _ln[_i + len(_AI_TEXT_PAYLOAD):]
                _j = _rest.find(b'"')
                # 没找到收尾引号 = 这一行被 read1 截断了，本轮先不认；
                # 下一轮扫的是完整缓冲，自然会命中。
                if _j >= 0 and _rest[:_j].strip():
                    return "text"
        if any(_m in _ln for _m in _AI_THINK_MARKS):
            _saw_think = True
    return "thinking" if _saw_think else "none"


# 增量扫描器的"未完成行"上限（字节）。JSONL 单行实测最大几十 KB；
# 留 1MB 纯属防御 —— 真出现超长无换行片段时截尾，最坏后果是**漏掉那一行**
# 里的标记，而后续行会继续扫，不会让闸门卡死。
_STREAM_SCAN_REST_MAX = 1 << 20


class _StreamScanner:
    """**增量**扫 stream-json 事件流，只处理新来的字节。

    ## 为什么必须有它（2026-11-24，P1 性能/正确性）

    原先 `run_with_idle_watchdog` 的 pump 线程**每收到一块**就做：

        _all = b"".join(bufs[1])          # ① 把已累积的整个流重新拼一遍
        _kind = _ai_stream_kind(_all)     # ② 再从头 split + 逐行扫一遍

    而 read1 的块很小（一条 JSONL 几十~几百字节），于是同样的字节被扫了
    **N 次**，总代价 O(N²)。`[实测]` 用思考密集流（thinking_delta 占绝大多数，
    扫描不会早退）量出来的纯解析耗时：

        累计 0.16MB ->  0.07s
        累计 1.5MB  ->  6.8s
        累计 2.3MB  -> 17.3s
        累计 3.0MB  -> 28.7s

    而生产 2026-11-24 09:19 那轮的事件流是 **12.4MB** —— 外推到那个量级
    是**几分钟**的纯 CPU。这段 CPU 烧在 pump 线程上，而 pump 是子进程 stdout
    的**唯一读者**：它一忙，64KB 的管道缓冲就填满，子进程 write 阻塞、
    连模型输出都会跟着停住。于是「模型慢」和「读得慢」互相放大。

    ## 语义必须与 `_ai_stream_kind` **完全一致**

    判据原样照搬（非空正文才算 text、跨块的标记要认得出、空载荷不算），
    只是把「每次重扫全量」换成「每次只扫新完成的整行」。跨块被 read1
    拆开的行由 `_rest` 承接，下一块拼上再判 —— 与原实现"下一轮扫完整缓冲
    自然会命中"的承诺等价。

    `feed()` 在已判定 text 后直接返回：正文一旦出现，闸门就已解除，
    再扫下去没有任何收益（这正是原实现最大的浪费来源）。
    """

    __slots__ = ("_rest", "kind", "saw_content", "_text_at")

    def __init__(self):
        # 上一块留下的**未完成行**（还没遇到换行）
        self._rest = b""
        # 'none'（还没见到任何东西）/ 'thinking'（只有思考）/ 'text'（有正文）
        self.kind = "none"
        # 是否出现过 `_AI_CONTENT_MARKS`（用于首字节闸门的解除）
        self.saw_content = False
        # 首次判定出非空正文的**单调钟**时刻；None = 还没有
        self._text_at = None

    def feed(self, chunk, now=None):
        """喂一块新字节；返回 True 表示**本次**新判定出了正文。"""
        if self.kind == "text" or not chunk:
            return False
        _data = self._rest + chunk
        _cut = _data.rfind(b"\n")
        if _cut < 0:
            # 连一个完整行都还没凑出来 —— 只留尾巴，绝不再扫全量
            self._rest = (_data if len(_data) <= _STREAM_SCAN_REST_MAX
                          else _data[-_STREAM_SCAN_REST_MAX:])
            return False
        self._rest = _data[_cut + 1:]
        if len(self._rest) > _STREAM_SCAN_REST_MAX:
            self._rest = self._rest[-_STREAM_SCAN_REST_MAX:]
        for _ln in _data[:_cut].split(b"\n"):
            if not self.saw_content and any(_m in _ln
                                            for _m in _AI_CONTENT_MARKS):
                self.saw_content = True
            # 判据与 `_ai_stream_kind` 逐行逻辑一一对应
            if any(_m in _ln for _m in _AI_TEXT_MARKS):
                _i = _ln.find(_AI_TEXT_PAYLOAD)
                if _i >= 0:
                    _r = _ln[_i + len(_AI_TEXT_PAYLOAD):]
                    _j = _r.find(b'"')
                    # 没找到收尾引号 = 这一行被 read1 截断了，本轮先不认；
                    # 下一块拼上完整的行后会再判到。
                    if _j >= 0 and _r[:_j].strip():
                        self.kind = "text"
                        self._text_at = (time.monotonic() if now is None
                                         else now)
                        return True
            if self.kind == "none" and any(_m in _ln
                                           for _m in _AI_THINK_MARKS):
                self.kind = "thinking"
        return False


def ai_output_args() -> list[str]:
    """拼进 claude CLI 命令行的输出模式参数（ai_model_args 的同款套路）。

    text 模式返回空列表（CLI 默认就是 text，不传冗余 flag —— 保持与
    2026-10-23 之前的行为完全一致，回退只需改 AI_OUTPUT_MODE 一个值）；
    stream-json 模式返回 ["--output-format", "stream-json", "--verbose",
    "--include-partial-messages"]。

    ⚠️ 缺 `--verbose` 时 CLI 直接拒收 stream-json（报错退出）。
    ⚠️ `--include-partial-messages`（2026-10-23 实测后加）：不带它时
    **首个 `assistant` 事件要等整条消息生成完才出现**（实测 20.3s；慢链上
    可能逼近首字节窗口而被误杀），带它后 `content_block_delta` 从模型吐出
    第一个 token 就来（实测 13.0s）。看门狗的"正文已到"判据因此能真实贴住
    "模型在产出"这一语义。extractor 只收 assistant 的 text 块，
    partial 事件不影响正文内容。
    """
    _mode = ai_output_mode()
    if _mode == "text":
        return []
    return ["--output-format", _mode, "--verbose",
            "--include-partial-messages"]


def ai_tools_args() -> list[str]:
    """禁用全部内置工具的 CLI 参数（`--tools ""`）。

    ⚠️ 生产 AI 调用是**纯文本生成**（给定 brief + plan，产出一段推送正文），
    不需要任何工具。而 CLI 默认把整套工具（Bash/Write/Read/WebFetch…）
    暴露给模型，模型**真的会用**：
      · `[实测]` 2026-10-23 09:21 那轮：AI 为了核对「450 字上限」，
        连续 9 次调 Bash/Write —— 在 `/tmp/push_check/` 建目录、
        往 `~/tmp_push_msg.txt` 与 `~/tmp_count.py` 写文件（**真落了盘**，
        两个文件到 10-26 还在）。它是拿工具当草稿纸。
      · `[实测]` 2026-10-26 09:36 那轮：AI 又试图 `python3 - <<PY` 数
        中文字数 → `-p` 非交互模式下 Bash 需要审批 → 工具返回
        `This command requires approval` → 模型**白等一轮**（16s 发出调用 +
        154s 重新组织，占掉这轮 1312s 里的一大截），最后还是手写估算。
    两次都是"为了一个本来就该靠 prompt 约束的字数上限"去动工具，
    收益为零、代价是延迟与落盘副作用。

    ⚠️ 不能用 `--allowedTools ""` 代替：那个只收窄**白名单**，模型仍会
    尝试调用并拿到拒绝结果（同上面那次审批拒绝，白等一轮）。`--tools ""`
    是**从工具清单里移除**，模型看不到这些工具，不会产生调用意图。
    `[实测]` 2026-10-26 用**同一份真实生产 prompt**（18428 字符，从那次
    慢调用的会话转录里导出）跑 `--tools ""`：全程零 `tool_use`，
    产出 752 字结构合格的盘前简报，耗时 173.5s。
    ⚠️ 这 173.5s 与那轮 1312s 的差**不能全记在禁用工具头上** —— 那轮
    的大头是一个 45444 字符的 thinking 块（988s 才出第一条 assistant，
    见 `AI_IDLE_LIMIT` 的"慢而不死"），禁用工具只解释其中被审批拒绝
    白等的那 170s。两者是**独立的两笔开销**，本函数只管工具这一笔。
    """
    return ["--tools", ""]


def ai_smoke_scope_args() -> list[str]:
    """自检 AI 冒烟的会话隔离参数 —— **仅 sdk 驱动**需要。

    ⚠️ 2026-12-10（P5 演练实锤）：`--session-scope` 是 SDK 桥
    （`ai_sdk_run.py`）的专属参数：它把冒烟的「回复 OK」隔离进独立会话
    账本，不污染盘中会话的 resume 链。但冒烟调用点原先**无条件**拼接这
    对参数 —— cli 驱动前缀只有 claude 本体，参数直接落到 CLI 头上：
    `error: unknown option '--session-scope'`，冒烟 0.5s 失败、自检置红，
    冷备回滚语境下会被误读成「AI 通道坏了」。
    生产 analyze 各调用点从不带此参数；cli 也没有桥的会话账本可隔离 ——
    故按驱动取值：cli 返回空列表。
    """
    if ai_driver() == "cli":
        return []
    return ["--session-scope", "smoke"]


def ai_extract_model(raw: str) -> str:
    """从 stream-json 的 `system/init` 事件里取**实际生效的模型 id**。

    ⚠️⚠️ 为什么需要它（2026-11-21，P1 可观测性）：`AI_MODEL = None` 时
    走 CLI 的**默认模型**，那个 id 只存在于上游、我方代码里根本没有 ——
    于是"今天用的是哪个模型"这个问题，日志里**从来查不到**。
    `[实测]` 11-20 排查 AI 变慢时，我只能靠 `claude` CLI 手工实测才知道
    是 `claude-fable-5`；日志里一个字都没有。换模型/定位是"模型变了"
    还是"同一模型变慢"这类判断，全都做不了。

    init 事件是流里**第一个**事件，因此即便调用被看门狗中途掐停、
    `assistant` 正文块还没出来，模型名也拿得到 —— 这正是部分输出场景
    最需要记录的场合。

    取不到就返回空串（text 模式 / 解析失败），由调用方降级成 `AI_MODEL`。
    """
    import json as _j
    for _line in (raw or "").splitlines():
        _line = _line.strip()
        if not _line.startswith("{"):
            continue
        try:
            _o = _j.loads(_line)
        except Exception:
            continue
        if _o.get("type") == "system" and _o.get("model"):
            return str(_o["model"])[:60]
    return ""


def ai_extract_usage(raw):
    """从 stream-json 的 `result` 事件里取 token 用量，返回原始 dict（取不到给 `{}`）。

    为什么要它：`AI 调用：… 原始 N 字符` 里的 N 是**事件流长度**（含逐字
    delta），不是输入也不是输出规模 —— 用它判断"prompt 是否在膨胀"是错的。
    两种驱动的 `result` 事件都带 `usage`（CLI 原生 stream-json 与
    `ai_sdk_run.py` 的映射一致），所以一个解析器同时覆盖 `MW_AI_DRIVER`
    的两种取值。**不抛异常**：这是可观测性，不能反过来把取正文的路径弄挂。
    """
    out = {}
    if not raw:
        return out
    try:
        for _line in str(raw).splitlines():
            if '"type":"result"' not in _line and '"type": "result"' not in _line:
                continue          # 绝大多数行是 delta，先按字节粗筛再解析
            try:
                _j = json.loads(_line)
            except Exception:
                continue
            if not isinstance(_j, dict) or _j.get("type") != "result":
                continue
            _u = _j.get("usage")
            if isinstance(_u, dict):
                out = dict(_u)
            _c = _j.get("total_cost_usd")
            if isinstance(_c, (int, float)) and not isinstance(_c, bool):
                out["total_cost_usd"] = float(_c)
            _sid = _j.get("session_id")
            if isinstance(_sid, str) and _sid:
                out["session_id"] = _sid
    except Exception:
        return out
    return out


# 会话累计成本的"上次读数"（2026-12-28）。
# `ResultMessage.total_cost_usd` 是**会话累计**而不是单次成本 ——
# `[实测]` 同会话连续两次：call1 in=37370/out=53/cache读=1088 → cost $0.3775，
# call2 in=85/out=3/cache读=38400 → cost **$0.4169**（= 上次 + 本次的增量）。
# 直接按轮求和会把会话累计重复相加（一天下来虚高好几倍），所以每次取
# 「本次 - 上次」，跨会话（新的一天/会话重置）则本次即增量。
# token 三项（in/out/cache读）是**单次**读数，不用差分。
_AI_COST_SEEN_FILE = p_cache("ai_cost_seen.json")


def ai_cost_delta(session_id, total):
    """把会话累计成本差异成**本次调用**的成本；读不到上次读数时返回 total。

    增量落盘 `ai_cost_seen.json = {"session": ..., "total": ...}`。
    会话变了（跨日/重置）、或累计值比上次小（上游重置/统计重启）→
    本次即增量，避免算出负数。写盘失败只退化成"每次都当增量"，不影响主流程。
    """
    try:
        _t = float(total)
    except (TypeError, ValueError):
        return 0.0
    _sid = str(session_id or "")
    _out = [_t]

    def _mut(d):
        _prev = d.get("total") if isinstance(d, dict) else None
        _psid = str((d.get("session") if isinstance(d, dict) else "") or "")
        if _psid and _sid and _psid == _sid and isinstance(_prev, (int, float)):
            _delta = _t - float(_prev)
            if _delta < 0:
                _delta = _t          # 上游重置/归档：当作本次全部
        else:
            _delta = _t              # 新会话：累计值就是本次的
        d["session"] = _sid
        d["total"] = _t
        _out[0] = _delta
        return d

    try:
        _locked_update(_AI_COST_SEEN_FILE, _mut)
    except Exception:
        pass
    return _out[0]


# 当日 AI 用量的汇总（面板与自检共用一份口径，2026-12-29）。
# ⚠️ 为什么不各写各的：`runs.jsonl` 里只有**真调用过 AI** 的轮次才带
# `ai_in/ai_out/ai_cache_read/ai_cost`（runlog 的约定是没用量就**不写键**，
# 不是写 0），这个"有键才算一次"的判据一旦被抄成"按行数算"，面板就会把
# 几十轮纯模板轮计成 AI 调用、成本虚高数倍 —— 与本仓库 `_host_key`/`prod_root`
# 抄两份吃过的是同一堑。
def ai_usage_rollup(rows, day=None):
    """把 runs.jsonl 的行汇总成当日 AI 用量。

    rows: dict 列表（非 dict 的行忽略）；`day` 给 'YYYY-MM-DD' 时按 `t` 前缀过滤。
    返回 `{"rounds","in","out","cache_read","cost","max_in","max_in_slot","last"}`；
    没有任何 AI 轮次时 rounds=0、其余为 0/空（**不返回 None**，调用方直接渲染）。
    脏值口径与 `ai_usage_totals` 一致：`bool` 不算数值，数值字符串照收，
    其余退化成 0；`cost` 累加后保留 4 位小数。
    """
    def _n(v):
        if isinstance(v, bool):
            return 0
        if isinstance(v, (int, float)):
            return v
        if isinstance(v, str):
            try:
                return float(v)
            except ValueError:
                return 0
        return 0
    out = {"rounds": 0, "in": 0, "out": 0, "cache_read": 0, "cost": 0.0,
           "max_in": 0, "max_in_slot": "", "last": ""}
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        if day and not str(r.get("t", "")).startswith(day):
            continue
        if not any(k in r for k in ("ai_in", "ai_out", "ai_cache_read", "ai_cost")):
            continue          # 没有用量 = 这一轮没调用 AI（模板轮/失败轮）
        _in = int(_n(r.get("ai_in")))
        out["rounds"] += 1
        out["in"] += _in
        out["out"] += int(_n(r.get("ai_out")))
        out["cache_read"] += int(_n(r.get("ai_cache_read")))
        out["cost"] += float(_n(r.get("ai_cost")))
        if _in >= out["max_in"]:
            out["max_in"] = _in
            out["max_in_slot"] = str(r.get("slot") or r.get("t", "")[11:16])
        out["last"] = str(r.get("t", ""))[11:16] or out["last"]
    out["cost"] = round(out["cost"], 4)
    return out


def ai_usage_totals(u):
    """`usage` dict → `(输入, 输出, 缓存读, 缓存写, 成本)`，脏值一律退化成 0。

    成本是 **CLI 自报的估算**（`total_cost_usd`，按它自己的价目表）：
    `[实测]` 2026-12-28 本地真调用一句"只回复 OK"的全新会话 ——
    输入 **38266** token / 输出 56 / 缓存读 192，CLI 报 $0.386，
    而系统提示本身就占了绝大部分输入（所以"每轮多少输入"主要是这份固定开销，
    会话 resume 后表现为缓存读）。接网关模型时实际计价另算，别拿它当账单。

    上游给的是 int / float / 字符串数字 / None 都可能（不同版本字段不齐），
    而这里的结果要进 runs.jsonl 与日志，必须是干净数值 —— 但**不能**因为
    一个脏字段就抛异常把整轮埋点弄没。
    """
    def _n(*keys):
        if not isinstance(u, dict):
            return 0
        for _k in keys:
            _v = u.get(_k)
            if isinstance(_v, bool) or _v is None:
                continue
            if isinstance(_v, (int, float)):
                return int(_v)
            try:
                return int(float(str(_v).strip()))
            except (TypeError, ValueError):
                continue
        return 0
    _cost = 0.0
    if isinstance(u, dict):
        _c = u.get("total_cost_usd")
        if isinstance(_c, (int, float)) and not isinstance(_c, bool):
            _cost = float(_c)
    return (_n("input_tokens"),
            _n("output_tokens"),
            _n("cache_read_input_tokens"),
            _n("cache_creation_input_tokens"),
            _cost)


# 会话轮换上限（2026-12-30，调研稿 docs/process/2026-12-30-ai-session-optimization-research.md）。
# ⚠️ 依据 [实测]：简报轮全天 resume 一个会话，历史重放按未缓存输入全价计费
#   （12-30：ai_in 19,754→303,212、单轮 $0.40→$1.59、日 $11.04）。网关缓存
#   TTL ≤10min 且 `ENABLE_PROMPT_CACHING_1H` 无效果（12-30 双组探针互证），
#   保缓存救不了长会话 → 上一 AI 轮输入到达上限，本轮由桥开新会话。
#   80k = 单轮成本封顶 ~$0.65（拟合入价 $4.88/M + 基数 19.7k）。
#   热停：config.json `"ai_fresh_session_in": 0`（回到全天一会话）。
AI_FRESH_IN_DEFAULT = 80_000


def ai_fresh_threshold():
    """轮换上限。`conf/config.json` 的 `ai_fresh_session_in` 可覆盖；
    文件缺失取默认；值坏（非整数/布尔）取默认并留日志——**0 与负数是合法
    停用值**，不能和坏值混在同一分支里静默吞掉。"""
    _v = None
    try:
        import json as _json
        with open(p_conf("config.json"), encoding="utf-8") as f:
            _c = _json.load(f)
        if not isinstance(_c, dict):
            log(f"轮换上限：config.json 顶层不是对象（{type(_c).__name__}），"
                f"取默认 {AI_FRESH_IN_DEFAULT}")
            return AI_FRESH_IN_DEFAULT
        if "ai_fresh_session_in" not in _c:
            # 缺键=按默认运行，是合法配置态（12-31 实测：缺键走坏值分支，
            # 每轮刷两行「非法值 None」，把真坏值淹在噪音里）。
            return AI_FRESH_IN_DEFAULT
        _v = _c["ai_fresh_session_in"]
    except FileNotFoundError:
        return AI_FRESH_IN_DEFAULT
    except Exception as e:
        log(f"config.json 读取失败，轮换上限取默认 {AI_FRESH_IN_DEFAULT}: {e}")
        return AI_FRESH_IN_DEFAULT
    if isinstance(_v, bool):
        return AI_FRESH_IN_DEFAULT
    try:
        return int(_v)
    except (TypeError, ValueError):
        log(f"ai_fresh_session_in 非法值 {_v!r}，取默认 {AI_FRESH_IN_DEFAULT}")
        return AI_FRESH_IN_DEFAULT


def ai_prev_ai_in(day=None):
    """今天**最近一条带用量轮次**的 ai_in；没有（当天首轮/文件坏/脏值）返回 0。"""
    _day = day or time.strftime("%Y-%m-%d")
    try:
        import runlog as _RL
        rows = _RL.read(_RL.RUNS)
    except Exception:
        return 0
    for r in reversed(rows or []):
        if not isinstance(r, dict):
            continue
        if not str(r.get("t", "")).startswith(_day):
            continue
        _v = r.get("ai_in")
        if _v is None or isinstance(_v, bool):
            continue
        try:
            return max(int(float(str(_v).strip())), 0)
        except (TypeError, ValueError):
            continue
    return 0


def ai_rotate_due(prev_in=None, cap=None):
    """本轮首个 AI 调用是否该开新会话。判界单源（argv 与 prompt digest 共用）。"""
    if cap is None:
        cap = ai_fresh_threshold()
    if cap <= 0:
        return False
    if prev_in is None:
        prev_in = ai_prev_ai_in()
    return prev_in >= cap


def ai_fresh_args(round_first=True, due=None):
    """给 SDK 桥的 `--fresh-session` 参数。
    ⚠️ 只给**本轮首个**调用：重写/重试必须续上本轮刚开的新会话，
    否则重写看不到上一版正文（extra 里的「上一版被拦截」反馈会指空）。
    `due` 仅供守卫/自检以确定性输入复算判界（生产不传）。"""
    if not round_first:
        return []
    if due is None:
        due = ai_rotate_due()
    return ["--fresh-session"] if due else []


def ai_rotation_health(rows, cap=None, overshoot=60_000):
    """轮换有效性验收（2026-12-31，供自检与面板）。(status, detail)。

    status ∈ none / ok / fail。判据全部来自 12-30 实测口径：
      · fail①：当天 max_in > cap+overshoot —— 轮换没压住上限
        （overshoot 默认 60k：轮内增速 ~26k + 12-30 实测重写轮单轮跳 +46.5k，
        取两者上界的余量，避免正常日误报）。
      · fail②：当天已出现带 ai_rot 字段的轮次（新版在跑）、max_in 越过
        cap 却没有任何 True 留痕 —— 判界或接线坏了（12-31 缺陷同款：
        留痕丢了比不轮换更难查）。
      · 升级日过渡：越阈但当天**零条** ai_rot 字段（旧版本轮次）→ 不判 fail，
        接受并写明——否则上线当天自检必假红（12-31 定稿修正）。
      · none：当天还没有 AI 轮。
    """
    if cap is None:
        cap = ai_fresh_threshold()
    if cap <= 0:
        return ("ok", f"轮换已停用（cap={cap}），不做有效性判定")
    _mx, _rot, _n, _marked = 0, 0, 0, 0
    for r in rows or []:
        if not isinstance(r, dict) or "ai_in" not in r:
            continue
        try:
            _v = int(float(str(r.get("ai_in")).strip()))
        except (TypeError, ValueError):
            continue
        _n += 1
        if _v > _mx:
            _mx = _v
        if "ai_rot" in r:
            _marked += 1
        if r.get("ai_rot"):
            _rot += 1
    if not _n:
        return ("none", "今日尚无 AI 轮")
    if _mx > cap + overshoot:
        return ("fail", f"max_in {_mx} 超上限 {_cap_note(cap, overshoot)} —— 轮换未压住膨胀")
    if _mx > cap and _marked and not _rot:
        return ("fail", f"max_in {_mx} 已越过阈值 {cap} 但留痕轮中无一次轮换 —— 判界或接线失效")
    if _mx > cap and not _marked:
        return ("ok", f"{_n} 轮 · max_in {_mx} 越阈但当日无 ai_rot 字段（升级日过渡，接受）")
    return ("ok", f"{_n} 轮 · max_in {_mx} · 轮转 {_rot}/{_marked} 次标记")


def _cap_note(cap, overshoot):
    return f"{cap}+{overshoot}"


def holiday_expiry_status(today=None, warn_days=120):
    """节假日表覆盖临期检查（2026-12-31）。(ok, detail)。

    表覆盖到期后 is_trading_day 会把休市日当交易日空跑整年且**零告警**
    （12-31 调研认定的一次性预防项）。取 A股表与港股表覆盖终点的较早者
    作为约束——任一表先到期，对应市场就开始误判。今天早于表首也报
    （表被误删空/年份写错时同样静默失效）。"""
    _d = today or datetime.date.today()
    _a = max(HOLIDAYS, default="")
    _h = max(HK_HOLIDAYS, default="")
    if not _a or not _h:
        return (False, f"表为空 A股={_a!r} 港股={_h!r}")
    _end = min(_a, _h)
    try:
        _ed = datetime.date.fromisoformat(_end)
    except ValueError:
        return (False, f"表尾日期无法解析: {_end!r}")
    _left = (_ed - _d).days
    if _left < 0:
        return (False, f"节假日表已过期（表尾 {_end}，今天 {_d.isoformat()}）")
    if _left < warn_days:
        return (False, f"节假日表临期：仅剩 {_left} 天（表尾 {_end}），需按官方公告扩充下一年")
    return (True, f"表尾 {_end}（剩 {_left} 天）")



def ai_extract_text(raw: str) -> str:
    """从 claude CLI stdout 取出**正文**文本。

    AI_OUTPUT_MODE 两态各自的收口（口径只在这一处维护，两个调用点
    analyze._invoke / selfcheck AI 冒烟都走这里）：

      · text 模式：CLI 退化 / 部分输出时 stdout 可能混入
        `[claude-code:unrecognized_model]…` 之类的自报行，**只剥 stderr
        同款标记行**，其余原样返回 —— 注意不能在这里先跑 fence/think
        两层剥离，那会打乱 analyze._invoke 既定的 ①fence→②think→③meta→
        ④preamble 顺序（顺序是带实测依据的硬约定，见那边的注释）。
      · stream-json：逐行 JSONL，拼接 `type=assistant` 事件里
        `message.content[].type=="text"` 的文本。[实测] 与 text 模式的
        同 prompt 产物对齐（assistant 分段拼接 == text 单块）；
        错误形态走 `result` 事件：`is_error=true` 时取 `result` 字段
        （形如 `API Error: 503 …`），让上层 safe()/熔断按正文判。
        解析失败/非 JSON 行一律跳过 —— 宁可少剥一层，绝不把 JSONL
        事件流当正文推给闸门。
      · ⚠️ **流式中断的兜底**（2026-10-27 加，见下）：没有任何完整
        `assistant` 正文块时，退回累积 `text_delta` 的分片文本。

    ⚠️⚠️ **为什么需要 delta 兜底**（2026-10-27 实测坐实）：
    带 `--include-partial-messages` 时正文是**逐 delta 流出来的**，完整
    `assistant` 事件要等该文本块 `content_block_stop` 之后才发。调用被
    中途终止（总时长闸门 / idle 闸门 / SIGKILL）时，正文全在 `text_delta`
    里、`assistant` 事件从未出现 —— 原先只认 `assistant`，抽取结果恒空。
    `[实测]` 2026-10-27 生产 10:14 那轮：进程跑到 241s（一直在正常产出，
    否则 150s 的首字节闸门先开）被总时长闸门掐停，日志报「已保留部分产出」
    却紧接着报「无任何产出」并把归因指向网关 —— 两条自相矛盾，真因是
    **正文被抽取链丢了**，害得 `ai_analyze` 误写 10 分钟 AI 熔断。
    delta 兜底只在**没有完整块**时生效（有完整块就用完整块，否则两者
    叠加会把正文翻倍）。

    ⚠️ 非 str 照原样返回（与 _strip_meta/_strip_think 的旧实现对齐：
    这是纯函数，自检会直接拿 123 之类当参数打探）。
    """
    if not isinstance(raw, str):
        return raw
    if ai_output_mode() != "stream-json":
        _out = []
        for _ln in raw.split("\n"):
            if _ln.startswith("[claude-code:"):
                continue
            _out.append(_ln)
        return "\n".join(_out)
    _chunks: list[str] = []
    # ⚠⚠ 2026-11-07（复核 F12）：`_deltas` 要记下**它们落在哪一块**。
    # 原实现把所有 delta 合成一个平铺序列，只要 `_chunks` 非空就
    # **整体忽略** delta（`if _chunks: return ...`）。于是：
    #     assistant 块 0 完整输出「第一句」
    #     content_block_start(index=1) + text_delta「第二句」
    #     （进程此时被杀 / 输出被截，没有 assistant 块 1）
    #   -> 只得到「第一句」，第二句已经流出来了却**被丢掉**。
    # 而「截断时保留已产出正文」正是这个函数的契约。
    # 修法：按 `index` 分组；对应完整块已到位的组去重（它已在 `_chunks`
    # 里），尚未完成的组按原顺序补在尾部。缺 `index` 的旧式事件归组 0，与改前行为一致。
    _deltas: list[str] = []
    _deltas_by_idx: dict[int, list[str]] = {}
    _res_err: str | None = None
    _res_ok: str | None = None          # 成功 result 事件里的正文（2026-12-03）
    for _ln in raw.split("\n"):
        _ln = _ln.strip()
        if not _ln.startswith("{"):
            continue
        try:
            _d = json.loads(_ln)
        except Exception:
            continue
        if not isinstance(_d, dict):
            continue
        _ty = _d.get("type")
        if _ty == "assistant":
            # ⚠️ `message` 必须是 dict 才取 content（2026-10-25 审查实测）：
            # 原先写 `(_d.get("message") or {}).get("content")`，当 message
            # 是字符串（畸形/降级事件）时 `.get` 不存在 → AttributeError
            # 抛出，与 docstring「解析失败一律跳过」矛盾，且会被 analyze
            # 外层 except 吞成"AI 异常"，整轮产出丢弃。
            _msg = _d.get("message")
            _content = _msg.get("content") if isinstance(_msg, dict) else None
            for _b in (_content or []):
                if (isinstance(_b, dict) and _b.get("type") == "text"
                        and isinstance(_b.get("text"), str)
                        and _b["text"].strip()):
                    _chunks.append(_b["text"])
            # ⚠⚠ 2026-11-07（F12 修正）：**完整块到达时丢弃之前累积的 delta**。
            # JSONL 是时序流：落在完整块**之前**的 delta，就是同一块的
            # 早期分片，它的最终形态已由该完整块给出 —— 不该再补，
            # 否则正文翻倍（`[\u5b9e测]` 自检探针：delta「甲」+完整块「乙」 → 旧逻辑得「乙甲」）。
            # 落在完整块**之后**的 delta 才是后续尾部块，那才是 F12 要救的那部分。
            # 用时序判据而不是"内容是否被包含"：后者对“字面相同但确实是新块”
            # 的情形会误判，而时序是硬事实。
            _deltas_by_idx.clear()
        elif _ty == "stream_event":
            # 流式分片兜底（2026-10-27）：累积 text_delta 的正文。
            # 只在最后没有完整 assistant 块时才用它（见 docstring）。
            # 只认 `text_delta` —— `thinking_delta` 是推理过程，绝不能
            # 混进正文（否则会把模型的思考推给读者）。
            _ev = _d.get("event")
            if isinstance(_ev, dict) and _ev.get("type") == "content_block_delta":
                _dl = _ev.get("delta")
                if (isinstance(_dl, dict) and _dl.get("type") == "text_delta"
                        and isinstance(_dl.get("text"), str)):
                    _deltas.append(_dl["text"])
                    _di = _ev.get("index")
                    if not isinstance(_di, int) or isinstance(_di, bool):
                        _di = 0
                    _deltas_by_idx.setdefault(_di, []).append(_dl["text"])
        elif _ty == "result":
            _r = _d.get("result")
            if isinstance(_r, str) and _r.strip():
                if _d.get("is_error"):
                    # ⚠️ 2026-12-03（Codex P2-5）：错误正文只有 `API Error`
                    # 前缀时才被 `ai_is_error_text` 认出。真实渠道可能返回
                    # `Error: insufficient quota…` 等其它前缀 —— 统一补上
                    # 前缀，避免错误串被当正文并清掉熔断。
                    _res_err = (_r if _r.lstrip().startswith(AI_ERROR_PREFIX)
                                else AI_ERROR_PREFIX + ": " + _r)
                else:
                    # 2026-12-03（Codex P2-6）：CLI 降级/改版可能只给
                    # result 而不发 assistant 块；此时 result 就是正文。
                    _res_ok = _r
    # ⚠️ 已产出的正文**优先于**错误文本（2026-10-25 审查实测）：
    # 原先 `if _res_err: return _res_err` 会丢掉 assistant 事件里已经拿到的
    # 完整正文 —— 实测 `{"type":"assistant",…"正常正文内容"}` +
    # `{"type":"result","is_error":true,"result":"API Error: 503"}` 只返回
    # 错误串。那正是"模型已写完、收尾时报错"的常见形态（CLI 侧网络抖动），
    # 丢掉等于白跑一整轮 AI 调用。
    if _chunks:
        # ⚠️ 完整块优先，但**尾部尚未完成的块要接上**（F12）。
        # 一个块到底完成了没有，只靠序号是测不准的（块 0 有完整块、
        # 块 1 只有 delta 是最常见的形态）。原实现直接用 `_chunks`
        # 的**数量**去对应，而两边都还没有比块更可靠的耦合信息。
        # 因此取**安全边**：只要某块有 delta 且**它的正文尾部
        # 不是已收完块的尾部**，就把它补上。实现上用一个简单判据：
        # 已完成块的尾部必然是各块文本的**连接**；若连接结果以某组 delta
        # 作为后缀，说明该组已在其中，不重复追加。
        _done = "".join(_chunks)
        # ⚠⚠ 2026-11-07（复核）：**不要再用「内容是否被包含」去重**。
        # 时序判据（上面完整块到达时 `_deltas_by_idx.clear()`）已经处理了
        # 「同一块的早期分片」 —— 剩下的组**必然落在最后一个完整块之后**，
        # 那就是真实的尾部块，应该无条件补上。
        # `[实测]` 却保留了 `in`/`endswith` 两条「安全边」，把真实内容当重复丢掉：
        #   assist("半导体走强，建议观望") + delta("观望", 1)  -> 丢「观望」
        #   assist("指数收红 3%")          + delta("3%", 1)    -> 丢「3%」
        # 尾部块是短数字/单位时命中率很高（正是 F12 要救的那类）。
        _tail_parts: list[str] = []
        for _i5 in _deltas_by_idx:          # 按**到达顺序**，不按 index 排序
            _grp = "".join(_deltas_by_idx[_i5])
            if not _grp or not _grp.strip():
                continue
            # 唯一保留的去重判据：**该组与已完成部分完全相等**。
            # 这种情形意味着 delta 把整段正文又流了一遍，几乎不可能是
            # 真实新内容；而 `_grp in _done` / `endswith` 两条会把**真实的短尾部块**
            # 当重复丢掉（`[实测]` delta("观望") / delta("3%") / delta("走弱")）。
            # 两边都盖不到的情形取**保留** —— 与 F12 的契约一致（截断时
            # 保留已产出正文优先于防重复）。
            if _grp == _done:
                continue
            _tail_parts.append(_grp)
        if _tail_parts:
            return _done + "".join(_tail_parts)
        return _done
    # ⚠️ 无完整块 → 用 delta 分片（2026-10-27）。顺序在 `_res_err` **之前**：
    # 被中途终止的轮次若同时有 is_error 的 result（SIGTERM 后 CLI 可能补一个
    # 错误 result），正文分片仍比那句错误串有用得多 —— 与上面"正文优先于
    # 错误文本"同一条原则。
    if _deltas:
        _joined = "".join(_deltas)
        if _joined.strip():
            return _joined
    return _res_err or _res_ok or ""


# `result.is_error` 的错误正文**形如** `API Error: 503 …`（CLI 固定前缀）。
# 供调用方区分"真产出"与"错误透传"：`ai_extract_text` 在**没有任何正文块**
# 时会把该错误串原样返回（保诊断信息），调用方若不区分就会
# `if out: ai_fail_clear()` 把熔断清掉 —— 上游持续 503 时熔断永远不触发，
# 每轮照烧 AI 调用（2026-10-25 审查实测该路径）。
AI_ERROR_PREFIX = "API Error"


def ai_is_error_text(t) -> bool:
    """`ai_extract_text` 的返回值是否是 is_error 的错误透传（而非真正文）。"""
    return isinstance(t, str) and t.lstrip().startswith(AI_ERROR_PREFIX)


# CLI 的「模型目录自报」噪声 vs **真·模型名拒绝**（2026-12-23）。
#
# `[实测]` 2026-12-22 在 2.1.335 上逐请求落盘（假网关 + 生产同款 env）：
# 每开一个会话，CLI 都会为**生成会话标题**的那次小模型调用打一行
#     [claude-code:unrecognized_model] {"model":"deepseek-v4.1-flash","query_source":"generate_session_title"}
# 而**主链路发出去的 model 仍是 `deepseek-v4.1-flash`**（网关 `/v1/models`
# 里就有这个名字，HTTP 200）—— 所以这行不是"网关拒绝了这个模型"。
# 更要紧的是 CLI 按「模型名 + 进程」去重（`unrecognized-model-signal:<name>`）：
# 标题调用先抢到名额，主调用就算真被拒也**不会再打一行**，两者在 stderr 里
# 长得一模一样。
#
# 后果（`[实测]` 2026-12-23 09:23 生产）：那次调用只是 150s 没吐正文，日志却写成
# 「模型名被网关拒绝（unrecognized_model）后仍未产出 —— CLI 回退默认模型也没能
# 救回」，排查方向被带偏到模型配置/网关渠道。
_CLI_MODEL_MARKER = "[claude-code:unrecognized_model]"


def strip_cli_title_model_markers(text):
    """剥掉「标题小模型调用」那条 `unrecognized_model` 自报**片段**。

    其它来源（`query_source` 不是 `generate_session_title`）的同名标记
    **原样保留** —— 那才是 2026-10-21 建立这套归因时针对的真拒绝形态。
    ⚠️ 按**标记片段**删，不按整行删：一条 stderr 行里可能同时带着
    `[first-byte-gate …]` 这类闸门标签（首字节闸门触发时 marketlib 会把标签
    拼在 stderr 最前），整行删会把标签一起吃掉、归因反而更错（写这版时
    实测踩到：删整行 → `_stall_kind` 从 first-byte 退化成 idle）。
    片段边界 = 到行尾或到下一条同名标记（先到为准）。
    非 str / 不含标记时原样返回（纯函数，自检会拿怪值打探）。
    """
    if not isinstance(text, str) or _CLI_MODEL_MARKER not in text:
        return text
    if "generate_session_title" not in text:
        return text
    _out = []
    _pos = 0
    while True:
        _j = text.find(_CLI_MODEL_MARKER, _pos)
        if _j < 0:
            _out.append(text[_pos:])
            break
        _e = len(text)
        _eol = text.find("\n", _j)
        if _eol >= 0:
            _e = _eol
        _nxt = text.find(_CLI_MODEL_MARKER, _j + 1)
        if 0 <= _nxt < _e:
            _e = _nxt
        _out.append(text[_pos:_j])
        if "generate_session_title" not in text[_j:_e]:
            _out.append(text[_j:_e])       # 真拒绝标记 → 留
        _pos = _e
    return "".join(_out)


def has_model_reject_marker(text):
    """剥掉标题噪声之后，stderr 里是否仍有模型名拒绝标记。"""
    _t = strip_cli_title_model_markers(text or "")
    return "unrecognized_model" in _t


def run_with_idle_watchdog(args, idle_limit=None, first_byte_limit=None,
                           total_limit=None, stdin_text=None, **kw):
    """跑子进程，**不设总时长上限**；只在连续 idle_limit 秒无输出时终止。

    与 `subprocess.run(timeout=N)` 的区别：后者卡的是**总时长**，
    一个跑了 901 秒、期间一直有输出的正常进程会被杀掉并丢弃全部结果。
    这里卡的是**空闲时长** —— 有输出就重置计时器。

    ⚠️ `total_limit`（2026-10-26 加）：可选的**总时长**硬闸门，与 idle 闸门
    并存。语义与上面那段"不要固定超时"**不冲突**，因为二者后果不同：
      · 旧 `subprocess.run(timeout=)` 被杀时**缓冲区连同结果一起丢**；
      · 本函数被杀时 stdout/stderr 的已读内容**完整保留**并返回
        （见末尾 `_dec(b"".join(bufs[1]))`），调用方 `ai_analyze` 的
        超时分支会把它当"部分产出"继续走闸门 —— 内容不白跑。
    所以 total_limit 的代价从"白跑 15 分钟"降到"可能拿到半截正文"，
    而收益是**单轮耗时上界**：一轮超过调度间隔（300s）就会吞掉后续触发
    （launchd 不并发同一 job），2026-10-26 实测一天吞掉 11 次。
    默认 None = 维持原语义（无限等待），只有显式传入才生效。

    实现：用 Popen + 两条线程分别读 stdout/stderr 到内存，主线程轮询
    "最后一次收到输出的时刻"。stdout/stderr 都读到内存（不是 PIPE 直读），
    避免管道写满导致子进程阻塞（AI 输出可达数百 KB）。

    ⚠️ `stdin_text`（2026-11-05 加，P1 安全）：非 None 时把该文本写进子进程
    stdin（**后台线程**写，prompt 可能超过管道缓冲，主线程阻塞写会卡住
    看门狗轮询），用于让 claude CLI 从 stdin 取 prompt 而不是 argv
    （argv 对同机其他用户 `ps` 可见）。传了就**覆盖** `kw["stdin"]`。

    返回 (returncode, stdout_text, stderr_text, timed_out)。
    任何异常都不抛 —— 调用方按"AI 不可用"处理即可。
    """
    import threading
    if idle_limit is None:
        idle_limit = AI_IDLE_LIMIT
    if first_byte_limit is None:
        first_byte_limit = AI_FIRST_BYTE_LIMIT
    if stdin_text is not None:
        kw["stdin"] = subprocess.PIPE
    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, **kw)
    except Exception as e:
        return (None, "", f"Popen 失败: {e}", False)
    if stdin_text is not None:
        def _feed():
            try:
                proc.stdin.write(stdin_text.encode("utf-8"))
                proc.stdin.close()
            except Exception:
                pass            # 子进程早退/管道已关：由正常返回路径暴露
        threading.Thread(target=_feed, daemon=True).start()
    bufs = {1: [], 2: []}
    # ⚠️ 这条调用是不是 stream-json 形态 —— 首字节闸门的判据按它分流
    # （字节 vs 正文事件，见 _AI_CONTENT_MARK）。按 **argv 逐 token** 判
    # `--output-format stream-json`，不看 AI_OUTPUT_MODE 常量：prompt 本身
    # 也是 argv 的一员，整串模糊匹配会被 prompt 正文骗到；精确 token 对
    # 才与 CLI 的真实解析口径一致。
    _args_s = [str(a) for a in (args or [])]
    _want_stream = any(_args_s[i] == "--output-format"
                       and i + 1 < len(_args_s)
                       and _args_s[i + 1] == "stream-json"
                       for i in range(len(_args_s)))
    # 正文事件首次到达的时刻（stream-json 形态专用）；None = 还没出正文。
    # ⚠️ 必须显式标注 list[float | None]（同 _reject_ts：裸 [None] 推断成
    # list[None]，写 float 时 basedpyright 报 reportCallIssue）。
    _content_ts: list[float | None] = [None]
    # **真正文**（text_delta / text block）首次到达；与 _content_ts 分开记：
    # thinking 流会让 _content_ts 有值（首字节闸门解除），但不能解除下面的
    # 「零正文」硬闸门。见 `_ai_stream_kind` 的说明。
    _text_ts: list[float | None] = [None]
    # ⚠️⚠️ 2026-11-24（P1）：**增量**扫描器替代"每块重扫全量"。
    # 见 `_StreamScanner` 的注释 —— 原实现是 O(N²)，12.4MB 的流要烧掉
    # 几分钟纯 CPU，而 pump 是子进程 stdout 的唯一读者，它一忙管道就填满、
    # 模型输出跟着被憋住。这里换成只扫新完成的行。
    _scan = [_StreamScanner() if _want_stream else None]
    # ⚠️ 2026-11-24：原 pump 里还有个 `_saw_think = [False]`，在 thinking
    # 分支被置 True、正文分支置 False —— 但**全仓库没有任何地方读它**。
    # 写而不读的死状态会让后来者以为"思考流有专门的处置"，实际没有。
    # 删掉。（判断思考流类型的能力由 `_StreamScanner.kind` 承担。）
    # ⚠️ 必须用单调钟（2026-10-15 组合场景复核）：macOS 睡眠期间
    # time.time() 照走而子进程被一起挂起 —— 死机/合盖恢复后墙钟 idle
    # 一瞬间超过 AI_IDLE_LIMIT，把"睡眠"误判成"AI 卡死"，杀掉本来
    # 正常的调用退回兜底模板。monotonic() 不含睡眠时间，恢复后 idle
    # 从挂起前的时刻继续计。
    last = [time.monotonic()]
    # 模型名被拒的时刻（见 `_pump` 与主循环的"首字节参考点"）；None = 未出现。
    # ⚠️ 必须显式标注 list[float | None]：裸 `[None]` 会被推断成 list[None]，
    # 写 float 时 basedpyright 报 reportCallIssue（2026-10-21 实测）。
    _reject_ts: list[float | None] = [None]

    def _pump(stream, idx):
        # ⚠️ 必须用 **read1** 而不是 read(4096)。
        # `read(n)` 在管道上会**阻塞到读满 n 字节或 EOF** —— 子进程每秒
        # 输出一行（十几字节）时，read(4096) 一直凑不满，`last[0]` 永不更新，
        # 看门狗把"持续在产出"误判成"卡死"并杀掉它。
        # 实测：子进程每秒 print 一行、共 8 行，idle_limit=3 ——
        #   read(4096)  -> 3.0s 被杀，只拿到 3 行（❌ 误杀正常进程）
        #   read1(...)  -> 8.0s 正常完成（✅）
        # read1 语义是"至少返回一次 read 系统调用的结果"，有数据就返回。
        try:
            while True:
                chunk = stream.read1(65536) if hasattr(stream, "read1") \
                        else stream.read(4096)
                if not chunk:
                    break
                bufs[idx].append(chunk)
                last[0] = time.monotonic()
                # 模型名被拒标记（2026-10-21）：stderr 里出现 CLI 自报的
                # unrecognized_model 时记下**时刻** —— 主循环据此收回
                # stderr 的"活跃"特权、改按 stdout 计首字节（见主循环）。
                # ⚠️ 判**累积缓冲**而不是单块：标记可能被 read1 拆在两块里
                # （`...unrecogn` + `ized_model...`），单块判永远命不中
                # —— 实测拆包进程白等满 idle 才死。缓冲里旧块重复扫的
                # 代价可忽略（stderr 全程通常 < 数 KB）。
                if idx == 2 and _reject_ts[0] is None:
                    if b"unrecognized_model" in b"".join(bufs[2]):
                        # ⚠️ 2026-12-23：命中字样不等于"模型名被拒"——CLI 为
                        # 标题小模型调用每次都自报一行（见上面两个函数）。
                        # 只有剥掉那行之后仍在，才当作真拒绝、才收回 stderr
                        # 的"活跃"特权（否则 150s 就判死，归因也写错）。
                        if has_model_reject_marker(
                                b"".join(bufs[2]).decode("utf-8", "replace")):
                            _reject_ts[0] = time.monotonic()
                # 正文事件首次到达（stream-json 专用）。
                # ⚠️ 2026-11-24：改由 `_StreamScanner` **增量**承接 ——
                # 它自己保留跨块的半行（`_rest`），所以"JSONL 行被 read1
                # 拆在两块里"这个坑仍然被正确处理，但**不再重拼全缓冲**。
                # 原实现的 `b"".join(bufs[1])` + 全量重扫是 O(N²)，
                # 12.4MB 的流派下来是几分钟纯 CPU，而 pump 是子进程 stdout
                # 的唯一读者 —— 详见 `_StreamScanner` 的注释。
                if idx == 1 and _want_stream and _scan[0] is not None:
                    # ⚠️ 只喂**这一块新字节**，绝不重拼全缓冲。
                    _sc = _scan[0]
                    _sc.feed(chunk)
                    if _content_ts[0] is None and _sc.saw_content:
                        _content_ts[0] = time.monotonic()
                    if _sc.kind == "text" and _text_ts[0] is None:
                        _text_ts[0] = _sc._text_at or time.monotonic()
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    ts = [threading.Thread(target=_pump, args=(proc.stdout, 1), daemon=True),
          threading.Thread(target=_pump, args=(proc.stderr, 2), daemon=True)]
    for t in ts:
        t.start()
    timed_out = False
    # ⚠️ 显式初始化：`_fb_only` 在 kill 分支里赋值，循环因进程自行退出而
    # break 时从未赋过 —— 裸引用在 `timed_out` 为假时靠短路侥幸不炸，
    # 但 basedpyright 报 reportPossiblyUnboundVariable（2026-10-21）。
    _fb_only = False
    # 总时长闸门触发标记（2026-10-26）。同样显式初始化：进程自行退出时
    # 从未赋值，裸引用会 reportPossiblyUnboundVariable。
    _total_only = False
    # 无正文闸门触发标记（2026-11-05）。同上。
    _text_only = False
    _t0 = time.monotonic()
    while True:
        if proc.poll() is not None:
            break
        _idle = time.monotonic() - last[0]
        # 双闸门：产出中途停了按 AI_IDLE_LIMIT；一个字节都没来按
        # AI_FIRST_BYTE_LIMIT（更短 —— 挂起时第一字节永远不来，等满
        # idle_limit 只是让「吞掉后续轮次」的窗口多 4 分钟）。
        #
        # ⚠️ 模型名被拒后的**首字节参考点切换**（2026-10-21）：
        # `[实测]` 2026-10-20 13:55 / 10-21 09:20：备用链 glm-5.3-flash
        # 的 CLI 把 `[claude-code:unrecognized_model]` 写进 stderr 后，
        # 要么很快按默认模型产出（09:04 实测 30.7s 成功），要么**一直挂**
        # 到 idle 600s（605s / 360s 两例）。stderr 有字节 → 首字节闸门
        # 天然不触发 → 挂起形态白等 10 分钟。
        # 修法不是"见标记就杀"（会误杀回退后能成功的调用，实测 30.7s 那例
        # 就是带标记成功的），而是：**标记一出现，stderr 不再算"活跃"**，
        # 首字节闸门改按 stdout、从标记时刻起计时。即"再给你一个
        # first_byte_limit 窗口把 stdout 吐出来；吐不出来就判死"。
        # 实测形态对照：回退成功者 stdout 在 ~30s 内到达（120s 窗口有 4 倍
        # 余量）；挂起形态零 stdout（窗口一到立即终止，605s → ~120s）。
        _rt = _reject_ts[0]
        if _want_stream:
            # stream-json 形态：stdout 一启动就有字节（system/init 2.7s 起，
            # 见 _AI_CONTENT_MARKS 注释），"零字节"判据永不成立。改盯**正文
            # 事件**：没出过 assistant/delta/result 且超过 first_byte_limit
            # → 挂起（实测挂起形态 179s 零内容就在这条闸门下被杀，
            # 不再等 idle 600s）。
            # reject 参考点同 text 形态：stderr 被拒后按标记时刻重新起算，
            # 给 CLI 回退留一个完整窗口。
            _fb_ref = max(_t0, _rt) if _rt is not None else _t0
            _first_byte_dead = bool(
                first_byte_limit
                and _content_ts[0] is None
                and time.monotonic() - _fb_ref > first_byte_limit)
        elif _rt is not None:
            _fb_ref = max(_t0, _rt)
            _first_byte_dead = (first_byte_limit
                                and not any(bufs[1])
                                and time.monotonic() - _fb_ref > first_byte_limit)
        else:
            _first_byte_dead = (first_byte_limit
                                and not any(bufs[1]) and not any(bufs[2])
                                and _t0
                                and time.monotonic() - _t0 > first_byte_limit)
        # 无正文闸门（2026-11-05，P1）：首字节（content）闸门解除后，若只有
        # thinking、迟迟没有正文，最多再等 AI_TEXT_WAIT_LIMIT 秒 —— 否则
        # "流一直在动"的纯思考调用在无总时长上限时永不结束（见常量注释）。
        _text_dead = bool(
            _want_stream and _content_ts[0] is not None
            and _text_ts[0] is None
            and time.monotonic() - _content_ts[0] > AI_TEXT_WAIT_LIMIT)
        if _idle > idle_limit or _first_byte_dead or _text_dead:
            timed_out = True
            # 触发来源（2026-10-14 审查 P2）：首字节闸门触发的终止，
            # 此前在 ai_analyze 日志里被硬编码报成
            # 「连续 {AI_IDLE_LIMIT}s=600s 无输出」—— 排查者按 600s 推算
            # 被吞轮数会差 4 分钟。在 stderr 前加来源标记，调用方日志透传。
            _fb_only = (_first_byte_dead and not (_idle > idle_limit))
            _text_only = (_text_dead and not (_idle > idle_limit)
                          and not _first_byte_dead)
            try:
                proc.terminate()
                proc.wait(timeout=AI_KILL_GRACE)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            break
        # 总时长闸门（2026-10-26）：与 idle/首字节闸门并列的第三条终止来源。
        # 判据用**总耗时**而不是 idle —— 这条闸门要治的是"跑得慢但在产出"：
        # 那种进程永远不会触发前两条闸门，却能吃掉后面好几个调度周期。
        # 放在 idle 判据**之后**：同样到点时优先归因给 idle/首字节（信息更具体）。
        if total_limit and time.monotonic() - _t0 > total_limit:
            timed_out = True
            _total_only = True
            try:
                proc.terminate()
                proc.wait(timeout=AI_KILL_GRACE)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            break
        time.sleep(0.5)
    for t in ts:
        t.join(timeout=AI_KILL_GRACE)
    try:
        rc = proc.wait(timeout=AI_KILL_GRACE)
    except Exception:
        rc = None
    _dec = lambda b: b.decode("utf-8", "replace")
    _se = _dec(b"".join(bufs[2]))
    if timed_out and _fb_only and _reject_ts[0] is not None:
        # 模型名被拒后仍未吐出 stdout —— 与普通首字节超时区分开：
        # 排查方向不同（前者查模型配置/网关，后者查通道挂起）。
        _se = (f"[first-byte-gate-after-model-reject {first_byte_limit}s 触发] "
               + _se)
    elif timed_out and _fb_only:
        _se = f"[first-byte-gate {first_byte_limit}s 触发，非 idle 闸门] " + _se
    elif timed_out and _text_only:
        # 无正文闸门（2026-11-05）：模型一直在 thinking、从不吐正文。
        # 与"卡死"（idle）和"慢但产出"（total-limit）都不同：排查方向是
        # prompt 是否诱导了过度推理 / 模型是否进入空转。
        _se = (f"[text-gate {AI_TEXT_WAIT_LIMIT}s 无正文（仅 thinking）"
               f"触发，非 idle 闸门] " + _se)
    elif timed_out and _total_only:
        # 总时长闸门（2026-10-26）：与上面两种区分开。它的语义是"跑得慢但
        # 一直在产出"，不是卡死 —— 排查方向完全不同（查 AI 自身耗时 /
        # prompt 让它反复思考）。
        # ⚠️ 标记里**不能**断言"已保留部分产出"（2026-10-27 修）：本函数
        # 只保证"读到的缓冲区原样返回"，缓冲区是否为空由调用方判断；
        # 原先写死这句，零产出时日志自相矛盾（生产实测「…已保留部分产出，
        # 耗时 241s，且无任何产出」）。
        _se = (f"[total-limit-gate {total_limit}s 触发，非 idle 闸门；"
               f"缓冲区原样返回] " + _se)
    return (rc, _dec(b"".join(bufs[1])), _se, timed_out)


def isnum(v: object) -> TypeIs[int | float]:
    """是否为可用数值。排除 nan/inf/bool。

    全库统一的数值判据 —— 原先各处裸写 isinstance(v,(int,float))，
    会放行 nan（比较永远 False -> 阈值静默漏报）和 bool（True 被当 1）。

    ⚠️ 返回类型标注成 TypeIs 而非 bool，**不是**装饰性改动：
    这个函数是全库唯一的数值闸门（约 200 个调用点），而它的典型用法是
        if not M.isnum(f62) or not M.isnum(f184): continue
        ...
        abs(f62) < threshold(...)          # pyright 认为 f62 可能是 None
    标注成裸 bool 时类型检查器**不会**在通过闸门后收窄类型，于是下游每一个
    `abs(f62)` / `f62 / 1e6` / `f62 >= 0` 都被报成"可能对 None 做运算"
    （实测 reportOptionalOperand 11 条 + reportOperatorIssue 5 条，全部是
    这一处标注缺失造成的假警报，与真实缺陷混在一起，把信号淹掉）。
    TypeIs（PEP 742，Python 3.13+）在**两个分支**都做收窄，语义与运行时
    行为完全一致：isnum 返回 False 时确实不是 int/float。
    """

    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    return v == v and v not in (float("inf"), float("-inf"))


# ---------- 原子文件读写 ----------
def _atomic_write_json(path, obj, indent=None):
    """原子写 JSON：唯一临时名 -> fsync -> os.replace。

    唯一名必须由 mkstemp 生成 —— 曾经用 pid+毫秒，同毫秒并发会撞名，
    先完成的 replace 掉临时文件、后完成的 replace 报 ENOENT（静默丢状态）。
    返回 True/False，调用方按需决定是否记日志。
    """
    d = os.path.dirname(path) or "."
    fd = tmp = None
    try:
        os.makedirs(d, mode=0o700, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix=os.path.basename(path) + ".tmp.")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = None                      # 已交给 with 管理
            json.dump(obj, f, ensure_ascii=False, indent=indent)
            f.flush()
            os.fsync(f.fileno())           # 断电时不留空文件
        os.replace(tmp, path)
        # ⚠️ 必须再 fsync **目录**，rename 本身才是持久的。
        # 上面那次 fsync 只保证"临时文件的内容"落盘；os.replace 改变的是
        # 目录项，而目录项的持久化要单独 fsync 目录。实测（拦截 os.fsync
        # 看 fd 类型）：本函数全程只 fsync 过 FILE，从未 fsync 过 DIR。
        # 后果：断电后 rename 可能未落盘 —— state.json 回退到上一版，
        # fired[] 丢掉最近一轮，下一轮把同一条消息**再推一遍**
        # （与 _commit 落盘失败是同一个失败模式）。
        # best-effort：部分文件系统不支持对目录 fsync，失败不影响写入结果。
        try:
            _dfd = os.open(d, os.O_RDONLY)
            try: os.fsync(_dfd)
            finally: os.close(_dfd)
        except Exception:
            pass
        return True
    except Exception:
        if fd is not None:
            try: os.close(fd)
            except Exception: pass
        if tmp:
            try: os.unlink(tmp)
            except Exception: pass
        return False


def _load_text(path, default=""):
    """读文本；任何异常返回 default。避免 open(...).read() 泄漏句柄。"""
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except Exception:
        return default


def _load_json(path, default=None):
    """读 JSON；任何异常返回 default（文件不存在、半截、编码错）。"""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _open_lockfile(p):
    """以 0o600 打开（必要时创建）锁文件，返回文本文件对象。

    ⚠️ **不能**写 `open(p, "a")` —— 文件不存在时它按 **umask** 创建，
    launchd 下 umask 022 → 文件是 **644**。锁文件虽然为空、不含任何内容，
    但 `-rw-r--r--` 意味着**同机其他本地用户也能 open 它、并 flock 它**
    （flock 只要求一个可用的 fd），足以把 `_reserve` / `_locked_update`
    一起卡住 —— 又一个本地可及的拒绝服务面。
    `os.open` 的 mode 参数**只在创建那一刻**生效，所以必须走它。
    `[实测]` 2026-10-09 权限审计：`cache/{daily,host_stat,}.
    {json,}` 那批 `.lock` 六个里有四个是 644。
    """
    _d = os.path.dirname(p)
    if _d:
        os.makedirs(_d, mode=0o700, exist_ok=True)
    return os.fdopen(
        os.open(p, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600),
        "a", encoding="utf-8")


def _flock_bounded(fd, timeout_s=10.0):
    """`LOCK_EX` 带截止时间：拿到返回 True，超时返回 False。

    ⚠️ 2026-12-03（审查，P2）：裸 `fcntl.flock(fd, LOCK_EX)` **永远不会失败**，
    只会一直等。持锁方若是被 SIGSTOP/调试器挂住、卡在磁盘或网络上的进程，
    本进程就跟着无限期挂死 —— 而这些锁都落在**日志/心跳/统计**这类每轮必经
    的路径上，挂死等于整条链路停摆，且现场没有任何日志（因为它就卡在写日志
    的锁上）。改为 `LOCK_NB` + 短等待，超时由调用方决定降级行为。
    """
    _dl = time.monotonic() + timeout_s
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= _dl:
                return False
            time.sleep(0.05)
        except OSError:
            # 非"被占用"类错误（如底层文件系统不支持 flock）→ 视为未持有，
            # 由调用方走无锁降级；绝不能在这里抛出去拖垮调用链。
            return False


def _locked_update(path, mutate, indent=None):
    """跨进程安全的「读-改-写 JSON」：排他 flock 内**重新读盘** -> mutate -> 原子写。

    `_atomic_write_json` 只保证**单次写**不撕裂，不保证**读-改-写**不丢更新：
    两个进程各自"读全量 -> 内存改 -> 整份写回"时，后写的会覆盖先写的增量
    （lost-update）。`dcache_set`/`RateLimiter._reserve` 都用 flock + 锁内重读
    解决，这里抽成通用 helper 供 dead_hosts / host_stat / host_fail / 日志去重共用。

    `mutate(d)` 就地把改动写进 d；返回 False 表示本次**不写**（如"今天已记过"）。
    返回 True 表示执行了写入。**任何异常都吞掉** —— 这些都是统计/状态文件，
    绝不能拖垮取数主链路。
    """
    try:
        with _open_lockfile(path + ".lock") as lk:
            _held = _flock_bounded(lk)
            if not _held:
                log(f"锁等待超时，转无锁读改写：{os.path.basename(path)}"
                    f"（并发时可能丢更新）", "ERR")
            try:
                d = _load_json(path, None)
                if not isinstance(d, dict):
                    d = {}
                if mutate(d) is False:
                    return False
                # ⚠ 2026-11-11（审查，P2）：**返回真实落盘结果**。
                # `_atomic_write_json` 失败返 False，而这里丢弃返回值、
                # 无条件 `return True` —— 磁盘满 / 权限错误时，调用方
                # 不仅不知道失败，还会把“已持久化”记进内存。
                return bool(_atomic_write_json(path, d, indent=indent))
            finally:
                try:
                    fcntl.flock(lk, fcntl.LOCK_UN)
                except Exception:
                    pass
    except Exception:
        return False


DEAD_HOST_FILE = p_cache("dead_hosts.json")
# 秒。**判死冷却时长**。
#
# ⚠️⚠️ 2026-11-17 从 1800(30min) 改到 300(5min)。原注释写"必须显著大于
# cron 间隔(300s)"，那个取舍在今天被证伪了：
#
# `[实测]` 2026-11-17 上午，东财主机在 09:35~10:05 期间接连被判死，
# 而 **10:15 再测 push2test/push2 全部返回 200**（连续 5 次，0.22s~2.3s），
# 且板块 `90.BK0465`、`f62`/`f184`/`f104`/`f105` 全都正常。
# 也就是说：**不是被风控，是瞬时抖动 + 30 分钟冷却**。
# 代价是那 30 分钟里 12 个关注板块全部 0 数据，播报退化成
# 「板块接口本轮不可用」+ 8 个板块全是昨收 —— 而源其实早就恢复了。
# 一次抖动丢 6 轮，比"每轮重探一次"昂贵得多。
#
# 现在改成 TTL = 5 分钟（= 一个采集周期），并配合**半开探测**
# （见 `_host_dead` 的 half_open 参数）—— 到期后第一轮**只探一次**，
# 成功即整轮恢复，失败则继续等下一轮。这样既不会"每轮都重探已死主机"
# （原注释担心的白烧 curl），又不会把一次抖动放大成 30 分钟盲区。
DEAD_TTL = 300

# ⚠️⚠️ 2026-11-18（按本机实测数据加的指数退避）：
#
# 固定 300s 的代价，在**长期不可用**的主机上会变成纯噪音。本机实测：
#
#     主机            半开探测次数   探测后真的恢复
#     push2test(em_test)    30            0*      ← 一整天都在空探
#     push2                 32            8
#
# (*) em_test 在 11-17 11:01 之后**再没顶上过**，但每 5 分钟仍探一次，
#     于是 watch.log 里整天是「半开探测：push2test … 冷却期已过」。
#     这些行对诊断毫无价值 —— 它说的只是"又试了一次，又失败了"。
#
# 更糟的是**它掩盖了真信号**：11-17 那次事故（TTL 30 分钟导致 6 轮数据盲区）
# 之所以难查，就是因为日志里混着大量同形的空探行。
#
# 修法：**连续失败次数越多，冷却越久**（指数退避，封顶 1 小时）：
#
#     第 1 次判死 → 300s     （5 分钟，与原来一致：瞬时抖动要能快速恢复）
#     第 2 次      → 600s    （10 分钟）
#     第 3 次      → 1200s   （20 分钟）
#     第 4 次及以后 → 3600s   （1 小时，封顶）
#
# 为什么第 1 次不变：绝大多数"死"是瞬时抖动（本机 push2 探测 32 次恢复 8 次
# = 25%），第一次必须保持灵敏。退避只惩罚**反复失败**的主机。
#
# 上限 1 小时而不是更长：站点解封后最多等 1 小时就能被重新启用，
# 不会像 PERMANENTLY_DEAD 那样要人工干预。
_COOL_BASE = DEAD_TTL
_COOL_CAP = 3600

# **永久**封锁的主机：直连与所有兜底都不再尝试。
#
# 与 DEAD_TTL（临时判死、到期重试）的区别：这些主机是**按主机名**被目标
# 站点永久封锁（`curl exit 52`），不是临时故障 —— 重试永远不会成功。
#
# 为什么必须单独列出来：降级链（代理 → firecrawl）加进来之后，一台
# **必然失败**的主机每轮仍会付出「代理请求 + firecrawl 请求」的代价 ——
# `[实测]` 2026-09-29 13:08 那轮为 push2delay 白付 2 次 firecrawl
# （各约 2.3s，且消耗额度），最后必然 502。一小时里 4 次这样的空转。
# 临时判死（DEAD_TTL 30 分钟）挡不住它 —— 到期后又会重来一遍。
#
# ⚠️ 这是**运维开关**，不是代码逻辑：站点解封后需要人工把它从这里删掉。
# 正因为如此，跳过时**仍然记一条日志**（低频率，只记第一次），
# 免得"永远静默"让人以为它一直在正常工作。
#: ⚠️ 2026-12-01：**已解封，从名单里移除**。
#:
#: 原记录（2026-09-29）：push2delay 全端点 rc=52，每轮为它白付代理 + firecrawl
#: 请求，故人工判死。上面那条注释写着「站点解封后需要人工把它从这里删掉」
#: —— 现在正是这个时候。
#:
#: `[实测]` 2026-12-01 10:30：
#:   · `push2`（此前唯一可用的 HTTPS 主机）已**返回 200 但 body 为空**
#:     （连续 4 次请求 0 字节，第 5 次才回一行）—— 这是本文件早就记过的
#:     "网关错误页"形态，实际上等于被封
#:   · `push2delay` 稳定回 `{"rc":0,"data":{"total":496,...}}`
#:   · 两者同一分钟对同一批板块的数值一致：
#:       被动元件 f3 1.42 vs 1.48、f62 8.029 亿 vs 8.044 亿（差值是时间差）
#:     **不是 `push2test` 那种差 30 倍 / 符号相反的假盘**。
#:
#: 后果对比：判死时候选只剩 `push2` 一台，它一封板块就整段消失
#: （2026-12-01 当天日志里 3 次「板块源单独失效」）；
#: 解封后有两台可轮换。
#:
#: 留空集合而不是删掉这个名字：这个开关以后还会用到（站点再次封禁时直接
#: 把名字加回来），保留名字与语义。
PERMANENTLY_DEAD: set[str] = set()

# 主机级熔断阈值：**跨进程滚动窗口**内的失败次数（不是单进程累计）。
# 单进程内 cj() 最多重试 3 次，所以阈值必须按"跨轮累计"来定 ——
# 原值 10 配合进程内字典 = 永不触发。取 6：约两轮（10 分钟）连续失败即熔断。
HOST_FAIL_THRESHOLD = 6

# 配额耗尽哨兵。cj() 用它区分"本地限流"与"主机失败" —— 前者与主机可用性
# 完全无关，绝不能写进主机健康档案（见 _try_hosts）。
#
# ⚠️ 必须是**假值**（falsy）且不能被当 dict 用。
# 原先用裸 `object()`：它是 truthy，于是全库所有 `if d and d.get(...)`
# 的写法都会**穿透**它，直接 AttributeError: 'object' object has no attribute 'get'
# （实测 selfcheck 的快讯/板块列表两项就这样炸掉）。
# 做成 falsy + 任何属性访问都返回哨兵自身，使 `d.get("data")` 这类链式调用
# 静默降级为"无数据"，与原有的 `if d and ...` 守卫天然兼容。
class _RateLimited:
    _instance = None
    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance
    def __bool__(self): return False
    def __repr__(self): return "<RATE_LIMITED>"
    def __getattr__(self, name):
        # 链式取值一律返回自身，最终因 falsy 而短路
        return self
    def __call__(self, *a, **k):
        # 使 `d.get("data")` 这类"取属性后立即调用"的链式写法也能短路
        return self
    def __getitem__(self, k): return self
    def __len__(self): return 0
    def __iter__(self): return iter(())

RATE_LIMITED = _RateLimited()


class _HostCircuit(_RateLimited):
    """**主机熔断**哨兵（2026-11-05 加，P1）——必须与"日配额耗尽"可区分。

    `cj()` 原先两个原因都返回 `RATE_LIMITED`，而 `_try_hosts()` 收到它就
    **放弃全部候选主机**（`return got`）并打「日配额耗尽」——只要有一台
    主机进了 5 分钟熔断冷却，本轮连健康的备用主机都不再尝试，港股/板块
    数据整批缺失。这里给出独立哨兵：`_try_hosts` 只是**跳过这一台、继续
    下一台**。语义与 `RateLimiter.host_open()` 同源（纯查询、无副作用）。
    """
    _instance = None      # ⚠️ 必须自己置 None：否则继承父类的单例实例
    def __repr__(self): return "<HOST_CIRCUIT>"


HOST_CIRCUIT = _HostCircuit()


class _SiteDown(_RateLimited):
    """**站点级不可达**哨兵（2026-12-01 加）。

    与 `HOST_CIRCUIT` 的区别是**粒度**：那个是"这一台主机熔断了，换台试"，
    这个是"整个站点都不通，别试了"。

    `[实测]` 2026-12-01：东财对本机出口实施封禁，`push2` 与 `push2delay`
    **同时**返回 000 空响应（腾讯/新浪/百度全部 200）。此时继续逐台试
    只是把取数预算烧光 —— 而取数预算正是从 AI 的 240s 里扣的，
    那一轮取数 136s / 上限 120s，AI 只剩地板值、退模板兜底。

    做成 falsy 的哨兵（同 `_RateLimited`）：所有 `if d and d.get(...)`
    写法的消费方会自动把它当"无数据"，不需要逐处改判断。
    """
    _instance = None
    def __repr__(self): return "<SITE_DOWN>"


SITE_DOWN = _SiteDown()

#本轮取数是否**走过兜底层**（代理 / firecrawl），按主机记录。
#
# ##为什么需要这个标记
#
# `cj()`的返回契约是「dict或 None」，**不区分**这份数据是直连拿到的
#还是云端兜底拿到的。对绝大多数消费方这是对的（能取到数就行），
#但 `feeds.health()`要回答的是另一个问题：**这个源本身还通不通**。
#
#混为一谈的后果是**主源长期故障被兜底层盖住**：
# `[实测]`2026-11-22 ——本机直连东财 push2/push2his全被远端 RST
# （curl exit52，HTTP/HTTPS皆然），而 `health()["eastmoney"]`报 ✅，
#唯一原因是 `cj()`判死后经 firecrawl云端兜底把数据拿了回来。
#同一小时内 firecrawl进入冷却后，同一条 health立刻变 ❌ ——
# **同一台主机、同一天，结论随云端额度摇摆**，而它本该反映"源"的状态。
#
#危害是双层的：
#①兜底额度被耗尽时故障**同时爆发**（主源早坏了，只是没人知道）；
#②自检的 `[数据源]`段长期报绿，运维失去"该换源了"的信号。
#
# ##契约
#
# ·只在 `cj()`里写，**不影响任何返回值语义**（纯旁路标记）；
# ·`_fb_used(host)`返回「刚才这次取数是否走了兜底」，不清零 ——
#调用方自己决定何时 `_fb_clear()`，避免两次调用互相擦除；
# ·失败静默：标记是诊断用的，绝不能因为它让取数挂掉。
_FB_USED: set = set()


def _fb_mark(host):
    """记录 host的这次成功**来自兜底层**（代理/firecrawl）。"""
    try:
        if host:
            _FB_USED.add(host)
    except Exception:
        pass


def _fb_used(host):
    """host自上次 `_fb_clear()`起是否成功走过兜底层。"""
    try:
        return bool(host) and host in _FB_USED
    except Exception:
        return False


def _fb_clear():
    """清空兜底标记（`health()`每次探测前调用，保证读的是本轮结果）。"""
    try:
        _FB_USED.clear()
    except Exception:
        pass


# 半开探测的进程内去重：同一轮里同一台主机只允许一次"试探"，
# 避免一次取数（21 个标的）对同一台刚到期的主机连发 21 个探针包。
_HALF_OPEN_TRIED = set()


# ---------------------------------------------------------------------------
# 站点级连击（2026-12-01 加）
# ---------------------------------------------------------------------------
# 主机级熔断（`_host_dead`）是**按主机**计的，缺一个更粗的判断：
# 整个站点都不可达时，两台主机轮流失败会让每一页都重新试一遍。
#
# `[实测]` 2026-12-01 09:55–11:10：东财对本站 IP 实施了封禁 ——
# `push2` 与 `push2delay` **同时**返回 `000`（空响应），而腾讯/新浪/百度
# 全部 200。那一轮 `clist` 要翻 5~8 页、每页试 2 台主机 + firecrawl 兜底，
# 取数耗时 136s（自身上限 120s），AI 只剩地板值 —— 而**这些请求注定失败**。
#
# 判据：同一站点域名下，**不同主机**在短窗口内都失败到阈值，就认为
# "这不是某台主机的问题，是站点/出口的问题"，本进程内直接短路该站点的
# 后续请求（不再逐台试、不再走 firecrawl 兜底）。
#
# ⚠️ 这里刻意**不落盘**、只在进程内有效：
#   · 进程级最短命，进程一退就忘了 —— 下一轮（新进程）重新试，自愈及时
#   · 落盘会让一次瞬时封禁变成跨进程的长时间盲区（`DEAD_TTL` 那次教训）
#   · 代价上限是"本次进程内该站点数据缺失"，而它本来就取不到
#: {站点+协议: {"hosts": {失败过的主机: 次数}, "total": 总失败次数}}
#:
#: ⚠️ 2026-12-03：键由「站点」扩为「协议://站点」（见 `_site_key`）。
#: TUN/透明代理宿主机上 HTTPS 与 HTTP 的连通性可以完全相反，用同一个桶
#: 会让一方的失败误杀另一方。
#:
#: ⚠️ 2026-12-01 修订：原先只记 total 一个数，判据是"总失败 >= 4"。
#: 但生产上失败的 `cj()` 调用 99% 走的是"主机判死 -> 直接 _fallback_get"
#: 快路径，根本不进重试循环 —— 于是 `_site_strike` 几乎永远不被调用，
#: 站点级短路在一整天的东财封禁里**一次都没触发**（实测日志 0 条）。
#: 改成判死早退也累计，且判定用"**至少 2 台不同主机**都失败"：
#: 单台判死是主机级问题（主机熔断管），不该连累同站其它主机；
#: 两台都失败才是"站点/出口不可达"的强信号（今天两台同时 000）。
_SITE_STRIKES: dict[str, dict] = {}
#: 需要至少几台**不同**主机失败才判定站点不可达。取 2：一台失败的场景
#: 由主机级熔断负责，这里不管；两台 = 排除单台故障的可能。
SITE_Fail_HOSTS = 2


def _site_of(host: str) -> str:
    """取站点的注册域式末两段（`push2his.eastmoney.com` -> `eastmoney.com`）。

    ⚠️ 不能用 `split(".")[0]`：那会得到 `push2his` / `push2` 两个不同的键，
    而本函数存在的意义正是"多台主机属于同一站点"。
    """
    h = (host or "").strip().lower()
    # ⚠️ 先剥端口（2026-12-01，自查）：调用方可能传带端口的裸主机名
    # （如自定义代理源 `push2.eastmoney.com:8443`）。不剥的话，同站点的
    # 两台主机一个归到 `eastmoney.com`、一个归到 `eastmoney.com:8443`，
    # `_site_strike` 永远凑不齐"两台不同主机"，站点级熔断失效。
    if ":" in h and not _is_fake_ip(h.split(":")[0]):
        _hp = h.rpartition(":")
        if _hp[2].isdigit():
            h = _hp[0]
    if not h or "." not in h:
        return ""
    parts = h.split(".")
    # IPv4：无站点可言，原样返回（不参与同站归并）
    if len(parts) == 4 and all(p.isdigit() for p in parts):
        return ""
    return ".".join(parts[-2:]) if len(parts) >= 2 else h


def _site_key(host: str) -> str:
    """站点连击键：`协议://注册域`（主机不带协议时协议段为空）。

    ⚠️ 2026-12-03：**协议必须进键**。原键只有站点，于是 HTTPS 主机在
    连接层失败（TUN/透明代理宿主机上 TLS 被 RST 是常态）会把整个站点
    判死，连**从未试过的明文 HTTP 候选**一起跳过 —— 而实测那台机器上
    `http://push2his` 恰恰是唯一能应答的（见 `_site_strike` 的长注释）。
    分键后 HTTPS 的失败只短路 HTTPS，明文候选照常尝试（反向同理）。

    传裸主机名时协议段为空串：那是一条独立的键，不会与任何一个协议
    桶混在一起 —— 测试与旧调用方仍可用裸名，但不代表"所有协议都死了"。
    """
    h = (host or "").strip().lower()
    scheme = ""
    if "://" in h:
        scheme, h = h.split("://", 1)
    h = h.split("/", 1)[0]
    site = _site_of(h)
    if not site:
        return ""
    return f"{scheme}://{site}"


def _site_down(host: str) -> bool:
    """该主机所属**站点+协议**是否已被判定为不可达（≥2 台不同主机失败）。"""
    k = _site_key(host)
    if not k:
        return False
    e = _SITE_STRIKES.get(k)
    if not isinstance(e, dict):
        return False
    hosts = e.get("hosts")
    return isinstance(hosts, dict) and len(hosts) >= SITE_Fail_HOSTS


def _site_strike(host: str) -> None:
    """记一次跨主机失败；**同协议下不同主机到 2 台**时判定站点不可达。

    ⚠️ 必须留痕：否则"整个站点本轮不再请求"会表现为**数据静默缺失**，
    而排查时会以为是我们没去取（本仓库反复的那类缺陷）。

    ⚠️ 必须**按主机去重**再判定：单台主机反复失败（判死快路径每页都会
    碰到它）只说明这一台有问题 —— 那是主机级熔断的职责。只有**另一台**
    主机也失败，才轮到站点级（2026-12-01 就是两台同时 000）。

    ⚠️ 2026-12-03（TUN 宿主机适配）：键里带协议。`[实测]` 宿主机开
    FlClash TUN（fake-IP）时，`https://push2` 与 `https://push2delay`
    都被 RST，而 `http://push2his` 返回 200 —— 旧键（只看站点）会因两台
    HTTPS 失败把整站判死，明文候选与 firecrawl 兜底一起被跳过，最后整轮
    退到新浪。协议分键后，HTTPS 的失败只影响 HTTPS 候选；任一台成功
    也只清零**它自己的协议桶**（HTTP 通不代表 HTTPS 的 TLS 路径恢复了）。
    """
    k = _site_key(host)
    if not k:
        return
    e = _SITE_STRIKES.get(k)
    if not isinstance(e, dict):
        e = {"hosts": {}, "total": 0}
    hosts = e["hosts"]
    if not isinstance(hosts, dict):
        hosts = {}
    bare = (host or "").split("://")[-1].split("/")[0].split(":")[0] or host
    hosts[bare] = int(hosts.get(bare) or 0) + 1
    e["hosts"] = hosts
    e["total"] = int(e.get("total") or 0) + 1
    _SITE_STRIKES[k] = e
    # ⚠️ 2026-12-03：只在**跨过阈值的那一次**留痕。
    # 原实现每次 `_site_strike` 都打一行 —— 站点短路后 `_fallback_get`
    # 仍会被调用（现在还会为 TUN 宿主机保留兜底），每次失败继续累计，
    # 于是同一进程里一秒内能刷出十几行「累计 N 次」。
    # `[实测]` 2026-12-03 10:11:18 单秒 10+ 行，把真正的诊断信息挤掉。
    if len(hosts) >= SITE_Fail_HOSTS and not e.get("announced"):
        e["announced"] = True
        log(f"站点 {k} 有 {len(hosts)} 台不同主机失败 "
            f"（累计 {e['total']} 次）—— 判定为该站点该协议不可达，"
            f"本进程内不再直连该协议的候选（另一协议与云端兜底仍会尝试），"
            f"同协议任一台成功即自动恢复", "FEED")


def _site_reset(host: str) -> None:
    """某台主机成功即清零**它所属的站点+协议桶**。

    只清同一个桶：站点可达不等于另一条协议路径也恢复了（TUN 宿主机上
    HTTP 通而 HTTPS 被 RST 是常态），反之亦然。
    """
    k = _site_key(host)
    if k and k in _SITE_STRIKES:
        _SITE_STRIKES.pop(k, None)


def _host_dead(host, half_open=True):
    """该主机最近是否连续失败到不可用（跨进程共享）。

    `half_open=True`（默认）时启用**半开探测**语义：
      · 冷却期内（`age < DEAD_TTL`）→ 判死，不请求；
      · 刚过冷却期且本轮**还没探过** → 判活（放它试一次），并记下本轮已探；
      · 试失败 → 调用方 `_mark_dead` 重新计时；试成功 → 不即会再判死。
    这就是熔断器的 half-open 状态。它解决的是 2026-11-17 那次事故：
    30 分钟 TTL 让一次瞬时抖动变成 6 轮数据盲区，而源 10 分钟就恢复了。
    探针成本已被 `_HALF_OPEN_TRIED` 控制在"每轮每主机最多一次"。
    """
    try:
        d = _load_json(DEAD_HOST_FILE, {})
        #2026-11-21: d could be a valid non-dict (old format / hand-edited list)
        # -> d.get raises AttributeError, swallowed by except -> "host healthy"
        # -> dead hosts keep burning3 retries per round, zero log. Same guard
        # already exists in _reserve / dcache_set / _proxy_fail_get; missed here.
        if not isinstance(d, dict):
            d = {}
        ts = d.get(host, 0)
        # 必须守 isnum：坏数据（手工写字符串 ts）会让相减抛 TypeError，
        # 被下面的 except 吞成 False = "主机健康"，于是又去打死主机 3 次。
        # 同一类守卫在 hot.py 的 HOT_CACHE.ts 已加，这里曾经漏掉
        # （feeds.FALLBACK_CACHE.ts 也加过，但该死链已于 2026-10-09 删除）。
        if not isnum(ts):
            ts = 0
        # 指数退避：按该主机的**连续失败次数**决定冷却期（见 _COOL_BASE 的注释）。
        # 次数存在 `主机#n` 键里，与时间戳分开 —— 这样 DEAD_HOST_FILE 的
        # 既有读者（自检、webui）看到的仍然是 `{host: ts}` 的形状。
        _n = d.get(host + "#n", 1)
        if not isnum(_n) or _n < 1:
            _n = 1
        _cool = min(_COOL_CAP, _COOL_BASE * (2 ** (min(int(_n), 8) - 1)))
        if time.time() - ts < _cool:
            return True
        # ---- 冷却期已过：半开探测 ----
        # 只对"真的死过"的主机走这条路（ts>0）；从未失败过的主机不该被
        # 记进这个集合，否则它在冷却期外的第一次失败会被误当成"已探过"。
        if ts and half_open:
            if host in _HALF_OPEN_TRIED:
                # 本轮已经探过一次仍失败（调用方又 mark_dead 了）→ 继续判死，
                # 不再重复发包。下一轮进程重启时集合清空，自然再探一次。
                return True
            _HALF_OPEN_TRIED.add(host)
            # 带上连续失败次数：只有第 1 次值得关注（可能是瞬时抖动），
            # 第 N 次（N≥3）说明这台已经长期不可用 —— 直接调大 DEAD_TTL
            # 或把它加进 PERMANENTLY_DEAD 比反复探测更实际。
            _tag = f"（连续失败 {int(_n)} 次，冷却 {_cool//60} 分钟）" if _n > 1 else ""
            log(f"半开探测：{host} 冷却期已过，本轮放行一次试探{_tag}", "FEED")
            return False
    except Exception:
        pass
    return False

# 本轮已计过失败的主机（见 `_mark_dead` 的 P1 说明）。
# 一轮 = 一次顶层 `quotes()` 的生命周期，由 `_round_begin()` 清空。
# 为什么必须是进程级可变集合而不是参数传递：`_mark_dead()` 的调用点
# 分散在 `cj()` / `_try_hosts()` / 港股/QDII 备用源里，逐层传参要改
# 5 个函数签名；而这个集合的语义就是"本进程本轮"，与 `_HALF_OPEN_TRIED`
# 完全同族（那个也是进程级）。
_MARK_ROUND = set()

def _round_begin():
    """开始新一轮取数：重置「本轮已计过失败的主机」。

    ⚠️ 只该由**顶层取数入口**调用（`quotes()`）。
    ⚠️⚠️ **不要在这里清 `_HALF_OPEN_TRIED`** —— 那会打破半开探测的
    「每轮每主机最多探一次」保证。

    `[自查]` 我第一版写了 `_HALF_OPEN_TRIED.clear()`，随后实测：
        同进程调 2 次 quotes() → _round_begin 被调 2 次
        → 探测令牌被重置 2 次 → 死主机一轮内可被探 2 次
    而 `_HALF_OPEN_TRIED` 的**原始语义就是进程级**（见 `_host_dead` 的
    注释：「下一轮进程重启时集合清空，自然再探一次」）。launchd 每轮起
    新进程，所以"进程级"恰好等于"轮级"，不需要也不该在这里重清。

    对比：`_MARK_ROUND` 必须每轮清，否则长驻进程（webui）里计数永远
    不涨、退避永不生效；而清一次的代价只是"同进程多调几次 quotes()
    可能多计一两次"，比原来的 9 次低一个数量级。
    """
    _MARK_ROUND.clear()

def _mark_dead(host):
    # ⚠️⚠️ **手工验证这道状态机时，先把状态重定向到 /tmp。**
    # `[实测]` 2026-11-17：为验证半开探测，直接在脚本里调
    # `_mark_dead('https://test.invalid.example')` —— 它写的是**生产**
    # `state/cache/dead_hosts.json`，并往 `logs/watch.log` 留了两行
    # 假日志。数据本身会自愈（`_host_dead` 过 TTL 就不再判死），
    # 但一行假日志会长期污染诊断线索。
    # 正确做法：
    #     import marketlib as M
    #     M.DEAD_HOST_FILE = "/tmp/dead_hosts.test.json"
    #     M.log = lambda *a, **k: None        # 别写生产日志
    # 项目里有 `[自检对生产状态的副作用]` 这道守卫，但它只守
    # `selfcheck.py` **自己**的 11 类探针 —— 守不住外部手工脚本。
    # 也就是说这类污染**没有任何自动闸门**，只能靠这条注释提醒。
    #
    # ⚠️ 读-改-写必须整体进 flock（_locked_update）：原实现是无锁的
    # `_load_json -> 改 -> _atomic_write_json`，两个进程同时操作不同主机时
    # 后写者会用自己读到的旧快照覆盖先写者的标记（lost-update）——
    # 已死主机被提前重新请求（白扣配额）或健康主机被误标为死。
    #
    # ⚠️ 判死必须**留痕**（2026-10-21 补）：此前这里是**静默**的 ——
    # `cj()` 重试耗尽后直接调它，一条日志都不打。
    # `[实测]` 2026-10-21 15:36:47 两台 EM 主机同时被写进 dead_hosts，
    # 而同一时段 watch.log 里**没有任何一条**主机失败记录（只有 firecrawl
    # 超时和「quotes 降级」）。事后要查"为什么 15:40 自检报 eastmoney ❌"
    # 只能靠 dead_hosts.json 的 mtime 反推 —— 与 v1 之前"埋点失败静默"
    # 同型。判死是**改变后续 30 分钟取数行为**的状态变更，必须可回放。
    #
    # 日志用 FEED 级 + 按日去重：一台主机一天判死多次是常态（TTL 30 分钟，
    # 反复失败会反复标），裸 log 会把 watch.log 刷满（同 _daily_log_once
    # 的理由）。留一行就够定位"什么时候死的、哪台"。
    now = time.time()

    def _mu(d):
        # 顺手剪掉早已过期的条目，否则文件只增不减。
        # 非数值 ts（手工编辑/半截写入）一并清掉，否则 now - t 抛 TypeError。
        # 注意跳过 `#n` 键：它存的是计数不是时间戳，按时间判会被误删。
        for h in [h for h, t in d.items()
                  if not h.endswith("#n")
                  and (not isnum(t) or now - t >= _COOL_CAP)]:
            # 用 _COOL_CAP（1 小时）而不是 DEAD_TTL 清理：退避后条目可能
            # 仍然有效，按 DEAD_TTL 清会把计数和短冷却的条目一起抹掉。
            del d[h]
            # ⚠️⚠️ 2026-11-19：**必须连计数一起删**，否则留下孤儿键。
            #
            # 原先只 `del d[h]`，`h#n` 永远不被清理 —— `[实测]` 沙箱复现：
            #     造 {old.host: 2小时前, old.host#n: 8} → 触发一次清理后
            #     剩 {new.host, new.host#n, old.host#n: 8}
            # 孤儿键的后果不是"文件大了一点"，而是**退避从最坏档开始**：
            # 这台主机下次再抖一次，`_mark_dead` 会把 8 加到 9，
            # 一上来就是 60 分钟冷却 —— 而不是设计意图的 5 分钟。
            # 也就是说：**历史上的失败会永久累积并拖累将来的恢复速度**，
            # 这正好是"指数退避应当按'连续'失败计"的反面。
            _nk = h + "#n"
            if _nk in d:
                try:
                    del d[_nk]
                except KeyError:
                    pass
        d[host] = now
        # ── 累加跨轮连续失败次数（供上面的指数退避用）──
        #
        # ⚠️⚠️ 2026-11-19（P1，退避被放大 3~5 倍）：**同一轮内不重复计数**。
        #
        # `#n` 的语义是「跨**轮**连续失败的轮次数」（见 1575 行的设计注释：
        # 第 1 轮 300s、第 2 轮 600s…），但原实现每调一次 `_mark_dead()`
        # 就 +1。而一轮 `quotes()` 里同一台主机会被判死**多次** ——
        # 9 个指数、12 个板块逐个取，每个标的失败都 `_mark_dead()` 一次。
        #
        # `[实测]` 沙箱（直连/代理/firecrawl 全置为必失败）：
        #     一轮 quotes() → _mark_dead 共 **9 次**
        #     push2(https) 计 3 次 → n 从 0 直接跳到 3（冷却 1200s，跳过前两档）
        # 两轮就封顶 3600s。这正是生产 13:06（手工清零后）到 13:20
        # 又爬回 n=8 的全过程 —— 主机只抖了一轮，却被当成"连续 3~5 轮失败"。
        #
        # 反过来也说明另一件事：**原设计里那个"连续"是假的**。它数的是
        # "失败请求数"，与"连续失败轮数"在标的数量多时相差一个数量级。
        _prev = d.get(host + "#n", 0)
        if not isnum(_prev) or _prev < 0:
            _prev = 0
        if host in _MARK_ROUND:
            # 本轮已计过：只把时间戳刷新到最新（冷却从**最后一次**失败算起，
            # 这是对的 —— 否则一轮内先失败的主机会提前解锁）。
            d[host + "#n"] = int(_prev)
        else:
            _MARK_ROUND.add(host)
            d[host + "#n"] = int(_prev) + 1
        return True
    if _locked_update(DEAD_HOST_FILE, _mu):
        pass
    try:
        _daily_log_once(
            host, "markdead",
            f"主机判死 {host}（{DEAD_TTL//60} 分钟内直连不再尝试，只走兜底）"
            f" —— 本日首次；若站点明明健康，查是否被瞬时超时误判")
    except Exception:
        pass

def _clear_dead(host):
    def _mu(d):
        _hit = False
        # 恢复后必须**连次数一起清零** —— 否则这台下次再挂，
        # 会直接从"第 N 次"的 1 小时冷却开始，白白错过快速恢复。
        for _k in (host, host + "#n"):
            if _k in d:
                del d[_k]
                _hit = True
        return _hit
    _locked_update(DEAD_HOST_FILE, _mu)

# ---------- 网络异常备用方案：firecrawl 云端抓取 ----------
#
# 直连全部失败（本机网络/DNS/目标站点对本地 IP 封禁）时，用 firecrawl 的
# 云端抓取作为**最后一道兜底** —— 请求从 firecrawl 的服务器发出，
# 完全绕开本机网络。
#
# `[实测]` 2026-09-29 11:1x：东财两个主机（push2delay / push2test）直连
# **同时返回空**，clist 也不可用，collect 连续 8 轮报 `no_data`；
# 而经 firecrawl 抓 `push2test` 拿到完整数据（`{"rc":0,...,"f2":3826.51}`）。
# 同一时刻腾讯源直连正常 —— 所以是**东财对本地网络的封禁**，不是本机断网。
#
# 网络异常时的**多级降级**（做成通用能力，不针对任何特定站点）：
#
#     直连  →  代理(PROXY)  →  firecrawl 云端
#
# 顺序按"代价从低到高"：
#   · 直连      —— 零额外代价
#   · 代理      —— 本机局域网内，实测 **0.19s**，不消耗外部额度
#   · firecrawl —— 云服务，实测 **2.3s**（慢 12 倍）、消耗额度、有并发限制
#
# 代理：走 `MW_PROXY` 指定的地址（作者当年用的是局域网内的一台，
# 具体地址不写进仓库 —— 那是环境信息，对别人没有意义）。
# ⚠️ 它**曾经不可用**（2026-09-29 上午 `curl -x` 报 `Connection refused`），
# 当时代理与 firecrawl 都试过，只有 firecrawl 能用，故先只做了 firecrawl。
# 后经用户告知代理已恢复，复测确认可用且稳定：
#     `curl -x <proxy> https://example.com/` 连续 6 次全 200；
#     `push2test` 经代理连续 3 次全 200（0.19s）—— 而直连当时全空。
# 所以两级都保留：代理优先（快、免费），代理不行再走 firecrawl。
#
# 设计要点：
#   · 任何走 `cj()` 的 JSON 取数、以及 `feeds._curl()` 的文本取数
#     都自动获得这两层兜底，调用方零改动
#   · **只在直连全部失败后触发**
#   · 结果过与直连**同一套**校验，保证契约一致
#   · 任何异常都吞掉 —— 兜底失败不能让调用方多一种失败模式
#
# launchd 环境注意：firecrawl 是 `#!/usr/bin/env node` 脚本，而 plist 的
# PATH 只有 `/usr/bin:/bin:/usr/sbin:/sbin` —— **必须用 node 的绝对路径**
# 调用（实测 `env -i PATH=/usr/bin:/bin` 下直接跑 firecrawl 报
# `env: node: No such file or directory`）。凭证在
# `~/Library/Application Support/firecrawl-cli`，HOME 下可读到。
# 代理地址。**默认为空 = 不启用代理兜底。**
#
# ⚠️ 2026-11-17（开源通用化）：原默认值是某个内网地址
# 那是作者内网的一台代理，是本机环境信息，对别人毫无意义。
# 改成空串默认，需要代理的人自己设
# `MW_PROXY`（例如 `export MW_PROXY=http://127.0.0.1:7890`）。
# 设成空串与不设等效，都是禁用（`proxy_get` 见到空 PROXY 直接返回 None）。
#
# ⚠️ 2026-12-03：也支持 `conf/config.json` 的 `proxy` 字段（环境变量优先）。
# 原因：`MW_PROXY` 必须写进 launchd 的 EnvironmentVariables，而 launchd 在
# job 加载时固化 env —— 改完要么重载 job、要么等重新登录。写进配置文件则
# **下一轮进程启动即生效**（analyze/collect 每 300s 各起一个新进程），
# 符合「迁移类改动只改配置、不重启在跑的服务」。
# 支持 `http://` 与 `socks5h://`（后者把 DNS 交给代理解析 —— 本机 TUN
# 是 fake-IP 时用普通 socks5 会把 198.18.x 发给代理，必然超时）。
def _proxy_from_conf(path=None):
    """读 conf/config.json 的 `proxy`；空/非字符串/文件坏一律返回 ""。

    默认路径解析失败时按日留痕一次（审查 P2）：手工编辑漏逗号会让代理
    静默失效，整晚退回纯直连/云端计费，watch.log 里却什么都没有。
    """
    try:
        _p = path if path is not None else p_conf("config.json")
        if path is None and os.path.exists(_p):
            try:
                with open(_p, encoding="utf-8") as _f_cf:
                    _raw_cf = _f_cf.read()
                if _raw_cf.strip():
                    json.loads(_raw_cf)
            except Exception as _e_cf:
                try:
                    _wf_cf = p_cache("conf_warn.json")
                    _w_cf = _load_json(_wf_cf, {}) or {}
                    _today_cf = time.strftime("%Y-%m-%d")
                    if _w_cf.get("last") != _today_cf:
                        _atomic_write_json(_wf_cf, {"last": _today_cf})
                        log(f"conf/config.json 解析失败，proxy 配置被忽略"
                            f"（本轮按未配置代理处理）: "
                            f"{type(_e_cf).__name__}: {str(_e_cf)[:100]}",
                            "CFG")
                except Exception:
                    pass
        _d = _load_json(_p, {}) or {}
        _v = _d.get("proxy") if isinstance(_d, dict) else None
        return _v.strip() if isinstance(_v, str) and _v.strip() else ""
    except Exception:
        return ""


# ⚠️ 2026-12-03（审查 P2）：环境变量**存在即优先**（哪怕是空串）。
# 原写法 `os.environ.get("MW_PROXY","") or _proxy_from_conf()` 会让
# `MW_PROXY=""` 回落到配置文件里的 proxy —— 按文档想临时停用代理时
# 反而仍生效。未设置（None）才读 config.json。
_env_proxy = os.environ.get("MW_PROXY")
if _env_proxy is None:
    PROXY = _proxy_from_conf()
else:
    PROXY = _env_proxy.strip() if isinstance(_env_proxy, str) else ""


def mask_proxy_url(u):
    """代理 URL 的脱敏形式：只保留 scheme://host[:port]。

    代理 URL 可能含账号密码；它会出现在 curl argv、异常文本（
    `TimeoutExpired` 会把整条 cmd 拼进 str(e)）与日志里 —— watch.log
    可被 webui 读取，按 §7「日志不记录密钥」不得原样落盘。
    """
    try:
        import urllib.parse as _upm
        _p = _upm.urlparse(str(u))
        if _p.hostname:
            _h = _p.hostname
            if ":" in _h:      # IPv6 字面量：urlparse 的 hostname 去掉了方括号
                _h = f"[{_h}]"
            # 控制字符（C0/DEL）不进日志：urlsplit 只剥 \t\r\n，其余
            # （如 ESC）会原样带进 selfcheck.out/watch.log（2026-12-05
            # 第七轮审查 P3；MW_PROXY 是运维配置，威胁弱，做显示卫生）。
            _h = "".join(_c for _c in _h if 32 <= ord(_c) != 127)
            if _h:
                return (f"{_p.scheme}://{_h}"
                        + (f":{_p.port}" if _p.port else ""))
    except Exception:
        pass
    return "(已配置，原值不回显)"


def proxy_get(url, ref=None, timeout=12, enc=None, probe=False):
    """经代理抓 URL，返回文本；未配置代理/失败返回 None。

    通用能力：任何 HTTP 抓取都能用，不限于 JSON 接口。
    与 firecrawl_get 的区别：本机局域网内，快（实测 0.19s）且不耗额度。
    """
    if not PROXY:
        return None
    _hk = _proxy_host_key(url)
    # 失败冷却（黑洞型故障的记忆）：冷却期内跳过，防每轮重付 20s×N。
    # ⚠ 按**目标主机**判，不是全局 —— 一台站点挂掉不该停掉所有源（见 _proxy_fail_get）。
    # ⚠⚠ 2026-12-03（审查 P1）：冷却期内**只跳过、不再 bump**。
    # 原写法"冷却期内也计一次失败"会调用 `_proxy_fail_bump`，而 bump 把
    # `until` 推到 `now + PROXY_COOLDOWN(600s)`；analyze/collect 每 300s
    # 一轮，间隔永远小于 600s —— 一次抖动武装冷却后，只要还有流量就
    # **永不自然过期**（实测 600→900→1200），盘中可锁到收盘，且冷却期内
    # 不会真正发请求，`_proxy_fail_reset` 永远执行不到，隧道恢复也无从发现。
    # 计数保留在文件里，冷却到期后的第一次真实失败再累计/续期，成功则清零；
    # 跳过请求不再改变状态。
    if time.time() < _proxy_fail_get(_hk):
        return None
    args = ["curl", "-s", "--compressed", "--max-time", str(timeout),
            "-A", UA, "-x", PROXY]
    if ref:
        args += ["-H", f"Referer: {ref}"]
    args.append(url)
    try:
        r = subprocess.run(args, capture_output=True, timeout=timeout + 5)
    except subprocess.TimeoutExpired:
        # ⚠️ **绝不能记 str(e)**（2026-12-05 复核 P1 实测）：它带完整
        # argv 的 repr，凭据里若有换行/反斜杠，repr 会转义成 `\n`，
        # `replace(PROXY, …)` 匹配不上，截断后仍漏出凭据前缀。
        # 超时日志只记目标主机、超时与**脱敏**代理即可定位。
        _th_t = ""
        try:
            import urllib.parse as _up_t
            _th_t = _up_t.urlparse(str(url)).hostname or ""
        except Exception:
            pass
        log(f"代理请求超时 {timeout + 5}s（目标 {_th_t or '(未知)'}，"
            f"代理 {mask_proxy_url(PROXY)}）", "FEED")
        # 探针失败不写生产熔断（与 cj(probe=True) 的承诺一致）；成功仍
        # 走下面的 reset，让恢复能被 health 立刻发现。
        if not probe:
            _proxy_fail_bump(_hk)
        return None
    except Exception as e:
        # 其它异常（curl 缺失等）不会带 argv；仍做 best-effort 替换后截断。
        _emsg = str(e)
        if PROXY:
            _emsg = _emsg.replace(PROXY, mask_proxy_url(PROXY))
        log(f"代理请求异常: {type(e).__name__}: {_emsg[:200]}", "FEED")
        # 探针失败不写生产熔断（与 cj(probe=True) 的承诺一致）；成功仍
        # 走下面的 reset，让恢复能被 health 立刻发现。
        if not probe:
            _proxy_fail_bump(_hk)
        return None
    raw = r.stdout
    if not raw:
        # 空响应 = 拒连或黑洞超时的主要产物。
        # ⚠ 2026-11-10：**不能单次就冷却**（目标站点上游挂了也会产生空响应），
        # 且**必须按 host 分账**（否则单站点故障会株连全部源）。
        if not probe:
            _proxy_fail_bump(_hk)
        return None
    if enc == "auto":
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            raw = raw.decode("gbk", "ignore").encode("utf-8")
    _proxy_fail_reset(_hk)       # 成功一次就清该主机的计数，它立即恢复可用
    if not isinstance(raw, bytes):
        return raw
    # ⚠️ 2026-12-03（Codex P1）：显式 `enc`（如新浪的 gbk）原先被忽略，
    # 一律按 utf-8 解码 —— GBK 中文被 `errors="ignore"` 吞掉大半，返回的
    # 是一串缺字的乱码，而调用方仍当正常文本解析。只在代理路径发生，
    # 生产未配代理时是潜伏缺陷。非 auto 的 enc 必须照它解码。
    if enc and enc != "auto":
        try:
            return raw.decode(enc, "ignore")
        except (LookupError, TypeError):
            pass
    return raw.decode("utf-8", "ignore")


def proxy_json(url, ref=None, timeout=12, probe=False):
    """经代理取 JSON 并解析；失败或**形状不是 dict** 时返回 None。

    ⚠️ 必须校验 `isinstance(d, dict)`，不能只 `json.loads` 成功就算拿到。
    `[实测]` 网关错误页的 body 常常**恰好是合法 JSON 标量**：
    502 页正文就是 `502`，`json.loads("502")` 返回 int 502 而不抛异常。
    于是"兜底拿到错误页"会被当成"兜底成功"，返回一个 int 给调用方
    （`_fallback_get` 的契约写的是 dict 或 None）——
    调用方的 `d.get(...)` 抛 AttributeError，或被 isinstance 守卫
    静默吃掉，表现为**数据凭空消失且日志说成功**。
    本项目所有取数接口的形状都是 JSON 对象，标量一律视为失败。
    """
    txt = proxy_get(url, ref=ref, timeout=timeout, probe=probe)
    if not txt:
        return None
    try:
        _d = json.loads(txt)
    except Exception:
        return None
    return _d if isinstance(_d, dict) else None


# firecrawl CLI 的 node 运行时 —— **不能写死 nvm 版本号**。
#
# ⚠️ 2026-10-23 实测：原值写死 `~/.nvm/versions/node/v24.19.0/bin`，而本机
# nvm 已升到 v24.22.1，那个目录**整个不存在** → `_FIRECRAWL_NODE` /
# `_FIRECRAWL_CLI` 两个路径永远 isfile=False → firecrawl 兜底层**全废**，
# 且自检 [firecrawl] 段报「CLI 缺失」。这与 agent 崩溃是同一个病的两处
# （agent 那边硬编码 PATH 导致 SDK 起不来、静默两天）。
# 版本用 `re.findall(r"\d+")` 排序而非字典序（"v24.9.0" 字典序 > "v24.22.1"），
# 与 claude_bin 的 nvm 探测同款判据。目录整个不在时退回空串（isfile 判假，
# 走既有的"CLI 缺失"降级路径，不会伪造成功）。
def _nvm_bin(sub: str = "", root: str | None = None) -> str:
    """返回 nvm 下**版本号最大**那套 node 的 bin 路径（可再拼 sub 子命令）。

    找不到任何版本时返回空串 —— 调用方（`_FIRECRAWL_NODE` 等）拿它拼路径，
    空串拼出来是相对名，随后的 os.path.exists 判假，自然落进"不可用"分支。

    ⚠️ `root` 参数只为自检/变异体而设：让「版本选择」这件事在**任意宿主**
    上都能被判定（建一个含 v24.9.0 / v24.22.1 / v24.100.3 的临时目录，
    断言取到 100.3）。不传时走真实 nvm 根，行为与原先完全一致。
    """
    _root = root or os.path.expanduser("~/.nvm/versions/node")
    try:
        _vs = [v for v in os.listdir(_root) if re.search(r"\d", v)]
    except Exception:
        return ""
    if not _vs:
        return ""
    try:
        # ⚠️ 数值序，不是字典序：字典序下 "v24.9.0" > "v24.22.1"（'9'>'2'），
        # 会选中更旧的版本 —— 与 claude_bin 的 nvm 探测同款判据。
        _vs.sort(key=lambda s: [int(x) for x in re.findall(r"\d+", s)])
        # ⚠️ 必须**逐个回退验证目标确实存在**（2026-10-25 审查实测）：
        # 原先直接取 `_vs[-1]`，而 nvm 半装态下会有"版本目录在、bin 是空壳"
        # 的情况（实测临时根含 v24.22.1 有 node + v25.0.0 空 bin → 返回
        # v25.0.0，`_FIRECRAWL_NODE` 指向不存在路径），firecrawl 兜底整层
        # 静默报废 —— 正是本函数 2026-10-23 要修的那个病换了个入口。
        # 现在从最大版本往下找**第一个真的存在目标文件**的版本；
        # `sub` 为空时验证 `<ver>/bin` 目录存在。
        # 对照 `claude_bin` 的 nvm 候选：那里本来就是逐个 isfile 跳过。
        for _v in reversed(_vs):
            _bin = os.path.join(_root, _v, "bin")
            if not os.path.isdir(_bin):
                continue
            if sub and not os.path.exists(os.path.join(_bin, sub)):
                continue
            return os.path.join(_bin, sub) if sub else _bin
        return ""
    except Exception:
        return ""


# ⚠️ 两个路径各自按**自己的目标文件**去挑版本，而不是先取 bin 目录再拼名
# （2026-10-25 审查）：nvm 半装态下某个版本可能只有 node 没有 firecrawl，
# 统一取"最大版本的 bin"会让缺 firecrawl 的那版把整层兜底带垮。
# 传 `sub` 时 `_nvm_bin` 会逐个版本验证该文件确实存在。
#
# ⚠️ 2026-12-08（Docker 优先）：nvm 路径之外必须有 PATH 兜底 —— Linux/
# 容器里没有 nvm，node/firecrawl 走发行版或 `npm i -g`（/usr/local/bin），
# 只在 PATH 里。原实现 nvm 找不到就直接空串 → 用户明明在镜像里装好了
# CLI，firecrawl 兜底层仍永远不可用。nvm 优先保持本机行为不变。
_FIRECRAWL_NODE = _nvm_bin("node") or (shutil.which("node") or "")
# 云端兜底的成功/失败记账（2026-12-16）。
#
# 为什么：两个通道的可靠性差得很远，而这个数字此前**只活在日志里**
# （`[实测]` 全日志：firecrawl 兜底成功 20 次 / 非 JSON 失败 19 次 ≈ 51%；
# keenable 成功 23 次 / 53 次"非 JSON"全是围栏 —— 修完围栏后接近 100%）。
# 主源被出口 DPI 拦的时候，能不能兜底成功全看这两个数字，
# 但没人会去 grep 两兆的 watch.log 统计它们。这里按天累计，供自检打印、
# 面板展示 —— 出问题时一眼能看到"是哪一个通道在拖后腿"。
_FB_STATS_FILE = p_cache("fallback_stats.json")


def _fb_stat(chan, ok):
    """给某个云通道记一次结果（按天重置）。任何异常都不影响取数。

    ⚠️ 这是**比例指标，不是精确账本**：一次失败可能经"网关 5xx → 重试 →
    仍未成功"记两条（`_fc_fail_set` 一次、`_fc_fail_bump` 一次），
    与 `rate.json` 那句「允许少量超发，是成本上限不是精确账本」同款取舍。
    要的是"哪个通道在拖后腿"，不是逐次对账。
    """
    try:
        _today = time.strftime("%Y-%m-%d")
        _d = _load_json(_FB_STATS_FILE, {}) or {}
        if _d.get("day") != _today:
            _d = {"day": _today}
        _e = _d.get(chan) if isinstance(_d.get(chan), dict) else {}
        _e = dict(_e)
        _e["ok" if ok else "fail"] = int(_e.get("ok" if ok else "fail") or 0) + 1
        _e["last"] = time.strftime("%H:%M:%S")
        _d[chan] = _e
        _atomic_write_json(_FB_STATS_FILE, _d)
    except Exception:
        pass


# 云兜底的**轮内去重**（2026-12-29）。
# `[实测]` 归因榜显示 firecrawl 55 次/天，主体是 push2（个股 quotes）——
# 而同一轮里多个调用点（detect / hot / brief）会对**同一批股票 URL** 各自
# 触发兜底。云兜底结果在**同一轮内**是同一份数据（价格分钟级不变），
# 进程内 memo 一份，第二次直接命中 —— 跨轮不做（analyze/collect 每轮
# 一个新进程，天然隔离；跨轮缓存价格会污染数据正确性，那不是优化是造假）。
# probe（自检探针）不读不写 memo：健康检查必须走真通道。
_FB_MEMO = {}
_FB_MEMO_MAX = 64


def _fb_memo_get(key):
    return _FB_MEMO.get(key)


def _fb_memo_put(key, val):
    if len(_FB_MEMO) >= _FB_MEMO_MAX:
        _FB_MEMO.clear()          # 单轮寿命的缓存，满了整清即可
    _FB_MEMO[key] = val


# 云兜底的**按主机归因**（2026-12-29）。
# 上面的 `ok/fail` 只说"某通道今天成功多少次"，说不出**是谁在烧它** ——
# `[实测]` 2026-12-29 早间 firecrawl 已 11 次，而当天日志里"分时补取"只有 2 次，
# 剩下 9 次无从归属；`em_push2` 又是 0（行情快照全走免费），只能靠猜。
# 记在 `_fallback_get` 的两个末端结果点（那里同时知道通道、主机与成败）。
# ⚠️ 视角与 `ok/fail` 不同，两边数**可能对不齐**：网关 5xx 重试、解析失败这些
# 在通道内部另计（见 `_fb_stat` 那句"比例指标，不是精确账本"）。
# 这里要回答的只有一个问题：这台主机今天把兜底用掉了几次。
_FB_HOST_KEEP = 8          # 主机名上限，防 state 文件无界增长


def _fb_host_bump(chan, host, ok):
    """给 `(通道, 主机)` 记一次兜底结果。任何异常都不影响取数。"""
    # ⚠️ 非字符串（上游传错、或把端口/IP 写成了 int）一律归到「未知主机」：
    # `str(123)` 会造出一个 `"123"` 键，脏数据就这样混进"谁在烧兜底"的榜里，
    # 比少一条统计更坏 —— 它会指向一个不存在的目标，把人往错的方向带。
    _h = host.strip() if isinstance(host, str) else ""
    _h = (_h.replace("https://", "").replace("http://", "").split("/")[0]
          or "未知主机")[:60]

    def _mut(d):
        _today = time.strftime("%Y-%m-%d")
        if d.get("day") != _today:
            d.clear()               # ⚠️ 必须原地清空（返回新 dict 会被丢弃）
            d["day"] = _today
        _e = d.get("hosts") if isinstance(d.get("hosts"), dict) else {}
        _k = _e.get(chan) if isinstance(_e.get(chan), dict) else {}
        _b = _k.get(_h) if isinstance(_k.get(_h), dict) else {}
        _key = "ok" if ok else "fail"
        _b[_key] = int(_b.get(_key) or 0) + 1
        _k[_h] = _b
        if len(_k) > _FB_HOST_KEEP:
            # 超上限：踢掉**除本次这台之外**最少用的一台。
            # ⚠️ 必须留得住正在用的这台 —— 原先按总数排序截断，20 台各用一次时
            # 会把刚涨起来的主机连同它的计数一起踢掉，下次再加就从 0 开始，
            # 榜单上留下的全是"最早的那 8 台"而不是"最常用的那 8 台"
            # （实测 h19 用 4 次却被踢掉，判据当场变红）。
            def _cnt(kv):
                # ⚠️ 这里必须返回**正数**并升序排：被 pop(0) 的应当是"最少用"的
                # 那台。写成 `-计数` 会让 pop(0) 踢掉**用得最多**的主机 —— 榜单
                # 恰好把最该留的那台清了（判据补了一条 1..8 次的用例钉住方向）。
                _v = kv[1] if isinstance(kv[1], dict) else {}
                try:
                    return int(_v.get("ok") or 0) + int(_v.get("fail") or 0)
                except (TypeError, ValueError):
                    return 0
            _rank = sorted((kv for kv in _k.items() if kv[0] != _h),
                           key=lambda kv: (_cnt(kv), kv[0]))
            while len(_k) > _FB_HOST_KEEP and _rank:
                _k.pop(_rank.pop(0)[0], None)
            _k.setdefault(_h, {"ok": 0, "fail": 0})
        _e[chan] = _k
        d["hosts"] = _e
        return d

    try:
        _locked_update(_FB_STATS_FILE, _mut)
    except Exception:
        pass


def _fb_report():
    """今日云端兜底统计：`{chan: {"ok","fail","rate","top"}}`；无记录返回 {}。

    `top` 是按主机归因（「push2delay 6 / push2his 3」），数据来自
    `_fb_host_bump`。老文件没有 `hosts` 段时 `top` 为空串 —— 不抛、不猜。
    """
    _d = _load_json(_FB_STATS_FILE, {}) or {}
    if _d.get("day") != time.strftime("%Y-%m-%d"):
        return {}

    def _i(v):
        if isinstance(v, bool) or not isinstance(v, (int, float, str)):
            return 0
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return 0

    _hs = _d.get("hosts") if isinstance(_d.get("hosts"), dict) else {}
    _out = {}
    for _ch in ("firecrawl", "keenable"):
        _e = _d.get(_ch) if isinstance(_d.get(_ch), dict) else {}
        _ok = _i(_e.get("ok"))
        _nf = _i(_e.get("fail"))
        # 归因：按次数降序取前 3；脏条目（非 dict / 计数为 0）跳过
        _hk = _hs.get(_ch) if isinstance(_hs.get(_ch), dict) else {}
        _rank = []
        for _h, _v in _hk.items():
            if not isinstance(_v, dict):
                continue
            _n = _i(_v.get("ok")) + _i(_v.get("fail"))
            if _n > 0:
                _rank.append((str(_h), _n))
        _rank.sort(key=lambda x: (-x[1], x[0]))
        _top = " / ".join(f"{h} {n}" for h, n in _rank[:3])
        if _ok + _nf <= 0 and not _top:
            continue          # 这个通道今天没有任何可说的
        _row = {"ok": _ok, "fail": _nf, "top": _top}
        if _ok + _nf > 0:
            _row["rate"] = round(100.0 * _ok / (_ok + _nf), 1)
        _out[_ch] = _row
    return _out


_FIRECRAWL_CLI = _nvm_bin("firecrawl") or (shutil.which("firecrawl") or "")
FIRECRAWL_TIMEOUT = 90          # 单次抓取上限（云端抓取通常 5~20s）
# 连续失败后的冷却截止（避免每轮都白等 90s）。
#
# ⚠️ 必须**落盘**，不能用进程内变量。注释原先写"避免每轮都白等 90s"，
# 但 analyze/collect **每轮各起一个新进程**，进程内变量每轮归零 ——
# 实际是"每轮都白等"：冷却只在本轮内有效，跨轮完全失效。
# `[实测]` 2026-09-29：两个连续进程各自都真的发起了 firecrawl 调用
# （subprocess.run 各被调用 1 次），第 2 个进程启动时 `_fc_fail_until == [0.0]`。
# 单次失败往返 3.24s，当日 18 次失败全部未跨轮冷却。
# 落盘范式与本文件 `_HOLIDAY_WARN_FILE` / alert 的 `none_ts.json` 一致。
_FC_FAIL_FILE = p_cache("firecrawl_fail.json")

# firecrawl 状态文件的**跨进程写锁**（2026-12-08 复评 P1）。
#
# ⚠️ 三个写者（`_fc_ok` / `_fc_fail_set` / `_fc_fail_bump`）原先都是无锁
# 读改写：成功方读到旧快照 → 失败方写入新 `until` → 成功方整份写回，
# 把刚设的冷却覆盖成 0（`[实测]` 隔离竞态探针复现）。后果是对故障网关
# 多打几次请求（额度/风控面），概率低但形态真实。
# 锁文件与数据文件分离：数据写仍是"唯一临时名 + os.replace"的原子替换，
# 锁只负责让读-改-写三步不被交错。锁拿不到时退化为旧行为（不阻塞取数）。
_FC_LOCK = p_cache("firecrawl.lock")


def _fc_state_update(fn):
    """在共享 flock 下执行 firecrawl 状态文件的读改写；锁不可用则直接跑。"""
    try:
        import fcntl as _fcl
        _fh = _open_lockfile(_FC_LOCK)
    except Exception:
        return fn()
    try:
        try:
            _fcl.flock(_fh, _fcl.LOCK_EX)
        except OSError:
            pass
        return fn()
    finally:
        try:
            _fcl.flock(_fh, _fcl.LOCK_UN)
        except OSError:
            pass
        try:
            _fh.close()
        except OSError:
            pass


# ⚠️⚠️ 2026-11-24 第三次修（前两次都是"给单个入口开小灶"，这里是治类）：
#
# 同一个缺陷已经出现过三次，每次都是**换一个入口**：
#   ① 限流     -> 套 900s（11-23 修成 60s）
#   ② 网关 5xx -> 套 900s（11-24 修成 120s）
#   ③ 调用超时 -> 套 900s（本条）
# `[实测]` 13:09:00：`firecrawl 调用异常: TimeoutExpired ... timed out after 40 seconds`
# -> 900s 冷却 -> 13:09~13:24 整整 15 分钟板块数据全无（13:14 那一轮
#    `clist 完全取不到`、两个 fs 的资金两端都返回 0 条）。
#
# 结构性问题不在"还有哪个入口没开小灶"，而在**默认值**：
# 所有未分类失败一律 900s。而观察到的失败形态**全都是瞬时的**
# —— 限流、网关抖动、超时、空输出，没有一个是"这台源真的挂了"。
# 用 15 分钟惩罚一次 40 秒的超时，是 22 倍的过度惩罚。
#
# 全历史代价（logs/watch.log）：
#   调用异常 12 次 + 无输出 31 次 + 非 JSON 21 次 = 64 次 × 900s ≈ 16 小时冷却
#
# 所以改成**按连续失败次数递增**：第一次给 120s（大概率已恢复），
# 连续失败才加码到 900s 上限；任一次成功即清零。
# 这样既不再过度惩罚瞬时抖动，又能把"真的挂了"隔离住 ——
# 而且**不用预先知道下一个入口长什么样**。
FC_ESCALATE_BASE = 120      # 首次失败的冷却
FC_ESCALATE_MAX = 900       # 冷却上限（连续失败时的封顶）


def _fc_fail_get():
    """读冷却截止时刻（跨进程）。失败/损坏一律返回 0.0（不冷却）。"""
    try:
        _d = _load_json(_FC_FAIL_FILE, {}) or {}
        return float(_d.get("until") or 0.0)
    except Exception:
        return 0.0


def _fc_fail_set(until):
    """写冷却截止时刻。写失败不影响取数（退化成进程内冷却）。"""
    # ⚠️ 2026-12-16：**失败统计挂在这里**，而不是只挂在"解析失败"那几处。
    # 第一版只在 `firecrawl_json` 的非 JSON/形状坏分支记 fail —— 于是
    # 网关 5xx（当天 48 次）、超时、限流这些"根本没拿到正文"的失败
    # **一次都没进统计**，面板显示 100% 成功（假的）。
    # `_fc_fail_set` / `_fc_fail_bump` 覆盖的正是**所有**真失败路径，而
    # "冷却期内空回"不会走到这里（它压根没发请求，不该算一次失败）。
    _fb_stat("firecrawl", False)

    def _w():
        try:
            _atomic_write_json(_FC_FAIL_FILE,
                               {"until": until,
                                "t": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
        except Exception:
            pass

    _fc_state_update(_w)


def _fc_fail_bump():
    """未分类失败：按**连续失败次数**递增冷却（120s -> 240 -> 480 -> 900 封顶）。

    与 `_fc_fail_set(until)` 的区别：那个是"我已经知道这次故障该罚多久"
    （限流 60s、网关 120s），这个是"我不知道，让连续失败次数告诉我"。

    ⚠️ 计数与冷却截止时刻写在**同一个文件**里：分两个文件会出现
    "计数清零了但冷却还在"（或反过来）的中间态 —— 那正是本仓库反复
    修的「同一真值抄两份」。
    """
    _fb_stat("firecrawl", False)
    def _w():
        _n = 1
        try:
            _d = _load_json(_FC_FAIL_FILE, {}) or {}
            _prev = _d.get("n")
            _n = (int(_prev) + 1) if isnum(_prev) and int(_prev) >= 1 else 1
        except Exception:
            _n = 1
        _delay = min(FC_ESCALATE_BASE * (2 ** (_n - 1)), FC_ESCALATE_MAX)
        try:
            _atomic_write_json(_FC_FAIL_FILE,
                               {"until": time.time() + _delay,
                                "n": _n,
                                "t": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
        except Exception:
            pass
        return _delay, _n

    return _fc_state_update(_w)


def _fc_ok():
    """firecrawl 成功一次 -> 连续失败计数清零，**并留下"用过"的证据**。

    ⚠️ 必须**真的清**，不能只在内存里清：本进程每 300s 就被 launchd
    重起，内存里的计数活不过一轮。
    ⚠️ 只清计数、**不动** `until`：成功的那次调用本来就已经过了冷却
    （否则它根本不会被发出），无谓改写只会放大并发写冲突。
    ⚠️ 2026-12-08（Codex 评审 P1）：原实现只在失败计数非零时才重写
    文件 —— 从没失败过的机器成功一次后**什么文件都不产生**；nvm 升级
    把 CLI 带走后，自检"有使用痕迹才置红"的证据判据
    （`selfcheck._opt_cap_evidence`）会误判"从未部署"而静默降级。
    现在成功一律落盘（保留原 until/失败计数结构，只加 ok_ts），
    文件存在本身 = 该能力被真实使用过。
    """
    def _w():
        try:
            _d = _load_json(_FC_FAIL_FILE, {}) or {}
            if not isinstance(_d, dict):
                _d = {}
            _d["n"] = 0
            _d["ok_ts"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            _atomic_write_json(_FC_FAIL_FILE, _d)
        except Exception:
            pass

    _fc_state_update(_w)


def _proxy_host_key(url):
    """从 URL 取目标主机名（冷却分账键）。取不到时回退成全局键 `""`。"""
    try:
        return (url.split("//", 1)[1].split("/", 1)[0].split("?")[0].lower()
                if "//" in url else "")
    except Exception:
        return ""


def _proxy_fail_get(host=""):
    """读某主机的代理冷却截止时刻（跨进程）。失败/损坏返回 0.0（不冷却）。

    ⚠ 2026-11-10（修不彻）：原来只有**一个全局冷却**。
    `[实测]` 对同一台挂掉的 push2test 连打 3 个端点就凑满
    阈值，于是连**健康的腾讯**也 600s 内不再走代理 —— 而注释写的是
    「单个目标站点的故障不会牵连其他源」。现改为 `{host: {"until","n"}}`。
    """
    try:
        _d = _load_json(_PROXY_FAIL_FILE, {}) or {}
        if not isinstance(_d, dict):
            return 0.0
        _e = _d.get(host)
        if isinstance(_e, dict):
            return float(_e.get("until") or 0.0)
        # 旧格式（单层全局记录）：只对空 host 兼容读，不污染各主机
        if host == "" and "until" in _d:
            return float(_d.get("until") or 0.0)
        return 0.0
    except Exception:
        return 0.0


def _proxy_fail_bump(host=""):
    """记一次代理失败（**按 host 分账**）；达阈值才真冷却。

    计数落盘在 `_PROXY_FAIL_FILE` 的 `{host: {"n", "until"}}`。
    """
    _now = time.time()
    _cool = 0.0
    _n_new = 1
    try:
        with _open_lockfile(_PROXY_FAIL_FILE + ".lock") as _lk:
            try:
                fcntl.flock(_lk, fcntl.LOCK_EX)
            except Exception:
                pass
            _d = _load_json(_PROXY_FAIL_FILE, {}) or {}
            if not isinstance(_d, dict):
                _d = {}
            _e = _d.get(host)
            if not isinstance(_e, dict):
                _e = {}
            _n = _e.get("n")
            _n_new = int(_n) + 1 if isnum(_n) else 1
            _prev_cool = _e.get("until")
            _prev_cool = float(_prev_cool) if isnum(_prev_cool) else 0.0
            if _n_new >= PROXY_FAIL_THRESHOLD:
                # ⚠ 冷却期内再失败时**不能把 until 抹成 0**：
                # 原写法"达阈值就把 n 归零"，结果第四次失败时
                # `until` 被重置为 0 —— 冷却被**自己提前解除**。
                # 正确行为：冷却只能往后延，不能变短。
                _cool = max(_prev_cool, _now + PROXY_COOLDOWN)
            _d[host] = {"n": _n_new, "until": _cool,
                        "t": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
            _atomic_write_json(_PROXY_FAIL_FILE, _d)
    except Exception:
        pass
    # ⚠️ 2026-12-03：连续失败到阈值（真正武装冷却）时留痕。原先空响应
    # 失败是**静默**的 —— 隧道挂掉后 app 会悄悄退回云端兜底（计费），
    # 而 watch.log 里没有任何信号。按日去重，避免冷却期内每次 skip 刷屏。
    if _n_new >= PROXY_FAIL_THRESHOLD and _cool > 0:
        _daily_log_once(f"proxyfail-{host}", "proxyfail",
                        f"代理连续失败 {_n_new} 次（{host or '未知目标'}）"
                        f"—— 冷却 {int(PROXY_COOLDOWN)}s；"
                        f"检查 MW_PROXY / SSH 隧道是否存活")
    return _cool


def _proxy_fail_reset(host=""):
    """该主机代理一次成功 → 清掉它的连续失败计数与冷却。

    ⚠ 只清自己那一项 —— 否则 A 成功会把 B 的冷却一并抹掉，
    分账形同虚设。
    """
    try:
        with _open_lockfile(_PROXY_FAIL_FILE + ".lock") as _lk:
            try:
                fcntl.flock(_lk, fcntl.LOCK_EX)
            except Exception:
                pass
            _d = _load_json(_PROXY_FAIL_FILE, {}) or {}
            if isinstance(_d, dict) and host in _d:
                _d.pop(host, None)
                _atomic_write_json(_PROXY_FAIL_FILE, _d)
    except Exception:
        pass


# ---------- AI 通道熔断（2026-10-21）----------
# 主备**双双**零产出时，analyze 每轮仍要重付「主链首字节闸门 150s +
# 备用首字节闸门 120s」= 270s 才退兜底模板，而通道故障是**持续性**的。
# `[实测]` 2026-10-21：网关 `stream disconnected before completion`
# 全天不断，7 轮 AI 产出 0/7，光等 AI 烧掉约 2000s。
#
# 与 PROXY_COOLDOWN / FC_ESCALATE_MAX 同族：**落盘**冷却（跨进程 ——
# analyze 每轮新起进程，进程内状态每轮重置等于没冷却）。
# 冷却期 600s = 2 个调度周期：短于它一轮慢轮就耗光；长于它通道恢复后
# 要多发几分钟模板。到期后第一轮**照常尝试**，不做"再确认一次"。
AI_COOLDOWN = 600
_AI_FAIL_FILE = p_cache("ai_fail.json")


def ai_fail_get():
    """读 AI 熔断截止时刻（跨进程）。失败/损坏一律返回 0.0（不熔断）。

    ⚠️ 读失败必须 **fail-open**（不熔断）：这个文件只用于"省时间"，
    把它当成放行条件会让文件损坏变成"AI 永久关闭"—— 那比白等 270s
    严重得多。与 `_fc_fail_get` / `_proxy_fail_get` 同款取舍。
    """
    try:
        _d = _load_json(_AI_FAIL_FILE, {}) or {}
        return float(_d.get("until") or 0.0)
    except Exception:
        return 0.0


def ai_fail_set(until):
    """写 AI 熔断截止时刻。写失败不影响主链路（退化成无熔断）。"""
    try:
        _atomic_write_json(_AI_FAIL_FILE,
                           {"until": until,
                            "t": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
    except Exception:
        pass


def ai_fail_clear():
    """清除熔断（主链或备用任一条产出可用内容时调用）。

    ⚠️ 必须有清除路径：只写不清的熔断会在通道恢复后继续压 10 分钟模板。
    调用点在 analyze.ai_analyze 的两条成功 return 上。
    """
    try:
        _atomic_write_json(_AI_FAIL_FILE, {"until": 0.0, "t": ""})
    except Exception:
        pass
# 永久封锁主机的日志去重文件（落盘、按日）。与 _HOLIDAY_WARN_FILE 同构：
# 跨进程有效，同一天只报一次。
# 「每天只报一次」类日志的去重状态（跨进程）。文件名保留历史名，内容已
# 泛化为 {日期: {种类|主机: 日期}} —— 除永久封锁主机外，还用于代理兜底、
# 备用源熔断等**持续状态**型日志。
_PERM_DEAD_LOG_FILE = p_cache("perm_dead_warn.json")


def _daily_log_once(host, key, msg):
    """同一 host 的同一类日志，**每天只报一次**（跨进程）。

    用 `key` 区分日志种类：同一台主机可能既"被永久封锁"又"走了代理兜底"，
    两条都需要各自的每日一次。

    ⚠️ 必须是**落盘**去重，不能用进程内集合 —— `[实测]` analyze/collect
    **每轮各起一个新进程**，进程内集合每轮重置，等于每轮都打一行
    （collect 每 2 分钟一轮 → 30 行/小时），而 watch.log 是 2MB 单代轮转，
    真实诊断日志会被自身噪音刷掉。
    """
    try:
        _today = datetime.date.today().isoformat()
        _wrote = []
        def _mu(d):
            _h = d.get("hosts")
            if not isinstance(_h, dict):
                _h = {}
            _k = f"{key}|{host}"
            if _h.get(_k) == _today:
                return False                # 今天已经报过
            # ⚠️ 2026-12-27：**只保留今天的键**。这份名单的语义就是"今天是否
            # 已经报过一次"，判据又是 `_h.get(_k) == _today` —— 隔日条目
            # **永远不会再命中**，纯属死重。
            # `[实测]` 生产 `perm_dead_warn.json` 已积到 **1755 条 / 75KB**
            # （最早 2026-09-30），而每报一条新的都要 flock + 整份读改写 75KB；
            # 12-25 那天 883 次成分股免费取数就是 883 次这种重写。
            for _stale in [k for k, v in _h.items() if v != _today]:
                _h.pop(_stale, None)
            _h[_k] = _today
            d["date"] = _today
            d["hosts"] = _h
            _wrote.append(1)
            return True
        # 读-改-写整体进 flock：两个进程同时首报不同主机时，无锁版本会
        # 互相覆盖（后写者用旧快照整份写回），丢一次去重记录 -> 多打一行日志。
        _locked_update(_PERM_DEAD_LOG_FILE, _mu)
        if _wrote:
            log(msg, "FEED")
    except Exception:
        pass                            # 日志失败绝不影响取数


def _perm_dead_log_once(host):
    """永久封锁主机的跳过日志，**每天只报一次**（跨进程）。"""
    _daily_log_once(
        host, "permdead",
        f"跳过已永久封锁的主机（直连与兜底均不尝试）: {host}"
        f" —— 站点若已解封，请从 marketlib.PERMANENTLY_DEAD 移除")


def _proxy_fallback_log_once(host):
    """直连失败、走代理兜底成功的日志，**每天只报一次**（跨进程）。

    ⚠️ 原先这里是**裸 log()**，而紧邻的 PERMANENTLY_DEAD 分支已经用了
    按日去重（理由写在上面 `_daily_log_once` 的 docstring 里）——
    同一个函数内两套标准。
    `[实测]` 2026-09-30：`push2test.eastmoney.com` 直连全天不可用，
    代理每轮都兜成功，于是 13 点那一个小时写了 **187 行**同一句话
    （全天 294 行，占当日 FEED 的 98%）。
    它说的是"兜底成功了"—— 一个**正常运行**的事实，不是故障信号，
    却把 watch.log 这条唯一的排查证据源刷掉了。
    改为按日一次：既保留"这台主机今天直连是坏的"这个诊断事实，
    又不重复。"""

    _daily_log_once(
        host, "proxyfallback",
        f"直连失败，经代理兜底成功: {host}（本日首次，同主机后续不再重复）")
# ⚠️ 2026-11-24：删除 `FIRECRAWL_COOLDOWN = 900`。
#
# 它曾是"firecrawl 失败一律冷却 15 分钟"的唯一出口，而现在三种失败各有
# 自己的档位（限流 60s / 网关 120s / 其余递增 120→900s），900 这个数
# 已经由 `FC_ESCALATE_MAX` 表达。两个常量同写 900 = **同一真值抄两份**，
# 而本仓库反复修的就是这类漂移（改一个忘另一个，两边行为不一致）。
# 自检的「顶层常量无任何引用」项抓到了它。
#
# 保留 `FC_ESCALATE_MAX` 作为唯一真值。

# ⚠️⚠️ 2026-11-23（P1 静默截断的真正根因）：**限流不是故障，不该按故障冷却**。
#
# `[实测]` firecrawl 有每分钟请求数上限。超限时 CLI 的行为是
#   rc=1 + stdout 为空 + stderr="Error: Rate limit exceeded.
#   Consumed (req/min): 12, Remaining (req/min): ..."
# 而 `firecrawl_get` 把"stdout 为空"一律当失败，套用 900s 冷却 ——
# 于是**一次限流 = 整条东财链路停摆 15 分钟**。
#
# 这正好解释了板块列表的静默截断：一次全量 clist 要 6 页，共 6 次
# firecrawl 调用；行业+概念两轮就是 12 次，刚好压在每分钟上限上。
# `[实测]` 概念板块 554 个，6 页在第 5 页撞上限 ->
# 剩余页在冷却期内**立即失败**（0.0s）-> 拿到 400/554 条。
# 而 400 条被当作成功返回（原代码直接 break），按 f62 降序时
# 缺的正是流出最猛的那批板块。
#
# 限流窗口只有一分钟级，恢复很快；用 900s 冷却属于**惩罚过度**。
# 分档后：限流 -> 60s 后重试；其余失败 -> 仍是 900s。
FIRECRAWL_RATE_LIMIT_COOLDOWN = 60

# ⚠️⚠️ 2026-11-24（P1，实测）：firecrawl **没有节流**，一轮扫描必然打爆额度。
#
# 额度上限是 12 req/min —— `[实测]` 限流原文就写着：
#     Consumed (req/min): 11, Remaining (req/min): 0
# 而一轮完整扫描要几次请求？
#     行业 m:90+t:2  496 个 / pz=100 硬上限 = 5 页
#     概念 m:90+t:3  554 个 / 100           = 6 页
#     （当时 alert 还另打两端，两方向各 ≤2 页 = ≤8 页）
# 合计 **11~19 次**。这些请求是**背靠背**发出的 —— `firecrawl_get` 里
# 一次 `time.sleep` 都没有（grep 确认 0 处）。于是：
#   请求 1..11 在几秒内打完 -> 第 12 次撞上限 -> 套 60s 限流冷却
#   -> 本轮剩下的分页**全部**在 0.0s 内空回
#
# `[实测]` 2026-11-24：全天 22 次限流、84 个 clist 分页被直接放弃，
# 板块列表长期停在 **200/496**（只取到前 2 页）。
# 按 f62 降序时，**缺的正是排在最后的那些** —— 也就是流出最猛的板块。
#
# 根因不是"总量太大"（300s 一轮 vs 12 req/min，总量绰绰有余），
# 而是**瞬间太密**。所以修法是**打散**，不是砍页数：
# 跨进程保证两次 firecrawl 调用间隔 ≥ FIRECRAWL_MIN_INTERVAL。
#
# ⚠️⚠️ 2026-11-24 第二次修（第一版**不够**，实测仍在限流）：
#
# 第一版用的是**固定间隔 5.5s = 10.9 req/min**。而限流原文写的是
#     Consumed (req/min): 11, Remaining (req/min): 0
# 即上限就是 **11/min** —— 我给自己留的余量是 **0.1 次**，等于没有。
# `[实测]` 上线后 12:58 仍然限流，板块列表照旧停在 200/496。
#
# 而且固定间隔还有第二个毛病：它**浪费额度**。一轮最坏要 19 页
# （hot 5+6、alert 两个 fs 各两方向各 2 页），19 × 5.5 = 105s，
# 几乎撑满 DATA_BUDGET=120s，重试一次就超。
#
# 正确的做法是**滑动窗口配额**，不是固定间隔：
#   · 只看最近 60s 内发过几次，没到上限就**立刻放行**（不人为拖慢）
#   · 到了上限就排到"最早那次滑出窗口"的时刻
# 这样既能用满额度、又绝不超过，且天然容忍突发。
#
# 上限取 9/min（比 11 低 18%），余量留给三件事：
#   ① `feeds.py` 里那条**独立**的 firecrawl_get 调用点（不经 clist）
#   ② clist 的失败重试（重试本身就是额外请求）
#   ③ 两个进程的时钟/调度抖动
FC_WINDOW = 60.0          # 窗口时长（秒）
FC_MAX_PER_WINDOW = 9     # 窗口内最多发几次（上限 11，留 18% 余量）

# ⚠️⚠️ 2026-11-24（P1，实测）：配额是**账号级**的，窗口文件不能跟着 MW_DIR 走。
#
# 原先写的是 `p_state("firecrawl_pace.json")` —— 它随 `MW_DIR` 解析，
# 于是**每个沙箱/自检/测试目录各有自己的一份窗口**：
#     production: ~/.market-watch/state/firecrawl_pace.json
#     sandbox   : $TMPDIR/tmp.xxx/state/firecrawl_pace.json
# 两个窗口互相看不见，但 firecrawl 是按**账号**计费的 ——
# 沙箱每跑一次全量扫描（19 次请求），生产那边就凭空少了 19 次额度，
# 而生产的窗口里一次都没记。
#
# `[实测]` 13:28:56 生产仍在限流，而那几分钟正是我在沙箱里跑
# `clist` 验证的时候（13:24 一轮 pn=1..5、13:30 一轮 5 页）。
# 也就是说：**我一边修配额，一边用自己的调试把配额打爆了**，
# 而且看不出因果关系 —— 生产日志里只有"限流"，没有"谁用的"。
#
# 修法：窗口文件放到一个**与 MW_DIR 无关**的全局路径。
# 环境变量 `MW_FC_PACE_FILE` 留给测试（否则测试又会污染生产窗口 ——
# 这已经踩过一次：`test_firecrawl_rate_limit` 曾把递增计数写进生产文件）。
_FC_PACE_FILE = os.environ.get("MW_FC_PACE_FILE") or os.path.join(
    os.path.expanduser("~"), ".market-watch-firecrawl-pace.json")
_fc_pace_local = [[]]     # 锁不可用时的进程内降级：[(时刻)]


def _fc_pace():
    """跨进程**滑动窗口**配额：60s 内最多 FC_MAX_PER_WINDOW 次 firecrawl 调用。

    与固定间隔的区别（这是本次修的核心）：固定间隔为了不超限，必须按
    "最坏密度"拖慢**每一次**调用；滑动窗口只在**真的用满**时才等，
    平时立即放行。同样守住上限，吞吐高得多。

    ⚠️ 实现用"**排票**"而不是"持锁睡觉"：
    锁内算出本次该在什么时刻发、把那个时刻**写进窗口列表**，然后**释放锁**
    再去睡。这样多进程各自拿到不同的未来时刻，谁也不会把别人堵在锁上
    （持锁睡觉时，一次 60s 的等待会让另一个进程也阻塞 60s —— 而它明明
    可以去做别的事）。

    降级：锁/文件不可用时退回**进程内**窗口，而不是"不节流"。
    宁可慢，也不要打爆额度 —— 打爆的代价是整个上午没有板块数据。
    """
    _now = time.time()
    _wait_until = _now
    try:
        with _open_lockfile(_FC_PACE_FILE + ".lock") as _lk:
            try:
                fcntl.flock(_lk, fcntl.LOCK_EX)
            except Exception:
                pass
            _d = _load_json(_FC_PACE_FILE, {}) or {}
            _ts = _d.get("ts")
            # 兼容第一版的格式 `{"ts": <float>}`（部署升级瞬间可能读到）
            if isnum(_ts):
                _ts = [float(_ts)]
            elif not isinstance(_ts, list):
                _ts = []
            _ts = [float(x) for x in _ts if isnum(x)]
            _ts = [x for x in _ts if x > _now - FC_WINDOW]     # 滑出窗口的丢掉
            if len(_ts) >= FC_MAX_PER_WINDOW:
                # 排到"最早那次滑出窗口"的时刻
                _wait_until = _ts[0] + FC_WINDOW
                _ts = _ts[1:] + [_wait_until]
            else:
                _ts.append(_now)
            try:
                _atomic_write_json(_FC_PACE_FILE, {"ts": _ts})
            except Exception:
                pass
    except Exception:
        # 锁不可用：进程内窗口（与上面同一算法，只是不跨进程）
        _ts = [x for x in _fc_pace_local[0] if x > _now - FC_WINDOW]
        if len(_ts) >= FC_MAX_PER_WINDOW:
            _wait_until = _ts[0] + FC_WINDOW
            _ts = _ts[1:] + [_wait_until]
        else:
            _ts.append(_now)
        _fc_pace_local[0] = _ts
    if _wait_until > _now:
        time.sleep(_wait_until - _now)


# ⚠️⚠️ 2026-11-24（P1，实测）：**网关 5xx 也不是源故障，不该按 900s 冷却**。
#
# 与上面"限流不是故障"是同一类错误的第二个入口。`[实测]` 今日 09:35 起，
# firecrawl 返回的是它**自己的** 502 页（注意 `charset=windows-1252`、
# 内容 `<title>502 Bad Gateway</title>` —— 不是东财的错误页）：
#
#     [11-24 11:27:13][FEED] firecrawl 返回非 JSON:
#       '<html>…<title>502 Bad Gateway</title>…'
#
# 这是 firecrawl 网关**瞬时抖动**，不是"东财挂了"、也不是"额度用完了"。
# 但代码走的是通用失败分支 → 武装 900s 冷却 → 此后每次 clist 调用都
# 在 0.0s 内空回（"firecrawl 正在冷却，重试无意义"）。
#
# 代价量化（今日实测）：
#   · 全天 7 次 502，每次 900s → 累计约 105 分钟冷却
#   · 上午交易时段只有约 240 分钟 → **近一半时间没有任何板块数据**
#   · 因冷却被直接放弃的 clist 页：**84 次**
#   · 而我当时用同一 URL 连打 23 次（含 11 次无间隔突发），**全部成功**
#     —— 502 确实只是几秒级的抖动，900s 是严重过度惩罚。
#
# 分档：网关 5xx → 120s（给它喘一口气，但不毁掉整个上午）；
#       其余失败（无输出/真非 JSON/调用异常）→ 仍 900s。
FIRECRAWL_GATEWAY_COOLDOWN = 120

# 网关抖动**就地重试**前的等待（秒）。8s 的取舍：
# 抖动通常几秒自愈（今早同一 URL 连打 23 次全成功），8s 足够跨过去；
# 又不至于让一次扫描被单个坏页拖垮（19 页 × 最多一次重试 = 最坏 +8s，
# 远超预算才需要担心）。
FIRECRAWL_GW_RETRY_DELAY = 8

# 网关 5xx 页的识别式。**只认这几种**：
#   · HTTP 状态行/标题形的 502 / 503 / 504
#   · nginx/openresty 的默认错误页标题
# ⚠️ 刻意**不认**裸的 "error" 字样 —— 站点自己返回的业务错误页（"no data"、
# "参数错误"）是真故障，套短冷却会让每轮都白打请求。宁可漏认（多罚 900s），
# 也不要错认（把真故障当抖动，每一轮都重打）。
# ⚠️ 词元类必须带上连字符：504 的默认标题是 `504 Gateway Time-out`，
# 只写 `[A-Za-z ]` 会**漏掉 504**（实测踩到，反例跑红才发现）。
# 这是"判据看着对、实际漏一类"的典型 —— 所以正则必须配**正反例**测试，
# 不能只凭读代码认为它认得。
_FIRECRAWL_GW_RE = re.compile(
    r"<title>\s*(?:502|503|504)\s+[A-Za-z][A-Za-z \-]*</title>"
    r"|HTTP/1\.[01]\s+(?:502|503|504)\b"
    r"|<h1[^>]*>\s*(?:502|503|504)\b|<(?:center|body)[^>]*>\s*(?:502|503|504)\b"
    r"|<h1[^>]*>\s*Bad Gateway", re.I)


# 代理兜底的失败冷却（2026-10-14 九维度审查 P1）：firecrawl 有冷却而代理
# 没有 —— 不对称。代理的故障形态分两种：拒连（curl rc=5，0.0s 立即失败，
# 无害）；**黑洞**（代理活着但丢包，curl 挂满 max-time=20s）—— 后者一轮
# 4~8 个 cj 调用点串行最坏 +160s，且零记忆每轮重付，是「慢轮吞槽位」的
# 放大器。给代理级加与 firecrawl 同款的落盘冷却（600s = 2 个调度周期），
# 冷却期内直接跳过代理级（直连与 firecrawl 不受影响）。
PROXY_COOLDOWN = 600
# 预算耗尽后仍允许本地代理的每进程次数上限（审查 P2）。
_BUDGET_PROXY_MAX = 8
_budget_proxy_calls = [0]
_PROXY_FAIL_FILE = p_cache("proxy_fail.json")

# ⚠⚠ 2026-11-10（生产实测）：**目标站点的故障不能治连代理**。
# 原先一次空响应就写冷却 600s，而空响应在下面这种情形下照样发生：
#   `push2test` 上游挂了 → TLS 握手被**对端**断开（curl SSL_ERROR_SYSCALL）→ 空响应
# `[2026-11-10 10:50:27]` 就是这样把**完入健康的代理**封了 10 分钟
# （同期 `curl -x proxy https://example.com` 连续 200）。而代理冷却是**全局**的：
# 期间所有 `cj()` 的代理兜底、腾讯日K 的代理绕行全部失效，只剩 firecrawl
# （慢 12 倍且耗额度）。
# 现在改为：**连续** PROXY_FAIL_THRESHOLD 次失败才冷却，任一次成功即清零。
# 这样“代理真挂”仍会被隔离，而单个目标站点的故障不会牵连其他源。
PROXY_FAIL_THRESHOLD = 3


def _cloud_disabled():
    """`MW_NO_CLOUD=1`：**彻底**关掉云端兜底（firecrawl / keenable）。

    与 `MW_PROBE_NO_CLOUD` 的区别：那个只对 `probe=True` 的调用生效
    （探针不该白吃额度），这个对**所有**调用生效 —— 给"要拿真实数据、
    但绝不能花额度"的场景用：

    · **变异回归**：每个变异体跑一轮完整自检，426 轮 × 每轮 1~3 次云端
      调用 = 白烧几百次额度，还会让 firecrawl 撞上"11 req/min"限流、
      把基线判脏。关掉之后自检走**免费**路径（东财直连不通时落到
      腾讯/新浪），基线反而更稳。
    · 离线/无凭据自检（`MW_SKIP_AI_PROBE` 同族用法）。

    语义是"**不花钱**"，不是"**不出数据**"：`cj()` 的兜底链里代理层
    （本机局域网，不耗额度）仍然照走；关掉的只有 firecrawl / keenable
    这两家按量计费的云端出口。生产**不要**设这个变量（它会让第三级
    兜底彻底消失）。
    """
    return os.environ.get("MW_NO_CLOUD") == "1"


def firecrawl_get(url, timeout=None, _gw_retry=True, probe=False):
    if _cloud_disabled():
        return None        # MW_NO_CLOUD=1：不走按量计费的云端出口
    """经 firecrawl 云端抓取 URL，返回**原始文本**；不可用/失败返回 None。

    通用能力：任何 HTTP 抓取都能用，不限于 JSON 接口。
    调用方负责解析与校验。
    """
    if time.time() < _fc_fail_get():
        return None                                  # 冷却期内
    if not (os.path.exists(_FIRECRAWL_NODE) and os.path.exists(_FIRECRAWL_CLI)):
        return None
    _to = timeout or FIRECRAWL_TIMEOUT
    # ⚠️ 节流放在**真的要用 firecrawl 时**才付：上面的冷却与可用性闸门
    # 已提前返回，不会白等。见 `FIRECRAWL_MIN_INTERVAL` 的账。
    _fc_pace()
    try:
        r = subprocess.run(
            # ⚠️⚠️ 2026-11-23（P0，数据正确性）：**必须 `--max-age 0` 禁掉云端缓存**。
            #
            # `[实测]` firecrawl CLI 默认**按 URL 缓存**响应。行情 URL
            # （同一批 secids + 同一串 fields）**每轮完全一样**，于是第一次
            # 兜底成功之后，后续每一轮拿到的都是**同一份旧响应**，
            # 而 `quotes()` 看到的是"完整的、新鲜的、有限正数"的行情 ——
            # `_valid_quotes` / 新鲜度闸门**全部拦不住**（时间戳也是旧的但
            # 没有任何闸门拿它跟墙上时钟比）。
            #
            # 当天后果（2026-11-23，生产实据）：
            #   10:51 第一次走 firecrawl 兜底，缓存了当时的行情
            #   10:51 ~ 15:07 每一轮都返回这份缓存
            #   -> 15:07「收盘定局」播报：上证 -1.39%（3484.63）、
            #      创业板指 -0.59%（2199.12）、成交 2798 亿
            #   而真实收盘：上证 **+0.15%**（3538.95）、
            #      创业板指 **+3.08%**（2280.20）、成交 **7385 亿**
            #   方向完全反了 —— 涨被报成跌，用户拿新闻一对就发现了。
            #
            # 证据（同一 URL，唯一差别是有无缓存破坏参数）：
            #   原样              -> f2=3484.63 f3=-1.39   ← 10:51 的旧值
            #   &_cb=zz9911      -> f2=3538.95 f3=+0.15   ← 真值
            #   --max-age 0       -> f2=3538.95 f3=+0.15   ← 真值（采用这个）
            #
            # 为什么是 P0 而不是"数据略旧"：缓存让**陈旧数据伪装成实时数据**，
            # 而本仓库所有闸门（完整性/合理性/新鲜度）都只检查"形状对不对"，
            # 没有一条检查"这是不是几分钟前那份"。禁用缓存是唯一正确的修法 ——
            # 兜底层的价值就是"拿到此刻的真值"，缓存直接摧毁了这个前提。
            #
            # ⚠️ 不加缓存破坏参数（`&_cb=`）而用 `--max-age 0`：
            # 前者会让 URL 每轮都不同，白白打穿 firecrawl 的**正常**去重，
            # 也无谓地拉长 URL；后者是官方语义，明确表达"不要缓存"。
            [_FIRECRAWL_NODE, _FIRECRAWL_CLI, "scrape", "--format", "rawHtml",
             "--max-age", "0", url],
            capture_output=True, text=True, timeout=_to)
    except Exception as e:
        # ⚠️⚠️ 2026-11-24（P1，实测）：**超时不是源故障**，不能套 900s。
        # `[实测]` 13:09:00 `TimeoutExpired: ... timed out after 40 seconds`
        # -> 900s 冷却 -> 13:09~13:24 整整 15 分钟板块数据全无。
        # 一次 40 秒的超时罚 900 秒，是 22 倍过度惩罚。改走递增冷却。
        # ⚠️ 2026-12-03（审查 P2-1）：探针失败**不写**生产冷却/计数 ——
        # 自检的逐台健康探测不能把盘中生产兜底按停。
        if not probe:
            _dl, _n = _fc_fail_bump()
            log(f"firecrawl 调用异常: {type(e).__name__}: {str(e)[:120]} —— "
                f"第 {_n} 次连续失败，冷却 {_dl}s"
                f"（{FC_ESCALATE_BASE}s 起、连续失败递增至 {FC_ESCALATE_MAX}s）",
                "FEED")
        return None
    out = (r.stdout or "").strip()
    _raw = out          # 未剥壳原文，供网关 5xx 识别（见下方 _FIRECRAWL_GW_RE）
    if not out:
        # ⚠️2026-11-23：**限流**要单独识别。它既不是网络故障、也不是
        # 站点问题，而是"这一分钟额度用完了"，60 秒后就恢复。
        # 原先并入通用失败套 900s 冷却，等于一次限流毁掉 15 分钟的
        # 全部东财取数（板块列表因此静默截断到 400/554）。
        _err = (r.stderr or "")
        if "Rate limit" in _err or "rate limit" in _err:
            log(f"firecrawl **限流**（不是故障）：{_err.strip()[:120]!r} —— "
                f"冷却 {FIRECRAWL_RATE_LIMIT_COOLDOWN}s 后重试；"
                f"本轮该接口的数据会缺失/不完整", "FEED")
            if not probe:
                _fc_fail_set(time.time() + FIRECRAWL_RATE_LIMIT_COOLDOWN)
            return None
        if not probe:
            _dl, _n = _fc_fail_bump()
            log(f"firecrawl 无输出 rc={r.returncode} stderr={_err[:120]!r} —— "
                f"第 {_n} 次连续失败，冷却 {_dl}s", "FEED")
        return None
    # ⚠️ CLI 会先打印一行 `Scrape ID: xxx`，必须剥掉，否则调用方的
    # json.loads / 正则解析全部失败 —— 而失败会被当成"兜底也拿不到"，
    # 于是这层兜底**看起来永远无效**。
    lines = out.splitlines()
    if lines and lines[0].startswith("Scrape ID:"):
        out = "\n".join(lines[1:]).strip()
    # ⚠️ 还要剥 **HTML 外壳**。firecrawl 把非 HTML 的响应也包一层文档骨架：
    #     <html><head><meta ... charset=GBK></head><body>v_sh000001="1~上证指数~…
    # 而 `feeds._curl` 的调用方（from_tencent / from_sina / from_baidu）
    # 期望的是**裸文本**，按行首 `v_` / `var hq_str_` 匹配。
    # `[实测]` 带外壳喂给 from_tencent -> **返回 {}**，
    # 即"兜底拿得到数据却用不上"，比不兜底更隐蔽（日志说成功，数据是空的）。
    # 只剥**包裹整段的** `<html>…<body>` / `</body></html>`，
    # 中间内容原样保留（正则不用 DOTALL 贪婪，避免吃掉正文里的标签）。
    _m = re.match(r"\s*<html[^>]*>.*?<body[^>]*>(.*)</body>\s*</html>\s*$",
                  out, re.S | re.I)
    if _m:
        out = _m.group(1).strip()
    # ⚠️⚠️ 2026-11-24（P1）：网关 5xx 必须与"源故障"分开处置。
    #
    # 判据放在**剥完外壳之前**用整段原文匹配（`_raw`），因为剥壳只认
    # `<html>…<body>…</body></html>` 的完整包裹；502 页的骨架可能不完整，
    # 剥不掉时 `<title>` 还在正文里 —— 用剥后的 `out` 匹配会漏。
    if _FIRECRAWL_GW_RE.search(_raw):
        # ⚠️⚠️ 2026-11-24（P1，实测）：网关抖动要**就地重试**，不能立刻武装冷却。
        #
        # `[实测]` 13:35:04：扫描进行到 `clist(m:90+t:2)` 第 2 页时撞上一次
        # 网关 5xx -> 武装 120s 冷却 -> 而本轮剩下的 17 页全部在 0.0s 内
        # 空回（日志里连着 10 条「firecrawl 正在冷却，重试无意义」）。
        # 结果：13:35 那条推送里**板块整段缺失**、`hot` 候选池为空。
        #
        # 一次几秒的抖动毁掉整轮 19 页 —— 冷却时长改到 120s 并没有解决这个，
        # 因为 120s 仍然比"剩余扫描时间"长。真正的修法是：**别让它停机**。
        # 网关抖动通常几秒内自愈（今早实测同一 URL 连打 23 次全成功），
        # 所以先睡几秒重试一次，成功就继续；仍失败才认账、武装冷却。
        #
        # 代价上限：每次扫最多被拖 `FIRECRAWL_GW_RETRY_DELAY` 秒（默认 8s），
        # 仍在 DATA_BUDGET=120s 之内；而收益是整轮数据不丢。
        if _gw_retry:
            log(f"firecrawl **网关 5xx**（瞬时抖动，不是东财故障、也不是额度）"
                f"—— 就地重试 1 次（等 {FIRECRAWL_GW_RETRY_DELAY}s），"
                f"**不武装冷却**：冷却会让本轮剩余分页全部作废", "FEED")
            time.sleep(FIRECRAWL_GW_RETRY_DELAY)
            return firecrawl_get(url, timeout=timeout, _gw_retry=False,
                                 probe=probe)
        log(f"firecrawl **网关 5xx** 重试后仍失败 —— 武装 "
            f"{FIRECRAWL_GATEWAY_COOLDOWN}s 冷却（真故障了，不是抖动）", "FEED")
        if not probe:
            _fc_fail_set(time.time() + FIRECRAWL_GATEWAY_COOLDOWN)
        return None
    # ⚠️ 成功一次 -> 连续失败计数清零（见 `_fc_ok`）。
    # 没有这一步，递增冷却会变成"只要历史上连续失败过 8 次，
    # 以后每次失败都直接罚满 900s" —— 惩罚永不衰减。
    _fc_ok()
    # ⚠️ 2026-12-17（评审 P3）：**成功记账挪到这里**（拿到正文就算），
    # 不再只挂在 `firecrawl_json` 的解析成功分支上 —— `feeds._curl` 走的是
    # 本函数的 raw-text 路径（不解析 JSON），那条路上成功一次都不记，
    # 而失败必记 fail → 通道成功率被系统性低估。
    return out or None


def _strip_fence(txt):
    """剥掉 ```json / ``` 围栏（keenable 的取回内容**有时**会被包一层）。

    `[实测]` 2026-12-15 12:55:30 / 14:05:31 / 14:20:23 三条：

        keenable 返回非 JSON: '```json\n{"rc":0,"svd":177622158,…'

    **内容本身是好的**（`{"rc":0,"data":{…}}` 一应俱全），只是被
    `` ```json `` 和收尾的 `` ``` `` 包住了。原实现直接 `json.loads` →
    失败 → 记一条「非 JSON」→ **武装 120s 冷却**。于是"兜底就在手里，
    我们自己把它扔了"，而那三轮恰好是主源被出口 DPI 拦、最需要兜底的时候
    （10:33 那轮 300/576 的成因之一）。

    全日志共 53 次（12-15 还有 7 次）。这不是服务端的错，是我们的解析太脆。
    只剥**首行**是围栏、**末行**也是围栏的情形；剥完仍不是 JSON 就照旧失败，
    不放宽别的判据。
    """
    if not isinstance(txt, str):
        return txt
    _t = txt.strip()
    if not _t.startswith("```"):
        return txt
    _lines = _t.split("\n")
    if len(_lines) < 2:
        return txt
    # 首行已由上面 `_t.startswith("```")` 保证过是围栏，这里只解析语言标记
    _head = _lines[0].strip()
    # 只认 ` ``` ` 与 ` ```json `。别的语言标记（```html/```text）
    # 里几乎不可能装的是东财 JSON，放宽没有收益（万一装的是真 JSON，
    # 那是巧合，`json.loads` 之后照样要过形状校验）。
    if _head[3:].strip().lower() not in ("", "json"):
        return txt
    # 末行必须是 ``` 才能确认是成对围栏
    if _lines[-1].strip() != "```":
        return txt
    return "\n".join(_lines[1:-1]).strip()


def firecrawl_json(url, timeout=None, probe=False):
    if _cloud_disabled():
        return None        # MW_NO_CLOUD=1：不走按量计费的云端出口
    """经 firecrawl 取 JSON 并解析；失败返回 None。供 cj() 的兜底使用。"""
    txt = firecrawl_get(url, timeout=timeout, probe=probe)
    if not txt:
        return None
    txt = _strip_fence(txt)
    try:
        d = json.loads(txt)
    except Exception:
        # ⚠️ 解析失败同样要**武装冷却**。原先只记日志就 return，
        # 于是网关持续故障时每一轮、每一次调用都重新付一次
        # firecrawl 往返（实测 3.24s）。`[实测]` 2026-09-29：
        # 单日 18 次失败全部未武装冷却。
        # ⚠️ 2026-11-24：改走**递增**冷却（同 firecrawl_get 的两处通用分支）。
        if not probe:
            _dl, _n = _fc_fail_bump()
            log(f"firecrawl 返回非 JSON: {txt[:120]!r} —— "
                f"第 {_n} 次连续失败，冷却 {_dl}s", "FEED")
        return None
    # ⚠️ 形状校验同 proxy_json：502 页正文是 `502`，json.loads 成功返回 int。
    # 不校验的话"错误页"会被当成"兜底成功"返回给调用方。
    if not isinstance(d, dict):
        if not probe:
            _dl, _n = _fc_fail_bump()
            log(f"firecrawl 返回非对象 JSON（{type(d).__name__}）: {txt[:120]!r} —— "
                f"第 {_n} 次连续失败，冷却 {_dl}s", "FEED")
        return None
    # ⚠️ 2026-12-17（复评 P2）：成功记账必须与"失败记账"**互斥**。
    # 上一版把 ok 记在 `firecrawl_get` 里（拿到正文就算），而 JSON 解析失败
    # 又走 `_fc_fail_bump` 记一次 fail —— 同一次请求 ok+fail 各记一次，
    # 一个"永远返回非 JSON"的通道会显示 50% 成功（下限被人为抬高）。
    # 现在 ok 只记在**解析成功**这里；raw-text 路径的成功由调用方
    # （`feeds._curl`）自己记。
    if not probe:
        _fb_stat("firecrawl", True)
    return d


# ---------- keenable 云端兜底（第三级，2026-12-03） ----------
#
# 为什么加：firecrawl 一直是唯一的云端出口，而它**自己也会挂**。
# `[实测]` 2026-12-03 11:40~12:02：本机到东财 http/https 全部空回复，
# firecrawl 网关连续 5xx 进入冷却 —— 直连、代理、云端同时不可用，
# collect 每轮 `no_data` 整轮跳过，pending 冻结在 11:08。
# keenable 从它自己的云端出口抓取，两次实测都能取到东财 JSON
# （http push2his 2.4s、https push2 5.5s），返回 `content` 即**原始正文**，
# 调用方照常 json.loads。
#
# ⚠️ 与 firecrawl 的 `--max-age 0` 同型的坑：`keenable fetch` 默认接受
# **云端存的旧副本**（`--max-age-hours` 不传时按服务端默认），行情 URL
# 每轮完全相同，吃缓存会让旧价格伪装成实时 —— 必须显式
# `--max-age-hours 0` 读实时页。
def _which_cli(name, extra_dirs=()):
    """`shutil.which` + 常见安装目录回退。

    ⚠️ 2026-12-03（审查 P1）：`com.mison.marketcollect` 与
    `com.mison.marketselfcheck` 的 plist **没有** EnvironmentVariables，
    launchd 用默认 PATH `/usr/bin:/bin:/usr/sbin:/sbin` —— 不含
    `/usr/local/bin`。于是 `shutil.which("keenable")` 在 collect/selfcheck
    里恒为空：collect 的第三级兜底整层失效（11:40 no_data 救不回来），
    自检的 [网络降级链] 每天报「keenable CLI 缺失」。与 firecrawl 的
    `_nvm_bin` 同因：**不能依赖进程 PATH**。显式候选目录兜底。
    """
    _p = shutil.which(name)
    if _p:
        return _p
    for _d in extra_dirs:
        if not _d:
            continue
        _c = os.path.join(_d, name)
        if os.path.isfile(_c) and os.access(_c, os.X_OK):
            return _c
    return ""


_KEENABLE_CLI = _which_cli("keenable", (
    "/usr/local/bin",
    os.path.expanduser("~/.local/bin"),
    "/opt/homebrew/bin",
))
KEENABLE_TIMEOUT = 60           # 单次抓取上限（实测 2.4~5.5s，留足余量）
# 每个进程最多发起几次。兜底只在直连/代理/firecrawl 全败时才走，而全站
# 故障的一轮可能有十几条 URL。`[实测]` 12-03 12:17 那轮 quotes 一项就
# 用掉 8 次（21 个标的逐个取），随后 clist 首页已经没有额度 —— 板块仍缺。
# 24 次覆盖 quotes + clist 两个 fs 首页 + 少量关键位，仍在 240s 数据预算内
# （每次云端往返 2.4~5.5s）；真正的成本上限由下面的**当日额度**兜底。
KEENABLE_MAX_CALLS = 24
# target_unreachable 的就地重试间隔（秒）。keenable 的错误体明确写
# "often transient: wait a few seconds and retry"；只对 target_error 重试
# 一次，其余失败（鉴权/额度/格式）重试无意义。测试置 0 以免真睡。
KEENABLE_RETRY_DELAY = 2
# 当日总调用上限（跨进程落盘）。每次 fetch 1 credit（约 $0.004），
# 1500 次/日 ≈ $6：足以覆盖一整天的全站故障，又不会让一次持续故障
# 把余额烧穿（余额 ~99200）。并发下允许少量超发 —— 这是成本上限，
# 不是账本，不值得为它引入锁。
KEENABLE_DAILY_CAP = 1500
_KC_USAGE_FILE = p_cache("keenable_usage.json")
_KC_FAIL_FILE = p_cache("keenable_fail.json")
# 冷却口径与 firecrawl **同源**（同为云端兜底商、失败形态同类：5xx/超时/
# 不可达）。不抄字面量，避免"同一真值两份"。
_KC_ESCALATE_BASE = FC_ESCALATE_BASE
_KC_ESCALATE_MAX = FC_ESCALATE_MAX
_kc_calls = [0]                 # 本进程已发起的 keenable 抓取次数


def _kc_fail_get():
    """读 keenable 冷却截止时刻（跨进程）。失败/损坏一律返回 0.0。"""
    try:
        _d = _load_json(_KC_FAIL_FILE, {}) or {}
        return float(_d.get("until") or 0.0)
    except Exception:
        return 0.0


def _kc_fail_bump():
    """按连续失败次数递增冷却（与 `_fc_fail_bump` 同款）。

    ⚠️ 2026-12-16：失败统计挂在这里（同 `_fc_fail_*` 的理由）—— 否则
    网关 5xx / 超时这类"没拿到正文"的失败不进统计，面板恒 100%（假的）。
    """
    _fb_stat("keenable", False)
    _n = 1
    try:
        _d = _load_json(_KC_FAIL_FILE, {}) or {}
        _prev = _d.get("n")
        _n = (int(_prev) + 1) if isnum(_prev) and int(_prev) >= 1 else 1
    except Exception:
        _n = 1
    _delay = min(_KC_ESCALATE_BASE * (2 ** (_n - 1)), _KC_ESCALATE_MAX)
    try:
        _atomic_write_json(_KC_FAIL_FILE,
                           {"until": time.time() + _delay,
                            "n": _n,
                            "t": datetime.datetime.now().strftime(
                                "%Y-%m-%d %H:%M:%S")})
    except Exception:
        pass
    return _delay, _n


def _kc_usage_take():
    """占用一次当日额度；已达上限返回 False。

    并发下允许少量超发（读-改-写无锁）：这是**成本上限**，不是精确账本。
    日期变了自动重置 —— 与 `rate.json` 的日切同款语义。
    """
    _today = datetime.date.today().isoformat()
    try:
        _d = _load_json(_KC_USAGE_FILE, {}) or {}
    except Exception:
        _d = {}
    if not isinstance(_d, dict) or _d.get("date") != _today:
        _d = {"date": _today, "n": 0}
    _n = int(_d.get("n") or 0)
    if _n >= KEENABLE_DAILY_CAP:
        return False
    _d["n"] = _n + 1
    try:
        _atomic_write_json(_KC_USAGE_FILE, _d)
    except Exception:
        pass
    return True


def _kc_ok():
    """成功一次 -> 连续失败计数清零（只清 n、不动 until，同 `_fc_ok`）。"""
    try:
        _d = _load_json(_KC_FAIL_FILE, {}) or {}
        if isinstance(_d, dict) and _d.get("n"):
            _d["n"] = 0
            _atomic_write_json(_KC_FAIL_FILE, _d)
    except Exception:
        pass


def _keenable_argv(url):
    """构造 keenable CLI 参数。单独成函数是为了让「必须禁缓存」可被测试
    逐字断言 —— 这个参数一旦漏掉，兜底就会把旧行情当实时（见上方注释）。"""
    return [_KEENABLE_CLI, "fetch", "--json",
            "--max-age-hours", "0",      # ⚠️ 禁缓存：行情 URL 每轮相同
            "--max-chars", "400000",     # 默认 5 万会截断大页 clist
            url]


def _keenable_exec(argv, timeout):
    """subprocess 缝：测试替换它，保证回归**绝不真的发云端请求**。"""
    return subprocess.run(argv, capture_output=True, text=True,
                          timeout=timeout)


def keenable_get(url, timeout=None, probe=False):
    if _cloud_disabled():
        return None        # MW_NO_CLOUD=1：不走按量计费的云端出口
    """经 keenable 云端抓取 URL，返回**原始文本**；不可用/失败返回 None。

    与 `firecrawl_get` 同接口，供 `_fallback_get` 与 `feeds._curl` 使用。
    冷却、递增失败计数、每进程上限都在这里；失败不抛异常。
    """
    if time.time() < _kc_fail_get():
        return None                              # 冷却期内
    if not _KEENABLE_CLI or not os.path.exists(_KEENABLE_CLI):
        return None
    _to = timeout or KEENABLE_TIMEOUT
    for _attempt in (1, 2):
        if _kc_calls[0] >= KEENABLE_MAX_CALLS:
            _daily_log_once("keenable-cap", "kcfallback",
                            f"keenable 本轮已达 {KEENABLE_MAX_CALLS} 次上限，"
                            f"后续 URL 不再走该通道（数据预算与成本双重保护；"
                            f"缺失数据按既有披露路径呈现）")
            return None
        if not _kc_usage_take():
            _daily_log_once("keenable-daily-cap", "kcfallback",
                            f"keenable 当日额度已达 {KEENABLE_DAILY_CAP} 次上限，"
                            f"今日剩余请求不再走该通道（保护云端余额；"
                            f"缺失数据按既有披露路径呈现）")
            return None
        _kc_calls[0] += 1
        try:
            r = _keenable_exec(_keenable_argv(url), _to)
        except Exception as e:
            if not probe:
                _dl, _n = _kc_fail_bump()
                log(f"keenable 调用异常: {type(e).__name__}: {str(e)[:120]} —— "
                    f"第 {_n} 次连续失败，冷却 {_dl}s", "FEED")
            return None
        out = (r.stdout or "").strip()
        if not (r.returncode != 0 or not out):
            break                              # 成功出包，去解析
        # ⚠️⚠️ 2026-12-03（实测）：失败时 keenable 把**错误 JSON 打在
        # stdout**，stderr 只有一行给人看的 `error: …`：
        #   stdout: {"error":"Bad gateway","type":"target_error",
        #            "code":"target_unreachable",...}   rc=6
        #   stderr: error: Bad gateway: The target page could not be reached...
        # 原实现只解析 stderr 首行 → json 解析失败 → `_typ` 恒为空，
        # 于是 target_error 的特殊处置在生产里是**死代码**：每次失败都按
        # 通道故障罚 120s（12:29/12:40/13:00 的板块缺失都是这条链）。
        # 解析顺序：stdout 优先，stderr 兜底（不同版本/包装脚本可能换流）。
        _typ = ""
        for _src_txt in (out, (r.stderr or "").strip()):
            if not _src_txt:
                continue
            try:
                _ej = json.loads(_src_txt.splitlines()[0])
            except Exception:
                continue
            if isinstance(_ej, dict):
                _typ = str(_ej.get("type") or _ej.get("code") or "")
                if _typ:
                    break
        # ⚠️ 2026-12-03：`target_unreachable` 是**这个 URL** 的问题
        # （云端出口到目标站），不是 keenable 通道故障。处置必须分两层：
        #   · 就地重试一次（错误体自己写 "retrying is reasonable"）；
        #   · 仍失败则**只为该 URL 返回 None，不武装 provider 级冷却** ——
        #     否则一次 clist 页失败会把同轮后续请求（包括最关键的板块
        #     行情）全部挡在门外。`[实测]` 12:53 生产轮：quotes 拿到
        #     9/9 指数后，板块请求撞上刚被武装的冷却，12 个板块整段缺失。
        # 鉴权/额度/格式才是通道故障，重试无意义、直接记账冷却。
        # ⚠️ 2026-12-03（审查 P2）：某版本错误体可能只给
        # `{"code":"target_unreachable"}` 而省略 `type`；只认 `target_error`
        # 会让它落进通道失败分支、冷却 120s，同轮后续 URL（含板块行情）
        # 全被挡 —— 正是这次要消灭的形态。两种标识都认。
        if _typ in ("target_error", "target_unreachable"):
            if _attempt == 1:
                _daily_log_once("keenable-target-retry", "kcfallback",
                                f"keenable target 不可达（瞬时抖动，不是额度）"
                                f"—— 就地重试 1 次（等 {KEENABLE_RETRY_DELAY}s）")
                time.sleep(KEENABLE_RETRY_DELAY)
                continue
            _daily_log_once("keenable-target-error", "kcfallback",
                            f"keenable 无法到达目标 URL（target_error，"
                            f"不是通道故障）—— 该 URL 本轮放弃，"
                            f"**不冷却通道**，其它 URL 仍可兜底")
            return None
        if not probe:
            _dl, _n = _kc_fail_bump()
            log(f"keenable 抓取失败 rc={r.returncode}"
                + (f" type={_typ}" if _typ else "")
                + f": {(r.stderr or '')[:120]!r} —— "
                  f"第 {_n} 次连续失败，冷却 {_dl}s", "FEED")
        return None
    try:
        _d = json.loads(out)
    except Exception:
        if not probe:
            _dl, _n = _kc_fail_bump()
            log(f"keenable 输出非 JSON: {out[:120]!r} —— "
                f"第 {_n} 次连续失败，冷却 {_dl}s", "FEED")
        return None
    if not isinstance(_d, dict) or not isinstance(_d.get("content"), str) \
            or not _d["content"].strip():
        # 形状校验：错误响应是 {"error": …, "type": …}，没有 content。
        # 不校验会把错误页当成"兜底成功"喂给调用方（同 firecrawl 的 502 页）。
        if not probe:
            _dl, _n = _kc_fail_bump()
            log(f"keenable 返回无 content: {out[:120]!r} —— "
                f"第 {_n} 次连续失败，冷却 {_dl}s", "FEED")
        return None
    _kc_ok()
    # 同 firecrawl：成功记账在"拿到正文"处（raw-text 与 JSON 两条路都算）。
    return _d["content"]


def keenable_json(url, timeout=None, probe=False):
    if _cloud_disabled():
        return None        # MW_NO_CLOUD=1：不走按量计费的云端出口
    """经 keenable 取 JSON 并解析；失败返回 None。供 `_fallback_get` 使用。"""
    txt = keenable_get(url, timeout=timeout, probe=probe)
    if not txt:
        return None
    # ⚠️ 2026-12-16：先剥围栏再解析 —— 否则"内容好、只是包了 ```json"
    # 会被当成失败并武装冷却（12-15 共 7 次，且都在最需要兜底的轮次）。
    txt = _strip_fence(txt)
    try:
        d = json.loads(txt)
    except Exception:
        if not probe:
            _dl, _n = _kc_fail_bump()
            log(f"keenable 返回非 JSON: {txt[:120]!r} —— "
                f"第 {_n} 次连续失败，冷却 {_dl}s", "FEED")
        return None
    if not isinstance(d, dict):
        if not probe:
            _dl, _n = _kc_fail_bump()
            log(f"keenable 返回非对象 JSON（{type(d).__name__}）: {txt[:120]!r} —— "
                f"第 {_n} 次连续失败，冷却 {_dl}s", "FEED")
        return None
    # 同 firecrawl：ok 只记在解析成功处（与 fail 互斥）
    if not probe:
        _fb_stat("keenable", True)
    return d


def _cloud_fallback_down():
    """**两家云端兜底都**不可用（冷却中或 CLI 缺失）时为 True。

    只用于「重试这一页还有没有意义」：只要 firecrawl / keenable 还有一家
    可用，重试就可能经云端拿到数据；两家都不可用时 `cj()` 才会 0.0s 空回。
    ⚠️ 2026-12-03：此前这个判据只看 firecrawl 冷却 —— keenable 接入后
    那个假设失效（firecrawl 冷却期间 keenable 仍可能取到数据）。

    只看**冷却**，不看 CLI 是否安装：CLI 缺失时 `firecrawl_get` /
    `keenable_get` 只做一次文件存在检查就空回，重试的代价可以忽略；
    把"没装"也算成"云端全灭"会让无 CLI 的环境（CI/容器）行为与生产分叉。
    """
    _fc = time.time() < _fc_fail_get()
    _kc = time.time() < _kc_fail_get()
    return _fc and _kc


def cj(url, ref=REF_EM, retries=3, timeout=20, limit=True, probe=False,
       cloud=True):
    """curl 取 JSON（python urllib 会被东财封，必须用 curl 子进程）。
    带限流、指数退避、熔断。直连全败时经 firecrawl 云端兜底。

    `probe=True`：**只读可达性探测**（供 `feeds.health()` 检测源是否恢复）。
    · 绕过 `_host_dead` 的冷却放行一次直连 —— 否则指数退避封顶 1 小时，
      源恢复后自检还要盲报 ❌ 一小时（`[实测]` 2026-12-03 10:00：4 台里
      3 台直连 200，health 仍因死主机冷却 + firecrawl 冷却报 ❌）；
    · 失败时**不写死亡戳、不计主机失败、不记站点连击** —— 探针不该把
      生产熔断状态推得更深；
    · 成功路径照常 `_clear_dead()` / `_site_reset()`，这样恢复能被立刻发现。
    """
    # ⚠⚠ 2026-11-17（Codex 审查 + 本地复核）：**判死键必须与 `_host_key()`
    # 同源**。原实现是 `url.split("/")[2]`（**裸主机名，不含协议**），
    # 而候选排序/健康度用的是 `_host_key()`（协议 + 主机名）。
    #
    # 后果：`EM_HTTPS` 与 `EM_HTTP` 是同一台主机的两种协议（本文件
    # `_host_key` 的长注释就是为区分它们而写的，2026-11-10 已修过排序侧），
    # 但 `cj()` 这一侧一直没跟上 —— HTTPS 失败一次就把裸主机名写进
    # dead_hosts.json，于是 **HTTP 直连也一起被跳过整个冷却期**，
    # 与"两种协议分别计健康度"的设计直接矛盾。
    # 今天（东财 HTTPS 抖动）正好踩中：一台协议失败，两个协议一起哑。
    #
    # 用 `_host_key()` 之后两侧键一致：HTTPS 死了不影响 HTTP 候选，
    # 反之亦然。`PERMANENTLY_DEAD` 里存的是**裸主机名**（push2delay），
    # 所以下面那道永久封锁闸用 `_host_of()` 单独判，不受影响。
    host = _host_key(url) if "//" in url else None
    # 被封锁的主机短时间内不再重试：主源 push2delay 已永久 exit 52，
    # 每轮 3 次重试纯属浪费（3 函数 × 3 重试 × 66 轮 = 594 次/天白费请求）
    #
    # ⚠️ 但**不能直接 return None** —— 那样会把下面那道 firecrawl 兜底
    # 一起短路掉，兜底代码变成死代码（"闸门在 ≠ 闸门生效"的老毛病）。
    # `[实测]` 2026-09-29：两台东财主机都被标死后，`cj()` 耗时 0.0s 直接返回
    # None，兜底从未被调用 —— 而这恰恰是**最需要兜底**的场景
    # （主机被判死 = 直连持续不通）。
    # 改为：跳过重试循环，但仍走兜底。
    # ⚠️ `PERMANENTLY_DEAD` 必须在这里也判一次 —— 原先只判 `_host_dead`，
    # 而 `_host_dead` 有 **30 分钟 TTL**（DEAD_TTL，会自愈），
    # ⚠️ 2026-12-18：`cloud=False` = **只走直连（含重试），不碰代理与云端**。
    #
    # 为什么需要：量比自算的 K 线走 `http://push2his.eastmoney.com`，而容器
    # 出口被封后它必判死；判死后 `cj` 会按设计走 `_fallback_get`（代理→
    # firecrawl→keenable），**每次 5~9 秒且付费**。`[实测]` 12-18 10:03
    # 那一轮 22 个板块逐个烧，80s 量比预算瞬间归零，日志刷出 22 条
    # 「量比取数预算耗尽（剩 1.0s），板块 BKxxxx 放弃自算」—— 而这 22 次
    # 付费调用最后全部白费（量比退回免费的接口 `f10`，见 analyze 的三态）。
    #
    # 调用方的语义是「有了更好、没有也有真值兜底」，所以这种"锦上添花"的
    # 取数**不该**按主数据链的强度去兜底。`cloud=False` 把这条差异显式化：
    # 直连拿不到就返回 None，让上层退回 `f10`，而不是花钱买一个它本来
    # 就能免费拿到的近似值。
    #
    # ⚠️ 不要扩大用途：行情/板块/成分股这些**没有等价免费替代**的数据
    # 必须保留云兜底，否则就是静默降级。它只给"有免费兜底物"的锦上添花
    # 型取数用。
    #
    # `PERMANENTLY_DEAD` 只在下方的 `_fallback_get` 里生效。
    # 于是每过 30 分钟 TTL 一过期，`_host_dead` 变 False，本函数就**重新直连
    # 那台按主机名被永久封锁的主机**，跑满 3 次重试 + 指数退避（0.5/1/2s），
    # 再记一次主机失败、再一次熔断日志。
    # `[实测]` 2026-09-30：当天 2 次 `主机 push2delay 1 小时内失败 6 次，熔断`
    # （10:01:57 / 11:07:24），而它**本就不该被请求**。
    # 这正是本文件上方注释批评过的"闸门在 ≠ 闸门生效"——
    # 兜底路径挡住了，直连路径没挡。
    # ⚠️ 2026-11-17：`host` 现在是 `_host_key(url)`（协议+主机名），
    # 而 `PERMANENTLY_DEAD` 里存的是**裸主机名** —— 必须用 `_host_of()`
    # 单独取出来比对，否则永久封锁闸会静默失效（`"https://push2delay…"`
    # 永远不等于 `"push2delay.eastmoney.com"`）。
    _bare_host = _host_of(url) if "//" in url else None
    # ⚠️ 传给 `_fallback_get` 的必须是**裸主机名**：它内部用
    # `if host in PERMANENTLY_DEAD` 做永久封锁闸，而该集合存的是裸名。
    # 传含协议的 `_host_key()` 过去，那道闸会永远不成立（集合里没有
    # "https://…" 这样的键）→ 被封的主机照样白付一次代理+firecrawl。
    # 自检当场抓到了这一点：「cj() 对永久封锁主机仍发起了 1 次 curl
    # —— PERMANENTLY_DEAD 未在直连路径生效」（2026-11-17）。
    #
    # ⚠️ 说明必须放在 if **之前**：自检用 AST 断言这个早退分支的
    #     第一条语句就是 `return _fallback_get(...)`（防"兜底链断了"），
    #     把注释塞进 body 里会改变 body[0] 的行号关系而被判违规。
    # **站点级短路**（2026-12-01）：同一站点、同一协议下已有多台主机失败时，
    # 不再逐台直连 —— 那些请求注定失败，只会把取数预算烧光（测得 136s/120s，
    # AI 只剩地板值）。判据与留痕见 `_site_strike`。
    #
    # ⚠️ 放在 `_host_dead` 那道闸**之前**：站点不可达是更强的判断，
    # 直连连"死了但可以兜底"也不该走。
    #
    # ⚠⚠ 2026-12-03（TUN 宿主机适配）：**短路的是直连，不是云端兜底**。
    # 原实现在这里 `return SITE_DOWN`，把 firecrawl 一起跳过了。这个前提
    # 只在"东财封了本机出口 IP"时成立；而 TUN/透明代理宿主机上失败发生在
    # **本机到站点的那段路径**（TLS 被 RST），firecrawl 的出口与本机无关，
    # 往往照样取得到。`[实测]` 2026-12-03 本机：`https://push2` 与
    # `https://push2delay` 全 RST，经 firecrawl 取 clist 成功 496 行。
    # 所以这里先走兜底链；兜底也失败才返回 `SITE_DOWN`（而不是 None ——
    # 调用方据此不把主机判死）。兜底自己的冷却（firecrawl 120s 起递增）
    # 保证重复调用是廉价的。
    #
    # ⚠️ `probe=True` 也绕过这一层：自检探针要逐台验证，不能被本进程内
    # 由探针自身攒出的连击提前挡住（否则第三台恢复的主机永远不会被探到）。
    if limit and _bare_host and not probe and _site_down(host or _bare_host):
        if not cloud:
            return SITE_DOWN        # 只直连：判死即"站点不可用"，不买云端
        _sd = _fallback_get(url, ref=ref, host=_bare_host, timeout=timeout, probe=probe)
        return _sd if _sd is not None else SITE_DOWN
    if limit and host and (_bare_host in PERMANENTLY_DEAD or (not probe and _host_dead(host))):
        if not cloud:
            return None             # 只直连：主机判死就不再发（云端也不买）
        return _fallback_get(url, ref=ref, host=_bare_host, timeout=timeout, probe=probe)
    # ⚠️ 配额闸门在**重试循环之内** —— 这是刻意的，不要"优化"到循环外。
    #
    # 每次重试都会**真实发出一个 HTTP 包**，而 daily_cap=2000 的设立目的
    # 正是"防止外发请求量过大导致 IP 被封"（历史教训：约 8400 次/天被封）。
    # 所以配额必须按**包**计，而不是按"逻辑取数次数"计 —— 移出循环会让
    # 一次失败请求只扣 1 次配额却发 3 个包，配额低估真实流量、闸门失效。
    #
    # 减少配额消耗的正确做法是**减少无效发包**（见下面 except 分支对
    # 网关错误页的早退），不是改记账口径。
    #
    # ⚠️ 2026-12-03：配置了代理且目标是东财时，直连只试 **1 次**。
    # `[实测]` 出口被东财按 IP 封禁时（HTTPS/HTTP 的 /api 路径空回），
    # 3 次重试 × 20s 超时会把整轮扫描预算（85s）烧在第一页 —— 13:27 的
    # clist 扫描因此只拿到 94/1058，代理根本没轮到。直连失败一次后仍会
    # 走 `_fallback_get`（代理优先），兜底能力不受影响。
    if PROXY and not probe and host and "eastmoney.com" in host:
        retries = 1
    for i in range(retries):
        # ⚠️ 2026-11-21（P1）：取数预算耗尽后**不再追加重试**。
        # 只拦 `i > 0` 与最后的兜底链，**首次尝试永远放行** ——
        # 这样"走到这里的每一次 _mark_dead 都对应一次真实发包失败"，
        # 不会把"没钱了"误记成"主机挂了"（那类假故障本文件记录过两次）。
        # `[实测]` 单次 cj 最坏链 ≈ 175s（3 次重试 60s + 代理 25s +
        # firecrawl 90s）；不拦的话，预算 120s 之外还能再拖 175s，
        # 11:42 那轮就是这么走到 300s 的。
        if i and data_expired():
            _daily_log_once(f"budget-stop-{host or ''}", "budget-stop",
                            f"取数预算已耗尽，停止重试（不再追加发包）: "
                            f"{url[:60]}")
            break
        if limit and not RL.wait(host):
            # ⚠️⚠️ 2026-11-05（P1）：必须区分**主机熔断**与**日配额耗尽**。
            # 两者原先同返回 RATE_LIMITED，而 `_try_hosts()` 收到它就直接
            # 放弃全部候选主机 —— 一台主机进 5 分钟冷却会让本轮连健康的
            # 备用主机都不再尝试（港股/板块整批缺失），日志还误报"配额耗尽"。
            # 判据用 `RL.host_open()`（纯查询、无副作用，feeds.py 同款）：
            #   · 该主机在熔断冷却中 → HOST_CIRCUIT：跳过这台、换下一台；
            #   · 否则就是日配额耗尽 → RATE_LIMITED：整轮放弃（零发包）。
            # `wait()` 自身有副作用（扣配额/sleep），不能为了判原因再调一次。
            if host and not RL.host_open(host):
                return HOST_CIRCUIT
            # ⚠️ 必须返回**可区分**的哨兵，不能返回 None。
            # None 与"主机失败"不可区分，_try_hosts() 会对它执行
            # _mark_dead + _host_stat_bump —— 实测：配额耗尽时**零网络请求**，
            # 却把两台主机都盖上 30 分钟的"死亡"戳并各记一次失败。
            # 后果不只是日志噪音：_ordered_em_hosts() 的排序键第一项就是
            # _host_dead，配额耗尽期间每轮都把主机重新标死，主机恢复后
            # 还要再等 30 分钟才会被优先选用；真实故障信号也被假失败稀释。
            # （生产实证：dead_hosts.json mtime 19:49:25，同秒 watch.log
            #   全是"备用源配额/熔断限制，跳过"，无一条真实网络失败。）
            #
            # ⚠⚠ 2026-11-10（Codex P2）：配额耗尽也要**先试代理/firecrawl**。
            # `daily_cap` 的设立理由是“防本机 IP 被封”（见上方注释），
            # 而代理出口与 firecrawl 云服务**都不占本机 IP**、也不经 `RL`。
            # 原写法直接 `return RATE_LIMITED`，把不耗 IP 的兜底通道一并短路 ——
            # 生产 2026-11-10 13:15 配额耗尽后板块/港股整段失明，
            # 而那些数据本可由代理兜住。
            _rl_fb = (_fallback_get(url, ref=ref, host=_bare_host,
                                    timeout=timeout, probe=probe)
                      if cloud else None)
            if _rl_fb is not None:
                _daily_log_once(f"quota-fb-{host or ''}", "quota-fb",
                                f"直连配额已耗尽，改走代理/firecrawl 兜底: {url[:60]}"
                                f"（本日首次）")
                return _rl_fb
            return RATE_LIMITED
        try:
            # 加进程级超时：--max-time 覆盖不了 DNS 卡死，子进程挂住会让
            # 整轮 cron 永不退出（上一轮未结束，acquire_lock 又会一直跳过）
            # `--resolve`：把本次请求钉到固定边缘 IP（见文件头「边缘 IP 钉住」
            # 一节）。URL 里仍然是域名，所以 Host/SNI/证书校验全不变。
            # 拿不到候选时 `_edge_args` 返回空列表 —— 行为与原先完全一致。
            r = subprocess.run(["curl","-s","--compressed","-A",UA,
                "-H",f"Referer: {ref}",url,"--max-time",str(timeout)]
                + _edge_args(url),
                capture_output=True, text=True, timeout=timeout + 5)
            if not r.stdout.strip():
                # **连接级失败**才轮换边缘（见 _edge_fail 的边界说明）：
                # 空响应 = rc!=0 / 被 reset / 超时，正是"这台边缘不行"。
                _edge_fail(url)
                # 站点级连击：这是**连接级**失败（空响应/rc!=0），
                # 不是服务端明确拒绝 —— 正是"站点/出口不可达"的形态。
                # 到阈值后本进程内不再直连该站点**该协议**的候选
                # （协议分键的原因见 `_site_key`：TUN 宿主机上 HTTPS 被
                # RST 而 HTTP 可通，不能互相连累）。
                # ⚠️ `probe=True` 不记连击：探针失败不该把生产熔断推得更深。
                if _bare_host and not probe:
                    _site_strike(host or _bare_host)
                raise ValueError("empty")
            d = json.loads(r.stdout)
            # ⚠️ 形状校验，与 proxy_json / firecrawl_json 同一判据。
            # `[实测]` 2026-09-29：curl 拿到网关错误页时 body 常常**恰好是
            # 合法 JSON 标量**（502 页正文就是 `502`），json.loads 不抛异常，
            # 于是错误页被当成"取数成功"返回 int 给调用方。
            # 这一处比兜底路径更危险：直连路径接着会执行
            # `RL.ok()` + `_clear_dead(host)` —— 等于**把网关故障当成
            # 主机健康**，把刚判死的主机重新救活，下一轮继续白重试。
            if not isinstance(d, dict):
                raise ValueError(f"非对象 JSON: {type(d).__name__}")
            RL.ok()
            _edge_ok(url)          # 这台边缘可用：保持钉住
            if _bare_host: _site_reset(host or _bare_host)   # 同协议桶清零（见 _site_reset）
            if host: _clear_dead(host)
            return d
        except Exception as _e:
            # ⚠️ `probe=True` 不计主机失败：探针（自检的源可达性检测）
            # 不该把生产熔断/退避推得更深。
            if not probe:
                RL.fail(host)
            # ⚠️ 失败后**立即停止重试**，不等 retries 耗尽。
            #
            # 原先无论什么原因失败都要把 retries(3) 走满、每轮退避
            # 0.5/1/2s。但失败形态是**同质**的：curl 空响应 / 非对象 JSON
            # （网关错误页）都不可能在 0.5 秒后自愈 —— 那不是抖动，是这台
            # 主机此刻就是不可用。实测 2026-09-30：push2test 整段失败时
            # 一轮里 5 个 cj 调用点各打 3 个包，**15 个外发请求里 10 个是
            # 注定失败的重复**，还把配额从同轮健康的腾讯取数里挤掉。
            #
            # 只保留**一次**重试，且仅针对"可能是瞬时抖动"的形态 ——
            # 空响应最常见于限流窗口，隔一下确有恢复的先例（生产里
            # 代理兜底 0.19s 就成功的正是这种）。非对象 JSON 是网关错误页，
            # 重试无意义，直接放弃。
            #
            # ⚠️ 节流不受影响：下面仍 sleep 一次，且 RL.wait 的
            # min_interval 也照常生效 —— 防封 IP 靠的是**请求速率**，
            # 而这里减少的是**无效请求总量**，两者同向。
            if isinstance(_e, ValueError) and "非对象 JSON" in str(_e):
                break                        # 网关错误页：重试无意义
            if i < retries - 1:
                time.sleep(0.5 * (2 ** i))   # 指数退避 0.5/1/2
    # ⚠️ `probe=True` 不判死：这次失败是自检探针，不该重置冷却计时
    # （否则每 5 分钟探一次就把指数退避永久钉在最高档）。
    if host and not probe: _mark_dead(host)
    # ---- 最后一道兜底：直连全部失败时，改从 firecrawl 云端抓 ----
    # 走到这里说明重试已耗尽（curl 空响应 / 解析失败 / 主机被判死）。
    # 请求由 firecrawl 的服务器发出，绕开本机网络 —— 用于
    # "目标站点封禁本机 IP / 本机 DNS 异常" 这类直连无法自愈的场景。
    # `[实测]` 2026-09-29：东财 push2delay/push2test 直连同时返回空，
    # 经 firecrawl 抓 push2test 拿到完整数据。
    #
    # ⚠️ 位置必须在 `_mark_dead` **之后** —— 那一步是"直连路径"的结论，
    # 兜底成功了也不该改变"直连确实不通"这个事实（否则主机不会被标死，
    # 下一轮又白白重试 3 次）。两者互不干扰。
    if limit:
        # ⚠️ 2026-11-21（P1）：预算耗尽就不再发起**云端**兜底链。
        # firecrawl 90s 是整条链里最贵的尾巴，而它只在"直连已经失败"之后
        # 才走 —— 那时预算早已耗尽，等于纯超支。
        # ⚠️ 2026-12-03：**配置了代理时不跳过** —— 本地代理实测 0.2s、
        # 不耗外部额度，`_fallback_get` 内部会把它的超时压到 ≤5s，并且
        # 预算耗尽时只试代理、不试云。原写法把代理和云一起跳过，导致
        # "直连重试烧光预算 → 代理根本没轮到"（13:27/13:30 实据）。
        if data_expired() and not PROXY:
            _daily_log_once(f"budget-no-fb-{host or ''}", "budget-no-fb",
                            f"取数预算已耗尽，跳过代理/firecrawl 兜底: "
                            f"{url[:60]}")
            return None
        # 同样必须传裸主机名（见上方 `_bare_host` 的说明）
        if not cloud:
            return None             # 只直连：直连重试用尽就收手
        return _fallback_get(url, ref=ref, host=_bare_host, timeout=timeout, probe=probe)
    return None


def _cloud_timeout(base_to, cap):
    """云端兜底那档的超时：在 `cap` 与"剩余预算"之间取最小。

    ⚠️ 2026-12-17（评审 P1）：`_fallback_get` 先把 `timeout` 钳到剩余预算，
    紧接着又写 `max(5, int(timeout)*2)` 交给 firecrawl/keenable ——
    **乘 2 把刚钳好的值又放大了**。桩实测：`data_left=10` 时
    proxy=10、firecrawl=20、keenable=20（单条链可花掉约 2 倍预算，
    三层叠加更多），直接违反本函数上方"只把它的超时压到剩余多久"的承诺。

    这里统一收口：先按老口径（`min(cap, max(5, base*2))`），再与剩余
    预算取小（至少 1s）。预算读不到（None）时保持老行为。
    """
    _to = min(cap, max(5, int(base_to or 0) * 2))
    try:
        _lft = data_left()
    except Exception:
        _lft = None
    if _lft is not None:
        _to = min(_to, max(1, int(_lft)))
    return _to


def _fallback_get(url, ref=None, host=None, timeout=20, probe=False):
    """直连失败后的两级兜底：**先代理，再 firecrawl**。

    顺序按代价：代理在本机局域网内（实测 0.19s、不耗外部额度），
    firecrawl 是云服务（实测 2.3s、消耗额度）。
    返回与 `cj()` 同构的 dict，或 None。

    `probe=True`（2026-12-03）：本次调用来自自检探针。兜底链照走
    （探针需要区分"直连通 / 靠兜底通"），但两条都失败时**不记站点连击**
    —— 与 `cj(probe=True)` 的承诺一致：探针失败不该把生产熔断推得更深。

    ⚠️ 2026-12-03：站点连击的记账也在这里（成功清零、失败累计）。
    键带协议，从 `url` 里取（不新增参数，避免调用方漏传 —— 裸 `host`
    参数按设计只用于 `PERMANENTLY_DEAD` 与日志）。`probe=True` 时
    失败**不记连击**（见上）。
    """
    # 站点连击用的键：`协议://站点`。`url` 永远带协议；万一没有，
    # 退回裸 host（`_site_key` 会给出独立的空协议桶）。
    _sited = _host_key(url) if "//" in (url or "") else host
    # 永久封锁的主机：连兜底也不试 —— 见 PERMANENTLY_DEAD 的说明。
    # 这是本函数**唯一**的提前返回，且它省下的是最贵的那部分
    # （两次外部请求）。只记一次日志，避免每轮刷屏。
    if host in PERMANENTLY_DEAD:
        # ⚠️ 日志必须**落盘按日去重**，不能用进程内集合。
        # `[实测]` analyze/collect **每轮各起一个新进程**，进程内集合每轮重置 ——
        # 那样等于每轮都打一行（collect 每 2 分钟一轮 → 30 行/小时），
        # 而 watch.log 是 2MB 单代轮转，真实诊断日志会被自身噪音刷掉。
        # 这与本文件 `_HOLIDAY_WARN_FILE` 用的是**同一套**机制与理由。
        _perm_dead_log_once(host)
        return None
    # ⚠️⚠️ 2026-11-21（P1）：兜底链的超时**不得超过本轮剩余预算**。
    # 代理 25s + firecrawl（`timeout*2`，上限 90s）是整条链最贵的尾巴，
    # 而它只在"直连已经失败"之后才走 —— 那时预算往往所剩无几。
    # `[实测]` 11:42 那轮：11:40:20 直连超时 17s 之后，一路拖到 11:42:10
    # 的 firecrawl TimeoutExpired，白烧 90s；整轮 300s 里 AI 一分钱没拿到。
    #
    # 钳制而不是直接跳过：预算还有几十秒时，firecrawl 仍有机会成功
    # （全量日志里 firecrawl 兜底**成功 12 次** / 无输出 29 / 非 JSON 9，
    # 成功率约 24%，不能一刀切掉）。只把它的超时压到"剩余多久"。
    # 预算**已耗尽**时不发起（`cj()` 已在调用前拦过一次，这里是防御层）。
    _lft = data_left()
    _budget_out = False
    if _lft is not None:
        if _lft <= 0:
            # ⚠️ 2026-12-03（审查 P2）：预算耗尽后仍允许本地代理（≤5s/次），
            # 但没有轮级上限时，一个黑洞代理会让剩余 N 个 URL 各拖 5s，
            # 整轮越过 launchd 的 300s 周期。每进程最多 8 次，超出按缺失处理。
            if _budget_proxy_calls[0] >= _BUDGET_PROXY_MAX:
                _daily_log_once("budget-proxy-cap", "budget-proxy",
                                f"预算耗尽后代理已试 {_BUDGET_PROXY_MAX} 次，"
                                f"本进程后续 URL 不再试代理: {url[:60]}")
                return None
            _budget_proxy_calls[0] += 1
            # ⚠️ 2026-12-03：预算耗尽时**仍允许本地代理**再试一次。
            # 代理 0.2s、不耗外部额度，而云兜底（firecrawl/keenable）必须
            # 跳过。`[实测]` 13:27 clist 扫描：直连重试把 85s 预算烧光后
            # 连代理都被一并跳过，热点榜只拿到 94/1058（名次不完整）。
            # 这里只压超时到 ≤5s，不让一条已耗尽的链路再拖 20s。
            _budget_out = True
            timeout = min(max(1, int(timeout or 20)), 5)
        else:
            _t_want = max(1, int(timeout or 20))
            if _lft < _t_want:
                _daily_log_once(f"clamp-{host or ''}", "fallback-clamp",
                                f"兜底超时按剩余预算收紧: {_t_want}s → "
                                f"{int(_lft)}s（{host or '未命名主机'}）")
                # ⚠️ 必须 `max(1, …)`：`int(0.5)` = 0，会把超时传成 **0 秒**
                # （curl `--max-time 0` 语义是"不限制"，比不钳还糟）。
                timeout = max(1, int(_lft))
    _d = proxy_json(url, ref=ref, timeout=timeout, probe=probe)
    if _d is not None:
        _proxy_fallback_log_once(host)
        #旁路标记：让 health()知道这次是兜底拿到的，不是直连
        _fb_mark(host)
        # 兜底成功同样证明**站点可达**（只是出口不同）：清零连击，
        # 否则直连的失败会攒到阈值、把后续请求的兜底也一起关掉。
        _site_reset(_sited)
        return _d
    if _budget_out:
        _daily_log_once(f"no-grace-{host or ''}", "fcfallback",
                        f"取数预算已耗尽，不发起 firecrawl/keenable 云兜底: "
                        f"{url[:60]}")
        # 预算耗尽不是站点故障：照旧不记站点连击（与原先的早退语义一致）
        return None
    # 归因用的主机：调用方给的 `host` 可能为空（个别 URL 形态），
    # 这时从 URL 现场取一次 —— 不然按主机归因会落进「未知主机」桶，
    # 榜单上出现一个谁也对不上号的目标（2026-12-29 实测 3 条）。
    # 探针（自检）的流量单列成「探针」桶：它用测试 URL（`x.test`），
    # 混进生产归因榜会把「谁在烧兜底」的榜首让给一个不存在的目标
    # （`[实测]` 12-29 归因上线首日就出现了 x.test 3）。
    _fb_host_eff = ("探针" if probe else
                    (host or (_host_of(url) if "//" in url else None)))
    if probe and os.environ.get("MW_PROBE_NO_CLOUD"):
        # 变异回归/诊断语境：探针只验证本机直连与代理，不真的打云端。
        # 否则 413 个变异体各跑一次 selfcheck，会把 keenable/firecrawl 的
        # 账号级额度当成回归燃料（w2 P1-2 的同型放大）。
        return None
    # 轮内去重（2026-12-29）：同一 URL 同一轮的第二次兜底直接用第一次的结果。
    # probe 不读 memo —— 探针必须走真通道才能测出"通道还活着吗"。
    if not probe:
        _memo_hit = _fb_memo_get(url)
        if _memo_hit is not None:
            return _memo_hit
    # ⚠⚠ 2026-11-11（审查，P2）：**firecrawl 不能硬编码自己的 90s**。
    # 原写 `timeout=FIRECRAWL_TIMEOUT`（固定 90s），而 `cj()` 的 `timeout` 参数
    # 已经贯穿了直连重试与代理两档 —— 只有末端这档不认账。
    # 一条请求链最坏是「直连 3 次重试 + 代理 + firecrawl 90s」，
    # 而 `hot.kline_stats` 的 `VR_BUDGET`（量比 80s）只在**板块之间**检查
    # —— 它管不住已经在跑的那一条。`[实测]` 一条链 191.5s。
    # 取两者较小值：调用方给了更短的预算就尊重它，
    # 没给（默认 20s）也不会因此把 firecrawl 压成过短。
    _d = firecrawl_json(url, timeout=_cloud_timeout(timeout, FIRECRAWL_TIMEOUT),
                        probe=probe)
    if _d is not None:
        # 与紧邻的 _proxy_fallback_log_once / _perm_dead_log_once 同标准：
        # **持续状态**型日志按日去重（2026-10-08 审查：实测 09-29 有 9 秒内
        # 3 行的记录，生产累计 58 行，而代理/永久封锁两个兄弟分支早都改成
        # 每日一次 —— 同一函数三套标准，watch.log 是 2MB 单代轮转）。
        _daily_log_once(host, "fcfallback",
                        f"直连与代理均失败，经 firecrawl 兜底成功: {host}"
                        f"（本日首次，同主机后续不再重复）")
        #旁路标记：同上，health()据此区分「源通」与「靠兜底」
        _fb_mark(host)
        _fb_host_bump("firecrawl", _fb_host_eff, True)
        if not probe:
            _fb_memo_put(url, _d)
        # 云端能取到 = 站点没坏，坏的是本机到站点的那段路径
        # （TUN/代理宿主机上常见）。清零连击，避免直连失败把兜底关掉。
        _site_reset(_sited)
        return _d
    # 第三级云端兜底：keenable（2026-12-03）。firecrawl 自己 5xx/限流时
    # 整条链会只剩"本机直连"，而今天正是本机两协议都空回复 —— 换一个
    # 云端出口是唯一还能取到数据的路径。冷却与失败计数在 keenable_get 内。
    _d = keenable_json(url, timeout=_cloud_timeout(timeout, KEENABLE_TIMEOUT),
                        probe=probe)
    if _d is not None:
        _daily_log_once(host or _sited or "", "kcfallback",
                        f"直连、代理与 firecrawl 均失败，经 keenable 兜底成功: "
                        f"{host or _sited or url[:60]}"
                        f"（本日首次，同主机后续不再重复）")
        # 旁路标记：同 firecrawl 分支，health() 据此区分「源通」与「靠兜底」
        _fb_mark(host)
        _fb_host_bump("keenable", _fb_host_eff, True)
        if not probe:
            _fb_memo_put(url, _d)
        _site_reset(_sited)
        return _d
    # 两条云端通道都没拿到 = 这一台主机的这次兜底白买了，按 keenable 记一次
    # （firecrawl 那次失败已经在它自己的通道账本里；这里只补"哪个主机在烧"）
    _fb_host_bump("keenable", _fb_host_eff, False)
    # **三条兜底都失败 = 站点级信号**（2026-12-01，2026-12-03 加 keenable）。
    # 放在这里而不是 `cj()` 的各个调用点，原因是：
    #   · 语义更准 —— 直连与云端都不通才说明"不是某台主机的问题"；
    #     只判直连失败会误伤（单台抖动但兜底成功，站点其实好好的）
    #   · `cj()` 里那个 `_host_dead` 早退分支有一条**自检强制的结构约定**
    #     （该 if 的 body 第一条必须是 `return _fallback_get(...)`），
    #     我在那里插过一行 `_site_strike`，自检当场红：
    #     「早退分支未接兜底（该 if 的下一行不是 return _fallback_get）」
    #     —— 那条约定正是为了防止有人在兜底之前插入别的逻辑。
    #   · 覆盖面反而更全：判死快路径与重试耗尽路径都会走到这里
    if host and not probe:
        # 键带协议：直连与云端都失败的只是**这一条协议路径 + 云端出口**，
        # 另一条协议（TUN 宿主机上常见的 HTTP）还没被证伪，必须留给它机会。
        #
        # ⚠️ 2026-12-03：探针（`probe=True`）不记连击。`cj(probe=True)` 的
        # docstring 承诺"失败不写死亡戳/不计主机失败/**不记站点连击**"，
        # 但探针直连失败后仍会走到这里 —— 原先没有 probe 守卫，承诺在
        # 兜底链这一层是假的。探针只回答"现在通不通"，不参与熔断决策。
        _site_strike(_sited or host)
    return None

# ---------- 日K 与关键位 ----------
# 关键位（20/60 日高低）需要**日K历史**，而实测三个源的可信度按标的分化：
#
#   A股指数   EM_TEST 的日K**损坏** —— 上证 61 根里 14 根单日跳变 >15%，
#             高点在 3828~9282 之间乱跳（沪深300 13 根、科创50 18 根）。
#             用它算"20日高"会得出"距高 -45%"这种荒谬结论。腾讯完全干净。
#   板块 90.BKxxxx  腾讯无此接口。⚠️⚠️ 2026-11-21 更正：**EM_TEST 同样不可信**，
#             只是它"看起来干净"—— 0 跳变恰恰因为整条序列是**平滑的合成盘**。
#             `[实测]` 同一标的 90.BK1137 存储芯片，与真主机逐根对账：
#                 日期         EM_TEST（假）      push2his（真）
#                 2026-11-19   2025.48            2142.85
#                 2026-11-20   1892.10            2001.74  ← 与实时 f2 完全一致
#                 2026-11-21   2217.80            不存在（周六，合成盘自走了一根）
#             换句话说：板块【关键位】此前一直是用假序列算出来的 20/60 日高低。
#             真值来源是 `push2his` 的**明文 HTTP**（HTTPS 无数据、push2 HTTP 无
#             数据，实测 2026-11-21）。
#   港股      EM_TEST 口径错误（恒指 25737 vs 真值 24700，与此前发现的
#             f2/f3 问题同源）；腾讯干净且是权威源。
#
# 故按类型分流：A股指数/港股 → 腾讯，板块 → `EM_HIS_HTTP`（push2his 明文 HTTP）。
# 所有取回的序列都过一遍跳变校验，异常即判定该源不可信并丢弃。
_TX_KLINE_URL = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
                 "?param={code},day,,,{n},qfq")
_TX_INDEX = {
    "1.000001": "sh000001", "1.000300": "sh000300",
    "0.399006": "sz399006", "1.000688": "sh000688",
    # ⚠️ 日K接口**不认** r_ 前缀（实测 param error），必须用 hkHSI 形式；
    # 日K每天只变一次且剔除今日未完成K线，延迟 15 分钟对它无影响。
    "100.HSI":  "hkHSI",    "124.HSTECH": "hkHSTECH",
}
_TX_STOCK = {                     # 港股个股：腾讯用 hk00700 形式（不带 r_ 前缀）
    "116.00700": "hk00700", "116.09988": "hk09988", "116.00981": "hk00981",
}
# 缓存走 dcache（按日期键，跨进程落盘）：日K每天只变一次，且本函数
# 刻意剔除今日未完成的K线，故同一交易日内结果恒定 —— 一天取一次即可，
# 14 个标的约占日配额 2000 的 0.7%，远低于按轮重取的 1122 次。
_SANE_JUMP = 0.15                 # 单日 >15% 视为源损坏


def _tx_kline_fetch(url, code, direct=None, proxy=None):
    """腾讯日K：直连 → 代理 兜底，返回 `[[日期,开,收,高,低,量], ...]` 或 None。

    ⚠️ 存在的理由（2026-11-03 修，P3）：`_kline_ohlc` 的腾讯分支此前是
    **裸 curl**，是全库唯一不走「直连→代理→firecrawl」降级链的取数路径
    （`cj()` / `proxy_get()` 都有）。`[实测]` 2026-11-02：本机 IP 被腾讯
    风控后 `web.ifzq.gtimg.cn` 全 501（WAF 页），6 个指数（上证/科创50/
    沪深300/创业板指/恒指/恒科）的关键位段整段退化成"上一交易日收盘"，
    持续约 40 分钟自愈。走 `MW_PROXY` 指定的代理能立即
    绕开**本机 IP** 的风控 —— 风控针对来源 IP，不针对目标站点。

    判据与取值分离（纯函数，喂构造的 direct/proxy 即可测，见
    `tests/test_kline_proxy_fallback.py`）：
      · 直连返回**合法 JSON** 才采用（WAF 页是 HTML，`json.loads` 抛异常）；
      · 直连空 / 非 JSON / 抛异常 → 走代理兜底；
      · 两路都失败 → None（与原先裸 curl 失败同路，上层 return None）。

    `direct`/`proxy` 是取值函数，签名 `(url) -> str|None`；默认走真网络
    （`direct` = 裸 curl；`proxy` = `proxy_get`）。注入它们是为了可测。
    """
    if direct is None:
        def direct(_u):
            try:
                return subprocess.run(
                    ["curl", "-s", "-m", "15", _u],
                    capture_output=True, timeout=20).stdout.decode(
                        "utf-8", "ignore")
            except subprocess.TimeoutExpired:
                return None
    if proxy is None:
        def proxy(_u):
            return proxy_get(_u, timeout=12)

    def _parse(raw):
        if not raw:
            return None
        try:
            j = json.loads(raw)
            node = j["data"][code]
            kl = node.get("qfqday") or node.get("day") or []
        except Exception:
            return None           # 含 WAF 页（HTML）与形状不符的 JSON
        return kl or None

    def _safe(fn, _u):
        # ⚠️ 取值函数**必须**包起来：直连抛异常（DNS 卡死后被杀、网络层
        # 异常）时若不吞，异常冒泡到 `_kline_ohlc` 的 `except Exception`
        # 直接 `return None` —— 代理兜底就永远不会被尝试，本函数存在的
        # 意义（直连坏了还能靠代理救）当场失效。
        try:
            return fn(_u)
        except Exception:
            return None

    kl = _parse(_safe(direct, url))
    if kl is None:
        # 直连不可用（空/WAF/异常）→ 代理兜底。风控针对本机 IP，
        # 代理出口能把这条链路救回来，不必等它自愈。
        kl = _parse(_safe(proxy, url))
    return kl


def _kline_ohlc(secid, n=61):
    """取日K [(日期, 高, 低, 量, 收)]。源不可信/取不到返回 None。

    第 5 项（收盘价）是 levels() 的 cur 兜底来源 —— 行情源全挂时用它代表"昨收"。

    第 4 项是成交量（腾讯给股数、EM 给手数，口径不同，故只用于**同源对比**，
    不做跨源换算）。

    分流规则见上方注释：A股指数与港股走腾讯，其余（板块）走 EM_TEST。
    绝不走 push2his —— 该主机已被按主机名永久封锁。
    """
    # 缓存策略：**只缓存"今日之前"的那部分**（历史日K恒定不变），
    # 今日那根每次实时取 —— 因为盘中成交量持续增长，整段缓存会把
    # 「今日成交量」冻结在当天首次调用的值（09:25），导致【量能对比】
    # 的「已达上日 X%」在之后每一轮都是错的（实测过这类静默错数据）。
    #
    # 为什么需要：levels() 有自己的 `levels:{secid}` dcache，但它存的是
    # **加工后的结果**；任何直接调 _kline_ohlc 的地方（如 build_brief 的
    # 【量能对比】）都会重新走网络。实测 2026-09-24：analyze 每天约 70 轮，
    # 量能对比涉及 4 个指数 → 全天约 280 次**重复**的日K请求。
    # 这些请求走腾讯 curl，不经 cj() 限流器（不吃日配额），但纯属浪费，
    # 且放大了被腾讯风控的概率。
    _ck = f"kline_hist:{secid}:{n}"
    _today_s = datetime.date.today().isoformat()
    _hist = dcache_get(_ck)
    tx = _TX_INDEX.get(secid) or _TX_STOCK.get(secid)
    rows = []
    try:
        if tx:
            # 有历史缓存时只取最近 2 根（覆盖今日），否则取满 n 根
            _n = 2 if _hist else n
            # ⚠️ Python 层超时**必须显式给**（2026-10-21 补）：`curl -m 15`
            # 覆盖的是"整个传输"，但**盖不住 DNS 解析卡死**（macOS 上
            # resolver 挂起时 curl 可能停在 connect 之前，-m 不计时）。
            # 全库另外两处外部调用（cj / proxy_get）都写了
            # `timeout=timeout + 5` 兜底，唯独这里没有 —— 一旦卡住，
            # `_kline_ohlc` 会永久阻塞，而它被 build_brief 的关键位段
            # **裸调用**，整轮就再也退不出来了（launchd 不并发同一 job，
            # 后续槽位全丢，且日志里一个字都没有）。
            # 这一批共 9 个标的走这里：6 个指数 + 3 只港股。
            #
            # ⚠️⚠️ 取数走 `_tx_kline_fetch`（2026-11-03，P3）：直连失败时
            # 经代理兜底 —— 此前这里是**裸 curl**，本机 IP 被腾讯风控
            # （501 WAF）时 6 个指数关键位段整段消失且只能等自愈。
            kl = _tx_kline_fetch(_TX_KLINE_URL.format(code=tx, n=_n), tx)
            if kl is None:
                # 直连与代理都拿不到：本标的这次作废，交给上层 return None
                # 走"源不可信"分支（与解析失败同路）。
                log(f"日K 取数失败（腾讯 {tx}，直连+代理均无有效响应）"
                    f"—— 本标的本次跳过", "FEED")
                return None
            # 腾讯列序: [日期, 开, 收, 高, 低, 量]
            # 第 6 列（成交量）也带上：它已经在响应里，多解析一个字段零成本，
            # 而量能对比（今日 vs 昨日）是「盘面」段最有价值的判断依据之一。
            # 收盘价（x[2]）必须一并解析 —— levels() 的 cur 兜底要用它。
            # 原先只取 (日期,高,低,量)，导致 levels() 里 `cur = hist[-1][2]`
            # 拿到的是**当日最低价**，注释却写"用最后一根收盘兜底"。
            _fresh = [(x[0], float(x[3]), float(x[4]),
                       float(x[5]) if len(x) > 5 else 0.0,
                       float(x[2]) if len(x) > 2 else 0.0) for x in kl]
            # 合并：历史缓存（不含今日）+ 刚取的新数据
            if _hist:
                _new = [r for r in _fresh if r[0] > _hist[-1][0]]
                rows = _hist + _new
            else:
                rows = _fresh
        else:
            _n2 = 2 if _hist else n
            # ⚠️ 2026-10-22：**不要**给这段加明文 HTTP 的 push2his 兜底。
            # 试过，已撤回 —— 理由是本项目最忌讳的那类"看着正常的错数"：
            #   · `levels()` 返回的 h20/h60 与 cur 都来自**同一条**序列，
            #     内部自洽；但 `analyze.build_brief` 盘中是
            #     `cur = x["f2"] if _live_px else lv["cur"]` —— 现价来自
            #     quotes()（push2test 基点），高低点来自这条K线。
            #   · HTTP 主机与 push2test 的板块序列是**不同指数基点**
            #     （实测 90.BK1030 近 5 日恒定 ratio=0.986336），
            #     一旦兜底生效，`(cur/h20-1)*100` 会带上约 1.4 个百分点的
            #     系统性偏差，而那个数字是"距 60 日高还有多少空间"的
            #     唯一依据 —— 偏差不会报警，只会让结论偏乐观。
            #   · 现状（只有 EM_TEST）失败时 levels() 返回 None，关键位段
            #     **显式消失**，读者知道"这项没有"，比给一个偏 1.4pp 的数好。
            # 若将来要加兜底，必须同时把 cur 也取自同一条序列（或把两边
            # 基点对齐），否则不要加。
            # ⚠️ 2026-11-21（P0）：**不得再用 EM_TEST 取日K** —— 实测其序列是
            # 平滑的合成盘（11-20 收 1892.10，真值 2001.74），于是板块关键位
            # （20/60 日高低）一直是假数据算的，且因为"没有跳变"从不报警。
            # 真值只在 `EM_HIS_HTTP`（push2his 明文 HTTP）上：HTTPS 无数据、
            # push2 HTTP 无数据，均实测确认。取不到时返回 None，
            # 关键位段显式消失（"宁可缺数据，不给错的数"）。
            d = cj(f"{EM_HIS_HTTP}/stock/kline/get?secid={secid}"
                   f"&fields1=f1,f2,f3&fields2=f51,f52,f53,f54,f55,f56"
                   f"&klt=101&fqt=1&end=20500101&lmt={_n2}&ut={UT}")
            kl = ((d or {}).get("data") or {}).get("klines") or []
            # EM 列序: 日期,开,收,高,低,量,成交额
            # EM 列序: 日期,开,收,高,低,量,成交额
            _fresh2 = [(x.split(",")[0], float(x.split(",")[3]),
                        float(x.split(",")[4]),
                        float(x.split(",")[5]) if len(x.split(",")) > 5 else 0.0,
                        float(x.split(",")[2]) if len(x.split(",")) > 2 else 0.0)
                       for x in kl]
            # ⚠️⚠️ 2026-11-21（P0 数据正确性）：剔除**不可能存在的交易日**。
            #
            # 板块日K 的唯一来源是 `EM_TEST`（push2test，腾讯无板块接口）。
            # 实测 2026-11-21（周六，休市）：它给出的序列里赫然有
            #     2026-11-21,2149.91,2217.80,2234.82,2149.91,17821
            # —— **周六的 K 线**。周六不可能有交易，这根只能是合成/模拟。
            #
            # 危害：`levels()` 的 20 日高/低会把这根假 K 算进去，而板块的
            # 「关键位」是推送给读者判断位置的依据。一根伪造的当日高点
            # 就能把 h20 抬高、让「距 20 日高 -x%」显得更乐观。
            #
            # 这也是同一台主机今日已被证实会返回**伪造实时行情**的旁证
            # （见 `quotes()` 里 `em_hosts` 的注释：3701.71 vs 真值 3533.79）。
            # 不能整条弃用（那会让板块关键位永远消失），但**明显不可能
            # 存在的日期**必须剔掉 —— 与下方"宁可缺数据，不给错的数"同源。
            _today2 = datetime.date.today()
            _raw2 = _fresh2
            _fresh2 = []
            _drop2 = 0
            for _r in _raw2:
                try:
                    _d2 = datetime.date.fromisoformat(str(_r[0])[:10])
                except Exception:
                    _drop2 += 1
                    continue
                if _d2 > _today2 or not is_trading_day(_d2, warn=False):
                    _drop2 += 1
                    continue
                _fresh2.append(_r)
            if _drop2:
                log(f"K线源含 {_drop2} 根不可能存在的交易根（未来日/休市日，"
                    f"疑似合成数据），已剔除: {secid}", "FEED")
            if _hist:
                _new2 = [r for r in _fresh2 if r[0] > _hist[-1][0]]
                rows = _hist + _new2
            else:
                rows = _fresh2
    except Exception:
        return None
    if len(rows) < 20:
        return None
    # 损坏校验：任一根高点相对前一根跳变 >15% 即判源不可信
    #
    # ⚠️ 循环从 i=1 开始，**首根从未被校验**；而下面 `rows[i-1][1] > 0`
    # 这个守卫本身就说明"高点为 0"是预期会出现的情况（源偶发返回占位 0）。
    # 首根为 0 时能整条穿过去，落到 levels() 里：
    #   h20 = max(r[1] for r in hist[-20:])   # 含 0 -> 0
    #   d20h = (cur/h20 - 1) * 100            # ZeroDivisionError
    # 实测复现（20 根 K 线 + 首根 高/低 = 0）：levels() 抛 ZeroDivisionError，
    # 而它在 build_brief 的关键位段里是裸调用 —— 整段「关键位」消失。
    # 非正值的高/低没有任何行情含义，直接判源损坏（与下方注释"宁可缺数据"一致）。
    if any(not isnum(r[1]) or not isnum(r[2]) or r[1] <= 0 or r[2] <= 0
           for r in rows):
        log(f"K线源异常({secid} 含非正高/低价)，弃用", "FEED")
        return None
    # ⚠️ 单根跳变**只剔这一根**，不整条弃用（2026-11-01 修，P3）。
    # 原实现对任意一根 >15% 的跳变都 `return None`，理由是"源损坏"。
    # 但**指数单日真的可以涨跌 >15%**（`[实测]` 恒生科技 2022-03-16
    # 单日 +22.8%），而那根 K 线在窗口里要停留 61 个交易日（≈3 个月）——
    # 期间该标的的【关键位】整段恒为「日K暂不可取」，读者看不到任何
    # 20 日高低。判据应该是"这根可疑"而不是"整条可疑"：剔掉它，
    # 其余 60 根照常可用（h20/l20 少一根的影响远小于整段消失）。
    # 若异常根数过多（>3，源真的坏了），才整条弃用。
    _bad_bars = []
    for i in range(1, len(rows)):
        if rows[i-1][1] > 0 and abs(rows[i][1]/rows[i-1][1] - 1) > _SANE_JUMP:
            _bad_bars.append(i)
    if len(_bad_bars) > 3:
        log(f"K线源异常({secid} {len(_bad_bars)} 根跳变过大)，整条弃用", "FEED")
        return None
    if _bad_bars:
        _drop = set(_bad_bars)
        log(f"K线源异常({secid} 第 {'/'.join(str(i) for i in _bad_bars)} 根"
            f"跳变过大)，仅剔除该根（指数单日确有 >15% 的行情）", "FEED")
        rows = [r for _i, r in enumerate(rows) if _i not in _drop]
    # 只缓存"今日之前"的部分 —— 今日那根盘中还在变，缓存它会让
    # 【量能对比】的「已达上日 X%」冻结在首次调用的值。
    if not _hist:
        _past = [r for r in rows if r[0] != _today_s]
        if len(_past) >= 20:
            dcache_set(_ck, _past)
    # 统一成 tuple：缓存经 JSON 往返后是 list，而实时取的是 tuple。
    # 两者索引取值等价，但混用会让 `==` 比较意外为 False（实测踩过：
    # 逐根比对时 61/61 全"不同"，实际数据一致）。
    #
    # ⚠️ 同时补齐第 5 项（收盘价）：第 5 项是后加的，盘上已有的缓存是 4 元组。
    # 旧缓存没有收盘价，用 low 顶替（与加这一列之前的行为一致，不劣化），
    # 下次缓存轮换后自然变成 5 元组。不补齐会让 r[4] 抛 IndexError，
    # 整条 K 线链路挂掉 —— 比"收盘价暂时不准"严重得多。
    out = []
    for r in rows:
        t = tuple(r)
        if len(t) < 5:
            t = t + (t[2] if len(t) > 2 else 0.0,)
        out.append(t)
    return out


# 取数失败的重试间隔（秒）。与 alert.NONE_TTL 同值同语义：
# 失败后短期记住避免每轮白拉，过期则允许重试一次。
LEVELS_NONE_TTL = 1800
# 路径直接构造，**不引用 CACHE_DIR** —— 那个常量定义在文件靠后处（缓存一节），
# 在这里引用会 NameError（模块级语句按出现顺序执行）。
_LEVELS_NONE_FILE = p_cache("none_ts.json")

def _levels_none_expired(secid):
    """levels 对该 secid 的失败记忆是否已过期（过期则允许重试）。

    与 alert._none_expired 共用 cache/none_ts.json —— 键加 "levels:" 前缀，
    两个模块各写各的键，不会互相覆盖。
    """
    try:
        d = _load_json(_LEVELS_NONE_FILE, {})
        ts = d.get(f"levels:{secid}", 0)
        return (time.time() - ts) > LEVELS_NONE_TTL
    except Exception:
        return True

def _levels_stamp_none(secid):
    """记下 levels() 对该 secid 的失败时刻。

    ⚠️ 写入时**顺带剔除已过期的条目**。过期语义是"允许重试一次",
    与"键不存在"完全等价 —— 删掉不改变任何行为;不删则文件永久留着
    陈旧时间戳。`[实测]` 2026-10-08:文件里躺着两条 2026-09-23 的记录
    (15.5 天前),而这个文件的语义是"只活 30 分钟",正常情况**早该是空的**。
    留着它会让"写入路径是不是还在跑"这件事**无法从文件本身判断**
    —— 一个永远非空的 TTL 缓存,等于把可观测性也一起删了。
    (同型教训见 [[market-watch-log-cache-hygiene]]:TTL 缓存要问"过期那份谁删"。)

    ⚠️ 本文件与 `alert._stamp_none` **共用**,alert 的键前缀是 `alert:`。
    两个模块的 TTL **必须相等**,否则这里按自己的 TTL 清理会把对方
    仍然有效的记忆删掉 —— 自检的 [失败记忆缓存] 段对这条不变量做了断言。
    """
    try:
        # ⚠️ 必须走 `_locked_update`（2026-10-11 审查）：本文件与
        # `alert._stamp_none` **共用** `cache/none_ts.json`（见上面的注释），
        # 两处原先都是「读全量 -> 内存改 -> 整份写回」且**无锁** ——
        # 典型的 lost-update：后写的把先写的增量整段覆盖掉。
        # 后果：被覆盖的那一侧以为"这个 secid 刚失败过"，在 TTL 内不再
        # 重试 —— 某个指数/板块静默缺一段时间数据，日志里零痕迹。
        # 可达性：analyze.run 同一轮里先调本函数（1313 行的 levels）再调
        # `ALERT.should_alert()`，两者各写一次同一文件。
        # `_locked_update` 在**排他 flock 内重新读盘**再改再原子写 ——
        # 与 dead_hosts / host_stat 同一把锁模式（见其 docstring）。
        def _mu(d):
            _now = time.time()
            for _k in [k for k, v in list(d.items())
                       if not isinstance(v, (int, float))
                       or (_now - v) > LEVELS_NONE_TTL]:
                d.pop(_k, None)
            d[f"levels:{secid}"] = _now
        _locked_update(_LEVELS_NONE_FILE, _mu)
    except Exception:
        pass

def levels(secid):
    """关键位：20/60 日高低与当前位置。取不到返回 None。

    结构: {"cur": 现价, "h20","l20","h60","l60", "d20h","d20l"（距高/低 %）}

    **剔除今日未完成的K线** —— 盘中最后一根的高低价是动态的，
    直接参与 max/min 会让"20日高"随分时抖动，同一交易日反复变化。

    ⚠️ 失败记忆必须**会过期**。原先这里写死 dcache_set(key, "__none__")，
    而 dcache 的生存期是"到当天结束"—— 于是 09:25 首轮一次网络抖动，
    就让当天 14 个标的全部显示「（日K暂不可用）」，之后每轮都直接命中
    __none__ 不再重试，直到次日才恢复。对照 alert.ewma_sigma 有
    NONE_TTL=1800s 的重试窗口，这里补齐同样的语义。
    """
    key = f"levels:{secid}"
    hit = dcache_get(key)
    # ⚠️2026-11-21（P3）：缓存**读出必须验形状**。dcache是磁盘JSON，
    #可能被旧版本格式/手工编辑/半截写入污染；命中即返回的话，
    #analyze那边 lv["cur"]会在字符串上抛 TypeError，关键位段整段消失，
    #而"lv为空"的守卫挡不住非空字符串。形状不对就当未命中、重算一次。
    if hit is not None and not (
        isinstance(hit, dict) and "cur" in hit) and hit != "__none__":
        log(f"关键位缓存形状异常（{type(hit).__name__}），已忽略并重算", "CACHE")
        hit = None
    if hit is not None:
        if hit != "__none__":
            return hit
        # 上次取数失败：30 分钟内不重试（避免每轮白拉），过期后放行
        if not _levels_none_expired(secid):
            return None
        # 过期 —— 继续往下走，重试一次
    rows = _kline_ohlc(secid)
    if not rows:
        dcache_set(key, "__none__")
        _levels_stamp_none(secid)
        return None
    today = datetime.date.today().isoformat()
    hist = [r for r in rows if r[0] != today] or rows
    # ⚠️ 长度校验：h60/l60 用的是**全部** hist，若 hist 不足 60 根，
    # "60日高/低"会静默变成"59日高/低"—— 数字看着正常，含义却变了。
    # 实测 2026-09-24：板块（90.BKxxxx）恰好返回 60 根、剔除今日后正好 60，
    # 已在边界上；腾讯少给一根就会退化。这里记一条日志让它可见，
    # 而不是静默给出偏小/偏大的极值。
    # 不直接 return None：20 日部分仍然可用，缺的是 60 日精度 ——
    # 整条丢弃反而让"关键位"整段消失，损失更大。
    if len(hist) < 60:
        log(f"K线仅 {len(hist)} 根（<60），60日高低降级为 {len(hist)} 日口径（{secid}）", "FEED")
    # 无实时价时用最后一根**收盘价**兜底。
    # ⚠️ 原先写 hist[-1][2]，而元组是 (日期,高,低,量) —— 取到的是当日**最低价**，
    # 注释与实现不符。行情源全挂时（quotes() 返回空）lv["cur"] 是唯一来源，
    # 会把"昨日最低"当"昨收"写进推送，chg = (cur/lv["cur"]-1)*100 跟着全错。
    # 正常盘中 x["f2"] 存在，所以这个错误只在故障时暴露 —— 最难发现的一类。
    cur = hist[-1][4] if len(hist[-1]) > 4 else hist[-1][2]
    h20 = max(r[1] for r in hist[-20:]); l20 = min(r[2] for r in hist[-20:])
    h60 = max(r[1] for r in hist);       l60 = min(r[2] for r in hist)
    # 兜底：即便上游放行了非正极值，也绝不在**这里**除零。
    # levels() 的调用点在 build_brief 的关键位段（裸调用），
    # 一个异常就让整段「关键位」消失 —— 宁可这一项不显示。
    if h20 <= 0 or l20 <= 0 or h60 <= 0 or l60 <= 0:
        log(f"关键位极值非正（{secid}: h20={h20} l20={l20} "
            f"h60={h60} l60={l60}），弃用", "FEED")
        return None
    out = {"cur": cur, "h20": h20, "l20": l20, "h60": h60, "l60": l60,
           "d20h": (cur/h20-1)*100, "d20l": (cur/l20-1)*100}
    dcache_set(key, out)
    return out


# ---------- 限流与熔断 ----------
class RateLimiter:
    """令牌桶限流 + 指数退避 + 日配额"""
    def __init__(self, min_interval=0.15, daily_cap=2000):
        self.min_interval = min_interval   # 两次请求最小间隔（秒）
        self.daily_cap = daily_cap
        self.last = 0.0
        self.count = 0
        self.day = None
        self.consec_fail = 0
        self.circuit_until = 0.0
        self._cap_warned = False
        self._synced = 0              # self.count 中已写入磁盘的部分
        self._host_circuit = {}       # host -> 熔断截止时间
        # host -> {"n": 窗口内失败次数, "ts": 最后一次失败时刻}
        # 从盘上加载，跨进程累计（单进程内永远到不了阈值，见 fail() 的说明）
        self._host_fail = self._load_host_fail()

    def _roll(self):
        today = datetime.date.today().isoformat()
        if self.day != today:
            self.day = today
            # 日配额跨进程共享：launchd 每 5 分钟起新进程，若 count 只存在
            # 进程内则日配额永不生效（历史教训：约 8400 次/天导致 IP 被封）
            self.count = self._load_count(today)
            self._synced = self.count      # 与盘上一致的基准（_reserve 会同步更新）
            self._cap_warned = False       # 跨天重置，否则第二天不再告警配额耗尽
            self.consec_fail = 0
            self.circuit_until = 0.0
            # ⚠️ 原先这里注释写「主机熔断状态**不跨天重置**」，但代码紧接着
            # 就是 `self._host_circuit = {}` —— 注释与实现**正好相反**。
            # 实测：制造 6 次失败触发熔断后把 self.day 改成昨天再 _roll()，
            # _host_circuit 被清空、wait(host) 立刻放行。
            #
            # 实际行为是**重置**，且这个重置是可达的：_roll() 只在 wait()
            # 开头调用，而熔断检查紧跟在它之后 —— 跨天后第一个 wait() 先
            # 清空、再检查，熔断必丢。
            #
            # 影响很小（进程寿命 < 5 分钟，跨天只在"某轮恰好跨午夜"时发生；
            # 且 _host_dead 落盘 TTL 1800s 才是主要保护，它跨天不清），
            # 所以**保留重置行为**、只把注释改成与实现一致 —— 一个与代码
            # 相反的注释比没有注释更糟：维护者会据此推断出错误结论。
            self._host_circuit = {}
            self._host_fail = self._load_host_fail()

    RATE_FILE = p_state("rate.json")

    def _load_count(self, today):
        """读当日已用配额。

        ⚠️ 损坏时必须留痕。原实现静默返回 0 = **fail-open**：rate.json 被写坏
        时配额从 0 重算，等于当天再放 2000 次请求 —— 而这正是"IP 被封"
        的历史故障模式。至少要让它在日志里可见。
        """
        try:
            d = _load_json(self.RATE_FILE, {})
            if isinstance(d, dict) and d.get("date") == today:
                return int(d.get("count", 0))
        except Exception as e:
            log(f"rate.json 读取失败({e})，配额从 0 重算 —— 请检查该文件", "ERR")
            return 0
        # 文件存在且非空，却读不出当天的记录 —— 分两种情形，不能一视同仁：
        #   · 日期是**别的某天**（通常是昨天）：这是**正常的跨日滚动** ——
        #     每天第一轮必然如此，配额本就该从 0 重新起算。原实现也报
        #     `[ERR] 内容异常`，于是每天开盘第一轮都留一条假 ERR
        #     （实测 2026-10-09 09:19:20 生产日志），真错误反而被淹掉。
        #     这一支**静默返回 0** —— 完全预期的事不需要留痕（留 INFO 的话
        #     每进程一次、全天几十条，只是把假 ERR 换成假噪音）。
        #   · 不是 dict / 没有 date 字段：那才是**真损坏**，必须报 ERR ——
        #     这正是上面那条 fail-open 要留痕的对象。
        try:
            if os.path.exists(self.RATE_FILE) and os.path.getsize(self.RATE_FILE) > 0:
                d = _load_json(self.RATE_FILE, None)
                if not isinstance(d, dict):
                    log("rate.json 结构损坏（非对象），配额从 0 重算 —— 请检查该文件", "ERR")
                elif not d.get("date"):
                    log("rate.json 缺 date 字段，配额从 0 重算 —— 请检查该文件", "ERR")
                # else：date 是别的日期 → 正常跨日滚动，静默。
        except Exception:
            pass
        return 0

    def _reserve(self):
        """在锁内原子地"查配额 + 占一次额度"。返回 False 表示配额已耗尽。

        必须整体在锁内：早先是"先看本地 count 再自增再落盘"，检查在锁外，
        N 个进程会同时看到 count<cap 而一起放行（实测 cap=10 放了 12 次）。
        锁内读-判-写后，跨进程合计恰好等于 cap。

        异常时放行：拿不到锁或磁盘故障不该阻断取数 —— 宁可多发几个请求，
        也不要整个时段没有数据。
        """
        try:
            with _open_lockfile(self.RATE_FILE + ".lock") as lk:
                fcntl.flock(lk, fcntl.LOCK_EX)
                cur = _load_json(self.RATE_FILE, {})
                if not isinstance(cur, dict):
                    # ⚠️ 2026-11-05（P2）：合法 JSON 但**非对象**（数组/字符串）
                    # 时 `cur.get` 抛 AttributeError → 冒到外层 except →
                    # 这次请求放行且不计数；下一次读的还是坏文件 ——
                    # **fail-open 变成永久态，日配额形同虚设**，而日志只有
                    # 一行"配额锁异常"（措辞指向锁，真因是文件形状）。
                    # 按空计数重建（写回会得到正常形状，自愈）。
                    log(f"rate.json 顶层不是对象（{type(cur).__name__}），"
                        f"按 0 计数重建", "ERR")
                    cur = {}
                try:
                    base = (int(cur.get("count", 0))
                            if cur.get("date") == self.day else 0)
                except (TypeError, ValueError):
                    # count 被写成 "abc"/null 等同款问题：坏值按 0 计，
                    # 不能让一次 ValueError 让配额永久失效。
                    log("rate.json 的 count 不是数字，按 0 计数", "ERR")
                    base = 0
                if base >= self.daily_cap:
                    self.count = self._synced = base
                    fcntl.flock(lk, fcntl.LOCK_UN)
                    return False
                base += 1
                # 保留 warned_tier（跨进程去重用），不能被本次计数覆盖掉
                #2026-11-21（P1）：**跨日必须重置 tier**，不能无条件继承。
                #原写法只把 count按日期归零，warned_tier却照抄前一天的值 ——
                #于是新的一天 count从1开始，pct//10最大才3，永远不大于残留的9，
                #80%/90%「接近上限」预警**从第二天起永久失效**，只剩耗尽后一句马后炮。
                # [实测]线上 rate.json = {"date":今天,"count":718,"warned_tier":9}：
                #718次只到35%，tier9必是前一日残留 ——这条缺陷已经在线上生效。
                _same_day = (cur.get("date") == self.day)
                _keep_tier = cur.get("warned_tier") if _same_day else None
                _rec = {"date": self.day, "count": base}
                if isnum(_keep_tier):
                    _rec["warned_tier"] = int(_keep_tier)
                # ⚠⚠ 2026-11-11（审查，P2）：**预警与计数必须在同一把锁内、同一次落盘**。
                # 原写法先 `LOCK_UN` 解锁，再在预警块里 `_load_json` + `_atomic_write_json`
                # 写回 —— 而那个块的注释还写着「这里处在 RATE 文件锁内」，**与代码相反**。
                # 后果是丢更新：A 预留到 1600 → 解锁 → 读到 1600；B 预留到 1601 并落盘；
                # A 再把自己那份 1600（+warned_tier）写回去 → 计数退回 1600。
                # 两个请求只计一个，配额限制与预警同时失真。
                # 改法：界内完成全部计算，**只写一次**，落盘后才解锁、才记日志。
                _pct = int(base * 100 / self.daily_cap) if self.daily_cap else 0
                _warn = False
                if _pct >= 80:
                    _tier = _rec.get("warned_tier")
                    _tier = int(_tier) if isnum(_tier) else 0
                    if _pct // 10 > _tier:
                        _rec["warned_tier"] = _pct // 10
                        _warn = True
                _wok = _atomic_write_json(self.RATE_FILE, _rec)
                self.count = base
                if _wok:
                    self._synced = base
                fcntl.flock(lk, fcntl.LOCK_UN)
                if _warn:
                    log(f"日配额已用 {base}/{self.daily_cap}"
                        f"（{_pct}%）—— 接近上限，"
                        f"到达后本轮起全部取数将被拦下", "RATE")
                return True
        except Exception as e:
            # 异常时放行（宁可多发几个请求，也不要整个时段没数据），
            # 但必须留痕 —— 否则"配额锁失败"会表现为请求量悄悄超标。
            log(f"配额锁异常({e})，本轮放行一次请求", "ERR")
            self.count += 1
            return True

    def wait(self, host=None):
        """请求前调用。返回 False 表示应放弃本次请求。

        host 非空时按主机独立熔断 —— 否则主源被封锁(EM 永久 exit 52)会把
        健康的备用主机(EM_TEST)一起拖入熔断，白白丢掉 5 分钟的数据。
        """
        self._roll()
        now = time.time()
        if host is not None:
            if now < self._host_circuit_until(host):
                return False
        elif now < self.circuit_until:
            return False
        if not self._reserve():
            if not self._cap_warned:
                log(f"日配额已耗尽({self.count}/{self.daily_cap})，暂停请求", "RATE")
                self._cap_warned = True
            return False
        # ⚠⚠ 2026-11-10（风控）：节流必须**跨进程**。
        # 原先 `self.last` 是进程内变量 —— 每个进程/线程各记各的，合并后频率翻倍。
        # `[实测]` 两个并发工作流各 6 次请求，**全局最小间隔 2ms**（150ms 下限）。
        # 现实对应：`marketwatch` 与 `marketcollect` 都是 300s 一轮、几乎同时启动；
        # 而**风控看的是同一 IP 的总请求速率**，不分进程。
        # 改用与 `_reserve` 同一份文件锁保护的共享时间戳（`_PROXY_*` 同族的落盘做法）。
        return self._throttle_cross()

    THROTTLE_FILE = p_state("throttle.json")

    def _throttle_cross(self):
        """锁内读-改-写全局上次请求时刻，保证**跨进程**间隔 ≥ min_interval。

        失败（写不进、锁不到）时降级为进程内节流 —— 不能因为它而丢请求。
        """
        try:
            with _open_lockfile(self.THROTTLE_FILE + ".lock") as _lk:
                try:
                    fcntl.flock(_lk, fcntl.LOCK_EX)
                except Exception:
                    pass
                _d = _load_json(self.THROTTLE_FILE, {}) or {}
                _last = _d.get("ts")
                _last = float(_last) if isnum(_last) else 0.0
                _w = time.time()
                if _w - _last < self.min_interval:
                    time.sleep(self.min_interval - (_w - _last))
                    _w = time.time()
                try:
                    _atomic_write_json(self.THROTTLE_FILE, {"ts": _w})
                except Exception:
                    pass
        except Exception:
            _w = time.time()
            if _w - self.last < self.min_interval:
                time.sleep(self.min_interval - (_w - self.last))
        self.last = time.time()
        return True

    def _host_circuit_until(self, host):
        """该主机熔断的截止时刻：内存与**落盘**取较大值。

        ⚠ 为什么要磁盘：本进程每 5 分钟就被 launchd 重新拉起，
        而熔断窗口也是 5 分钟 —— 纯内存的熔断在下一轮开始时
        恰好过期，等于**永远没生效**。
        """
        _mem = self._host_circuit.get(host, 0.0)
        try:
            _rec = (self._host_fail or {}).get(host) or {}
            _disk = float(_rec.get("circuit_until") or 0.0) \
                if isinstance(_rec, dict) and isnum(_rec.get("circuit_until")) else 0.0
        except Exception:
            _disk = 0.0
        return max(_mem, _disk)

    def host_open(self, host):
        """该主机是否**当前可请求**（未处于熔断冷却中）。纯查询，无副作用。

        ⚠️ 存在的理由：`wait()` 返回 False 混着两种原因（主机熔断 /
        日配额耗尽），而调用方需要**区分它们**才能给出正确的日志措辞
        —— 两者的排查方向相反。原先调用方无从区分，只能写一句含糊的
        「配额/熔断限制」。不能用 `wait()` 自己返回原因：它有副作用
        （`_reserve()` 会扣配额、`sleep` 会阻塞），不能为了日志再调一次。
        """
        if host is None:
            return time.time() >= self.circuit_until
        return time.time() >= self._host_circuit_until(host)

    def exhausted(self):
        """日配额是否已耗尽。纯查询、无副作用（与 host_open 同型）。

        ⚠️ 存在的理由：配额耗尽时 `cj()` 与 `feeds._curl()` 都在**发出请求
        之前**就返回空（前者 RATE_LIMITED，后者 ""），于是"源真的坏了"与
        "我们没配额去探测"在返回值上**完全同形**。诊断路径据此会得出相反
        的结论：`feeds.health()` 全 False -> selfcheck 判"所有内置源不可用"
        -> 唤起 Claude 找源。
        `[实测]` 2026-10-01：配额耗尽（2000/2000）时按上述链条跑，
        `ensure_source()`（当时仍在；2026-10-09 确认零调用并删除，本段
        实测记录保留）真实唤起 Claude CLI（`--allowedTools
        WebSearch,WebFetch`，空闲看门狗 600s、**无总时长上限**），
        挂起 >400s —— 自检超时，且全程占着 `selfcheck.lock`，
        下一次调度只能直接退出。而配额耗尽是**常态**（09-22、09-30 都
        出现过 2000/2000），自检每 86400s 触发一次，落在耗尽之后完全可能。
        """
        self._roll()
        return self.count >= self.daily_cap

    def ok(self):
        self.consec_fail = 0

    # 主机熔断状态落盘（跨进程共享）。
    #
    # ⚠️ 原实现里 `_host_fail`/`_host_circuit` 是**纯进程内字典**，而 launchd
    # 每 300s 起一个新进程 -> 每轮从 0 开始。单进程最多累计 retries=3 次，
    # 阈值 10 **永远不可达**（实测 5 轮全部 `_host_circuit={}`）。
    # 叠加 `cj()` 开头的 `_host_dead` 早退门（被判死的主机直接 return None，
    # 连重试都不进），主机级熔断实际从未生效 —— 净效果只有"30 分钟 dead
    # 记忆 + 排序降权"，没有熔断收敛：真正坏掉的主机会被以 300s 间隔
    # 持续打，直到 DEAD_TTL 到期再重试，如此循环。
    #
    # 全局熔断分支（host=None）是**死代码**：全仓库调用点都传 host
    # （marketlib.py 的 cj、feeds.py 的 _curl）。保留但不再假装它有效。
    _HOST_FAIL_FILE = p_cache("host_fail.json")

    def _load_host_fail(self):
        # ⚠️ 必须**逐条**校验，不能整份丢弃。
        # 原实现把过滤写在字典推导里、外面只包一层 `except Exception: return {}`：
        # 任何一个条目的 ts 不是数值（手工编辑 / 旧版本格式 / 半截写入）都会让
        # `now - v.get("ts", 0)` 抛 TypeError，被外层吞成**空字典** ——
        # 于是**所有**主机的失败计数一起归零。
        # 实测（2026-09-27）：3 条记录里把 1 条的 ts 写成字符串，
        # 载入结果是 `{}`（另外两条完好的也丢了）。
        # 后果正是本类上方那段长注释描述的失败模式：主机级熔断
        # （HOST_FAIL_THRESHOLD=6，跨进程累计）**永远收敛不了**，
        # 坏掉的主机会被以 300s 间隔持续打，直到 DEAD_TTL 到期再重试，如此循环。
        # 同类的 isnum 守卫在 _host_dead / hot.HOT_CACHE.ts 已加，这里漏了
        # （feeds.FALLBACK_CACHE.ts 也加过，但该死链已于 2026-10-09 删除）。
        # 坏条目只影响它自己那台主机，其余主机不该跟着一起失去熔断保护。
        out: dict[str, Any] = {}
        try:
            d = _load_json(self._HOST_FAIL_FILE, {}) or {}
            now = time.time()
            for k, v in d.items():
                if not isinstance(v, dict):
                    continue
                _ts = v.get("ts")
                if not isnum(_ts) or now - _ts >= 3600:
                    continue
                out[k] = v
        except Exception:
            pass
        return out

    def fail(self, host=None):
        self.consec_fail += 1
        if host is not None:
            now = time.time()
            # ⚠️ 2026-10-08 并发审查：原实现是"__init__ 加载一次 -> 内存累加
            # -> 整份写回"，collect 与 analyze 并发时互相覆盖失败计数
            # （lost-update）—— 熔断被推迟、坏主机继续被请求，正是本类
            # 上方长注释要解决的"熔断永远收敛不了"。改为 flock 内重新读盘累加。
            _hit = [0]
            def _mu(d):
                # 顺手剪掉窗口外/坏条目，避免文件只增不减
                for k in [k for k, v in d.items()
                          if not isinstance(v, dict) or not isnum(v.get("ts"))
                          or now - v.get("ts", 0) >= 3600]:
                    del d[k]
                rec = d.get(host)
                if not isinstance(rec, dict):
                    rec = {"n": 0, "ts": now}
                # 距上次失败超过 1 小时则重新计数（滚动窗口，不是"累计总数"）
                if now - rec.get("ts", 0) > 3600:
                    rec = {"n": 0, "ts": now}
                try:
                    rec["n"] = int(rec.get("n", 0)) + 1
                except (TypeError, ValueError):
                    rec["n"] = 1
                rec["ts"] = now
                if rec["n"] >= HOST_FAIL_THRESHOLD:
                    _hit[0] = rec["n"]
                    rec["n"] = 0
                    # ⚠ 2026-11-10（Codex P2）：熔断截止时刻**必须落盘**。
                    # 原来只存 `self._host_circuit`（进程内字典），而 analyze/collect
                    # 每轮都是**新进程**、寿命 < 300s 熔断窗口 ——
                    # 于是熔断从来只在单轮内生效，
                    # `HOST_FAIL_THRESHOLD=6` 的跨轮累计意义被这一层抵消。
                    rec["circuit_until"] = now + 300
                d[host] = rec
                return True
            _locked_update(self._HOST_FAIL_FILE, _mu)
            self._host_fail = self._load_host_fail()
            if _hit[0]:
                self._host_circuit[host] = now + 300
                log(f"主机 {host} 1 小时内失败 {_hit[0]} 次，熔断 5 分钟", "RATE")
            return
        if self.consec_fail >= 10:
            self.circuit_until = time.time() + 300   # 熔断5分钟
            log(f"限流器熔断：连续失败{self.consec_fail}次，暂停5分钟", "RATE")
            self.consec_fail = 0

    def stats(self):
        self._roll()
        return {"count": self.count, "cap": self.daily_cap,
                "circuit": max(0, int(self.circuit_until - time.time()))}

RL = RateLimiter()

def _is_hk(i):
    """港股/港股指数：100.HSI、124.HSTECH、116.00700"""
    return i.split(".")[0] in ("100", "116", "124")

# ---------- 行情主机候选与健康度 ----------
# EM 与 EM_TEST 是两台**等价**的东财行情主机（同一套 ulist.np 接口、
# 同一套 secid 规范），区别只在域名。原先硬编码 EM 为主、EM_TEST 为备，
# 但 push2delay 已被按主机名永久封锁 —— 于是每轮都白打一次死主机。
# 实测：09-22 白打 119 次、09-23 白打 143 次。
# 故改为「等价候选 + 健康度排序」，先试活着的那台。
#
# ⚠️ 2026-10-22：候选池扩到**四台**，含两台明文 HTTP 主机
# （EM_HTTP / EM_HIS_HTTP）。依据是当天的逐主机 × 逐端点 × 逐协议
# 实测（见文件头 EM_HTTP 上方那张表）：HTTPS 下只有 push2test 通，
# 而 push2 / push2his 换 http:// 明文后 **ulist.np 与个股字段逐位一致**。
# 把候选从 1 台恢复到 3 台，是「降低被单点限流拖垮」的正解 ——
# 排序层会按实测成功率自动把健康的那台排前面。
#
# ⚠️ 但 clist（板块列表）**不得**加这两台：HTTP 下 clist 在
# push2/push2his 全被拒（rc=52，静默 300s/600s 后重测依旧），
# 加进去只会每轮白打两个必然失败的包。clist 的候选仍是
# `_CLIST_HOSTS`（只有 push2test）。
# ⚠ 2026-11-10：加入 `EM_HTTPS`。它与 `EM_HTTP` 是**同一台主机**的两种协议，
# 可用性独立计算（`_host_of()` 不含协议，故健康度共享）。它让
# `_https_hosts()` 在 `push2test` 挂掉时有第二个能取板块的候选。
EM_HOSTS = [EM, EM_TEST, EM_HTTPS, EM_HTTP, EM_HIS_HTTP]

# **只能走 HTTPS** 的端点用这组候选（clist / trends2 / clist_available）。
# 三个理由，缺一不可：
#   ① clist 在 HTTP 主机上是端点级封锁（rc=52，静默 300s/600s 后仍在）
#   ② trends2 / clist 的板块序列在 HTTP 主机上是**另一个指数基点**
#      （见 _codes_for_host），与 push2test 的日K不可混算
#   ③ 这两条路都不做"按标的类型分流"，加进来就是无条件混用
# 若将来 HTTP 侧解封且基点对齐，改这一行即可，不必动 EM_HOSTS。
#
# ⚠️ 2026-10-23：**必须过滤掉 PERMANENTLY_DEAD**，不能直接写 [EM, EM_TEST]。
# 原先的写法让每个 clist / trend 调用都先撞一次 push2delay —— `cj()` 认得
# 永久封锁，零发包直接返回 None，但**调用方会照常走到下一次循环**，
# 于是每次都要多跑一层封锁判定 + 打一条按日去重日志。
# `[实测]` 2026-10-23 09:20:10 生产日志就是这条：
#   「跳过已永久封锁的主机…push2delay…」—— 而当天 clist 其实一次就成功了
#   （push2test 第一次就返回 496 行）。这条日志读起来像"东财被封了"，
#   实际只是配置里写着别碰它。
# 同一个 bug 昨天在 `feeds.health()` 修过一次（那里改成 _ordered_em_hosts），
# 但 clist / trend / clist_available 三处是**另一份硬编码副本**，漏改了 ——
# 典型的「同一真值抄两份，改一处漏两处」。
# 现在从 `_ordered_em_hosts()` 派生：它已把永久封锁的排末位，
# 再过滤一次即可；同时保留"HTTPS-only"这个语义（HTTP 主机不在 EM_HOSTS
# 的 HTTPS 子集里 —— 见下面的显式过滤条件）。
# ⚠️ 用**函数**而不是模块级常量，因为 `_host_of()` 与 `_ordered_em_hosts()`
# 都定义在本行**之后**（2263 / 2292 行）—— 模块级直接求值会 NameError。
# 惰性求值还有个好处：每轮都按**当时的** dead/健康度重排，而不是
# 在 import 时冻结一份顺序（那份顺序会随首个 clist 调用前的探测而变）。
def _https_hosts():
    """只能走 HTTPS 的端点用的候选：HTTPS 且未被永久封锁，按健康度排序。

    `[实测]` 2026-10-23 09:20:10 生产日志「跳过已永久封锁的主机…push2delay」
    就是这个 bug —— 原实现硬编码 `[EM, EM_TEST]`，每次 clist/trend 都先
    撞一次 push2delay。**同一个 bug 昨天在 feeds.health() 修过**，但那三处
    是另一份硬编码副本，漏改了（「同一真值抄两份，改一处漏两处」）。
    """
    # ⚠️⚠️ 2026-11-21（P0 数据正确性）：**剔除 push2test**。
    #
    # 这台主机是测试环境，给的是一份**它自己的模拟盘**。`[实测]` 同一分钟
    # 对同一批板块（`90.BK1137` 存储芯片）：
    #
    #     字段          push2test        push2（真）
    #     f2 点位       2212.34          2001.74
    #     f3 涨跌幅     +3.24%           -6.59%      ← 符号相反
    #     f62 主力净流入 -33,157,908     -981,510,272 ← 差 30 倍
    #
    # 整张 clist（496 个板块）也是两套完全不同的排序与数值：
    #     真：印制电路板 -0.10%（+20.4 亿）、元件 -1.21%
    #     假：空调 +5.50%、白色家电 +5.32%
    # 而「关注板块 / 板块资金 / 热点」段的每一个数字都来自 clist ——
    # 用假源等于**整套板块结论都是编的**，且偏差不报警、只会显得行情很好。
    #
    # 原先不剔除的理由是「HTTP 下 clist 被端点级封锁（rc=52），只有 push2test
    # 能取」。但那是 **HTTP** 的结论；`[实测]` 2026-11-21 push2 的 **HTTPS**
    # clist 正常（rc=0、total=496）。EM_HTTPS 本就在候选池里（2026-11-10 加），
    # 所以剔除后并不丢能力。
    #
    # 代价：push2 HTTPS 被限流时板块数据**整段消失**。按本仓库既有原则
    # （"宁可缺数据，不给错的数" —— 见 `levels()` 的注释），这是对的取舍。
    return [h for h in _ordered_em_hosts()
            if h.startswith("https://")
            and _host_of(h) not in PERMANENTLY_DEAD
            and _host_of(h) != _host_of(EM_TEST)]

# 明文 HTTP 行情主机集合（供 _codes_for_host 判断）。
_EM_HTTP_HOSTS = {EM_HTTP, EM_HIS_HTTP}


def _codes_for_host(host, codes):
    """该主机本轮该请求哪些 secid —— **板块（90.BKxxxx）只走 HTTPS 主机**。

    ⚠️ 这不是保守，是实测硬约束（2026-10-22）：两台 HTTP 主机与 push2test
    对板块给出的是**不同指数基点**的序列。实测 90.BK1030 电机Ⅱ：
      · 2026-08-20 及之前，两边逐日**完全相同**（ratio=1.000000）
      · 2026-08-21 起 ratio 变为 0.9639，2026-10-16 起恒定 0.986336
      · 最近 5 日 ratio 稳定到小数点后 6 位 —— 不是陈旧，是**整条序列
        被按另一个基点重标定**
    而 `levels()` 的关键位（20/60 日高低）取自 **push2test** 的日K
    （见 `_kline_ohlc` 里 `f"{EM_TEST}/stock/kline/get"` 那一支）。
    两边 f2 混用 → `analyze.build_brief` 的 `(th_h/cur-1)*100` 会带上
    整整 1.4 个百分点的系统性偏差，而那个数字是"距 60 日高还有多少空间"
    的唯一依据。
    比率型字段（f3/f6/f62/f184）两边**逐位一致**，但 f2 会进
    `collect` 的快照（`row["px"] = x["f2"]`）并被跨源相减，
    所以整块板块标的都排除，不做"只取部分字段"的精细切分 ——
    那会让同一行的 f2 与 f3 来自不同基点，更难排查。
    """
    if host in _EM_HTTP_HOSTS:
        return [c for c in codes if not c.startswith("90.")]
    return codes

# ---------- 主源选择：实测可用性驱动 ----------
# 历史上硬编码 EM(push2delay) 为主源。但主机可用性会变（曾整台被按
# 主机名封锁），硬编码意味着"主源死了也不知道"—— 实测 09-22 白打 119 次、
# 09-23 白打 143 次，每轮都先撞一次死主机再回退。
#
# 现在改为：**按实测可用性排序**。可用性来自两个信号叠加：
#   ① _host_dead() —— 近期硬失败（TTL 30 分钟，会自愈）
#   ② _HOST_STAT  —— 滚动成功率（成功/失败计数，跨进程持久化到 cache/）
# 排序键 = (是否已死, 滚动成功率, 上次成功时间)，全部优于"硬编码"。
_HOST_STAT_FILE = p_cache("host_stat.json")
_HOST_STAT: dict[str, Any] = {"loaded": False}

def _host_stat_load():
    """加载滚动统计（跨进程：launchd 每 5 分钟起新进程，进程内计数无意义）。"""
    if _HOST_STAT["loaded"]:
        return
    _HOST_STAT["loaded"] = True
    # ⚠️ 必须**逐条** try。原实现把 int()/float() 转换放在整个 for 循环里、
    # 外面只包一层 `except Exception: pass` —— 任一条目的字段是字符串
    # （手工编辑 / 旧版本格式 / 半截写入）就抛 ValueError，**整个循环中断**，
    # 排在它后面的主机**全部静默丢失**（实测：3 条里第 2 条 ok="abc"，
    # 第 3 条完好的主机没被载入）。
    # 后果：_host_rate() 对丢失的主机返回中性 0.5、last_ok 为 0，
    # _ordered_em_hosts() 的排序键失真 —— 明明健康的主机被排到后面，
    # 每轮先撞一次坏主机。与 _load_host_fail 是同一类缺陷（已修）。
    d = _load_json(_HOST_STAT_FILE, {}) or {}
    # ⚠️ 2026-11-05（P1）：顶层必须是 dict。`_load_json` 对半截写入之外的
    # 合法但错形状 JSON（数组/标量）也原样返回 —— `d.items()` 直接
    # AttributeError，整个 `_host_rate` 排序链崩。逐条 try 保护不了这一层。
    if not isinstance(d, dict):
        return
    for k, v in d.items():
        if not isinstance(v, dict):
            continue
        try:
            _HOST_STAT[str(k)] = {
                "ok": int(v.get("ok", 0)), "fail": int(v.get("fail", 0)),
                "last_ok": float(v.get("last_ok", 0)),
            }
        except (TypeError, ValueError):
            # 坏条目只影响它自己那台主机，其余照常载入
            continue

#: 当日各行情源的取数次数。用来回答"这个数据到底来自哪台"。
#: 状态文件放 cache 下（随 MW_DIR 走，测试不污染生产）。
SOURCE_STAT_FILE = os.path.join(CACHE_DIR, "source_stat.json")


def _source_bump(name: str, n: int = 1) -> None:
    """记一笔某来源贡献了多少项行情（按日）。

    ## 为什么需要（2026-12-01，来自同行的复盘教训）

    本仓库已有 `_src` 字段（每行标出是哪台主机给的），但**只有丢弃陈旧行时
    拿它打过一次日志**。没有分布监控的后果，对方的原话是：

        接口一直 200，但 source 从 eastmoney 变成 tencent，
        精度悄悄下降（金额 2077842937.27 → 2077840000）。
        要监控 source 分布，不能只看状态码。

    本仓库同一类事实的实测：`push2test` 是**测试环境**，它对同一批板块
    给出的 f62 与真主机差 30 倍、f3 **符号相反**。它看起来完全健康
    （有限正数、时间戳新鲜、无跳变），`_valid_quotes` 与新鲜度闸门都拦不住。
    而它一旦被"顶上"（首选失败），推送里的数字就悄悄换了一套。

    所以除了日志，还要有**可查的计数**：面板/自检能问"今天有多少项来自
    非首选主机"。日志会轮转、会被噪音淹没（本文件记过一次：单日 99 行
    "em_test 顶上"占了 FEED 的 98%），计数不会。
    """
    if not name:
        return
    day = time.strftime("%Y-%m-%d")
    try:
        def _mut(d):
            if not isinstance(d, dict):
                d = {}
            # 只保留最近 7 天：这是个诊断用的旁路计数，不承担历史职责。
            #
            # ⚠️ 两个边界（2026-12-01 Codex 评审前的自查）：
            #   ① key 形状：`k < day` 对非字符串（坏文件里 `"123": {...}` 还好，
            #      但 `null`/数组做 key 时 JSON 不可能，主要是数字 key）会抛
            #      TypeError —— 外层 except 会整笔吞掉，**计数静默失效**。
            #      先 isinstance 判字符串再比。
            #   ② 逐个删：`len(d) > 7` 必须在**每次 pop 后重算**，写成列表
            #      推导时 `len(d)` 是循环开始前算好的快照，8 天 + 5 个旧日期
            #      会一次删光（不是删到剩 7）。诊断数据删多点无害，但语义
            #      不准，还是写对。
            for k in sorted(k for k in d if isinstance(k, str)):
                if len(d) <= 7:
                    break
                if k < day:
                    d.pop(k, None)
            row = d.get(day)
            if not isinstance(row, dict):
                row = {}
            row[name] = int(row.get(name) or 0) + int(n)
            d[day] = row
            return d
        _locked_update(SOURCE_STAT_FILE, _mut)
    except Exception:
        # 计数是旁路，坏了绝不影响取数（同 `_host_stat_bump` 的取舍）
        pass


def _host_stat_bump(host, ok):
    """记录一次请求结果。只记最近 200 次，避免历史包袱让主机永远翻不了身。

    ⚠️ 2026-10-08 并发审查：原实现是"进程启动时加载一次 -> 内存累加 ->
    每次整份写回"。collect 与 analyze 并发时，后写者用自己启动时的旧快照
    覆盖先写者的增量（lost-update）——成功率统计回退、熔断被推迟、坏主机
    继续被请求白扣配额。改为 flock 内**重新读盘**再累加（与 dcache_set 同模式）。
    """
    now = time.time()
    def _mu(d):
        st = d.get(host)
        if not isinstance(st, dict):
            st = {"ok": 0, "fail": 0, "last_ok": 0.0}
        try:
            ok_n = int(st.get("ok", 0)); fail_n = int(st.get("fail", 0))
        except (TypeError, ValueError):
            ok_n = fail_n = 0
        last_ok = st.get("last_ok", 0.0)
        if not isnum(last_ok):
            last_ok = 0.0
        if ok:
            ok_n += 1
            last_ok = now
            # 成功时衰减失败计数：主机恢复了就该被重新信任
            fail_n = max(0, int(fail_n * 0.5))
        else:
            fail_n += 1
        if ok_n + fail_n > 200:
            ok_n = int(ok_n * 0.5)
            fail_n = int(fail_n * 0.5)
        d[host] = {"ok": ok_n, "fail": fail_n, "last_ok": last_ok}
        return True
    _locked_update(_HOST_STAT_FILE, _mu, indent=1)
    # 刷新进程内视图（clear 后重载 = 与盘上合并后的真值一致），
    # 供本进程后续 _host_rate()/排序键读取。
    _HOST_STAT.clear()
    _HOST_STAT["loaded"] = False
    _host_stat_load()

def _host_rate(host):
    """滚动成功率 0.0~1.0。样本不足时给中性值 0.5（不做过度判断）。"""
    _host_stat_load()
    st = _HOST_STAT.get(host)
    if not isinstance(st, dict):
        return 0.5, 0.0
    ok, fail = st.get("ok", 0), st.get("fail", 0)
    n = ok + fail
    if n < 3:
        return 0.5, st.get("last_ok", 0.0)
    return ok / n, st.get("last_ok", 0.0)

def _host_of(url):
    """从 URL 取主机名（用于 _host_dead 缓存键）。"""
    try:
        return url.split("//", 1)[1].split("/", 1)[0]
    except Exception:
        return url

# ==========================================================================
# 边缘 IP 钉住与失效切换（2026-11-30）
# --------------------------------------------------------------------------
# 起因：同事给的现场经验 ——「直接访问域名就容易风控，定死一个边缘 IP 到
# host，挂了就换」。这条与本文件的实测完全对得上：
#
#   本文件 2026-10-22 那轮扫描的结论是「拦截发生在 TLS 层/SNI 侧」、
#   「封禁是按『主机 × 端点 × 协议』三元组生效」，而 2026-11-10 又实测到
#   「push2 的 HTTPS 已解除封锁」—— 同一台主机、同一个协议，两种结论。
#
# 那只剩一个解释：**同一个域名的多个边缘 IP 状态不一致**，而每条 `curl`
# 都是一次全新的 DNS 查询，于是每轮落到哪台边缘是随机的。这解释了
# 全部反常现象：
#
#   · 逐主机 × 逐端点 × 协议扫描出"矩阵式"结果（不是整体封、也不是不封）
#   · 同一天 09:57 起 push2test「全端点 000 不可达」，而前一刻还是 8/8
#   · clist 在 HTTP 下"全部被拒" —— 那不是端点级封锁，而是当时抽到的
#     那几台边缘拒了它
#
# 所以修法不是"换域名/换协议"，而是把边缘固定下来：
#
#   1. 解析出该域名的全部 A 记录（候选边缘）
#   2. **钉住一个**，用 `curl --resolve host:port:ip` 强制连它
#      （URL 里仍是域名，所以 Host 头、SNI、证书校验全都不变 ——
#       这一点很重要：换成裸 IP 直连会立刻因 SNI/证书不匹配而失败，
#       而 `--resolve` 只改"连哪台"，不改"我是谁"）
#   3. 连续失败到阈值就**换下一个候选**；候选耗尽则重新解析
#   4. 钉住结果落盘，重启后继续用同一个 IP（否则重启就等于重新抽奖）
#
# ⚠️ 边界（必须写清，否则会被当成"万能解"):
#   · 它解决的是**边缘不一致**，不解决限频。真正限频时换 IP 只会更快被封,
#     所以限流（RL）与这里的换 IP 是两个独立机制，不能互相顶替。
#   · 它**不改变 SNI**。若上游真按域名在 TLS 层拦，`--resolve` 无效 ——
#     那种情况只能走明文 HTTP 或代理（本文件已有这两条路）。
#   · 因此它是**锦上添花的一层**：拿不到/用不上时，行为与原先完全一致。
EDGE_PIN_FILE = p_cache("edge_pins.json")
#: 同一个 IP 连续失败几次才换。取 2：一次失败可能是抖动，
#: 两次就换 —— 而换的成本只是一次 `--resolve` 参数变化，几乎为零。
EDGE_FAILS_TO_ROTATE = 2
#: 候选上限。5 个够覆盖常见 CDN 边缘数，又不会让失败重试放大成 5 倍流量。
EDGE_MAX_CANDIDATES = 5
#: 候选列表的保鲜期：超过就重新解析（边缘会变，钉太死反而钉在死 IP 上）。
EDGE_REFRESH_S = 6 * 3600
#: 钉住的候选**全部试过一轮都连接失败**后，先"不钉"多久（秒）。
#:
#: `[实测]` 2026-12-24 09:30 起本机到东财 `push2/push2delay/push2his` 的连接
#: 被上游回绝（curl `000`、连接耗时 0.1s 左右），但**裸系统解析**在 11:47
#: 还回 `200 / 0.14s`；当天生产 `watch.log` 里「边缘 IP 切换」32 条
#: （`push2` 的候选只有一个 47.112.165.11，拨回后只会再钉回同一台死 IP），
#: 熔断 14 次、firecrawl 26 次、keenable 10 次 —— 钉死的候选把"系统解析
#: 也许能成"的那条路堵掉了。候选本来就旋转解析（`resolved_at=0`），但
#: 重新解析拿到的还是同一批 IPv4 边缘。这里在"全部候选失败一轮"后，
#: 先让出一段窗口（`_edge_args` 返回空 = 不钉、走系统解析，可能走到
#: IPv6 / Happy Eyeballs 的另一条路），窗口过了再恢复钉住。
#: 取 600s：和本文件其它主机级冷却同量级，失败一轮的代价只有一次请求。
EDGE_BYPASS_S = 600


def _edge_load() -> dict:
    try:
        with open(EDGE_PIN_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _edge_save(d: dict) -> None:
    # ⚠️ 权限口径（2026-12-07 变异基线实测）：原实现裸 `open(tmp,"w")` +
    # `os.replace`，继承 umask 落 0644 —— [状态文件权限] 判「group/other
    # 位」红。改走 `_atomic_write_json`：mkstemp 0600 + fsync + replace，
    # 与 state/cache 其余缓存同一口径（目录也由它按 0700 建）。
    try:
        _atomic_write_json(EDGE_PIN_FILE, d)
    except Exception:
        pass          # 落盘失败不影响本轮，只是下次重启要重新抽签


#: 代理工具的 fake-IP 网段（Clash/Surge 默认 `198.18.0.1/16`，
#: 部分工具用 `240.0.0.0/4`）。这些地址**不是真实边缘**，
#: 而是本机代理自建的映射。把它们钉住是有害的：
#: fake-IP 映射随代理会话变化，跨重启沿用旧映射会把请求
#: 送到**错误的域名**上去（同一个 198.18.x.x 昨天指向东财、今天可能指向别的）。
_FAKE_IP_NETS = ("198.18.", "198.19.", "240.", "127.", "0.")


def _is_fake_ip(ip: str) -> bool:
    return any(ip.startswith(p) for p in _FAKE_IP_NETS)


#: `dns_fake_ip()` 的进程内缓存（域名 -> bool）。自检每轮新进程，
#: 且一次自检只问一两个域名，不存在陈旧问题。
_DNS_FAKE_CACHE: dict[str, bool] = {}


def dns_fake_ip(host: str) -> bool:
    """该域名的**系统解析**是否落入代理的 fake-IP 网段。

    用途只有诊断：宿主机开着 TUN/透明代理（Clash/Surge 的 fake-IP 模式）时，
    所有域名都会被解析到 `198.18.x.x`，直连能否成功完全取决于代理规则。
    这时东财取数失败**不代表**东财不可用，也不代表本仓库坏了 ——
    自检把这句话打出来，运维才不会朝错误方向排查。

    ⚠️ 只读、失败一律 False：诊断信息绝不能反过来影响取数。
    """
    h = (host or "").strip().lower()
    if not h:
        return False
    if h in _DNS_FAKE_CACHE:
        return _DNS_FAKE_CACHE[h]
    _r = False
    try:
        import socket
        for fam, _t, _p, _c, sa in socket.getaddrinfo(h, None):
            # ⚠️ 只用 TUN/fake-IP 网段（198.18/15、240/4）判断，
            # 不用 `_is_fake_ip` 的全集：那里还含 127./0.（边缘钉住时
            # "不要钉本机地址"），拿它做诊断会把 hosts 文件映射也报成 TUN。
            if fam == socket.AF_INET and str(sa[0]).startswith(
                    ("198.18.", "198.19.", "240.")):
                _r = True
                break
    except Exception:
        _r = False
    _DNS_FAKE_CACHE[h] = _r
    return _r


def _resolve_via_doh(host: str) -> list[str]:
    """经 DoH 拿**真实** A 记录（可选，`MW_EDGE_DOH=1` 开启）。

    为什么需要这条路：本机若跑着 fake-IP 模式的透明代理，**连外部 DNS
    的 UDP/53 都会被劫持**（实测 `dig @223.5.5.5` 与 `@8.8.8.8` 都返回
    同一批 `198.18.x.x`）。那种环境下系统解析永远拿不到真实边缘，
    `--resolve` 也就无对象可钉。DoH 走 443，绕开了这层劫持。
    """
    import urllib.request

    for url in (
        f"https://223.5.5.5/resolve?name={host}&type=A",
        f"https://1.1.1.1/dns-query?name={host}&type=A",
    ):
        try:
            req = urllib.request.Request(url, headers={
                "accept": "application/dns-json",
                "user-agent": UA,
            })
            with urllib.request.urlopen(req, timeout=6) as r:
                d = json.loads(r.read().decode("utf-8", "replace"))
        except Exception:
            continue
        # **形状必须逐层守**（2026-11-30，自检当场抓到）：DoH 是外部输入，
        # `json.loads` 能成功但结果是 list/标量，`Answer` 也可能是 dict 而不是
        # list（那样 for 出来的是**键名字符串**，`a.get` 直接 AttributeError）。
        # 与 `proxy_json`/`firecrawl_json`/`cj` 同一判据：非预期形状当失败处理，
        # 不猜。异常会冒到 `_resolve_edges` 的调用方 —— 而那是热点主路径。
        if not isinstance(d, dict):
            continue
        _ans = d.get("Answer")
        if not isinstance(_ans, list):
            continue
        out = []
        for a in _ans:
            if not isinstance(a, dict):
                continue
            # type 1 = A 记录；CNAME 链（type 5）跳过，它的 A 记录也在同一个
            # Answer 数组里
            if a.get("type") == 1:
                ip = str(a.get("data") or "")
                if ip and not _is_fake_ip(ip) and ip not in out:
                    out.append(ip)
        if out:
            return out[:EDGE_MAX_CANDIDATES]
    return []


def _resolve_edges(host: str) -> list[str]:
    """解析域名的全部 A 记录；**剔除代理的 fake-IP**。

    ⚠️ 用 `getaddrinfo` 而不是 `gethostbyname`：后者只回一条，
    而我们要的正是"全部候选"。

    ⚠⚠ fake-IP 必须剔除（2026-11-30，实测）：本机跑 fake-IP 模式的
    透明代理时，`getaddrinfo` 对每个域名只返回**一个** `198.18.x.x`。
    把它钉住看着"稳定"，实则把代理的临时映射固化到了磁盘上 ——
    重启后同一地址可能已指向另一个域名。剔除之后返回空列表，
    `_edge_args` 随之返回空参数，**行为退回到与原先完全一致**。
    """
    import socket

    out: list[str] = []
    if os.environ.get("MW_EDGE_DOH") == "1":
        out = _resolve_via_doh(host)
    if not out:
        try:
            for fam, _t, _p, _c, sa in socket.getaddrinfo(host, None):
                if fam != socket.AF_INET:
                    continue       # 只要 IPv4：`--resolve` 配 AAAA 要另写参数
                ip = sa[0]
                if _is_fake_ip(ip):
                    continue       # 代理的 fake-IP，见上方注释
                if ip not in out:
                    out.append(ip)
        except Exception:
            return []
    return out[:EDGE_MAX_CANDIDATES]


def _edge_pick(host: str, now: float | None = None) -> str | None:
    """取该主机当前钉住的 IP；没有就解析一批并钉第一个。"""
    if not host:
        return None
    now = time.time() if now is None else now
    d = _edge_load()
    e = d.get(host)
    if not isinstance(e, dict):
        e = {}
    if now < float(e.get("bypass_until") or 0):
        return None                # 候选全灭后的"不钉"窗口：走系统解析
    cands = e.get("cands")
    if not (isinstance(cands, list) and cands and
            now - float(e.get("resolved_at") or 0) < EDGE_REFRESH_S):
        cands = _resolve_edges(host)
        if not cands:
            return None            # 解析不出来：不钉，行为与原先一致
        e["cands"] = cands
        e["resolved_at"] = now
        e["idx"] = 0
        e["fails"] = 0
        d[host] = e
        _edge_save(d)
    idx = int(e.get("idx") or 0)
    if not (0 <= idx < len(cands)):
        idx = 0
    return cands[idx]


def _edge_args(url: str) -> list[str]:
    """给 `curl` 拼 `--resolve`，把本次请求钉到固定边缘上。

    **拿不到就返回空列表** —— 调用方无条件拼接，所以"不钉"必须是无害的。
    """
    if os.environ.get("MW_EDGE_PIN", "1") == "0":
        return []                  # 应急开关：怀疑钉错 IP 时一键退回系统解析
    # ⚠️ `_host_of()` 在 URL 带端口时**会把端口一起返回**
    # （实测 `https://h:8443/x` -> `"h:8443"`）。直接用会拼出
    # `h:8443:8443:ip` 这种四段参数，curl 直接报错 —— 而那是**静默变坏**：
    # 所有请求都会失败，看起来像"上游全挂"。这里显式拆出端口。
    hostport = _host_of(url)
    if not hostport:
        return []
    host, _, host_port = hostport.partition(":")
    if not host:
        return []
    # 本地/回环地址不用钉（测试夹具、代理）
    if host in ("127.0.0.1", "localhost", "::1"):
        return []
    ip = _edge_pick(host)
    if not ip:
        return []
    port = int(host_port) if host_port.isdigit() else (
        443 if url.startswith("https://") else 80)
    return ["--resolve", f"{host}:{port}:{ip}"]


def _edge_ok(url: str) -> None:
    """请求成功：清零失败计数，保持钉住。"""
    host = _host_of(url)
    if not host:
        return
    d = _edge_load()
    e = d.get(host)
    if isinstance(e, dict) and e.get("fails"):
        e["fails"] = 0
        d[host] = e
        _edge_save(d)


def _edge_fail(url: str) -> None:
    """请求失败：累计；到阈值就换下一个候选。

    ⚠️ 只在**连接级失败**上调用（空响应/非 JSON/超时/rc!=0）。
    403/429 这类"服务端明确回话"的不算 —— 那是限流或封端点，
    换 IP 只会让情况更糟（见文件头注释的边界）。
    """
    host = _host_of(url)
    if not host:
        return
    d = _edge_load()
    e = d.get(host)
    if not isinstance(e, dict):
        return                     # 没钉过，无需记录
    cands = e.get("cands")
    if not isinstance(cands, list) or not cands:
        return
    e["fails"] = int(e.get("fails") or 0) + 1
    if e["fails"] >= EDGE_FAILS_TO_ROTATE:
        e["idx"] = (int(e.get("idx") or 0) + 1) % len(cands)
        e["fails"] = 0
        # 轮回到第一台说明全都试过一轮：把候选作废，下次重新解析；
        # 并进入"不钉"窗口 —— 重新解析拿到的往往还是同一批边缘 IP，
        # 而那批已被证明连不上，系统解析（含 IPv6）至少是另一条路。
        if int(e["idx"]) == 0:
            e["resolved_at"] = 0
            e["bypass_until"] = time.time() + EDGE_BYPASS_S
            try:
                _daily_log_once(host, "edge-bypass",
                                f"钉住的边缘 IP 全部试过一轮都连不上"
                                f"（{host}）—— 接下来 {EDGE_BYPASS_S}s 不钉，"
                                "走系统解析（含 IPv6）；之后自动恢复钉住")
            except Exception:
                pass
        log(f"边缘 IP 切换 {host} -> {cands[int(e['idx'])]}"
             f"（连续 {EDGE_FAILS_TO_ROTATE} 次连接失败）")
    d[host] = e
    _edge_save(d)


def _host_key(url):
    """健康度/判死的键：**协议 + 主机名**。与 `_host_of()` 分工。

    ⚠⚠ 2026-11-10（Codex P2）：原来全部用 `_host_of()`（**不含协议**）。
    而 `EM_HTTPS` 与 `EM_HTTP` 是**同一台主机的两种协议**、帮助度却完全不同
    （本仓库自己的 `_host_name` 就为此专门区分 `em_push2` / `em_push2_http`）。
    用同一个键的后果：一批 HTTP 请求失败会让 **HTTPS 候选一起被判死
    30 分钟**，之后 `cj()` 跳过直连只走兜底 —— 而 HTTPS 可能全好。
    反之，两个活探测也会互相污染健康分。

    ⚠ 但 `PERMANENTLY_DEAD` 必须继续用 `_host_of()`——那是“这台主机人工确认封锁”，
    与协议无关。两个语义不能合并。
    """
    h = _host_of(url)
    return ("http://" if url.startswith("http://") else "https://") + h


def _host_name(url):
    """主机短名，写进 row['_src'] 与日志，便于回查数据来自哪台。

    ⚠️ 2026-10-22：必须带上**协议**。候选池里现在同时有
    `https://push2his…`（全端点被封）与 `http://push2his…`（可用），
    两者主机名相同 —— 只按主机名归一会让日志与 `_src` 完全无法区分
    "这轮的数据是走通的那台还是被封的那台"，上面那张封锁矩阵也就
    没法在事后回放里核对。
    """
    h = _host_of(url)
    _http = url.startswith("http://")
    if h.startswith("push2delay"):
        return "em"
    if h.startswith("push2test"):
        return "em_test"
    if "his" in h:
        return "em_his_http" if _http else "em_his"
    if h.startswith("push2."):
        # ⚠ 2026-11-10：原注释说“push2.eastmoney.com 只有明文可用
        # （HTTPS 全端点 rc=52）”—— 那个封地**已解除**。
        # `[2026-11-10 实测]` HTTPS 三个端点全 200，板块 f2 与明文逐位一致。
        # 协议仍要分开标注（与 push2his 同理）：日志里要能区分
        # “这轮走的是 HTTPS 还是明文”，否则断开后无法回放。
        return "em_push2_http" if _http else "em_push2"
    return h

def _ordered_em_hosts():
    """按**实测可用性**排序返回行情主机，最优在前。

    排序键 (永久封锁, 已死, -成功率, -上次成功时间)：
      · 未永久封锁 > 永久封锁  —— `PERMANENTLY_DEAD` 是**人工确认**的硬事实
      · 未死 > 已死            —— _host_dead 是硬证据（TTL 30 分钟会自愈）
      · 成功率高 > 成功率低    —— 滚动统计，样本 <3 次时中性 0.5
      · 最近成功 > 久未成功    —— 同一成功率下偏好新鲜的

    ⚠️ 必须把 `PERMANENTLY_DEAD` 排在**第一位**。原先只判 `_host_dead`，
    而它有 30 分钟 TTL —— 过期后 `push2delay` 就重新参与排序。
    `[实测]` 2026-09-30：TTL 过期后它成功率仅 **3.4%**（ok=1 / fail=28），
    却因为"两台主机里总得排一个在前"而仍可能被先试到。
    `cj()` 内部已能拦住它（见那里的 `PERMANENTLY_DEAD` 判定），
    但那是**第二层**兜底 —— 排序层是"该不该把它当候选"的第一道判断，
    两层都要判，否则第一层失效时没有任何提示。

    不剔除任何主机：_host_dead 有 TTL、`PERMANENTLY_DEAD` 也可能被解封，
    排在后面仍会被试到（且被 `cj()` 拦下）。
    """
    _host_stat_load()
    def key(h):
        perm = 1 if _host_of(h) in PERMANENTLY_DEAD else 0
        # ⚠ 用 _host_key（含协议）：否则 HTTP 失败会把 HTTPS 候选一起排到末位
        # ⚠️⚠️ 2026-11-19（P0，生产事故）：排序**只读**判死状态，绝不触发半开探测。
        #
        # `_host_dead()` 有个隐藏副作用：冷却期过后它会**消费掉本轮唯一的
        # 探测令牌**（`_HALF_OPEN_TRIED.add(host)`），返回 False 表示"放行"。
        # 而排序函数每轮要调它 **5 次**（每台主机一次）—— 于是令牌在
        # **排序阶段就被吃光**，等 `cj()` 真正要发包时那次判定已变成
        # "本轮探过了，继续判死"，直连被跳过、直接砸到 firecrawl 兜底。
        #
        # `[实测]` 沙箱复现（n=7、冷却已过）：
        #     不先排序 → _host_dead() = False（放行直连）
        #     先排序后 → _host_dead() = True （直连被跳过，走兜底）
        # 同一时刻、同一份状态，结论相反。
        #
        # 生产后果就是 2026-11-19 10:00 那条推送：板块 0/12 全灭，
        # 「数据本轮不可用」。判死状态显示的 n 只增不减（7→8），
        # 因为探测令牌每轮都被排序吃掉，直连永远没机会成功、`_clear_dead()`
        # 永远不会被调用 —— 指数退避于是从 5 分钟一路爬到 60 分钟。
        #
        # 修法：排序用 `half_open=False`（纯读，不消费令牌）。
        dead = 1 if _host_dead(_host_key(h), half_open=False) else 0
        rate, last_ok = _host_rate(_host_key(h))
        return (perm, dead, -rate, -last_ok)
    return sorted(EM_HOSTS, key=key)


def _ordered_real_em_hosts():
    """行情主机候选，**剔除测试环境 push2test**。

    ⚠️⚠️2026-11-21（P0数据正确性，第三次收口）：实时行情**一律走这里**，
不要直接调 `_ordered_em_hosts()`。

背景：`EM_HOSTS`里的 `EM_TEST`（push2test.eastmoney.com）是**测试环境**，
返回的是一份它自己的模拟盘。`[实测]`2026-11-21对同一批标的：

    f2点位2212.34 vs真值2001.74
    f3涨跌幅 +3.24% vs真值 -6.59% ←符号相反
    f62主力 -3316万 vs真值 -9.8亿 ←差30倍
日K11-20收1892.10 vs真值2001.74（且伪造出周六的 K线）

这个源"看起来健康"（有限正数、时间戳新鲜、无跳变），`_valid_quotes()`
与新鲜度闸门都拦不住，`_mark_dead`也不会判它死 ——所以它还会被
    **排序到第一位**（滚动统计里它139/0，比真主机"还好")。

    ##为什么要单独收口成一个函数

修这个洞的过程是典型的「同一真值抄多份，改一处漏两处」：
第一次只修 `quotes()` → `clist`漏网
第二次补 `clist`/`trends2` →板块日K漏网
第三次补板块日K → `alert`的大盘资金 / `feeds.health` /热点量比漏网

每次都是"下一个消费方"。故改为**一个函数、所有实时消费方共用**，
并由自检的 AST扫描强制「实时取数模块不得直接调 `_ordered_em_hosts()`」，
让下一次新增消费方当场变红，而不是等用户看到假数据。
    """
    _t = _host_of(EM_TEST)
    return [h for h in _ordered_em_hosts() if _host_of(h) != _t]

# 港股 secid -> 腾讯代码。腾讯是港股的实际权威源（qt.gtimg.cn）。
_TX_HK = {
    # ⚠️ 港股指数必须用 **r_ 前缀（实时）**：不带前缀的 hkHSI/hkHSTECH 是
    # **延迟 15 分钟**的行情（实测 2026-10-08 实时探针：hkHSI 时间戳
    # 15:44:34 vs r_hkHSI 15:59:39）。后果是每天 13:00–13:15 恒生/恒生科技
    # 被新鲜度闸门丢弃 3 轮（午休豁免 13:00 整结束，而延迟源的最新报价
    # 还停在 12:00，年龄 45–75 分钟 > 20 分钟阈值）—— hist 缺行、
    # hstech 三态静默不可判。个股本来就用的 r_ 前缀，指数是唯一漏网。
    "100.HSI":    "r_hkHSI",
    "124.HSTECH": "r_hkHSTECH",
    "116.00700":  "r_hk00700",
    "116.09988":  "r_hk09988",
    "116.00981":  "r_hk00981",
    "116.01810":  "r_hk01810",
    "116.03690":  "r_hk03690",
    "116.09618":  "r_hk09618",
}

def _hk_quotes_via_tencent(secids):
    """港股行情走腾讯，返回与 quotes() 兼容的 {secid: row}。

    为什么不复用 feeds.backup_quotes：它按**短码**建键（00700），而调用方
    （build_brief / collect）用的是完整 secid（116.00700）。原先靠下游补别名
    兜住，既绕又脆。这里直接按请求的 secid 建键，一次到位。
    """
    import feeds
    pairs = [(i, _TX_HK[i]) for i in secids if i in _TX_HK]
    if not pairs:
        return {}
    t = feeds.from_tencent([tk for _, tk in pairs])
    out = {}
    for secid, tk in pairs:
        row = t.get(tk)
        if not row:
            continue
        px, chg = row.get("px"), row.get("chg")
        if not (isnum(px) and px > 0):
            continue
        out[secid] = {"f12": secid.split(".")[-1], "f14": row.get("name"),
                      "f2": px, "f3": chg, "_src": "tencent",
                      "_cross_ok": True,    # 已在取数处做过正数校验
                      # ⚠️ _ts 必须透传。港股**只走这条路径**（见 quotes() 里
                      # "不要改成 _try_hosts" 那段），而 quotes() 末尾的新鲜度
                      # 闸门只对带 _ts 的行走 —— 原先这里把 _ts 丢了，于是
                      # **整个港股的新鲜度闸门从未生效过**：
                      # feeds.from_tencent 明明解析并保留了 _ts（它的注释还
                      # 专门说明"备用源原先完全不输出时间戳，无法区分今天的
                      # 收盘价与上周五的收盘价"），却被本函数在这一步扔掉。
                      # 后果与 _is_ts_stale 那个 NameError 是同一个失败模式：
                      # 腾讯在休市/限流时返回上一交易日的港股价格，会被当成
                      # 现价写进推送，日志里零痕迹。实测（2026-09-27）：
                      # 构造昨日时间戳，quotes(["124.HSTECH"]) 照原样返回。
                      # A股路径没这个问题 —— 它走 _fetch → _valid_quotes，
                      # 行里的 _ts 被保留。
                      "_ts": row.get("_ts", ""),
                      # ⚠️ 2026-12-17（复评 P1）：**`_ts_unknown` 也要透传**。
                      # 上一轮给 from_tencent 补了这个标记，但港股只走本函数，
                      # 构造行时把它丢了 —— 港股的新鲜度闸门于是仍静默放行
                      # 空时间戳行，P1 在港股没闭环。
                      **({"_ts_unknown": True} if row.get("_ts_unknown") else {})}
    return out or {}

def _row_stale_verdict(row, now, hk=False):
    """单行行情是否**陈旧**（`_row_stale` 的纯函数内核，2026-12-17 抽出）。

    抽出理由：原先它是 `quotes()` 里的闭包，测试只能 `hasattr` 一下，
    下游判据改坏也不会红（复评 P3）。
    """
    if not isinstance(row, dict):
        return False
    if row.get("_ts_unknown"):
        return True
    if not row.get("_ts"):
        return False
    return bool(_is_ts_stale(row["_ts"], now,
                             market=("hk" if hk else None),
                             cross_day_only=bool(row.get("_ts_crossday"))))


def _valid_quotes(o, min_ratio=0.5):
    """数据合理性校验：返回过滤后的 dict，或 None 表示不可用。

    判据：
      · o 必须是 dict 且非空
      · 至少 min_ratio 比例的条目含**有限正数**的 f2（现价）
    剔除 f2 <= 0 / 非数（停牌占位、字段错位返回 0）。

    为什么需要：EM_TEST(push2test) 对港股会返回**字段错位**的数据 ——
    实测腾讯控股 f2=661.5（真值 441.6，差 49.8%）、涨幅 f3=+60.64%。
    这类"请求成功但数据是错的"最危险：不报错、不入日志、直接进推送。
    所以不能只判"有没有返回"，必须判"返回的是不是合理数字"。
    """
    if not isinstance(o, dict) or not o:
        return None
    # ⚠️ 必须**真的剔除**坏项，不能只统计后原样返回。
    # 文档一直写"返回过滤后的 dict…剔除 f2<=0/非数"，但原实现只数了个比例
    # 就 `return o` —— 坏行（停牌占位 f2=0、字段错位返回 "-"）**原样进结果**。
    # 后果不只是"多一行垃圾"：
    #   quotes() 末尾的备用源补齐是 `miss = [i for i in ids if i not in out]`
    #   —— 坏行**键已存在**，于是该标的永远不会被备用源补上，下游拿到
    #   f2=0 后在 push 里渲染成「科创50 +0.00%」这种看着正常、其实是没数据的
    #   数字（analyze 的 isnum 守卫只挡 "-"，挡不住 0）。
    # 剔除后键消失，备用源补齐自然接管。
    #2026-11-21（P1）：**只验 f2不够**。原判据是
    # `isnum(v.get("f2")) and v["f2"] >0` —— f3、量级、与 f2内部一致性全不验。
    # [实测]喂 {"f2":3533.79,"f3":60.64}与 {"f2":999999.0}都原样返回。
    #后果：源字段漂移时 f2合法而 f3错位的行会过闸门，
    # alert.check_index拿 f3算3σ ->群里推「上证 +60%」这种假异动；
    # f2=999999这种明显荒谬的点位也会进快照与推送。
    #判据（宁可剔掉让备用源补齐，也不让错数进链路）：
    #① f2必须是有限正数（原有）；
    #② f3（涨跌幅%）若给出，必须在 ±25%内 —— A股/指数单日不可能超此；
    #③ f2不能是荒谬量级（>1e7，指数与个股都远低于此）。
    _F3_MAX =25.0
    _F2_MAX =200000.0
    def _row_ok(_v):
        if not (isinstance(_v, dict) and isnum(_v.get("f2"))):
            return False
        if not (_v["f2"] >0 and _v["f2"] < _F2_MAX):
            return False
        _f3 = _v.get("f3")
        if _f3 is not None and (not isnum(_f3) or abs(_f3) > _F3_MAX):
            return False
        return True

    bad = [k for k, v in o.items() if not _row_ok(v)]
    for k in bad:
        del o[k]
    if not o or len(bad) / (len(o) + len(bad)) > (1 - min_ratio):
        return None
    return o

def _inject_ts(o):
    """给 `_fetch` 产出的原始 EM 行注入 `_ts`（2026-10-28）。

    抽成独立函数的理由是**可测**：原先它是 `_fetch` 里的一段内联
    循环，测试只能拿源码子串去断言 —— 而子串在注释里也存在，
    断言恒真。现在直接喂行进来看标记。

    ⚠️ 不覆盖已带 `_ts` 的行（快照复用/备用源注入的时间戳必须原样保留）。

    ⚠⚠ 2026-11-07（复核 F5）：f124 不可用的行原来**什么标记都不留**。
    下方 `quotes()` 的新鲜度闸门对「无 `_ts`」的行直接放行 —— 两个
    缺口叠在一起，这类行就**绕过了新鲜度闸门且不留痕迹**。
    同一语义在本文件里有三种处理：`_ts_unknown` → 丢行；`_ts` 缺失 → 放行；
    解析失败 → 放行且记一行日志。f124 缺失是第四条路径，也是唯一完全静默的一条。

    为什么这一步只标记、不直接判「丢」：这是**主路径**，而 f124 在
    集合竞价/停牌时本就可能缺失 —— 直接 fail-closed 会让整个市场在那些
    时段集体消失（跑一下午才能发现）。先把它变成**可观测**：标 `_ts_missing`，
    并在闸门里记一行 FEED 日志。
    ⚠️ 2026-12-03 复核（用户授权按实际使用决定）：**维持 fail-open**。
    生产 watch.log(.1)（覆盖 11-30～12-03）里「f124 缺失/非数值」出现
    **0 次** —— 真出现时闸门会逐行记 FEED 日志，不再是 11-07 时那种
    "完全静默"；而 fail-closed 一旦碰上上游字段变更会整轮清空行情，
    对盯盘工具的代价更大。保持放行 + 留痕。
    """
    for _x in o.values():
        if not isinstance(_x, dict) or _x.get("_ts"):
            continue
        _e = _x.get("f124")
        if isinstance(_e, (int, float)) and not isinstance(_e, bool) and _e > 0:
            try:
                _x["_ts"] = datetime.datetime.fromtimestamp(
                    float(_e)).strftime("%Y%m%d%H%M%S")
                # 这条链路只做「跨日」判据（见 `_is_ts_stale` 的
                # `cross_day_only` 参数）。集合竞价期间 f124 可能仍是昨日
                # 收盘时刻，20 分钟阈值会误杀盘前数据。
                _x["_ts_crossday"] = True
            except (OverflowError, OSError, ValueError):
                _x["_ts_missing"] = True
        else:
            _x["_ts_missing"] = True
    return o

def _fetch(host, ids, fields):
    """请求行情。返回 {代码: row}，代码取自请求的 secid。

    字段里会强制带上 f12（见下一行的 f 拼接），因为回填**依赖 f12**。
    调用方只传 f2,f3 时若不自补，f12 缺失会让整批结果对不上号。

    回填策略（两种，按数量是否吻合分流）：
      · len(rows) == len(ids) —— 按位置回填。东财 diff 顺序与请求 secids 一致。
      · 否则 —— 按 f12 与 secid 后缀**精确匹配**，匹配不上就不建键。
        （东财会静默跳过无效 secid，此时按位置回填会张冠李戴，详见下方注释。）

    ⚠️ 本函数**不会**过滤 f2<=0 的坏行 —— 那是 _valid_quotes 的职责。

    ⚠️ 会强制补 `f124`（行情更新时间戳，unix 秒）并注入 `_ts`（2026-10-28 修，
    P2）：原先主路径**从不带 _ts**，而 `quotes()` 末尾的新鲜度闸门只对
    `v.get("_ts")` 为真的行生效 —— 于是**闸门对 A 股主链路结构性失效**，
    实际只保护港股（腾讯路径）与备用源。一旦 EM 限流期回上一交易日点位，
    `_valid_quotes` 只校验"有限正数"，拦不住。
    `[实测]` 2026-10-28 盘中：f124 与 `time.time()` 相差 16s（指数/板块/
    个股全部如此），是可信的行情时刻。
    ⚠️ 但**判据必须放宽到"跨日"**（见 `_is_ts_stale` 的 `em=True` 分支）：
    A 股 09:15–09:25 集合竞价期间 f124 可能仍是**昨日**收盘时刻（撮合未出
    开盘价），用 20 分钟阈值会把整个盘前简报的 A 股数据全部丢掉。
    """
    f = fields if "f12" in fields.split(",") else fields + ",f12"
    if "f124" not in f.split(","):
        f += ",f124"
    d = cj(f"{host}/ulist.np/get?secids={','.join(ids)}"
           f"&fields={f}&ut={UT}&fltt=2&invt=2")
    # 配额耗尽哨兵必须**原样穿透**给 _try_hosts —— 它据此避免把本地限流
    # 误记为主机故障。返回空 dict 会被当成"主机失败"而标记死亡。
    # 三种「本地未发包」哨兵都原样穿透给 `_try_hosts`：
    # 配额耗尽 / 单台主机熔断 / **站点级不可达**（2026-12-01 加）。
    # 漏掉任何一个，它都会被当成"主机给了数据但没一项可用" -> `_mark_dead`
    # 把主机判死，于是恢复后还要多等一个 `DEAD_TTL` 才能回来。
    if d is RATE_LIMITED or d is HOST_CIRCUIT or d is SITE_DOWN:
        return d
    o = {}
    try:
        diff = d["data"]["diff"]
        rows = diff if isinstance(diff, list) else list(diff.values())
    except (TypeError, KeyError, AttributeError):
        return o
    # 按顺序回填：东财 diff 顺序与请求 secids 一致，但无效 secid 会被静默跳过，
    # 一旦错位就会张冠李戴。故仅在数量吻合时才按位置回填，否则丢弃。
    if len(rows) == len(ids):
        for i, x in enumerate(rows):
            if not isinstance(x, dict): continue
            # 键必须用**请求时的原始 secid**，不能用 f12。
            # 板块的 f12 是短码 "BK1036"，而调用方（build_brief / sectors.json）
            # 用的是完整 secid "90.BK1036" —— 键一短一长，q.get("90.BK1036")
            # 永远返回 None，导致 sectors.json 的 watch/push 板块**全部静默丢失**。
            # 这正是「固定看的板块」从来没出现在推送里的原因。
            o[ids[i]] = x
    else:
        # ⚠️ 数量不吻合（东财静默跳过无效 secid）时**绝不能按位置回填**。
        # 原实现 `o.setdefault(ids[i], x)` 把第 i 行配给第 i 个请求 secid ——
        # 一旦跳过，其后每个标的都拿到**前一个标的**的行情。且这种错值拦不住：
        #   · _valid_quotes 只校验"有限正数"，错位后的价格仍是真实价格 → 通过
        #   · quotes() 末尾的别名补齐是 `if i not in out` → 错值已存在，
        #     正确值永远不会覆盖它
        #   · _pq()/pick() 都是"完整 secid 优先" → 错值胜出
        # 结果：sectors.json 里任一 code 失效，该批其后所有标的在推送里
        # 全部是别人的数字。这正是 _valid_quotes 注释自己点名最危险的那类
        # ——「请求成功但数据是错的」。
        #
        # 改为**按 f12 与 secid 后缀精确匹配**：匹配不上就不建键。
        # 宁可缺数据（下游有 if not x 守卫，会降级/跳过），绝不错数据。
        by_short = {}
        for x in rows:
            if not isinstance(x, dict): continue
            k = x.get("f12")
            if k is not None and str(k) != "": by_short[str(k)] = x
        for sid in ids:
            x = by_short.get(str(sid).split(".")[-1])
            if x is not None: o[sid] = x
        # 短码键保留一份：备用源与部分调用方用短码取值
        for k, x in by_short.items():
            o.setdefault(k, x)
    # 注入 `_ts`（抽成函数以便单独测：现场逻辑在 `_fetch` 里不可命中）。
    _inject_ts(o)
    return o

def quotes(ids, fields="f2,f3,f6,f12,f14,f24,f62,f104,f105,f184",
           allow_backup=True):
    """行情快照。多主机故障转移 + 备用源降级。

    fields 里的 f104/f105 是**涨家数/跌家数**（仅 A 股指数返回，港股无）。
    加它们是为了让播报的「盘面」段有市场宽度可写 —— 原先只有指数涨跌幅，
    读者看不出"是普跌还是权重股拖累"（实测 2026-09-24 用户反馈盘面不够丰富）。
    多取两个字段不增加请求数（同一个 ulist.np 调用）。

    港股与A股分流：备用行情主机(EM_TEST)的港股字段陈旧（f18昨收对不上），
    实测 HSI/个股偏差可达 46%，所以港股只用主源，失败即走腾讯。
    A股与板块：主源 → EM_TEST → 腾讯/新浪等。
    返回 {代码: row}
    """
    # ⚠️ 新一轮开始：重置"本轮已计过失败的主机"与半开探测令牌。
    # 必须在这里（而不是 `_mark_dead` 里）—— 本函数是**顶层取数入口**，
    # collect/analyze 每轮各调它若干次。放在这里意味着"一轮 = 一次
    # quotes() 调用"：同一次调用里 12 个板块逐个失败只算 **1 次**，
    # 而不是 12 次（那会把指数退避放大一个数量级，见 `_mark_dead` 的注释）。
    _round_begin()
    ids = list(ids)
    hk  = [i for i in ids if _is_hk(i)]
    a   = [i for i in ids if not _is_hk(i)]
    out = {}

    # ---------- 行情主机顺序：动态、可探活 ----------
    # 原先硬编码 EM 为"主源"，只在它**已经失败之后**才用 EM_TEST。而
    # push2delay 已被按主机名永久封锁（curl exit 52 / Empty reply），
    # _host_dead() 早就把它标死了，但 quotes() 从不查这个标记 ——
    # 结果每轮都白打一次死主机、记一条 FEED 日志，再走 EM_TEST。
    # 实测 09-22 一天 119 次、09-23 143 次无谓失败。
    #
    # 改为：把两台主机视为**等价候选**，按 _host_dead() 健康度排序，
    # 先试健康的。健康的那台失败时才回退到另一台，并立刻标记死亡。
    # ⚠️⚠️ 2026-11-21（P0，数据正确性）：**实时行情绝不能问 `EM_TEST`**。
    #
    # `EM_HOSTS` 的注释说 EM 与 EM_TEST"等价、区别只在域名" —— 对
    # **接口形态**成立，对**数据内容**完全不成立。`[实测]` 2026-11-21 10:03
    # （EM 三台主机全被出口 IP 封禁、只剩 push2test 通的那个窗口）：
    #
    #     push2test（直连）: f2=3701.71  f3=+4.75   ← 伪造
    #     push2（经firecrawl）: f2=3533.79  f3=-1.23   ← 与腾讯/新浪逐位一致
    #     quotes() 实际返回:  3693.14 / 4221.32 / 2475.58（三大指数全部错）
    #
    # 这不是"口径差异"或"延迟"，是**测试环境的模拟行情**。`_valid_quotes()`
    # 拦不住（都是有限正数），新鲜度闸门也拦不住（时间戳是新的）。
    #
    # 其实本文件早就知道 EM_TEST 的 A 股数据坏掉了 —— 见 2643 行，
    # 日K 分流时写着「A股指数 EM_TEST 的日K**损坏**（上证 61 根里 14 根单日
    # 跳变 >15%），故 A股指数/港股 → 腾讯」。但那条结论只落到了**日K**路径，
    # **实时行情**这条一直沿用"两台等价"的旧假设，于是留下这个洞：
    # 平时 push2 通所以看不出来，一旦真主机被封就立刻把假数据推给用户。
    #
    # 修法：实时行情候选池剔除 push2test（`_host_of` 按域名比，与协议无关）。
    # ⚠️ 不能从 `EM_HOSTS` 全局删：clist 只有 push2test 能取（见 3392 行），
    # 删了板块会整段失明。这里只作用于 `quotes()` 的 A股/板块实时行情。
    # 剔除后若真主机全不可用，会落到 `feeds.backup_quotes`（腾讯/新浪）
    # —— 那两个源的值与真值一致（同一轮实测）。
    em_hosts = [h for h in _ordered_em_hosts()
                if _host_of(h) != _host_of(EM_TEST)]

    def _try_hosts(codes, tag):
        """按可用性顺序尝试各行情主机，**带回数据校验**。

        校验两层：
          ① 完整性 —— 该主机是否真的返回了数据（空/部分返回都算失败）
          ② 合理性 —— 返回的价格是否为有限正数（isnum 已排除 nan/inf/bool，
                       这里再排除 <=0 的占位值，如停牌时的 0）

        成功/失败都写进滚动统计，下一次 _ordered_em_hosts() 会据此重排。
        这让"哪台是主源"由**实测**决定，而不是靠硬编码。
        """
        got = {}
        for host in em_hosts:
            # ⚠️ 2026-11-21（P1）：预算耗尽就不再开始**新的**主机尝试。
            # 必须在调 `_fetch`/`cj` **之前**判 —— 在这里跳过不会有任何
            # 网络失败，因此也不会触发下面的 `_mark_dead`（假故障）。
            # 已经拿到的那部分 `got` 原样返回（部分数据仍有价值）。
            if data_expired():
                _daily_log_once(f"budget-stop-hosts-{tag}", "budget-hosts",
                                f"取数预算已耗尽，{tag} 停止尝试剩余主机"
                                f"（已取 {len(got)}/{len(codes)} 项）")
                break
            hn = _host_of(host)          # 裸主机名：用于 PERMANENTLY_DEAD（与协议无关）
            hk = _host_key(host)         # 协议+主机：用于健康度/判死（两种协议必须分开）
            # ⚠️ 永久封锁的主机**不参与尝试**（2026-10-22）。
            # `cj()` 认得 `PERMANENTLY_DEAD`，零发包直接返回 None —— 但这里
            # 的调用方会把它当成「这一轮它又失败了」：`_host_stat_bump(hn, False)`
            # 记一次假失败、`_mark_dead(hn)` 盖 30 分钟死亡戳并打一条
            # 「主机判死 … 若站点明明健康，查是否被瞬时超时误判」。
            # 零发包不可能是超时，这条日志把排查方向指向「误判」。
            # `[实测]` 2026-10-22 11:39:34 那条就是这个形态；
            # 统计侧 `push2delay: ok=1 / fail=35` 里相当一部分是假失败，
            # 真实故障信号被稀释。
            if hn in PERMANENTLY_DEAD:
                continue
            # ⚠️ 2026-10-22：候选池里有两台**只能服务非板块标的**的明文
            # HTTP 主机（见 _codes_for_host）。故每台主机只请求「还没取到
            # 且它有能力服务」的那部分。
            pending = [c for c in codes if c not in got]
            if not pending:
                return got
            sub = _codes_for_host(host, pending)
            if not sub:
                # 该主机不具备服务这批标的的能力（板块只在 HTTPS 主机上
                # 有可信序列）—— **不是失败**，不计入统计、不判死。
                continue
            # 这台能不能覆盖**全部**待取项？能，则它成功后就收工
            # （与旧行为一致：旧代码只有一台可用，成功即 return）。
            # 不能（HTTP 主机跳过板块），成功后还要继续往后找板块。
            # ⚠⚠ 2026-11-11（审查，P2）：**"被请求全部" ≠ "返回全部"。
            # `_covers_all` 只说明这台主机**有能力服务**这批标的（所以被要了全部），
            # 而它的回包可能**只含其中一部分**。
            # 原写在 `got.update(good)` 后 `if _covers_all: return got` ——
            # 于是首台只回上证、不回板块时就提前收工，后面能提供板块的
            # 主机**永远不被调用**；若备用源也不覆盖板块，盘面就少一块。
            # 正确判据：**pending 全部拿到才收工**（`got` 以 secid 为键）。
            o = _fetch(host, sub, fields)
            if o is SITE_DOWN:
                # 站点级不可达（2026-12-01）：该站点**该协议**本轮不再直连
                # —— 换下一台同协议主机也是同样的出口路径，同样会失败。
                # 不判死主机（那是单台概念）、不记失败：这是出口/站点问题。
                #
                # ⚠️ 2026-12-03（TUN 宿主机适配）：**continue 而不是 return**。
                # 原实现直接收工，把**另一条协议**的候选也跳过了 —— 而
                # `[实测]` TUN 宿主机上 HTTPS 全被 RST、`http://push2his`
                # 却是通的。分协议后，同协议主机的**直连**由 cj 本地短路
                # 跳过（兜底链仍会试，冷却期内几乎零成本）；另一条协议
                # 必须继续试。
                _daily_log_once(_site_key(hn), 'sitedown',
                                f'站点 {_site_of(hn)} 的该协议判定不可达，'
                                f'本轮跳过同协议主机（含 {hn}），'
                                f'其它协议候选仍会尝试')
                continue
            if o is HOST_CIRCUIT:
                # 主机熔断冷却中（会自愈）：**换下一台**，不判死、
                # 不记失败、更不放弃整轮候选（2026-11-05 修，P1）。
                _daily_log_once(hn, 'hostcircuit',
                                f'行情主机 {hn} 熔断冷却中，本轮换下一台')
                continue
            if o is RATE_LIMITED:
                # 配额耗尽：本地限流，与主机可用性无关 —— 直接放弃本轮，
                # **不标记主机死亡、不计失败**。
                log("日配额耗尽，本轮放弃取数（不记为主机故障）", "RATE")
                return got
            good = _valid_quotes(o)
            _host_stat_bump(hk, bool(good))
            if good:
                name = _host_name(host)
                for x in good.values():
                    x["_src"] = name
                # 按日计数：事后能回答"今天的数字来自哪台"，而不只是
                # "首选失败时打一行日志"（见 `_source_bump` 的说明）。
                _source_bump(name, len(good))
                # ⚠️ 判据是「**发生了降级**」，不是「不是 em」。
                # 原写 `if name != "em"` —— 那是"主源固定是 push2delay"
                # 时代的写法。而 push2delay 已进 `PERMANENTLY_DEAD`，
                # `_ordered_em_hosts()` 现在把 `em_test` 排在**第一**，
                # 于是它是**当前的首选主机**，每轮成功都被记成"顶上"。
                # `[实测]` 2026-09-30：当天 99 行「行情主机 em_test 顶上」，
                # 占全天 FEED 日志的 **98%** —— 把真实信号彻底淹没
                # （watch.log 是 2MB 单代轮转，噪音直接挤掉诊断信息）。
                #
                # 正确判据：成功的主机**不是排序首选**时才算降级。
                # 首选成功 = 正常路径，不记；次选顶上 = 首选失败，必须记。
                # 只在**还没取到任何东西**时判 —— 后续补缺口的那台不算
                # 顶上（它补的是首选**结构上服务不了**的标的，不是降级）。
                if not got and host is not em_hosts[0]:
                    log(f"行情主机 {name} 顶上（首选失败，{tag} {len(good)} 项）",
                        "FEED")
                got.update(good)
                # ⚠ 收工条件看**实际拿到了多少**，不看请求了多少。
                if not [c for c in codes if c not in got]:
                    return got
            else:
                # 该主机失败：标记死亡，冷却期内不再试
                _mark_dead(hk)
        if len(got) < len(codes):
            # 板块（90.*）缺了要单独说 —— 这是"唯一可信源是 HTTPS 主机、
            # 而它这轮失败了"的形态（HTTP 主机结构上不接板块），
            # 与"备用源没覆盖"完全不同，排查方向也不一样。
            _miss_blk = [c for c in codes if c not in got and c.startswith("90.")]
            if _miss_blk:
                log(f"{tag} 有 {len(_miss_blk)} 个板块标的未取到 —— "
                    f"板块序列只在 HTTPS 主机上有可信数据（HTTP 主机指数"
                    f"基点不同，见 _codes_for_host），本轮该源未成功", "FEED")
        return got

    # ── 免费优先：A 股指数先问 data.eastmoney.com（2026-12-28）────────
    # 为什么从"兜底"提前到"首选"：`[实测]` 12-28 早盘（12-19 的出口封锁还没解，
    # push2 直连全灭）每轮 4 个 A 股指数都要经 `cj` 掉进 firecrawl 兜底 ——
    # 09:17 与 09:22 两轮就记了 `firecrawl ok=11`（付费），而免费接口的指数
    # 快照与 push2 **逐位一致**（12-24 实测 6 条：f2/f3/f24/f62/f104/f105 全同）。
    # 这条与板块列表/成分股的"免费优先"是同一条口径：免费源是更省的取法。
    # 只接管 **A 股指数与板块**（1.000xxx / 0.399xxx / 90.BKxxxx）：
    #   · 板块同样逐位一致（12-28 实测 90.BK1036/1037 八项全同），
    #     每轮 21 个标的里有 12 个是 watch 板块 —— 这才是大头；
    #   · 港股走腾讯（那条链本来就是免费的，且 `alert` 对 HK 行的 `_src`
    #     有专门判据，别动）；
    #   · 个股没有免费形态（12-24 实测 `i:1.600519` rc=102；`s:600519` 回
    #     11313 行期权垃圾）。
    # 失败就照旧往下走（免费只是更省，不是替掉一条能跑的链路）。
    if (a and not data_expired()
            and (os.environ.get("MW_FREE_SECTORS") or "1") != "0"):
        _a_idx = [i for i in a
                  if _is_free_quote_secid(i) and not _is_hk(i)]
        if _a_idx:
            _fq0 = _free_quote_rows(_a_idx)
            _fq0 = _valid_quotes(_fq0) if _fq0 else None
            if _fq0:
                for _x0 in _fq0.values():
                    _x0["_src"] = "em_free"
                out.update(_fq0)
                _source_bump("em_free_quote", len(_fq0))
                _daily_log_once(
                    "em_free_quote_first", "hit",
                    f"A 股指数与板块行情走免费接口 data.eastmoney.com（首选，"
                    f"{len(_fq0)}/{len(_a_idx)} 项）—— 不消耗 firecrawl/keenable")
                a = [i for i in a if i not in out]
    if a:
        # ⚠️ 2026-11-21（P1）：`_try_hosts` 内部也有闸，但这里再判一次是
        # 为了**不打无谓的日志**（否则每台主机都记一条"预算耗尽"）。
        if data_expired():
            _daily_log_once("budget-skip-a", "budget-skip",
                            "取数预算已耗尽，跳过 A 股/板块取数（本轮盘面将缺失）")
        else:
            out.update(_try_hosts(a, "A股/板块"))
    # ⚠️⚠️ 2026-11-21（P1）：这一段必须放在 `if hk:` **之前**。
    # 第一版我写在了 `if hk:` 内部 —— `hk = []` 在 block 里赋值**不会**
    # 让已进入的 block 退出，港股照样去调腾讯、失败后又走 EM 回退
    # （实测零发包验证时 cj 与腾讯各被调了 1 次，闸门形同虚设）。
    # 这正是"闸门在 ≠ 闸门生效"的又一次现场复现。
    if hk and data_expired():
        _daily_log_once("budget-skip-hk", "budget-skip",
                        "取数预算已耗尽，跳过港股取数（本轮港股将缺失）")
        # ⚠️ 用**清空 hk** 而不是 `return out`：后者会跳过本函数末尾的
        # 别名补全与「新鲜度闸门」，等于顺手改了两处无关行为
        # （A 股短码别名不再补、陈旧行情闸门不再卡）。清空后自然落到
        # 公共收尾，语义最小。
        hk = []
    if hk:
        # ⚠️ 2026-11-21（P1）：港股走腾讯的独立路径（不走 cj），
        # 原先**完全不受全局上限约束** —— `[实测]` 11:40:20 那条
        # 「curl 超时(17s): qt.gtimg.cn」之后一路拖到 11:42:15
        # 「腾讯空响应（熔断/配额/兜底全败）」，近 2 分钟。
        # ---------- 港股：唯一可信路径是腾讯 ----------
        # 不要改成 _try_hosts()！实测 EM_TEST(push2test) 的港股 f2/f3
        # 字段口径与 A 股完全不同，返回的是**有限正数但错误的数**：
        #   腾讯控股 661.5（真值 441.0，差 +50.0%）、f3=+60.64%
        #   恒生指数 25737.6（真值 24824，差 +3.7%）
        #   阿里 119.0（真值 109.8，+8.4%）/ 中芯 65.2（真值 63.8，+2.2%）
        # 只有恒生科技恰好接近（+0.0%）—— 所以**不能按标的挑**，只能整类排除。
        #
        # 关键：这类错误 _valid_quotes() 拦不住（值都是有限正数），
        # 自检永远发现不了，必须靠**交叉源比对**。故港股直接走腾讯，
        # 从源头绕开这个坑；EM 仅在腾讯失效时作为最后手段。
        hk_key = {}
        try:
            hk_key = _hk_quotes_via_tencent(hk)
        except Exception as e:
            log(f"港股腾讯源异常: {e}", "FEED")
        if hk_key:
            out.update(hk_key)
        else:
            # 腾讯挂了才退到 EM（此时宁可要可能有偏差的数据，也不要空）
            # ⚠️ EM 若已在 PERMANENTLY_DEAD 里，**根本不该去试**：
            # `cj()` 会零发包直接返回 None，而下面 `elif not o:` 分支会
            # `_mark_dead(EM)` —— 把一台「人工确认已封锁」的主机再盖一次
            # 30 分钟死亡戳，并打一条「港股腾讯与EM均不可用」的日志。
            # 那条日志指向一个从未发生的网络失败（实测 2026-10-22 11:39:
            # 11:39:34 那条「主机判死 push2delay…查是否被瞬时超时误判」
            # 就是这么来的 —— 零发包不可能是超时）。
            # 这里显式跳过，并把日志改成指向真正的缺口：**没有可用港股源**。
            # ⚠⚠ 2026-11-10（审查发现，结构性不可达）：原来写的是 `if _host_of(EM) in
            # PERMANENTLY_DEAD ... else: _fetch(EM, ...)`，而 `EM` 本身就是
            # `push2delay.eastmoney.com`、**就在** PERMANENTLY_DEAD 里 —— 那个 else 永远
            # 走不到，港股的“最后手段”从未存在过（腾讯一挂就整段失明）。
            # 不能改用 `EM_TEST`（push2test）—— 它的港股 f2/f3 口径不同，
            # 实测腾讯控股偏差达 +50%（见上方长注释）。
            # 改用 `_ordered_em_hosts()` 的头一台（实测 2026-11-10 就是 push2），
            # 并**先核对口径**：同时拿它与腾讯的港股点位比对，偏离超 5%
            # 就宁可不要（不能把 +50% 的错数当成真数推给用户）。
            _hk_fb = ""
            try:
                _cand = [h for h in _ordered_em_hosts()
                         if _host_of(h) not in PERMANENTLY_DEAD
                         and _host_of(h) != _host_of(EM_TEST)]
                _hk_fb = _cand[0] if _cand else ""
            except Exception:
                _hk_fb = ""
            if not _hk_fb:
                log("港股腾讯源不可用，且无可用的 EM 备用主机 —— "
                    "本轮无港股行情", "FEED")
            else:
                o = _fetch(_hk_fb, hk, fields)
                # ⚠️ 用 o is None 而非 `if o:` 区分"取数失败"与"配额耗尽"。
                # 原写法把 RATE_LIMITED 置成 None 后再落到 else 分支，
                # 于是**配额耗尽照样 _mark_dead** —— 与 _try_hosts 里那段
                # "不标记主机死亡、不计失败"的注释直接矛盾（那处是对的，
                # 这处漏了）。实测（沙箱、count=daily_cap）：
                #   quotes(["1.000001"])          → dead_hosts 为空（A股路径已修）
                #   quotes(["124.HSTECH"])        → push2delay 被盖上 30 分钟死亡戳
                # 生产实证：09-24 19:49:25 dead_hosts.json 两个主机被标死，
                # 同秒 watch.log 全是"备用源配额/熔断限制，跳过"、零真实网络失败。
                # 后果：配额耗尽期间每轮把主机重新标死，主机恢复后还要再等
                # DEAD_TTL(30 分钟) 才会被 _ordered_em_hosts() 优先选用 ——
                # 而这恰好覆盖次日 09:25 的首轮。真实故障信号同时被假失败稀释。
                if o is RATE_LIMITED:
                    log("日配额耗尽，港股 EM 回退跳过（不记为主机故障）", "RATE")
                elif o is HOST_CIRCUIT:
                    # 熔断冷却中：不是故障、也不是并发用尽 —— 不判死。
                    log("港股 EM 主机熔断冷却中，本轮不回退", "FEED")
                elif o is SITE_DOWN:
                    # 站点级不可达：不判死主机（那是单台概念）。
                    log("东财站点判定不可达，港股 EM 回退本轮不试", "FEED")
                elif not o:
                    # 空 dict / None 都算"主机给了数据但没一项可用" —— 仍标记死亡。
                    # 只有上面的 RATE_LIMITED（本地限流、零网络请求）才豁免。
                    _mark_dead(_host_key(_hk_fb))
                    log("港股腾讯与EM均不可用", "FEED")
                else:
                    # ⚠⚠ 口径核对（必须）：这条回退路径历史上被一台只返回
                    # "有限正数但错误" 的主机坑过（push2test 偏差 +50%），
                    # 而 `_valid_quotes()` 拦不住这类错。所以不能“有数就用”：
                    # 用 `_hk_fb` 与金融/指数的另一份参考核对，偏离超 5% 就丢弃。
                    _hk_ok = True
                    try:
                        _ref = _hk_quotes_via_tencent(list(o.keys())[:3]) or {}
                        for _k, _v in list(o.items())[:3]:
                            _r = _ref.get(_k) or {}
                            _a, _b = _v.get("px"), _r.get("px")
                            if isnum(_a) and isnum(_b) and float(_b):
                                if abs(float(_a) / float(_b) - 1) > 0.05:
                                    _hk_ok = False
                                    log(f"港股 EM 回退口径异常：{_k} 得{_a} 而腾讯{_b}"
                                        f"（偏离 >5%）—— 本轮不采用", "FEED")
                                    break
                    except Exception:
                        pass
                    if _hk_ok:
                        # ⚠⚠ 2026-11-11（审查，P3）：**核对没做成要留痕**。
                        # 上面那段的意图是「用腾讯参考核对 EM 回退口径」，
                        # 但 `_ref` 拿不到时∈循环里 `_b` 是 None → `isnum(None)` 为 False
                        # → 不会 break → `_hk_ok` 仍然 True → **静默放行**。
                        # 也就是「闸门在 ≠ 闸门生效」的老毛病：代码看着核对过了，
                        # 实际一次比较都没做，日志里零痕迹。
                        # 为什么**不改成 fail-closed**：这条回退路径本就是「腾讯失败」
                        # 才走的 —— 参考源不可用是**常态而非罕见**，
                        # 硬要求必须核对等于把整条兜底废掉。
                        # 只补一行求证：把「本轮未核对」写进 FEED 日志，
                        # 排查时能分辨「核对通过」与「根本没核对」。
                        if not _ref:
                            log(f"港股 EM 回退本轮**未核对**（参考源腾讯不可用）"
                                f"，直接采用 {len(o)} 项 —— 偏差风险未验证", "FEED")
                        for x in o.values():
                            x["_src"] = "em"
                        out.update(o)

    if not allow_backup:
        return out

    # 统一键：_fetch 现在按原始 secid 建键，但备用源（feeds）用的是短码，
    # 这里把短码键补一份完整 secid 别名，保证调用方用哪种都能取到
    for i in list(ids):
        if i not in out and i.split(".")[-1] in out:
            out[i] = out[i.split(".")[-1]]

    # 备用源：补齐仍未取到的（港股必走这里，板块备用源无覆盖）
    miss = [i for i in ids if i not in out and i.split(".")[-1] not in out]
    # ⚠️ 2026-11-21（P1）：备用源补齐**同样是网络请求**，预算耗尽必须跳。
    # 漏了这里，前面几道闸等于白设 —— 没取到的标的会全部涌进备用源。
    if miss and data_expired():
        _daily_log_once("budget-skip-backup", "budget-skip",
                        f"取数预算已耗尽，跳过备用源补齐（{len(miss)} 项缺失）")
        miss = []
    # 免费指数兜底（2026-12-24）：主源与 EM 备用都没拿到的**指数**，先问
    # data.eastmoney.com —— 同源同字段（含 f62/f104/f105/f184），不消耗
    # firecrawl/keenable；腾讯/新浪没有主力净额与涨跌家数，走它们会丢市场宽度，
    # 所以顺序是 免费 → 腾讯/新浪。
    if miss:
        _idx_miss = [i for i in miss if _is_free_quote_secid(i)]
        if _idx_miss and not data_expired():
            _fq = _free_quote_rows(_idx_miss)
            _fq = _valid_quotes(_fq) if _fq else None
            if _fq:
                for _x in _fq.values():
                    _x["_src"] = "em_free"
                out.update(_fq)
                _source_bump("em_free_quote", len(_fq))
                _daily_log_once("em_free_quote", "hit",
                                f"指数/板块行情走免费接口 data.eastmoney.com"
                                f"（{len(_fq)}/{len(_idx_miss)} 项）—— "
                                f"不消耗 firecrawl/keenable")
                miss = [i for i in miss if i not in out]
    if miss:
        try:
            import feeds
            bk = feeds.backup_quotes([i.split(".")[-1] for i in miss])
            if bk:
                log(f"quotes 降级到备用源，补到 {len(bk)}/{len(miss)} 项", "FEED")
            out.update(bk)
            # 备用源返回短码键，补齐完整 secid 别名供调用方使用
            for i in miss:
                if i not in out and i.split(".")[-1] in bk:
                    out[i] = bk[i.split(".")[-1]]
        except Exception as e:
            log(f"备用源也失败: {e}", "FEED")
    # 新鲜度闸门：备用源的数据带 _ts（行情时间戳），盘中若明显滞后则丢弃。
    # 原先**没有任何时效判断** —— 腾讯/新浪在休市或限流时会返回上一交易日的
    # 收盘价，_valid_quotes 只校验"有限正数"，于是会被当成现价写进推送
    # （"上证 3700.00 +33.00%"这种用昨天价格配今天涨跌幅的消息），
    # 且日志里无任何痕迹。
    # 只在交易时段内检查（收盘后/盘前的旧数据是正常的，不该丢）。
    try:
        # ⚠️ 这里曾写 `_ts_is_stale`（无此函数）—— NameError 被下面的
        # `except Exception: pass` 吞掉，于是**新鲜度闸门整体失效**，
        # 陈旧的上一交易日收盘价照样进推送。真名是 `_is_ts_stale`。
        # 顺手把"逐项判断 + 逐项删除"合并成一次遍历，语义不变。
        _now = datetime.datetime.now()
        # ⚠️ 必须叠加**交易日**判据（2026-11-01 修，P1）：
        # `in_session` 只看时刻不看日历，周末/节假日 09:30–15:05 之间恒为
        # True。而非交易日各源返回的必然是**上一交易日收盘价**（滞后
        # 数小时～数天），20 分钟阈值把它们**全部**判为陈旧丢弃 ——
        # quotes() 返回空。`[实测]` 2026-11-01（周日）11:28：
        # selfcheck 的 [行情取数] 报 `❌ 取到 0 项，源=set()`，
        # 把周末的自检基线打红；而 10-24/10-25（同为周末）自检恰好跑在
        # 10:39/10:41 也不该有实时数据却报 ✅ —— 差异只来自源站当时是否
        # 返回了 em_test 行。周末盘中触发 analyze 时同样会让整轮行情为空。
        # 修法：**两市场当天都不开市**时整段闸门跳过（周末、全休市日）；
        # 任一市场开市时行为与原先完全一致（A 开港休 10-19 那类场景的
        # 既有行为不在本次改动范围）。
        if (in_session(_now)
                and (is_trading_day(_now.date(), warn=False)
                     or is_hk_trading_day(_now.date(), warn=False))):
            # ⚠️ 逐行声明市场（2026-10-28）：港股半日市下午的豁免**只对港股行**
            # 生效。`out` 的键可能是完整 secid（100.HSI）也可能是短码（HSI，
            # 备用源用短码），故两种形态都要认。
            _hk_short = {i.split(".")[-1] for i in hk}
            # ⚠️⚠️ 2026-11-06（P1-1 修）：原判据 `v.get("_ts") and ...` 对
            # **没有 `_ts` 的行整条跳过检查**。而三条产出路径结构上就不带
            # 时间戳：百度行（feeds.py 的 from_baidu）、新浪简版兜底
            # （`len(p)<30`）、腾讯 `p[30]` 为空。于是「上一交易日收盘价」
            # 被原样当现价写进快照与推送 —— 正是本闸门自称要防的事。
            # 现在 feeds 侧给这类行打了 `_ts_unknown`：**明确标记"时效未知"**。
            # 盘中对这类行按 **fail-closed** 处理（丢）：无法验证新鲜度时，
            # 宁可报「数据缺失」，也不能把陈旧价格当实时价推给读者。
            # 非交易时段（收盘/周末/休市）照旧放行 —— 那时"最近一次收盘价"
            # 本来就是正确语义。
            # ⚠️ 2026-11-06（P1-13）：判据改成**逐行**求值，任一行抛异常
            # 只丢那一行，而不是让整段闸门被外层 except 吞掉。
            def _row_stale(_k):
                _v = out.get(_k)
                if not isinstance(_v, dict):
                    return False
                if not _v.get("_ts"):
                    # ⚠️ 2026-11-07（复核 F5）：无时间戳的行**仍然放行**（方向不变），
                    # 但不再静默 —— 记一行日志。这是一个真实的深度缺口：
                    # `_ts_unknown` 会被丢，而「连标记都没有」反而放行。
                    # 之所以不直接改成丢，见 `_fetch` 里 `_ts_missing` 的注释：
                    # 它是主路径，且 f124 在集合竞价/停牌时本就可能缺失。
                    if _v.get("_ts_missing"):
                        log(f"行情 {_k} 无时间戳（主路径 f124 缺失/非数值）"
                            f"—— 新鲜度闸门无法判定，**放行**", "FEED")
                # 判据本体抽到模块级 `_row_stale_verdict`（纯函数，可直测）
                return _row_stale_verdict(
                    _v, _now,
                    hk=bool(_is_hk(_k) or _k in _hk_short))
            _stale = []
            for _k in list(out.keys()):
                try:
                    if _row_stale(_k):
                        _stale.append(_k)
                except Exception as _e1:
                    # 单行判不出来 → 丢这一行（无法证明新鲜 = 不新鲜）
                    log(f"行情 {_k} 新鲜度无法判定（{type(_e1).__name__}: "
                        f"{_e1}）—— 丢弃该行", "FEED")
                    _stale.append(_k)
            # 措辞要准：被丢的行可能来自主路径腾讯（_hk_quotes_via_tencent），
            # 原先写「备用源」会把排查方向带偏（2026-10-08 审查实测）。
            # 必须在 pop **之前**取 _src，否则全是默认值。
            _srcs = sorted({(out.get(_k) or {}).get("_src", "?")
                            for _k in _stale}) if _stale else []
            for _k in _stale:
                out.pop(_k, None)
            if _stale:
                log(f"丢弃 {len(_stale)} 项陈旧行情（时间戳滞后或无法判定，"
                    f"来源 {'/'.join(_srcs)}）", "FEED")
    except Exception as _e:
        # ⚠️⚠️ 2026-11-06（全量复核 P1-13）：原先是 `except Exception: pass`。
        # 这是**唯一的新鲜度防线**，一旦内部抛异常（历史上真的发生过：
        # 曾把 `_is_ts_stale` 写成不存在的 `_ts_is_stale`，NameError 被
        # 这行吞掉，闸门整体失效而日志零痕迹，陈旧收盘价照推）。
        # 静默失效 = 防线消失且无人知道。逐行判据已把异常收敛到单行；
        # 走到这里说明是外层逻辑本身坏了（例如 `_now`/`hk` 未定义）——
        # 那时整段结论不可信，返回空 dict（fail-closed）并**大声记日志**。
        log(f"新鲜度闸门整体异常（{type(_e).__name__}: {_e}）—— "
            f"本轮行情整体作废（fail-closed），不交出未验证的数据", "FEED")
        return {}
    return out

# 午休区间（分钟数）：A股 11:30~13:00 与港股 12:00~13:00。
# 取并集 [690, 780) = 11:30~13:00 —— 两个市场在午休期间都没有新成交，
# 行情时间戳必然停在午休前那一刻，用"距 now 多少分钟"判陈旧会把
# **正常数据误判为陈旧**。实测：12:30 时 A股时间戳 11:29，滞后 60 分钟
# -> 被判 stale；13:30 时滞后 120 分钟 -> 同样被判 stale，而 13:30
# 恰好是一个推送槽位（HOURLY 含 13:30），那一轮的行情会被整体丢弃。
_LUNCH = (11 * 60 + 30, 13 * 60)

def _ts_parse(ts):
    """解析备用源的行情时间戳。腾讯两种格式都返回，必须都认：

      A股 sh000001 -> "20260924161401"      （YYYYMMDDHHMMSS）
      港股 hkHSI   -> "2026/09/25 09:27:02" （带斜杠与空格）

    ⚠️ 原实现只按 "%Y%m%d%H%M%S" 解析。港股时间戳带斜杠，strptime 直接
    抛异常 -> except 返回 False（"不陈旧"）-> **港股的新鲜度闸门完全失效**：
    实测把时间戳换成 90 分钟前，_is_ts_stale 仍返回 False，那条陈旧价格
    会被当成现价写进推送 —— 而这正是该闸门存在的唯一理由。
    feeds.MAP 里 5 个港股键（HSI/HSTECH/00700/00981/09988）全部受影响。
    """
    if not ts: return None
    t = str(ts).strip()
    # ⚠⚠ 2026-11-11（Codex 审查，P2）：补两种常见变体。
    # `[实测]` 原只认三种格式，带 `T` 分隔符或带时区的 ISO-8601
    # （`2026-11-10T15:00:00+08:00`）**一律返回 None**，而 `_is_ts_stale` 对 None
    # 的处理是「宁可放行」→ **陈旧行被当新鲜使用**。
    # 当前三个内部源都自建无时区字符串，所以现网不可达；
    # 但 `_ts` 是**供给外部行的接口字段**，降级链任一环换成其他实现
    # （如一个直接转发接口 JSON 时间戳的代理）就会碰上。加两个格式成本为零。
    # 时区说明：仅**静默忽略**尾部时区后按本机墙钟计算 —— 本机即
    # Asia/Shanghai，与数据源同域；不做真正的时区换算（那需要额外依赖，且当前
    # 没有跨时区数据源。
    for fmt in ("%Y%m%d%H%M%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f"):
        try:
            return datetime.datetime.strptime(t[:19], fmt)
        except Exception:
            continue
    return None

def _is_ts_stale(ts, now, max_min=20, market=None, cross_day_only=False):
    """行情时间戳是否比 now 滞后超过 max_min 分钟。

    解析失败返回 False（宁可放行，不误杀）—— 但**必须记日志**：
    原先静默返回 False，格式不匹配时闸门整体失效却无任何痕迹。

    `market="hk"` 时额外套用港股日历（半日市下午不判陈旧，见下方注释）。
    ⚠️ 默认 `None` = 不套用任何市场日历 —— 调用方必须**显式**声明是港股，
    否则半日市豁免会连带放过 A 股的陈旧行。

    `cross_day_only=True`（2026-10-28 加）：只判「**跨日**」——时间戳的
    日期与 now 不同才算陈旧，不看 20 分钟阈值。给东财主路径（`_fetch`
    注入的 f124）专用：那条链路的数据本身是连续的，但**集合竞价期间**
    （09:15–09:25）f124 可能仍是**昨日收盘时刻**（撮合未出开盘价），
    用 20 分钟阈值会把盘前那一轮的 A 股行情整批误杀。
    它要防的真实故障是「EM 限流期回**上一交易日**点位」—— 跨日判据正好
    覆盖，且对盘中任何正常抖动零误伤。
    """
    t = _ts_parse(ts)
    if t is None:
        if ts:
            log(f"行情时间戳无法解析，新鲜度闸门跳过该项: {ts!r}", "FEED")
        return False
    if cross_day_only:
        # ⚠️ 开盘头 10 分钟不判（2026-10-28）：09:25 集合竞价刚撮合，
        # 东财的 f124 在**第一笔连续竞价成交前**可能仍指向昨日收盘 ——
        # 那正是 09:25 盘前简报那一轮，误杀会让整条简报的 A 股数据消失。
        # 用 09:35 作缓冲（连续竞价已跑 5 分钟，f124 必然已是今日）。
        # 代价：09:25–09:35 之间"回上一交易日点位"的故障抓不到 ——
        # 但那个窗口本来就在集合竞价刚结束、数据源刷新中，误判风险更高。
        if now.hour * 60 + now.minute < 9 * 60 + 35:
            return False
        return t.date() != now.date()
    # 午休期间时间戳停在午休前是正常的，不判陈旧。
    # ⚠️ 窗口按**市场**分开（2026-10-28）：原先一律用并集 [11:30,13:00)，
    # 而港股 11:30–12:00 **仍在交易** —— 那半小时里港股若返回冻结时间戳，
    # 会被当现价放行（方向与注释想防的相反）。A 股午休确实是 11:30–13:00。
    # ⚠⚠ 2026-11-11（审查）：**必须限定「时间戳就是当天」**。
    # 原写法只看「现在是不是午休」，不看 `t` 的日期 ——
    # 于是午休时段新鲜度闸门**整体失效**，包括它存在的唯一理由：
    # 源回退到**上一交易日收盘价**。
    # `[实测 2026-11-11]` 午休时 `_is_ts_stale("20261110150000")`（昨日收盘）返回 **False**：
    #   A股 11:20 -> True | 11:45 -> **False** | 12:30 -> **False** | 13:05 -> True
    #   港股 11:45 -> True | 12:30 -> **False**（昨日 16:00 收盘）| 13:05 -> True
    # 而 11:30 槽位的窗口是 11:30~11:50（TTL 20 分钟）—— **正落在盲区里**：
    # 那一带数据源回退到昨日收盘价，会被当成现价写进「午间小结」。
    # 与下方半日市分支同型：那里 2026-10-28 已因**完全相同的理由**补上了
    # `t.date() == now.date()`，午休这一支当时漏了。两处必须同口径。
    _lunch = ((12 * 60, 13 * 60) if market == "hk" else _LUNCH)
    if (_lunch[0] <= now.hour * 60 + now.minute < _lunch[1]
            and t.date() == now.date()):
        return False
    # ⚠️ 港股半日市（2026-10-28 加，P1）：12:00 收市，13:00 之后时间戳
    # 必然冻结 60~125 分钟 > 20 分钟阈值，闸门会把**正常**的当日数据
    # 整批丢弃（读者看到"数据缺失"而非"港股下午不开市"）。
    # `[实测]` 2026-12-24 13:30 对 12:00 的时间戳判 stale=True 且
    # in_session/is_hk_trading_day 全为 True —— 三个判据全成立，必误杀。
    # 豁免**只对港股行**生效（`market="hk"`）：A 股当天照常交易到 15:00。
    # ⚠️⚠️ 还必须限定「时间戳就是**当天**」（2026-10-28 补）：原判据只看
    # 「今天是半日市 + 现在 ≥12:00」，完全不看 `t` 的日期 —— 于是半日市
    # 整个下午（12:00–15:05）的港股新鲜度闸门**整体失效**，包括它存在的
    # 唯一理由：源回退到**上一交易日收盘价**。`[实测]` 沙箱：
    #   ts=2026/12/18 16:00（上一交易日收盘）
    #     · 普通周一 12-21 13:30 → stale=True（正确丢弃）
    #     · 半日市   12-24 13:30 → stale=False（❌ 昨日收盘当现价放行）
    # 半日市下午「12:00 收的价」确实该一直有效到收盘，所以判据是
    # 「当天 + 已过 12:00」，而不是「今天是不是半日市」。
    if (market == "hk" and now.date().isoformat() in HK_HALF_DAYS
            and now.hour * 60 + now.minute >= 12 * 60
            and t.date() == now.date()):
        return False
    return (now - t).total_seconds() > max_min * 60

def trend(sid):
    """当日分时。收盘后或所有行情主机都不可用时返回 None（备用源无分时数据）。

    ⚠️ 候选是 `_HTTPS_HOSTS` 而不是 `EM_HOSTS`（2026-10-22）：trends2 的
    返回里 `high/low/open/last` 是**绝对值**，调用方（analyze.detect 与
    collect）拿它们算 `(last/high-1)*100` 之类的**跨源**比率 ——
    板块在 HTTP 主机上是另一个指数基点（实测 90.BK1030 差 1.36%），
    与 quotes() 里 push2test 的 f2 混算会得出错误百分比。
    个股/指数三源逐位一致，但 trend() 不区分标的类型，只能整条走 HTTPS。
    """
    d = None
    for host in _https_hosts():
        d = cj(f"{host}/stock/trends2/get?secid={sid}"
               f"&fields1=f1,f2,f3,f7&fields2=f51,f53,f56,f58&iscr=0&ndays=1&ut={UT}")
        if _has_data(d, "trends"):
            break
    _inner = _has_data(d, "trends")
    if not _inner:
        return None
    try:
        # 用 _inner 而不是再写 d["data"]：后者在类型检查器眼里仍是
        # "可能为 None 的下标"（reportOptionalSubscript），而 _has_data
        # 已经证明过它是 dict 了 —— 重取一次等于把刚建立的保证丢掉。
        # ⚠️ 元素**必须先判字符串**（2026-10-11 审查）：`x.split(",")` 对
        # 非字符串元素抛 **AttributeError**，而下面只捕 (ValueError,
        # IndexError) —— 异常直接冒到调用方。可达性：trends2 的 `trends`
        # 是 list，但**元素类型不受 _has_data 约束**（它只证明 data 是 dict、
        # key 存在）。实测 `{"data":{"trends":[123,456]}}` -> AttributeError
        # 穿透；而 trend() 的两个调用点（collect._main:462、analyze.run:2735）
        # **都不在 try 内**（AST 核实），异常一路冒到 main() 的兜底 except ——
        # 整轮快照/简报全丢，日志里只有一行 traceback。
        # 这与本函数注释里"不守卫会一路抛到调用方顶层"是同一个失败模式，
        # 只是漏了 AttributeError 这一类。
        t = [x.split(",") for x in _inner["trends"] if isinstance(x, str)]
        px = [float(x[1]) for x in t]
        vol = [int(x[2]) for x in t]
    except (ValueError, IndexError):
        # trends2 偶发返回列数不足/非数值的行；不守卫会一路抛到调用方顶层，
        # 让整轮报告或整轮快照静默丢失
        return None
    hi = max(px) if px else 0
    if not px or hi <=0 or px[-1] <=0 or px[0] <=0:
        # 停牌/集合竞价前，trends2 会返回全 0 的价格序列。
        # 此时 high==0，而调用方**三处**都在算 (last/high-1)*100：
        #   collect.py:58、analyze.py:230、analyze.py:343 —— 全部 ZeroDivisionError。
        # 与其在三处各加守卫，不如在这里判定"这份分时不可用"直接返回 None
        # （调用方已有 if sg: 判空），语义也更准确：价格为 0 的分时没有分析价值。
        return None
    am = sum(v for v, x in zip(vol, t) if x[0][-5:] <= "11:30")
    return {"last": px[-1], "high": hi, "low": min(px), "open": px[0],
            "vol": sum(vol), "am": am, "pm": sum(vol) - am}

# ==================== 取数阶段的**全局**时间上限（2026-11-20，P1）==========
# 为什么需要：取数阶段原先只有**各数据源自己的**预算，没有总数。
# `[实测]` 三个子预算可以叠加到 180s：
#     hot.fetch_sectors 的 clist  60s
#     hot.MEMBERS_BUDGET          40s
#     hot.VR_BUDGET                80s
# 而 `AI_ROUND_BUDGET`(240s) 是**减去取数耗时**再给 AI 的（见
# analyze.ai_analyze 的 `_used` 计算）—— 取数吃到 172s 时 AI 只剩 68s，
# 而成功轮 AI 耗时的 P90 是 140s、最长 210s ⇒ 结构性必死。
# `[实测]` 2026-11-18 14:54：取数 172s → AI 上限 68s → 退模板，
# 日志里「量比预算 80s 用尽」与「members 预算用尽」同时出现。
#
# 实测分布（近 20 天 986 轮 `data_ms`）：P50=0.1s P90=13.6s P99=75s
# 最大 171.8s；>60s 只占 1.6%，>90s 占 0.6%。故取 120s 作硬上界 ——
# 截掉长尾，正常轮次（P99=75s）完全不受影响。
#
# ⚠️ 语义是**软上限**：到期不是杀进程，而是"各数据源不再开新活"，
# 已拿到的部分照常使用（与 clist 的 budget_s 同款取舍 —— 半份数据比
# 没有更糟，但"再花 80s 去补最后 5% 板块"更糟）。
# ⚠️ 只约束 `clist()` 与 hot 的三个循环，**不约束 `cj()` 单次超时**：
# 把 20s 的 timeout 压到 3s 会让本来能成功的请求失败，是另一类错误。
DATA_BUDGET = 120

# 单元素可变容器（同 `_lock_fd` 的写法）：模块级 None 无法被别的模块回写。
_DATA_DEADLINE = [None]


# 本轮哪些数据源被全局上限**真的**钳过（用于每轮只记一次日志）。
_DATA_CAPPED: set = set()


def set_data_deadline(ts=None):
    """设置本轮取数的硬截止时刻（墙钟秒）。`None` = 不限制（默认）。"""
    _DATA_DEADLINE[0] = ts
    _DATA_CAPPED.clear()


def data_left():
    """距取数截止还剩多少秒；未设截止返回 None（调用方据此跳过钳制）。

    ⚠️ 返回值**可能是负数**（已超时）—— 刻意不钳到 0：调用方用
    `max(0.5, ...)` 之类的下限保证单次请求仍有最小预算，钳成 0 会让
    `budget_s=0` 变成"一页都不翻"，反而拿不到已到手的第一页。
    """
    _d = _DATA_DEADLINE[0]
    if not isinstance(_d, (int, float)):
        return None
    return _d - time.time()


def data_expired():
    """本轮取数预算是否**已耗尽**（未设截止时恒为 False）。

    ⚠️ 与 `data_cap` 的分工：`data_cap` 管"这一路取数还剩多少秒可用"，
    本函数管"**还能不能开始新的取数**"。两者都基于 `data_left()`。

    ⚠️⚠️ 为什么必须在**调用方**判而不是只在 `cj()` 里判：
    `cj()` 拿不到"这次失败是预算掐的还是主机挂了"这个区分，若它直接返回
    None，`_try_hosts` 会把主机 `_mark_dead` —— 零发包却盖上 30 分钟死亡戳，
    正是本文件反复记录的那类假故障（2026-10-22 / 09-24 两次实测）。
    所以在**发起之前**由调用方判定并跳过，`cj()` 里只做"不追加重试"。

    `[实测]` 2026-11-20 11:42：取数用满 300s 的构成里，143s 花在
    quotes/trend，而这两路**当时完全不受全局上限约束**（`data_cap` 只管
    clist/members/量比）。结果是 AI 拿到 0s 预算、整轮推模板。
    """
    _l = data_left()
    return _l is not None and _l <= 0


def data_cap(own_s, what=""):
    """把某个数据源自己的预算 `own_s` 钳到"全局剩余"以内（取较小者）。

    任一为 None 时取另一个；都为 None 返回 None（= 不限制）。

    ⚠️ 钳到了就**记一条日志**（每个 `what` 每轮只记一次）。
    理由是本仓库反复的那类缺陷：**降级必须留痕**。全局上限一旦生效，
    该数据源本轮就拿不全（量比全按 1.0 → 排序失真；成分股缺失 →
    热点榜变子集），而这在推送里看不出来。不记日志的话，事后只能靠
    "这一轮热点榜怪怪的"去猜。`what` 为空时按"未命名"去重。
    """
    _left = data_left()
    if _left is None:
        return own_s
    # ⚠⚠ 2026-12-01（P1，实测）：**全局已超时也不能给出负预算**。
    #
    # `data_left()` 的注释写着「刻意不钳到 0：钳成 0 会让 `budget_s=0`
    # 变成"一页都不翻"」—— 但那里只是"不钳到 0"，返回的仍是**负数**，
    # 而 `min(own_s, _left)` 会把负数原样传下去。`clist` 判的是
    # `time.monotonic() - _t0 > budget_s`，`0 > -15` 恒真 ——
    # **第一页都不翻，直接返回空列表**。于是"全局预算已耗尽"变成了
    # "这个数据源取不到任何东西"，而两者的处置完全不同。
    #
    # `[实测]` 2026-12-01 10:05 生产日志：
    #     「取数全局上限生效：members 自身预算 40s 被压到 -15s
    #       （全局 120s，本轮已用 135s）—— 该源本轮取不全」
    # 那一轮 `members()` 对所有板块返回空 set（当时还是 `set()`，
    # 见 hot.members 的修复），候选池缩到 1 个。
    #
    # 修法：负数按**最小可用预算**处理。保留一点预算而不是 0，
    # 让"已经超时"退化成"只取第一页"，而不是"什么都取不到"——
    # 第一页往往就是最有价值的那批（clist 按 `fid` 降序，缺的是末尾）。
    # 代价可控：单页约 0.3~1.4s（实测），远小于一次失败重试。
    _MIN_GRANT = 2.0
    if _left < 0:
        _left = _MIN_GRANT
    if own_s is None:
        _cap = _left
    else:
        _cap = min(own_s, _left)
    # ⚠️ 2026-11-24：**亚秒差不该报「全局上限生效」**。
    # `sector_rows` 先取 `data_left()` 当 own_s，`clist` 再调 `data_cap()`
    # 又取一次 `data_left()` —— 中间隔了几十毫秒，于是 `_cap` 永远比
    # `own_s` 小一点点，日志变成：
    #     「自身预算 120s 被压到 120s（本轮已用 0s）」
    # 一条**自相矛盾**的告警，且每轮都会出现 —— 典型的告警疲劳。
    # 给 1s 容差：只有真的被压掉 ≥1s 才算"压"。
    if own_s is not None and _cap < own_s - 1.0:
        _k = what or "未命名"
        if _k not in _DATA_CAPPED:
            _DATA_CAPPED.add(_k)
            log(f"取数全局上限生效：{_k} 自身预算 {own_s:.0f}s 被压到 "
                f"{_cap:.0f}s（全局 {DATA_BUDGET}s，本轮已用 "
                f"{DATA_BUDGET - _left:.0f}s）—— 该源本轮取不全，"
                f"结果按已有部分使用", "FEED")
    return _cap


# 单页瞬时失败的重试次数（见 clist() 内「一页失败不等于翻到头了」）。
# 取 2：firecrawl 偶发空包通常第二次就好；再大就会把一个慢故障
# 拖成整轮超时，而 budget_s 只挡"慢"挡不住"次数"。
_PAGE_RETRY = 2

# 重试之间的退避（秒），按下标依次取，用尽后沿用最后一个 —— 2026-12-11
# （用户实报：连续多日板块名次不完整）。原实现两次重试**零等待**背靠背，
# 撞上瞬时限流/5xx 窗口时等于把同一页白打三遍，日志里只剩「重试 2 次仍
# 失败」。2s/6s 给瞬时故障留退去的时间；预算放不下就放弃并如实记账
# （预算不够 ≠ 源坏了，两者处置不同，不能混报）。
_RETRY_BACKOFF = (2.0, 6.0)
# 测试接缝：tests/ 用 `M._retry_sleep = 桩` 记录退避序列，避免真睡。
_retry_sleep = time.sleep

def _page_short(_inner, _total, _pace, _n_out, _dup_n=0):
    """这一页是否"比应有的短" —— 服务端漏行的信号。

    判据：还没取够 `total`，但本页行数比**已观察到的最大页**还少。
    两个前提缺一不可：
      · `_total` 未知 -> 无从判断，一律不短（否则会无限重试）；
      · `_pace` 还没建立（第一页）-> 无基准，不短。

    为什么不拿 `pz` 当基准：服务端会把 `pz` 截到自己的上限
    （实测明文主机对 pz=500 只返 100 行），用 pz 判会把每一页都误判。

    `[实测]` 2026-11-23：第 5 页返回 50 条（其余各页 100 条），
    `total=554` 而累计才 450 —— 原实现只在**空包**时重试，
    这种"短页"被当成正常末页，最终 504/554 静默少 50 个板块。
    """
    try:
        if _total is None or not _pace:
            return False
        _rows = _inner["diff"]
        _rows = _rows if isinstance(_rows, list) else list(_rows.values())
        # ⚠️⚠️ 2026-12-14：**去重丢掉的条数要先加回来再判"短"**。
        #
        # 跨页重复（并列排序）会让累计比 total 少 N 条，于是**末页反被误判
        # 成短页**：实测 495/496 那轮，末页正常返回 96 行（本就只有 96 行），
        # 但 `399 + 96 = 495 < 496` 且 `96 < _pace(100)` → 判短 → 白重试 2 次。
        # 重复行是**服务端重复发**的，不是末页少了行 —— 把那 N 条加回来，
        # 末页就不再"短"，该补的是重复那一页（见 clist 的 _dup_at）。
        return ((_n_out + len(_rows) + _dup_n < _total)
                and (len(_rows) < _pace))
    except Exception:
        return False

# 补取熔断（2026-12-16）。为什么要有：见 `_repair_bench()` 的说明。
_CLIST_REPAIR_FILE = p_cache("clist_repair.json")
_REPAIR_BENCH_S = 3600      # 判"无效"之后歇多久再给一次机会
_REPAIR_MIN_ROUNDS = 3      # 连续几轮 0 收获才判无效


def _repair_bench(fs):
    """该板块列表的补取是否已进"冷静期"。返回剩余秒数（0 = 可以补）。

    ## 为什么（2026-12-16 实测）

    每轮每个板块列表在出现跨页重复时，最多要发 **3 个补取请求**
    （换页宽 2 页 + 原页重取 1 次），而实测回收率极低：

      · 2026-12-15：20 次补取里 18 次"新增 0 行"，2 次"+1 行"
      · 2026-12-16 09:32/09:42：换页宽上线后连跑 4 轮，**一次都没补到**

    而 `sector_rows` 的缺口补扫已经把涨跌两端按**全市场排序**钉死
    （`锁定端=['f3_hi','f3_lo','f62_out','f6_hi'] 4/4 方向`），也就是说
    名单缺这 1 行**早就不影响榜单正确性**了 —— 我们在为一个不影响结论的
    数字，每轮稳定烧掉 3 个请求。

    做法：连续 `_REPAIR_MIN_ROUNDS` 轮"补了但一行没补到"，就判该列表的
    补取无效、歇 `_REPAIR_BENCH_S`；期间只报缺口不补。任何一次补到就
    清零重来（万一真是偶发，机制会自己恢复）。
    """
    _d = _load_json(_CLIST_REPAIR_FILE, {}) or {}
    _e = _d.get(fs) or {}
    try:
        _until = float(_e.get("bench_until") or 0)
    except (TypeError, ValueError):
        _until = 0.0
    _left = _until - time.time()
    return _left if _left > 0 else 0.0


def _repair_note(fs, got_n, quiet=False):
    """记一次补取结果，维护"连续 0 收获"的计数与冷静期。"""
    try:
        _d = _load_json(_CLIST_REPAIR_FILE, {}) or {}
        _e = dict(_d.get(fs) or {})
        _e["rounds"] = int(_e.get("rounds") or 0) + 1
        if got_n > 0:
            _e["rounds"] = 0
            _e["bench_until"] = 0
        elif _e["rounds"] >= _REPAIR_MIN_ROUNDS:
            _e["bench_until"] = time.time() + _REPAIR_BENCH_S
            _e["rounds"] = 0
            if not quiet:
                log(f"clist({fs}) 补取连续 {_REPAIR_MIN_ROUNDS} 轮没补到任何行 —— "
                    f"进冷静期 {_REPAIR_BENCH_S}s（缺口照旧披露，不烧请求）",
                    "FEED")
        _d[fs] = _e
        _atomic_write_json(_CLIST_REPAIR_FILE, _d)
    except Exception:
        pass                                   # 记账失败不能影响取数


def _dup_note(bits, w_sent, p_sent):
    """补取那一行日志的"做了什么"后缀（纯函数，便于测四种分支）。

    ⚠️ 2026-12-16（两轮评审 P2）：这条措辞**必须按"实际发过没有"**来写。
    第一版拿预算余量去反推，结果新措辞只能命中一个微秒级边界，真正常见的
    "宽页发了、原页被预算跳过"仍会编造"两种都试过"。
    """
    if bits:
        return "，" + "、".join(bits)
    if w_sent and p_sent:
        return "，两种补取都没补到"
    if w_sent or p_sent:
        return (f"，只试了{'换页宽' if w_sent else '原页重取'}"
                f"（另一种被预算跳过）")
    return "，预算不够，两种补取一次都没发"


def _sync_total(fs, cur, inner):
    """用本页响应里的 `total` 校正已知总数（返回新的 total）。

    ⚠️ 2026-12-17（评审 P2）：`_total` 原先**只在第一页取一次**。
    而盘中名单会变（`[实测]` 495↔496）：第一页说 496、后面各页说 495 时，
    末页 95 行会被 `_page_short` 判成短页 → 每轮重试两次仍"失败" →
    出口报「名单不完整：已取 495/496」，还会触发 `sector_fill_gaps` 为一个
    不存在的缺口再补扫。现在每页都跟服务端对一次账，变了就采纳并留痕。
    """
    try:
        _t = inner.get("total") if isinstance(inner, dict) else None
    except Exception:
        _t = None
    if not (isinstance(_t, int) and not isinstance(_t, bool) and _t > 0):
        return cur
    if cur is None:
        return _t
    if _t != cur:
        # ⚠️ 2026-12-17（复评 P3）：不能**无条件**采纳任意一页的 total。
        # 某一页若是截断/不一致响应（行数少、total 也跟着小），无条件采纳
        # 会把残缺名单判成"完整"——既不重试、也不报缺口。
        # 盘中名单增减是个位数（实测 495↔496），所以只接受**小幅**变化；
        # 大跳变按坏响应处理：保留旧 total，让短页重试与缺口披露照旧跑。
        if abs(_t - cur) > max(5, int(cur * 0.02)):
            try:
                log(f"clist({fs}) 服务端 total 跳变：{cur} -> {_t}"
                    f"（幅度过大，按坏响应处理，仍以 {cur} 为准）", "FEED")
            except Exception:
                pass
            return cur
        try:
            log(f"clist({fs}) 服务端 total 变了：{cur} -> {_t}"
                f"（盘中名单增减，按新的算）", "FEED")
        except Exception:
            pass
    return _t


# ---------- 免费板块列表：data.eastmoney.com（2026-12-17） ----------
#
# ⚠️⚠️ 这是**首选**源，`push2.eastmoney.com` 降为备用。理由：
#   · `push2` 按出口 IP 封禁（出口机随宿主机重装消失后，直连 TLS 被断
#     rc=56、改 HTTP 回 502），整段板块数据只能走 firecrawl/keenable 云端，
#     今天实测 **459 次/天**付费调用；
#   · `data.eastmoney.com` 这个域名**没有被封**，同一个东财数据，一次
#     请求拿**全量**（行业 495 / 概念 576），实测 0.23~0.77s，零成本。
#
# 为什么不是"另一个来源"而是"同一个数据源的另一条路"：字段名、板块代码
# （BKxxxx）、`total` 与我们一直在用的一模一样 —— 下面只有一处口径差异
# 需要转换（倍率），已用**已推送的实盘数据**逐字段校准过：
#
#     板块「其他通信设备」  接口值 -> 推送值
#       f3  = 265      -> +2.74%      除以 100
#       f24 = -1546    -> -19.0%      除以 100
#       f10 = 131      -> 1.4         除以 100
#       f184= 1365     -> 14.8%       除以 100
#       f6  = 1910131214  -> 16 亿    原始值（元）
#       f62 = 260744793   -> 主力占比 14.8% 的分母 原始值（元）
#
# `f3/f24/f8/f10/f69/f184` 是"定点 ×100"，`f6/f62/f66` 是原始元。
# 未校准的字段（f2 板块指数点位）**不进映射** —— 板块行下游不用 f2，
# 缺它比给错值安全（`_sector_gap` 等只认 f3/f62/f184/f24/f10/f8）。
_EM_FREE = "https://data.eastmoney.com/dataapi/bkzj/getbkzj"
# 一次请求要全的字段。缺字段不会报错，只是那一列缺失 —— 所以列表必须与
# `SECTOR_FIELDS` 对齐；对不上时 `_em_free_rows` 会**报出来**（见下）。
_FREE_KEYS = ("f2,f3,f6,f8,f10,f24,f62,f66,f69,f104,f105,f128,f134,f184")
# 定点 ×100 的字段（其余原样）
_FREE_X100 = ("f3", "f8", "f10", "f24", "f69", "f184")
# 请求了但**下游 0 引用**的字段：缺了不报警（免得把噪音当信号）。
# 改成有人用了就把它从这里删掉 —— 那时缺了才该响。
_FREE_UNUSED = ("f20", "f21", "f66")


# ── 免费接口的失败冷却（2026-12-27）────────────────────────────────
# 为什么必须有：`data.eastmoney.com` 现在是**三条链的首选**（板块列表主扫、
# 成分股、指数兜底），而它挂在 `_free_http_json` 这条**独立直连**通道上 ——
# 那条通道刻意不走 `cj()`，所以 push2 那套 `dead_hosts`/熔断/冷却**一概管不到它**。
# `[实测]` 2026-12-27 容器内拿不可路由地址模拟挂死：
#   · 一次成分股请求白等 **20.0s**（`curl -m 20` 打满）；
#   · 一次指数兜底白等 **15.0s**；
#   · 而 `hot.MEMBERS_BUDGET = 40s` —— **挂两次就把一整轮成分股预算吃光**，
#     其余板块全部 `members()` 返回 None、被踢出候选池，正是 2026-12-01
#     「候选池只剩 1 条、推送照写今日涨幅 TOP3」那个病形的另一个入口。
# 12-25 一天有 883 个板块走这条免费路，没有冷却就是每轮重复交这个学费。
#
# ⚠️ 只对**传输层**失败计数（curl 非 0 / 空响应 / 不是 JSON）。
# "返回了合法 JSON 但没有数据"（如 `rc=102`、`diff` 空）**不算失败** ——
# 那是这条查询本身没数据，不是站点坏了；拿它冷却会让一次空查询
# 关掉全天 883 个板块的免费通道（同 2026-11-23「限流不是故障，不该按故障
# 冷却」那条教训，只是这里换成"无数据不是故障"）。
FREE_COOL_BASE = 300          # 秒；第 n 次连续失败冷却 min(BASE*n, MAX)
FREE_COOL_MAX = 900           # 秒；封顶，避免站点恢复后还要等很久
_FREE_COOL_FILE = p_cache("em_free_cool.json")


def _free_cool_state():
    """读冷却状态 `(until, n)`。文件坏/缺/值脏一律 (0.0, 0) = 不冷却。"""
    try:
        _d = _load_json(_FREE_COOL_FILE, {}) or {}
        if not isinstance(_d, dict):
            return 0.0, 0
        _u = float(_d.get("until") or 0.0)
        _n = int(_d.get("n") or 0)
        return _u, _n
    except Exception:
        return 0.0, 0


def _free_cooling(now=None):
    """免费接口现在是否在冷却中。"""
    _u, _ = _free_cool_state()
    return _u > (now if now is not None else time.time())


def _free_cool_trip(reason=""):
    """记一次传输层失败并武装冷却（连续失败递增，封顶 `FREE_COOL_MAX`）。"""
    _now = time.time()
    _out = {"n": 1, "secs": FREE_COOL_BASE}

    def _mut(d):
        if not isinstance(d, dict):
            d = {}
        try:
            _n = int(d.get("n") or 0) + 1
        except (TypeError, ValueError):
            _n = 1
        _n = max(1, _n)
        _secs = min(FREE_COOL_BASE * _n, FREE_COOL_MAX)
        d["n"] = _n
        d["until"] = _now + _secs
        d["t"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        d["why"] = str(reason)[:100]
        _out["n"], _out["secs"] = _n, _secs
        return d

    try:
        _locked_update(_FREE_COOL_FILE, _mut)
    except Exception:
        pass                    # 写坏只退化成"不冷却"，绝不能拖垮取数
    _source_bump("em_free_cool", 1)
    _daily_log_once("data.eastmoney.com", "emfree-cool",
                    f"免费接口 data.eastmoney.com 传输层失败（第 {_out['n']} 次，"
                    f"{reason or '未知'}）—— 冷却 {_out['secs']}s，"
                    "期间直接走 push2/云端，不再每轮白等超时")
    return _out["secs"]


def _free_cool_clear():
    """成功一次就清零计数（否则站点恢复后仍被旧连击压着）。"""
    try:
        _, _n = _free_cool_state()
        if not _n:
            return False            # 已经是干净状态，不写盘（每天 883 次调用）
        # ⚠️ 必须**就地改** `d`：`_locked_update` 落盘的是它传进来的那个
        # dict，`mutate` 的返回值只用来表达 `False=不写`（见其源码
        # `if mutate(d) is False: return False`，之后写的是 `d` 本身）。
        # 写成 `lambda d: {...}` 会原样把旧内容写回去 —— 清零**静默失效**，
        # 站点恢复后仍被旧的连击压着最长 900s（实测：测试里 n 停在 4）。
        def _clr(d):
            d["n"] = 0
            d["until"] = 0.0
            d["t"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _locked_update(_FREE_COOL_FILE, _clr)
        return True
    except Exception:
        return False


def _free_http_json(url, timeout=15):
    """免费接口用的**直连 curl**（不走 `cj`：那条链失败会掉进 firecrawl/
    keenable 付费兜底，等于免费源没免费）。失败返回 None，不抛。

    也不走 `_edge_args()` 的固定边缘 IP —— 那套是为 push2 的"边缘"准备的；
    data.eastmoney.com 的解析结果直接用。
    """
    if _free_cooling():
        return None                 # 冷却中：一个字节都不发（省下的正是那 20s）
    try:
        _r = subprocess.run(
            ["curl", "-s", "-m", str(timeout), "-A", UA,
             "-H", "Referer: https://data.eastmoney.com/", url],
            capture_output=True, text=True, timeout=timeout + 5)
        if _r.returncode != 0 or not _r.stdout.strip():
            _free_cool_trip(f"curl rc={_r.returncode}/空响应")
            return None
        _j = json.loads(_r.stdout)
    except Exception as _e_fc:
        # JSON 解析失败 = 拿回来的不是 JSON（HTML 错误页/网关页）——
        # 同样按传输层失败处理，它每次也要白等满超时。
        _free_cool_trip(f"{type(_e_fc).__name__}")
        return None
    _free_cool_clear()
    return _j


# ---------- 免费指数行情（2026-12-24） ----------
# `bkzj/getbkzj` 除了板块，还能按 `i:<secid>` 取**指数**快照 —— 字段与 push2 的
# `ulist.np` 逐位一致，且**不消耗 firecrawl/keenable**。[实测] 2026-12-24 16:26
# 生产容器内与 push2 同分钟对比（1.000001 / 1.000688 / 1.000300 / 0.399006 /
# 100.HSI / 124.HSTECH 六条）：
#   f2 358372→3583.72（push2 3583.72）、f3 14→0.14、f24 -896→-8.96、
#   f184 14→0.14、f62 763351808、f104/f105 1214/1024 —— 全部相同。
# 定点 ×100 的字段与板块列表那份**不同**（f2/f4 也在这边），故单列一套。
_FREE_QUOTE_KEYS = "f12,f14,f2,f3,f4,f6,f24,f62,f104,f105,f184,f124"
_FREE_QUOTE_X100 = ("f2", "f3", "f4", "f24", "f184")
# 港股（f13=100/124）这四项免费源给 **0**，push2 给 **None** —— 归回 None，
# 否则播报会把"无数据"写成"主力净额 0 / 涨0跌0家"。
_FREE_QUOTE_HK_NULL = ("f62", "f104", "f105", "f184")


def _is_index_secid(i):
    """指数 secid：`1.000xxx`（上证系）、`0.399xxx`（深证系）、`100.HSI`、`124.HSTECH`。

    只用来决定"能不能走免费指数兜底"，不做别的判断 —— 认错只会多/少一条兜底，
    真正的数据校验在 `_valid_quotes` 与新鲜度闸门。
    """
    p, _, c = str(i).partition(".")
    if p == "1":
        return c.startswith("000")
    if p == "0":
        return c.startswith("399")
    return p in ("100", "124")


# ⚠️ 2026-12-28：免费 `i:` 形态**也能服务板块**（90.BKxxxx），不只是指数。
# `[实测]` 同一分钟内与 push2 逐字段对比（90.BK1036 / 90.BK1037）：
#   f2 1932.0=1932.0、f3 -1.41=-1.41、f6 23384962665=23384962665、
#   f24 -29.31=-29.31、f62 -1234508608=-1234508608、
#   f104 23=23、f105 168=168、f184 -5.28=-5.28 —— **八项全同**。
#   混批也行：`code=i:1.000001,i:90.BK1036,i:90.BK1037` → rc=0 回 3 行。
#   而个股仍然没有免费形态（`90.BK1036` 不带 `i:` → rc=102；
#   `i:1.600519` rc=102，见 `test_free_index_quotes` 第 3 节）。
# 这条把 watch 板块（每轮 21 个标的里的 12 个）也搬到免费通道上。
def _is_free_quote_secid(s):
    """免费 `i:` 形态能服务的标的：指数 + 板块（90.*）。"""
    _s = str(s)
    return _is_index_secid(_s) or _s.startswith("90.")


def _free_quote_rows(ids):
    """免费接口取**指数/板块**行情，返回 `{secid: row}`（未打 `_src`、已打 `_ts`）。

    失败返回 `{}`，**不抛异常** —— 这只是"更省的一跳"，坏了要能静默退回
    腾讯/新浪。四条实测口径（2026-12-24）：
      · **每个 id 都要带 `i:` 前缀**（`code=i:a,i:b`）：少一个前缀整批
        `rc=102` 空回 —— 最初就是踩了这个坑（写成了 `i:a,b`）。
      · 一次批量拿全 6 个指数，0.15–0.28s（不是每条一个请求）。
      · 个股没有免费形态：`i:1.600519` rc=102、`s:600519` 回 11313 行期权（垃圾）。
      · `f124` 带得回来 → `_inject_ts` 能打上 `_ts`，盘中新鲜度闸门照常生效。
    """
    out = {}
    _sids = [str(x) for x in ids if _is_free_quote_secid(x)]
    if not _sids:
        return out
    _code = ",".join("i:" + _s for _s in _sids)
    _d = _free_http_json(f"{_EM_FREE}?key={_FREE_QUOTE_KEYS}&code={_code}", timeout=15)
    if not isinstance(_d, dict):
        return out
    _data = _d.get("data")
    if not isinstance(_data, dict):
        return out
    _rows = _data.get("diff")
    if not isinstance(_rows, list) or not _rows:
        return out
    _by_short = {}
    for _x in _rows:
        if isinstance(_x, dict) and _x.get("f12"):
            _by_short[str(_x["f12"])] = _x
    for _sid in _sids:
        _x = _by_short.get(_sid.split(".")[-1])
        if not isinstance(_x, dict):
            continue
        _r = {}
        for _k, _v in _x.items():
            if _k in _FREE_QUOTE_X100:
                _r[_k] = (_v / 100.0) if isinstance(_v, (int, float)) else _v
            else:
                _r[_k] = _v
        if _is_hk(_sid):
            for _k in _FREE_QUOTE_HK_NULL:
                if _r.get(_k) == 0:
                    _r[_k] = None
        out[_sid] = _r
    if out:
        try:
            _inject_ts(out)
        except Exception:
            pass
    return out


def _em_free_rows(fs, keys=None, budget_s=None):
    """免费板块接口 -> `(rows, total)`，形状与 `clist` 一致。失败返回 `([], None)`。

    **不抛异常**：这条路只是"更省的取法"，它坏了必须能静默退回 push2/云端，
    否则等于用一个免费源换掉一条能跑的链路。
    """
    _url = f"{_EM_FREE}?key={keys or _FREE_KEYS}&code={fs}"
    _left = data_cap(budget_s, what=f"em_free({fs})")
    _to = 20 if _left is None else max(1, min(20, int(_left)))
    _d = _free_http_json(_url, timeout=_to)
    if not isinstance(_d, dict):
        return [], None
    _data = _d.get("data")
    if not isinstance(_data, dict):
        return [], None
    _diff = _data.get("diff")
    if not isinstance(_diff, list) or not _diff:
        return [], None
    _tot = _data.get("total")
    _tot = _tot if isinstance(_tot, int) and _tot > 0 else None
    out = []
    for _x in _diff:
        if not isinstance(_x, dict):
            continue
        _r = {}
        for _k, _v in _x.items():
            if _k in _FREE_X100:
                # 定点整数 -> 浮点。非数值原样留着（下游 _num 自己判）。
                _r[_k] = (_v / 100.0) if isinstance(_v, (int, float)) else _v
            else:
                _r[_k] = _v
        if isinstance(_r.get("f12"), str) and _r["f12"]:
            out.append(_r)
    if not out:
        return [], _tot
    # 字段对齐自检：**只对下游真的会消费的字段报警**。
    # `SECTOR_FIELDS` 里的 f20/f21（总市值/流通市值）与 f66（超大单）在
    # hot/alert/analyze 里 **0 引用**（2026-12-17 实数：f20=0 f21=0 f66=0），
    # 缺它们不该响 —— 那会让"真缺关键列"和"缺没人用的列"混在一条日志里，
    # 读的人分不清（第一天上线就实测：天天报 ['f20','f21']，纯属噪音）。
    if not fs.startswith("m:90"):
        return out, _tot          # 成分股等其它宇宙：不做板块字段自检
    if keys is not None:
        # ⚠️ 2026-12-19（复审 P3-10）：**显式指定了 keys 就不做字段自检**。
        # 调用方说清了自己只要哪几列（预热只要 f12/f14），此时"缺 f2/f62…"
        # 不是缺字段，是按需裁剪 —— 报出来是假告警（`[实测]` 预热每次都报
        # 「缺 13 个被下游消费的字段」）。默认 keys（None）才代表"要全量"。
        return out, _tot
    try:
        _need = [k for k in SECTOR_FIELDS.split(",") if k]
        _miss = [k for k in _need if k not in out[0]]
        _used = [k for k in _miss if k not in _FREE_UNUSED]
        if _used:
            _daily_log_once("em_free", f"miss:{fs}",
                            f"免费板块接口缺**被下游消费**的字段 {_used}（{fs}）"
                            f"—— 下游会拿到 None，按「无该字段」处理")
    except Exception:
        pass
    return out, _tot


def clist(fs, fields, pz=100, max_pn=12, fid="f3", po=1, budget_s=None,
          with_total=False, quiet=False):
    """板块列表（clist）。该接口收盘后常被限流，失败返回空列表。
    调用方需自行处理空结果。
    注：备用源（腾讯/新浪）无板块列表接口，故此处无降级。

    ⚠️ `budget_s`（2026-10-21）：本函数的**总耗时上限**，超了就不再翻下一页。

    为什么必须有：单次 `cj()` 的最坏耗时是 **175s**（直连 3 次重试 60s +
    代理 25s + firecrawl 90s），而本函数每页要对 2 台主机各调一次、最多
    翻 `max_pn` 页 —— 理论上 `12 × 2 × 175 = 70 分钟`。实际有缓冲垫
    （`hot.py` 只用 max_pn=3；`_mark_dead` 会让后续主机被跳过），但**没有
    任何硬上界**：一旦两台 EM 主机同时出现"能连但慢"的黑洞型故障，
    一个函数就能吃掉整轮，而 launchd 不并发同一 job —— 后续槽位全被吞。
    `[实测]` 2026-10-21 14:18–14:21：curl 超时 17s → 代理 TimeoutExpired
    → firecrawl TimeoutExpired ×2，一条链就烧掉 3 分钟。

    判据取**已用时间**而不是"还剩几页"：慢的是每一次 cj，与页数无关。
    到期即**返回已经拿到的部分**（不是空列表）—— 前几页的数据是好的，
    丢掉它们等于让一次慢故障连带毁掉已取到的数据。
    """
    out = []
    # ⚠️ 2026-12-17：板块列表**先走免费接口**（`data.eastmoney.com`，见
    # `_em_free_rows` 的校准说明）；拿到就整段返回，拿不到照旧走 push2 +
    # 云端 —— 免费源是"更省的取法"，不是"换掉一条能跑的链路"。
    # 只接管**主扫那一次调用**（板块全量）：pz>=500 且 fid=f62,po=1。
    # `sector_fill_gaps` 的定向补扫要用指定 fid/po 的**排序窗口**去挪边界，
    # 而免费接口的返回顺序不认 fid/po —— 拿它顶补扫会让"锁死两端"锁错。
    # 主扫整段一次拿全（495/576，无缺口）后，补扫本来就没对象。
    # `b:BKxxxx`（板块成分股）也走免费接口：调用方只有 `hot.members()`，
    # 且只要 `f12` 一列 —— 一次请求拿全（实测 BK0451 83 条 / 200），
    # 而原先每条都要走 push2→云端（今天 15:04 一轮里 `clist(b:BK…)` 出现
    # 十几次，全是付费兜底）。
    _free_ok = fs.startswith("b:") or (
        fs in ("m:90+t:2", "m:90+t:3") and pz >= 500 and fid == "f62"
        and po == 1)
    if _free_ok and (os.environ.get("MW_FREE_SECTORS") or "1") != "0":
        _fr, _ftot = _em_free_rows(
            fs, keys="f12,f14" if fs.startswith("b:") else None,
            budget_s=budget_s)
        if _fr:
            _what = "成分股" if fs.startswith("b:") else "板块列表"
            # 免费渠道的**日用量**要能在面板/自检里查到，不能只靠会轮转的日志。
            # `[实测]` 12-25 用免费接口取了 883 个板块的成分股，而
            # `source_stat.json` 那天只有 em/em_push2/em_push2_http/em_his_http
            # 四个键 —— 免费源占了多少比例，账上完全看不见。
            _source_bump("em_free_members" if fs.startswith("b:")
                         else "em_free_sectors", len(_fr))
            _daily_log_once("em_free", "hit:" + fs,
                            f"{_what}走免费接口 data.eastmoney.com"
                            f"（{fs}，{len(_fr)}/{_ftot}）—— "
                            f"不消耗 firecrawl/keenable")
            return (_fr, _ftot) if with_total else _fr
    _t0 = time.monotonic()
    # 2026-11-20（P1）：先按**全局**取数上限钳一次自己的预算。
    # 各数据源自己的 budget_s 是"我是这段活的上限"，而全局 deadline 是
    # "整轮取数还剩多少" —— 后者更紧时必须听后者，否则三个子预算又能
    # 叠加到 180s（见 DATA_BUDGET 的注释）。
    budget_s = data_cap(budget_s, what=f"clist({fs})")
    _total = None
    _seen = set()          # 已取到的 f12，用于跨页去重与防死循环
    # 已观察到的**最大单页行数**。短页判据不能用 `pz` —— 服务端会把它
    # 截到自己的上限（实测 500 -> 100），拿 pz 当基准会把每页都误判成短页。
    _pace = 0
    # 跨页重复出现在**哪一页**（2026-12-14）。服务端按 `fid` 排序且存在并列值
    # 时，同一行可能在相邻页各出现一次 —— 去重后名单就永远少一行，而后续页
    # 已经翻完（按 total 算没有第 6 页），怎么重试都补不回来。
    _dup_at = None
    _dup_n = 0          # 去重丢掉多少条（末页"短页"判据要把它加回来）

    def _get_page(pn, _page_sz=None):
        """取一页，返回 `_has_data` 结果（可能为空 dict/None）。

        主机轮转留在这一处：原先主扫、重试、补取各抄一份同样的 URL 拼接，
        三份里改错一份就是"某个分支静默换了端点"（本仓库踩过）。

        `_page_sz` 只给**二级补取**用（换页宽把并列窗口的边界挪开，
        见下方 `_dup_at` 那段）；不传时就是本次调用的 `pz`。
        """
        _ps = pz if _page_sz is None else _page_sz
        for host in _https_hosts():
            d = cj(f"{host}/clist/get?pn={pn}&pz={_ps}&po={po}&np=1"
                   f"&fltt=2&invt=2&fid={fid}&fs={fs}&fields={fields}&ut={UT}")
            # ⚠️ `_has_data` 只调一次：它会记源分布/标主机死，调两次等于把
            # 同一次响应记两遍（那会让"来源分布"这类监控失真）。
            _hd = _has_data(d, "diff")
            if _hd:
                return _hd
        return None

    for pn in range(1, max_pn+1):
        # 每页开工前判一次（而不是每次 cj 前）：一页最多 2 次 cj，
        # 判在页边界已足够阻止 70 分钟的累积，且不改变单页的完整语义
        # （半页数据比没有更糟 —— 下游会把它当成"这页就这么多"）。
        if budget_s is not None and time.monotonic() - _t0 > budget_s:
            log(f"clist 总耗时超预算 {budget_s}s（已取 {len(out)} 条，"
                f"{pn-1} 页）—— 停止翻页，用已拿到的部分", "FEED")
            break
        # ⚠️⚠️ 2026-12-14（实盘：每轮都在这里白烧 8s）：**起始偏移已越过
        # total 的页不存在，别去请求，更别重试**。
        #
        # `[实测]` 496 个行业是 5 页（100+100+100+100+96），第 6 页起始偏移
        # 500 >= 496 —— 服务端必然回空。原实现照发，空包又被判成"这页失败"
        # 走完 2 次重试（含 2s+6s 退避），每轮每类板块白烧 8s，日志还写成
        # 「第 6 页重试 2 次仍失败」，读起来像源故障。
        #
        # 名单若真缺行，成因是**跨页重复**（并列排序把一行挤了出去），下面
        # 按 `_dup_at` 定向补取，不是靠打不存在的页。
        # ⚠️ 页大小要用**实测**的 `_pace`，不是调用方传的 `pz`：服务端会把
        # pz 截到自己的上限（实测 pz=500 只返 100 行）。拿 pz 算偏移会把
        # 「还有 554 条没取」误判成"已经翻过去了" —— 直接少取 3 页，
        # 而且没有任何日志（2026-12-14 自测抓到：pz=500 时停在第 3 页）。
        _pg = _pace or pz
        if _total is not None and (pn - 1) * _pg >= _total:
            break
        # ⚠️⚠️ 2026-11-23（P1 静默截断）：**一页失败不等于翻到头了**。
        #
        # `[实测]` 同一分钟内对 `m:90+t:3`（概念 554 个）连做两次全量：
        #   max_pn=8  -> 6 页, 554 条, total=554  ← 完整
        #   max_pn=12 -> 5 页, 400 条, total=554  ← 缺 154 个
        # 差别只在第 5 页那一次 `cj` 撞上瞬时失败（firecrawl 偶发空包/限流）：
        # 该页 `_has_data` 为假 -> 直接 break -> **返回 400 条就当成功**。
        # 而 `total=554` 明摆着还没拿完。
        #
        # 后果：`alert._sector_rows` 与 `hot.fetch_sectors` 都会拿到残缺名单，
        # 而按 `fid=f62` 降序时**被丢的正是流出最猛的那批**（分页靠后），
        # 于是「外资/融资盘整体撤离」这类最该报的紧急项永远看不见。
        #
        # 修法（三条，缺一不可）：
        #   ① 空页   -> 重试该页（最多 _PAGE_RETRY 次）；
        #   ② 短页   -> 也重试（服务端漏行时本页比前几页少，但 total 还没够）；
        #   ③ 预算耗尽 / 重试用尽 -> 各自留痕，不静默。两者处置完全不同
        #      （预算要调上限，源坏要查火线），不能都报成"源故障"。
        #
        # `total` 未知时无法区分"没有更多页"与"这页失败了"，故只在
        # **一条都没拿到**时重试第一页 —— 拿不到东西没有任何理由不重试。
        _inner = _get_page(pn)
        _total = _sync_total(fs, _total, _inner)
        # 何时重试这一页：分三种情况，各有各的理由 ——
        #   ① 空页 + total 已知 + 还没取够 -> 明确是失败，必须重试；
        #   ② 空页 + 一条都没拿到          -> 空手时没有理由不重试；
        #   ③ 短页                          -> 服务端漏行，重试能补回来。
        # ⚠️ 唯独"空页 + total 未知 + 已有数据"**不重试**：此时无法区分
        # "这就是最后一页"与"这页失败了"，重试会在真末页白打请求。
        _need = (
            (not _inner and (not out or (_total is not None
                                         and len(out) < _total)))
            or (_inner and _page_short(_inner, _total, _pace, len(out),
                                       _dup_n))
        )
        if _need:
            # ⚠️⚠️ 2026-11-23（P1 放大器）：**firecrawl 冷却期内重试毫无意义**。
            # 直连已被 DPI 拦死，代理默认没配，firecrawl 一进冷却，
            # `cj()` 会在 0.0s 内空回（不发任何请求）—— 此时重试 2 次
            # 只是把同一页白打 3 遍，且让出口的"名单不完整"晚 3 倍时间才报。
            # 当天实测 14:31 一轮里 13 次 clist 请求全是这种空转。
            # ⚠️ 2026-12-03：判据从「firecrawl 冷却」改为「两家云端兜底
            # 都不可用」—— keenable 接入后，firecrawl 冷却期间重试仍可能
            # 经 keenable 取到数据，不能再提前放弃。
            _cloud_down = _cloud_fallback_down()
            if _cloud_down:
                log(f"clist({fs}) 第 {pn} 页失败，但云端兜底（firecrawl/"
                    f"keenable）均不可用，重试无意义，直接放弃该页", "FEED")
            _tried = 0
            for _try in range(0 if _cloud_down else _PAGE_RETRY):
                if budget_s is not None and time.monotonic() - _t0 > budget_s:
                    # ⚠️（2026-11-23 codex P1）这条 `break` 会**跳过 `for...else`**，
                    # 于是"重试用尽"不打印。若不在此处单独记一笔，出口只会看到
                    # `len(out) < _total`，把**预算耗尽**误报成源故障。
                    log(f"clist({fs}) 第 {pn} 页重试前预算已耗尽"
                        f"（{time.monotonic() - _t0:.1f}s > {budget_s}s），放弃重试"
                        f" —— 这是**预算**不够，不是源坏了", "FEED")
                    break
                # 退避（2026-12-11）：重试之间必须留时间给瞬时故障退去，
                # 零等待的三连击只会把同一个限流窗口打成「重试 2 次仍失败」。
                # 每次**重试前**都要等：第 1 次重试等 2s，第 2 次等 6s。
                _pause = _RETRY_BACKOFF[min(_tried,
                                            len(_RETRY_BACKOFF) - 1)]
                _left_b = (None if budget_s is None
                           else budget_s - (time.monotonic() - _t0))
                if _left_b is not None and _left_b < _pause + 0.5:
                    log(f"clist({fs}) 第 {pn} 页重试退避放不下"
                        f"（剩 {_left_b:.1f}s < 退避 {_pause:.0f}s + 一次尝试），"
                        f"放弃重试 —— 这是**预算**不够，不是源坏了", "FEED")
                    break
                _retry_sleep(_pause)
                _tried += 1
                _was_empty = not _inner     # 记下这次是空包还是短页，供日志区分
                _inner = _get_page(pn)
                _total = _sync_total(fs, _total, _inner)
                if _inner and not _page_short(_inner, _total, _pace,
                                              len(out), _dup_n):
                    _what = "空包" if _was_empty else "短页"
                    log(f"clist({fs}) 第 {pn} 页{_what}，重试 "
                        f"{_try+1}/{_PAGE_RETRY} 成功", "FEED")
                    break
            else:
                # ⚠️ `for...else` 在**空循环**时也会执行 —— 冷却期用 `range(0)`
                # 表达"不重试"时，这里会打「重试 2 次仍失败」，而实际一次都没试过。
                # 那是在编造没发生的事（本仓库最忌讳的形态）。
                # 用 `_tried` 卡死：只有真试过才允许这么说。
                if _tried:
                    log(f"clist({fs}) 第 {pn} 页重试 {_tried} 次仍失败"
                        f"（缺口由出口处统一报，此处不重复记已取的 "
                        f"{len(out)} 条）", "FEED")
        if not _inner:
            break
        # ⚠️ diff 有**两种形状**：list，或 dict（键为序号字符串）。
        # 同一份代码库里 alert.py:235 与 marketlib.py:982 都为此写了
        # `isinstance(diff, list) else list(diff.values())` 的分支，
        # 说明这是已知的真实形状；而这里直接 `out += got`，
        # dict 时 `list += dict` 会**把键字符串逐个加进去** ——
        # 实测返回 ['0', '1']，下游 x.get("f14") 立刻 AttributeError，
        # 整个热点榜 / 板块列表静默变空。
        got = _inner["diff"]
        if not isinstance(got, list):
            got = list(got.values())
        if len(got) > _pace:
            _pace = len(got)
        # ⚠️ 终止判据必须用服务端的 `total`，不能用 `len(got) < pz`
        # （2026-10-22 实测）：服务端会把 pz 截到自己的上限再返回，
        # 于是 `pz=500` 拿到 100 行，`100 < 500` 成立 -> 立刻 break ->
        # 496 个行业只返回 100 个，且返回的是"看起来正常的一页"。
        # 现在：total 已知就用 total 判；未知则退化为"本页为空才停"。
        if _total is None:
            _t = _inner.get("total")
            _total = _t if isinstance(_t, int) and _t > 0 else None
        _new = 0
        for x in got:
            k = x.get("f12") if isinstance(x, dict) else None
            if isinstance(k, str) and k:
                if k in _seen:
                    # 记下重复出现在哪一页：出口靠它定向补取（见下方 _dup_at）
                    if _dup_at is None:
                        _dup_at = pn
                    _dup_n += 1
                    continue
                _seen.add(k)
            out.append(x)
            _new += 1
        if not got:
            break
        if _total is not None and len(out) >= _total:
            break
        # 只有"本页一条新增都没有"才停（防止服务端忽略 pn、永远返第一页
        # 时打满 max_pn 次无用请求）。**不要**按 `len(got) < pz` 停。
        if _new == 0:
            break
    # ⚠️⚠️ 2026-11-23（P1 可观测性）：**所有**"没取全"都必须在出口处留痕。
    #
    # 上面那个重试只覆盖「某一页返回空包」一种形态。实测还有两种同样静默：
    #   · 第 1 页就失败 -> out 为空 -> 调用方 `_sector_rows` 返回 []，
    #     `check_sector_fund` 遍历不到任何行 -> **本轮一条板块告警都不发**；
    #   · 服务端忽略 pn、每页都返第一页 -> `_new == 0` 提前 break，
    #     拿到 400/554 条，而 total 明摆着还差 154。
    # 三种形态的共同后果：**看起来正常地少了一批板块**，日志里没有一行字。
    # 这正是本仓库反复修的那类「静默降级」——所以判据放在出口，
    # 而不是散在各个 break 分支里（漏一个分支就漏一种形态）。
    # ⚠️ `quiet=True`（2026-12-11）：缺口补扫会故意只取一页（服务端排序的
    # 头部 100 行，total 声明的是全量），那是**设计内的部分取数**，出口的
    # 「名单不完整」日志会把它误报成故障。补扫的覆盖度由调用方
    # （sector_rows 的 _SECTOR_EXTREMES）自己记账，这里闭嘴。
    # ⚠️⚠️ 2026-12-14（实盘：495/496 每轮都在）：**跨页重复导致的一行缺口，
    # 靠重试不存在的下一页永远补不回来** —— 定向补取重复出现的那一页。
    #
    # 机制：服务端按 `fid` 排序时存在并列值（大量 f62=0.00 的板块），同一行
    # 在相邻两次请求里可能落到不同页 —— 于是某页多出一条重复、另一行被挤
    # 出窗口。去重后 `len(out)` 永远比 `total` 少那几个，而按 total 算又没有
    # 下一页可翻（496 条 = 5 页），原实现在那里空打 2 次重试。
    #
    # 补取同一页通常就命中被挤掉的那行：并列窗口每次请求都可能错开，第二次
    # 取到的重复集合与第一次不同。只补一次、只补**一页**，且受同一个预算约束
    # —— 补不出来就照实说缺口，不做更多尝试（这行缺口只影响名次末端）。
    if (_total is not None and _dup_at is not None and len(out) < _total):
        # ⚠️ 2026-12-16：补取命中率实测约 10%（换页宽上线后一度 0/4），
        # 而缺口已不影响榜单正确性（两端按全市场排序锁死）。连续几轮
        # 补不到就进冷静期，只报不补 —— 见 `_repair_bench()` 的长说明。
        _bench = _repair_bench(fs)
        _left_d = (None if budget_s is None
                   else budget_s - (time.monotonic() - _t0))
        if _bench > 0:
            if not quiet:
                log(f"clist({fs}) 第 {_dup_at} 页跨页重复（缺 "
                    f"{_total - len(out)} 行），补取在冷静期（剩 {_bench:.0f}s）"
                    f"—— 只报不补", "FEED")
        elif _left_d is not None and _left_d < 1.5:
            if not quiet:
                log(f"clist({fs}) 第 {_dup_at} 页有跨页重复（缺 "
                    f"{_total - len(out)} 行），但预算只剩 {_left_d:.1f}s，"
                    f"不补取 —— 缺口按实披露", "FEED")
        else:
            # ⚠️ 顺序（2026-12-15 实测调整）：**先换页宽，再退回原页重取**。
            # 依据：当天 20 次定向补取里 **18 次"新增 0 行"** —— 同一 URL
            # 重取基本拿到同一批重复行（服务端排序是确定的），而换页宽会
            # **挪动并列边界**，才可能把被挤掉的那行换进来。原顺序（先原页、
            # 再换宽）在九成情况下先白花一次请求，然后才做有效的那件事。
            _add2 = 0
            _w_sent = False   # 宽页那步**真的发过**没有（日志口径靠它）
            _p_sent = False   # 原页兜底**真的发过**没有
            _left2 = (None if budget_s is None
                      else budget_s - (time.monotonic() - _t0))
            if _left2 is None or _left2 > 2.5:
                _w_sent = True
                # 把第 `_dup_at` 页覆盖的逻辑区间 [(pn-1)*pz, pn*pz) 用
                # 半个页宽重取（2 页，单页请求）：100 行的边界在 300/400，
                # 50 行的边界在 300/350/…，边界挪开就可能把丢的那行带出来。
                # ⚠️⚠️ 2026-12-16（两路评审同指的 P1）：页宽与窗口必须用
                # **实测页大小 `_pace`**，不能用调用方的 `pz`。生产唯一入口
                # `sector_rows` 传 `pz=500`，而服务端截到 100 —— 于是
                # `pz//2 = 250` 会被再截成 100（换宽等于没换），
                # `(_dup_at-1)*500` 算出的页号也整个错位（真实缺口在第
                # 4 页 = 行 300~400，按 500 算却成了第 7~8 页，必然空回）。
                # 这正是同函数偏移守卫已经踩过一次的坑（见上方 `_pg`）。
                _pg = _pace or pz
                _pz2 = max(20, _pg // 2)
                _lo = (_dup_at - 1) * _pg
                _hi = _dup_at * _pg
                _k0 = _lo // _pz2 + 1
                _k1 = (_hi - 1) // _pz2 + 1
                for _k in range(_k0, _k1 + 1):
                    if len(out) >= _total:
                        break
                    try:
                        _again2 = _get_page(_k, _page_sz=_pz2) or {}
                    except Exception:
                        _again2 = {}
                    _rows3 = (_again2.get("diff")
                              if isinstance(_again2, dict) else None)
                    if isinstance(_rows3, dict):
                        _rows3 = list(_rows3.values())
                    for x in (_rows3 or []):
                        k = x.get("f12") if isinstance(x, dict) else None
                        if isinstance(k, str) and k:
                            if k in _seen:
                                continue
                            _seen.add(k)
                        out.append(x)
                        _add2 += 1
            # 一级（换页宽）没补出来，才退回**原页重取**：它偶尔也能撞上
            # "这次排列刚好不同"（20 次里 2 次），但期望值明显低于换宽。
            _add = 0
            if _add2 == 0 and len(out) < _total:
                _left3 = (None if budget_s is None
                          else budget_s - (time.monotonic() - _t0))
                if _left3 is None or _left3 > 1.5:
                    _p_sent = True
                    try:
                        _again = _get_page(_dup_at) or {}
                    except Exception:
                        _again = {}
                    _rows2 = (_again.get("diff")
                              if isinstance(_again, dict) else None)
                    if isinstance(_rows2, dict):
                        _rows2 = list(_rows2.values())
                    for x in (_rows2 or []):
                        k = x.get("f12") if isinstance(x, dict) else None
                        if isinstance(k, str) and k:
                            if k in _seen:
                                continue
                            _seen.add(k)
                        out.append(x)
                        _add += 1
            _repair_note(fs, _add2 + _add, quiet=quiet)
            if not quiet:
                _bits = []
                if _add2:
                    _bits.append(f"换页宽（{max(20, (_pace or pz) // 2)}）"
                                 f"补 {_add2} 行")
                if _add:
                    _bits.append(f"原页重取补 {_add} 行")
                # ⚠️ 2026-12-16（两轮评审 P2）：**用"实际发过没有"的标记**，
                # 不要拿预算算术去反推 —— 第一版就是这么写的，结果那条新
                # 措辞只能在一个微秒级边界命中（要求 `_left_d>=1.5` 且
                # `_left2<=1.5`，而两者之间没有任何请求），真正可达的
                # "宽页发了、原页因预算被跳过"仍照旧编造"两种都试过"。
                _note = _dup_note(_bits, _w_sent, _p_sent)
                log(f"clist({fs}) 第 {_dup_at} 页跨页重复（并列排序把 "
                    f"{_total - len(out)} 行挤出窗口）" + _note
                    + f" —— 现为 {len(out)}/{_total}", "FEED")

    if not quiet:
        if not out:
            log(f"clist({fs}) **完全取不到**（0 条）—— 本轮板块列表整段缺失，"
                f"热点榜与板块资金告警都会静默跳过", "FEED")
        elif _total is not None and len(out) < _total:
            log(f"clist({fs}) 名单不完整：已取 {len(out)}/{_total} 条"
                f"（缺 {_total - len(out)} 个）—— 按 fid={fid} 降序时"
                f"缺失的正是排在最后的那些", "FEED")
    # ⚠ 2026-11-10（Codex P2）：可选回传服务端声明的 `total`。
    # 原来 `_total` 只在函数内部用于判终止，调用方**无法知道
    # 自己拿到的是完整名单还是截断的部分** ——
    # `hot.members()` 于是把残缺名单当完整缓存 7 天。
    return (out, _total) if with_total else out

# ⚠️⚠️ 2026-11-24（P1，实测）：同一轮里板块名单被**拉了两遍**，
# 而一遍就已经超预算。
#
# 一轮 analyze 里有两个消费者，各拉一遍同一个板块宇宙：
#     hot.fetch_sectors()      行业 5 页 + 概念 6 页 = 11 次
#     alert._sector_rows()     两方向各 ≤2 页 × 2 类 = ≤8 次
#                              合计 19 次
# 而 firecrawl 额度 11/min、DATA_BUDGET 120s，按 9 req/min 算
# **19 次要 127 秒** —— 比预算还长。所以无论怎么调冷却/节流，
# 「取全」在这套预算下**算术上就不可能**。
#
# `[实测]` 13:47 那一轮：t:2 与 t:3 各停在 **200/496、199/554**
# （每类只取到 2 页），四个消费者日志一模一样地报「名单不完整」。
#
# 修法不是砍页数（砍了就永久丢掉"流出最猛那批"），而是**只拉一遍**：
# 两边共用同一份全量名单，请求数 19 -> 11（5+6），
# 11 × 6.7s ≈ 74s，回到预算之内。
#
# 为什么用全量而不是让 hot 复用 alert 的 extremes：alert 用
# `po=1/po=0` 两端各取 ≤2 页（8 次），比全量（11 次）省 3 次，
# 但 hot 需要**全量**做候选池（按成交额/成分股数过滤）。
# 让 alert 也读全量，总请求 11；让 hot 只读 extremes，hot 就废了。
# 所以共享的是**全量那份**。
#
# 字段取**超集**（hot 的 18 个字段包含 alert 需要的 f12/f14/f3/f6/f62/f184），
# 否则两份 URL 不同、缓存命中不了 —— 那正是"共享"最容易假生效的地方。
SECTOR_FIELDS = ("f2,f3,f6,f8,f10,f12,f14,f20,f21,f24,f62,f66,f69,"
                 "f104,f105,f128,f134,f184")

# 轮内缓存：`{fs: (rows, total, complete)}`。
# ⚠️ 必须由调用方在**每轮开头**显式 `sector_round_reset()`。
# 不能按时钟分桶（例如 `now//300`）—— 那样跨轮会复用上一轮的数据，
# 而本仓库最忌讳的就是"拿几分钟前那份当真值"（见 `--max-age 0` 的注释）。
_SECTOR_CACHE = {}

# 缺口补扫的「端」状态：`{fs: {"f3_hi","f3_lo","f62_out","f6_hi"}}`。
# `sector_rows()` 在确认没取全时按**服务端排序**各补一页（见其注释），
# 这里记录每个方向是否补成功；`hot.fetch_sectors()` 把它带进
# `_sector_meta.extremes_f3_ok/extremes_f62_ok`，供名次披露判断
# 「涨跌榜两端是否已被锁定」。与名单缓存同生命周期（轮内）。
_SECTOR_EXTREMES = {}

# 缺口补扫的预算预留（秒）：补扫只花「全局剩余 − 该值」的富余，即按
# **预算口径**补扫不得把全局剩余压到 8s 以下。注意 `clist` 的 budget_s
# 只在页边界和重试前检查，单页的 `cj` 链（直连→代理→云兜底）不受它
# 中断：云兜底慢页实测 5~8s，一次就能把剩余压到 1~4s、把轮级记账推到
# 28~31s（直连健康 0.1~0.2s 时不会发生）。此时 members 按 data_cap
# 如实降级，见 `hot.analyze` 的同口径注释。
#
# 2026-12-14 生产实测后从 40s 下调：主扫遇瞬时失败（重试 + 云兜底 5xx）
# 经常吃掉 ~100s，全局只剩 8~19s —— 而补扫是**单页请求**，直连健康时
# 每方向仅 0.1~1s。40s 地板把「便宜且决定名次可信度」的补扫一笔挡死：
# 当天 6 个槽位推送的数据已到 1064~1070/1072，文案却仍是「名次不完整」，
# 而这正是用户最初抱怨的那句话。地板降到 8s 后：剩余超过地板时按
# min(20, 剩余−8) 算本方向可用值，不足 `_FILL_MIN_S`（最小可用值）就
# 止步（直连快则几乎零成本锁定；慢则由轮级 24s 上限与逐方向检查兜底）。
# 量比自算（80s）仍按剩余尽力，不在保证范围内。
_FILL_RESERVE_S = 8.0

# 补扫单方向的最小可用值（秒）。2026-12-14 由 2s 降为 1s：8s 地板叠加
# 2s 最小值后，实际门槛是「剩余 ≥10s」（10.0s 时预算恰 2.0s，不会止步），
# 而当日形态是剩 8~19s —— 落在 10~11s 的轮次里，alert 第一段 f62_out
# 花掉 0.1~1s 后，第二段只剩 1~1.9s 又被挡掉，概念段流出尾部仍缺。
# 直连健康时单页实测 0.1~0.2s，1s 足够首按；首按失败时 2s 退避本来就
# 装不下，不必为它抬高门槛。降到 1s 的代价见上方地板的软上限说明。
_FILL_MIN_S = 1.0

# 补扫的轮级累计上限（秒）：**所有调用方**四方向合计最多花这么多墙钟。
# 2026-12-11 复审 P1 从 12s 提到 24s：云兜底（firecrawl）单页实测 5~8s，
# 12s 连两个方向都放不稳。分工：alert 抢先补两段的 f62_out（各一次，
# 共 ≤16s，见 alert._sector_rows），hot 在两段主扫之后用剩余额度补 f3
# 两端（校准证据）；8s 地板 + `_FILL_MIN_S` 把补扫的预算口径钳在
# 「剩余−8」以内（软上限：慢页可越过，见 `_FILL_RESERVE_S` 的说明）。
# 慢轮 8s/页时 6 个方向（30~48s）装不进 24s，f3 可能只锁住一端 —— 此时
# extremes_f3_ok 保守为 False、文案回到「名次不完整」，宁可少宣称。
_FILL_ROUND_CAP_S = 24.0
_FILL_SPENT = [0.0]

# 补扫的墙钟记账时钟（测试可替换成假时钟来验证轮级上限；用 monotonic
# 避免系统对时让上限失真）。
_FILL_CLOCK = time.monotonic

# 本轮已补扫过的方向（按 `(fs, 方向)` 记账，不是整个 fs —— alert 用掉
# f62_out 后，hot 仍可补 f3 两端；sector_round_reset 清空）。
_SECTOR_FILLED = set()


def sector_extremes(fs):
    """返回该 fs 本轮缺口补扫的端状态（未补过则为空 dict）。"""
    return dict(_SECTOR_EXTREMES.get(fs) or {})


def sector_round_reset():
    """清空轮内板块名单缓存。**每轮 analyze 开头必须调一次**。"""
    _SECTOR_CACHE.clear()
    _SECTOR_EXTREMES.clear()
    _SECTOR_FILLED.clear()
    _FILL_SPENT[0] = 0.0


def _page_has_extreme(key, fill, rows):
    """补扫页是否真的包含该方向的极值（2026-12-11 复审 P2-2）。

    满页长度只说明"没被截断"，不说明"是服务端排序的头部"。拿页内极值
    与当前池内极值对一侧：真头部页必然包含全市场极值，因此其极值不低于
    （或等于）池内极值；非头部/乱序页通常对不上。无法验证（字段缺失）
    一律不锁定 —— 校准文案宁可不出现。
    """
    _spec = {"f3_hi": ("f3", max), "f3_lo": ("f3", min),
             "f62_out": ("f62", min), "f6_hi": ("f6", max)}.get(key)
    if _spec is None:
        return False
    _fld, _fn = _spec

    def _v(r):
        if not isinstance(r, dict):
            return None
        _x = r.get(_fld)
        return _x if isinstance(_x, (int, float)) and not isinstance(_x, bool) \
            else None

    _fv = [v for v in (_v(r) for r in fill) if v is not None]
    _rv = [v for v in (_v(r) for r in rows) if v is not None]
    if not _fv or not _rv:
        return False
    _e_f, _e_r = _fn(_fv), _fn(_rv)
    return _e_f >= _e_r if _fn is max else _e_f <= _e_r


_DEFAULT_FILL_ORDER = ("f3_hi", "f3_lo", "f62_out", "f6_hi")
_FILL_DIRECTIONS = {"f3_hi": ("f3", 1), "f3_lo": ("f3", 0),
                    "f62_out": ("f62", 0), "f6_hi": ("f6", 1)}


def sector_fill_gaps(fs, order=None):
    """对**已缓存**的一类板块名单做缺口补扫（本轮每 fs 每方向只做一次）。

    与 `sector_rows(fill=True)` 分离的原因（2026-12-11 复审 P2-4）：
    hot 的两段主扫必须先全部跑完，补扫才能动 —— 否则行业段的补扫会
    挤占概念段主扫的预算，名单本身反而更差。`sector_rows` 默认仍
    `fill=True`（standalone alert 的旧行为不变），只是主扫后调用本函数；
    hot 则显式 `fill=False`，两段都扫完再统一补。

    `order` 按调用方指定方向顺序（2026-12-11 复审 P1）：生产里 alert 是
    本轮**第一个**调用者（早于 hot），它要 `f62_out`（主扫按 f62 降序，
    被截掉的正是流出尾部）；hot 要 f3 两端（校准证据）。轮级预算有限，
    先试谁决定谁拿得到名额。已试方向按 `(fs, 方向)` 记账：alert 用掉
    f62_out 后 hot 仍可补 f3 两端，反过来也一样，互不重复请求。

    端状态一律并入 `_SECTOR_EXTREMES[fs]`（不可补/不用补时全 False）——
    下游 `hot.fetch_sectors` 无条件读它。
    """
    rec = _SECTOR_CACHE.get(fs)
    _ext = _SECTOR_EXTREMES.setdefault(fs, {
        "f3_hi": False, "f3_lo": False, "f62_out": False, "f6_hi": False})
    for _k in _FILL_DIRECTIONS:
        _ext.setdefault(_k, False)
    if rec is None:
        # 主扫完全失败（没缓存）：没有"缺口"可补，如实记未锁定。
        return
    rows, total, complete = rec
    _order = (_DEFAULT_FILL_ORDER if not order
              else (order,) if isinstance(order, str)
              else tuple(dict.fromkeys(order)))
    _pending = [k for k in _order
                if k in _FILL_DIRECTIONS and (fs, k) not in _SECTOR_FILLED]
    if not _pending:
        return
    if not rows or complete or (total is not None and len(rows) >= total):
        return
    _seen = {r.get("f12") for r in rows
             if isinstance(r.get("f12"), str)}
    _by_code = {r.get("f12"): r for r in rows
                if isinstance(r.get("f12"), str)}
    _n_add = 0
    _stopped_for_budget = False
    _short = []
    _tried = []
    for _key in _pending:
        _fid, _po = _FILL_DIRECTIONS[_key]
        try:
            _left_e = data_left()
        except Exception:
            _left_e = None
        # 预留：补扫只花「全局剩余 − 8s」的富余，不得把剩余压到地板以下
        # （补扫是单页请求，直连健康时几乎零成本；慢时由轮级上限和逐方向
        # 检查兜底。预算口径之外，慢页的 cj 链不受 budget_s 中断，可能把
        # 剩余压到 1~4s —— members 按 data_cap 拿剩余并如实降级）。
        if _left_e is not None and _left_e <= _FILL_RESERVE_S:
            _stopped_for_budget = True
            break
        # 轮级累计上限：所有调用方、四方向合计墙钟不超过 _FILL_ROUND_CAP_S。
        _cap_left = _FILL_ROUND_CAP_S - _FILL_SPENT[0]
        if _cap_left < _FILL_MIN_S:
            _stopped_for_budget = True
            break
        # 单方向封顶 20s（无 deadline 时也用它，不能无上界）；再被轮级
        # 余量和全局富余钳一次。低于 `_FILL_MIN_S` 不值得再发请求（初版
        # 会在只剩零点几秒时照样发包，「上限」形同虚设）。
        _fill_budget = (20.0 if _left_e is None
                        else min(float(_left_e) - _FILL_RESERVE_S, 20.0))
        _fill_budget = min(_fill_budget, _cap_left)
        if _fill_budget < _FILL_MIN_S:
            _stopped_for_budget = True
            break
        _t0 = _FILL_CLOCK()
        try:
            _fill, _ft = clist(fs, SECTOR_FIELDS, pz=100, max_pn=1,
                               fid=_fid, po=_po,
                               budget_s=_fill_budget,
                               with_total=True, quiet=True)
        except Exception:
            _fill, _ft = [], None
        finally:
            _FILL_SPENT[0] += _FILL_CLOCK() - _t0
        # 试过即记账（无论成败）：同一轮同一方向不再重复花预算。「因预算
        # 中断可续补」只对**调用前**检查成立：如果 clist 是在内部预算耗尽
        # 后空回的，这里同样记账（保守 —— 宁可另一调用方少补一次，也不让
        # 同一方向在一轮里被反复重试拖垮预算）。
        _SECTOR_FILLED.add((fs, _key))
        _tried.append(_key)
        _fill = [r for r in (_fill or []) if isinstance(r, dict)]
        if not _fill:
            continue
        # 覆盖度校验（2026-12-11 复审 P2-2）：只有**完整**的服务端排序
        # 首页才配称「窗口」。限流/截断返回的短页可能不是头部，拿它打
        # 窗口标记会让「已校准」再次过度宣称。不足一页就不锁定、不打标，
        # 行仍并入（它们仍是真实板块，对名单完整性有帮助）。
        _need = 100
        if isinstance(_ft, int) and not isinstance(_ft, bool) and _ft > 0:
            _need = min(100, _ft)
        _full_page = (len(_fill) >= max(3, _need)
                      and _page_has_extreme(_key, _fill, rows))
        if _full_page:
            _ext[_key] = True
        else:
            _short.append(_key)
        # 方向标记按**布尔双键**存（2026-12-11 复审 P3-3）：一个板块在
        # 两个方向页都出现时（总数不足一页/排序并列），单字段只能留一个
        # 方向，校准计数会少算。两个 bool 键可同时为 True，且都能 JSON
        # 序列化（hot_cache 会落盘）。
        _tag_hi = _full_page and _key == "f3_hi"
        _tag_lo = _full_page and _key == "f3_lo"
        for _r in _fill:
            _k = _r.get("f12")
            if _tag_hi:
                _r["_ext_f3_hi"] = True
            if _tag_lo:
                _r["_ext_f3_lo"] = True
            if isinstance(_k, str) and _k in _seen:
                # 主扫已有这一行 —— 它同样在服务端排序窗口内，给已有行
                # 补标记，校准计数才不会漏掉「本来就没缺」的板块。
                _old = _by_code.get(_k)
                if _old is not None:
                    if _tag_hi:
                        _old["_ext_f3_hi"] = True
                    if _tag_lo:
                        _old["_ext_f3_lo"] = True
                continue
            if isinstance(_k, str):
                _seen.add(_k)
                _by_code[_k] = _r
            rows.append(_r)
            _n_add += 1
    if _stopped_for_budget:
        log(f"sector_rows({fs}) 缺口补扫止于预算（已并入 {_n_add} 行，"
            f"端状态 {_ext}）—— 缺口保留原样披露", "FEED")
    # 补扫结果**无条件**留痕：四方向全空回（源故障）时也要能重建端状态；
    # extremes_f3_ok 是用户可见文案的直接依据，文案只陈述事实。
    _ok_ends = [k for k in ("f3_hi", "f3_lo", "f62_out", "f6_hi")
                if _ext.get(k)]
    log(f"sector_rows({fs}) 缺口补扫（本次尝试 {_tried or '无'}）："
        f"锁定端={_ok_ends or '无'}"
        f"（{len(_ok_ends)}/4 方向"
        + (f"，短页未锁定={_short}" if _short else "")
        + f"），新增 {_n_add} 行，并入后 {len(rows)}/{total}", "FEED")
    if _n_add:
        # 补扫后可能反而凑满（缺的正好全在补扫页里）—— 重新判定。
        complete = (total is not None and len(rows) >= total)
    _SECTOR_CACHE[fs] = (rows, total, complete)


def sector_rows(fs, budget_s=None, max_pn=8, fill=True, fill_order=None):
    """取一类板块的**全量**名单（同轮内只拉一次，hot 与 alert 共用）。

    返回 `(rows, total, complete)`：
      · `rows`     —— 已取到的行（可能不完整）
      · `total`    —— 服务端声明总数（None = 未声明）
      · `complete` —— 是否确认取全

    `fill=True`（默认）时，主扫之后顺带做缺口补扫；`fill_order` 原样
    传给 `sector_fill_gaps` 决定方向的尝试顺序（alert 传 f62_out 优先）。
    hot 传 `fill=False` 并在两段主扫都结束后统一调 `sector_fill_gaps(fs)`。

    ⚠️ 只缓存**成功**的结果（`rows` 非空）。失败也缓存的话，本轮后续
    调用会拿到空名单并当成"真没有板块" —— 那是静默漏报。

    ⚠️⚠️ 2026-11-24 第二次修：`budget_s` 默认从**固定 45s** 改成 `None`
    （= 用 `data_cap` 的**全局剩余**）。
    `[实测]` 单页 firecrawl 要 **5~8 秒**，而配额窗口保证两次调用至少隔
    6.7s —— 6 页的概念板块**光排队就要 40 秒**。而原实现每类各给 45s，
    且两个 fs 共享同一个全局窗口，于是第二个 fs 常常"预算在排队中耗尽"：
        14:45:08  t:2 取到 494/496（用满 45s）
        14:45:55  t:3 只取到 100/554（45s 全花在等配额上，只成了 1 页）
    两个 fs 合计 11 页 ≈ 73s，**全局预算 120s 是够的** ——
    缺的不是总预算，是**分配**：每个 fs 各拿固定 45s，先跑的吃满了、
    后跑的连排队都不够。
    改成用全局剩余后，两个 fs 自然按实际需要分配，总和不超 120s。
    """
    _hit = _SECTOR_CACHE.get(fs)
    if _hit is not None:
        if fill:
            sector_fill_gaps(fs, order=fill_order)
            _hit = _SECTOR_CACHE.get(fs) or _hit
        return _hit
    # ⚠️ 预算：**用全局剩余**，而不是各 fs 一个固定值。
    # 没设 deadline 时（standalone 调用 alert）退回 60s ——
    # 不能退成 `None`（= 无限制），那会让一个慢 fs 无上界地跑。
    if budget_s is None:
        # ⚠️ 不能用 `data_left() or 60.0` —— 剩余**真的是 0** 时
        # `or` 会把它变成 60s，等于凭空多给一分钟（预算闸门被绕过）。
        # 只有"没有全局 deadline"（返回 None）才退回 60s。
        try:
            _left = data_left()
        except Exception:
            _left = None
        budget_s = 60.0 if _left is None else max(1.0, float(_left))
    rows, total = clist(fs, SECTOR_FIELDS, pz=500, max_pn=max_pn,
                        fid="f62", po=1, budget_s=budget_s, with_total=True)
    rows = [r for r in (rows or []) if isinstance(r, dict)]
    complete = bool(rows) and (total is not None and len(rows) >= total)
    if rows:
        _SECTOR_CACHE[fs] = (rows, total, complete)
    if fill:
        sector_fill_gaps(fs, order=fill_order)
        return _SECTOR_CACHE.get(fs) or (rows, total, complete)
    return (rows, total, complete)


def clist_available(with_source=False):
    """探测板块列表是否可用。与 `clist()` 同源：**免费接口优先**，再回退
    云端（含主机故障转移）。返回 bool；`with_source=True` 返回
    `(ok, source)`，source ∈ {"free", "clist", ""}。

    ⚠️ 2026-12-18：原实现只探测 push2 云端，而生产容器里 push2*.eastmoney.com
    被出口策略挡死（`code=000`），板块列表**实际走的是免费接口**（495/495）——
    探测与生产路径脱节，自检 22:11 那轮因此多出一条
    「clist 不可用 —— 本项本轮未验证」（`unverified` 1→2）。探测必须
    与 `clist()` 一样先看免费源：否则"能取到板块列表"这一事实被
    报成"未验证"，且每次探测还要在挡死的主机上白等 ~30s。
    """
    if (os.environ.get("MW_FREE_SECTORS") or "1") != "0":
        try:
            _fr, _ = _em_free_rows("m:90+t:2")
            if _fr:
                return (True, "free") if with_source else True
        except Exception:
            pass
    for host in _https_hosts():
        d = cj(f"{host}/clist/get?pn=1&pz=1&po=1&np=1&fltt=2&invt=2"
               f"&fid=f3&fs=m:90+t:2&fields=f12&ut={UT}")
        if _has_data(d, "diff"):
            return (True, "clist") if with_source else True
    return (False, "") if with_source else False

def news_ths(limit=20, within_min=240):
    """同花顺 7x24 快讯（第二备用源，2026-12-17 加）。

    ## 为什么加

    东财按出口 IP 封（出口机 172.16.81.190 随宿主机重装消失后直连 TLS 被断、
    改 HTTP 回 502），`fetch_news` 的东财主路与新降级源新浪直播**同时**不可用
    （新浪实测返回 `zhibo: []`）。资讯段整段断掉，异动缺佐证。

    这一条是生产宿主**直连可用**的公开接口（实测 200 / 34KB / 20 条，
    字段齐全：title / digest / url / rtime），无 key、按次零成本。

    ## 形状

    `{"code":"200","data":{"list":[{title,digest,url,rtime,id,...}]}}`
    —— 三层都要校验，任一层形状不对就当"源不可用"返回 []（与 news_sina
    同标准：逐条隔离，坏条目跳过并计数，不让一条脏数据炸整段）。
    """
    d = cj("https://news.10jqka.com.cn/tapp/news/push/stock/?page=1&tag="
           "&track=website&pagesize=%d" % max(1, min(50, int(limit))), REF_NEWS)
    _lst = None
    try:
        if isinstance(d, dict) and isinstance(d.get("data"), dict):
            _l = d["data"].get("list")
            if isinstance(_l, list):
                _lst = _l
    except Exception:
        _lst = None
    if not isinstance(_lst, list):
        return []
    _now = datetime.datetime.now()
    out, _skip = [], 0
    for x in _lst:
        if not isinstance(x, dict):
            _skip += 1
            continue
        try:
            _ti = str(x.get("title") or "").strip()
            if not _ti:
                _skip += 1
                continue
            _ts = x.get("rtime") or x.get("ctime")
            try:
                _dt = datetime.datetime.fromtimestamp(int(_ts))
            except Exception:
                _dt = _now
            if within_min and (_now - _dt).total_seconds() > within_min * 60:
                continue
            out.append({"time": _dt.strftime("%Y-%m-%d %H:%M:%S"),
                        "title": _ti,
                        "summary": str(x.get("digest") or "").strip(),
                        "url": str(x.get("url") or "").strip()})
        except Exception:
            _skip += 1
            continue
    if _skip:
        log(f"同花顺快讯跳过 {_skip} 条（字段形状/时间不可用，"
            f"原始 {len(_lst)} 条，有效 {len(out)} 条）", "FEED")
    return out


def news_sina(limit=40, within_min=180):
    """新浪财经直播快讯（备用源）"""
    d = cj("https://zhibo.sina.com.cn/api/zhibo/feed?page=1&page_size=40"
           "&zhibo_id=152&tag_id=0&dire=f&dpc=1", REF_NEWS)
    out = []
    # 形状校验同 news()：result/data/feed/list 任一层不是预期的 dict/list，
    # 或 list 里混进非 dict 条目，都会在 x.get() 处 AttributeError
    # （实测 2026-09-26）。这是 news() 的**降级源** —— 它炸掉意味着
    # "东财不可用 + 新浪也炸"，快讯整段消失且没有第三层可退。
    _lst = None
    if isinstance(d, dict):
        _r = d.get("result")
        if isinstance(_r, dict):
            _da = _r.get("data")
            if isinstance(_da, dict):
                _fd = _da.get("feed")
                if isinstance(_fd, dict):
                    _lst = _fd.get("list")
    if isinstance(_lst, list):
        now = datetime.datetime.now()
        _skip = 0
        for x in _lst:
            # ⚠️ 2026-10-08 数据契约审查：降级源必须与主路径（news.py）同标准 ——
            # **逐条隔离** + 时间格式容错。原实现任一条目出问题（rich_text 是
            # 容器、create_time 是 int、上游改 ISO 格式）要么抛异常被外层
            # except 吞掉、要么整条 continue 静默丢，最坏 **fetch_news 返回 []**
            # → alert.should_alert 的 `elif not ns:` fail-open ——
            # **异动不经新闻佐证直接推**。
            try:
                if not isinstance(x, dict):
                    _skip += 1
                    continue
                t = x.get("create_time")
                if not isinstance(t, str):
                    _skip += 1
                    continue
                dt = None
                for _fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S",
                             "%Y-%m-%dT%H:%M:%S"):
                    try:
                        dt = datetime.datetime.strptime(t[:19], _fmt)
                        break
                    except Exception:
                        continue
                if dt is None:
                    _skip += 1
                    continue
                if (now - dt).total_seconds() <= within_min * 60:
                    # 容器/非字符串的正文一律转成字符串，不整条丢
                    _rich = x.get("rich_text")
                    txt = (_rich if isinstance(_rich, str)
                           else json.dumps(_rich, ensure_ascii=False)
                           if _rich is not None else "").strip()
                    out.append({"t": t[11:16] if len(t) >= 16 else "",
                                "time": dt, "title": txt[:70]})
            except Exception:
                _skip += 1
                continue
        if _skip:
            _daily_log_once("news", "sina-skip",
                            f"新浪快讯跳过 {_skip} 条"
                            f"（字段形状/时间格式不可用；本日首次，同因后续不再记）")
    return out[:limit]

def news(limit=60, within_min=60, allow_backup=True):
    """东财 7x24 快讯，只返回 within_min 分钟内的。失败时降级到新浪。"""
    d = cj("https://np-listapi.eastmoney.com/comm/web/getFastNewsList"
           f"?client=web&biz=web_724&fastColumn=102&sortEnd=&pageSize={limit}"
           "&req_trace=1&fields=code,showTime,title,summary,url&callback=", REF_NEWS)
    out = []
    # ⚠️ data / fastNewsList 的形状必须校验，不能只判"真值"。
    # 实测三种形状都会抛 AttributeError（2026-09-26）：
    #   data 是 list          -> d["data"].get(...) 炸
    #   fastNewsList 是 dict  -> 迭代出键字符串，x.get(...) 炸
    #   条目不是 dict         -> x.get(...) 炸
    # 同一类形状校验 news.py:fetch_news 早已加上（那里还留了注释），
    # 但**这个函数漏了** —— 而 selfcheck 的 [快讯] 检查直接调它，
    # 形状异常时那项会显示 ❌ 却看不出是"源返回了怪形状"还是"网络不通"。
    # 这里统一收敛成"无快讯"，让下面的降级分支接手（与 news.py 同策略）。
    if isinstance(d, dict) and isinstance(d.get("data"), dict):
        _lst = d["data"].get("fastNewsList")
        if isinstance(_lst, dict):
            _lst = list(_lst.values())          # 键为序号的 dict 形态
        if not isinstance(_lst, list):
            _lst = []
        now = datetime.datetime.now()
        for x in _lst:
            if not isinstance(x, dict):
                continue
            # ⚠️ 值也必须判类型（2026-10-11 审查）：`(v or "")[:19]` 对
            # **非字符串**值抛 TypeError（int/float/list 都不可下标）。
            # 上面那三层 isinstance 只保证了**容器**形状（data 是 dict、
            # fastNewsList 是 list、条目是 dict），**没有**保证字段值的类型
            # —— 而 showTime 在某些东财变体里是 unix 秒（int），title 偶尔
            # 是数字。实测：`{"showTime": 1730000000}` -> TypeError 穿透。
            # 本函数的注释里写的正是"形状异常时让降级分支接手"，但值级
            # 异常会直接冒到调用方（collect 的 _news() 调用点、selfcheck 的
            # [快讯] 段），整轮快照与事件表一起丢。
            # 非字符串一律当"取不到"，continue 跳过这一条 —— 与上面
            # "条目不是 dict"同策略，不改变任何正常路径的行为。
            _raw_t = x.get("showTime")
            if not isinstance(_raw_t, str):
                continue
            t = _raw_t[:19]
            try:
                dt = datetime.datetime.strptime(t, "%Y-%m-%d %H:%M:%S")
            except Exception:
                continue
            if (now - dt).total_seconds() <= within_min * 60:
                _raw_ti = x.get("title")
                out.append({"t": t[11:16], "time": dt,
                            "title": (_raw_ti if isinstance(_raw_ti, str)
                                      else "")[:70]})
    if not out and allow_backup:
        try:
            b = news_sina(limit, max(within_min, 180))
            if b:
                log(f"news 降级到新浪，{len(b)} 条", "FEED")
                return b
        except Exception as e:
            log(f"news 备用源失败: {e}", "FEED")
    return out

# ---------- 主链路停摆告警（2026-11-10）----------
# ⚠⚠ 存在理由：analyze 停摆时**它自己告警不了**，而自检一天只跑一次。
# `[事故]` 2026-11-08 20:23~21:08：import 写坏 analyze，45 分钟零推送零通知。
# 观察者必须是**另一个活着的进程** —— collect 每 5 分钟一轮、
# 与 analyze 完全独立（今日实测跑了 183 次）。
STALL_ALERT_MIN_AGE = 900          # 心跳超过 15 分钟即判停摆

def analyze_lock_held():
    """analyze 是否**正在运行**（持有 flock 排他锁）。

    ⚠⚠ 2026-11-11（审查，P2）：停摆告警需要这个判据。
    原判据只看心跳年龄（`STALL_ALERT_MIN_AGE=900`），而
    `runlog.beat()` 只在 `run()` 的首尾各写一次——
    **一轮跑得久，中间就没心跳**。
    `[实测真实运行记录 state/history/runs.jsonl]` analyze 轮次时长：
        24.3 分钟（2026-10-09 10:01）、21.9 分钟（10-26）、20.0 / 18.8 分钟（10-19）、17.6 分钟（10-16）
    —— 这些轮次跑到第 16 分钟时，collect（每 300s）看到心跳超 900s，
    会往企业微信发「主链路疑似停摆」—— **而 analyze 正在勤奉地跑**。
    更坏的是 `_maybe_stall_alert` 有按日去重：这条假告警发出后，
    **当天真出现停摆就再也告不了了**。

    判据选择：flock 由内核维护，进程活着=持有、进程死了=立即释放（见
    `analyze.acquire_lock` 的长注释）。所以“锁被持有”比“心跳新”更接近
    “它还活着”这个本意。探测用 LOCK_NB，**不会阻塞、不会抢锁**。
    任何异常都返回 False（宁可多告一次，不能因为探测失败而永不告警）。
    """
    try:
        import fcntl
        _lk = p_log("watch.lock")
        _fd = os.open(_lk, os.O_RDWR)
    except Exception:
        return False
    try:
        try:
            fcntl.flock(_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True          # 锁被占：正在跑
        else:
            fcntl.flock(_fd, fcntl.LOCK_UN)
            return False
    finally:
        try:
            os.close(_fd)
        except Exception:
            pass


def stall_alert_should_fire(now, age_s, trading, running=None):
    """是否应发停摆告警。**纯函数**，方便测。

    ⚠ 盘外不告警：analyze 在盘外本来就不该频繁心跳，
    在那些时段判“停摆”只会制造假警告（与今早 09:20
    自检误报同因）。

    `running`: analyze 是否正在运行（默认自行探锁）。
    ⚠⚠ 2026-11-11：**正在跑就不叫停摆**。心跳旧只能证明“没开新轮”，
    不能证明“没在跑”—— 长轮次中间心跳必然是旧的。
    """
    if not trading:
        return False
    if running is None:
        running = analyze_lock_held()
    if running:
        return False
    try:
        return float(age_s) > STALL_ALERT_MIN_AGE
    except (TypeError, ValueError):
        return False


def is_trading_day(d=None, warn=True):
    d = d or datetime.date.today()
    # 表过期告警：**按日**去重（落盘），跨进程有效。
    # 原先用进程内标志，而每轮都是新进程 -> 每天约 430 条重复告警刷掉日志。
    # ⚠️ `warn=False` 供**只读调用方**（webui 面板）使用：否则 2027-12-31 之后
    # 打开一次面板就会写 cache/holiday_warn.json + 往 watch.log 插一行，
    # 破坏"面板只读"契约（2026-10-08 审查）。
    #2026-11-21（P2）：两档告警。
    #①已进入"表里未核对"的年份 ->提前提醒去核对官方安排；
    #②已彻底超过覆盖上限 ->按周末规则保守判断。
    #原先只判② ——于是最不可信的那一年（2027，本文件自注"须官方核对"），
    #反而一条告警都没有，等表彻底用完才报，错误已影响整整一年。
    _dstr = d.isoformat()
    _expired = _dstr > HOLIDAYS_COVERED_THROUGH
    _unverified = (not _expired) and (_dstr > HOLIDAYS_VERIFY_BY)
    if warn and (_expired or _unverified):
        try:
            _today = datetime.date.today().isoformat()
            _w = _load_json(_HOLIDAY_WARN_FILE, {}) or {}
            #按"档位"去重：两档各能提醒一次，不会被前一档吃掉。
            _tier = "expired" if _expired else "unverified"
            if _w.get("last") != _today or _w.get("tier") != _tier:
                _w["last"] = _today
                _w["tier"] = _tier
                _atomic_write_json(_HOLIDAY_WARN_FILE, _w)
                if _expired:
                    log(f"节假日表已过期（仅覆盖至 {HOLIDAYS_COVERED_THROUGH}），"
                        f"请更新 marketlib.HOLIDAYS ——否则休市日会被当作交易日", "CFG")
                else:
                    log(f"节假日表已进入未核对区间（{HOLIDAYS_VERIFY_BY}之后的段是"
                        f"预填/推断值），请按官方安排核对 HOLIDAYS ——写错会把休市日"
                        f"当交易日，或反之", "CFG")
        except Exception:
            pass
    return d.weekday() < 5 and d.isoformat() not in HOLIDAYS

def is_hk_trading_day(d=None, warn=True):
    """港股今天是否开市。周末或香港公众假期返回 False。

    与 `is_trading_day`（A 股口径）**并列而非复用**：两张假期表只有
    国庆/中秋/春节重叠，其余完全不同（见 HK_HOLIDAYS 的注释）。
    本轮事故（2026-10-19 重阳节翌日）的直接教训就是"拿 A 股日历当唯一
    真值"——那天 `is_trading_day` 返回 True，系统于是把港股"整日无成交"
    当成了"取数失败"。

    ⚠️ 覆盖期告警（2026-10-29 加，P2）：原先这里**刻意不落盘告警**，
    理由是"本函数被 build_brief / 兜底模板逐项循环调用（每轮 10+ 次）"。
    那个理由只对**无去重**的裸 log 成立 —— 与 `is_trading_day` 同款的
    **按日落盘去重**（每天最多写一次 `cache/holiday_warn.json` + 一行
    日志）代价是常数级，而漏掉它的代价是：**2028 起圣诞被当交易日**，
    系统照常采集「港股无成交」并写「数据缺失」，把人引向查系统 ——
    正是 2026-10-19 那次事故的同型复发，且**没有任何信号**。
    `warn=False` 供只读调用方（面板/探针）使用，保持"只读不落盘"契约。
    """
    d = d or datetime.date.today()
    if warn:
        _ds = d.isoformat()
        # 两张表各自判过期（来源不同、可能不同年补齐，见
        # HK_HALF_DAYS_COVERED_THROUGH 的注释）。同一个落盘文件、不同键，
        # 避免为半日市再开一个 cache 文件。
        _why = []
        if _ds > HK_HOLIDAYS_COVERED_THROUGH:
            _why.append(f"HK_HOLIDAYS 仅覆盖至 {HK_HOLIDAYS_COVERED_THROUGH}")
        if _ds > HK_HALF_DAYS_COVERED_THROUGH:
            _why.append(f"HK_HALF_DAYS 仅覆盖至 {HK_HALF_DAYS_COVERED_THROUGH}")
        if _why:
            # ⚠️ 进程内也短路一次：本函数每轮被 build_brief / 兜底模板
            # 逐项调用 10+ 次，每次都读一遍 JSON 是纯浪费（跨进程的
            # 按日去重仍由下面那个落盘判断保证）。
            if not _HK_WARN_DONE[0]:
                _HK_WARN_DONE[0] = True
                try:
                    _today = datetime.date.today().isoformat()
                    _w = _load_json(_HOLIDAY_WARN_FILE, {}) or {}
                    # 键用 `hk`：A 股那条用 `last`，互不覆盖。
                    if _w.get("hk") != _today:
                        _w["hk"] = _today
                        _atomic_write_json(_HOLIDAY_WARN_FILE, _w)
                        log("港股节假日表已过期（" + "；".join(_why) + "）"
                            "—— 休市日会被当作交易日、半日市下午会重新误报"
                            "「数据缺失」，请更新 marketlib.HK_HOLIDAYS / "
                            "HK_HALF_DAYS", "CFG")
                except Exception:
                    pass
    return d.weekday() < 5 and d.isoformat() not in HK_HOLIDAYS


# A 股**连续竞价**起点（09:30）。09:15–09:25 是开盘集合竞价、09:25 撮合出
# 开盘价，而 collect 的采集窗口从 09:25 就开始 —— 两者之间有一个 **5 分钟**
# 的窗口，此时 f2 是刚撮合出的开盘价、f3 却可能还是**上一交易日**的涨跌幅。
# `[实测]` 2026-11-06（全量复核 P1-2）：`collect.evaluate(q, [], 09:26)` 用
# 昨天冻结的 f3 产出 `idx_weak 上证指数 -3.20%`，写进 pending.json 并**占住
# idx_weak 这个去重键** —— 开盘后真的跌破 1% 也不会再记一条，面板上永远是
# 昨天那个数。与 2026-09-30 港股 09:26 那次（见 collect.evaluate 长注释）
# 是**同一个病**的 A 股分支，当时只补了港股。
_ASHARE_OPEN_MIN = 9 * 60 + 30


def a_session_open(now=None):
    """A 股**此刻**的行情可否当作当日盘中数据（09:30 且当天开市）。

    ⚠️ 函数名里的 "session" 指**行情可用窗**，不是字面的"连续竞价"：
    上界用的是 `TH["session"][1]`（15:05，与 collect 的采集窗口同源），
    比 A 股真实收盘 15:00 晚 5 分钟。这是**刻意**的 —— 15:00~15:05
    那一轮 f3 已经是**今日收盘涨跌幅**，拿它判 `idx_weak` 是事实正确的
    （"今天确实跌了 3%"）；如果把上界收到 15:00，那 5 分钟拿不到数据，
    15:00 槽位（收盘汇总）会空手而归，反而更糟。

    与 `in_session()` 的区别：`in_session` 的区间是 09:25–15:05，含开盘集合
    竞价那 5 分钟。判「这个价格能不能当作今日行情」必须用 09:30 起算，
    否则会把集合竞价刚撮出来的开盘价配上昨天的涨跌幅当成异动。

    下午收盘后（>15:05）返回 False —— 收盘价定格，同样不能当「盘中异动」。
    """
    now = now or datetime.datetime.now()
    hm = now.hour * 60 + now.minute
    if not (_ASHARE_OPEN_MIN <= hm <= TH["session"][1]):
        return False
    return is_trading_day(now.date(), warn=False)


def hk_session_open(now=None):
    """港股**此刻**是否处于交易时段（09:30 开盘 ~ 当日收盘之前）。

    这是"能否拿当前行情判**盘中**异动"的唯一判据，与"今天开不开市"
    （`is_hk_trading_day`）是两件事：

    · 半日市（平安夜/除夕，`HK_HALF_DAYS`）**12:00 就收盘** ——
      `is_hk_trading_day` 仍返回 True，但 12:00 之后行情定格在收盘价。
      拿它判 hstech 三态 / 指数 3σ，就是把 12:00 的事实盖上下午的
      触发时刻推给读者（与盘前闸门 [[market-watch-hk-preopen-gate]]
      同型，只是另一端）。`[读码]` 2026-11-05：detect / collect.evaluate
      两处 / alert.check_index 原先只判"今天开不开市"，半日市下午
      三个闸门全开。
    · 正常交易日 16:00 收盘。analyze/collect 的窗口 15:05 前就停了，
      这一支只是把语义写全 —— 正常日行为零变化。
    · 午休（正常日 12:00~13:00）**仍算开启**：价格只是暂停更新，
      13:00 恢复交易，事件判定不打断；与既有行为一致。

    ⚠️ 展示侧**不受**本判据影响：行情照常保留（`_is_ts_stale` 对半日市
    下午有时间戳豁免），只由 `hk_half_day_closed()` 换口径标注。
    """
    now = now or datetime.datetime.now()
    d = now.date()
    if not is_hk_trading_day(d):
        return False
    hm = now.hour * 60 + now.minute
    _close = 12 * 60 if d.isoformat() in HK_HALF_DAYS else 16 * 60
    return 9 * 60 + 30 <= hm < _close


def hk_half_day_closed(now=None):
    """今天是港股半日市且已到 12:00 收盘（之后行情定格为当日收盘价）。

    只用于**展示口径**（推送/兜底模板给港股段加「已收盘」标注）；
    "能不能判盘中异动"请用 `hk_session_open()`。
    """
    now = now or datetime.datetime.now()
    return (now.date().isoformat() in HK_HALF_DAYS
            and now.hour * 60 + now.minute >= 12 * 60)


def in_session(now=None):
    now = now or datetime.datetime.now()
    hm = now.hour*60 + now.minute
    a, b = TH["session"]
    return a <= hm <= b

def in_guard(now=None):
    """是否处于不告警的保护时段"""
    now = now or datetime.datetime.now()
    hm = now.hour*60 + now.minute
    for k in ("guard_open","guard_mid","guard_close"):
        a, b = TH[k]
        if a <= hm < b: return True
    return False

def hstech_up_threshold(d=None):
    """恒生科技上方触发线。优先读 sectors.json（改配置即时生效），
    再按日期取当日专用值，最后回退 TH。"""
    d = d or datetime.date.today()
    c = _thresholds_cfg()
    # 日期专用覆盖：`hstech_up_MMDD`（如 hstech_up_0922）。
    #
    # ⚠️ 原先这里硬编码 `if d.isoformat() == "2026-09-22"` —— 只有一个日期
    # 能命中，而 sectors.json 的注释却写「将来照此格式加键即可，无需改代码」。
    # 实测：加 hstech_up_0925 后调用（模拟 9/25）返回的仍是通用值 4450，
    # **新键根本不会被读到** —— 注释与实现不符，会误导使用者以为改配置就行。
    # 改为按当前日期动态拼键，让那套机制真正通用。
    key = f"hstech_up_{d.strftime('%m%d')}"
    v = c.get(key)
    if isnum(v): return v
    v = c.get("hstech_up")
    if isnum(v): return v
    # ⚠️ 必须**保证返回数值**。原先末行写 `TH.get(key, TH.get("hstech_up"))`
    # —— 两个键都缺时返回 None，而调用方是**裸比较**：
    #     collect.evaluate:  if v["f2"] >= hstech_up_threshold(now.date())
    #     analyze.detect:    v2 >= th
    # None 参与比较直接 TypeError，冒到 main() 的兜底 except ->
    # **整轮采集记 error、pending.json 完全不更新**。
    # 对照同函数的 hstech_down 走的是 threshold(k, 3781)（有字面量兜底），
    # 两条相邻判定用了两套标准 —— 这里补齐同样的兜底。
    # ⚠️ 末行兜底不在这里写死数值，改引模块级常量 `_HSTECH_UP_LAST_RESORT`
    # （原先硬编码 `return 4300.0`，与 TH / 配置各自为政、必然漂移）。
    _fallback = TH.get(key)
    if isnum(_fallback): return _fallback
    _fallback = TH.get("hstech_up")
    if isnum(_fallback): return _fallback
    log(f"恒生科技上方触发线配置缺失（{key} / hstech_up 均无），"
        f"暂用默认 {_HSTECH_UP_LAST_RESORT:g}", "CFG")
    return _HSTECH_UP_LAST_RESORT

# ---------- 板块配置 ----------
_CFG_PATH = p_conf("sectors.json")
_CFG_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}

def config(reload=False):
    """读取 sectors.json（带缓存，文件变更自动重载）"""
    try:
        mt = os.path.getmtime(_CFG_PATH)
        if reload or _CFG_CACHE["data"] is None or mt > _CFG_CACHE["ts"]:
            _c = _load_json(_CFG_PATH, {})
            # ⚠️ 2026-11-05（P1）：顶层形状容错。sectors.json 顶层被误写成
            # 数组/标量（整份文件替换事故）时，原先 config() 原样返回 list，
            # 下游每一处 `.get()` 都 AttributeError —— collect.evaluate()
            # 裸调用链每轮记 error、pending.json 全天停更，而 `_thresholds_cfg`
            # 的**段级**容错只在顶层是 dict 时才可达。与那条同源，这里补顶层：
            # 非法形状记一条 CFG 日志（按日去重），退回空表（全部走默认值）。
            if not isinstance(_c, dict):
                _daily_log_once(
                    "cfg", "sectors-top-shape",
                    f"sectors.json 顶层不是字典（{type(_c).__name__}），"
                    f"已忽略，全部回退默认值")
                _c = {}
            _CFG_CACHE["data"] = _c
            _CFG_CACHE["ts"] = mt
    except Exception as e:
        log(f"config 读取失败: {e}", "CFG")
        _CFG_CACHE["data"] = _CFG_CACHE["data"] or {}
    return _CFG_CACHE["data"]

def _has_data(d, key=None):
    """东财响应是否"有货"：d 是 dict 且 d["data"] 是 dict（且可选的 key 存在）。

    ⚠️ 返回类型标注成 `dict | None` 而不是 bool，是**为了让调用方不再重复
    下标**。原先写 `if _has_data(d, "diff"): ... d["data"]["diff"] ...` ——
    那个 `d["data"]` 在类型检查器眼里仍是"可能是 None 的下标"
    （实测 6 条 reportOptionalSubscript），而它恰恰是**运行时真正会炸的那一步**：
    `_has_data` 证明了 d 是 dict、d["data"] 是 dict，但调用方重取时又退回到
    未收窄的状态，将来谁把 _has_data 改成别的语义，这 6 处会一起失效。
    返回内层 dict 后，调用方拿到的就是**已经收窄过**的对象，天然不会漏。

    ⚠️ 有一处**行为变化**，已核实影响面：`{"data": {}}`（空的内层 dict）
    旧版判为"有货"（返回字面量 True），新版判为"无货"（返回空 dict，假值）。
    带 key 的调用点（trend/clist/clist_available/kline_stats 共 5 处）
    **无差异** —— 它们本来就要求 inner.get(key) 为真。不带 key 的只有
    feeds.health 一处，而它对 `data: {}` 判"不健康"比判"健康"更准确：
    空 data 就是没有取到数据。故这个变化是修正而非回归。

    ⚠️ 这个函数存在的唯一理由是 `d and d.get("data") and d["data"].get(...)`
    这个惯用法**本身不安全**：`d` 不是 dict 时（主机返回 JSON 数组 / 裸字符串 /
    数字，或 _curl 解析出意外类型）`d.get` 直接 AttributeError。
    实测（2026-09-26）8 种形状里 6 种抛异常，覆盖 trend / clist /
    clist_available / kline / news 五条取数路径 —— 全部是行情主链路。

    后果分两级：
      · 在 try 内的（如 hot.kline_stats）被吞成"这一项没有数据"；
      · 不在 try 内的（trend / clist / clist_available）异常直接冒到
        build_brief 或 analyze.run，**整轮简报或整轮推送判定失效**。
    而这类形状异常并非臆测：主机故障页、限流页、CDN 返回的 HTML 片段
    都会让 json 解析出非 dict 的顶层。

    注意 `not d` 的短路只挡住 None/空值，**挡不住类型错** —— 与
    state.json 那个 setdefault 的坑是同一类（只判"有没有"，不判"是不是"）。
    """
    if not isinstance(d, dict):
        return None
    inner = d.get("data")
    if not isinstance(inner, dict):
        return None
    if key is not None and not inner.get(key):
        return None
    return inner


def _sid(code):
    """补板块 secid 前缀，**幂等**。

    sectors.json 里两种写法历史上都出现过（裸短码 BK1036 / 完整 90.BK1036），
    无条件拼 90. 会得到 90.90.BK1036 —— 东财不认，整批取数静默失败。
    这里统一处理，两种写法都能正确工作。
    """
    return code if "." in code else f"90.{code}"

# ⚠️ sectors.json 是**用户可编辑**的文件（其 _说明 明写"改此文件即时生效"），
# 而下面这些访问器原先一律用裸下标 x["code"] / x["name"]。手工编辑时漏写一个
# 字段，KeyError 就会从**任意**调用点抛出 —— 实测：给 watch 加一项只写 code、
# 不写 name，当时的 names_of()（2026-10-09 查明零调用已删）立刻 KeyError。
# 而 sectors.json 的容错要求比代码高得多：
# 改错一个字段不该让整个盯盘系统瘫掉，应该跳过那一项、记一条日志、继续跑。
# 统一的取值口径：缺 code/key 的项直接跳过（没它无法定位标的），
# 缺 name 的项保留但名字退化成代码本身（仍能监控，只是显示得难看）。
def _cfg_items(*sections, cfg=None):
    """按顺序取配置里的若干段落，逐项过滤掉结构不完整的元素。

    cfg 用于传入已经取好的那一份配置（2026-11-27）。config() 按 mtime
    重载，两次调用之间文件一变就会拿到不同版本：调用方若先读名单、再读
    阈值，两样可能来自不同版本的 sectors.json。需要"同一轮用同一份配置"
    时，先 config() 一次再把结果传进来。
    """
    c = config() if cfg is None else cfg
    out = []
    for _seg in sections:
        _lst = c.get(_seg)
        if not isinstance(_lst, list):
            if _lst is not None:
                log(f"配置段 {_seg!r} 不是列表（{type(_lst).__name__}），已忽略", "CFG")
            continue
        for _i in _lst:
            if not isinstance(_i, dict):
                log(f"配置段 {_seg!r} 中有非字典项（{type(_i).__name__}），已跳过", "CFG")
                continue
            out.append((_seg, _i))
    return out

def _cfg_id(item, *keys):
    """取标的标识（code/key 任一）。全缺则返回 None（调用方跳过）。"""
    for _k in keys:
        _v = item.get(_k)
        if isinstance(_v, str) and _v.strip():
            return _v.strip()
    return None

def watch_secids(items=None):
    """固定监控的板块 secid 列表（含 90. 前缀）。

    ⚠️ `items` 用于传入**已经读过的那一份**配置条目（Codex 2026-11-27 P2）。
    原先 collect 里 `watch_secids()`（决定请求什么）与 `evaluate()` 里的
    `_cfg_items("watch")`（决定判哪些异动）是**两次独立读盘**。
    取数期间热更新 `sectors.json` 时，两次读会拿到不同名单：分母按旧名单
    算出 12/12「完整」，而异动判断按新名单 —— 新增的板块全部因为没行情
    被跳过，面板却显示一切正常。把同一份条目传进去即可消除这个窗口。
    """
    _src = _cfg_items("watch") if items is None else items
    return [_sid(_c) for _seg, x in _src
            if (_c := _cfg_id(x, "code"))]

def index_secids():
    return [_c for _seg, x in _cfg_items("index")
            if (_c := _cfg_id(x, "code", "key"))]

def hk_secids():
    return [_c for _seg, x in _cfg_items("hk_stocks")
            if (_c := _cfg_id(x, "code", "key"))]

def _thresholds_cfg(cfg=None) -> dict:
    """sectors.json 的 thresholds 段，**形状容错**。

    ⚠️ 2026-10-08 数据契约审查实测：`"thresholds": []`（一个笔误）时
    原先的 `config().get("thresholds", {}).get(key)` 抛
    `AttributeError: 'list' object has no attribute 'get'` —— 发生在
    `collect.evaluate()` 的裸调用链里 -> **每轮采集记 error、
    pending.json 全天停更**。与 sectors.json 的既有契约
    （`_cfg_items` 注释："改错一个字段不该让整个盯盘系统瘫掉"）直接冲突。
    非法形状记一条 CFG 日志（每次进程首次读到才记，避免刷屏），退回空表。
    """
    _c = (config() if cfg is None else cfg).get("thresholds")
    if isinstance(_c, dict):
        return _c
    if _c is not None:
        _daily_log_once("cfg", "thresholds-shape",
                        f"sectors.json 的 thresholds 不是字典"
                        f"（{type(_c).__name__}），已忽略，全部回退默认值")
    return {}


def threshold(key: str, default: float | None = None, cfg=None) -> float:
    """读阈值（优先 sectors.json，其次 marketlib.TH）。

    ⚠️ 返回类型标注成 float 而非 `float | None`，依据是**调用约定**：
    实际调用点**全部**传了 default（已核：正则扫出的 16 处
    `threshold("k", <字面量>)` 覆盖了库里用到的全部 8 个键）。
    返回 None 只会在"键既不在 sectors.json 又不在 TH 且调用方没给默认值"
    时发生 —— 那种写法在库里不存在。

    ⚠️ 不要说"TH 里每个键都有字面默认值兜底" —— 那**不成立**。
    实测（2026-09-28）：`watch_fund_pct`、`market_fund_in`、
    `market_fund_out`、`market_fund_pct` 这 4 个键**不在 TH 里**，
    只在 sectors.json 里（market_* 那 3 个连 sectors.json 都没有）。
    它们的兜底**完全靠调用点传的 default**。好在：
      · selfcheck 的 [阈值默认值一致性] 按 `threshold("k", <字面量>)`
        正则扫出 16 处，**完整覆盖**库里用到的 8 个键，所以漂移会被发现；
      · 库内**没有**不带 default 的调用
        （`grep -rn 'threshold("[a-z_0-9]*")'` 在非 selfcheck 文件里为 0 条）。
    这条区别有实际意义：若哪天给这些键加一个不带 default 的调用点，
    threshold() 会静默返回 **0.0** —— 对 `market_fund_out`（缺省 -1000）
    这种"越负越触发"的阈值，0.0 会让判定**全部失效**。

    标注成 float 而不是 `float | None` 不是掩盖问题：`float | None` 会让
    下游每一个 `threshold(...)*1e8` / `abs(f62) < threshold(...)` 都被报成
    "可能对 None 做运算"（实测 3 条 reportOperatorIssue / reportOptionalOperand），
    把真信号淹在假警报里。真出现 None 的情况由 selfcheck 拦截。
    """
    v = _thresholds_cfg(cfg).get(key)
    if isnum(v): return v
    if v is not None:
        # 形状容错（2026-10-08 数据契约审查）：原先 `if v is not None: return v`
        # 会把带引号的 `"8.0"` 原样返回，下游 `abs(f62) < "8.0"` 直接 TypeError
        # -> 每轮采集记 error、pending.json 全天停更。非法值记痕后回退默认。
        log(f"阈值 {key!r} 的值不是数值（{v!r}），已忽略并回退默认", "CFG")
    _t = TH.get(key, default)
    if _t is None:
        # 兜底：真的两个来源都没有且调用方没给默认值。记一条痕并给 0，
        # 而不是把 None 漏出去让下游在**很远的运算符处**炸掉。
        log(f"阈值 {key!r} 既不在 sectors.json 也不在 TH，且未给默认值，暂用 0", "CFG")
        return 0.0
    return _t


# 指数 σ 表：secid -> (名称, 静态σ)。放在 marketlib 而非 alert，
# 因为**两条通道都要用**（见 idx_thresholds）。alert 与 collect 都 import
# marketlib，反过来不行 —— 下移才能共享同一份真值。
#
# 静态值取自近 250 日实测，用途是 EWMA 的**下限保护**。
# ⚠️ 覆盖面**必须与 sectors.json 的 index 一致**。
# alert.index_quotes() 按本表的 keys 拼请求，所以表里有、index 里没有的指数
# 会**被请求、被判异动、被推送到群**，而 collect 从不请求它 —— 快照通道
# 不记，面板上看不到这条告警（与"推送/快照阈值分叉"是同一类缺陷）。
# 原先这里有 "0.399001"(深证成指) 与 "1.000905"(中证500)，两项都不在
# index 里 —— 实测深证成指 -5% 会被 alert 命中并推送。已删除。
# 将来要启用：往 sectors.json 的 index 加一条，**同时**在此加回 σ 值，
# selfcheck 的 [指数阈值同源] 会检查两边一致。
STATIC_SIGMA = {
    "1.000001": ("上证指数", 0.90), "1.000300": ("沪深300", 1.11),
    "0.399006": ("创业板指", 2.14), "1.000688": ("科创50", 2.61),
    "100.HSI":  ("恒生指数", 1.18), "124.HSTECH": ("恒生科技", 1.77),
}
# 下限系数：thr = max(3σ_dyn, 3σ_static*FLOOR)。σ_dyn 很小时把门槛托住，
# 防止"平静期"阈值低到任何微小波动都触发。**它不是给回退路径打折** ——
# 回退时 sig 就是 σ_static，此时 FLOOR 项恒小于主项，从不生效。
SIGMA_FLOOR = 0.7


def idx_thresholds():
    """指数异动阈值：{secid: (名称, 阈值%)}。

    ⚠️ **唯一真值**。原先 collect.IDX3S（固定 3σ 表）与 alert.check_index
    （动态 EWMA 3σ）各算一套，两条通道对同一指数用**不同门槛**，且方向是反的：
      指数      推送门槛(alert)  快照门槛(collect)
      上证指数     2.25%          2.70%
      恒生科技     3.94%          5.30%
    于是 [2.25%, 2.70%) 这个区间里：**推送到群了，但快照不记** ——
    面板事件区看不到这条异动，读者无从回看"当时为什么推"。
    实测（生产 daily.json 的 σ）：上证 -2.40% 会推送到群，快照不记。
    语义上快照是免费记录、推送是昂贵打断，快照门槛理应 <= 推送门槛，
    让"推过的"必定留下记录。

    这里统一到 alert 的动态口径（EWMA σ，自适应波动变化），
    σ 直接读 dcache（alert 早已在算并落盘），**不增加任何请求**。
    """
    out = {}
    for sid, (nm, s_sig) in STATIC_SIGMA.items():
        es = dcache_get(f"sigma:{sid}")
        if not isnum(es) or not (0.3 < es < 6):
            es = s_sig
        out[sid] = (nm, max(3.0 * es, 3.0 * s_sig * SIGMA_FLOOR))
    return out

def algo_top():
    return config().get("algo_top", 5)




# ---------- 慢变量磁盘缓存 ----------
# launchd 每 5 分钟起新进程，进程内缓存全部失效。慢变量（波动率、成分股、
# K线基线等）按 (键, 日期) 落盘，跨进程复用，显著降低请求量与风控风险。
# CACHE_DIR 已由文件头部的 `from paths import ...` 提供，此处不再重复定义
DCACHE_FILE = os.path.join(CACHE_DIR, "daily.json")

def dcache_get(key, day=None):
    """取当日缓存值。未命中返回 None。"""
    day = day or datetime.date.today().isoformat()
    try:
        d = _load_json(DCACHE_FILE, {})
        if d.get("date") != day: return None
        return d.get("kv", {}).get(key)
    except Exception:
        return None

def dcache_set(key, val, day=None):
    """写当日缓存值（原子替换）。**整体在文件锁内**。

    ⚠️ 原实现是"读 -> 改 -> 写"三步无锁。`_atomic_write_json` 只保证
    **单次写入**不产生半截文件，不保证这三步之间没有别的进程插进来。
    daily.json 被 collect / analyze / hot **三个进程**共享（存 sigma、levels、
    日K、失败记忆），launchd 每 5 分钟同时拉起 collect 与 analyze，
    盘中最坏情况是同一毫秒都在写。实测（16 进程同步起跑，5 次试验）
    每次丢 2~8 个更新。
    对比 `RateLimiter._reserve()` 用的是 fcntl.flock + 锁内读-判-写 ——
    同一份代码里两套标准。

    另外：`_load_json` 解析失败返回 {}，`d.get("date")` 得 None != today，
    于是 kv = {} —— **整个当日的 sigma/levels/日K 缓存被一份新键覆盖掉**，
    且没有任何日志。实测：半截 daily.json -> 原有 kv 全部丢失。
    锁 + 损坏检测一起解决。
    """
    day = day or datetime.date.today().isoformat()
    try:
        with _open_lockfile(DCACHE_FILE + ".lock") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            try:
                # 损坏检测：文件存在且非空但解析失败 -> 明确告警，
                # 不要把"解析失败"和"首次创建"混为一谈（后者才是正常空值）。
                raw_ok = True
                if os.path.exists(DCACHE_FILE) and os.path.getsize(DCACHE_FILE) > 0:
                    try:
                        _probe = _load_json(DCACHE_FILE, None)
                        raw_ok = isinstance(_probe, dict)
                    except Exception:
                        raw_ok = False
                d = _load_json(DCACHE_FILE, {})
                if not isinstance(d, dict):
                    # ⚠️ 2026-11-05（P2）：文件内容是**合法 JSON 但非对象**
                    # （数组/字符串/数字）时，`d.get("date")` 直接
                    # AttributeError，被外层 except 静默吞掉 —— 本轮缓存
                    # 既不读也不写、没有任何日志，表现成"sigma 怎么算都是
                    # 静态值"。上层 raw_ok 只判有没有损坏，没管这里。
                    log(f"daily.json 顶层不是对象（{type(d).__name__}），"
                        f"按空缓存重建", "FEED")
                    d = {}
                if not raw_ok:
                    log("daily.json 解析失败（可能被写坏），本轮重建缓存", "FEED")
                kv = d.get("kv", {}) if d.get("date") == day else {}
                if not isinstance(kv, dict): kv = {}
                kv[key] = val
                _atomic_write_json(DCACHE_FILE, {"date": day, "kv": kv})
            finally:
                try: fcntl.flock(lk, fcntl.LOCK_UN)
                except Exception: pass
    except Exception:
        pass

# ---------- 盘中历史（由 collect.py 写入，供 analyze.py 看"变化"）----------
PENDING = p_state("pending.json")

# ⚠️🌗 hist 新鲜度上界（2026-10-30 补，P0）。见 read_history 头部长注释 ——
# hist 本身只判"当日有"，"还算不算现价"由渲染层用本常量判。
# 取 360s 不是拍脑袋：它与 `analyze._quotes_from_snapshot(max_age_s=360)`
# **必须是同一个数** —— 两者读的是同一份 `pending.json`、取自同一轮 collect，
# 若复用闸门认为"超过 6 分钟就不算当前价"，那从同一文件读出的 hist 更不
# 该被叫作「现」。生产实据（10-30）：14:49 配额耗尽 → hist 停在 14:44，
# 15:04「收盘定局」把 20 分钟前的 chg 当现价播。
HIST_MAX_AGE = 360.0


def _hist_stale_verdict(h, now=None, max_age_s=None):
    """判定 hist 的最后一帧对"当下"是否仍可称作实时。

    返回 (verdict, last_time, age_min)：
      verdict ∈ {"empty","live","stale"}；last_time 为末帧 "HH:MM" 或 None；
      age_min 为末帧距今分钟数（empty 时 0.0）。

    · 空序列 / 无可用 time → "empty"（该段本就静默消失，无错可标）
    · 末帧距今 <= max_age_s → "live"
    · 其余 → "stale"（含**未来时刻**：时钟回拨或手工编辑。把未发生的值
      当"现价"是比陈旧更严重的方向，一律按 stale —— 同
      [[market-watch-cross-scope-local-and-clock-mix-p0]] 的守时态）

    `now` / `max_age_s` 可注入（沙箱与构造值测试用），缺省为真实时钟与
    `HIST_MAX_AGE`。只判分钟粒度：hist 的 time 是 "HH:MM"，与 collect 写
    快照用的是同一个 `now`，精度足够支撑 6 分钟级阈值。
    """
    try:
        if max_age_s is None:
            max_age_s = float(HIST_MAX_AGE)
        if not h:
            return ("empty", None, 0.0)
        _times = [x.get("time") for x in h
                  if isinstance(x, dict) and isinstance(x.get("time"), str)
                  and ":" in x["time"]]
        if not _times:
            return ("empty", None, 0.0)
        _last_t = max(_times)              # "HH:MM" 字典序即时间序
        try:
            _h, _m = _last_t.split(":")[:2]
            _own_last = int(_h) * 60 + int(_m)
        except (ValueError, IndexError):
            return ("empty", None, 0.0)
        _now = now if isinstance(now, datetime.datetime) else datetime.datetime.now()
        _own_now = _now.hour * 60 + _now.minute
        _diff = _own_now - _own_last
        if _diff < 0:
            return ("stale", _last_t, 0.0)      # 未来时刻
        # ⚠⚠ 2026-11-10（Codex P3）：**不能丢掉当前秒**。
        # `HIST_MAX_AGE` 是“秒”级阈值，而上面只拿到分钟整数 ——
        # `[实测]` 10:00 的帧在 10:06:00 与 10:06:59 都算 (6.0 分, live)，
        # 但 6×60=360 <= 360 恰好卡在边界上：后者实际已经 419s、应判 stale。
        # 影响：面板把早已停更的快照响应成“实时”，差值小但方向是“把陈旧当新鲜”。
        _now_s = _now.hour * 3600 + _now.minute * 60 + _now.second
        _last_s = _own_last * 60
        _age_s = float(max(0, _now_s - _last_s))
        _age_min = _age_s / 60.0
        if _age_s <= max_age_s + 1:
            return ("live", _last_t, _age_min)
        return ("stale", _last_t, _age_min)
    except Exception:
        return ("empty", None, 0.0)


def read_history():
    """读取当日盘中快照序列。返回 [{"time":"HH:MM","idx":{...},"sec":{...}}, ...]

    collect.py 每 SCHED_INTERVAL（当前 5 分钟）追加一条，保留最近 24 条，
    即约 2 小时的窗口。用于让 AI 写"变化"
    （如"腾讯涨幅从 +5% 收窄到 +2.8%"），而不是每轮重复描述同一静态状态。

    ⚠️ 条数与 collect.SCHED_INTERVAL、collect 里 `hist[-N:]` 的 N 三处必须
    同步改 —— 窗口时长 = N × SCHED_INTERVAL，是下游【盘中变化】段参照点
    可追溯范围的**上界**。

    ⚠️🌗 本函数**故意不做新鲜度判定**（2026-10-30 定案）：它只回答"当日有
    哪些快照"，"这些快照还算不算现价"由**渲染层**判 —— `analyze.build_brief`
    的【盘中变化】段用 `_hist_stale_verdict()` 判，陈旧时把「现」改成
    「末帧」并显式警告。理由：在这里返回 [] 会让该段**静默消失**（读者
    分不清"今天没波动"和"数据停了"），而本文件已确立的约定是"缺了要说"
    （同 `levels()` 拿不到时逐行标「为上一交易日收盘，非现价」）。
    生产实证见 [[market-watch-close-round-stale-hist]]。
    """
    try:
        d = _load_json(PENDING, {})
        if d.get("date") != datetime.date.today().isoformat():
            return []
        h = d.get("hist", [])
        if not isinstance(h, list): return []
        # 只保留形状正确的快照（dict 且有 time）。外部写坏一条不该毁掉整轮报告
        return [x for x in h if isinstance(x, dict) and "time" in x]
    except Exception:
        return []

def changes(hist, codes):
    """把快照序列换算成"变化"。codes: {代码: 名称}。

    返回 [(名称, 最新值, 首值, 较开盘变化, 较上一快照变化), ...]
    按 |较开盘变化| 降序。
    """
    if not hist or len(hist) < 2: return []
    first, last = hist[0], hist[-1]
    prev = hist[-2]
    out = []
    for c, nm in codes.items():
        def _get(snap, field="chg"):
            # 逐层 isinstance 守卫：快照文件可能被外部写坏（半截、结构不对、
            # 手工编辑）。曾经这里直接 snap.get(...) 抛 AttributeError，
            # 一路炸到 run() 顶层，整轮报告全丢且 inflight 泄漏。
            if not isinstance(snap, dict): return None
            for grp in ("sec", "idx"):
                g = snap.get(grp)
                if not isinstance(g, dict): continue
                v = g.get(c)
                if isnum(v): return v                              # 旧格式：裸数值
                if isinstance(v, dict):                            # 新格式：{chg, f62}
                    x = v.get(field)
                    if isnum(x): return x
            return None
        v0, v1, vp = _get(first), _get(last), _get(prev)
        if v1 is None or v0 is None: continue
        out.append((nm, v1, v0, v1 - v0, (v1 - vp) if vp is not None else 0.0))
    out.sort(key=lambda x: -abs(x[3]))
    return out

# ---------- 隔夜外盘（盘前用）----------
# 注：东财的美股/港股字段实测有陈旧数据（HSI 报 25737.6 而真实 25087.75），
# 故美股一律走腾讯，用 现价/昨收 自算涨跌幅。
#
# 标的选取依据（2026-09-30 定）：
#   · usSMH 半导体 —— 四个 watch 板块（半导体/存储/CPO/印制电路板）的共同源头
#   · usEWJ/usEWY/usVGK —— 亚太与欧洲，A股开盘前最后一段外盘信息
#   · usGLD/usSLV/usUSO —— 商品，对应组合考虑过的黄金配置
# ⚠️ VIX **不在这里**（2026-11-03 移出）：腾讯的 `usVIX` 是**冻结占位值**
#    （时间戳恒停在 2026-09-15、涨跌幅恒 0.00%），陈旧闸门每天丢弃它，
#    等于白解析一遍。改用新浪 `znb_VIX`（活的现货，见 `_ov_sina_vix`）。
# ⚠️ 不要用 usCNH / usCNY 当汇率 —— 实测是 **Cnh Industrial** 与
#    **Market Vectors** 两只股票（13.06 / 44.25），推出去是完全错误的数字。
#    离岸人民币走 _fx_cnh()（新浪外汇）。
OVERSEAS = [
    ("usDJI",  "道琼斯"),
    ("usIXIC", "纳斯达克"),
    ("usINX",  "标普500"),
    ("usSMH",  "费城半导体"),
    ("usEWJ",  "日经(EWJ)"),
    ("usEWY",  "韩国(EWY)"),
    ("usVGK",  "欧洲(VGK)"),
    ("usKWEB", "中概互联(KWEB)"),
    ("usFXI",  "中国大盘(FXI)"),
    ("usGLD",  "黄金(GLD)"),
    ("usSLV",  "白银(SLV)"),
    ("usUSO",  "原油(USO)"),
]

# 隔夜段的单源超时（秒）。三个源并发取，整体耗时≈最慢的那个。
# 实测：腾讯 0.10s / 东财 0.12s / 新浪 0.38s（最慢一次 1.18s）。
# 取 8s 是给"网络抖动"留量 —— 这是盘前简报，宁可少一个数字也不能拖慢整轮。
_OV_TIMEOUT = 8
# 隔夜行情的**陈旧阈值**（小时）。见 `_ov_tencent` 的 docstring：
# 腾讯对**部分**代码会返回冻结占位值（`usVIX` 曾冻结在 2026-09-15，现已移出
# OVERSEAS 名单），不校验就每天推一样的数字。取 96h（4 天）：跨周末 + 一个
# 假期仍有余量，而任何"停在几周前"的源都会被拦下。`_sina_vix_row` 复用同
# 一思路（按**日期**判，非当天即丢）。
_OV_STALE_H = 96

def _ov_tencent():
    """腾讯行情：指数/半导体/亚太/中概/商品/波动率。返回 [(名称, 涨跌幅%)]。

    ⚠️⚠️ **必须校验行情时间戳**（2026-10-27 修，P2）：`usVIX` 这个代码在
    腾讯返回的是一个**冻结占位值** —— 活体两次探针均为
    `p[3]=21.67 p[4]=21.67 p[30]="2026-09-15 09:30:00"`，算出来
    `chg = 0.00`。于是盘前简报**每天**都写「VIX波动率 +0.00%」，读者会
    理解成"波动率没变"，实际是源根本没更新。
    `[实测]` history/pushes.jsonl 里 2026-10-09 / 10-21 / 10-27 三条
    盘前简报全是 `VIX波动率 +0.00%`。
    同文件 `quotes()` 末尾早有 `_is_ts_stale` 闸门，隔夜这条通道没有。
    判据：`p[30]` 是行情时间，超过 `_OV_STALE_H` 小时的条目**直接丢弃**
    （宁可少一行数字，也不能把三个月前的价格当今天的涨跌幅推给读者）。
    """
    codes = ",".join(c for c, _ in OVERSEAS)
    try:
        raw = subprocess.run(["curl","-s","-m",str(_OV_TIMEOUT),
                              f"https://qt.gtimg.cn/q={codes}"],
                             capture_output=True, timeout=_OV_TIMEOUT+2
                             ).stdout.decode("gbk","ignore")
    except Exception:
        return []
    got = {}
    for line in raw.split("\n"):
        if "=" not in line: continue
        key = line.split("=")[0].replace("v_", "").strip()   # usDJI / usKWEB
        p = line.split("=",1)[1].strip().rstrip(";").strip('"').split("~")
        if len(p) < 6: continue
        # 时间戳新鲜度（见 docstring）：解析失败**不**因此丢弃
        # （有些品种该字段可能为空，那种情况维持原行为），
        # 只有"解析成功且确实过旧"才丢。
        if len(p) > 30:
            try:
                _ts = datetime.datetime.strptime(p[30].strip(),
                                                 "%Y-%m-%d %H:%M:%S")
                _age_h = (datetime.datetime.now() - _ts).total_seconds() / 3600
                if _age_h > _OV_STALE_H or _age_h < -1:
                    # ⚠️ 2026-11-06（P1-3）：未来时间戳同样不能信
                    log(f"隔夜行情 {key} 时间戳过旧/未来（{p[30]}，"
                        f"{_age_h:.0f}h）—— 丢弃该条，"
                        f"不把陈旧或错位价格当今日涨跌幅", "FEED")
                    continue
            except (ValueError, IndexError):
                pass
        try:
            px = float(p[3]); prev = float(p[4])
            # ⚠️ 2026-11-06（P1-4）：float("nan")/float("inf") 解析成功，
            # 旧判据 `prev > 0` 对 inf 成立、对 nan 为 False 但 px 仍可能是
            # nan → 结果 nan 渲染成「+nan%」且过 safe()。统一走 isnum()。
            if not isnum(px) or not isnum(prev) or prev <= 0: continue
            _chg = (px/prev - 1) * 100
            if not isnum(_chg) or abs(_chg) > 100: continue
            got[key] = _chg
        except (ValueError, IndexError):
            continue
    out = []
    for code, name in OVERSEAS:
        if code in got: out.append((name, got[code]))
    return out

def _ov_treasury():
    """东财数据中心：美债 2/10/30Y + 中债 10Y。返回 [(名称, 收益率%)]。

    ⚠️ 这里返回的是**收益率水平**不是涨跌幅 —— 与其余各源语义不同，
    故名称里带「收益率」字样，由 _ov_line() 分别处理。
    数据源同 akshare 的 bond_zh_us_rate（实测东财与美财政部官方 CSV
    逐位一致：9/29 10Y=5.26 30Y=5.59 2Y=4.89），且额外白送中债。
    """
    u = ("https://datacenter.eastmoney.com/api/data/get"
         "?type=RPTA_WEB_TREASURYYIELD&sty=ALL&st=SOLAR_DATE&sr=-1"
         "&token=894050c76af8597a853f5b408b759f5d&p=1&ps=2&pageNo=1&pageNum=1")  # ggignore
    try:
        raw = subprocess.run(["curl","-s","-m",str(_OV_TIMEOUT),"-A",UA,
                              "-H","Referer: https://data.eastmoney.com/",u],
                             capture_output=True, timeout=_OV_TIMEOUT+2
                             ).stdout.decode("utf-8","ignore")
        rows = (json.loads(raw).get("result") or {}).get("data") or []
    except Exception:
        return []
    if not rows: return []
    # 取**最新一条有美债值的**（当日数据偶尔尚未落库，实测 9/25 中债为空）
    for r in rows:
        v10 = r.get("EMG00001310")
        if not isnum(v10): continue
        # ⚠⚠ 2026-11-10（Codex P2）：**新鲜度闸门**，与 `_ov_tencent` / `_sina_vix_row`
        # 对齐。原来只取“最新一条有值的行”，不看 `SOLAR_DATE` ——
        # 而收益率是**水平值**，冻结几周也“看着正常”（不像涨跌幅那样
        # 一眼能看出不对）。东财数据中心停更时，这一段会默默推旧数。
        _sd = r.get("SOLAR_DATE")
        if _sd:
            try:
                _st = _ts_parse(str(_sd)[:19])
                if _st is not None:
                    _ah = (datetime.datetime.now() - _st).total_seconds() / 3600.0
                    if _ah > _OV_STALE_H or _ah < -1:
                        log(f"美债收益率数据陈旧（{_sd}，"
                            f"{_ah:.0f}h）—— 本轮丢弃", "FEED")
                        continue
            except Exception:
                pass
        out = []
        # ⚠️ 标签**不能带「收益率」三字** —— 它在 BANNED 里（第 27 条，
        # 防的是"个人收益率"泄漏）。实测 `safe("美债10Y收益率 5.26%")`
        # 返回 (False,'收益率')，整段隔夜数据会被拦掉。
        # 改用「美债10年期」这种等价写法，实测 safe() 通过。
        for k, nm in (("EMG00001306","美债2年期"), ("EMG00001310","美债10年期"),
                      ("EMG00001312","美债30年期"), ("EMM00166466","中债10年期")):
            v = r.get(k)
            if isnum(v): out.append((f"{nm}利率", float(v)))
        return out
    return []

def _ov_fx():
    """新浪外汇：离岸人民币。返回 [(名称, 涨跌幅%)]。

    字段语义（实测锁定，18 列）：[8]=最新价、[3]=昨收、[11]=[8]-[3]（绝对变动）。
    故涨跌幅 = [11]/[3]*100。不能用 [1] 当昨收 —— 实测 [1] 与 [8] 恒等。
    """
    u = "https://hq.sinajs.cn/list=fx_susdcnh"
    try:
        raw = subprocess.run(["curl","-s","-m",str(_OV_TIMEOUT),"-A",UA,
                              "-H","Referer: https://finance.sina.com.cn/",u],
                             capture_output=True, timeout=_OV_TIMEOUT+2
                             ).stdout.decode("gbk","ignore")
        body = raw.split('="',1)[1].rstrip('";\n')
        f = body.split(",")
        if len(f) < 12: return []
        last = float(f[8]); prev = float(f[3])
        # ⚠️ 2026-11-06（P1-4）：只判 `prev <= 0` 不够 —— 源返回 "nan"/"inf"
        # 时 `float()` 照样解析成功，`last/prev` 得到 nan/inf，
        # 最终渲染成「离岸人民币 +nan%」并被 `safe()` 放行（实测）。
        # 解析边界统一用 `isnum()`（本库唯一的有限数值判据）。
        if not isnum(last) or not isnum(prev) or prev <= 0: return []
        # ⚠⚠ 2026-11-10（Codex P2）：必须校验**行情日期**。
        # `[实测]` 字段布局：[0]=时刻，[8]=最新价，[3]=昨收，**[末列]=2026-11-10**。
        # 原来只算 `last/prev-1`，不看日期 —— 源停更时会把
        # 几周前的汇率当成今天的涨跌幅推出去，而 `_chg` 形态完全正常。
        # 与 `_ov_tencent` / `_ov_treasury` 同一口径：超过 `_OV_STALE_H` 就丢。
        _dt_s = f[-1] if f else ""
        if _dt_s:
            try:
                _dtp = _ts_parse(str(_dt_s)[:19])
                # ⚠⚠ 2026-11-11（审查）：新浪汇率的末列是**纯日期**，
                # 而 `_ts_parse` 只接受三种带时分秒的格式 —— 纯日期返回 None。
                # 于是下面 `if _dtp is not None` 恒为假，**整段陈旧判定是死代码**。
                # `[实测 2026-11-11 08:12]` 真实返回体：
                #   var hq_str_fx_susdcnh="08:12:06,6.6761,...,,离岸人民币,..,2026-11-11"
                #                                                                              ^^^^^^^^^^ 末列
                # 本函数存在的唯一理由就是“防源冻结在几周前”，而判不了就等于没有。
                # 补：纯日期按当日 00:00 算（与 `_ov_treasury` 的 "00:00:00" 同语义）。
                if _dtp is None:
                    _d_only = str(_dt_s).strip()[:10]
                    try:
                        _dtp = datetime.datetime.combine(
                            datetime.date.fromisoformat(_d_only),
                            datetime.time.min)
                    except (ValueError, TypeError):
                        _dtp = None
                if _dtp is not None and "_" not in str(_dt_s):
                    _ah = (datetime.datetime.now() - _dtp).total_seconds() / 3600.0
                    if _ah > _OV_STALE_H or _ah < -1:
                        log(f"离岸人民币行情陈旧（{_dt_s}，"
                            f"{_ah:.0f}h）—— 本轮丢弃", "FEED")
                        return []
            except Exception:
                pass
        _chg = (last/prev - 1) * 100
        if not isnum(_chg) or abs(_chg) > 50: return []
        return [("离岸人民币", _chg)]
    except Exception:
        return []


def _sina_vix_row(body, today=None):
    """解析新浪 `znb_VIX` 响应 → ("VIX波动率", 涨跌幅%) 或 None。

    实测字段（13 列，逗号分隔）：
      [0]名称 [1]最新 [2]涨跌额 **[3]涨跌幅%** [4][5]空 [6]日期 [7]时间
      [8]开 [9]高 [10]低 [11]昨收 [12]标志
    `hq_str_znb_VIX="VIX恐慌指数,21.1400,1.73,8.91,,,2026-11-03,05:15:01,..."`

    ⚠️ **必须校验日期**（同 `_ov_tencent` 那条陈旧闸门的理由）：新浪这个源
    目前是活的（实测 2026-11-03 05:15 给出 21.14/+8.91%），但**不能假设它
    永远活** —— 腾讯的 `usVIX` 就是活了一阵后冻成占位值的先例。若新浪某天
    也冻结，不校验就会把几周前的 VIX 当今日涨跌幅推出去。

    ⚠️ 窗口是 **`_OV_STALE_H`（96h）而不是"必须是今天"**（2026-11-05 修，P1）：
    VIX 是**美股**品种，周五收盘后到周一开盘前、以及美国假期间，最新一条
    报价的日期**不是今天** —— "必须今天"会让每周末/每个美股假日都判 VIX
    缺失，而腾讯那条死源早已移除、新浪是唯一供应方（隔夜段长期没有 VIX
    这个"跌是普跌还是恐慌"的判断维度）。判据与 `_ov_tencent` 的陈旧闸门
    **同源同值**（96h）：既挡住"冻结几周"，又容得下跨周末的正常陈旧。

    纯函数（喂构造响应即可测，见 tests/test_vix_fallback.py）。
    """
    if not isinstance(body, str) or '="' not in body:
        return None
    try:
        inner = body.split('="', 1)[1].rstrip('";\n')
        f = inner.split(",")
        if len(f) < 8:
            return None
        # 日期新鲜度：超过 _OV_STALE_H 小时 → 丢（见 docstring）
        # ⚠️⚠️ 2026-11-06（P1-3 修）：只判「太旧」→ 未来日期 / NaN / 极端值全部放行
        #   · 未来日期（2099-01-01）→ 原判据永远不成立 → 放行 ❌
        #   · NaN / 9999 等 `float()` 能解析的非有限/非合理值 → 放行 ❌
        # 改：检查日期在合理范围内 + 数值是有限正数（VIX 恒 >0）。
        _d = f[6].strip()
        _today_str = today or datetime.date.today().isoformat()
        _dd = datetime.date.fromisoformat(_d)
        _td = datetime.date.fromisoformat(str(_today_str))
        _age = (_td - _dd).days
        if _age < 0 or _age > _OV_STALE_H // 24:
            # 未来日期或超过 4 天：一律丢弃
            return None
        v = float(f[3])
        if not isnum(v) or v <= 0 or v > 200:
            # 非有限值、非正数、或明显不合理（VIX 历史上限约 82.69）
            return None
    except (ValueError, IndexError):
        return None
    return ("VIX波动率", v)


def _ov_sina_vix():
    """新浪 `znb_VIX`：波动率现货指数 → [("VIX波动率", 涨跌幅%)] 或 []。

    ⚠️ 存在的理由（2026-11-03 加）：腾讯的 `usVIX` 是**冻结占位值**，陈旧
    闸门每天丢弃它 → 隔夜段**长期缺失 VIX 这个"跌是普跌还是恐慌"的判断
    维度**，而三源里只有腾讯供 VIX。`[实测]` 新浪 `znb_VIX` 给的是活的
    现货（`VIX恐慌指数,21.1400,1.73,8.91,,,2026-11-03,05:15:01,...`），
    与腾讯死值（恒 21.67/0.00%、时间戳 2026-09-15）形成对照。
    列语义与解析见 `_sina_vix_row`。
    """
    u = "https://hq.sinajs.cn/list=znb_VIX"
    try:
        raw = subprocess.run(["curl", "-s", "-m", str(_OV_TIMEOUT), "-A", UA,
                              "-H", "Referer: https://finance.sina.com.cn/", u],
                             capture_output=True,
                             timeout=_OV_TIMEOUT + 2).stdout.decode(
                                 "gbk", "ignore")
    except Exception:
        return []
    row = _sina_vix_row(raw)
    return [row] if row else []

def _ov_line(out):
    """把隔夜项压成**一行紧凑文本**，供 prompt 用。

    为什么要压：09:25 的 max 是 450 字，而实测该时段正文已到 467/916/529 字
    （历史三条均超限）。逐项 `名称: +x.xx%` 换行会占 13 行 ——
    压成一行可省约 12 行，把空间留给「要闻」「今日关注」。

    收益率项（美债/中债）与涨跌幅项语义不同，分两段输出：
    前者写水平值，后者写百分比变动。
    """
    if not out: return ""
    # ⚠️ 2026-11-06（P1-4，最后一道）：解析层已用 isnum() 拦非有限值，
    # 但这里是**渲染成正文的出口**，再兜一次 —— 上游任何新源忘了校验，
    # `f"{nan:+.2f}%"` 会直接产出「+nan%」并被 safe() 放行（实测）。
    # 丢弃而不是渲染占位符：宁可少一项数字，也不能把 nan 推给读者。
    out = [(n, v) for n, v in out if isnum(v)]
    if not out: return ""
    # 判据用「利率」后缀（见 _ov_treasury 的 BANNED 注释：不能用「收益率」）
    pcts = [(n, v) for n, v in out if not n.endswith("利率")]
    ylds = [(n, v) for n, v in out if n.endswith("利率")]
    segs = []
    if pcts:
        segs.append("、".join(f"{n} {v:+.2f}%" for n, v in pcts))
    if ylds:
        segs.append("、".join(f"{n} {v:.2f}%" for n, v in ylds))
    return "；".join(segs)

# 公开别名：模块内用私有名 _ov_line，但 analyze 按「公开 API 不带下划线」
# 的既有约定导入（同 overseas / quotes / trend）。给一个正式名，
# 免得调用方去 import 私有名。
ov_line = _ov_line

# 隔夜数据的**进程内**短缓存。analyze 一轮里 overseas() 会被调两次
# （build_brief 一次、AI 失败时的兜底模板一次），而它是三源并发网络请求，
# 实测 0.22~0.49s —— 第二次纯属白跑，且结果必然与第一次相同（同一轮内
# 隔夜数据不会变）。
#
# ⚠️ 只做**进程内**缓存，不落盘：analyze 每轮都是新进程（launchd 每 5 分钟
# 拉起一次），所以这个缓存的生命周期恰好就是"一轮"，正是想要的粒度。
# 落盘反而有害 —— 隔夜数据在开盘后会变（美股盘后、次日亚太开盘），
# 跨轮复用会拿到过期值。相关：[[market-watch-proc-local-cache-resets]]
_OV_MEM: list = []          # [时间戳, 结果]；空列表 = 未缓存
_OV_MEM_TTL = 120           # 秒：远大于单轮耗时，又远小于 300s 的轮间隔

def overseas():
    """隔夜外盘。返回 [(名称, 涨跌幅%|收益率%)]，全失败返回空列表。

    三源并发（腾讯/东财/新浪），任一失败不影响其余 —— 各自独立降级。
    实测单源 0.10~0.38s，并发后整体≈最慢的那个；串行最坏会是 3×8=24s，
    而 analyze 轮次 p90 仅 2.5s，故必须并发。
    """
    # 进程内缓存命中：同一轮的第二次调用直接复用（见 _OV_MEM 注释）
    if _OV_MEM and time.time() - _OV_MEM[0] < _OV_MEM_TTL:
        return _OV_MEM[1]

    import threading
    res = {}
    def _run(key, fn):
        try: res[key] = fn()
        except Exception: res[key] = []
    # ⚠️ `vix` 与 `fx` 同为新浪源，但**必须各起一个线程**而不是合并：
    # 合并成一次 curl 会把"VIX 拿不到"与"汇率拿不到"绑成一件事，任一失败
    # 两个维度一起没了 —— 而它们本来就是独立降级的（见 _ov_sina_vix 的注释）。
    ts = [threading.Thread(target=_run, args=(k, f), daemon=True)
          for k, f in (("tc", _ov_tencent), ("tr", _ov_treasury),
                       ("fx", _ov_fx), ("vix", _ov_sina_vix))]
    for t in ts: t.start()
    for t in ts: t.join(timeout=_OV_TIMEOUT + 3)
    out = []
    for k in ("tc", "tr", "fx", "vix"):
        out.extend(res.get(k) or [])
    # ⚠️ 只缓存**非空**结果。全源失败时缓存空列表，会让同一轮内的第二次
    # 调用拿不到"重试机会" —— 而网络抖动正是最需要重试的情形。
    # 空结果不缓存，代价是失败时多跑一次（本来也没数据可省）。
    if out:
        _OV_MEM[:] = [time.time(), out]
    return out


# ---------- 软降级层（财经常用语，误伤代价高于泄漏代价）----------
# 这些词在**市场描述**里是标准用语，却在**持仓描述**里是泄漏：
#   机构维持持有评级 / 北向资金持有该板块比例上升 / 股东持有比例上升
#   ETF 份额增加 / 基金重仓股走强 / 该板块已清库存
# 原先它们在 BANNED 里 -> 整条拦截 -> 实测 8 个正常快讯标题里 **7 个**
# 导致**整条紧急推送丢失**（build_urgent 的输出被 _safe 拦下，
# 而 _strip_fh 只剔除基金公司名，救不回来）。紧急推送是最不该漏的一类。
#
# 故下沉到"软降级"：命中则剔除**含该词的句子**再推，而不是整条丢弃。
# 若剔除后仍残留（说明该词出现在关键句里），才由调用方整条拦截。
SOFT = [
 "持有", "份额", "重仓", "已清", "仓位", "成本", "收益", "盈亏",
 "浮盈", "浮亏", "亏损", "本金", "投入", "落袋", "兑现", "底仓",
 "待提交", "账户",
]

def strip_soft(t):
    """剔除含 SOFT 词的句子（保留其余内容）。与 strip_fund_houses 同构。

    用途：紧急推送降级 —— 快讯标题里的"持有/份额"是财经标准用语，
    整条丢弃会导致真异动漏报（实测 7/8 个正常标题会触发丢失）。
    """
    if not t: return t
    out = []
    for seg in re.split(r"(?<=[。；;！!\n])", t):
        # 用 _hits 而非裸子串：加粗/空格拆断的软词同样要剔句（见 _mask 注释）
        # ⚠️ 判据看的是 `_yield_neutral(seg)`，**落盘的仍是原文 seg**
        # （2026-10-30）：中性化只用于「这一句算不算软词命中」，
        # 直接返中性化文本会把「美债收益率」悄悄改写成「美债利率」——
        # 那是内容篡改，比剔句更难察觉。
        if _hits(_yield_neutral(seg), SOFT): continue
        out.append(seg)
    r = "".join(out).strip()
    return r

def strip_fund_houses(t):
    """剔除含基金公司名的句子（保留其余内容）。

    用于紧急推送降级：快讯标题里出现"广发证券"这类机构名时，
    剔除该句而不是整条丢弃，避免真异动被误废（漏报）。
    """
    if not t: return t
    out = []
    for seg in re.split(r"(?<=[。；;！!\n])", t):
        # 用 _hits 而非裸子串：`"华夏" in "**华夏**全球科技"` 为假，
        # 该句会被漏剔 -> 降级链失效 -> 整条推送丢弃（见 _mask 注释）
        if _hits(seg, FUND_HOUSES): continue
        out.append(seg)
    r = "".join(out).strip()
    return r

# ---------- 群聊安全 ----------
# 基金公司名：这些是财经快讯里的高频机构名（如"广发证券研报"），
# 整条拦截会导致紧急推送被误废（漏报）。改为"剔除含该词的句子"。
FUND_HOUSES = [
 "汇添富","华夏","南方医药","富荣","富国","广发","永赢","东方阿尔法",
]

BANNED = [
 # 用户持仓的基金名（含简称，防绕过）—— 这些必须整条拦截
 "恒生科技ETF联接","华夏全球科技先锋","华夏全球科技","华夏科创",
 "南方医药保健",
 # 基金公司名：同时出现在 FUND_HOUSES 里供"剔除句子"降级。
 # 放在这里是为了兜底 —— 若降级后仍残留（如单独成句），必须拦截。
 "汇添富","富荣","富国","广发","永赢","东方阿尔法","南方基金","华夏基金",
 "港股通互联网","中证传媒","先锋半导体","科技智选","指数增强","全球精选",
 "沪深300指数增强","科创50指数增强","全球科技先锋",
 # 身份/账户
 # ⚠️ 「收益率」已从词表移出，改走 `YIELD_RE` 语境判据（2026-10-30 修）：
 # 债券口径的「美债10年期收益率」是**市场数据**，裸词表分不开两者 ——
 # `[实测]` 2026-10-23 09:31 整条 AI 正文因它被判「AI 输出不可用(收益率)」
 # 退兜底模板；10-08 09:20 另有一次无谓重写。见 YIELD_RE 处的判据说明。
 "我的","你的","本人","账户","成本价","净值","块钱",
 # 仓位状态
 "已无","没有仓","清仓","未持有","空仓","满仓","持仓",
 # ⚠️ 半仓（2026-10-30 补，实测放行）：它是**仓位状态**，与满仓/空仓同族。
 # 繁体形同理（AI 偶尔输出繁体，`減倉`/`倉位` 实测全部放行）。
 "半仓","半倉","清倉","空倉","滿倉","持倉","減倉","減仓","减倉","加倉","建倉",
 "調倉","補倉","平倉","倉位",
 # 计划内部表述
 "减约","计划目标","降至","敞口",
]
# 计划编号。prompt 规则 4 写的是「也不要写"第N周"这类计划内部编号」，
# 措辞是「第N周**这类**」—— 覆盖的是整个「第N<单位>」编号族，不是只有「周」。
# ⚠️ 原模式 `第\s*[0-9一二三]\s*周` 只认「周」（2026-10-11 审查）：
#   「第2天」「第 3 阶段」「第4项」「第2轮」「第2步」**全部漏网**，
#   而它们与「第2周」暴露的是同一件事（发送者有一份带编号的内部计划）。
#   实测：`safe('本轮第2天，注意节奏')` -> 放行。
# 改法：单位改成**枚举**而不是 `周` —— 用枚举而非 `\w+` 是为了不误伤
# 「第二季度」「第3名」这类正常表述（它们是市场语言，不是计划编号）。
# ⚠️ 数字位保留 `[0-9一二三四五六七八九十]`：原先只有 `[0-9一二三]`，
#   「第4周」「第 5 周」都漏 —— 而那正是最可能出现的编号。
# ⚠️ 2026-10-26：「日/天」从单位枚举里**拆出来单判**（修两条生产误拦）。
#   `[10-22 09:19:12] 重写：命中禁用词 '第四日'` ——「科创50 1330~1345 第四日
#   站稳」的「第四日」是市场语言（连续第 4 个交易日），不是计划编号。
#   历史 195 条推送里 `第N<单位>` 只命中过这 1 次且为假阳性、真泄漏 0 次，
#   plan.md 里也没有「第N日/天」的写法 —— 但「日/天」不能直接删：
#   「计划第3日」这类真泄漏仍要拦。
#   判据（实测 11/11 全对）：
#     · 阿拉伯数字「第3日/天」→ 编号感强，直接拦；
#     · 中文数字「第三日/天」→ 仅当**同子句**（前后 12 字内、不跨句读符）
#       出现计划语境词（计划|方案|安排|节奏|步调|本轮）才拦 ——
#       「第四日站稳」「连续第三日收在均线上」放行，「计划第三日减仓」
#       「本轮第二天注意节奏」拦截。
PLAN_DAY_CTX = r"(?:计划|方案|安排|节奏|步调|本轮)"
PLAN_RE = re.compile(
    r"第\s*[0-9０-９一二三四五六七八九十]{1,3}\s*"
    r"(?:周|阶段|项|步|轮|批|次|期|回合|部分|章节)")
PLAN_DAY_RE = re.compile(
    r"第\s*[0-9０-９]{1,3}\s*[日天]"
    r"|" + PLAN_DAY_CTX + r"[^，。；！？]{0,12}第\s*[一二三四五六七八九十]{1,3}\s*[日天]"
    r"|第\s*[一二三四五六七八九十]{1,3}\s*[日天][^，。；！？]{0,12}" + PLAN_DAY_CTX)

# ---------- 词表匹配的**规范化**（防"拆字"绕过）----------
# ⚠️ 为什么必须有这一层：safe() 与 strip_fund_houses()/strip_soft() 原先全是
# **裸子串匹配** `w in t`，而推送正文是 **Markdown**、且**逐字透传外部快讯标题**
# （news.py 的 title 字段直接来自东方财富 JSON）。于是只要在词里插一个字符，
# 匹配就断掉 —— 实测（2026-09-27，MW_DIR 沙箱，走完 analyze.push() 的整条降级链）：
#     '【异动】华夏全球科技 领涨 +3.2%'      -> BLOCKED       ✅
#     '【异动】**华夏**全球科技 领涨 +3.2%'   -> 放行原文 ❌  ← 加粗左半
#     '【异动】华夏**全球科技** 领涨 +3.2%'   -> 放行原文 ❌  ← 加粗右半
#     '【异动】华夏 全球科技 领涨 +3.2%'      -> 放行原文 ❌  ← 插空格
#     '【异动】华夏·全球科技 领涨 +3.2%'      -> 放行原文 ❌  ← 插间隔号
#     '【异动】恒生科技**ETF**联接 领涨'      -> 放行原文 ❌
# 注意降级链**救不回来**：strip_fund_houses 用的是同一套裸子串判据，
# `"华夏" in "**华夏**全球科技"` 为假 -> 该句不被剔除 -> 再次过闸门仍被拦 -> 无候选可用。
# 也就是说词表里最要紧的那批（用户真实持仓的基金名）**只需一个 `*` 就能上线**。
#
# 修法：把参与匹配的文本先剥掉 markdown 强调符与全部空白再比对。
# ⚠️ 剥空白**不会**把两个无关词粘成禁词：中文禁词本身不含空格，而
# "A B" 型拼接要求 A 恰好以某禁词结尾、B 恰好以某禁词开头，中文里不存在
# 这样的单字禁词。已用两批真实语料量化误伤（见下方 selfcheck 项）。
# ⚠️ 这是一份**手写白名单**，只覆盖了 11 个字符。而 Unicode 里
# 「视觉上不可见但能切断子串」的字符远不止这些 —— 仅 Cf（格式控制）类
# 就有 170 个。实测（MW_DIR 沙箱，穷举 Unicode 全码位）：
#
#   禁词「华夏全球科技先锋」，在**每字之间**插入分隔符：
#     '*'   U+002A  -> 拦（在名单里）
#     '\u3000' U+3000  -> 拦（在名单里）
#     '\u200b' U+200B  ZERO WIDTH SPACE      -> **放行** ❌
#     '\u200c' U+200C  ZWNJ                  -> **放行** ❌
#     '\u2060' U+2060  WORD JOINER           -> **放行** ❌
#     '\ufeff' U+FEFF  ZWNBSP/BOM            -> **放行** ❌
#     '\u00ad' U+00AD  SOFT HYPHEN           -> **放行** ❌
#     '\u00a0' U+00A0  NO-BREAK SPACE        -> **放行** ❌
#     '\u2028' U+2028  LINE SEPARATOR        -> **放行** ❌
#   共 **170/170** 个 Cf 字符全部可绕过。端到端走 analyze.push() 确认放行。
#
# 危害面：本系统是**群推送** —— 词表里最要紧的正是用户真实持仓的基金名
# （'华夏全球科技' / '恒生科技ETF联接' …）。一个零宽字符就让它显示在群里，
# 而闸门判断放行，读者视觉上看到的就是那个基金名。
#
# 为什么自检没能发现：那 22 条「拆字绕过」用例用到的分隔字符**全部落在
# 本名单之内** —— 用例是照着这份名单写的，等于在复述实现。
#
# 修法：不再枚举字符，改按 **Unicode 类别**判定。要剥的是三类：
#   · Cf  l **格式控制**（零宽、方向控制、WORD JOINER…）—— 不可见，纯绕过
#   · Zs  **空格分隔符**（含 U+00A0 / U+2009 / U+202F 等非 ASCII 空格）
#   · Zl/Zp **行/段分隔符**（U+2028/2029）
# 这三类是"视觉不可见或纯空白"的完整集合，按类别取值不会漏。
# 另需保留原有的 markdown 强调符与 ASCII 空白（它们不是 Cf/Zs 类）。
#
# ⚠️ 为什么不用 `str.isspace()`：它也返回 True 的 U+001C-U+001F 属 Cc 类，
# 剥掉它们没有额外收益却扩大了影响面；而 `isspace()` **不覆盖 Cf**
# —— 零宽空格 U+200B 的 isspace() 为 False，正是最要紧的那个漏网者。
_MASK_MARKDOWN = "*_~`"
# ⚠️ 原白名单里的 `\u00b7`(·) 与 `\u2022`(•) 都是 **Po** 类，不在下面三类里。
# 它们是中文里常见的"词内分隔号"（"华夏·全球科技"），必须保留。
# 实测：只按 Cf/Zs/Zl/Zp 判定会把这两个从"拦"退回"漏" —— 那是**回归**，
# 修安全漏洞时不能顺手削掉原有的覆盖。
_MASK_CHARS_EXTRA = ("\u00b7\u2022"        # \u00b7 \u2022 \u539f\u6709\u7684\u4e24\u4e2a\u8bcd\u5185\u5206\u9694\u53f7
                     # \u26a0\ufe0f Po \u7c7b\u300c\u8bcd\u5185\u5206\u9694\u53f7\u300d\u65cf\uff082026-10-11 \u5ba1\u67e5\u8865\uff09\u3002
                     # \u539f\u5148\u53ea\u624b\u5de5\u5217\u4e86\u4e0a\u9762\u4e24\u4e2a\uff0c\u800c\u540c\u8bed\u4e49\u7684\u8fd8\u6709\u4e00\u6279 \u2014\u2014 \u5b9e\u6d4b
                     # \u5168\u90e8\u80fd\u8ba9 safe() \u7684\u8bcd\u8868\u5339\u914d\u65ad\u88c2\uff08\u5728\u57fa\u91d1\u540d\u4e2d\u95f4\u63d2\u4e00\u4e2a
                     # \u5b57\u7b26\u5373\u7ed5\u8fc7\uff09\uff1a
                     #   U+30FB \u30fb \u300c\u534e\u590f\u30fb\u5168\u7403\u79d1\u6280\u300d -> \u653e\u884c \u274c
                     #   U+FF65 \uff65 \u300c\u534e\u590f\uff65\u5168\u7403\u79d1\u6280\u300d -> \u653e\u884c \u274c
                     #   U+2027 \u2027 \u300c\u534e\u590f\u2027\u5168\u7403\u79d1\u6280\u300d -> \u653e\u884c \u274c
                     #   U+FE52 \ufe52 \u300c\u534e\u590f\ufe52\u5168\u7403\u79d1\u6280\u300d -> \u653e\u884c \u274c
                     #   U+FF0E \uff0e \u300c\u534e\u590f\uff0e\u5168\u7403\u79d1\u6280\u300d -> \u653e\u884c \u274c
                     # \u6b63\u5219\u4fa7\uff08AMT_RE \u7b49\uff09\u4e0d\u8986\u76d6\u57fa\u91d1\u540d\uff0c\u6240\u4ee5\u8bcd\u8868\u4fa7\u4e00\u65ad\u5c31\u662f
                     # \u771f\u6cc4\u6f0f\u3002\u4e0e\u300c\u53ea\u5265\u624b\u5199\u767d\u540d\u5355\u3001170 \u4e2a Cf \u5168\u7ed5\u8fc7\u300d\u540c\u578b\u3002
                     #
                     # \u26a0\ufe0f \u4e0d\u80fd\u628a Po **\u6574\u7c7b**\u52a0\u8fdb _MASK_UNICODE_CATS\uff1aPo \u542b
                     # \u53e5\u53f7/\u9017\u53f7/\u95ee\u53f7/\u5f15\u53f7/\u4e66\u540d\u53f7\u7b49**\u771f\u6807\u70b9**\uff0c\u6574\u7c7b\u5265\u4f1a\u8ba9
                     # \u300c\u79d1\u6280\uff0c\u534a\u5bfc\u4f53\u300d\u5224\u6210\u300c\u79d1\u6280\u534a\u5bfc\u4f53\u300d\uff0c\u8de8\u8bcd\u8bef\u4f24\u9762\u8fc7\u5927\u3002
                     # \u6545\u6309 Unicode **\u540d\u5b57**\u9010\u4e2a\u5217 \u2014\u2014 \u540d\u5b57\u91cc\u542b FULL STOP /
                     # MIDDLE DOT / HYPHENATION POINT \u7684\u624d\u662f\u8fd9\u4e00\u65cf\u3002
                     #
                     # \u26a0\ufe0f \u5168\u89d2\u53e5\u53f7 U+3002\uff08\u3002\uff09\u4e0e\u534a\u89d2 U+FF61\uff08\uff61\uff09**\u4e0d\u5728\u6b64\u5217**\uff1a
                     # \u5b83\u4eec\u662f\u53e5\u672b\u70b9\u53f7\uff0c\u51fa\u73b0\u5728\u8bcd\u4e2d\u95f4\u672c\u8eab\u5c31\u662f\u75c5\u53e5\uff1b\u5265\u6389\u53cd\u800c\u4f1a\u8ba9
                     # \u300c\u79d1\u6280\u3002\u534a\u5bfc\u4f53\u300d\u4e0e\u300c\u79d1\u6280\u534a\u5bfc\u4f53\u300d\u540c\u4e32\u3002\u8fd9\u91cc\u8981\u5835\u7684\u662f
                     # "\u8bcd**\u5185\u90e8**\u7684\u5206\u9694\u53f7"\uff0c\u5373 CJK \u91cc\u5199\u5916\u6765\u540d/\u590d\u5408\u540d\u7684\u5199\u6cd5\u3002
                     "\u2024\u2025\u2027\u2056"   # \u70b9\u53f7\u65cf
                     "\u2058\u2059\u205a\u205b"
                     "\u30fb\ua4ff\ua60e\ua6f3"   # \u5404\u7c7b\u4e2d\u70b9
                     "\ufe12\ufe30\ufe52\uff0e"   # \u5168\u89d2\u53e5\u70b9\u65cf
                     "\uff65"
                     # 2026-10-14 \u5ba1\u67e5\u5b9e\u6d4b\uff1a\u5168\u89d2\u659c\u6760 U+FF0F\uff08FULLWIDTH SOLIDUS\uff09
                     # \u662f Po \u7c7b\u4f46\u4e0d\u5728\u4e0a\u9762\u4efb\u4f55\u4e00\u65cf \u2014\u2014
                     # safe('\u534e\u590f\uff0f\u5168\u7403\u79d1\u6280') \u653e\u884c \u274c\u3002\u6309\u540d\u5b57\u8865\u5165\u3002
                     "\uff0f"
                     # 2026-10-15 \u590d\u6838\u5b9e\u9524\uff1a\u534a\u89d2\u659c\u6760 '/' \u4e0e U+FF0F \u540c\u65cf\u6f0f\u8865 \u2014\u2014
                     # safe('\u534e\u590f/\u5168\u7403\u79d1\u6280')\u3001safe('\u6e05/\u4ed3') \u653e\u884c \u274c\u3002
                     # \u4e0d\u7834\u574f\u65e5\u671f/\u6bd4\u4f8b\uff1a'9/30'\u3001'\u51cf 1/3' \u7684\u5224\u5b9a\u8d70 STATE_RE/\u65e5\u671f
                     # \u8bed\u5883\u5728**\u539f\u6587**\u4e0a\u5148\u547d\u4e2d\uff0c\u539f\u6587\u5339\u914d\u4f18\u5148\u4e8e\u89c4\u8303\u5316\u5339\u914d\u3002
                     "/")
_MASK_UNICODE_CATS = ("Cf", "Zs", "Zl", "Zp", "Mn", "Mc", "Cc", "Me",
                      "Sk", "Lm", "Pd", "Sm",
                      # ⚠️ 2026-10-16 复核实测：Cs（代理码点）也必须剥 ——
                      # 它此前不在任何一份名单里，且 `_mask` 对它是**空操作**
                      # （不是漏剥某一类，是这个码位根本通不过编码）：
                      #   · `safe('持\ud800仓')` -> (True, None) 放行（BANNED 拆断）
                      #   · `json.dumps(..., ensure_ascii=False)` **成功**
                      #   · 但 `analyze.push()` 的 `_body.encode("utf-8")`
                      #     抛 `UnicodeEncodeError: surrogates not allowed`
                      #     -> 被 `_boot()` 捕成 [BOOT] 日志 -> `push()` 不返回
                      #     -> `_rl.push()` 从不调用（rate.json 无痕）-> 批次
                      #     回滚后**下一轮重试同一内容**（AI 复现同句则循环）。
                      # 剥掉后这些字符在词表匹配前消失；正文里若真出现，
                      # 也由 push() 的既有截断/编码路径处理。
                      "Cs")
# ⚠️ 2026-10-14 全维度审查实测（P0）：Sk/Lm/Pd/Sm 四类同样能拆断词表匹配 —
# `safe('清ˊ仓')`（U+02CA 修饰字母，Sk）、`safe('华夏×全球科技')`（×，Sm）、
# `safe('华夏—全球科技')`（—，Pd）、`safe('华夏／全球科技')`（／，Sm）全部
# 放行。这四类同为「附着/连接不承载语义」族：Sk/Lm 是修饰符与修饰字母
# （约 130+ 码位），Pd 是各类连字符，Sm 是数学符号。整类剥安全：
# 它们出现在中文词间只有拆字一种用途；对数字的影响与 '.' 同判 ——
# AMT_RE 等正则跑在**原文**上，原文匹配优先于规范化匹配，金额判定不受影响。
# 误伤面审查：'-'/'+'/'×' 在中文正文里的合法用法（"风险 -11.2%"、
# "AI+医疗"）只影响词表匹配的拼接，词表全是纯中文词，拼接不产生假命中。
# ⚠️ 2026-10-08 安全审查实测：只剥 Cf/Zs/Zl/Zp 时，在禁词中插一个 **Mn** 类
# 字符（U+FE0F 变体选择符 / U+034F 组合用连接符）就能让子串匹配断裂 ——
# `safe('恒生科技' + U+FE0F + 'ETF联接')`、`safe('5' + U+034F + '万')` 均放行，
# 金额正则 AMT_RE 同根因可绕过。Mn/Mc（组合字符）与 Cc（控制符，\t\r\n 已由
# 空白判据剥掉）都不承载语义，整类剥是安全的。
# ⚠️ 2026-10-14 九维度审查实测：**Me 类（Enclosing Mark）同样全绕**——
# 全码位穷举 13 个 Me 字符（U+0488/U+0489/U+1ABE/U+20DD~U+20E4/U+A670~A672）
# 插入「恒生科技҈ETF联接」内部，`safe()` 全部放行。Me 与 Mn/Mc 同为不承载
# 语义的附着类（包围前一字符的封装标记），整类剥安全（仅 ~40 码位，无误伤面）。
# ⚠️ **不能**把 Lo/So 整类加进来：Lo 包含**全部 CJK 汉字**（'中' 就是 Lo），
# So 包含 emoji。视觉不可见的"填充字符"只能按码点逐个列 —— 见 _MASK_INVISIBLE。
_MASK_INVISIBLE = "ᅟᅠㅤﾠ⠀"


# 繁→简（仅限金额/口径闸门需要的字）2026-11-09 新增。
_T2S = {
    '萬': '万','塊': '块','帳': '账','賬': '账','淨': '净','賺': '赚',
    '虧': '亏','財': '财','錢': '钱','儲': '储','種': '种','級': '级',
    '劃': '划','歷': '历','將': '将','對': '对','後': '后','於': '于',
    '畢': '毕',
}

def _mask(t):
    """剥掉 markdown 强调符、空白与不可见控制字符，用于**词表匹配**。

    仅用于"这个词在不在"的判断；任何面向用户的输出都必须用原文，
    否则会破坏 Markdown 排版（`**触发**` 被剥成 `触发`）。

    判据有两条，任一命中即剥：
      · 在 `_MASK_MARKDOWN` 里（`* _ ~ ` ` 四个 markdown 强调符）
      · 在 ASCII 空白里（空格 / \t / \r / \n）
      · 在 `_MASK_CHARS_EXTRA` 里（`·`/`•` + Po 类词内分隔号族，见其注释）
      · `unicodedata.category(ch)` ∈ (Cf, Zs, Zl, Zp, Mn, Mc, Cc)
        —— 覆盖全部 170 个零宽/格式控制字符与各类 Unicode 空格

    ⚠️ 不能用"剥掉一切非中文/非字母"的粗暴做法：那会把标点和数字一起
    剥掉，让「风险 -11.2%」与「风险11.2」被判为同一串，反而制造跨词误伤。
    按类别剥是精确的 —— Cf/Zs/Zl/Zp 都不承载语义。
    """
    if not t:
        return t
    # ⚠⚠ 2026-11-09（复核）：**繁→简归一**。
    # `BANNED` 当年只给「仓」族补了繁体，萬/塊/帳/淨/賺/虧 一个没补 ——
    # `[实测]` 「賺了 8 萬」「留 5000 塊」「帳上還有 12000」全部放行。
    # 只归一与金额/口径直接相关的字（`_T2S`），不做通用繁简转换：
    # 通用转换会把「台灣中央銀行」这类正常新闻标题也改掉。
    # ⚠️ 只用于词表判定（与原有的 markdown 剥离同一层语义），落盘内容始终用原文。
    if any(c in _T2S for c in t):
        t = "".join(_T2S.get(c, c) for c in t)
    return "".join(
        ch for ch in t
        if ch not in _MASK_MARKDOWN
        and ch not in _MASK_CHARS_EXTRA
        # ⚠️ ASCII 句点 '.' 也剥（2026-10-11 审查）：它是 Po 类里
        # 唯一**不在**上面按名字列出的那一族里的 —— 因为 '.' 的
        # Unicode 名是 FULL STOP，而全角句号 U+3002 也叫
        # IDEOGRAPHIC FULL STOP，按名字列会把两者混在一起。
        # 但 '.' 在中文正文里几乎只出现在**词内部**（小数点/版本号
        # 都有专门的数字语境），而它出现在两个中文词之间时正是
        # 「华夏.全球科技」这种拆字写法。实测：
        #   safe('减仓华夏.全球科技') -> 放行 ❌（修复前）
        # 剥掉 '.' 后 -> 拦下 ✅
        # ⚠️ 不误伤：'风险 -11.2%' 里的 '.' 两侧是数字，剥掉后
        # 变成 '风险 -112%' —— 但 AMT_RE 的 \d[\d,]*(?:\.\d+)?
        # 在**原文**上仍命中 '11.2%'，而原文匹配优先于规范化匹配，
        # 所以金额判定不受影响。
        and ch != '.'
        and ch not in _MASK_INVISIBLE
        and ch not in " \t\r\n"
        and unicodedata.category(ch) not in _MASK_UNICODE_CATS
    )


def _hits(t, words):
    """在原文**和**规范化文本里找命中词。返回命中的词，无则 None。

    两条判据都跑：原文匹配保证不误伤（原文命中即拦，行为与修复前一致），
    规范化匹配堵住拆字绕过。返回的命中词优先取原文里的那一个，
    便于日志排查"到底是哪个词"。
    """
    for w in words:
        if w in t:
            return w
    m = _mask(t)
    if m != t:
        for w in words:
            if w in m:
                return w
    return None


# 人称词。用户明确要求「不用你/您/我/本人等人称，用中性表述」——
# 这条面向多人微信群：出现「建议你减仓」会让每个读者以为在对自己说，
# 而系统并不认识任何人的仓位。
#
# ⚠️ 原先**只拦了「本人」和「你的」**，裸的「建议你减仓」「请您关注」
# 「我建议」**全部放行** —— 实测 2026-09-24 验证时才发现闸门是空的。
# 历史推送恰好零命中（AI 遵守得不错），但闸门的意义正是在 AI 不遵守时兜住。
#
# 为什么「我」「我们」也拦：市场播报是客观陈述，不代表任何群体，
# 没有正当用途。实测历史推送里 你/您/我/我们 出现次数均为 0，不会误伤。
# 「自我」是市场描述里的常见词（自我修复、自我强化），必须排除，
# 否则「市场自我修复」会被误判成人称句而触发一次无谓的 AI 重写。
# 「我武」是真实股票名（我武生物）。PRON_RE 原先只排除了「自我」，
# 于是「我武生物涨停」这类**正常财经快讯**会被判成人称句而整条拦下。
# ⚠️ 「我国/我司/我省/我市/我县/我区/我方/我军/我党/我校/我院/我厂/
#    我局/我部/我委」是**机构自称**，不是个人持仓表述（2026-10-30 修）。
# 原先只排除「们/武」两字，实测 `safe('我国央行降准')` 返回
# (False,'我') —— 一次假阳性触发一轮完整 AI 重写，重写还撞词就退兜底模板。
# 判据是"我 + 机构单位字"，与"我"单独使用（我建议/我已减仓）互不重叠。
PRON_RE = re.compile(
    r"[你您]|我们"
    r"|(?<![自])我(?![们武国司省市区县军党校院厂局部委方])")

# 含「我」的真实股票名，PRON 判定前必须**整名遮蔽**（2026-12-07 生产实测）：
# 14:36 模板里「[超跌] 龙头我爱我家」命中「我」，整条「决策时段」推送被
# 拦、标记回滚重试，17 分钟后才靠龙头换人送出；期间白烧两轮取数 + 两轮
# 220s AI。不能靠 PRON_RE 的排除首字解决 —— 「我爱我家」的第二个「我」
# 后面是「家」，若把「家」也排除，「我家仓位」这类真·人称会一起放行。
# 判定时用同长度「□」占位替换（不能删除：删除会让相邻的「自」贴上真
# 代词，lookbehind 失准，见 safe() 内注释）；命中串与原文逐字一致。
# 「我武生物」由既有「武」排除覆盖，无需入表。
_WO_STOCK_NAMES = ("我爱我家", "我乐家居")

_CN_NUM = "零一二三四五六七八九十百千万两壹贰叁肆伍陆柒捌玖拾佰仟"
# 只拦"个人金额"表述，不拦"亿" —— 亿是市场数据单位
# （成交额 2505 亿、主力净流入 28.31 亿），推送里必须能写。
#
# ⚠️ 原先只认「阿拉伯数字 + 元/块/万」，实测这些**全部放行**：
#   投入五万 / 投入三万 / 投入5w / 投入5W / 投入5k / 投入$5000 / 投入¥5000 / 投入六位数
# 中文数字、w/k 缩写、货币符号都是自然的持仓表述方式，只堵阿拉伯数字等于没堵。
# ⚠️ 数字部分必须是 `\d[\d,]*`（**至少一位数字**），不能写 `[\d,]+` ——
# 后者允许逗号**单独**成立，于是英文正文里的 `, while` / `, with` 会被
# 匹配成金额 `, w`（`, ` 当千分位、`w` 当"万"缩写）。
# `[实测]` 2026-10-08 14:03 生产轮：AI 正文被 `safe()` 判「命中禁用词 ', w'」
# → 触发一次**无谓重写** → 重写那次调用又撞上 CLI 符号链接瞬断（见 claude_bin）
# → 整条推送退化成兜底模板。**一个假阳性丢掉了前一次 384s 跑出来的可用正文。**
# 拆成两条：CJK 单位保留千分位逗号（"1,234 元"），w/k 缩写不允许 ——
# "5w" 这种写法永远不带千分位，而 "3, while" 里的逗号正是假阳性来源。
# ⚠️⚠️ 「元/块」后必须跟**金额后缀或非汉字**（2026-10-26 生产 P0 修）。
#
# 根因是 `_mask()` 的规范化拼接：它剥掉空格与 `**` 后，**相邻两行会拼在一起**，
# 于是「今日跌幅 TOP3」的 `3` 与下一行板块名「元件」拼成 `3元件`
# → 被 `\d+元` 分支判成金额泄漏。
#
# `[实测]` 2026-10-26 生产连续 5 轮推送失败，用户当天下午完全没收到播报：
#   [13:39:30] 重写：命中禁用词 '3元'
#   [13:41:19] BLOCKED hit='3元' :: '> **午后开局 · 整点播报 13:30**…'
#   [13:52:46] BLOCKED hit='3元'（第二轮）
#   [14:02:21] BLOCKED hit='3元'（第三轮，13:30 槽位当天彻底作废）
#   [14:25:46] BLOCKED hit='3元'（连**事件类**推送也被拦）
# 触发条件只是「跌幅榜里出现『元件』板块」—— A 股常见板块，**每天都会复发**。
#
# 为什么不能靠 `_AMT_CTX` 市场语境排除：它的判据是"命中处之前 12 字内有
# 成交/流入/市值…"，而 `3元件` 前面是「今日跌幅TOP」，一个语境词都没有
# —— 排除不了。必须在正则层面区分「金额的元」与「板块名的元件」。
#
# 判据：`元`/`块` 之后要么是**金额后缀**（以上/左右/多/余/整/内/外/前/后/起），
# 要么**不是汉字**（行尾/标点/空格/斜杠/数字）。「元件」「元宇宙」「元器件」
# 这类词后面跟的是汉字且不在后缀表里 → 不算金额。
# `[实测]` 该判据对 195 条历史推送零误拦（`成交 1.44 万亿` 走「万」分支不受影响）。
# ⚠️⚠️ 2026-11-06（全量复核 P0-1）：右边界判据从「不是汉字」改为
# 「不是**复合成词首字**」。
#
# 原判据 `(?![^\W\d_])` = 「后面不是字母/汉字」。它确实挡住了
# 「3元件」那条生产事故（10-26 连续 5 轮推送失败），但代价是把
# **金额 + 用途**这种中文里最自然的写法整体放过了：
#   safe('另留5000元备用。') -> (True, None)   ← 泄漏
#   safe('用5000元买入。')   -> (True, None)   ← 泄漏
#   safe('现金5000元放着。') -> (True, None)   ← 泄漏
# 加空格反而能拦住（'另留 5000 元 备用' 命中）—— 说明判据抓的是
# 排版巧合，不是语义。这是整个闸门里唯一一条「随便写一句话就漏」的路径。
#
# 修法反过来：只排除**以「元」开头且不是金额**的复合成词（元件/元旦/
# 元素/宇宙/元气/元首/元老/元凶/元宝/元宵/元帅/元组/元神/元字）。
# 这一族是封闭小集合，而「金额后接用途」是开放集合 —— 只能堵前者。
#
# `[实测]` 用 321 条历史推送做回归：新判据命中 0 条（旧判据同样 0 条），
# 零误拦；而上面三条例句全部拦下。见 /tmp/mw_corpus.txt 回归脚本。
_AMT_COMPOUND = "件旦素宇气首老凶宝宵帅组神字器勋谋"
# 上面这串是「以元开头但**不是金额单位**」的复合成词首字：
#   元件/元旦/元素/宇宙/元气/元首/元老/元凶/元宝/元宵/
#   元帅/元组/元神/元字/元器件/元勋
#
# ⚠⚠ 2026-11-06（复核后回退一次错改）：我曾经把这张表扩到「购/买/首/付/退」等字，
# 想用它去拦「5000元购买」—— 方向根本反了。这张表是**排除表**：
# 表里的字会让「X元+该字」**不再被当成金额**。把「备/购/首」加进去，
# 直接把「另留 5000 元备用」「5000 元购买」放行了 —— 实测基线一下子红了 8 条。
# 正确做法：这张表只收**真正的元字头复合词**；「金额+用途」由下面
# AMT_RE 里的「4 位以上数字 + 元/块」硬分支契约兜住（真金额不会是 3 元这种价位量级）。
#
# 取舍：**宁可多拦，不可漏拦**（多拦=多一次重写，漏拦=信息泄露）。
# 但纯误拦同样有代价（10-26 那次事故就是误拦把整个下午的播报废掉了），
# 所以这里只穷举真复合词，不是简单粗暴地「接汉字即不算」。
AMT_RE = re.compile(
    # ⚠⚠ 2026-11-07（复核）：**全角货币符号必须一起收**。
    # 中文输入法下拿到的就是全角：`￥5000`（U+FFE5）、`＄5000`（U+FF04）。
    # 原表只写了半角 `¥`/`$`，于是「￥5000」直接放行 —— 而它比半角
    # 形态**更常见**（输入法默认）。同样补上全角美元。
    # ⚠️ 2026-11-08（复核）：**文字货币代码同样拦**。`USD 5000` / `RMB 5000` /
    # `CNY 5000` 都是人写钱数的常见形态，而原表只收符号。
    # 只收这三个顶层代码：再多就要开始猜了（`HKD`/`JPY` 在推送里
    # 几乎不会代表个人仓位，且外汇报价本来就该走市场语境）。
    # 必须要求**紧跟数字**（可隔空格）：否则「USD 走强」这类
    # 没数字的正常市场表述也会被拦。
    r"(?:[¥$￥＄]\s*\d[\d,]*(?:\.\d+)?)"
    r"|(?:(?i:USD|RMB|CNY)\s*\d[\d,]*(?:\.\d+)?)"
    r"|(?:\d[\d,]*(?:\.\d+)?\s*(?:万元|万|千元|千))(?!亿)(?![" + _AMT_COMPOUND + r"])"
    r"|(?:\d[\d,]*(?:\.\d+)?\s*(?:元|块))(?![" + _AMT_COMPOUND + r"])"
    r"|(?:(?:\d{1,3}(?:,\d{3})+|\d{4,})(?:\.\d+)?\s*(?:元|块|万|千))(?!亿)"
    # ⚠️ 2026-11-08（复核）：**单位被括号/引号包住**的形态。
    # `[实测]` 「另留 5000【元】备用」「留 5000「元」备用」「留 5000(元)备用」
    # 三种全部放行——因为上面每一个分支都要求数字紧贴单位。
    # 这不是疯狂构造：AI 写得带着 markdown 装饰时就是这个形态。
    # ⚠️ 本分支**强制要求带括号**，不放宽上面那两条。只在真的有括号时才命中，
    # 所以市场口径的常见写法不受影响（下面用 323 条真实语料验过）。
    r"|(?:\d[\d,]*(?:\.\d+)?\s*[【\[（(「『]　*\s*(?:元|块|万|千)\s*[】\]）)」』])(?!亿)"
    # ⚠⚠ 2026-11-06（复核后补）：**真金额硬分支**。
    # 「金额 + 用途」（另留 5000 元备用 / 5000 元购买 / 5000 元首付）
    # 是开放集，用词表去枚举必定漏。改用量级契约：
    # **4 位以上的数字跟着 元/块/万/千，无条件当金额**。
    # 依据：股价/板块价位几乎都是 3 位以下（站上 4243.65 / 失守 500 元），
    # 而个人金额常见 4 位以上（另留 5000 元）。两者在量级上自然分开，
    # 不需要靠词表去猜后面跟的是什么字。
    # 市场口径依然可以走上方语境豁免（市值 3000 亿元 → 「市值」在 `_AMT_CTX`）。
    # ⚠️ 2026-11-06（P0-1）：`w/W/k/K`（金额俚语「1.5w」）去掉右边界判据。
    # 原判据要求 w 后不是汉字，于是「另留5w备用」整条漏检（已实测）。
    # 现在只要求 w/k **紧贴数字**（`\s*` 已去掉，故「第 8 w」「5 W 功率」
    # 这类带空格的非金额仍然不命中），后面接什么都不影响判定。
    # 代价：「8w条」这种数量口径也会被当金额 —— 方向是**宁可多拦**，
    # 与合规要求一致（多拦只是多一次重写，漏拦是信息泄漏）。
    r"|(?:\d+(?:\.\d+)?[wWkK])(?![功率瓦条件台个只名次股秒时])"
    # ⚠️ 上面这个字符类是**量词**（瓦=功率、条/件/台/个=数量、秒/时=时长）。
    # 没有它，「5W功率」「8w条」会被当金额拦下（实测确认过）。
    # 有它不影响「另留5w备用」「1.5w现金」—— 备/现都不在量词表里。
    # ⚠⚠ 2026-11-08（复核）：**约数助词会打断连续数字跑**。
    # 原写 `[_CN_NUM]{1,6}` 要求数字**连续**，而「三百**多**万」「二十**余**万」
    # 「五十**几**万」「百**把**万」都拿不到 —— 而它们是极自然的
    # 中文表达。`[实测]` '"账上还有三百多万没动"' 原样放行。
    # 修法：在数字与单位之间允许**一个**约数助词。
    # 只允许一个：两个以上的连续助词不成词，放宽只会增误拦。
    r"|(?:[" + _CN_NUM + r"]{1,6}[多来余几把数]?\s*(?:万元|万|千元|千))(?!亿)"
    r"|(?:[" + _CN_NUM + r"]{1,6}[多来余几把数]?\s*(?:元|块))(?![" + _AMT_COMPOUND + r"])"
)

# `safe()` 里「同子句」判据的句读符集合（2026-11-06，P0-2）。
# ⚠️ 必须含**换行**：prompt 要求「段内每句一行」，换行在真实输出里是常态，
# 不当作子句边界就会让上一行的宏观/报价语境豁免掉下一行的个人金额。
# 半角句点 `.` 与全角 `｡`(U+FF61) / `､`(U+FF64) 同理 —— AI 偶尔会用。
# 省略号 `…`、间隔号 `·` 也一并收（它们同样切句，且不收会串句）。
_AMT_BREAK = "。；;，,、！!？?：:.．\n\r｡､…·"
# 语境词与金额之间是否还夹着**另一笔金额**（P0-3）。出现数字即说明语境
# 属于更早那笔，「豁免」不能顺延到本笔。
_AMT_BETWEEN_RE = re.compile(r"\d|[" + _CN_NUM + r"]")
# ⚠️ 2026-11-06（复核）：只认 `\d` 对**中文数字金额是瞎的**。
# `AMT_RE` 自己有中文数字分支，判据却只按 ASCII 数字去数 ——
# 两条口径不同源。实测修前：`safe("成交额三万亿另留五万备用")`
# 中间挡着一笔「三万亿」却判「没有别的金额」→ 整句豁免。

# AMT_RE 命中后的**市场语境排除**（2026-10-14 审查 P1）：
# 「成交额1.5万亿」「净流入28.31亿」「市值三千亿」「成交480亿」是盘面播报
# 高频句式，全被 AMT_RE 当个人金额拦下 → 每条假阳性触发一次无谓 AI 重写
# （历史：`, w` 假阳性曾毁掉 384s 的正文）。它们与个人金额的分界不是数字
# 大小（「480 亿」个人语境不现实，但正则不该靠数量级猜），而是**前文语境**：
# 命中处之前若出现市场数据动词/名词（成交/流入/流出/市值/净买/净卖/换手/
# 营收/规模/净值/GDP/进出口/储备），该数字是市场数据，放行。
# 负向后视不可行（数字前字符不定长，如「主力净流入28.31亿」隔 4 字），
# 故做成命中后的二次扫描：在**命中起点之前**的 12 字窗口内找语境词。
# ⚠️⚠️ 2026-10-27 补：原表漏掉「融资余额 / 两融 / 全市场 / 缩量 / 放量」
# 这一类盘面播报高频句式，实测全部被当成个人金额拦下：
#   safe('融资余额 1.8 万亿')  -> (False, '1.8 万')
#   safe('两融余额 1.5 万亿')  -> (False, '1.5 万')
#   safe('全市场 1.2 万亿')    -> (False, '1.2 万')
#   safe('缩量至 1.2 万亿')    -> (False, '1.2 万')
# 每一条都白付一轮 AI 重写。
#
# ⚠️ 修法**不是**往这张表里加词 —— 那样会扩大「同子句有市场词就放行
# 个人金额」的既有缺口（实测：「放量后另留 5万」在加词方案下会被放行）。
# 改为在 AMT_RE 的 `万` 分支上加**负向前瞻 `(?!亿)`**：`万` 后紧跟 `亿`
# 就是「万亿」= 市场量级，个人金额不会有这个量级。判据更精确、且不碰
# 语境表。`万` 后不是 `亿` 时行为完全不变（「另留 5万」照拦）。
# 同一处也覆盖了中文数字分支（「一点二万亿」）。
_AMT_CTX = re.compile(
    r"(?:成交额?|流入|流出|市值|净买|净卖|换手|营收|规模|净值|GDP|出口|进口|储备|回购|分红|派息|派现|募资|融资|融券|余额"
    # ⚠️ 2026-11-05（P1，用户实测）：调研 Agent 的播报里「11/6 21:30 美国
    # 10 月非农（预期 6.3 万、前值 2.9 万）」整句被 `_safe_summary` 剔掉
    # —— 群里的报告因此少了明日最重要的经济事件，而这是**宏观数据**，
    # 与"发送者自己的金额"是两回事。补宏观口径语境词（仍然是**同子句**才
    # 豁免，跨句读符照样拦：`非农公布后，另留 5万 备用` 仍会被拦下）。
    # 刻意**不加**裸「预期」—— 它太泛（「预期到手 6.3 万」是个人口径），
    # 而本批真正需要的两处：「非农（预期 …」由「非农」覆盖、「前值 2.9 万」
    # 由「前值」覆盖。
    r"|非农|新增就业|就业人数|失业率|CPI|PPI|社融|赤字|财政|人口|前值|公布值|目标价|EPS|每股收益|每股|股息|股息率|市盈率|市净率|北向|沪股通|深股通|南向|港资|两融|锂价|铜价|铝价|铁矿石|螺纹钢|动力煤|焦炭|原油|商品价|期货|现货|报盘"
    # ⚠️⚠️ 2026-11-24（P1，真实漏报）：补「主力」。
    # `[实测]` 2026-11-23 09:38:34 生产日志：
    #     BLOCKED hit='7389万' :: '> **触发提醒 · 印制电路板走强** ...
    #       **触发** 恒生科技3465.44<=3482.43；贵金属主力+7389万(占+9.0%)；...'
    # 那是**板块主力净流入**，被当成了"发送者自己的钱"，整条触发提醒
    # **没有发出**（pushes 里 ok=False, note=hit=7389万）。
    #
    # 为什么只有 7389万 出事、同场的「主力+3亿」「主力+5亿」没事：
    # AMT_RE 的「亿」量级被 `(?!亿)` 排除（亿太小写不出个人金额），
    # 只有「万/千/元/块」才进闸门 —— 7389万 落在 <1 亿，正好是
    # 小市值板块的主力流入量级。
    #
    # 为什么加「主力」不会放过个人金额：**豁免要求语境词与本金额同子句**
    # （见下方 `_AMT_BREAK` 切分），且 `PRON_RE` 是独立的一道闸 ——
    # 带「我/我们/你」的个人口径照样被拦。实测：
    #     safe('我主力买了5万')    -> 拦（我 被 PRON_RE 拦）
    #     safe('我留了 5万 备用')  -> 拦
    #     safe('另有 7389万 房产') -> 拦（无「主力」，仍拦）
    r"|主力|游资|机构席位)")

# **逐股/逐指数报价**语境（2026-11-06 加，与 `_AMT_CTX` 分开维护）：
# 「中际旭创 -9% 失守 500 元」「回落至 500 元下方」是公开行情，不是发送者
# 金额 —— 但 `AMT_RE` 的 `元` 分支会命中，`_safe_summary` 于是整句剔除，
# 读者在播报里看不到这只票的关键价位。
# ⚠️ 只收**报价专用动词**：刻意**不收**「跌破/降至/减至/回到」这类
# 与个人账户语义重叠的写法（「账户跌破 5万」就是真泄漏）。个人口径的
# 句子通常还带 BANNED 词（账户/净值/浮亏…），那一道在 AMT_RE **之前**
# 就拦下了，两层叠加才安全。
_AMT_QUOTE_CTX = re.compile(
    r"(?:失守|站上|涨至|跌至|回落至|报收|收报|报于|收于|现报|股价|收盘价)")

# ⚠⚠ 2026-11-06（复核后补）：**报价豁免必须看主语**。
#
# 「失守|跌至|涨至|收于」这批动词在**股价**和**账户余额**上是同一批词：
#   失守 500 元      → 公开行情（应放）
#   余额跌至 5万      → 个人金额（必须拦）
# 原判据只看「12 字内有没有报价动词 + 中间没有别的数字」，不看主语 ——
# `[A/B 实测修前]` `safe("余额跌至 5万")` = (True, None)，同族的
# 总资产/存款/积蓄/工资/年终奖/到手 全部新增放行。
# 而 BANNED 词表里**没有**这批词，所以上方注释说的「两层叠加才安全」
# 在这条路径上第二层压根不存在。
#
# 修法：子句里出现**个人资产名词**就取消报价豁免。
# 市场限定语（融资/两融/北向…）在前 6 字内时视为市场口径——
# 「融资余额 …」是公开数据，不能被这条误杀。
_AMT_PRIV = ("余额", "存款", "积蓄", "工资", "年终奖", "总资产",
             "到手", "零钱", "红包", "年薪", "月薪", "奖金",
             "家底", "现金", "余钱", "攒下", "存下", "剩下",
             # ⚠️ 2026-11-09（复核）：**「融资买入」是个人仓位动作，不是市场口径**。
             # 上方 `_AMT_PRIV_OK` 里有「融资」（为了放行「融资余额 1200 万元」），
             # 于是「融资买入 5万」也吃到了豁免 —— 而那是用自己的钱买股票。
             # `[实测]` 加了裸词「融资」之后，安全闸门基线直接报
             # 「拦截[金额(融资买入 是个人口径)]: 融资买入 5万 <\- 漏网!」
             # ⚠️ 2026-11-09（复核）：**只用复合词，不用裸词**。
             # 第一版写了裸「买入/卖出」，`[A/B 实测]` 立即误拦：
             #   「北向买入 5万元」被当成个人金额（它是公开资金数据）。
             # 原因：「北向」在 `_AMT_PRIV_OK` 里（判“是不是个人钱”用），
             # 不在 `_AMT_CTX`（金额豁免用）—— 两张表各管一件事，混用就误伤。
             "融资买入", "融券卖出", "加仓", "减仓")
_AMT_PRIV_OK = ("融资", "融券", "两融", "北向", "南向",
                "沪股通", "深股通", "市场", "港资", "瓶颈")


def _priv_in_clause(pre: str) -> bool:
    """子句里是否出现了**个人资产名词**（市场限定语除外）。

    纯判据，不改文本。为真＝这句话说的是“我自己的钱”，
    报价语应豁免不得生效。
    """
    # ⚠⚠ 2026-11-08（复核）：必须检**所有**出现位置。
    # 原写 `pre.find(_w)` 只查第一次出现 —— 于是这句话里同时有两个「余额」时：
    #   '融资余额大增，规模创纪录，余额只剩 5000 元'
    # 第一个带「融资」限定语 → `continue` 跳过整个词 → **第二个根本没看**，
    # 返回 False（“不是个人钱”）。目前被三道联合约束兜住（`[实测]`：
    # 12 字窗口把「规模」切出、切句符把句子断开），但那是
    # **守住了**而非**判对了** —— 判据本身没找到第二个词。
    # `_AMT_PRIV_OK` 里的「市场」一旡对否，这里改成逐个出现位置判。
    for _w in _AMT_PRIV:
        _start = 0
        while True:
            _i = pre.find(_w, _start)
            if _i < 0:
                break
            _head = pre[max(0, _i - 6):_i]
            if not any(_q in _head for _q in _AMT_PRIV_OK):
                return True        # 有一处不带市场限定语 → 就是个人钱
            _start = _i + 1
    return False

# 计划窗口用语。prompt 的 deadline 规则里有一段**逐字**的禁令：
#   「措辞必须是市场语言的「观察期/时间节点」，**绝不能出现「本轮窗口」
#     「本窗口」「窗口最后一日」「计划窗口」这类字样** —— 它们会向群里的
#     每个读者暴露「发送者有一份带截止日的内部操作计划」」
# 但代码侧原先**没有对应的闸门** —— 这四种写法里只有「窗口最后一日」
# 恰好被 PLAN_TENSE_RE 的分支命中，另外三种全部漏网。
# 实测（2026-09-27）：
#   "**触发** 今天本轮窗口，注意节奏"  -> ✅放行（漏网）
#   "**触发** 今天本窗口，注意节奏"    -> ✅放行（漏网）
#   "**触发** 今天计划窗口，注意节奏"  -> ✅放行（漏网）
#   "**触发** 今天窗口最后一日…"       -> ❌拦截（唯一被拦下的）
# prompt 是"请求"，闸门是"执行" —— 只有 prompt 禁止而闸门放行时，
# 规则的实际合规率完全取决于 AI 的自觉（历史事故：09-24 13:42 那条
# 「今日本轮窗口最后一日」**已真实投递到群**，见 history/pushes.jsonl）。
#
# ⚠️ 「本窗口」必须排除「日本窗口」—— "日本窗口期" 是正常财经措辞，
# 不能因为含"本窗口"三个字就整条拦下。用负向后视断言排除。
#
# ⚠️ 2026-10-25 全维度审查实测出两个漏网面，已修：
#   ① 数量词只写 `[一]?`，阿拉伯数字可穿：`窗口最后 1 日` / `窗口最后1天`
#      全部放行。改为 `[0-9０-９一二三四五六七八九十]?`。
#   ② 「本周期」完全不在正则里，而 analyze.py 的 deadline 注释却写着
#      「现在 safe() 的 WINDOW_RE 会把这类措辞拦下来（含"本周期"）」——
#      注释声称的防线不存在。`今天本周期最后一天` 实测放行。
#      「本周期」与「本窗口」同性质（暴露发送方有内部周期计划），必须拦。
#      ⚠️ 必须排除「本周期**货**」——「本周期货市场走强」是正常财经措辞
#      （本周 + 期货），整串含"本周期"却不是本义。用负向前瞻 `(?!货)` 排除
#      （实测：加之前 '本周期货市场走强' 被误拦）。
#   实测确认**不会误伤系统自身输出**：`观察期最后一日`（detect 的事件标签、
#   brief 的日期提示）不含上述任一形态，加这两条后仍放行。
WINDOW_RE = re.compile(
    r"本轮窗口|计划窗口|窗口\s*最后\s*[0-9０-９一二三四五六七八九十]?\s*[日天]"
    r"|(?<![日])本窗口|本周期(?!货)"
)

# 敞口/仓位：不限方向（"敞口 61%"、"敞口约 61%"、"敞口偏高" 都要拦）
#
# ⚠️ 原先只认「敞口|仓位|(仍|还|已)(持有|重仓|满仓|空仓)」，实测**成数表述
# 全部放行**：占比约六成 / 占六成 / 减到三成 / 减到四成 / 剩余三成 /
# 减 1/3 / 减三分之一 / 降到四成。「降到四成」被拦纯属巧合 ——
# 命中的是 BANNED 里的「降至」，换成「降到」/「减到」即绕过。
# 成数（几成、几分之几）与百分比一样是仓位表述的核心形式，必须覆盖。
#
# ⚠️⚠️ **`a/b` 的日期误伤**（2026-10-10 修）：四个分支里只有 `a/b` 是
# **歧义**的 —— `成`/`分之`/`位数` 都不出现在日期里，而 `M/D` 形式的日期
# 是正文高频写法，尤其「至 10/7」「回落至 10/7」这类区间表述。
# `[实测]`：
#   「上证自 9/30 至 10/7 累计下跌 2.1%」 -> ❌拦截（命中 '至 10/7'）
#   「恒生科技较 9/29 回落至 10/7 的 4194」-> ❌拦截
# 后果不是"少一条推送"这么轻：`produce_text` 命中后**会再发起一次完整
# AI 调用**去重写（prompt 里还明说"上一版因出现禁用词「至 10/7」被拦截"，
# 把日期当成敏感词喂给模型），重写仍不过就**退化成兜底模板**
# —— 一条正常行情播报因写了日期而丢掉 AI 分析。
#
# 修法：把 `a/b` 单独拆出来，只认**无歧义的仓位限定词**。
# 原先把 `至|到|近|超` 与 `减|降|占|约` 混在同一组里，而 `至`/`到` 恰恰是
# 日期区间（"自 X 至 Y"）最常用的介词 —— 歧义全由它们引入。
# 拆开后：`减/降/占/约/升/增/加/留/剩/投/为/余` 仍带 `a/b`
# （「减 1/3」「占比约 2/3」），而 `至/到` 只带**无歧义**的
# `成|分之|位数`（「减到四成」「降至三分之一」）—— 那三支本就不可能是日期。
# 代价：「加仓至 1/2」这类"`至` + 纯分数"不再被拦。**这个代价是有意选的**：
# 漏一个仓位数只是少拦一句，误拦一个日期会毁掉整条推送（见上）。
# 且实务上 `至/到` 引出的比例几乎总写成「成」或「分之」。
_ST_AMBIG = r"占|约|近|超|减|降|升|增|加|留|剩|用|投|为|余"
_ST_SAFE = r"占|约|近|超|减|降|升|增|加|留|剩|用|投|到|至|为|余"
# ⚠️ 数字类必须含**全角** ０-９（2026-10-30 修，实测绕过）。
# `_STATE_AB_RE` 那支早就有全角（2026-10-14 踩过 `减１/３`），但
# 成/分之/位数三支与「占比+约数」支用的是本常量，仍是半角 ——
# `[实测]` `safe('占比约６成')` 返回 (True, None)，全角一位数字
# 就把"仓位占比"整句放行。中文输入法与 LLM 输出里全角数字都常见，
# 与那次的 `减１/３` 是同一类绕过面，只是当时只修了 a/b 那一支。
_ST_NUM = r"[0-9０-９" + _CN_NUM + r"]"
# `a/b` 分数两侧允许夹 markdown 强调符 / 词内分隔符 / 空白（2026-10-25 修）。
# ⚠️ 这是一处**真实绕过面**，不是洁癖：
#   `_mask()` 把 `/`（U+002F）当"词内分隔号"剥掉（见 _MASK_CHARS_EXTRA），
#   于是 `减 1/3` 规范化后变成 `减13` —— **`a/b` 分支在规范化文本里恒不可达**；
#   而原文侧 `\s*` 只吃空白、不吃 `*`，`减**1/3**` 里斜杠紧邻 `*` 就匹配不上。
#   两个变体都不命中 → 「减**1/3**」直接放行（实测，优化前的备份版同样放行，
#   属存量缺陷）。AI 正文用 `**` 强调是常态，等于一键绕过仓位闸门。
# 修法：把 `\s*` 换成"空白 + markdown 强调符 + 词内分隔符"的字符类，
# 并显式吃全角斜杠 `／`（U+FF0F，原先 `减 1／3` 也放行）。
# ⚠️ 全角斜杠要从分隔符集合里**排除**，否则它会被 SEP 吞掉、`[/／]` 反而匹配不到。
_ST_SEP_CHARS = (" \t\r\n" + _MASK_MARKDOWN
                 + "".join(_MASK_CHARS_EXTRA)
                   .replace("／", "").replace("/", ""))
_ST_SEP = "[" + re.escape(_ST_SEP_CHARS) + "]*"
# 「动作仓词 + 分数」的限定词（2026-10-26 补，实测 4 个漏网形态）：
#   `减仓 1/3`、`建仓 1/4`、`加仓 1/2`、`港股科技减仓 1/3` 全部放行 ——
#   单字「减」被「仓」隔开，`(?:减)\s*1` 接不上。这些词后面直接跟 a/b
#   分数时**必然**是仓位表述（「加仓 1/2」不可能是日期），纯收紧、零歧义。
# ⚠️ 日期形态「近 10/8」不经过这支（近 不在表里，靠数值过滤放行）。
_ST_ACTION = r"减仓|加仓|建仓|清仓|调仓|补仓|平仓|空仓|满仓|重仓"
# 「仓位动词 + 至/到 + 分数」（2026-10-26 补，`调仓至 1/2` 实测放行）：
# 当年（2026-10-10）把 至/到 从限定词里整体摘掉，理由是"误拦日期会毁掉
# 整条推送"——那时没有数值过滤，`至 10/7` 与 `至 1/2` 同拦。现在过滤在：
# 分子≥分母或分母>12 的日期（10/8、10/23、12/31）天然放行，歧义只剩
# M<D≤12 的「月/日」形态。而本支的动词表收窄到**仓位动词**（减/降/留/
# 剩/用/投/加/建/清/调/补/平），「涨至 1/5」「收在 1/5」不在表里照常
# 放行；「减至 1/5」读成"减到1月5日"语义不通（"减"不带日期宾语），
# 拦是对的。故当年"有意选的代价"在动词收窄 + 数值过滤之后不再成立。
_ST_VERB_TO = (r"(?:减|降|留|剩|用|投|加|建|清|调|补|平)仓?"
               r"\s*[至到]\s*")
# 「成/分之/位数」三支的**仓语境**要求（2026-10-14，09:19 实测）：
# `约\s*数字成` 会命中「涨跌家数**约两成**」「成交额**约八成**来自科技」
# 这类纯市场约数 —— 每次假阳性触发一次完整 AI 重写（重写又撞词就丢整轮
# AI 退兜底），09:25 盘前简报实测多付 30s。修法：三支加**子句级前瞻**，
# 要求同子句（按 ，。；！？切分）内出现 仓|敞口 才拦 —— 仓位分数几乎
# 总与仓位词同句（「仓位约三成」「敞口约六成」「底仓约五成」），
# 而市场约数不带仓词。真泄漏里唯一无仓字的形态是「占比 + 数字成」
# （memory 实录「科技方向占比约六成，计划降到四成」），单列一支：
# 「占比」两字连写后跟约数 → 拦；「占 X 成 权重」形态不同（占比不连写）
# → 不命中，指数构成可以正常写（「恒指约占七成权重」放行）。
_STATE_CTX = r"(?=[^，。；！？]*[仓敞])"
_STATE_PREFIX = r"[^，。；！？]*?"
STATE_RE = re.compile(
    r"敞口|仓位"
    r"|(?:仍|还|已|未|继续|计划|准备|打算)\s*(?:持有|重仓|满仓|空仓|清仓)"
    # ① 有歧义的 `a/b`：只认无歧义限定词（**不含** 至/到）。
    #    ⚠️ 数字类含全角 ０-９（2026-10-14 实测 `减１/３` 全角放行）——
    #    显式 [0-9] 不吃 Nd 全角，中文输入/LLM 输出全角数字常见。
    #    ⚠️ `_ST_SEP` 而非 `\s*`（2026-10-25）：见其定义处的绕过说明。
    #    ⚠️ 2026-10-26：这一支**拆出去**成 `_STATE_AB_RE` 单独判 ——
    #    日期（`近 10/8`、`为 10/23`，生产各真实误拦过 2/1 次）与仓位
    #    分数（`减 1/3`）在字面上区分不了，必须在命中后按
    #    「分子 < 分母 且 分母 ≤ 12」过滤，正则做不了数值比较。
    # ② 成/分之/位数：必须仓语境（见 _STATE_CTX；_STATE_PREFIX 允许仓词
    #    与约数之间隔任意非标点文字，如「底仓**约**五成」）
    r"|" + _STATE_CTX + _STATE_PREFIX + r"(?:" + _ST_SAFE + r")\s*"
    r"(?:" + _ST_NUM + r"{1,4}\s*成"
    r"|" + _ST_NUM + r"{1,4}\s*分之[" + _CN_NUM + r"0-9０-９]{1,4}"
    r"|" + _ST_NUM + r"{1,4}\s*位数)"
    # ③ 「占比」连写 + 约数：仓位专用词，无歧义。
    #    ⚠️ % 分支要求**原文**即「占比 NN%」相邻且带小数点/符号？都不行 ——
    #    2026-10-15 实测（watch.log 当天 9 次「重写：命中禁用词 '占比NN%'」）：
    #    系统**自己的数据段**就在教 AI 写「主力占比 +7.7%」（analyze.py
    #    资金段/热点段自产「占比 +7.7%」表述），AI 照写后被 ③ 的 % 分支拦下
    #    → 每次触发一次无谓重写。且 _mask 剥掉空格+符号后规范化文本拼出
    #    「占比77%」命中 —— 原文侧反而不匹配（% 后置），是规范化拼接
    #    制造的假命中。修法：% 分支整体删除 —— 百分数是市场数据的高频
    #    正确表述（占成交额 -4.2%）；仓位泄漏的中文口径（占比约六成/
    #    占比六成）仍由 成/分之 分支拦截，另有 ② 支仓语境 + BANNED 词表兜底。
    r"|占比\s*(?:约|近|超)?\s*" + _ST_NUM + r"{1,4}\s*(?:成|分之)"
    # ④ 「仓位词 + 一半/减半」（2026-10-30 补，实测放行）：
    #    `减仓一半`、`仓位减半`、`底仓砍半` 全部漏网 —— ③ 支只认
    #    成/分之，② 支只认数字+成，「一半」不在任何一支里。
    #    ⚠️ 锚必须是**显式仓位词**，不能复用 ② 支的 `_STATE_CTX` 宽判据：
    #    那支只要求同子句出现「仓」字，而「仓库库存减半」也满足它 ——
    #    库存是**市场数据**，误拦一次就要白跑一轮 AI 重写。
    #    显式词表（库存/仓储 不在其中）天然不会命中这类句子。
    r"|(?:仓位|底仓|持仓|空仓|满仓|半仓|重仓|清仓|减仓|加仓|建仓|调仓|"
    r"补仓|平仓|敞口)\s*(?:砍|减|降|剩|留|用|投)?\s*"
    r"(?:一半|半数|减半|砍半|大半|小半)"
    # ⑤ 仓位动作 + 至/到 + 百分数（2026-11-05 补，P1 合规）：
    #    `减仓至 30%`、`仓位降到 60%` 完整漏网 —— 2026-10-15 为救
    #    「主力占比 -7.7%」（系统自产数据段的高频表述）删掉了 ② 的 % 分支，
    #    动作型百分数（真正的仓位指令）随之一起放行。
    #    二者区别在**动作 + 至/到**：「占比 ±7.7%」「成交额增加至 15%」
    #    是市场数据（无仓位动作），放行；「减至 30%」「降到 60%」是指令。
    #    沿用 ② 的仓语境要求（同子句有 仓|敞 才拦）：「减仓至 30%」的仓字
    #    在动词里天然满足；「占比增加至 15%」不带仓词，照常放行。
    r"|" + _STATE_CTX + _STATE_PREFIX + _ST_VERB_TO
    + r"[0-9０-９]{1,3}(?:\.[0-9]+)?\s*(?:%|％)"
)

# `a/b` 仓位分数（2026-10-26 从 STATE_RE ① 支拆出）：
# 日期与分数字面同形，命中后必须按「分子 < 分母 且 分母 ≤ 12」过滤 ——
# `近 10/8`（10>8）、`为 10/23`（分母 23>12）、`更新为 10/1`（10>1）
# 是日期，放行；`减 1/3`、`约 2/3`、`用 1/4`、`约 3/10` 是仓位，拦截。
# 生产实据：`[10-14 13:59:53]`/`[10-15 09:27:46]` 两次 `重写：命中禁用词
# '近 10/8'`、agent 推送一次 `为 10/23` —— 每次白付一轮 AI 重写。
# 理论漏点：分母 >12 的真仓位分数（「减 13/20」）—— 实务上仓位分数
# 几乎总用 ≤12 的分母（成/半/三成，或 1/3、1/4、3/10）。
# `_ST_SEP` 的由来（防加粗绕过）见其定义处注释。
# 两个分支（各有自己的捕获组对）：
#   ① `_ST_AMBIG`（含单字 减/加/用…）或 `_ST_ACTION`（动作仓词 减仓/建仓…）
#      直接接分数 —— `减仓 1/3` 里「仓」字隔开单字「减」，靠动作仓词兜住；
#   ② `_ST_VERB_TO`（仓位动词 + 至/到）接分数 —— `调仓至 1/2`。
#      「涨至 1/5」「收在 1/5」不在动词表里，照常放行。
_STATE_AB_RE = re.compile(
    r"(?:(?:" + _ST_AMBIG + r"|" + _ST_ACTION + r")" + _ST_SEP
    + r"([0-9０-９]{1,2})" + _ST_SEP + r"[/／]" + _ST_SEP
    + r"([0-9０-９]{1,2})"
    r"|" + _ST_VERB_TO + _ST_SEP + r"([0-9０-９]{1,2})" + _ST_SEP
    + r"[/／]" + _ST_SEP + r"([0-9０-９]{1,2}))")
_AB_FW = str.maketrans("０１２３４５６７８９", "0123456789")

def _state_ab_hit(v):
    """在 v 里找**真仓位分数**形态的 a/b；命中返回原串，否则 None。"""
    for _m in _STATE_AB_RE.finditer(v):
        # 两支各带一对捕获组，取命中的那一对做数值过滤
        _a, _b = ((_m.group(1), _m.group(2)) if _m.group(1) is not None
                  else (_m.group(3), _m.group(4)))
        _n = int(_a.translate(_AB_FW))
        _d = int(_b.translate(_AB_FW))
        if _n < _d and _d <= 12:
            return _m.group(0)
    return None

# ---------- 语义级结构约束（补词表的根本局限）----------
# 词表只能拦"恰好用了那个字"的表述。以下这类句子不含任何被拦词、
# 不匹配任何正则，却完整描述了持仓状态 —— 实测全部放行：
#   「存储方向已于 9/21 处理完毕，目前科技方向占比约六成，计划降到四成。」
#   「浮盈部分逢反弹减仓」「底仓不动」「已落袋」「待提交」「按计划执行减仓」
# 根因是约束本身是**语义级**的（"不得透露发送者的持仓与操作安排"），
# 而实现是字面词黑名单。补词表会永远滞后于措辞变化，故加一层结构约束：
# 拦截**「计划时态 + 操作动词」**的组合 —— 市场播报可以写「建议逢反弹减仓」
# （面向读者的建议），但不该出现「已/计划/本轮 + 减仓」这类发送者自己的安排。
PLAN_TENSE_RE = re.compile(
    # 计划窗口的时态本身：不含操作动词，却是最典型的计划内部表述。
    # 实测 2026-09-24 13:42 那条**已真实投递到群**的推送正文就是
    # 「今日本轮窗口最后一日」—— prompt 明令 AI 开头第一句就点明它，
    # 而词表里没有任何一项能拦住。它暴露的是"发送者有一份带截止日的
    # 内部操作计划"，同样不该出现在面向全体群成员的消息里。
    r"(?:本轮|本窗口|本期|本阶段|这轮)\s*(?:窗口)?\s*(?:最后|截止|末|结束)"
    r"|(?:窗口|计划)\s*(?:最后一日|最后一天|截止日|结束日|到期日)"
    r"|(?:已|已经|计划|准备|打算|将要|本轮|本窗口|本期|这轮|今日内|明天|次日)"
    r"[^。；，、！？\n]{0,12}"     # ⚠️ 2026-10-27 修：不跨句读符 —— 防止「已破 20 日低，逢反弹分批减仓」这类市场判断被误拦（2026-10-27 生产三次误熔断根因之一）
    r"(?:处理|完成|执行|落实|减仓|加仓|建仓|清仓|赎回|申购|调仓|落袋|兑现|提交)"
    r"|(?:待|需|须|应当|要)\s*(?:提交|确认|执行|处理|完成)"
    r"|(?:按|依)\s*计划\s*(?:执行|操作|进行|减|加|清)"
)

# 「收益率」的**语境**判据（2026-10-30 从 BANNED 词表移出）。
#
# ⚠️ 为什么不能留在裸词表：债券口径的「美债 10 年期收益率」「国债收益率」
# 是**市场数据**，而这张表防的是「我的收益率 / 组合收益率」这类个人口径。
# 两者字面完全相同，词表分不开 —— `[实测]` 2026-10-23 09:31 整条 AI 正文
# 因它被判「AI 输出不可用(收益率)」退兜底模板；10-08 09:20 另有一次
# 命中后重写。而 `_ov_treasury` 刻意改用「利率」标签绕开，恰恰说明
# 把市场口径堵死是**误伤**，绕开只是权宜。
#
# 判据：命中处**前 8 字**出现债券语境词 → 放行；紧跟「曲线」也放行
# （收益率曲线是宏观术语）。个人口径（我的/组合/年化/今年以来 + 收益率）
# 前 8 字里没有任何债券词，照拦。
_YIELD_RE = re.compile(r"收益率")
_YIELD_CTX = re.compile(r"债|到期|票面|期限|国债|美债|中债|城投")

def _yield_ok(v, m):
    """该处「收益率」是不是**债券/利差口径**（市场数据）？"""
    return (v[m.end():m.end() + 2] == "曲线"
            or bool(_YIELD_CTX.search(v[max(0, m.start() - 8):m.start()])))

def _yield_hit(v):
    """在 v 里找**个人口径**的「收益率」；命中返回原串，否则 None。

    与 `_state_ab_hit` 同构：正则只能定位，语境只能逐命中判 ——
    把语境写进正则（如 `(?<!债)收益率`）挡不住「美债10年期收益率」
    （紧邻的前一个字是「期」不是「债」）。
    """
    for _m in _YIELD_RE.finditer(v):
        if not _yield_ok(v, _m):
            return _m.group(0)
    return None

def _yield_neutral(t):
    """把**债券口径**的「收益率」换成「利率」，专供 SOFT 词表匹配。

    ⚠️ 为什么 SOFT 也要修（2026-10-30 同步修）：SOFT 里有「收益」这个软词，
    而 `_hits(t, SOFT)` 是**子串**匹配 —— 「美债10年期收益率」照样命中
    「收益」，于是 `safe()` 判 False、走重写，重写仍写它就退兜底模板。
    只把「收益率」从 BANNED 移出**不够**：整条链上两处都要放行债券口径。
    SOFT 的「收益」本意是拦「收益 +12%」这类个人口径，与债券收益率无关。
    """
    out, last = [], 0
    for _m in _YIELD_RE.finditer(t):
        if not _yield_ok(t, _m):
            continue
        out.append(t[last:_m.start()])
        out.append("利率")            # 与 _ov_treasury 的标签口径一致
        last = _m.end()
    out.append(t[last:])
    # ⚠⚠ 2026-11-09（复核）：**研报口径的「每股收益」同理**。
    # SOFT 里有「收益」，子串匹配会把「每股收益 2.5 元」
    # 当成个人收益口径 —— 而它是研报里最常见的指标之一。
    # 只在这四个**整词**上做归一，不动裸「收益」本身（个人口径仍拦）。
    _r = "".join(out)
    for _w in ("每股收益", "每股流收益", "收益预测", "收益预期"):
        _r = _r.replace(_w, "指标")
    return _r

# ⚠⚠ 2026-11-08（复核）：**无单位裸数字是金额闸门的一个整类漏拦**。
# `AMT_RE` 每一个分支都要求紧跟单位/货币符号，而人写钱数时
# **常常不带单位**：`账上还剩 12000`。`[实测]` 七个结构正则全部 None，直接放行。
# （`账户还剩 12000` 能拦，只是因为「账户」恰好在 `BANNED` 里；`账上`不在。）
#
# 判据：**个人口径词 + 16 字内的 4 位以上裸数字**（同一子句）。
#   · 为什么要 4 位：指数点位与板块价位几乎都在 3 位以下
#     （站上 4200 / 跌破 380 / 涨幅 3.5），与个人金额在量级上自然分开。
#   · 后接「亿/万」的排除：那是市场口径（成交额 1.2 万亿。
#   · 市场限定语排除（融资余额/两融）：那是市场数据，不是我们的钱。
# 为什么不写成正则：市场限定语有 2 字也有 3 字，
# 变长 lookbehind 不可用；放进正则只能缩水。而且这里要逐命中判定，
# 与 `AMT_RE` 那段「不能只看第一个命中」是同一个理由。
_BARE_PRIV = ("账上", "账户", "卡里", "手里", "手头", "余额", "存款",
              "积蓄", "家底", "余钱", "现金", "还剩", "只剩", "攒下")
_BARE_QUAL = ("融资", "融券", "两融", "北向", "南向", "沪股通",
              "深股通", "市场", "港资", "规模", "存款准备金")
# ⚠️ `(?![\d.])` 不可省：没它的话 `\d{4,}` 会**回溯到更短的前缀**。
# `[实测]` 「余额 12000 亿元」：贪婪匹配「12000」→ 后接「亿」被
# `(?!\s*[亿万])` 否掉→ 回渀到「1200」→ 后一位是「0」，**不是** 亿/万 → 通过。
# 于是一条正常的市场表述被当成个人金额拦下。先管住数字尾巴。
_BARE_NUM_RE = re.compile(r"\d{4,}(?:\.\d+)?(?![\d.])(?!\s*[亿万])")
_BARE_SEP = "。；;，,、！!？?\n"


def _bare_amt_hit(t: str):
    """个人口径词 + 近距离的裸数字 → 返回命中串，否则 None。

    纯判据，不改文本。与 `_priv_in_clause` 分工不同：
    那个是「取消市场语境豁免」，这个是「直接判定为金额」。
    """
    for _w in _BARE_PRIV:
        for _m in re.finditer(re.escape(_w), t):
            # 市场限定语：「融资余额」「存款准备金」不是我们的钱
            _pre = t[max(0, _m.start() - 5):_m.start()]
            if any(_q in _pre for _q in _BARE_QUAL):
                continue
            _seg = t[_m.end():_m.end() + 16]
            # 只在**同一子句**里找（遇句读就停）——
            # 否则「余额不足。成交额 12500亿」会被误判。
            for _sep in _BARE_SEP:
                _i = _seg.find(_sep)
                if _i >= 0:
                    _seg = _seg[:_i]
            _mm = _BARE_NUM_RE.search(_seg)
            if _mm:
                return t[_m.start():_m.end() + _mm.end()]
    return None


def safe(t):
    """群聊内容闸门。返回 (是否安全, 命中的词)。

    ⚠️ 这是**字面词表 + 结构约束**，不是语义闸门。词表必然滞后于措辞变化，
    所以它只是最后一道兜底；prompt 里的禁止清单与这里的词表**必须同源维护**
    （两处独立维护必然漂移 —— 实测 prompt 明令禁止「收益/盈亏/成本价」，
    而 safe() 对它们零检查，唯一执行者是 AI 的自觉）。
    """
    if not t: return False, "empty"
    # 词表匹配走 _hits（原文 + 规范化），防 markdown/空白拆字绕过
    _w = _hits(t, BANNED)
    if _w: return False, _w
    # ⚠️ 正则闸门也必须跑**规范化文本**。
    # 原先只有 BANNED/SOFT 两个**词表**走了 _hits 的双匹配，五个正则
    # 一律 `RE.search(t)` 只测原文 —— 于是「markdown/空白拆字绕过」
    # 这一类缺陷在正则侧**原样存在**，而 memory 里那次修复只覆盖了词表。
    # 实测（2026-09-28，六种拆字 × 四个逐字禁词）：
    #   中间插空格 / 加粗 / 换行 / 全角空格 / 制表符
    #     -> WINDOW_RE 的四个禁词**全部漏网**
    #     -> PLAN_TENSE_RE 同样全部漏网
    #   例：「今天本 窗口，注意节奏」「今天**本窗口**，注意节奏」均放行
    # （首尾加粗不受影响 —— 那只改边界，不改词内部）
    # 危害与词表那次相同：prompt 逐字禁令形同虚设，合规率取决于 AI 自觉。
    # 修法：原文匹配**保持在前**（不误伤、行为与修复前一致），
    # 规范化文本再跑一遍，两者任一命中即拦 —— 与 _hits 的判据同构。
    # 返回的命中串优先取原文里的那个（便于日志排查）。
    _m = _mask(t)
    _variants = (t,) if _m == t else (t, _m)
    for _re_ in (AMT_RE, STATE_RE, PLAN_RE, PLAN_DAY_RE,
                 PLAN_TENSE_RE, WINDOW_RE, PRON_RE):
        for _v in _variants:
            if _re_ is AMT_RE:
                # ⚠️ AMT_RE 专属的市场语境排除必须**逐命中**判定，不能
                # `search()` 只看第一个命中就整条跳过。
                # `[实测]` 2026-10-16：`search()` 命中「成交额1.5万亿」→
                # 语境词命中 → `continue` **跳过整个 AMT_RE** → 同句里
                # 真正的个人金额「另留 5万 备用」「备好 ¥5000」全部放行：
                #   safe('成交额1.5万亿。另需备好5万。')  -> (True, None) ❌
                #   safe('市值 3 万亿，另留 ¥5000 备用。') -> (True, None) ❌
                # 而单独出现时（无市场金额垫背）能正常拦下。
                # 改为对**每一个**命中逐个判：命中处前 12 字内有市场语境词
                # 才豁免，否则拦下。任一未豁免的命中即整条拦。
                for _mm in _re_.finditer(_v):
                    _pre = _v[max(0, _mm.start() - 12):_mm.start()]
                    # ⚠️ 语境词必须与金额**同子句**才豁免：隔了句读符
                    # （。；，、！？）就是另一件事了。
                    # `[实测]` 2026-10-16：`净流出 28 亿，另留 5万 备用` ——
                    # 命中「5万」前 12 字含语境词「流出」，若只看窗口会把
                    # 个人金额当市场数据放行。按最后一个句读符切分后再找。
                    #
                    # ⚠️⚠️ 2026-11-06（全量复核 P0-2）：切句符集合原先只有
                    # 全角+半角的中文句读，**漏了换行与半角句点**，于是：
                    #   safe('净流出 28 亿\n另留 5万 备用') -> (True, None) ❌
                    #   safe('非农就业. 另留 5万 备用')     -> (True, None) ❌
                    #   safe('非农｡ 另留 5万 备用')        -> (True, None) ❌
                    # 而 prompt 明确要求「段内每句一行」—— **换行是常态
                    # 而非异常**，这条在真实输出形态下命中率很高。
                    # 更阴的是 `_mask()` 会把 `\n\r\t` 剥掉，所以规范化
                    # 那一路即使原文有换行也照样串句（两路都漏）。
                    # 补全：换行 + 半角句点 + 全角｡､ + 省略号 + 间隔号。
                    _cut = max(_pre.rfind(c) for c in _AMT_BREAK)
                    if _cut >= 0:
                        _pre = _pre[_cut + 1:]
                    _ctx = None
                    # ⚠️ 必须取**最近一个**语境词，不是第一个。
                    # `[实测]` 2026-11-06：取第一个时「失守 500 元后跌至 480 元」
                    # 会拿「失守」去解释 480 元，中间隔着 500 被判「不豁免」
                    # → 一条完全正常的多价位播报被拦（我第一版就栽在这）。
                    # 取最近的「跌至」，语境与金额才真正对得上。
                    for _crx in (_AMT_CTX, _AMT_QUOTE_CTX):
                        _ms = list(_crx.finditer(_pre))
                        if _ms and (_ctx is None or _ms[-1].end() > _ctx.end()):
                            _ctx = _ms[-1]
                    # ⚠️ 2026-11-06（P0-3）：语境词命中了还不够 —— 它必须
                    # **真的修饰这个金额**。原判据只看「命中金额前 12 字内有没有
                    # 语境词」，不看到底修饰谁，于是：
                    #   safe('非农 6.3 万另留 5万 备用') -> (True, None) ❌
                    #   safe('失守 500 元另留 5万 备用') -> (True, None) ❌
                    # 前一个「非农」修饰的是 6.3 万，后一个「失守 500 元」
                    # 是报价 —— 都跟后面那个个人金额无关。
                    # 判据：**语境词之后、本金额之前不能再出现数字**。
                    # 再出现数字说明中间隔了另一笔金额，语境词属于那一笔。
                    # `[实测]` 对以下三类全部正确：
                    #   放行：'非农 6.3 万'、'失守 500 元'、'非农 6.3 万、前值 2.9 万'
                    #   拦下：'非农 6.3 万另留 5万'、'失守 500 元另留 5万'
                    if (_ctx and not _AMT_BETWEEN_RE.search(_pre[_ctx.end():])
                            and not _priv_in_clause(_pre)):
                        continue            # 该命中是市场数据/行情报价，放行
                    return False, _mm.group(0)
                continue                    # 全部命中都带语境 —— 放行 AMT_RE
            if _re_ is PRON_RE:
                # 真实股票名用**同长度占位符**遮掉后再判人称（见
                # _WO_STOCK_NAMES）。⚠️ 不能删除（2026-12-07 S1 评审 P3）：
                # 删除会改变前后字符的邻接关系，lookbehind/lookahead 失准 ——
                # 「数据来自我乐家居我核实过」删名后变成「…自我核实过」，
                # 「自」紧贴真代词，`(?<![自])` 会把真·第一人称放行。
                # 占位符「□」不在任何排除集里，邻接语义不变；同长度替换
                # 让 m.group(0) 与原文字符逐字一致（真实命中不会落在占位符上）。
                _vt = _v
                for _nm in _WO_STOCK_NAMES:
                    if _nm in _vt:
                        _vt = _vt.replace(_nm, "□" * len(_nm))
                m = _re_.search(_vt)
                if m:
                    return False, m.group(0)
                continue
            m = _re_.search(_v)
            if not m:
                continue
            return False, m.group(0)
    # `a/b` 仓位分数：放在结构正则循环**之后**逐命中判 ——
    # 「减 1/3」若同时命中 STATE_RE 的「仓位」词，先按词表命中
    # （命中串更利于日志排查）；只有词表/其它正则都放行时才轮到它。
    for _v in _variants:
        _ab = _state_ab_hit(_v)
        if _ab:
            return False, _ab
    # 「收益率」语境判据（2026-10-30，从 BANNED 移出，见 _YIELD_RE）。
    for _v in _variants:
        _yh = _yield_hit(_v)
        if _yh:
            return False, _yh
    # 软词放最后：它们最容易被误伤（财经标准用语），
    # 命中后由 push() 的降级链**剔除含该词的句子**再推，而不是整条丢弃。
    #
    # ⚠️ 2026-10-16 复核（P0）：原文本身可能含**孤立代理码点**（Cs 类，
    # `news._flat()` 按 .strip() 处理、不断字符边界；数据源转义残留 / AI
    # 输出截断都可能引入）。`safe()` 对它放行，而 `analyze.push()` 的
    # `_body.encode("utf-8")`（analyze.py:541）直接抛 UnicodeEncodeError ——
    # 被 `_boot()` 捕成 [BOOT] 后 push() 不返回、批次回滚、下一轮复现。
    # 这里在闸门入口**显式拒绝**（而不是静默替换）：代理码点不是合法的
    # 自然语言内容，出现即上游数据有问题，应触发重写而不是被放行。
    if any(0xD800 <= ord(_c) <= 0xDFFF for _c in t):
        return False, "孤立代理码点(Cs)"
    # ⚠️ SOFT 走 `_yield_neutral(t)` 而不是原文（2026-10-30）：软词表里有
    # 「收益」，「美债10年期收益率」会命中它 —— 债券口径的市场数据必须
    # 与「个人收益」区分开，否则整条 AI 正文照样被打回重写。
    _w = _hits(_yield_neutral(t), SOFT)
    if _w: return False, _w
    # ⚠⚠ 2026-11-08（复核）：裸数字金额。放在**所有结构正则之后** ——
    # 它是最宽的一条（不要求单位），放在前面会抢掉后面那些
    # 带语境豁免的判定机会。两个变体（原文/规范化）都跑。
    for _v in _variants:
        _b = _bare_amt_hit(_v)
        if _b:
            return False, _b
    return True, None

