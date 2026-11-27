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
        raise SystemExit("  ❌ " + msg)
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
            raise SystemExit(f"  ❌ 坏数据 {case!r} 让 feed_health 抛了 {e!r}")
        check(isinstance(r, dict) and "degraded" in r,
              f"坏数据 {case!r} 也要返回完整形状")
        check(all(isinstance(x, str) for x in r["degraded"]),
              f"degraded 里不许有非字符串，实际 {r['degraded']!r}")

    # ⑥ 半截 JSON（写盘被打断）也不许抛
    open(paths.p_state("feed_health.json"), "w", encoding="utf-8").write('{"ts": 1, "sta')
    try:
        r = webui.feed_health()
    except Exception as e:
        raise SystemExit(f"  ❌ 半截 JSON 让 feed_health 抛了 {e!r}")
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

    print(f"  ✅ {_ok} 项全部通过")


if __name__ == "__main__":
    main()
