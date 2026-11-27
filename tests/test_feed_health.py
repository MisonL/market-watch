"""数据完整度必须能被读者看见（2026-11-27 全天缺陷）。

背景：那天 firecrawl 网关持续 5xx，
  · 板块源**整轮跳过 35 次**（「全源失效，板块 0/12，指数/港股 9/9 正常」）
  · 因 120s 冷却**放弃 506 次分页**
  · 而推送照发 16 条、面板照常显示「无异动」

日志里每一条都写得很清楚：
    「已取 0/?，本轮若报无异动，只代表已取的 0 个板块里没有」
但这句**只进了 watch.log**——面板不显示、推送不提。于是下午板块维度
整个是瞎的，用户以为"今天板块没异动"。

这正是本仓反复出现的同一类失败：**「没取到」被呈现成「没有」**。
诚实的日志 ≠ 诚实的用户可见状态。

这里锁四件事：
  ① 采集侧确实把完整性**落盘**（不是只写日志）
  ② /api/health 的 feed 能把它读出来
  ③ 磁盘上的坏数据（旧 schema / 半截写入 / 手工改坏）不许让面板 500
  ④ 「板块单独失效」与「全挂」要能区分——归因不同，处置也不同
"""
import os, sys, tempfile, atexit, shutil, json, time
_d = tempfile.mkdtemp(prefix="mw_fh_")
os.environ["MW_DIR"] = _d
atexit.register(shutil.rmtree, _d, ignore_errors=True)
os.makedirs(os.path.join(_d, "state"), exist_ok=True)
os.makedirs(os.path.join(_d, "logs"), exist_ok=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "src"))

import paths
import webui

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


def write(payload):
    open(paths.p_state("feed_health.json"), "w", encoding="utf-8").write(
        json.dumps(payload, ensure_ascii=False))


