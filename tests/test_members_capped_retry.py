"""免费成分股接口的 600 行硬顶不能被当成"半途失败"无限重试（2026-12-24）。

## 现场

`hot.members()` 里「拿到的比声明的少」一律把缓存 mtime 拨到"5 分钟后再过期"
（2026-11-10 Codex P2 的修法，针对的是 `clist` **翻页半途失败**）。

但免费接口 `data.eastmoney.com/dataapi/bkzj/getbkzj` 对成分股**根本不分页**：
`[实测]` 2026-12-24 11:43 在生产容器里把当天列表的 1071 个板块逐个探完，
声明 total>600 的 **25 个**板块每次都恰好回 600 行（BK0596 3898→600、
BK1738 2337→600、BK0800 761→600），且 `pn/pz/pageNo/pageSize/start/offset/
num/limit/sortColumns/po` 全部无效（行数仍 600、首条不变、与基础请求的行集
100% 重合）。于是那 4 个已进候选池的大板块被判定成"还能补"：
`[实测]` `watch.log` 里 BK0800/0854/0900/1205 各已刷 34~38 条
「成分股不完整……缓存标记为 5 分钟后重试」，而这些请求一条都补不到新代码。

更坏的是重试标记自己会失效：拨到 `now-TTL+300` 的文件 5 分钟后就"过期"，
而 `members()` 开头会调 `_sweep_members()` **删掉**过期文件，于是下一轮
`_old` 为空、"这次有没有拿到新代码"永远无从比较 —— 空转不成收敛。

## 判据

真跑 `hot.members()`，喂构造的 `(rows, total)`，断言落盘文件的 mtime 档位：

  · 行数已达接口上限且声明更多 → 截断档：`now-TTL+_RETRY_CAPPED_S`（一天）
    并且**下一轮直接命中缓存、不再发请求**（这才是停止空转的证据）
  · 行数未达上限（真·半途失败）→ 仍走 5 分钟档（原行为不许退化）
  · 拿全（len==total）→ 正常 TTL，不拨旧
  · 截断日志每天一次、文案要点明"按子集算"（不许悄悄装作名单完整）
"""
import os
import shutil
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_cap_")
os.environ["MW_DIR"] = _SANDBOX
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


import hot            # noqa: E402
import marketlib as M  # noqa: E402

CACHE = os.path.join(_SANDBOX, "members")
os.makedirs(CACHE, exist_ok=True)
hot.CACHE = CACHE
hot._swept[0] = True          # 清扫由下面的用例显式验证，这里不让它干扰档位断言

_fetches = []
_daily = []
_lines = []


def _rows(n, base=1000):
    return [{"f12": str(base + i)} for i in range(n)]


class _Fake:
    def __init__(self, rows, total):
        self.rows, self.total = rows, total


_plan = {}


def fake_clist(fs, fields, **kw):
    _fetches.append(fs)
    p = _plan[fs]
    return (p.rows, p.total) if kw.get("with_total") else p.rows


hot._clist = fake_clist
_orig_daily = M._daily_log_once
_orig_log = hot._log
M._daily_log_once = lambda host, key, msg: _daily.append((host, key, msg))
hot._log = lambda msg, tag="FEED": _lines.append((tag, msg))


def _age(code):
    """文件已被拨旧多少秒（正数 = 比"刚写"更旧）。"""
    return time.time() - os.path.getmtime(os.path.join(CACHE, f"{code}.json"))


def _run(code, n, total, base=1000):
    _plan[f"b:{code}"] = _Fake(_rows(n, base), total)
    return hot.members(code)


# 1) 截断：600/761 → 一天档
_run("BK0800", 600, 761)
check(os.path.exists(os.path.join(CACHE, "BK0800.json")), "截断用例没落盘")
_a = _age("BK0800")
# ⚠️ 期望值必须写死成"一天"，不能引用 hot._RETRY_CAPPED_S ——
# 引用常量等于把断言变成恒等式（变异验证实测：改成 300 也照样绿）。
check(abs(_a - (hot.MEMBERS_TTL - 86400)) < 120,
      f"接口截断没按「每天重试一次」档标记（拨旧 {_a:.0f}s，"
      f"期望 {hot.MEMBERS_TTL - 86400}s）—— 会退回每轮空转")
