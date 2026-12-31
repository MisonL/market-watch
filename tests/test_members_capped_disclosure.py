"""成分股被接口硬顶截断（600 行）的板块，要在推送里说清「热点参与按子集算」。

[实测] 2026-12-24：免费接口对成分股不分页，25 个板块声明 total>600 而每次
恰好回 600 行（BK0596 3898→600、BK0800 761→600、BK0854 676→600…）。
这些板块**进了**候选池、也参与排序（与 members_unseen 压根没拉到不同），
只是名单是子集 —— 推送若不说，读者会把"算法选出的热点"当全量口径结果。

判据必须**落盘跟着缓存走**：`members()` 命中缓存时不发请求，无从知道那份
600 条的名单是接口上限还是板块真只有 600 只；而绝大多数轮次都是命中缓存。
本文件钉住：登记/读取/交集/披露串 + `_sector_coverage` 的包装不破坏既有返回。
"""
import os, sys, tempfile, atexit, shutil, json, time
if "MW_DIR" not in os.environ:
    _td = tempfile.mkdtemp(prefix="mw_t_")
    os.environ["MW_DIR"] = _td
    atexit.register(shutil.rmtree, _td, ignore_errors=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
import hot, analyze as A

_ok = 0
def check(cond, msg):
    global _ok
    assert cond, "❌ " + msg
    _ok += 1

# 隔离到临时文件（绝不碰生产 state）
_TMP = tempfile.mkdtemp(prefix="mw_cap_")
hot.CAPPED_FILE = os.path.join(_TMP, "members_capped.json")

# ---------- 1. 登记 → 读取 ----------
hot._mark_capped("BK0800", 600, 761)
hot._mark_capped("BK0854", 600, 676)
d = json.load(open(hot.CAPPED_FILE, encoding="utf-8"))
check(d["BK0800"] == {"got": 600, "decl": 761, "ts": d["BK0800"]["ts"]},
      f"登记内容不对: {d.get('BK0800')}")
check(hot.capped_codes() == {"BK0800", "BK0854"},
      f"读回来的集合不对: {hot.capped_codes()}")

# ---------- 2. 只披露"候选池里真的被截断的" ----------
check(hot._capped_of(["BK0800", "BK9999"]) == ["BK0800"],
      f"交集应只留候选池里的截断板块: {hot._capped_of(['BK0800','BK9999'])}")
check(hot._capped_of([]) == [], "_capped_of([]) 应为空")
check(hot._capped_of(["BK9999"]) == [], "没有截断板块时不该报")

# ---------- 3. 披露串 ----------
h = {"_sector_meta": {"state": "complete"}, "members_capped": ["BK0800", "BK0854"],
     "members_cap": 600}
cov = A._sector_coverage(h)
check("2 个板块" in cov and "600" in cov and "子集" in cov,
      f"披露串没写清数量/上限/子集: {cov!r}")
# 2026-12-31 形态变更 [实测]：旧短注会被模型逐字转述进推送（12-30 的
# 13 条里 11 条泄漏），改为「内部口径 + 不要转述」声明；首字符仍是
# 「（」以维持 _sector_coverage 的并括号协议。
check(cov.startswith("（内部口径") and "不要转述" in cov,
      f"披露串必须是带转述禁令的内部口径注: {cov!r}")

# ---------- 3b. 上限值跟着结果走，渲染层不写死 600 ----------
_cap600 = A._sector_coverage({"_sector_meta": {"state": "complete"},
                              "members_capped": ["BK0800"], "members_cap": 600})
check("600 只" in _cap600, f"带 members_cap 时应印上限值: {_cap600!r}")
_nocap = A._sector_coverage({"_sector_meta": {"state": "complete"},
                             "members_capped": ["BK0800"]})
check("600" not in _nocap and "截断" in _nocap,
      f"缺 members_cap（旧缓存）时必须退回不带数字的措辞: {_nocap!r}")
_dirty = A._sector_coverage({"_sector_meta": {"state": "complete"},
                             "members_capped": ["BK0800"], "members_cap": "600"})
check("600" not in _dirty and "截断" in _dirty,
      f"members_cap 形状脏时必须安全退回: {_dirty!r}")
_cap700 = A._sector_coverage({"_sector_meta": {"state": "complete"},
                              "members_capped": ["BK0800"], "members_cap": 700})
check("700 只" in _cap700,
      f"文案没有跟着上限值走（改常量后仍印 600 就是假数字）: {_cap700!r}")

# ---------- 3c. analyze() 的返回路径都带这三个键（面板/渲染直接读） ----------
_orig_fetch = hot.fetch_sectors
try:
    hot.fetch_sectors = lambda: []          # 候选池为空那条返回路径
    _r0 = hot.analyze()
finally:
    hot.fetch_sectors = _orig_fetch
for _k in ("members_unseen", "members_capped", "members_cap"):
    check(_k in _r0, f"analyze() 空池路径缺键 {_k}（三条返回路径键集应一致）: {sorted(_r0)}")
check(_r0.get("members_cap") == hot.FREE_MEMBERS_CAP,
      f"members_cap 应是 FREE_MEMBERS_CAP，实得 {_r0.get('members_cap')!r}")
check(_r0.get("members_capped") == [], f"空池时 members_capped 应为空: {_r0.get('members_capped')}")

# ---------- 4. 没截断时逐字不变（不制造噪音） ----------
check(A._sector_coverage({"_sector_meta": {"state": "complete"}}) == "",
      "完整且无截断时必须返回空串（既有契约）")
check(A._sector_coverage({"_sector_meta": {"state": "complete"},
                          "members_capped": []}) == "",
      "members_capped=[] 必须等同于没有")
check(A._sector_coverage({"_sector_meta": {"state": "complete"},
                          "members_capped": None}) == "",
      "members_capped=None 必须安全（旧缓存）")
check(A._sector_coverage({"_sector_meta": {"state": "complete"},
                          "members_capped": "BK0800"}) == "",
      "members_capped 形状异常必须安全（不能当列表用）")

# ---------- 5. 已有标注时并进同一个括号（不出现「（…）（…）」） ----------
hp = {"_sector_meta": {"state": "partial", "got": 900, "total": 1071},
      "members_capped": ["BK0800"], "members_cap": 600}
covp = A._sector_coverage(hp)
check(covp.count("（") == covp.count("）"),
      f"括号不配对: {covp!r}")
check("）（" not in covp,
      f"出现了「（…）（…）」两个并排括号: {covp!r}")
check("；内部口径：1 个板块" in covp, f"没并进已有标注: {covp!r}")
check("仅取到 900/1071" in covp, f"原有标注被弄丢了: {covp!r}")

# ---------- 6. 30 天没再登记的条目会被清掉 ----------
_old = json.load(open(hot.CAPPED_FILE, encoding="utf-8"))
_old["BK0001"] = {"got": 600, "decl": 700, "ts": int(time.time()) - 40 * 86400}
json.dump(_old, open(hot.CAPPED_FILE, "w", encoding="utf-8"))
hot._mark_capped("BK0900", 600, 731)
d2 = json.load(open(hot.CAPPED_FILE, encoding="utf-8"))
check("BK0001" not in d2, f"40 天前的陈旧登记没被清掉: {sorted(d2)}")
check("BK0900" in d2 and "BK0800" in d2, f"有效登记被误删: {sorted(d2)}")

# ---------- 6b. 命中缓存时也要推断"正好卡在硬顶"并补登记 ----------
# [实测] 2026-12-27 生产：`members/` 下正好 600 只的缓存有 **25 份**，
# 而 `members_capped.json` 只有 1 条 —— 另外 24 份是登记逻辑上线**之前**
# 写的，之后 7 天（MEMBERS_TTL）一直命中缓存、永不重拉，于是推送把
# 「25 个板块按子集算」说成了「1 个板块」。
_cap2 = os.path.join(_TMP, "members_capped2.json")
_cache2 = os.path.join(_TMP, "members2")
os.makedirs(_cache2, exist_ok=True)
_old_cache, _old_cap, _old_swept = hot.CACHE, hot.CAPPED_FILE, hot._swept[0]
hot.CACHE, hot.CAPPED_FILE = _cache2, _cap2
hot._swept[0] = True            # 别让清扫把我造的夹具当过期文件删了
try:
    def _mk(_code, _n):
        with open(os.path.join(_cache2, _code + ".json"), "w", encoding="utf-8") as _f:
            json.dump([str(600000 + _i) for _i in range(_n)], _f)
    _mk("BK0700", 600)      # 正好硬顶 → 该推断登记
    _mk("BK0701", 599)      # 差一只 → 不该登记（595~599 实测一个都没有）
    _mk("BK0702", 40)       # 正常小板块
    check(len(hot.members("BK0700")) == 600, "缓存命中失败")
    _d3 = (json.load(open(_cap2, encoding="utf-8"))
           if os.path.exists(_cap2) else {})   # 没登记过时文件都还不存在
    check("BK0700" in _d3, f"600 只的缓存没被推断登记: {sorted(_d3)}")
    check(_d3.get("BK0700", {}).get("decl") == 0,
          f"推断登记的声明数应为 0（命中缓存时无从知道）: {_d3.get('BK0700')}")
    check("BK0701" not in _d3 and "BK0702" not in _d3,
          f"没卡到顶的板块被误登记: {sorted(_d3)}")
    check(hot._capped_of(["BK0700", "BK0701", "BK0702"]) == ["BK0700"],
          f"披露交集没算上推断项: {hot._capped_of(['BK0700','BK0701','BK0702'])}")
    # 已在名单里就不该每次读缓存都重写 —— 用**写盘调用计数**判，
    # 不能拿 ts 比：ts 是秒级整数，同一秒内的两次写看不出区别（实测会漏）。
    _orig_mark = hot._mark_capped
    _marks = []
    hot._mark_capped = lambda *a, **k: (_marks.append(a), _orig_mark(*a, **k))[1]
    try:
        hot.members("BK0700")
        hot._mark_capped_inferred("BK0700", 600)
    finally:
        hot._mark_capped = _orig_mark
    check(not _marks, f"已在名单里仍重写 JSON: {_marks}")
    # 真拉到 600/761 的登记不能被推断项覆盖成"未知"
    hot._mark_capped("BK0700", 600, 761)
    _d5 = (json.load(open(_cap2, encoding="utf-8"))
           if os.path.exists(_cap2) else {})
    check(_d5["BK0700"]["decl"] == 761, f"已知声明数被推断值盖掉: {_d5['BK0700']}")
    hot._mark_capped_inferred("BK0700", 600)
    _d6 = (json.load(open(_cap2, encoding="utf-8"))
           if os.path.exists(_cap2) else {})
    check(_d6["BK0700"]["decl"] == 761,
          f"推断登记把已知的 decl 降级成 0（信息不该倒退）: {_d6['BK0700']}")
finally:
    hot.CACHE, hot.CAPPED_FILE, hot._swept[0] = _old_cache, _old_cap, _old_swept

# ---------- 7. 写盘失败不许影响取数（只留痕） ----------
hot.CAPPED_FILE = "/proc/definitely/not/writable/x.json"
try:
    hot._mark_capped("BK1111", 600, 800)
    _threw = False
except Exception:
    _threw = True
check(not _threw, "_mark_capped 写盘失败时抛异常了（会拖垮取数）")
check(hot.capped_codes() == set(), f"读不到时应返回空集: {hot.capped_codes()}")

shutil.rmtree(_TMP, ignore_errors=True)
print(f"ALL PASS ({_ok} 个断言)")
