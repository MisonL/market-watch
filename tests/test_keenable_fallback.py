"""keenable 第三级云端兜底（2026-12-03）。

## 现场

`[实测]` 12-03 11:40~12:02：本机到东财 http/https 全部空回复，firecrawl
网关连续 5xx 进入冷却 —— 直连/代理/云端同时不可用，collect 每轮
`no_data` 整轮跳过。而 keenable 从自己的云端出口能取到同一份 JSON
（实测 http push2his 2.4s、https push2 5.5s），返回的 `content` 是原始
正文，可直接 json.loads。

## 判据

① `--max-age-hours 0` 必须逐字在 argv 里 —— 与 firecrawl 的 `--max-age 0`
   同型的缓存坑：行情 URL 每轮完全相同，吃缓存会把旧价格伪装成实时
② 失败要武装**递增冷却**（跨进程落盘）、成功清零计数
③ 输出形状必须校验：错误响应是 `{"error": ...}`，没有 `content`，
   不得当成"兜底成功"
④ 每进程调用次数有上限（保护云端额度）
⑤ 接线顺序：代理 -> firecrawl -> keenable；firecrawl 成功时 keenable
   一次都不发
"""
import datetime
import json
import os
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_keenable_")
os.environ["MW_DIR"] = _SANDBOX
for _d in ("state/history", "state/cache", "conf", "logs"):
    os.makedirs(os.path.join(_SANDBOX, _d), exist_ok=True)
sys.path.insert(0, os.path.join(_ROOT, "src"))

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


import marketlib as M  # noqa: E402


class _R:
    def __init__(self, rc, out, err=""):
        self.returncode = rc
        self.stdout = out
        self.stderr = err


_orig_exec = M._keenable_exec
_orig_cli = M._KEENABLE_CLI
_orig_delay = M.KEENABLE_RETRY_DELAY
M.KEENABLE_RETRY_DELAY = 0          # 测试不真睡


def _reset_state():
    for _p in (M._KC_FAIL_FILE, M._KC_USAGE_FILE, M._FC_FAIL_FILE):
        try:
            os.remove(_p)
        except FileNotFoundError:
            pass
    M._kc_calls[0] = 0


def _stub_exec(rc, out, err="", sink=None):
    def _f(argv, timeout):
        if sink is not None:
            sink.append((list(argv), timeout))
        return _R(rc, out, err)
    M._keenable_exec = _f