check(hot._RETRY_CAPPED_S == 86400,
      "截断重试间隔被改动，需同步「一天内不会被 _sweep_members 删掉」的依据")
_capped = [d for d in _daily if d[1] == "members-capped-BK0800"]
check(len(_capped) == 1, "截断没有走每日一次的日志（每轮刷 = 又变噪音）")
check("600" in _capped[0][2] and "761" in _capped[0][2]
      and "子集" in _capped[0][2],
      f"截断日志没交代截断比例/子集口径: {_capped[0][2]}")
check(not [l for l in _lines if "5 分钟后重试" in l[1]],
      "截断被当成了半途失败（仍打 5 分钟重试日志）")

# 2) 停止空转：紧接着再调一次，必须命中缓存、不再发请求
_n0 = len(_fetches)
ms = hot.members("BK0800")
check(len(_fetches) == _n0, "截断后下一轮仍在重拉 —— 空转没停下来")
check(len(ms) == 600, f"命中缓存的成分股数量不对: {len(ms)}")

# 3) 真·半途失败（500 行 < 上限，声明 761）→ 必须仍是 5 分钟档
_run("BK0900", 500, 761)
_a = _age("BK0900")
check(abs(_a - (hot.MEMBERS_TTL - 300)) < 120,
      f"半途失败的 5 分钟重试档被改坏了（拨旧 {_a:.0f}s）")
check([l for l in _lines if "5 分钟后重试" in l[1]],
      "半途失败没打重试日志 —— 补拉机会丢了还静默")
check(not [d for d in _daily if d[1] == "members-capped-BK0900"],
      "没到接口上限就被判成截断（会把真能补上的名单钉死一天）")

# 4) 拿全 → 正常 TTL，不拨旧
_lines.clear()
_run("BK0451", 83, 83)
check(_age("BK0451") < 120, f"拿全的名单被无谓拨旧: {_age('BK0451'):.0f}s")
check(not _lines, "拿全时还在报不完整")

# 5) 上限恰好等于声明（600/600）→ 不算截断
_run("BK1000", 600, 600)
check(_age("BK1000") < 120, "600/600 被判成截断（接口没截它）")
check(not [d for d in _daily if d[1] == "members-capped-BK1000"],
      "600/600 也记了截断日志")

# 6) 边界：脏 total 不得被误判成截断（None = 未知；字符串 = 上游形状坏了）
_run("BK1100", 600, None)
check(_age("BK1100") < 120, "total 为 None 时不该拨旧缓存")
check(not [d for d in _daily if d[1] == "members-capped-BK1100"],
      "total 未知也记了截断日志")
_plan["b:BK1205"] = _Fake(_rows(600, 5000), "761")   # 脏 total：字符串
try:
    hot.members("BK1205")
    check(not [d for d in _daily if d[1] == "members-capped-BK1205"],
          "脏 total 被判成了接口截断（该当未知，不该钉一天）")
except Exception as e:                                   # noqa: BLE001
    check(False, f"脏 total 让 members() 抛出未预期异常: {type(e).__name__}: {e}")

# 7) 截断档的文件不能被 `_sweep_members()` 当过期删掉（否则明天就没名单了）
hot._swept[0] = False
_run("BK0854", 600, 676)
hot._swept[0] = False
hot.members("BK0854")
check(os.path.exists(os.path.join(CACHE, "BK0854.json")),
      "截断档文件被清扫删掉了 —— 一天档比 TTL 老，名单会凭空消失")
check(hot.FREE_MEMBERS_CAP == 600, "接口上限常量被改动，需同步实测依据")

M._daily_log_once = _orig_daily
hot._log = _orig_log
shutil.rmtree(_SANDBOX, ignore_errors=True)
print(f"ALL PASS (成分股接口截断按天重试、半途失败仍 5 分钟、不再空转 {_ok} 个断言)")
