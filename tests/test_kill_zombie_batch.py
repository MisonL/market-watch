"""清理循环里"问僵尸"必须**一轮一次全量快照**，不能每个 pid 起一次 `ps`。

[实测] 2026-12-24 本机并行套件（load 17–20×核数）：单次 `ps` 快照 2.6s，
而旧实现是「每个登记 pid 各起一次 `ps -o state=`」—— 候选池十几个后代时
一轮就吃掉几十秒，`_kill_descendants` 跑过自己 6s 的预算，看门狗
`AI_KILL_GRACE=10s` 在清理中途把桥 SIGKILL 掉，补刀消失、孤儿 claude 复活。
本文件钉住三件事：① 一轮只起一次 ps；② 僵尸仍判"已死"（不占预算）；
③ 全量快照退化时必须**回退逐项问**（不能因为拿不到状态就把还活着的漏掉）。
"""
import os, sys, tempfile, atexit, shutil
if "MW_DIR" not in os.environ:
    _td = tempfile.mkdtemp(prefix="mw_t_")
    os.environ["MW_DIR"] = _td
    atexit.register(shutil.rmtree, _td, ignore_errors=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
import ai_sdk_run as B

_ok = 0
def check(cond, msg):
    global _ok
    assert cond, "❌ " + msg
    _ok += 1

_ROOT = os.getpid()
_KIDS = [900001, 900002, 900003, 900004, 900005]
_TAB = {_ROOT: (1, "S", ""), 1: (0, "S", "")}
for _i, _p in enumerate(_KIDS):
    _TAB[_p] = (_ROOT, "S", "")

_原 = {k: getattr(B, k) for k in
       ("_LINUX", "_proc_table", "_ps_snapshot", "_ps_is_zombie",
        "_kill_probe", "_signal1", "_read_stat")}
try:
    # 走非 Linux 通路（生产容器是 /proc；macOS/Windows 才需要问 ps）
    B._LINUX = False
    B._proc_table = lambda deadline=None: dict(_TAB)
    _snap_calls = []
    B._ps_snapshot = lambda deadline=None: (_snap_calls.append(1), dict(_TAB))[1]
    _zprobe_calls = []
    B._ps_is_zombie = lambda pid, deadline=None: (_zprobe_calls.append(pid), False)[1]
    B._kill_probe = lambda pid: True              # 全部"没死"（模拟无视 SIGTERM）
    _sigs = []
    B._signal1 = lambda pid, sig: (_sigs.append((pid, sig)), True)[1]

    # ---- 1. 一轮一次全量快照，而不是每个 pid 一次 ----
    _t = [1000.0]
    def _mono():
        _t[0] += 0.30                       # 每次取时钟推进 0.3s
        return _t[0]
    _snap_calls.clear(); _zprobe_calls.clear(); _sigs.clear()
    n, hard = B._kill_descendants(grace=2.0, _sleep=lambda s: None, _mono=_mono)
    check(n == len(_KIDS), f"应登记全部 {len(_KIDS)} 个后代，实际 {n}")
    _rounds = max(1, len(_snap_calls))
    check(len(_zprobe_calls) == 0,
          f"接了全量快照后不该再逐项问 ps（实际问了 {len(_zprobe_calls)} 次）")
    check(len(_snap_calls) <= _rounds,
          f"每轮最多一次全量快照：快照 {len(_snap_calls)} 次")
    check(sorted(hard) == sorted(_KIDS),
          f"无视 SIGTERM 的后代应全部进 SIGKILL 名单: {hard}")

    # ---- 2. 全量快照里的僵尸 = 已死，不占预算、不进补刀名单 ----
    _z_tab = dict(_TAB)
    _z_tab[_KIDS[0]] = (_ROOT, "Z", "")
    B._ps_snapshot = lambda deadline=None: dict(_z_tab)
    B._proc_table = lambda deadline=None: dict(_z_tab)
    _t[0] = 1000.0
    n2, hard2 = B._kill_descendants(grace=2.0, _sleep=lambda s: None, _mono=_mono)
    check(_KIDS[0] not in hard2,
          f"僵尸不该进 SIGKILL 名单（杀不动，还白占预算）: {hard2}")
    check(all(p in hard2 for p in _KIDS[1:]),
          f"非僵尸后代被漏掉: {hard2}")

    # ---- 3. 快照退化时必须回退逐项问（不能把活口当成没了） ----
    B._ps_snapshot = lambda deadline=None: {}       # 拿不到状态表
    B._proc_table = lambda deadline=None: dict(_TAB)  # 树里五个都还活着
    _zprobe_calls.clear()
    B._ps_is_zombie = lambda pid, deadline=None: (_zprobe_calls.append(pid), False)[1]
    _t[0] = 1000.0
    n3, hard3 = B._kill_descendants(grace=2.0, _sleep=lambda s: None, _mono=_mono)
    check(_zprobe_calls, "快照退化时没有回退逐项问 ps —— 活口可能被静默漏掉")
    check(sorted(hard3) == sorted(_KIDS), f"回退路径补刀名单不全: {hard3}")

    # ---- 4. _zombie_states 自身的验收（看不见本进程 = 不可信） ----
    B._ps_snapshot = lambda deadline=None: dict(_TAB)
    _st = B._zombie_states()
    check(isinstance(_st, dict) and _st.get(_ROOT) == "S",
          f"正常快照应返回 {{pid: state}}: {type(_st).__name__}")
    _no_self = {p: (1, "S", "") for p in _KIDS}
    B._ps_snapshot = lambda deadline=None: _no_self
    check(B._zombie_states() is None, "快照里看不见本进程时必须判不可信（返回 None）")
    B._ps_snapshot = lambda deadline=None: {}
    check(B._zombie_states() is None, "空表必须判不可信（返回 None）")

    # ---- 5. states 表里查不到的 pid 保守按"活着"（宁可多补一刀） ----
    check(B._pid_still_ours(900999, "", states={_ROOT: "S"}) is True,
          "states 里没有该 pid 时应保守按活着（漏杀比误杀严重）")
    check(B._pid_still_ours(900999, "", states={900999: "Z"}) is False,
          "states 标明 Z 时应判已死")
    check(B._pid_still_ours(900999, "", states={900999: "S"}) is True,
          "states 标明 S 时应判活着")
finally:
    for _k, _v in _原.items():
        setattr(B, _k, _v)

print(f"ALL PASS ({_ok} 个断言)")
