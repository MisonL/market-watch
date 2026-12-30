#!/usr/bin/env python3
"""SDK 驱动桥：以 claude CLI 兼容的方式，用 claude_agent_sdk 完成一次调用。

背景（2026-12-09 用户指令）：所有调用 claude code 的地方改由官方 SDK 驱动。
生产的两条 AI 路径（analyze.py 盘中轮次、selfcheck.py AI 冒烟）原先直接
exec `claude -p --output-format stream-json ...`；现在 argv 前缀换成
`python3 -B src/ai_sdk_run.py ... --cli-path <claude>`（见
marketlib.ai_driver_prefix，MW_AI_DRIVER=sdk 时为默认），由本脚本用
`claude_agent_sdk.query()` 驱动同一个 CLI。

为什么用子进程桥、而不是在 analyze.py 里直接 import SDK：
  1. 看门狗（marketlib.run_with_idle_watchdog）的超时/SIGTERM 只作用于
     **直接子进程**。桥收到 SIGTERM 后同步杀掉自己的全部后代（claude CLI
     及其子进程）再以 143 退出 —— 不依赖 asyncio 收尾，容器实测过只抛
     SystemExit 会留下孤儿 claude；
  2. SDK 的 asyncio 生命周期与主进程隔离，失败面收敛在这一个小脚本；
  3. 上层的预算/重试/重写/熔断/流解析（ai_extract_*、_StreamScanner）与
     自检的 AST 接线断言**一行都不用改** —— 前提是 stdout 事件流必须与
     CLI 的 stream-json 严格同形。

stdout 映射（硬约束：紧凑分隔符、中文不转义。marketlib 的
`_ai_stream_kind` / `_StreamScanner` 按 `"type":"assistant"`、`"text":"` 等
**字节子串**判定正文闸门，json.dumps 默认带 `", "` 与 `": "` 空格会直接
让首字节/正文闸门失效）：
  SystemMessage    -> {"type":"system","subtype":...,"model":...}
  StreamEvent      -> {"type":"stream_event","session_id":...,"event":<原始事件>}
  AssistantMessage -> {"type":"assistant","message":{"content":[...]},...}
  ResultMessage    -> {"type":"result","is_error":...,"result":...,"session_id":...,
                        "usage":{...},"total_cost_usd":...,"num_turns":...}
text 模式（--output-format text）：结束时一次性输出正文。

会话（常驻上下文）：`state/ai_session.json = {"date","session_id"}`。
`--fresh-session`（2026-12-30 轮换）：当日账本即使匹配也**不 resume**，本轮
起新会话并在结束后把新 session_id 写回账本——重写/重试不得再带该旗标，
否则会连新会话历史一起丢掉（判界与接线见 marketlib.ai_fresh_args）。
同一 "AI 交易日" 内逐轮 `--resume`；分界 08:30（与 warm 对齐，之前算前一日）。
跨日、resume 失败、或 resume 后空产出/错误 -> 回退新会话重试一次。
`CLAUDE_CONFIG_DIR` 指到 `state/claude`（随 state 卷持久化，容器重建不丢
transcript）。1M 上下文为该 CLI 默认；800k 自动压缩由环境变量
`CLAUDE_CODE_AUTO_COMPACT_WINDOW` 继承（由 compose/.env 注入）。

退出码：成功 0（is_error 的 result 也算 0，与 CLI 一致）；被信号收尾时
143/130/129（TERM/INT/HUP，清理完自己的全部后代后 `_exit`，不留孤儿）；
其余异常 1，并在 stderr 留一行 `ai_sdk_run:` 前缀的可定位错误。
"""

import asyncio
import json
import os
import re
import signal
import subprocess
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)


def _err(msg):
    sys.stderr.write(f"ai_sdk_run: {msg}\n")
    sys.stderr.flush()