try:
    M._KEENABLE_CLI = "/bin/echo"        # 只过 isfile 闸门，不会真的执行

    # ① argv：禁缓存 + 扩大截断上限
    _av = M._keenable_argv("http://push2his.eastmoney.com/x?y=1")
    check("--max-age-hours" in _av
          and _av[_av.index("--max-age-hours") + 1] == "0",
          "argv 缺 `--max-age-hours 0` —— keenable 会返回云端旧副本，"
          "旧价格伪装成实时（与 firecrawl 的 --max-age 0 同型坑）")
    check("--max-chars" in _av
          and int(_av[_av.index("--max-chars") + 1]) >= 100000,
          "argv 的 --max-chars 太小，大页 clist 会被截断成非法 JSON")

    # ①b CLI 定位不依赖 PATH（launchd 默认 PATH 不含 /usr/local/bin）
    _td_cli = tempfile.mkdtemp(prefix="mw_cli_")
    _bin_cli = os.path.join(_td_cli, "kc-test-bin")
    with open(_bin_cli, "w", encoding="utf-8") as _f:
        _f.write("#!/bin/sh\nexit 0\n")
    os.chmod(_bin_cli, 0o755)
    check(M._which_cli("kc-test-bin", ()) == "",
          "不存在的 CLI 被解析出了路径")
    check(M._which_cli("kc-test-bin", (_td_cli,)) == _bin_cli,
          "常见安装目录兜底没生效 —— launchd 里会找不到 keenable")

    # ② 成功：content 原样返回，计数清零
    _reset_state()
    # 断言**实际执行**的 argv，而不只是 `_keenable_argv()` 的返回值 ——
    # 否则把调用处换成一条裸命令（丢 --max-age-hours 0）测试仍绿。
    _sink = []
    _stub_exec(0, json.dumps({"content": '{"rc":0,"data":{"diff":[1]}}',
                              "url": "u"}), sink=_sink)
    _got = M.keenable_get("http://x/y")
    check(_sink and _sink[0][0] == M._keenable_argv("http://x/y"),
          "keenable_get 没把 `_keenable_argv()` 的结果交给执行器 —— "
          f"实际 argv={_sink[0][0] if _sink else None}")
    check(all("--max-age-hours" in _a and "0" in _a
              for _a, _t in _sink),
          "实际执行的 argv 丢了 `--max-age-hours 0`（会吃云端缓存）")
    check(_got == '{"rc":0,"data":{"diff":[1]}}',
          f"keenable_get 没返回 content 原文: {_got!r}")
    _d = M.keenable_json("http://x/y")
    check(_d == {"rc": 0, "data": {"diff": [1]}},
          f"keenable_json 解析错误: {_d!r}")

    # ③a 探针失败**不得**写生产冷却（审查 P2-1）：自检的逐台探测
    # 在盘中不能把生产兜底按停；真实请求失败才记账。
    _reset_state()
    _stub_exec(6, '{"error":"boom","type":"channel_down"}', 'error: boom')
    _orig_kb = M._kc_fail_bump
    _kb = []
    M._kc_fail_bump = lambda *a, **k: (_kb.append(1), (120, 1))[1]
    try:
        check(M.keenable_get("http://x/probe", probe=True) is None,
              "探针失败应返回 None")
        check(not _kb, "probe=True 仍写生产 keenable 冷却 —— "
              "自检探针会在盘中按停兜底")
        M.keenable_get("http://x/real")
        check(len(_kb) == 1, f"非探针失败应记账一次，实得 {len(_kb)} 次")
    finally:
        M._kc_fail_bump = _orig_kb

    # ③ 失败：rc!=0（stderr 是错误 JSON）-> None + 递增冷却（落盘）
    _reset_state()
    # ⚠️ 真实形态：错误 JSON 在 **stdout**，stderr 只有一行 error: …
    _stub_exec(6, '{"error":"rate limited","type":"rate_limited"}',
               'error: rate limited')
    check(M.keenable_get("http://x/y") is None, "rc!=0 未返回 None")
    _fail = json.load(open(M._KC_FAIL_FILE, encoding="utf-8"))
    check(int(_fail.get("n") or 0) >= 1 and float(_fail.get("until") or 0) > 0,
          f"失败未武装冷却/计数: {_fail}")
    # 冷却期内第二次调用不得再执行 CLI（跨进程语义靠落盘文件）
    _sink = []
    _stub_exec(0, json.dumps({"content": "{}"}), sink=_sink)
    check(M.keenable_get("http://x/y") is None and not _sink,
          "冷却期内仍发起了 keenable 调用 —— 每轮都会白等/烧额度")

    # ③b target_error 就地重试一次；其余错误不重试
    _reset_state()
    _sink = []
    _stub_exec(6, '{"error":"Bad gateway","type":"target_error"}',
               'error: Bad gateway', sink=_sink)
    check(M.keenable_get("http://x/y") is None, "target_error 未返回 None")
    check(len(_sink) == 2,
          f"target_error 应就地重试 1 次（共 2 次调用），实际 {len(_sink)} 次")
    # ⚠️ target_error 是**这个 URL** 到不了目标，不是通道故障 —— 不得武装
    # provider 级冷却，否则同轮后续 URL（含板块行情）会被全部挡掉。
    check(not os.path.exists(M._KC_FAIL_FILE)
          or float(json.load(open(M._KC_FAIL_FILE, encoding="utf-8"))
                   .get("until") or 0) <= time.time(),
          "target_error 武装了 provider 级冷却 —— 同轮后续 URL 会被挡掉")
    # 只带 code、没有 type 的 target_unreachable 也必须按 per-URL 处理
    _reset_state()
    _sink = []
    _stub_exec(6, '{"error":"Bad gateway","code":"target_unreachable"}',
               'error: Bad gateway', sink=_sink)
    check(M.keenable_get("http://x/y") is None and len(_sink) == 2,
          f"code=target_unreachable（无 type）未按 target 处理/未重试，"
          f"实际调用 {len(_sink)} 次")
    check(not os.path.exists(M._KC_FAIL_FILE)
          or float(json.load(open(M._KC_FAIL_FILE, encoding="utf-8"))
                   .get("until") or 0) <= time.time(),
          "code=target_unreachable 武装了通道冷却")

    # 通道级失败（鉴权）不重试、且要记账冷却
    _reset_state()
    _sink = []
    _stub_exec(6, '{"error":"bad key","type":"auth_error"}',
               'error: bad key', sink=_sink)
    check(M.keenable_get("http://x/y") is None and len(_sink) == 1,
          f"鉴权类失败不该重试，实际调用 {len(_sink)} 次")
    check(float(json.load(open(M._KC_FAIL_FILE, encoding="utf-8"))
                .get("until") or 0) > 0,
          "通道级失败（鉴权）未武装冷却")

    # ④ 恢复后成功要清计数（否则失败罚时会永久停在最大值）
    _reset_state()
    _stub_exec(6, '{"error":"Bad gateway"}', 'error: Bad gateway')
    M.keenable_get("http://x/y")            # 先制造一次失败（n=1）
    # 模拟"冷却已到期"：保留 n，只把 until 拨回过去（真实进程要等 120s）
    _fd = json.load(open(M._KC_FAIL_FILE, encoding="utf-8"))
    _fd["until"] = 0
    with open(M._KC_FAIL_FILE, "w", encoding="utf-8") as _f:
        json.dump(_fd, _f)
    _stub_exec(0, json.dumps({"content": "{}"}))
    M.keenable_get("http://x/y")            # 冷却到期后成功
    _fail2 = json.load(open(M._KC_FAIL_FILE, encoding="utf-8"))
    check(int(_fail2.get("n") or 0) == 0, f"成功后连续失败计数未清零: {_fail2}")

    # ⑤ 形状校验：无 content / 非 JSON / 标量 JSON 都算失败
    for _out, _why in (
            (json.dumps({"error": "Bad gateway"}), "错误响应（无 content）"),
            (json.dumps({"content": "not json"}), "content 非 JSON"),
            (json.dumps({"content": "[1,2,3]"}), "content 是标量/数组 JSON")):
        _reset_state()
        _stub_exec(0, _out)
        check(M.keenable_json("http://x/y") is None,
              f"{_why} 被当成兜底成功")
        check(float(json.load(open(M._KC_FAIL_FILE, encoding="utf-8"))
                    .get("until") or 0) > 0,
              f"{_why} 未武装冷却 —— 网关持续故障时每次调用都白付往返")

    # ⑥ 每进程调用上限
    _reset_state()
    _sink = []
    _stub_exec(0, json.dumps({"content": "{}"}), sink=_sink)
    M._kc_calls[0] = M.KEENABLE_MAX_CALLS
    check(M.keenable_get("http://x/y") is None and not _sink,
          "达到每进程上限后仍发起了 keenable 调用 —— 长时间故障会无界烧额度")

    # ⑥b 当日额度（跨进程成本上限）：达到后不再发起；成功调用会占用额度
    _reset_state()
    _sink = []
    _reset_state()
    _stub_exec(0, json.dumps({"content": "{}"}), sink=_sink)
    with open(M._KC_USAGE_FILE, "w", encoding="utf-8") as _f:
        json.dump({"date": datetime.date.today().isoformat(),
                   "n": M.KEENABLE_DAILY_CAP}, _f)
    check(M.keenable_get("http://x/y") is None and not _sink,
          "达到当日额度上限后仍发起了 keenable 调用 —— 全站故障一天会烧穿余额")
    _reset_state()
    _stub_exec(0, json.dumps({"content": "{}"}))
    M.keenable_get("http://x/y")
    _u = json.load(open(M._KC_USAGE_FILE, encoding="utf-8"))
    check(_u.get("date") and int(_u.get("n") or 0) == 1,
          f"成功调用未计入当日额度: {_u}")

    # ⑥c 重试判据：只要还有一家云端可用，就不得判成"云端全灭"
    _reset_state()
    check(M._cloud_fallback_down() is False, "两家云端都可用却判成不可用")
    M._fc_fail_set(time.time() + 600)          # firecrawl 冷却
    check(M._cloud_fallback_down() is False,
          "firecrawl 冷却但 keenable 可用，仍被判成云端全灭 —— "
          "clist 会提前放弃重试（正是 12-03 12:18 板块仍缺的放大器）")
    # 判据只看**冷却**（CLI 缺失时调用本身会快速空回，不算"云端全灭"，
    # 否则 CI/容器这种没装 CLI 的环境会与生产行为分叉）
    M._kc_fail_bump()                          # keenable 也冷却
    check(M._cloud_fallback_down() is True, "两家都冷却却没判成云端全灭")
    _reset_state()

    # ⑦ 接线与顺序：firecrawl 成功 -> keenable 一次都不发
    _reset_state()
    _orig_proxy, _orig_fc, _orig_kj = M.proxy_json, M.firecrawl_json, M.keenable_json
    try:
        M.set_data_deadline(None)
        M.proxy_json = lambda *a, **k: None
        M.firecrawl_json = lambda *a, **k: {"src": "fc"}
        _boom = []
        M.keenable_json = lambda *a, **k: _boom.append(1) or {"src": "kc"}
        _r = M._fallback_get("https://kc-test.example/api", host="kc-test.example")
        check(_r == {"src": "fc"}, f"兜底链顺序错（firecrawl 成功却返回 {_r}）")
        check(not _boom, "firecrawl 成功时仍调用了 keenable —— 白白多付一次云端往返")

        # firecrawl 失败 -> keenable 接上
        # ⚠️ 必须换 URL：上一条断言（fc 成功）已把 `kc-test.example/api` 写进
        # 轮内 memo（同轮同 URL 共享一次兜底 = 12-29 的既定产品语义），复用
        # 同 URL 测链序只会测到 memo。链路切换语义在非复用 URL 上验证。
        M.firecrawl_json = lambda *a, **k: None
        M.keenable_json = lambda *a, **k: {"src": "kc"}
        _r2 = M._fallback_get("https://kc-test2.example/api", host="kc-test2.example")
        check(_r2 == {"src": "kc"}, f"firecrawl 失败后 keenable 未接上: {_r2!r}")

        # 全败 + probe=True：不记站点连击（承诺与 cj(probe=True) 一致）
        M.keenable_json = lambda *a, **k: None
        _k = M._site_key("https://kc-test.example/api")
        M._SITE_STRIKES.pop(_k, None)
        M._fallback_get("https://kc-test.example/api",
                        host="kc-test.example", probe=True)
        check(_k not in M._SITE_STRIKES, "probe=True 全败却记了站点连击")
    finally:
        M.proxy_json, M.firecrawl_json, M.keenable_json = \
            _orig_proxy, _orig_fc, _orig_kj
finally:
    M._keenable_exec = _orig_exec
    M._KEENABLE_CLI = _orig_cli
    M.KEENABLE_RETRY_DELAY = _orig_delay

print(f"ALL PASS ({_ok} 断言)")
