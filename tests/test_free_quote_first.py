"""A 股指数「免费优先」：`quotes()` 先问 data.eastmoney.com，再走主机/付费兜底。

[实测] 2026-12-28 09:17–09:22（12-19 的出口封锁未解，push2 直连全灭）：
两轮就记了 `firecrawl ok=11`（付费）—— 4 个 A 股指数的行情每轮都经 `cj`
掉进 firecrawl 兜底；而免费接口的指数快照与 push2 **逐位一致**
（12-24 实测 6 条：f2/f3/f24/f62/f104/f105 全同）。
放着免费的不用、每 5 分钟付一次费，与「优先使用免费渠道」相悖。
本文件钉住：只接管 A 股指数；港股仍走腾讯；取不到/不合法就照旧往下走。
"""
import os, sys, tempfile, atexit, shutil, json, datetime
if "MW_DIR" not in os.environ:
    _td = tempfile.mkdtemp(prefix="mw_t_")
    os.environ["MW_DIR"] = _td
    atexit.register(shutil.rmtree, _td, ignore_errors=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
import marketlib as M

_ok = 0
def check(cond, msg):
    global _ok
    assert cond, "❌ " + msg
    _ok += 1

_TMP = tempfile.mkdtemp(prefix="mw_qf_")
_SST = os.path.join(_TMP, "source_stat.json")
_PDR = os.path.join(_TMP, "perm_dead_warn.json")
_S = {k: getattr(M, k) for k in
      ("_free_http_json", "_fetch", "_ordered_em_hosts", "data_expired",
       "_hk_quotes_via_tencent", "SOURCE_STAT_FILE", "_PERM_DEAD_LOG_FILE", "log")}
_ORIG_EV = os.environ.get("MW_FREE_SECTORS")
M.SOURCE_STAT_FILE, M._PERM_DEAD_LOG_FILE = _SST, _PDR
M.log = lambda *a, **k: None

_calls = {"free": 0, "fetch": [], "hk": 0, "dlo": [], "url": ""}
def _reset():
    for k in ("free", "hk"):
        _calls[k] = 0
    _calls["fetch"] = []
    _calls["dlo"] = []


def _mk_payload(ids):
    import time as _t
    _nowts = int(_t.time())
    diff = []
    for i in ids:
        last = i.split(".")[-1]
        f13 = 100 if i.startswith("100.") else (124 if i.startswith("124.") else 1)
        diff.append({"f12": last, "f13": f13, "f14": "x", "f2": 358372,
                     "f3": 14, "f4": 509, "f6": 5.4e11, "f24": -896,
                     "f62": 763351808, "f104": 1214, "f105": 1024,
                     "f184": 14, "f124": _nowts})
    return {"data": {"total": len(diff), "diff": diff}}


def _install(free_ids=None, fetch_ok=True, first_free_empty=False):
    """free_ids=None → 免费源按请求全回；[] → 免费源空回；其余 → 只回这些。"""
    _reset()

    def _free(url, timeout=15):
        _calls["free"] += 1
        _calls["url"] = url
        if first_free_empty and _calls["free"] == 1:
            return {}                       # 首跳空回 → 逼它走主机 + 缺项兜底
        if free_ids is None:
            _ids = url.split("code=", 1)[1].split("&", 1)[0].split(",")
            _ids = [x[2:] for x in _ids]
        else:
            _ids = list(free_ids)
        if not _ids:
            return {}
        return _mk_payload(_ids)
    M._free_http_json = _free
    M._fetch = lambda host, codes, fields: (
        _calls["fetch"].append(list(codes)),
        {c: {"f2": 1.0, "f3": 0.1, "f12": c.split(".")[-1]} for c in codes}
        if fetch_ok else {})[1]
    M._ordered_em_hosts = lambda: ["https://push2.eastmoney.com"]
    M.data_expired = lambda: _calls.setdefault("expired", False)
    M._hk_quotes_via_tencent = lambda ids: (
        _calls.__setitem__("hk", _calls["hk"] + 1),
        {i: {"f2": 22697.41, "f3": 0.46, "f12": i.split(".")[-1]} for i in ids})[1]
    M._daily_log_once = lambda host, key, msg="": _calls["dlo"].append((key, msg))

try:
    # ---------- 1. A 股指数：免费接管，主机与付费一次都不碰 ----------
    _install()
    os.environ.pop("MW_FREE_SECTORS", None)
    q = M.quotes(["1.000001", "0.399006"], allow_backup=False)
    check("1.000001" in q and "0.399006" in q, f"免费没拿到指数: {sorted(q)}")
    check(all(q[c].get("_src") == "em_free" for c in ("1.000001", "0.399006")),
          f"来源没标成 em_free（事后回放会认错源）: {q}")
    check(_calls["free"] == 1 and not _calls["fetch"],
          f"免费优先没生效（免费调用 {_calls['free']} 次、主机被调 {len(_calls['fetch'])} 次）")
    check(any("走免费接口" in m for _, m in _calls["dlo"]),
          f"没记每日一条说明: {_calls['dlo']}")
    check(abs(q["1.000001"].get("f2", 0) - 3583.72) < 1e-6,
          f"定点没还原: {q['1.000001'].get('f2')}")
    check(q["1.000001"].get("_ts"), "没有 _ts —— 末尾新鲜度闸门会把它当无戳放行")
    _ss = (json.load(open(_SST, encoding="utf-8"))
           if os.path.exists(_SST) else {})   # 计数没写 → 文件压根不存在
    check(_ss.get(datetime.date.today().isoformat(), {}).get("em_free_quote") == 2,
          f"em_free_quote 没记数（面板与自检那行要读它）: {_ss}")

    # ---------- 2. 混合批次：指数与板块走免费，个股仍走主机 ----------
    # [实测] 12-28 同分钟与 push2 对：90.BK1036/1037 的 f2/f3/f6/f24/f62/
    # f104/f105/f184 **八项全同** —— 板块才是每轮 21 个标的里的大头（12 个）。
    _install()
    q2 = M.quotes(["1.000001", "90.BK1036", "1.600519"], allow_backup=False)
    check(q2.get("1.000001", {}).get("_src") == "em_free"
          and q2.get("90.BK1036", {}).get("_src") == "em_free"
          and q2.get("1.600519", {}).get("_src") not in (None, "em_free"),
          f"混合批次来源不对: { {k: v.get('_src') for k, v in q2.items()} }"
          f" fetch={_calls['fetch']}")
    check(_calls["fetch"] == [["1.600519"]],
          f"免费拿到的指数/板块又被主机重复请求了（白花钱）: {_calls['fetch']}")
    check("i:90.BK1036" in _calls["url"] and "1.600519" not in _calls["url"],
          f"免费请求 code 形态不对（板块要 i: 前缀、个股不该发）: {_calls['url'][-100:]}")

    # ---------- 3. 开关关掉就不走免费 ----------
    _install()
    os.environ["MW_FREE_SECTORS"] = "0"
    q3 = M.quotes(["1.000001"], allow_backup=False)
    check(_calls["free"] == 0 and _calls["fetch"] == [["1.000001"]],
          f"MW_FREE_SECTORS=0 时仍走了免费: free={_calls['free']} fetch={_calls['fetch']}")
    os.environ.pop("MW_FREE_SECTORS", None)

    # ---------- 4. 免费只回了一部分：缺的那只照旧走主机，不能静默丢 ----------
    _install(free_ids=["1.000001"])
    q4 = M.quotes(["1.000001", "0.399006"], allow_backup=False)
    check(q4.get("1.000001", {}).get("_src") == "em_free", "拿到的没标 em_free")
    check("0.399006" in q4 and q4["0.399006"].get("_src") != "em_free",
          f"免费缺的那只没补上: {q4}")
    check(_calls["fetch"] == [["0.399006"]],
          f"补缺时把已拿到的也重问了: {_calls['fetch']}")

    # ---------- 5. 免费回坏值（f2<=0）不能当真：退回主机路径 ----------
    def _bad_free(url, timeout=15):
        _calls["free"] += 1
        return {"data": {"total": 1, "diff": [{"f12": "000001", "f13": 1,
                                              "f2": -1, "f3": 14, "f124": 1798099917}]}}
    _install()
    M._free_http_json = _bad_free
    q5 = M.quotes(["1.000001"], allow_backup=False)
    check(_calls["free"] == 1 and _calls["fetch"] == [["1.000001"]],
          f"坏值没被 _valid_quotes 拦下（或没退回主机）: {_calls}")
    check(q5.get("1.000001", {}).get("_src") != "em_free", "坏值被当成免费数据返回了")

    # ---------- 6. 港股不被免费优先接管（腾讯那条链本来就是免费的） ----------
    _install()
    q6 = M.quotes(["100.HSI"], allow_backup=False)
    check(_calls["free"] == 0 and _calls["hk"] >= 1,
          f"港股被免费优先抢了: free={_calls['free']} hk={_calls['hk']}")
    check(q6.get("100.HSI", {}).get("_src") != "em_free", "港股标成了 em_free")

    # ---------- 6b. 主源全失败时，缺项兜底也认板块 ----------
    # 这是 12-24 那条"指数兜底"的延伸：板块序列只在 HTTPS 主机上有可信数据，
    # 那台一挂就整段失明；免费接口的 `i:90.BKxxxx` 能顶上（12-28 实测八项全同）。
    _install(fetch_ok=False, first_free_empty=True)
    q6b = M.quotes(["90.BK1036"], allow_backup=True)
    check(q6b.get("90.BK1036", {}).get("_src") == "em_free",
          f"主源失败后板块没被免费兜底接上: {q6b}")
    check(_calls["free"] >= 2 and _calls["fetch"] == [["90.BK1036"]],
          f"没走到缺项兜底那条路（免费首跳就该空回、主机该失败）: {_calls}")

    # ---------- 7. 预算耗尽：免费与主机都不发包 ----------
    _install()
    _calls["expired"] = True
    q7 = M.quotes(["1.000001"], allow_backup=False)
    check(_calls["free"] == 0 and not _calls["fetch"],
          f"预算耗尽仍在取数: free={_calls['free']} fetch={_calls['fetch']}")
    check(isinstance(q7, dict), "预算耗尽必须仍返回 dict")
    _calls["expired"] = False
finally:
    for k, v in _S.items():
        setattr(M, k, v)
    if _ORIG_EV is None:
        os.environ.pop("MW_FREE_SECTORS", None)
    else:
        os.environ["MW_FREE_SECTORS"] = _ORIG_EV
    shutil.rmtree(_TMP, ignore_errors=True)

print(f"ALL PASS ({_ok} 个断言)")