def _parse(argv):
    """解析 claude 兼容旗标（-p/--model/--effort/--output-format/--verbose/
    --include-partial-messages/--tools）加桥私有的 --cli-path。

    未知 `--x` 直接报错：拼错的旗标若被静默吞掉，"以为禁了工具/限了
    effort" 会变成假象 —— 这类半接线缺陷在本仓库有专门的变异体家族。
    位置参数按 claude 语义视为 prompt（AI 冒烟走这条；生产轮次走 stdin）。
    """
    o = {"model": None, "effort": None, "output": "text",
         "partial": False, "tools": None, "cli_path": None,
         "scope": "main", "prompt": [], "fresh": False}
    _val = {"--model": "model", "--effort": "effort",
            "--output-format": "output", "--tools": "tools",
            "--cli-path": "cli_path", "--session-scope": "scope"}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("-p", "--print", "--verbose"):
            i += 1
        elif a in _val:
            if i + 1 >= len(argv):
                raise SystemExit(f"ai_sdk_run: 参数 {a} 缺值")
            o[_val[a]] = argv[i + 1]
            i += 2
        elif a == "--fresh-session":
            o["fresh"] = True
            i += 1
        elif a == "--include-partial-messages":
            o["partial"] = True
            i += 1
        elif a.startswith("--"):
            raise SystemExit(f"ai_sdk_run: 不支持的参数 {a}")
        else:
            o["prompt"].append(a)
            i += 1
    # ⚠️ 默认 text 与 CLI 一致：不传 --output-format 时 `claude -p` 输出纯文本。
    # 桥若默认 stream-json，AI_OUTPUT_MODE=text 的回退开关会把事件流当正文。
    if o["output"] not in ("stream-json", "text"):
        raise SystemExit(f"ai_sdk_run: 不支持的 --output-format {o['output']}")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,15}", o["scope"]):
        raise SystemExit(f"ai_sdk_run: --session-scope 非法 {o['scope']!r}")
    return o


# 会话分界：08:30 之前算前一日（复盘轮/凌晨手工调试不该延续昨日的盘内会话）。
_DAY_SHIFT = (8, 30)


def _session_key(now=None):
    now = time.time() if now is None else now
    lt = time.localtime(now)
    if (lt.tm_hour, lt.tm_min) < _DAY_SHIFT:
        lt = time.localtime(now - 86400)
    return time.strftime("%Y-%m-%d", lt)


def _ledger_txn(path, fn):
    """账本读/写都过同一把 flock（失败只退回无锁 —— 与旧行为一致）。

    ⚠️ 为什么要锁：analyze 轮与 selfcheck 冒烟可能同时跑桥。冒烟用独立
    `--session-scope smoke` 账本后跨调用者冲突已消除，但同 scope 下仍是
    读-改-写两步；锁把单步读/写串起来，写侧再用 pid 唯一 tmp —— 两个
    进程不会互相 promote 对方写了一半的文件。"""
    lock = path + ".lock"
    fh = None
    try:
        fh = os.fdopen(os.open(lock, os.O_CREAT | os.O_RDWR, 0o600), "r+")
        import fcntl
        fcntl.flock(fh, fcntl.LOCK_EX)
    except Exception:
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass
        return fn()
    try:
        return fn()
    finally:
        try:
            fh.close()          # close 即释放 flock
        except Exception:
            pass


def _ledger_path(M, scope):
    """main 语义的账本叫 ai_session.json；其它 scope 各用独立文件
    （冒烟不该把"回复 OK"混进盘中会话的 resume 链）。"""
    return M.p_state("ai_session.json" if scope == "main"
                     else f"ai_session_{scope}.json")


def _load_ledger(path):
    def _read():
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}
    return _ledger_txn(path, _read)


def _save_ledger(path, key, sid):
    """原子写会话账本。失败只降级为"下一轮新开会话"，不影响本轮产出。

    ⚠️ 显式 0600：state/ 下的 .json 受自检 [状态文件权限] 约束，默认 umask
    会建出 644 —— 第一轮 SDK 调用后自检就红（与 update_threshold 同坑）。
    tmp 名带 pid：两个进程同时写时不会互覆中间文件。"""
    def _write():
        tmp = f"{path}.{os.getpid()}.tmp"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"date": key, "session_id": sid}, f)
            os.replace(tmp, path)
        except Exception as e:
            _err(f"会话账本写入失败（下一轮将新开会话）: {e}")
            try:
                os.unlink(tmp)
            except Exception:
                pass
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    except Exception:
        pass
    _ledger_txn(path, _write)


def _dumps(obj):
    # 紧凑分隔符是硬约束，见模块 docstring 的字节子串说明。
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


