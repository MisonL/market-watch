"""云兜底的**轮内**去重：同一 URL 第二次兜底不再烧额度。

`[实测]` 归因榜：firecrawl 55 次/天、主体是个股 quotes（push2）——同一轮里
detect/hot/brief 对同一批 URL 各自兜底一次。价格在轮内分钟级不变，进程内
memo 是安全的；**跨轮绝不做**（每轮新进程天然隔离，跨轮缓存价格=造假）。
probe（自检探针）不读不写：健康检查必须走真通道。
"""
import os, sys, tempfile, atexit, shutil
if "MW_DIR" not in os.environ:
    _td = tempfile.mkdtemp(prefix="mw_t_")
    os.environ["MW_DIR"] = _td
    atexit.register(shutil.rmtree, _td, ignore_errors=True)
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "src"))
import marketlib as M

_ok = 0
def check(c, m):
    global _ok
    assert c, "❌ " + m
    _ok += 1

_URL = "https://push2.eastmoney.com/api/qt/stock/get?secid=0.000001"
_calls = []


def _stub(ok=True):
    def _f(url, **k):
        _calls.append(url)
        return {"data": {"ok": ok}} if ok else None
    return _f


_orig_fc, _orig_kc = M.firecrawl_json, M.keenable_json
try:
    M.firecrawl_json = _stub(True)
    M.keenable_json = _stub(False)
    M._FB_MEMO.clear()

    # 1) 同 URL 两次：第二次命中 memo，通道只被打一次
    M._fb_host_bump = lambda *a, **k: None          # 归因不在本判据范围
    r1 = M._fallback_get(_URL, host="push2.eastmoney.com")
    r2 = M._fallback_get(_URL, host="push2.eastmoney.com")
    check(len(_calls) == 1, f"同一 URL 兜底了 {len(_calls)} 次（额度白烧）")
    check(r1 is not None and r2 is r1, "memo 命中返回的不是同一份结果")

    # 2) 不同 URL 不共享
    _calls.clear()
    M._fb_memo_put.clear if False else None
    M._FB_MEMO.clear()
    M._fallback_get(_URL + "&x=1", host="push2.eastmoney.com")
    check(len(_calls) == 1, "不同 URL 也被 memo 吞了")

    # 3) probe 不读不写
    M._FB_MEMO.clear()
    M.firecrawl_json = _stub(True)
    _calls.clear()
    M._fallback_get(_URL, host="push2.eastmoney.com", probe=True)
    check(len(_calls) == 1, "probe 该走真通道")
    check(_URL not in M._FB_MEMO, "probe 的结果写进了 memo（会污染生产路径）")
    M._fallback_get(_URL, host="push2.eastmoney.com", probe=True)
    check(len(_calls) == 2, "probe 第二次读了 memo（探针必须走真通道）")

    # 4) 上限保护：满 64 条整清（单轮寿命缓存，不做 LRU）
    M._FB_MEMO.clear()
    M.firecrawl_json = _stub(True)
    for i in range(70):
        M._fb_memo_put(f"u{i}", {"i": i})
    check(len(M._FB_MEMO) <= M._FB_MEMO_MAX, f"memo 无界增长: {len(M._FB_MEMO)}")

    # 5) 失败（None）不写 memo
    M._FB_MEMO.clear()
    M.firecrawl_json = _stub(False)
    M.keenable_json = _stub(False)
    M._fb_host_bump = lambda *a, **k: None
    r = M._fallback_get(_URL + "&fail=1", host="push2.eastmoney.com")
    check(r is None and _URL + "&fail=1" not in M._FB_MEMO,
          "兜底失败的 None 被缓存了（后续轮次会拿到空结果）")

    # 6) 接线：memo 读写必须挂在 _fallback_get 的正确位置
    _src = open(os.path.join(_HERE, "..", "src", "marketlib.py"), encoding="utf-8").read()
    _fb = _src[_src.index("def _fallback_get("):]
    check("if not probe:\n        _memo_hit = _fb_memo_get(url)" in _fb,
          "memo 读取没有挂在 probe 例外之后（探针会读到缓存）")
    check(_fb.count("if not probe:\n            _fb_memo_put(url, _d)") == 2,
          "两条云端成功路径没有都写 memo")
finally:
    M.firecrawl_json, M.keenable_json = _orig_fc, _orig_kc

print(f"ALL PASS ({_ok} 个断言)")
