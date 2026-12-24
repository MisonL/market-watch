"""板块名单残缺时，推送里必须标出来（2026-11-30 用户实报）。

## 现场

13:33 那条推送：

    关注板块：存储芯片 +5.21%（+69.7 亿）、半导体 +4.85%（+82.2 亿）…
    今日涨幅 TOP3：保健品 +2.24%

同一条消息里两套数据自相矛盾。真相是那一轮 `clist(m:90+t:3)` 完全取不到
（0 条）、行业只取到 2 条，候选池 `pool=2` —— "涨幅第一"其实只是"仅有的
两个板块里较高的那个"。而推送里一个字都没说。

`_sector_meta`（state/total）2026-11-29 就加好了，但**只有面板读了它**，
推送文案一次都没读。用户真正看的是推送 —— 于是这个能力在生产里等于不存在。

## 判据

  · `complete` -> 不加任何标注（不能每条推送都塞一句废话）
  · `partial`  -> 有实取行数（meta.got）时写出已取/总数；缺 got 的旧缓存
                 不写数字（pool 是过滤后候选数，不能冒充实取行数）
  · `unknown`/缺键 -> 必须说"未确认"（否则和"确定完整"长得一样）
  · 形状坏（`_sector_meta` 是 str/None）-> 不抛异常
"""
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_cov_")
os.environ["MW_DIR"] = _SANDBOX
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


from analyze import _chg_board, _sector_coverage  # noqa: E402


def _hot(state, total, pool, got=None):
    d = {"strong": [{"name": "保健品", "chg": 2.24}],
         "top_up": [{"name": "保健品", "chg": 2.24}],
         "top_dn": [{"name": "公交", "chg": -0.07}],
         "pool": pool}
    if state is not _MISSING:
        d["_sector_meta"] = {"state": state, "total": total}
        if got is not None:
            d["_sector_meta"]["got"] = got
    return d


class _MISSING_TYPE:
    pass


_MISSING = _MISSING_TYPE()


# 1. 完整时闭嘴
check(_sector_coverage(_hot("complete", 496, 496)) == "",
      "complete 时不该加标注（会变成每条推送一句废话）")

# 2. 部分：实取行数已知时必须给出两个数字
_out = _sector_coverage(_hot("partial", 496, 2, got=2))
check("2" in _out and "496" in _out, f"partial 没写出已取/总数：{_out!r}")
# ⚠️ 2026-12-15：缺口过一成时措辞升级为「名次不可用」（见
# `_sector_gap_severe`）—— 那比"不完整"更强，同样满足"必须说明含义"。
check("不完整" in _out or "仅供参考" in _out or "不可用" in _out,
      f"partial 没说明含义：{_out!r}")

# 2b. 旧缓存没有 got：实取行数不可核实，**不写数字** —— 拿 pool（过滤后
#     候选数）冒充正是「743/1063」口径混用的来源（2026-12-11 Codex 评审 P2）。
_out2 = _sector_coverage(_hot("partial", 496, 2))
check("2/496" not in _out2 and "496" not in _out2,
      f"缺 got 时仍拿 pool 冒充分子：{_out2!r}")
check("仅供参考" in _out2 or "不完整" in _out2,
      f"缺 got 时没说清名次不可信：{_out2!r}")

# 3. 键**存在但值未知**：必须说。这是生产方明确表态"我不知道"。
for _st in ("unknown", None):
    _o = _sector_coverage(_hot(_st, 0, 0))
    check(bool(_o), f"state={_st!r} 时没有任何提示 —— "
                    "读者无法区分「确定完整」和「根本不知道」")

# 3b. **键缺失**是另一回事：那是"调用方不参与完整度追踪"
#     （自检/单测手搓的 hot 夹具），不是"未知"。
#     唯一的**生产**生产者永远带这个键，所以推送路径上不会有缺失态；
#     给夹具一律加"未确认"只会把标注变成背景噪音。
check(_sector_coverage(_hot(_MISSING, 0, 0)) == "",
      "缺键被打成「未确认」—— 夹具会被噪音淹没，标注失效")