async def _run(o, prompt, cli, cfg, sdk_mod):
    ClaudeAgentOptions = sdk_mod.ClaudeAgentOptions
    query = sdk_mod.query

    stderr_mode = o["output"] == "stream-json"

    def _emit(obj, content=False):
        _emitted[0] = True      # 一旦回放过，任何重试都会与新事件混流
        if content:
            # 内容级回放（assistant / stream_event）：重试会把这些正文拼进
            # 同一 stdout，上层把上一轮残文也当正文 —— 绝不能再试。
            _content_emitted[0] = True
        sys.stdout.write(_dumps(obj) + "\n")
        sys.stdout.flush()

    def _stderr_cb(line):
        # CLI 的 stderr 逐行进我们的 stderr：`[claude-code:unrecognized_model]`
        # 等标记是 analyze 归因（model-reject 分支）与自检断言的输入，不能丢。
        sys.stderr.write(line if line.endswith("\n") else line + "\n")
        sys.stderr.flush()

    # --tools ""（空串）= 禁用全部内置工具，与 CLI 语义一致；未传则不限制。
    tools = None
    if o["tools"] is not None:
        tools = ([] if o["tools"] == ""
                 else [t for t in o["tools"].split(",") if t])

    led = None
    key = None
    sid = None
    try:
        import marketlib as M
        led = _ledger_path(M, o.get("scope") or "main")
        key = _session_key()
        d = _load_ledger(led)
        if d.get("date") == key and not o["fresh"]:
            sid = d.get("session_id") or None
        elif d.get("date") == key and o["fresh"]:
            # 轮换留痕：stderr 进 watch 日志，归因「这轮为什么是新会话」
            _err("按上限开新会话（--fresh-session，上轮历史输入超阈）")
    except Exception as e:
        _err(f"会话账本不可用（按新会话继续）: {e}")

    _emitted = [False]
    _content_emitted = [False]

    async def _once(resume_id):
        opts = ClaudeAgentOptions(
            cli_path=cli,
            model=o["model"],
            effort=o["effort"],
            tools=tools,
            include_partial_messages=o["partial"],
            resume=resume_id,
            # ⚠️ None 会让 SDK 显式传 `--system-prompt ""`（0.2.165 源码），
            # 把 CLI 默认的 Claude Code 系统提示完全关掉 —— 与直连 CLI 的
            # 行为漂移。preset(不追加) 等价于不传该旗标，恢复默认提示。
            system_prompt={"type": "preset", "preset": "claude_code"},
            cwd=os.path.expanduser("~"),
            # 只覆盖 CLAUDE_CONFIG_DIR；其余环境（ANTHROPIC_*、
            # CLAUDE_CODE_AUTO_COMPACT_WINDOW 等）由 SDK 从进程环境继承。
            env={"CLAUDE_CONFIG_DIR": cfg},
            stderr=_stderr_cb,
        )
        agen = query(prompt=prompt, options=opts)
        text_parts = []
        delta_parts = []
        result = None
        try:
            async for m in agen:
                tn = type(m).__name__
                if tn == "SystemMessage":
                    data = getattr(m, "data", None) or {}
                    if stderr_mode:
                        _emit({"type": "system",
                               "subtype": getattr(m, "subtype", "") or "init",
                               "model": data.get("model") or (o["model"] or "")})
                elif tn == "StreamEvent":
                    ev = getattr(m, "event", None) or {}
                    if (ev.get("type") == "content_block_delta"
                            and isinstance(ev.get("delta"), dict)
                            and ev["delta"].get("type") == "text_delta"
                            and isinstance(ev["delta"].get("text"), str)):
                        delta_parts.append(ev["delta"]["text"])
                    if stderr_mode:
                        _emit({"type": "stream_event",
                               "session_id": getattr(m, "session_id", None),
                               "event": ev}, content=True)
                elif tn == "AssistantMessage":
                    blocks = []
                    for b in (getattr(m, "content", None) or []):
                        bn = type(b).__name__
                        if bn == "TextBlock":
                            t = getattr(b, "text", "") or ""
                            blocks.append({"type": "text", "text": t})
                            text_parts.append(t)
                        elif bn == "ThinkingBlock":
                            blocks.append({"type": "thinking",
                                           "thinking": getattr(b, "thinking", "") or ""})
                        # 其余块类型（工具块等）在 --tools "" 下不应出现；
                        # 真出现也不进正文，避免污染结构闸门。
                    if stderr_mode:
                        _emit({"type": "assistant",
                               "message": {"content": blocks},
                               "model": getattr(m, "model", "") or ""},
                              content=True)
                elif tn == "ResultMessage":
                    result = m
                    # ⚠️ result 收尾**不在这里回放**（2026-12-09 第二路评审
                    # P1）：它一旦写进 stdout 就会被当成"已回放"，而生产唯一
                    # 模式是 stream-json —— stale 会话的 is_error 回退因此
                    # 恒不触发，一次本地会话问题被误写成 10 分钟通道熔断。
                    # 收尾事件推迟到外层重试判定之后回放（见 `_run` 末尾）。
                # 其他消息类型（UserMessage 等）与正文无关，忽略。
        finally:
            try:
                await agen.aclose()
            except Exception:
                pass
        # 正文优先级与 CLI 一致：完整 assistant 块 > 流式 delta 兜底 >
        # 成功 result 的 result 字段。
        text = "".join(text_parts)
        if not text:
            text = "".join(delta_parts)
        if not text and result is not None and not getattr(result, "is_error", False):
            text = getattr(result, "result", None) or ""
        return result, text

    try:
        result, text = await _once(sid)
    except Exception as e:
        # ⚠️ 已经向 stdout 回放过事件就不能重试：重试会与新会话的事件**拼在
        # 同一个 stdout**，上层 `ai_extract_text` 把上一轮的残文也拼进正文
        # （rc=0、非错误——残缺旧文被静默推进推送）。与 CLI 单进程语义一致：
        # 中途死掉的调用就是失败，交给上层重试/模板。
        if _emitted[0]:
            _err(f"resume/流中异常（已回放过事件，不重试）: "
                 f"{type(e).__name__}: {e}")
            raise
        if not sid:
            raise
        _err(f"resume 会话失败（{type(e).__name__}: {e}），回退新会话重试一次")
        result, text = await _once(None)
        sid = None      # 回退轮已是新会话；is_error 兜底不得再触发第二次回退

    # resume 撞上"会话不存在"之类时，CLI 可能以 is_error 结果正常收尾。
    # 这类失败对本轮毫无价值 —— 换新会话再试一次（只此一次）。
    # 判定只看**内容级**标志：result 收尾推迟到本判定之后才回放，所以
    # 「只失败在收尾」的轮次 stdout 里还没有任何正文/结果，重试不会拼残文；
    # 已回放过 assistant / stream_event 的轮次不重试。
    if (sid and result is not None and getattr(result, "is_error", False)
            and not text and not _content_emitted[0]):
        _err("resume 会话返回错误且零产出，回退新会话重试一次")
        result, text = await _once(None)

    # result 收尾事件统一在重试判定之后回放：正常轮次它仍是 stdout 最后
    # 一行；被回退掉的轮次则**不会**把上一轮的 is_error 错误串留在流里
    # （上层 ai_extract_text 会把 is_error 的 result 当错误正文）。
    if stderr_mode and result is not None:
        _emit({"type": "result",
               "is_error": bool(getattr(result, "is_error", False)),
               "result": getattr(result, "result", None),
               "session_id": getattr(result, "session_id", None),
               # ⚠️ 2026-12-28：把 token 用量带出来。此前桥里**丢掉了**
               # ResultMessage.usage —— 于是日志只有「耗时 103s · 原始
               # 796018 字符」，而"原始字符"是 stream-json 事件流的长度
               # （含逐字 delta，比正文大一到两个数量级），既不能当输入
               # 规模也不能当输出规模。每轮 AI 到底吃掉多少 token、
               # 是不是 prompt 在膨胀，**没有任何数据可看**。
               "usage": getattr(result, "usage", None),
               "total_cost_usd": getattr(result, "total_cost_usd", None),
               "num_turns": getattr(result, "num_turns", None)})

    if not stderr_mode:
        sys.stdout.write(text)
        sys.stdout.flush()

    _sid_new = getattr(result, "session_id", None) if result is not None else None
    if led and key and _sid_new:
        _save_ledger(led, key, _sid_new)
    return 0


