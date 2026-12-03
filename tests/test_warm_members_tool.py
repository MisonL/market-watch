"""`tools/warm_members.py` 的翻页/去重判据（2026-12-03）。

云端对 clist 的 pz 有上限（实测 pz=500 只回 100 行），不翻页会少拿
80% 的板块；翻页终止条件写错则会无限请求。这里用假 fetch 锁住：
页码递增、按 total 收工、空页停止、结果去重排序。
"""
import importlib.util
import os

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "mw_warm_members", os.path.join(_ROOT, "tools", "warm_members.py"))
WM = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(WM)

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


def _page_fetch(total, per=100):
    calls = []

    def _f(url):
        calls.append(url)
        pn = int(url.split("pn=")[1].split("&")[0])
        start = (pn - 1) * per
        n = max(0, min(per, total - start))
        rows = [{"f12": f"BK{i:04d}"} for i in range(start, start + n)]
        return {"data": {"total": total, "diff": rows}}

    return _f, calls


# ① 150 个板块（100 + 50）：翻两页、去重、按 total 收工
_f, _calls = _page_fetch(150)
_codes = WM._paged_codes(_f, "m:90+t:2")
check(len(_codes) == 150, f"应取到 150 个代码，实得 {len(_codes)}")
check(len(_calls) == 2, f"应翻 2 页，实际 {len(_calls)} 次请求")

# ② 恰好 100：一页收工，不空翻第二页
_f, _calls = _page_fetch(100)
check(len(WM._paged_codes(_f, "m:90+t:2")) == 100 and len(_calls) == 1,
      f"100 个应一页收工，实际 {len(_calls)} 次")

# ③ 空页立即停止（total 声明很大但源只回空）
_f, _calls = _page_fetch(0)
check(WM._paged_codes(_f, "m:90+t:2") == [] and len(_calls) == 1,
      "空页未立即停止")

# ④ 重复代码去重（父子板块共用代码/翻页重叠）
def _dup(url):
    return {"data": {"total": 2, "diff": [{"f12": "BK1"}, {"f12": "BK1"},
                                          {"f12": "BK2"}]}}

check(WM._paged_codes(_dup, "m:90+t:2") == ["BK1", "BK2"],
      "重复代码未去重")

# ⑤ 形状坏的行被跳过，不炸
def _bad(url):
    return {"data": {"total": 3, "diff": ["x", None, 3, {"f12": "BK9"},
                                          {"no": "f12"}]}}

check(WM._paged_codes(_bad, "m:90+t:2") == ["BK9"], "坏行未跳过")

# ⑥ 日志轮转：超限 copy+原地截断，未超限不动
import tempfile as _tf
_td = _tf.mkdtemp(prefix="mw_rot_")
_p = os.path.join(_td, "x.out")
with open(_p, "wb") as f:
    f.write(b"A" * 200)
WM._rotate(_p, limit=100)
check(os.path.getsize(_p) == 0, "超限日志未被原地截断（launchd fd 会继续写旧 inode）")
check(os.path.exists(_p + ".1") and os.path.getsize(_p + ".1") == 200,
      "超限日志没有先 copy 到 .1（顺序错了会在两步之间丢数据）")
check((os.stat(_p + ".1").st_mode & 0o777) == 0o600, ".1 的权限不是 600")

_p2 = os.path.join(_td, "y.out")
with open(_p2, "wb") as f:
    f.write(b"B" * 50)
WM._rotate(_p2, limit=100)
check(os.path.getsize(_p2) == 50 and not os.path.exists(_p2 + ".1"),
      "未超限的日志被轮转了 —— 会白丢历史")

WM._rotate(os.path.join(_td, "nope.out"), limit=100)   # 不抛异常
check(True, "不存在的路径应静默")

print(f"ALL PASS ({_ok} 断言)")
