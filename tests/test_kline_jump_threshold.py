"""K线"损坏校验"的阈值不能把真实行情判成坏数据（2026-12-01 实测误伤）。

## 现场

日志：`K线源异常(1.000688 第119根波动过大)，弃用`

`1.000688` 是科创50。查真实数据（腾讯 qfqday）：

    2026-11-26  1177.480 开 / 1169.990 收 / 1202.310 高 / 1156.570 低
    2026-11-27  1177.480 开 / 1346.250 收 / 1347.620 高 / 1174.130 低
    —— 单日 +15.1%，前后日完全自洽，是真的

而校验阈值原本是 `> 0.15` —— 恰好被这一天越过。后果：`_kline_closes`
返回 None → `ewma_sigma` 回退静态值 → 紧急推送的阈值判定基于错误的 σ。

A 股主板涨跌停是 10%，但**科创50成分股是 20% 涨跌停**，指数单日 15%+
完全可能。阈值 15% 对科创板/创业板是结构性错误。

## 判据

· 15~30% 的真实跳变必须**放过**
· >30% 仍要判坏（A 股指数单日不可能 30%）
· 两端的取舍方向：宁可放过极端真行情，也不能把真数据判成坏的 ——
  判坏是**静默失去波动率**（回退静态值，看起来一切正常），
  放过最多是 σ 偏大、少一次紧急推送（可恢复、可察觉）
"""
import io
import os
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_kjump_")
os.environ["MW_DIR"] = _SANDBOX
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


import marketlib as M  # noqa: E402
import alert  # noqa: E402

# 用桩替换 curl 调用，直接喂构造的 K 线
_src = io.open(os.path.join(_ROOT, "src", "alert.py"), encoding="utf-8").read()

# 1. 阈值必须 > 0.15（否则复现误伤）
check("> 0.30" in _src,
      "损坏校验阈值又回到 0.15 或以下 —— 科创50 2026-11-27 那天 +15.1% "
      "会被判成坏数据（真实行情，前后日自洽）")

# 2. 阈值不能大到形同虚设
_i = _src.index("> 0.30") if "> 0.30" in _src else -1
check(_i > 0, "找不到阈值判定")
check("0.30" in _src[_i - 200:_i + 200], "阈值判定上下文异常")



# 3. 用**真实数据**验证：科创50 在 2026-11-27 确实涨了 15.1%，
#    修复后必须能取到序列（修复前这里返回 None）。
#    这条是端到端的 —— 不靠桩，也不靠源码字符串，直接问"它现在能不能取到"。
#    ⚠️ 活网取数在 run_all 并行负载下会偶发腾讯 WAF 挑战页（瞬时；实测
#    2026-12-09 15:45 全量门禁红、单跑立即正常）——有界重试 3 次（共约
#    6s），仍取不到才判失败；真故障（改坏了/源长期不可用）重试也过不了。
_px = None
for _try in range(3):
    _px = alert._kline_closes("1.000688", 130)
    if _px is not None and len(_px) >= 100:
        break
    if _try < 2:
        time.sleep(2 + 2 * _try)
if _px is None or len(_px) < 100:
    # ⚠️ 2026-12-22：这里曾经无条件判失败，于是「本机被腾讯风控」与
    # 「我们把 `_kline_closes` 改坏」在门禁里长得一模一样 —— 前者是源侧
    # 状态（共享出口、WAF 挑战页），后者才是要拦的回归。用**同一条取数路径**
    # 直接问源：拿不到 = 源侧不可达（降级并明确说出来，不假装验过）；
    # 拿得到却仍返回 None = 我们的代码坏了（照旧判失败）。
    _raw = None
    try:
        _raw = M._tx_kline_fetch(alert.TX_KLINE.format(code="sh000688", n=130),
                                 "sh000688")
    except Exception:
        _raw = None
    if not _raw or len(_raw) < 100:
        print(f"⚠️  活网 K线源此刻不可达（腾讯侧风控/超时，原始返回 "
              f"{type(_raw).__name__} len={len(_raw or [])}）—— 本项降级为"
              f"源码阈值断言，**端到端这条本轮没验到**（见 "
              f"docs/process/2026-12-22-project-audit.md）")
    else:
        check(False, f"源侧能返回 {len(_raw)} 条日K，`_kline_closes` 却给 "
                     f"{_px!r} —— 是代码坏了，不是网络问题")
else:
    check(True, "活网 K线可取")

# 4. 阈值上界仍要有约束：源码里必须是 0.30，不能改成 1.0 之类
import re as _re
_m = _re.search(r"abs\(px\[i\]/px\[i-1\]-1\)\s*>\s*([0-9.]+)", _src)
check(_m is not None, "找不到损坏校验的阈值表达式（结构变了）")
_thr = float(_m.group(1))
check(0.20 <= _thr <= 0.50,
      f"损坏校验阈值 {_thr} 不在合理区间 [0.20, 0.50] —— "
      "太小会误伤真实行情（科创50 曾 +15.1%），太大则形同虚设")

print(f"ALL PASS ({_ok} 断言)")