def _main_async(o, prompt, cli, cfg, sdk_mod):
    return _run(o, prompt, cli, cfg, sdk_mod)


_STAT_TAIL_MIN = 20      # tail[0]=state(第3字段) … starttime 是第 22 字段 -> 需要 20 项
_STARTTIME_IDX = 19      # 22 - 3：tail 里 starttime 的下标（取错会静默失去防 pid 复用）
_LINUX = sys.platform == "linux"
# 清理总预算。**必须显著小于** marketlib.AI_KILL_GRACE(=10s)：一旦越过，
# 看门狗会把桥 SIGKILL，本函数的 SIGKILL 补刀整段消失 = 回到留孤儿的行为。
BRIDGE_KILL_GRACE = 6.0
_SNAP_VIA = "none"       # 最近一次快照走的通路（proc/ps/ps-degraded/none），只用于留痕


def _parse_stat_line(raw):
    """/proc/<pid>/stat 的一行 -> (ppid, state, starttime) | None。

    comm 可含空格与括号，字段一律从**最后一个** ')' 之后切；用 `+1` 再
    `split()`（不是 `+2`）—— 与 ')' 后的空格个数无关：某些 /proc 垫片在
    `)` 与 state 之间不放空格时，`+2` 会把 state 整个吞掉、ppid 变成进程组号，
    进程树当场全断（且"自己在表里"这类断言仍可能通过）。
    """
    if not isinstance(raw, bytes):
        return None
    close = raw.rfind(b")")
    if close < 0:
        return None
    tail = raw[close + 1:].split()
    if len(tail) < 2:
        return None
    try:
        ppid = int(tail[1])
    except ValueError:
        return None
    state = tail[0].decode("ascii", "replace")[:1]
    start = tail[_STARTTIME_IDX].decode("ascii", "replace") \
        if len(tail) >= _STAT_TAIL_MIN else ""
    return ppid, state, start


