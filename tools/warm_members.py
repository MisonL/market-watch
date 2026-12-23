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

取数路径（2026-12-18 起）：**板块列表优先走免费接口**
（`data.eastmoney.com`，`MW_FREE_SECTORS=0` 可关），免费接口不可用或
只拿到 <900 个时才回退代理翻页；**成分股同样先走免费接口**（`clist()`
对 `b:BKxxxx` 的免费分支），代理/云端只是兜底 —— 所以 `proxy` 不是
必需项（只有回退路径需要）。代理取数走 `proxy_json`（绕开直连探测与
本地限流）；没有代理时回退路径会失败退出，避免拿本机 IP 硬撞东财。

## 状态边界

除 `<repo>/state/cache/members/` 这份缓存、以及供自检读取的
`state/cache/marketwarm-status.json`（最近一次**完整**运行的 ts/rc/reason）
外，其余运行状态（dead_hosts、rate、daily 等）都写在临时 `MW_DIR` 沙箱里
—— 预热不改变生产的熔断/配额状态。缓存文件本身与 app 正常跑出来的完全
同构（同一把锁、同一格式）。
"""
import argparse
import datetime
import json
import os
import shutil
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# launchd 重定向日志里，不由 app 脚本轮转的几份。清单放常量是为了让测试
# 能锁住它：删掉/拼错一个名字（审查 M12 的形态）必须变红。
_MAINT_LOGS = ("marketwarm.out", "marketwarm.err",
               "marketproxy.out", "marketproxy.err")

# 每次**完整**预热落一份状态，供 selfcheck 在 08:4x 直接判红。
# 只写完整运行（`--limit` 调试运行不写，否则会用 rc=0 掩盖当天失败）。
_LAST_LIMIT = 0
_LAST_REASON = "ok"


def _same_day_skip(newest_mtime, now=None, today=None):
    """缓存**今天**已经刷新过 -> 备份性预热不必再打一轮（纯函数，便于测）。

    ⚠️ 2026-12-17（实测）：容器**每次重启**都会 RUN_AT_START 跑一遍 warm
    （原意是"全新卷立刻开始填缓存"）。而 08:30 已经刷过当日缓存时，这一轮
    纯属重复劳动 —— 更糟的是它可能失败：今天 11:35 重启后第一件事就是
    `没取到任何板块代码（代理不可用？）`（午休时段的列表接口空回），
    于是状态文件 rc=1，自检整轮报 `❌ 上次预热 rc=1`，直到次日 08:30。
    这不是真故障，却是**我们自己制造的红**（重启一次红一天）。

    判据只认"缓存文件的最新 mtime 是不是今天"：是 -> 跳过。
    """
    if newest_mtime is None:
        return False
    try:
        _now = datetime.datetime.now() if now is None else now
        _today = _now.date() if today is None else today
        return datetime.date.fromtimestamp(newest_mtime) == _today
    except Exception:
        return False


def _status_ok_today(path=None, now=None):
    """今天那次预热**成功**了吗（读状态文件，失败/缺失/非今天都算否）。"""
    try:
        _p = path or _status_path()
        with open(_p, encoding="utf-8") as f:
            _d = json.load(f)
        if not isinstance(_d, dict) or _d.get("rc") != 0:
            return False
        _t = str(_d.get("time") or "")[:10]
        _today = (datetime.datetime.now() if now is None
                  else now).date().isoformat()
        return _t == _today
    except Exception:
        return False


def _nontrading_skip(is_td, newest_mtime, now=None, fresh_s=5 * 86400,
                     trading_days_since=None):
    """非交易日且缓存仍新鲜 -> 跳过本轮（不发 1058 个请求）。

    缓存 TTL 是 7 天；5 天内必然还有至少一个交易日能刷新，因此非交易日
    不必为了“保持新鲜”而空打一轮。缓存缺失/接近 TTL 时仍预热。
    `trading_days_since` 是自缓存时刻以来已经过去的交易日数：>0 说明
    连续漏跑（工作日没预热），周末应补跑而不是继续跳过。
    """
    if is_td:
        return False
    if newest_mtime is None:
        return False
    if trading_days_since is None or trading_days_since > 0:
        return False
    return ((time.time() if now is None else now) - newest_mtime) < fresh_s


def _status_path():
    return (os.environ.get("MW_WARM_STATUS_FILE")
            or os.path.join(_ROOT, "state", "cache",
                            "marketwarm-status.json"))


def _write_status(path, rc, reason):
    """原子写状态（0600）。selfcheck 的 `[预热任务]` 读它。"""
    _dir = os.path.dirname(path)
    if _dir:
        os.makedirs(_dir, exist_ok=True)
    payload = {"ts": time.time(),
               "time": time.strftime("%Y-%m-%d %H:%M:%S"),
               "rc": int(rc), "reason": str(reason)[:200]}
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    os.replace(tmp, path)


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


def _paged_codes(fetch, fs, max_pn=20, pz=100, with_meta=False):
    """翻页取某个 fs 下的板块代码（去重、按长度提前收工）。

    `fetch(url)` 返回与 `cj()` 同构的 dict（或 None）；单独抽出来是为了
    让「翻页终止条件」可测 —— 云端对 pz 有上限（实测 500 只回 100 行），
    不翻页会少拿 80% 的板块。

    ⚠️ 2026-12-03（审查 P2）：原先 `total = data.get("total") or len(out)`
    在服务端**不返回 total** 时把"本页长度"当成总数，第一页就 break ——
    两个 fs 各 100 个 = 200 < 900，预热直接中止。现在：
      · total 存在 -> 按 total 收工；
      · total 缺失 -> 翻到空页/短页为止（与 marketlib.clist 同口径）；
      · `with_meta=True` 返回 `(codes, complete)`，供调用方区分"取全"与
        "翻到上限仍未确认"。
    """
    out, pn = [], 1
    _complete = False
    while pn <= max_pn:
        url = ("https://push2.eastmoney.com/api/qt/clist/get?"
               f"pn={pn}&pz={pz}&po=1&np=1&fltt=2&invt=2&fid=f62&fs={fs}"
               f"&fields=f12")
        d = fetch(url) or {}
        data = d.get("data") or {} if isinstance(d, dict) else {}
        diff = data.get("diff") or []
        out += [x.get("f12") for x in diff
                if isinstance(x, dict) and x.get("f12")]
        total = data.get("total")
        if not diff:
            _complete = True          # 空页 = 自然结束
            break
        if isinstance(total, int) and not isinstance(total, bool) and total > 0:
            if len(out) >= total:
                _complete = True
                break
        elif len(diff) < pz:
            _complete = True          # 无 total：短页视为末页
            break
        pn += 1
    _codes = sorted(set(out))
    return (_codes, _complete) if with_meta else _codes


def _run(argv=None):
    global _LAST_LIMIT, _LAST_REASON
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--workers", type=int, default=6,
                    help="并发抓取数（默认 6）")
    ap.add_argument("--limit", type=int, default=0,
                    help="只预热前 N 个板块（0 = 全部，调试用）")
    a = ap.parse_args(argv if argv is not None else sys.argv[1:])
    _LAST_LIMIT = int(a.limit or 0)
    _LAST_REASON = "ok"

    # 维护任务（本预热任务 + SSH 隧道）的 launchd 日志没有 app 脚本轮转，
    # 由本工具每天跑的时候顺手做一次单代轮转（阈值 512KB，与 selfcheck 同）。
    for _n in _MAINT_LOGS:
        _rotate(os.path.join(_ROOT, "logs", _n))

    # 沙箱：除 members 缓存外，不碰生产运行状态
    os.environ["MW_DIR"] = tempfile.mkdtemp(prefix="mw_warmer_")
    for _d in ("state/history", "state/cache", "conf", "logs"):
        os.makedirs(os.path.join(os.environ["MW_DIR"], _d), exist_ok=True)
    sys.path.insert(0, os.path.join(_ROOT, "src"))

    import marketlib as M
    import hot

    hot.CACHE = os.path.join(_ROOT, "state", "cache", "members")
    hot._mem_deadline[0] = 0                 # 不设预算

    # 非交易日且缓存新鲜 -> 跳过（w3 P2-8：周末/节假日仍打 1058 个请求，
    # 集中同一出口会加大东财风控面）。缓存接近 TTL 时仍预热。
    # ⚠️ 这一步放在代理检查**之前**：周末缓存新鲜时，代理临时停掉也不该
    # 报 rc=2（没有需要预热的东西）；缓存陈旧/缺失时才要求代理可用。
    try:
        _is_td = bool(M.is_trading_day(datetime.date.today(), warn=False))
    except Exception:
        _is_td = True                        # 日历不可用时不拦，宁可多跑
    _newest_mt = None
    try:
        _mfs = [os.path.join(hot.CACHE, f) for f in os.listdir(hot.CACHE)]
        _mfs = [f for f in _mfs if os.path.isfile(f)]
        if _mfs:
            _newest_mt = max(os.path.getmtime(f) for f in _mfs)
    except Exception:
        pass
    _td_since = None
    if _newest_mt is not None:
        try:
            _d0 = datetime.date.fromtimestamp(_newest_mt)
            _d1 = datetime.date.today()
            _td_since, _steps = 0, 0
            _d = _d0
            while _d < _d1 and _steps < 60:
                _d += datetime.timedelta(days=1)
                _steps += 1
                if M.is_trading_day(_d, warn=False):
                    _td_since += 1
        except Exception:
            _td_since = None
    # ⚠️ 只在"今天刷过 **且** 今天那次是成功的"才跳过：失败过就要重试。
    if _same_day_skip(_newest_mt) and _status_ok_today():
        print("成分股缓存今天已成功刷新过，跳过本轮预热"
              "（容器重启触发的重复预热会空打接口、失败还会把状态写成 rc=1）",
              flush=True)
        _LAST_REASON = "cache refreshed today (ok)"
        return 0
    if _nontrading_skip(_is_td, _newest_mt, trading_days_since=_td_since):
        print("非交易日且成分股缓存最新一份 <5 天、期间无交易日，"
              "跳过本轮预热", flush=True)
        _LAST_REASON = "non-trading-day, cache fresh"
        return 0

    _cfg = {}
    try:
        with open(os.path.join(_ROOT, "conf", "config.json"),
                  encoding="utf-8") as f:
            _cfg = json.load(f)
    except Exception:
        _cfg = {}
    # 与 marketlib 同口径：MW_PROXY 出现即优先（空串也算显式值），
    # 未设置才读 config 的 proxy —— 见 `_pick_proxy`。
    _proxy = _pick_proxy(os.environ.get("MW_PROXY"), _cfg)
    # ⚠️⚠️ 2026-12-23：**无代理不再等于"没法预热"**。原先这里直接 `return 2`
    # （"本工具只走代理，不拿本机 IP 空撞东财"），那句话已经不成立：
    # `[实测]` 2026-12-23 12:38 生产容器内（`MW_PROXY=''`，完全直连）随机
    # 抽 30 个板块跑 `hot._clist("b:BKxxxx","f12")` → **30/30 有数据，
    # 均 0.18s、p95 0.33s**，按此速率全量 1047 个板块约 3 分钟。
    # 而 `marketlib.clist()` 对 `b:BKxxxx` **本来就先走免费源**、代理只是
    # 兜底（12-19 复审 P3-11 已把注释订正过来，代码却没跟着改）。
    # 后果是实的：12-22 15:10 代理下线后 **members 缓存零写入**（实测
    # `find -newermt` = 0 个文件），TTL 7 天，12-29 起成分股全面过期 →
    # 热点榜退化成子集，而 `[预热任务]` 会每天报 ❌。
    # 所以：有代理时照旧强制走代理；没代理时**保留直连/免费口径**继续跑。
    M.set_data_deadline(None)          # 预热是批量操作，不套单轮取数截止
    if not _proxy:
        print("未配置代理 —— 按免费/直连通道预热（clist 的免费分支优先，"
              "代理只是兜底）", flush=True)
        _LAST_REASON = "ok via free channel (no proxy)"
    else:
        M.PROXY = _proxy
        # members 全部走云端代理：直接复用 proxy_json 当 cj，跳过直连探测与
        # 本地限流（预热是一次性批量操作，不需要为每个板块付一次直连失败）。
        M.cj = M.proxy_json

    # ⚠️ 2026-12-18：板块**列表**优先走免费接口（`data.eastmoney.com`，
    # 与 analyze 的免费路径同一条，见 marketlib._em_free_rows）。
    # `[实测]` 12-17~12-18：出口机 `.190` 没了之后代理不可用，预热每天
    # rc=1（「没取到任何板块代码」），自检跟着红「上次预热 rc=1」——
    # 而免费接口在生产容器里 495/495、576/576 稳定全量。预热不该再为
    # 「列表」这一步依赖代理。
    # ⚠️ 2026-12-19（复审 P3-11 订正）：**成分股也走免费接口** ——
    # `marketlib.clist()` 对 `b:BKxxxx` 同样先走免费源，代理只是兜底
    # （`marketlib.py` 的 `_free_ok` 判据）。早先"成分股仍走代理"的注释
    # 与实现相反，照它排障会查错地方。
    _free_codes = []
    _free_incomplete = False
    if os.environ.get("MW_FREE_SECTORS", "1") != "0":
        try:
            _f2, _f2ok = M._em_free_rows("m:90+t:2", keys="f12,f14")
            _f3, _f3ok = M._em_free_rows("m:90+t:3", keys="f12,f14")
            _free_codes = sorted(
                {str(x.get("f12")) for x in (_f2 + _f3)
                 if isinstance(x, dict) and x.get("f12")})
            # ⚠️ 2026-12-19（复审 P2-2）：**免费路径也要有完整性判据**。
            # 代理翻页那条有（total 对不上 → 退出码按失败计），免费这条
            # 原先只靠"≥900 个"这个魔数：服务端说 t:3 有 576 行、实际只
            # 回 450 行时，1076→945 仍 ≥900 → 报成功，但约 126 个板块的
            # 成分股缓存没刷新，热点榜残缺而**无人知情**。
            # 判据与服务端口径一致：拿到了 total 就得对得上。
            for _rows, _tot, _fs in ((_f2, _f2ok, "m:90+t:2"),
                                     (_f3, _f3ok, "m:90+t:3")):
                if _tot and len(_rows) < _tot:
                    _free_incomplete = True
                    print(f"警告：免费板块接口 {_fs} 只回了 {len(_rows)}/"
                          f"{_tot} 行（服务端说更多）—— 仍预热已取到的部分，"
                          "但退出码按失败计", file=sys.stderr)
        except Exception as _fe:
            print(f"免费板块接口失败（{_fe}）—— 回退翻页"
                  "（有代理走代理，无代理走直连）", file=sys.stderr)
            _free_codes = []
    if len(_free_codes) >= 900:
        print(f"板块代码（免费接口）{len(_free_codes)} 个，workers={a.workers}",
              flush=True)
        return _warm_all(_free_codes, a.workers, a.limit,
                         incomplete=_free_incomplete)
    if _free_codes:
        print(f"免费接口只取到 {len(_free_codes)} 个板块（<900，疑似半途）"
              f"—— 回退翻页（有代理走代理，无代理走直连）", file=sys.stderr)

    # 翻页兜底也得分部署形态：没代理时 `M.proxy_json` 是死路，
    # 该用当前 cj（直连/免费），否则这里必然空手而归并把原因写成"代理不可用"。
    _list_cj = M.proxy_json if _proxy else M.cj
    _t2, _ok2 = _paged_codes(_list_cj, "m:90+t:2", with_meta=True)
    _t3, _ok3 = _paged_codes(_list_cj, "m:90+t:3", with_meta=True)
    codes = sorted(set(_t2) | set(_t3))
    _incomplete = not (_ok2 and _ok3)
    if _incomplete:
        print("警告：板块列表分页未确认完整（total 缺失或翻到上限）—— "
              "仍预热已取到的部分，但退出码按失败计", file=sys.stderr)
    if not codes:
        print("没取到任何板块代码（代理不可用？）", file=sys.stderr)
        return 1
    # ⚠️ 少于 900 个基本可以断定是代理/列表半途失败（全市场常年在 1000+
    # 个板块）。继续跑只会把一部分缓存烘热、其余留白，而且退出码还是 0
    # —— 看起来"预热成功"，实际热点榜仍会缺。宁可失败退出，让人看见。
    # ⚠️ 2026-12-03（实跑发现）：`--limit` 是调试用的截断，必须放在完整性
    # 守卫**之后**。原先先截断再校验，`--limit 5` 永远被当成"列表只有 5 个"
    # 中止 —— 调试路径根本走不通。
    if len(codes) < 900:
        print(f"板块代码只有 {len(codes)} 个（疑似列表/代理半途失败），"
              f"中止以免只预热一部分", file=sys.stderr)
        return 1
    return _warm_all(codes, a.workers, a.limit, incomplete=_incomplete)


def _warm_all(codes, workers, limit=0, incomplete=False):
    """对给定的板块代码列表跑成分股预热。返回进程退出码。

    两路（免费列表 / 代理翻页）共用这一段 —— 预热的失败判据只有一份，
    避免"免费路径漏了完整性检查"这类分叉。
    """
    import hot               # 与 _run 同款延迟导入（要先设好 MW_DIR/M.cj）
    if limit:
        codes = codes[:limit]
    print(f"板块代码 {len(codes)} 个，workers={workers}", flush=True)

    from concurrent.futures import ThreadPoolExecutor, as_completed
    ok = miss = err = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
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
    # 部分失败不能报成功（审查 P2）：列表分页未确认、抓取异常、或过多
    # 板块 miss（>3，容忍个别无成分股的板块）都按失败退出。
    return 0 if (err == 0 and not incomplete and miss <= 3) else 1


def _pick_proxy(env_value, cfg):
    """解析生效的代理地址 —— 与 marketlib 同口径。

    MW_PROXY **出现即优先，空串也算显式值**（`.env` 里 `MW_PROXY=` 表示
    "不用代理"并覆盖 config.json 的 proxy）；未设置（None）才读
    config.json。原写法 `env or cfg` 会让空串回落 config，与
    collect/analyze 语义分叉（2026-12-08 评审 P2）。
    """
    if env_value is None:
        _v = cfg.get("proxy") if isinstance(cfg, dict) else ""
    else:
        _v = env_value
    return _v.strip() if isinstance(_v, str) else ""


def main(argv=None):
    """执行预热并落状态；`--limit` 调试运行不覆盖生产状态。"""
    _sp = _status_path()
    try:
        rc = _run(argv)
    except SystemExit:
        raise                       # --help 等，状态不变
    except Exception as e:
        # 调试运行（--limit）崩了也不能把生产状态改成 rc=99。
        if _LAST_LIMIT == 0:
            try:
                _write_status(_sp, 99, f"{type(e).__name__}: {str(e)[:160]}")
            except Exception:
                pass
        raise
    if _LAST_LIMIT == 0:
        try:
            _write_status(_sp, rc, (_LAST_REASON if rc == 0 else
                                    {1: "list/members incomplete",
                                     2: "proxy not configured"}.get(
                                         rc, "failed")))
        except Exception as e:
            print(f"警告：预热状态写入失败: {type(e).__name__}: {e}",
                  file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())
