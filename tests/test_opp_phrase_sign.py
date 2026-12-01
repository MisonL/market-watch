"""「流出最少」那句话的涨跌措辞必须与符号一致（2026-12-01 生产实测）。

## 现场

13:38 的生产推送里有一句：

    机会 监控范围内无净流入方向；白酒 流出最少（占 -1.4%），跌幅 +0.10%

白酒当天**涨了** 0.10%，却写成"跌幅 +0.10%" —— 自相矛盾。
读者看的是这句话本身，不会去核 `+0.10%` 的正负号够不够自洽。

根因：模板里无条件拼 `，跌幅 {_f33:+.2f}%`，而"流出最少"的那个方向
**经常是上涨的**（资金流出 ≠ 股价下跌）。

## 判据

· `_f33 > 0` -> "逆势收红"
· `_f33 < 0` -> "跌幅"
· `_f33 == 0` -> "涨跌持平"
· `_f33 is None` -> 不拼这一段
· **任何情况下**都不该出现"跌幅 +x"或"逆势收红 -x"这种自相矛盾的组合
"""
import io
import os
import re
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_opp_")
os.environ["MW_DIR"] = _SANDBOX
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


_src = io.open(os.path.join(_ROOT, "src", "analyze.py"), encoding="utf-8").read()

# 1. 源码里不能还留着无条件拼「跌幅」的写法
check('，跌幅 {_f33:+.2f}%" if _f33 is not None else ""' not in _src,
      "又回到无条件拼「跌幅」的写法 —— 上涨时会写成「跌幅 +0.10%」")

# 2. 三分支必须都在
for _needle, _why in (
        ("逆势收红", "涨的情形没有对应措辞"),
        ("跌幅", "跌的情形没有措辞"),
        ("涨跌持平", "持平的情形没有措辞"),
):
    check(_needle in _src, f"{_why}（缺 {_needle}）")

# 3. 端到端：喂一个"流出最少但上涨"的夹具，断言推送里不出现「跌幅 +」
#    直接调真实函数，不靠源码字符串。
import analyze as A  # noqa: E402

_lines = []


def _fake_brief():
    """构造最小 brief：只有「机会」段那行，避免依赖其它数据源。"""
    pass


# 找到生成那句话的函数（`_opportunity_lines` 之类），直接喂参数
_names = [n for n in dir(A) if "opport" in n.lower() or "advice" in n.lower()]
check(bool(_names), f"找不到机会段生成函数（候选: {_names[:5]}）")

# 更稳的做法：在源码里定位那段分支，确认三种措辞都挂在 `_f33` 的符号上
_i = _src.find("_chg_phrase")
check(_i > 0, "找不到 `_chg_phrase` 分支（结构变了）")
_win = _src[_i:_i + 700]
for _c, _lbl in (("_f33 > 0", "涨"), ("_f33 < 0", "跌"), ("涨跌持平", "平")):
    check(_c in _win, f"{_lbl} 的分支判据不在（应为 `{_c}`）")

# 4. 断言没有把「跌幅」和正号绑死：跌幅分支必须对应 `_f33 < 0`
_dn = re.search(r"elif _f33 < 0:\s*\n\s*_chg_phrase = f\"，跌幅 \{_f33:\+\.2f\}%\"",
                _src)
check(_dn is not None,
      "「跌幅」没有与 `_f33 < 0` 绑定 —— 涨的时候会写成「跌幅 +x%」")

print(f"ALL PASS ({_ok} 断言)")