def _proc_table(deadline=None):
    """{pid: (ppid, state, ident)} 全进程快照。ident 是防 pid 复用的身份串
    （Linux = starttime，其他通路 = ""）。

    通路按 `sys.platform` 选，不按「/proc 是否存在」：/proc 挂得上却看不见
    别人的进程（hostpid 容器、hidepid=1/2）时，返回近空表会让清理**静默**
    变成"一个都不杀"，与修复前的孤儿行为完全一致、且不留线索。所以这里
    还要求 Linux 表里看得见 pid 1（容器 PID 命名空间里必然有），达不到就
    走 `_ps_table`（带界重试的 POSIX ps 通路）。
    """
    global _SNAP_VIA
    _SNAP_VIA = "none"
    tab = {}
    if _LINUX:
        try:
            names = os.listdir("/proc")
        except Exception:
            names = []
        for name in names:
            if not name.isdigit():
                continue
            try:
                with open("/proc/" + name + "/stat", "rb") as f:
                    parsed = _parse_stat_line(f.read())
            except Exception:
                continue        # 进程恰在此刻退出 / 权限不足
            if parsed:
                ppid, state, start = parsed
                tab[int(name)] = (ppid, state, start)
        if 1 in tab or len(tab) > 8:
            _SNAP_VIA = "proc"
            return tab
    return _ps_table(deadline)


def _ps_snapshot(deadline=None):
    """跑一次全量 ps，返回 {pid: (ppid, state, ident)}；失败/超时返回 {}。"""
    _to = 3.0
    if deadline is not None:
        left = deadline - time.monotonic()
        if left <= 0.05:
            return {}
        _to = min(3.0, left)     # ps 调用也要吃预算，不能把超时压在 deadline 之后
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,state="],
                             capture_output=True, text=True, timeout=_to).stdout
    except Exception:
        return {}
    tab = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3:
            try:
                tab[int(parts[0])] = (int(parts[1]), parts[2][:1], "")
            except ValueError:
                continue
    return tab


def _ps_table(deadline=None, _sleep=time.sleep, _snap=None):
    """ps 快照 + 有界重试（2026-12-09 第二路评审 P1）。

    `bash tests/run_all.sh` 并行门禁下实测（24 路 CPU 压测可复现）：ps 偶发
    超时/失败会被旧实现的 `except: return tab` 静默吞成**空表**，而这张表
    同时喂生产 SIGTERM 清理路径 —— 空表 = 「一个后代都不杀」，孤儿当场回来
    且分发不出去。判据用「表里看得见本进程」：看得见才认可这次 ps 真的成功；
    最多 3 次（每次超时都吃 deadline），仍退化就返回见过的最大表并把通路
    留痕成 `ps-degraded`，让清理日志能区分「快照退化」与「确实没有后代」。
    """
    global _SNAP_VIA
    snap = _snap or _ps_snapshot
    best = {}
    for attempt in range(3):
        tab = snap(deadline)
        if len(tab) > len(best):
            best = tab
        if os.getpid() in tab:
            _SNAP_VIA = "ps"
            return tab
        if deadline is not None and deadline - time.monotonic() <= 0.05:
            break
        _sleep(0.05 * (attempt + 1))
    if best:
        _SNAP_VIA = "ps-degraded"
    return best


def _live_descendants(root_pid, tab):
    """root 的存活后代集合。僵尸节点本身跳过（不可杀），也不再下钻——
    真实内核在父进程 exit 的瞬间就把它的子进程 reparent 走了，僵尸名下
    不该再有活子；万一有（快照竞态），漏掉的那支由 `_kill_descendants`
    的**只增不减名单**兜住，不靠这里遍历到。
    """
    kids = {}
    for pid, entry in tab.items():
        ppid, state = entry[0], entry[1]
        if state != "Z":
            kids.setdefault(ppid, []).append(pid)
    out, stack = set(), [root_pid]
    while stack:
        for c in kids.get(stack.pop(), ()):
            if c not in out:
                out.add(c)
                stack.append(c)
    return out


