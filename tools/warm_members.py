#!/usr/bin/env python3
"""预热板块成分股缓存（`hot.members`）—— 冷启动 / 缓存过期后跑一次。

## 为什么需要

`hot.analyze()` 每轮的 members 预算是 40s（`hot.MEMBERS_BUDGET`），而
全市场约 1058 个板块、每个要一次 `clist(b:BKxxxx)`。冷启动时一轮只够
一两百个，其余板块当轮「成分股未取全」，热点榜是子集（推送会标注
「成分股未取全，N 个板块未参与排序」）。缓存 TTL 是 7 天，到期后会
再经历一次这样的窗口。

本工具并行预热这份缓存；跑完之后各轮直接命中，名次完整。

## 用法

    python3 tools/warm_members.py [--workers 6] [--limit N]

要求 `conf/config.json` 的 `proxy`（或 `MW_PROXY`）已配置 —— 本工具
**只走代理**（绕开直连探测与本地限流），没有代理会直接退出，避免拿
本机 IP 硬撞东财、把配额/风控打得更深。

## 状态边界

除 `<repo>/state/cache/members/` 这一份缓存外，所有运行状态（dead_hosts、
rate、daily 等）都写在临时 `MW_DIR` 沙箱里 —— 预热不改变生产的熔断/
配额状态。缓存文件本身与 app 正常跑出来的完全同构（同一把锁、同一格式）。
"""
import argparse
import json
import os
import shutil
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _rotate(path, limit=512 * 1024):
    """launchd 重定向日志的单代轮转：**copy + 原地截断**。

    与 marketlib.rotate_logs 同一理由：launchd 在 exec 前持有 O_APPEND 的
    fd，`os.replace` 会让后续输出继续写进 `.1`、原路径消失。copy 后截断
    同一 inode，fd 仍有效。只处理超过 limit 的文件。
    """
    try:
        if not (os.path.exists(path) and os.path.getsize(path) > limit):
            return
        sys.stdout.flush()
        sys.stderr.flush()
        with open(path, "rb") as src, open(path + ".1", "wb") as dst:
            shutil.copyfileobj(src, dst)
        try:
            os.chmod(path + ".1", 0o600)
        except Exception:
            pass
        with open(path, "r+b") as f:
            f.truncate(0)
        for _fd in (1, 2):
            try:
                os.lseek(_fd, 0, os.SEEK_END)
            except Exception:
                pass
    except Exception:
        pass


def _paged_codes(fetch, fs, max_pn=20, pz=100):
    """翻页取某个 fs 下的板块代码（去重、按长度提前收工）。

    `fetch(url)` 返回与 `cj()` 同构的 dict（或 None）；单独抽出来是为了
    让「翻页终止条件」可测 —— 云端对 pz 有上限（实测 500 只回 100 行），
    不翻页会少拿 80% 的板块。
    """
    out, pn = [], 1
    while pn <= max_pn:
        url = ("https://push2.eastmoney.com/api/qt/clist/get?"
               f"pn={pn}&pz={pz}&po=1&np=1&fltt=2&invt=2&fid=f62&fs={fs}"
               f"&fields=f12")
        d = fetch(url) or {}
        data = d.get("data") or {} if isinstance(d, dict) else {}
        diff = data.get("diff") or []
        out += [x.get("f12") for x in diff
                if isinstance(x, dict) and x.get("f12")]
        total = data.get("total") or len(out)
        if not diff or len(out) >= total:
            break
        pn += 1
    return sorted(set(out))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--workers", type=int, default=6,
                    help="并发抓取数（默认 6）")
    ap.add_argument("--limit", type=int, default=0,
                    help="只预热前 N 个板块（0 = 全部，调试用）")
    a = ap.parse_args(argv if argv is not None else sys.argv[1:])

    # 维护任务（本预热任务 + SSH 隧道）的 launchd 日志没有 app 脚本轮转，
    # 由本工具每天跑的时候顺手做一次单代轮转（阈值 512KB，与 selfcheck 同）。
    for _n in ("marketwarm.out", "marketwarm.err",
               "marketproxy.out", "marketproxy.err"):
        _rotate(os.path.join(_ROOT, "logs", _n))

    # 沙箱：除 members 缓存外，不碰生产运行状态
    os.environ["MW_DIR"] = tempfile.mkdtemp(prefix="mw_warmer_")
    for _d in ("state/history", "state/cache", "conf", "logs"):
        os.makedirs(os.path.join(os.environ["MW_DIR"], _d), exist_ok=True)
    sys.path.insert(0, os.path.join(_ROOT, "src"))

    import marketlib as M
    import hot

    _cfg = {}
    try:
        with open(os.path.join(_ROOT, "conf", "config.json"),
                  encoding="utf-8") as f:
            _cfg = json.load(f)
    except Exception:
        _cfg = {}
    _proxy = os.environ.get("MW_PROXY", "") or (
        _cfg.get("proxy") if isinstance(_cfg, dict) else "")
    _proxy = _proxy.strip() if isinstance(_proxy, str) else ""
    if not _proxy:
        print("未配置代理（conf/config.json 的 proxy 或 MW_PROXY）—— "
              "本工具只走代理，不拿本机 IP 空撞；退出", file=sys.stderr)
        return 2

    M.PROXY = _proxy
    # members 全部走云端代理：直接复用 proxy_json 当 cj，跳过直连探测与
    # 本地限流（预热是一次性批量操作，不需要为每个板块付一次直连失败）。
    M.cj = M.proxy_json
    M.set_data_deadline(None)
    hot.CACHE = os.path.join(_ROOT, "state", "cache", "members")
    hot._mem_deadline[0] = 0                 # 不设预算

    codes = sorted(set(_paged_codes(M.proxy_json, "m:90+t:2"))
                   | set(_paged_codes(M.proxy_json, "m:90+t:3")))
    if a.limit:
        codes = codes[:a.limit]
    if not codes:
        print("没取到任何板块代码（代理不可用？）", file=sys.stderr)
        return 1
    # ⚠️ 少于 900 个基本可以断定是代理/列表半途失败（全市场常年在 1000+
    # 个板块）。继续跑只会把一部分缓存烘热、其余留白，而且退出码还是 0
    # —— 看起来"预热成功"，实际热点榜仍会缺。宁可失败退出，让人看见。
    if len(codes) < 900:
        print(f"板块代码只有 {len(codes)} 个（疑似列表/代理半途失败），"
              f"中止以免只预热一部分", file=sys.stderr)
        return 1
    print(f"板块代码 {len(codes)} 个，workers={a.workers}", flush=True)

    from concurrent.futures import ThreadPoolExecutor, as_completed
    ok = miss = err = 0
    with ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex:
        futs = {ex.submit(hot.members, c): c for c in codes}
        for i, f in enumerate(as_completed(futs), 1):
            try:
                if f.result() is None:
                    miss += 1
                else:
                    ok += 1
            except Exception as e:
                err += 1
                if err <= 3:
                    print(f"ERR {futs[f]}: {type(e).__name__}: {str(e)[:80]}",
                          file=sys.stderr)
            if i % 200 == 0:
                print(f"{i}/{len(codes)} ok={ok} miss={miss} err={err}",
                      flush=True)
    print(f"DONE ok={ok} miss={miss} err={err}", flush=True)
    return 0 if err == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