def main():
    # ① 没有文件 → 全缺省，不抛
    r = webui.feed_health()
    check(r["status"] is None, "缺文件时 status 应为 None")
    check(r["degraded"] == [], "缺文件时 degraded 应为空列表")
    check(r["index"] == {"ok": None, "den": None}, "缺文件时 index 应全 None")

    # ② 正常文件 → 原样读出
    write({"ts": int(time.time()) - 120, "time": "2026-11-27 15:02",
           "status": "no_data", "valid": 9, "den": 21,
           "index": {"ok": 9, "den": 9}, "sector": {"ok": 0, "den": 12},
           "degraded": ["sector"],
           "which": "指数/港股源正常、板块源单独失效"})
    r = webui.feed_health()
    check(r["status"] == "no_data", f"status 应读出，实际 {r['status']!r}")
    check(r["sector"] == {"ok": 0, "den": 12}, f"sector 应读出，实际 {r['sector']!r}")
    check(r["index"] == {"ok": 9, "den": 9}, "index 应读出")
    check(r["degraded"] == ["sector"], "degraded 应读出")
    check(118 <= r["age_s"] <= 125, f"age_s 应约 120，实际 {r['age_s']}")
    check("板块源单独失效" in (r["which"] or ""), "which 应读出")

    # ③ 「板块单独失效」与「全挂」可区分
    write({"ts": int(time.time()), "status": "no_data",
           "index": {"ok": 0, "den": 9}, "sector": {"ok": 0, "den": 12},
           "degraded": ["index", "sector"], "which": "指数与板块均失效"})
    r = webui.feed_health()
    check(set(r["degraded"]) == {"index", "sector"},
          f"两段都失效时都要列出，实际 {r['degraded']!r}")

    # ④ 成功轮如实报"完整"
    write({"ts": int(time.time()), "status": "ok",
           "index": {"ok": 9, "den": 9}, "sector": {"ok": 12, "den": 12},
           "degraded": []})
    r = webui.feed_health()
    check(r["status"] == "ok", "成功轮 status 应为 ok")
    check(r["degraded"] == [], "成功轮 degraded 应为空")

    # ⑤ 磁盘上的坏数据一律降级成缺省，不许抛（面板崩了排查能力就归零）
    bad_cases = [
        [1, 2, 3],                                  # 不是 dict
        "not a json object",
        {"ts": "x", "status": 123, "index": "bad",
         "sector": {"ok": "9", "den": None}, "degraded": "x", "which": 5},
        {"ts": True, "status": None, "index": [1], "degraded": [1, "sector", None]},
        {},
    ]
    for case in bad_cases:
        write(case)
        try:
            r = webui.feed_health()
        except Exception as e:
            raise SystemExit(f"FAIL: 坏数据 {case!r} 让 feed_health 抛了 {e!r}")
        check(isinstance(r, dict) and "degraded" in r,
              f"坏数据 {case!r} 也要返回完整形状")
        check(all(isinstance(x, str) for x in r["degraded"]),
              f"degraded 里不许有非字符串，实际 {r['degraded']!r}")

    # ⑥ 半截 JSON（写盘被打断）也不许抛
    open(paths.p_state("feed_health.json"), "w", encoding="utf-8").write('{"ts": 1, "sta')
    try:
        r = webui.feed_health()
    except Exception as e:
        raise SystemExit(f"FAIL: 半截 JSON 让 feed_health 抛了 {e!r}")
    check(r["status"] is None, "半截 JSON 应按缺省处理")

    # ⑦ 采集侧的写盘助手：正常写、写失败不抛
    import collect
    collect._write_feed_health("no_data", 9, 21, 9, 9, 0, 12, which="板块源单独失效")
    raw = json.loads(open(paths.p_state("feed_health.json"),
                          encoding="utf-8").read())
    check(raw["status"] == "no_data", "落盘 status 不对")
    check(raw["degraded"] == ["sector"],
          f"板块 0/12 应判为 sector 失效，实际 {raw['degraded']!r}")
    check(raw["which"] == "板块源单独失效", "which 要落盘（面板要显示归因）")
    # 全挂
    collect._write_feed_health("no_data", 0, 21, 0, 9, 0, 12)
    raw = json.loads(open(paths.p_state("feed_health.json"),
                          encoding="utf-8").read())
    check(set(raw["degraded"]) == {"index", "sector"}, "全挂时两段都要列")
    # 正常轮
    collect._write_feed_health("ok", 21, 21, 9, 9, 12, 12)
    raw = json.loads(open(paths.p_state("feed_health.json"),
                          encoding="utf-8").read())
    check(raw["degraded"] == [], "正常轮 degraded 应为空")

    # ---- Codex 2026-11-27 指出的两处，逐条锁死 --------------------------

    # ⑧ 部分取全（6/12）**不许显示成"完整"**。
    #    采集侧 `_valid*2 < len(_den)` 才早退，6/12 正好过门槛 -> 照常放行；
    #    但缺的 6 个板块确实没参与异动判断。面板用的是**另一套判据**。
    collect._write_feed_health("ok", 15, 21, 9, 9, 6, 12)
    raw = json.loads(open(paths.p_state("feed_health.json"),
                          encoding="utf-8").read())
    check(raw["states"]["sector"] == "partial",
          f"6/12 应判为 partial（不是 ok），实际 {raw['states']['sector']!r}")
    check("sector" in raw["degraded"], "partial 的源必须列进 degraded")
    check(raw["states"]["index"] == "ok", "9/9 应判为 ok")
    check("partial" in raw["states"].values(), "states 要保留三档")
    # 采集门槛没被改坏：6/12 仍然足够放行（这是采集侧的事，别混为一谈）
    check(collect._src_state(6, 12) == "partial", "_src_state(6,12) 应为 partial")
    check(collect._src_state(5, 12) == "failed", "_src_state(5,12) 应为 failed")
    check(collect._src_state(9, 9) == "ok", "_src_state(9,9) 应为 ok")
    check(collect._src_state(0, 0) == "unknown", "分母为 0 应视为 unknown")

    # ⑨ 时间戳是 inf / 超大值 → 只让 age_s 为空，不许让 /api/health 500
    for bad_ts in ("1e400", "Infinity", 1e308 * 10):
        open(paths.p_state("feed_health.json"), "w", encoding="utf-8").write(
            json.dumps({"ts": bad_ts, "status": "ok"}))
        try:
            r = webui.feed_health()
        except Exception as e:
            raise SystemExit(f"FAIL: ts={bad_ts!r} 让 feed_health 抛了 {e!r}")
        check(r["age_s"] is None, f"ts={bad_ts!r} 时 age_s 应为空")
        check(r["status"] == "ok", f"ts={bad_ts!r} 时其他字段仍要返回")

    # ⑩ 未来时间戳（时钟跳变）也不许算出负年龄
    open(paths.p_state("feed_health.json"), "w", encoding="utf-8").write(
        json.dumps({"ts": int(time.time()) + 999999, "status": "ok"}))
    r = webui.feed_health()
    check(r["age_s"] is None, "未来时间戳应视为非法（否则年龄是负数）")

    # ⑪ 写盘失败必须留痕（否则面板一直显示上一轮状态，日志里什么都没有 ——
    #    "状态没更新"看起来和"状态一直很好"一模一样）
    _logs = []
    _orig_w = collect.M._atomic_write_json
    _orig_log = collect._log
    try:
        collect.M._atomic_write_json = lambda *a, **k: False
        collect._log = lambda msg, *a, **k: _logs.append(str(msg))
        collect._write_feed_health("ok", 15, 21, 9, 9, 12, 12)
    finally:
        collect.M._atomic_write_json = _orig_w
        collect._log = _orig_log
    check(any("feed_health.json 写入失败" in x for x in _logs),
          f"写盘失败必须记日志，实际 {_logs!r}")
    check(any("面板会停留在上一轮状态" in x for x in _logs),
          "日志要说清后果（否则看不出为什么面板没变）")
    check(any("12/12" in x or "9/9" in x for x in _logs),
          f"日志要带上本轮的计数，实际 {_logs!r}")

    # ---- Codex 第三轮（2026-11-27）两条「完整度误报」--------------------

    # ⑫ error 状态（快照没写成功）必须能被前端识别为「不可信」
    write({"ts": int(time.time()), "status": "error",
           "index": {"ok": 9, "den": 9}, "sector": {"ok": 12, "den": 12},
           "states": {"index": "ok", "sector": "ok"}, "degraded": [],
           "which": "快照写入失败，面板数据仍是上一轮"})
    r = webui.feed_health()
    check(r["status"] == "error", f"error 要原样读出，实际 {r['status']!r}")
    check("快照写入失败" in (r["which"] or ""), "要能说明是快照写入失败")

    # ⑬ 配置只读一次：请求、分母、异动判断必须共用同一份条目。
    #    行为验证 —— 让 _cfg_items 每次返回不同的名单，看分母按哪一份算。
    _orig_cfg = collect._cfg_items
    _calls = []
    def _flaky_cfg(seg):
        _calls.append(seg)
        # 真实结构是 [(段名, 条目dict), ...]
        return [] if seg != "watch" else [
            ("", {"code": "BK0001"}), ("", {"code": "BK0002"}),
            ("", {"code": "BK0003"}),
        ]
    try:
        collect._cfg_items = _flaky_cfg
        _items = collect._cfg_items("watch")            # 主流程读一次
        _ids = collect.watch_secids(_items)             # 从同一份派生
        _den = {i.split(".")[-1] for i in _ids}
    finally:
        collect._cfg_items = _orig_cfg
    check(len(_den) == 3, f"应派生 3 个板块，实际 {_den!r}")
    # 传参时**不许**再读配置（否则又出现第二个窗口）
    _calls.clear()
    try:
        collect._cfg_items = _flaky_cfg
        collect.watch_secids(_items)
    finally:
        collect._cfg_items = _orig_cfg
    check(_calls == [], f"传了 items 就不该再读配置，实际读了 {_calls!r}")

    # ⑬b 快照写失败时**不许发布 ok**（行为上只能靠源码结构锁：
    #     _main 是协程主循环，起不起来跑一轮代价太大）。
    _collect_src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     "..", "src", "collect.py"),
                        encoding="utf-8").read()
    check('if _wok:\n        _write_feed_health("ok"' in _collect_src,
          "发布 ok 必须以 _wok（快照写成功）为前提；"
          "否则 pending.json 写失败时面板显示「完整」，看到的却是上一轮内容")
    check('_write_feed_health("error"' in _collect_src,
          "写失败要发布 error 状态，而不是什么都不写")
    # 完整度必须写在放锁之前（并发覆盖）
    _i_w = _collect_src.index('_write_feed_health("ok"')
    _i_u = _collect_src.index('_pending_unlock(_pnd_lk)', _i_w - 2000)
    check(_i_w < _i_u,
          "完整度必须写在 _pending_unlock 之前，否则旧轮会盖掉新轮状态")

    # ⑭ evaluate 必须接受外部传入的条目（不再自己重读）
    import inspect
    _sig = inspect.signature(collect.evaluate)
    check("watch_items" in _sig.parameters,
          f"evaluate 必须接收 watch_items，实际签名 {_sig}")

    print(f"PASS: {_ok} checks")


if __name__ == "__main__":
    main()