# 3c. 名单完整但成分股没取全：候选池仍是子集，名次依然不可信
_h_partial = _hot("complete", 496, 496)
_h_partial["members_unseen"] = 37
_o = _sector_coverage(_h_partial)
check("37" in _o, f"members_unseen 没进标注：{_o!r}")
check("仅供参考" in _o or "不完整" in _o, f"没说清楚名次不可信：{_o!r}")

# 3d. members_unseen=0 时仍要闭嘴（名单完整、全部评估过）
_h_ok = _hot("complete", 496, 496)
_h_ok["members_unseen"] = 0
check(_sector_coverage(_h_ok) == "", "全部评估过时仍加标注，成了噪音")

# 3e. `_sector_meta` 必须由 `analyze()` 自己带上，不能靠 `analyze_cached` 补
#     （2026-12-01：直接调 analyze() 的路径曾静默失去标注）
import hot as _hot_mod  # noqa: E402
_src = open(os.path.join(_ROOT, "src", "hot.py"), encoding="utf-8").read()
# ⚠️ 判据按**每条 return 语句**取（数括号到配对的 `}`），不是"从第一个
# `members_unseen` 起截 900 字符"：后者会在字典变长/新增返回路径时指到函数体
# 里别的地方去（2026-12-24 新增键时就指到了 `_score` 头上，红得莫名其妙）。
def _return_blocks(src, needle):
    out = []
    _i = src.index(needle)
    while True:
        _start = src.rindex("return {", 0, _i)
        depth, _j = 0, _start + len("return ")
        while _j < len(src):
            if src[_j] == "{":
                depth += 1
            elif src[_j] == "}":
                depth -= 1
                if depth == 0:
                    out.append(src[_start:_j + 1])
                    break
            _j += 1
        _n = src.find(needle, _i + len(needle))
        if _n < 0:
            return out
        _i = _n


_blocks = _return_blocks(_src, '"members_unseen":_unseen')
check(len(_blocks) >= 2,
      f"带 members_unseen 的 return 应该至少两条（正常路径 + 空池路径），"
      f"实得 {len(_blocks)} 条 —— 判据本身要复核")
def _code_only(_blk):
    """剥掉行内注释再判 —— 这个字典上面的注释里就写着 `r["_sector_meta"]`，
    不剥注释的话变异验证会把"真键被删掉"读成"还在"（第一次写这判据就被
    自己的注释骗过了：把 `"_sector_meta":_sm` 删掉，测试照样绿）。"""
    import re as _re2
    return "\n".join(_re2.sub(r"#.*$", "", _ln) for _ln in _blk.split("\n"))


for _bi, _b in enumerate(_blocks):
    check('"_sector_meta"' in _code_only(_b),
          f"第 {_bi + 1} 条 analyze() 返回路径没带 _sector_meta —— 直接调"
          f" analyze() 的这条路径会静默失去完整度标注（看起来完全正常）")

# 3f. members() 一条都没拉到必须返回 None（不是空集）
_m = _src.index("if not ids:")
_mtail = _src[_m:_m + 400]
check("return None" in _mtail,
      "members() 空结果没返回 None —— 会被当成『成分股太少』踢出候选池")

# 4. 段头真的带上了
_lines = _chg_board(_hot("partial", 496, 2, got=2), "top_up", "今日涨幅 TOP3")
check(bool(_lines), "涨跌榜没出内容")
check("496" in _lines[0], f"段头没带完整度：{_lines[0]!r}")

# 5. 形状坏不许抛
for _bad in ({}, {"_sector_meta": None}, {"_sector_meta": "x"},
             {"_sector_meta": {"state": "partial"}}, None, [], "s"):
    _sector_coverage(_bad)     # 抛异常即失败

print(f"ALL PASS ({_ok} 断言)")
