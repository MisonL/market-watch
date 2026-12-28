"""指数行情免费兜底：`quotes()` 缺指数时先问 data.eastmoney.com，再问腾讯/新浪。

[实测] 2026-12-24 16:26–17:24（生产容器内与 push2 同分钟对比）：
  · `code=i:1.000001,i:1.000688,...`（**每个 id 都要带 `i:` 前缀**）一次批量全回；
    写成 `i:a,b` 少前缀 → 整批 rc=102 空回。
  · 字段逐位一致，仅 f2/f3/f4/f24/f184 是 ×100 定点（与板块列表那份不同）。
  · 港股 f62/f104/f105/f184 免费源给 0、push2 给 None → 必须归回 None。
  · 个股没有免费形态（`i:1.600519` rc=102）。
本文件钉住这四条口径 + 接线顺序（免费在腾讯/新浪之前）。
"""
import os, sys, time, tempfile, atexit, shutil, json
if "MW_DIR" not in os.environ:
    _td = tempfile.mkdtemp(prefix="mw_t_")
    os.environ["MW_DIR"] = _td
    atexit.register(shutil.rmtree, _td, ignore_errors=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
# ⚠️ 夹具里的 `f124` 必须是**当下一刻**：`quotes()` 末尾有盘中新鲜度
# 闸门（阈值 20 分钟），写死历史时间戳会让本文件在交易时段内整段被
# 丢掉 → 只有周末/收盘后跑得绿（12-28 09:45 实测翻红）。
_TS_NOW = int(time.time())
_TS_OLD = _TS_NOW - 3600   # 专门用来验"陈旧行该被闸门丢掉"
import marketlib as M

_ok = 0
def check(cond, msg):
    global _ok
    assert cond, "❌ " + msg
    _ok += 1

# ---------- 1. 常量与谓词 ----------
check(M._FREE_QUOTE_X100 == ("f2", "f3", "f4", "f24", "f184"),
      f"定点字段集变了（f2/f4 也在这边，与板块列表那份不同）: {M._FREE_QUOTE_X100}")
check(M._FREE_QUOTE_HK_NULL == ("f62", "f104", "f105", "f184"),
      f"港股归 None 的字段集变了: {M._FREE_QUOTE_HK_NULL}")
for _s, _want in (("1.000001", True), ("0.399006", True), ("100.HSI", True),
                  ("124.HSTECH", True), ("1.600519", False), ("90.BK1036", False),
                  ("116.00700", False)):
    check(M._is_index_secid(_s) is _want, f"_is_index_secid({_s!r}) 应为 {_want}")

# ---------- 2. 抓 URL + 归一化（构造值，离线） ----------
_seen = []
_PAYLOAD = {"data": {"total": 2, "diff": [
    # 上证：f2 358372→3583.72、f3 14→0.14、f24 -896→-8.96、f184 14→0.14
    {"f12": "000001", "f13": 1, "f14": "上证指数", "f2": 358372, "f3": 14,
     "f4": 509, "f6": 540369178834.8, "f24": -896, "f62": 763351808,
     "f104": 1214, "f105": 1024, "f184": 14, "f124": _TS_NOW},
    # 恒指：push2 对 f62/f104/f105/f184 给 None，免费源给 0 → 必须归 None
    {"f12": "HSI", "f13": 100, "f14": "恒生指数", "f2": 2269741, "f3": 46,
     "f4": 10392, "f6": 93402677248, "f24": -745, "f62": 0,
     "f104": 0, "f105": 0, "f184": 0, "f124": _TS_NOW},
]}}
M._free_http_json = lambda url, timeout=15: (_seen.append(url), _PAYLOAD)[1]
r = M._free_quote_rows(["1.000001", "100.HSI"])
check(len(_seen) == 1, f"6 个以内指数应一次批量取，实际发了 {len(_seen)} 次请求")
check("code=i:1.000001,i:100.HSI" in _seen[0],
      f"批量形态必须是每条都带 i: 前缀（少前缀会 rc=102）: {_seen[0][-80:]}")
check("f124" in _seen[0], f"没请求 f124 —— 新鲜度闸门就失效了: {_seen[0][:120]}")
_a, _h = r["1.000001"], r["100.HSI"]
check(abs(_a["f2"] - 3583.72) < 1e-6, f"上证 f2 没按 ×100 还原: {_a['f2']}")
check(abs(_a["f3"] - 0.14) < 1e-9, f"上证 f3 没按 ×100 还原: {_a['f3']}")
check(abs(_a["f24"] - (-8.96)) < 1e-6, f"上证 f24 没按 ×100 还原: {_a['f24']}")
check(abs(_a["f184"] - 0.14) < 1e-9, f"上证 f184 没按 ×100 还原: {_a['f184']}")
check(_a["f62"] == 763351808 and _a["f104"] == 1214 and _a["f105"] == 1024,
      f"原样字段（f62/f104/f105）被改了: {_a.get('f62')}/{_a.get('f104')}/{_a.get('f105')}")
check(abs(_h["f2"] - 22697.41) < 1e-6 and abs(_h["f3"] - 0.46) < 1e-9,
      f"恒指 f2/f3 还原错: {_h['f2']}/{_h['f3']}")
for _k in M._FREE_QUOTE_HK_NULL:
    check(_h.get(_k) is None, f"港股 {_k} 应为 None（免费源给 0，push2 给 None）: {_h.get(_k)!r}")
check(isinstance(_a.get("_ts"), str) and len(_a["_ts"]) == 14,
      f"没打上 _ts（f124 带回来了却没用）: {_a.get('_ts')!r}")

# ---------- 3. 只认指数/板块 + f12 后缀对不上不建键（防错位） ----------
# 2026-12-28：`i:90.BKxxxx` 也能服务（实测与 push2 八项全同），故 90.* 现在算数；
# 个股仍然没有免费形态（`i:1.600519` rc=102）。
_seen.clear()
r2 = M._free_quote_rows(["1.600519"])
check(r2 == {} and not _seen, f"个股不该发请求: {_seen}")
_seen.clear()
M._free_http_json = lambda url, timeout=15: (_seen.append(url), {"data": {"diff": [
    {"f12": "BK1036", "f13": 90, "f14": "半导体", "f2": 193162, "f3": -143,
     "f6": 2.2e10, "f24": -2932, "f62": -1194594112, "f104": 18, "f105": 172,
     "f184": -532, "f124": _TS_NOW}]}})[1]
r2b = M._free_quote_rows(["90.BK1036"])
check(_seen and "code=i:90.BK1036" in _seen[0],
      f"板块没按 i: 前缀发请求: {_seen}")
check("90.BK1036" in r2b and abs(r2b["90.BK1036"]["f2"] - 1931.62) < 1e-6
      and abs(r2b["90.BK1036"]["f3"] - (-1.43)) < 1e-9
      and r2b["90.BK1036"]["f62"] == -1194594112
      and abs(r2b["90.BK1036"]["f184"] - (-5.32)) < 1e-9,
      f"板块行字段没按同一套口径还原: {r2b}")
check(isinstance(r2b["90.BK1036"].get("_ts"), str),
      f"板块行没打 _ts（新鲜度闸门会当无戳放行）: {r2b}")
_seen.clear()
_bad = {"data": {"diff": [{"f12": "399006", "f2": 223804, "f3": 48}]}}
M._free_http_json = lambda url, timeout=15: (_seen.append(url), _bad)[1]
r3 = M._free_quote_rows(["1.000001"])
check(r3 == {}, f"f12 对不上（要 000001 给了 399006）仍建了键 —— 会错位: {r3}")

# ---------- 3b. 免费回来的行也要过盘中新鲜度闸门 ----------
# 不是"顺便"：这条链的产物会直接进推送，站点抽风回一份一小时前的快照时
# 必须丢掉、继续往下找源，而不是把旧点位当现价推给用户。
_seen.clear()
M._free_http_json = lambda url, timeout=15: (_seen.append(url), {"data": {"diff": [
    {"f12": "BK1036", "f13": 90, "f14": "半导体", "f2": 193162, "f3": -143,
     "f62": -1, "f184": -532, "f124": _TS_OLD}]}})[1]
_rb = M._free_quote_rows(["90.BK1036"])
check(_rb.get("90.BK1036", {}).get("_ts", "").startswith(
        time.strftime("%Y%m%d%H", time.localtime(_TS_OLD))),
      f"一小时前的行没带出旧 _ts（闸门拿不到依据）: {_rb}")

# ---------- 4. 接线：quotes() 缺指数 → 免费顶上，且不再掉进腾讯/新浪 ----------
_calls = []
M._free_http_json = lambda url, timeout=15: (_calls.append(("free", url)), _PAYLOAD)[1]
M._fetch = lambda *a, **k: None                    # 所有行情主机都失败
M._ordered_em_hosts = lambda: ["https://push2.eastmoney.com/api/qt/ulist.np/get"]
_logs = []
M.log = lambda msg, tag="": _logs.append(f"[{tag}] {msg}")
import feeds
_bk_called = []
feeds.backup_quotes = lambda codes: (_bk_called.append(list(codes)), {})[1]
q = M.quotes(["1.000001"], allow_backup=True)
check("1.000001" in q, f"主源失败后免费兜底没接上: {q}")
_x = q["1.000001"]
check(_x.get("_src") == "em_free", f"来源标记不是 em_free: {_x.get('_src')!r}")
check(abs(_x["f2"] - 3583.72) < 1e-6, f"quotes() 回来的 f2 没还原: {_x.get('f2')}")
check(not _bk_called, f"免费兜底成功后还去问了腾讯/新浪: {_bk_called}")
check(any("免费接口 data.eastmoney.com" in m for m in _logs),
      f"没留下「走了免费接口」的痕迹: {_logs[-3:]}")

# 免费也拿不到时，必须照旧掉进腾讯/新浪（兜底不能被这次修改弄丢）
_calls.clear(); _bk_called.clear(); _logs.clear()
M._free_http_json = lambda url, timeout=15: (_calls.append(("free", url)), None)[1]
q2 = M.quotes(["1.000001"], allow_backup=True)
check(_bk_called, f"免费失败后没继续走备用源: {_bk_called}")
check("1.000001" not in q2, f"备用源返回空却凭空多了键: {q2}")

print(f"ALL PASS ({_ok} 个断言)")