def _ident_of(pid):
    if not _LINUX:
        return ""
    try:
        with open("/proc/" + str(pid) + "/stat", "rb") as f:
            parsed = _parse_stat_line(f.read())
    except Exception:
        return ""
    return parsed[2] if parsed else ""


def _read_stat(pid):
    """-> (parsed|None, gone)。parsed=None 且 gone=False 表示「读不动」——
    与「已死」必须分开：/proc 单项不可读（hidepid、EACCES、seccomp 过滤）
    时把整批后代判死，会让清理变成"一个 SIGKILL 都不发就 143 退出"。"""
    try:
        with open("/proc/" + str(pid) + "/stat", "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        return None, True
    except OSError:
        return None, False          # 读不动 ≠ 已死
    except Exception:
        return None, True
    return _parse_stat_line(raw), False


def _kill_probe(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True                 # EPERM：进程在，只是不归我们管


def _ps_is_zombie(pid, deadline=None):
    _to = 2.0
    if deadline is not None:
        left = deadline - time.monotonic()
        if left <= 0.05:
            return False            # 预算尽：别再压一次 ps 到 deadline 之后
        _to = min(2.0, left)
    try:
        st = subprocess.run(["ps", "-o", "state=", "-p", str(pid)],
                            capture_output=True, text=True,
                            timeout=_to).stdout.strip()
    except Exception:
        return False
    return st.startswith("Z")


def _zombie_states(deadline=None):
    """一次 `ps` 拿全部进程状态 -> `{pid: state}`；退化/失败返回 None。

    `[实测]` 2026-12-24 本机并行套件（load 17–20×核数）里单次 `ps` 快照要
    2.6s，而清理循环原本是**每个登记 pid 各起一次 `ps`** 问僵尸 —— 候选池
    十几个后代时，单轮就吃掉几十秒，整个 `_kill_descendants` 跑过自己的
    6s 预算，看门狗 `AI_KILL_GRACE=10s` 在清理中途把桥 SIGKILL 掉，补刀
    消失。改成一轮一次全量快照（顺带把 pid 数从 N 次降到 1 次）。
    快照不可信（空表/看不见本进程）时返回 None，调用方回退逐项问。
    """
    try:
        tab = _ps_snapshot(deadline)
    except Exception:
        return None
    if not tab or os.getpid() not in tab:
        return None
    out = {}
    for _p, _t in tab.items():
        if isinstance(_t, (tuple, list)) and len(_t) >= 2:
            out[_p] = _t[1]
    return out or None


def _pid_still_ours(pid, ident, deadline=None, states=None):
    """登记过的 pid 是否**仍是当初那个进程**（僵尸算已死：杀不动，也不该占预算）。

    `states` 是 `_zombie_states()` 一轮一次的全量状态表；给了就不再为单个
    pid 起 `ps`。表里查不到该 pid 时**保守按活着**（可能只是快照早于它死亡），
    让它进补刀名单 —— 对已死进程发 SIGKILL 是 ESRCH，无害；反过来把还活着的
    进程漏掉才是孤儿。
    """
    if _LINUX:
        parsed, gone = _read_stat(pid)
        if gone:
            return False
        if parsed is None:
            # /proc 视图受限：保守按"活着"处理，退回 kill(0) 再判一次
            return _kill_probe(pid)
        _, state, start = parsed
        if state == "Z":
            return False
        if ident and start and start != ident:
            return False            # pid 已复用成别的进程，不能误杀
        return True
    if not _kill_probe(pid):
        return False
    # 非 Linux 没有 /proc，僵尸只能问 ps：它是我们的直接子进程，没人 reap
    # 就会一直"活着"，白占整个宽限预算（补刀本身对它无意义）。
    if states is not None:
        _st = states.get(pid)
        return True if _st is None else _st != "Z"
    return not _ps_is_zombie(pid, deadline)


def _signal1(pid, sig):
    try:
        os.kill(pid, sig)
        return True
    except Exception:
        return False


def _become_subreaper():
    """Linux: 让被 reparent 的后代挂回桥自己，后续快照仍能看见它们。

    只是**第二层保险** —— 跨平台的主保险是 `_kill_descendants` 的并集名单。
    """
    if not _LINUX:
        return False
    try:
        import ctypes
        return ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) == 0   # 36=PR_SET_CHILD_SUBREAPER
    except Exception:
        return False


def _kill_descendants(grace=None, _sleep=time.sleep, _mono=time.monotonic):
    """清掉自己的全部后代，返回 (登记总数, 实际 SIGKILL 名单)。

    ⚠️ 名单**只增不减**（2026-12-09 独立评审 P1，本机复现）：中间层
    （claude CLI）被 SIGTERM 杀掉的瞬间，内核把它自己的子进程 reparent 走
    （无 subreaper 时挂到 pid 1），该孙进程当即脱离 root 的树 —— 若每轮用
    「重新算树」覆盖名单，它会从名单里消失，而**恰恰是这一类忽略 SIGTERM
    的才需要补刀**；名单被清空还会提前结束等待、一段 SIGKILL 都不发就退出。
    摘除条目的唯一条件是"确认该 pid 已死"，不是"这轮没在树里看到它"。

    收工条件（评审 F1）：某一轮**既没有新登记、`alive` 也为空**。只看
    `alive` 为空会漏掉"首轮登记的中层已死、它的孙进程随后才被拉起/才被
    reparent 进树"的情形 —— 多要求一轮"空且无新增"的确认。

    预算：`grace` 从入口起算，覆盖首扫、每轮扫描与 ps 回退的单项超时
    （`_proc_table`/`_ps_is_zombie` 都吃 deadline），默认
    `BRIDGE_KILL_GRACE=6s`，在看门狗 AI_KILL_GRACE=10s 之内。
    桥**不能**用 setpgrp/killpg 兜底：调度器按进程组杀任务超时
    （scheduler._kill_group 对 start_new_session 的 job 组发 killpg），
    桥若自立进程组，那层兜底就打不到 claude 了。"""
    root = os.getpid()
    budget = BRIDGE_KILL_GRACE if grace is None else grace
    deadline = _mono() + budget
    recorded = {}
    alive = {}
    snap_ok = False
    extra_used = False
    while True:
        if _mono() >= deadline:
            # ⚠️ 2026-12-19（压测复现）：`_proc_table` 在并行压测下会
            # 连续 3 次 ps 超时 → 返回**空表**（`_SNAP_VIA="none"`）。
            # 空表不是"确实没有后代"，而旧实现在这一轮直接 `break`
            # 收工 —— 一次清理数据都没拿到就退出，孤儿 claude 原地复活
            # （`[实测]` tests/run_all.sh 并行 + 另一路压测时
            # test_ai_sdk_bridge 的 stub 60s 不退出：孙进程 ignore
            # SIGTERM 且一直握着 stdout 管道，桥从没杀过它）。
            # 新判据：**只有拿到过可信快照**（表里看得见本进程，
            # `_ps_table` 的验收条件）且空且无新增，才算确认收工；
            # 若整个预算里一次可信快照都没拿到，给 1s 追加预算再试
            # 一次（仍在 AI_KILL_GRACE=10s 的余量内，6+1 < 10-2）。
            if not snap_ok and not recorded and not extra_used:
                extra_used = True
                deadline = _mono() + 1.0
                continue
            break
        new_seen = False
        _tab = _proc_table(deadline)
        snap_ok = bool(_tab)      # 可信快照至少含本进程
        for p in _live_descendants(root, _tab):
            if p not in recorded:
                recorded[p] = _ident_of(p)
                _signal1(p, signal.SIGTERM)
                new_seen = True
        # Linux 走 /proc（`_pid_still_ours` 不问 ps）；其余平台一轮一次
        # 全量快照，而不是每个 pid 起一次 `ps`（见 `_zombie_states` 的实测）。
        _states = None if _LINUX else _zombie_states(deadline)
        alive = {p: i for p, i in recorded.items()
                 if _pid_still_ours(p, i, deadline, states=_states)}
        if not alive:
            if not new_seen and snap_ok:
                break           # 空且无新增且**快照可信**：已确认收工
            _sleep(0.05)        # 有新登记/快照不可信：不睡长，立即再扫
            continue
        _sleep(0.2)
    hard = [p for p in alive if _signal1(p, signal.SIGKILL)]
    return len(recorded), hard


_TERM_CODES = {signal.SIGTERM: 143}
for _name, _rc in (("SIGHUP", 129), ("SIGINT", 130)):
    _sig = getattr(signal, _name, None)      # Windows 无 SIGHUP
    if _sig is not None:
        _TERM_CODES[_sig] = _rc


_SUBREAPER = False           # Linux 下 PR_SET_CHILD_SUBREAPER 是否生效（留痕用）
_SPAWNED = False             # 是否已经起了 SDK/CLI（清理日志判"该有后代却没有"）


def _cleanup_line(prefix):
    return (f"{prefix}：通路 {_SNAP_VIA}，subreaper "
            f"{'on' if _SUBREAPER else 'off'}，已起 CLI {_SPAWNED}")


def _on_term(signum, _frame, _exit=os._exit, _mono=time.monotonic,
             _sleep=time.sleep):
    # 同步清树后 _exit：不抛 SystemExit、不等事件循环 —— 正常收尾路径在信号
    # 下只到"也许能跑完"，孤儿代价是每轮一个持续烧网关额度的 claude。
    # SIGHUP/SIGINT 同挂：它们同样会绕到那条留孤儿的路径上。
    code = _TERM_CODES.get(signum, 143)
    try:
        for _s in list(_TERM_CODES):
            try:
                signal.signal(_s, signal.SIG_IGN)   # 防二次信号打断清理
            except Exception:
                pass
        _t0 = _mono()
        n, hard = _kill_descendants(_sleep=_sleep, _mono=_mono)
        _err(_cleanup_line(f"信号 {signum} 收尾") +
             f"，登记后代 {n} 个，SIGKILL {len(hard)} 个，"
             f"耗时 {_mono() - _t0:.1f}s（预算 {BRIDGE_KILL_GRACE:.0f}s）"
             + ("；⚠️ 已起 CLI 但未发现后代（快照通路受限？）"
                if _SPAWNED and n == 0 else ""))
    finally:
        _exit(code)


def _leftover_sweep():
    """非信号收尾（SDK 异常/正常完成）的后代兜底清扫（评审 F3）。

    正常完成时 SDK 自己会关 transport，这里通常登记 0 个、只花一次快照；
    但 SDK 半途崩（握手失败、transport error）时 claude 可能还活着 ——
    那是与超时同类的孤儿，只是走的不是信号路径。预算给小值：收尾清扫
    不能反过来把每轮调用拖慢。"""
    global _SPAWNED
    if not _SPAWNED:
        return
    try:
        n, hard = _kill_descendants(grace=2.0)
    except Exception:
        return
    if n:
        _err(_cleanup_line("收尾清扫") +
             f"，登记后代 {n} 个，SIGKILL {len(hard)} 个")


def main(argv):
    global _SUBREAPER, _SPAWNED
    for _s in _TERM_CODES:
        try:
            signal.signal(_s, _on_term)
        except (OSError, ValueError, RuntimeError):
            pass                # 该平台无此信号 / 不在主线程
    _SUBREAPER = _become_subreaper()
    try:
        o = _parse(argv)
    except SystemExit as e:
        _err(str(e.code) if e.code else "参数解析失败")
        return 2
    prompt = " ".join(o["prompt"]) if o["prompt"] else sys.stdin.read()
    if not prompt.strip():
        _err("prompt 为空（既无位置参数也无 stdin）")
        return 2
    if o["output"] not in ("stream-json", "text"):
        _err(f"不支持的 --output-format {o['output']}")
        return 2
    try:
        import marketlib as M
        cli = o["cli_path"] or M.claude_bin()[0]
        if not cli:
            _err("找不到 claude CLI（--cli-path 未给且探测失败）")
            return 1
        cfg = M.p_state("claude")
        os.makedirs(cfg, mode=0o700, exist_ok=True)
        try:
            os.chmod(cfg, 0o700)    # 已存在时 makedirs 不改权限
        except Exception:
            pass
    except Exception as e:
        _err(f"初始化失败: {type(e).__name__}: {e}")
        return 1
    try:
        import claude_agent_sdk as sdk_mod
    except Exception as e:
        _err(f"claude_agent_sdk 不可用（{type(e).__name__}: {e}）"
             f"—— 检查镜像是否安装了 claude-agent-sdk")
        return 1
    _SPAWNED = True         # 走到这行起，任何收尾路径都要过一遍后代清扫
    try:
        return asyncio.run(_main_async(o, prompt, cli, cfg, sdk_mod))
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 1
    except KeyboardInterrupt:
        return 130
    except Exception as e:
        _err(f"{type(e).__name__}: {e}")
        return 1
    finally:
        # 信号路径由 _on_term 直接 _exit，不会走到这里；正常/异常收尾都过一遍
        # 后代清扫 —— SDK 半途崩留下 claude 与超时孤儿同害（评审 F3）。
        _leftover_sweep()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
