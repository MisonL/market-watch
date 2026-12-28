"""计划取消后 `[计划窗口]` 的三态判据：显式空表合法、键丢了才是事故。

背景（2026-12-28）：用户说「取消我的计划吧，清理掉」，把
`conf/sectors.json` 的 `deadline_dates` 清成 `[]`。但旧判据是
「`deadline_dates` 为空 → ❌ 并置 ok_all=False」—— 照旧会**每天报红并推群**，
把用户的选择当成故障（假红）。而简单改成"空表永远正常"又会丢掉判别力：

`webui.cfg_deadline_dates()` 在**读不到/形状坏**时也返回 `[]`（P1/P4 修过的
静默失效形态），于是下面三种真事故都会伪装成"已取消"：
  a. `deadline_dates` 键整个不见了（配置被覆盖/丢档）
  b. 值写成裸字符串 `"2027-01-05"`（被逐字符遍历/回空）
  c. 值是 list 但有元素不是 ISO 日期
判据必须读**原始 JSON** 分四态，这就是本文件钉住的东西。
"""
import os, sys, json, datetime, tempfile, atexit, shutil
if "MW_DIR" not in os.environ:
    _td = tempfile.mkdtemp(prefix="mw_t_")
    os.environ["MW_DIR"] = _td
    atexit.register(shutil.rmtree, _td, ignore_errors=True)
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "src"))
import selfcheck as SC

_ok = 0
def check(cond, msg):
    global _ok
    assert cond, "❌ " + msg
    _ok += 1

_T = datetime.date(2026, 12, 28)
_OPEN = lambda d: True
_HOL = lambda d: False

# ---------- 1. 取消 = 显式空表 → ℹ️ 不置红 ----------
_red, _ln = SC._deadline_verdict([], _T, _OPEN)
check(_red is False, f"显式空表仍置红（取消计划后每天都会假红）: {_ln}")
check(any("已取消" in x for x in _ln), f"没说明是『已取消』（读者会以为坏了）: {_ln}")

# ---------- 2. 键丢了 → 置红（与『已取消』在 config() 里同为空，只有原始 JSON 分得开） ----------
_red, _ln = SC._deadline_verdict(SC._DL_NO_KEY, _T, _OPEN)
check(_red is True, f"deadline_dates 键丢失没被报出来（配置丢档伪装成已取消）: {_ln}")
check(any("deadline_dates" in x and "没有" in x for x in _ln),
      f"键丢失的说明没指名道姓: {_ln}")

# ---------- 3. 形状坏（裸字符串 / 非 list） → 置红 ----------
for _raw, _why in (("2027-01-05", "裸字符串"),
                   (2027, "数字"),
                   ({"a": 1}, "dict")):
    _red, _ln = SC._deadline_verdict(_raw, _T, _OPEN)
    check(_red is True, f"{_why} 形状没报红（cfg_deadline_dates 会静默回空）: {_ln}")
_red, _ln = SC._deadline_verdict("2027-01-05", _T, _OPEN)
check(any("list" in x for x in _ln), f"形状坏的消息没说是形状问题: {_ln}")

# ---------- 4. 真有日期：未来的照旧 ✅ ----------
_red, _ln = SC._deadline_verdict(["2027-01-05"], _T, _OPEN)
check(_red is False, f"合法未来截止日被报红: {_ln}")
check(any("2027-01-05" in x and "天后" in x for x in _ln), f"没给出下一个截止日: {_ln}")

# ---------- 5. 落在休市日 → 置红（2026-09-27 的教训：国庆那天 analyze 早退） ----------
_red, _ln = SC._deadline_verdict(["2026-10-01"], datetime.date(2026, 9, 27), _HOL)
check(_red is True, f"休市日截止日没报红（当天一条提醒都不会有）: {_ln}")
check(any("休市日" in x for x in _ln), f"休市日的说明不对: {_ln}")

# ---------- 6. 全部过期 → ⚠️ 不置红（2026-10-02 的假红教训） ----------
_red, _ln = SC._deadline_verdict(["2026-11-20"], _T, _OPEN)
check(_red is False, f"全部过期又置红了（计划结束后的日常状态会天天假红）: {_ln}")
check(any("已过期" in x for x in _ln), f"没标已过期: {_ln}")

# ---------- 7. 元素不是 ISO 日期 → 置红 ----------
_red, _ln = SC._deadline_verdict(["2027-13-45"], _T, _OPEN)
check(_red is True, f"坏日期元素没报红（永远不会匹配）: {_ln}")
_red, _ln = SC._deadline_verdict(["2027-01-05", ""], _T, _OPEN)
check(_red is True, f"空字符串元素没报红: {_ln}")

# ---------- 8. 接线：自检必须读**原始** sectors.json（config() 会把缺键/坏形状吞成空） ----------
_src = open(os.path.join(_HERE, "..", "src", "selfcheck.py"), encoding="utf-8").read()
check("_deadline_verdict(" in _src and "_DL_NO_KEY" in _src,
      "自检没接 _deadline_verdict / _DL_NO_KEY")
_blk = _src[_src.index('print("\\n[计划窗口]")'):]
_blk = _blk[:_blk.index("# 14d)")] if "# 14d)" in _blk else _blk[:1200]
check("_M2._load_json(_M2._CFG_PATH" in _blk,
      "自检读的是 config() 而不是原始 sectors.json —— 分不出『已取消』与『键丢了』")
check("deadline_dates" in _blk, "接线里没取 deadline_dates 这个键")

# ---------- 9. 仓库配置已落地（取消必须是**显式**空表，不能是删键） ----------
_cfg = json.load(open(os.path.join(_HERE, "..", "conf", "sectors.json"),
                      encoding="utf-8"))
check("deadline_dates" in _cfg, "sectors.json 里没有 deadline_dates 键了（应留键 + 空表）")
check(_cfg["deadline_dates"] == [], f"sectors.json 的 deadline_dates 不是空表: {_cfg.get('deadline_dates')}")
check("已取消" in (_cfg.get("_说明") or "") or "[]" in (_cfg.get("_说明") or ""),
      "sectors.json 的 _说明 还在讲『留空报红』旧口径（会误导下次改配置的人）")

print(f"ALL PASS ({_ok} 个断言)")
