"""自检纯判据的已知答案锚：webhook 域名边界、venv 软链豁免、探针残骸回收、
告警去重窗口。

## 为什么单列（2026-12-05 第六轮复评 P3）

三处都在本轮修过，且都是「判据过宽/过窄时不会有声音」的类型：

· `[推送通道]` 的主机判据原用裸后缀，`evilweixin.qq.com` 会被放行 ——
  该 URL 的推送全失败而自检全绿（同「目标可达 ≠ 目标是对的」）；
· `[状态文件权限]` 的 venv 豁免原用子串 `/.venv/`，匹配不到 DIR 顶层的
  `.venv`（没有前导斜杠），Linux 上 `lib64 -> lib` 会误报成泄漏入口；
· 真实目录探针被 SIGKILL 会在 DIR 留下安静的空目录残骸（软链残骸
  反而会被权限扫描当软链报红，是可见绊线），现在开跑前按名字回收。

判据已抽成模块级纯函数（selfcheck._webhook_host_ok / _dir_link_exempt /
_clean_stale_probe），这里直接构造输入锚住每条分支，并用 **AST 接线守卫**
确认调用点确实接上了 —— 纯函数测试抓不到「没接线」，而源码子串守卫
太脆（改成关键字调用、换行等价的写法就会误红，2026-12-05 Codex 复核）。
"""
import ast
import os
import shutil
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANDBOX = tempfile.mkdtemp(prefix="mw_sc_guards_")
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


import selfcheck as SC  # noqa: E402

# 1. webhook 主机判据：企微域名与其子域放行，拼接/后缀伪装一律拒；
#    绝对 FQDN 的单个尾点是合法写法（形状检查不该误红有效配置）；
#    空标签/控制字符/反斜杠等畸形主机一律拒（第七轮审查 P2）。
for _h in ("qyapi.weixin.qq.com", "weixin.qq.com", "foo.weixin.qq.com",
           "QYAPI.WEIXIN.QQ.COM", "qyapi.weixin.qq.com.", "weixin.qq.com.",
           " qyapi.weixin.qq.com"):
    check(SC._webhook_host_ok(_h), f"企微域名被拒：{_h!r}")
for _h in ("evilweixin.qq.com", "evilweixin.qq.com.",
           "weixin.qq.com.evil.example", "qyapi.weixin.qq.com.evil",
           "weixin.qq.com.cn", "weixin.qq.com..", "foo..weixin.qq.com",
           ".weixin.qq.com", "qyapi.weixin.qq.com\\",
           "ho\x1bst.weixin.qq.com", "qyapi.weixin.qq.com\x00",
           "-foo.weixin.qq.com", "foo-.weixin.qq.com",
           ("a" * 64) + ".weixin.qq.com", "example.com", "", None):
    check(not SC._webhook_host_ok(_h), f"非企微域名被放行：{_h!r}")

# 2. venv 目录软链豁免：只看路径分量；`.venv` 自身是软链仍必须报红
for _r in ("agent/.venv/lib64", ".venv/lib64", "a/.venv/b/lib64",
           "x/site-packages/y", "site-packages/y"):
    check(SC._dir_link_exempt(_r), f"venv 内部布局被误报：{_r}")
for _r in (".venv", "agent/.venv", "site-packages", "conf/data",
           ".venvx/lib64", "agent/.venv-backup/x", "a/../.venv/x"):
    check(not SC._dir_link_exempt(_r), f"豁免过宽，正常目录被跳过：{_r}")

# 3. 探针残骸回收：只 rmdir 空目录（绝不 unlink）；软链/普通文件/非空
#    目录/非 _sc_ 路径一律不动 —— rmdir 从根上删不了文件，不存在
#    unlink 类 TOCTOU（第八轮复评 P2）。
_t = tempfile.mkdtemp(prefix="mw_sc_guards_t_")
_p = os.path.join(_t, "_sc_realdir_probe")
os.makedirs(_p)
SC._clean_stale_probe(_p)
check(not os.path.lexists(_p), "空目录残骸没被回收")
_l = os.path.join(_t, "_sc_link_probe")
os.symlink(_t, _l)
SC._clean_stale_probe(_l)
check(os.path.lexists(_l),
      "软链残骸被 clean_stale 处理了（应留给探针自身 finally）")
os.unlink(_l)
_p2 = os.path.join(_t, "_sc_realdir_probe")
os.makedirs(_p2)
with open(os.path.join(_p2, "keep.txt"), "w", encoding="utf-8") as _fh:
    _fh.write("x")
SC._clean_stale_probe(_p2)
check(os.path.isdir(_p2), "非空目录被误删")
_f = os.path.join(_t, "_sc_file_probe")
with open(_f, "w", encoding="utf-8") as _fh:
    _fh.write("x")
SC._clean_stale_probe(_f)
check(os.path.isfile(_f), "普通文件被误删")
# 悬空软链与指向文件的软链：clean_stale 一律不碰（unlink 面为零）
_dl = os.path.join(_t, "_sc_dangling_probe")
os.symlink(os.path.join(_t, "no-such-target"), _dl)
SC._clean_stale_probe(_dl)
check(os.path.lexists(_dl), "悬空软链被 clean_stale 处理了")
os.unlink(_dl)
_target = os.path.join(_t, "target.txt")
with open(_target, "w", encoding="utf-8") as _fh:
    _fh.write("x")
_lf = os.path.join(_t, "_sc_filelink_probe")
os.symlink(_target, _lf)
SC._clean_stale_probe(_lf)
check(os.path.lexists(_lf) and os.path.isfile(_target),
      "文件软链/链接目标被 clean_stale 动了")
os.unlink(_lf)
# 非 `_sc_` 保留名的空目录一律不动（第七轮复评 P2：收敛删除面）
_other = os.path.join(_t, "userdir")
os.makedirs(_other)
SC._clean_stale_probe(_other)
check(os.path.isdir(_other), "非 _sc_ 保留名的空目录被误删")
SC._clean_stale_probe(os.path.join(_t, "missing"))
check(True, "缺失路径不应抛异常")

# 3b. 软链归属标记：只回收指向 DIR 的探针形态，预存其它软链一律不动
_tl = tempfile.mkdtemp(prefix="mw_sc_guards_l_")
_okp = os.path.join(_tl, "_sc_link_probe")
os.symlink(SC.DIR, _okp)
SC._unlink_probe_link(_okp, SC.DIR)
check(not os.path.lexists(_okp), "指向 DIR 的探针软链没被回收")
_out = os.path.join(_tl, "_sc_link_probe")
os.symlink(_tl, _out)
SC._unlink_probe_link(_out, SC.DIR)
check(os.path.lexists(_out), "指向别处的预存软链被误删")
os.unlink(_out)
_dng = os.path.join(_tl, "_sc_link_probe")
os.symlink(os.path.join(_tl, "gone"), _dng)
SC._unlink_probe_link(_dng, SC.DIR)
check(os.path.lexists(_dng), "悬空预存软链被误删")
os.unlink(_dng)
_reg = os.path.join(_tl, "_sc_link_probe")
with open(_reg, "w", encoding="utf-8") as _fh:
    _fh.write("x")
SC._unlink_probe_link(_reg, SC.DIR)
check(os.path.isfile(_reg), "普通文件被 _unlink_probe_link 误删")
SC._unlink_probe_link(os.path.join(_tl, "missing"), SC.DIR)
check(True, "缺失路径不应抛异常（软链回收）")

# 4. AST 接线守卫：判据接在真实调用点上；代理脱敏复用 marketlib。
#    按语法树判调用，不按源码子串 —— `f(x)` 与 `f(arg=x)` 等价改写
#    不应误红（2026-12-05 Codex 复核 P3）。
#    ⚠️ 只查「函数在源码某处被调用」不够（2026-12-05 第七轮审查 P1）：
#    调用挪进 `if False:` 死分支、或结果被丢弃，守卫照样全绿。加三条
#    约束：webhook/venv 判据必须出现在某个 If 的 test 里；回收调用不得
#    位于常量死分支或布尔短路死判（`if False and f(x):`）；每一处
#    `_Mfb.PROXY` 读取要么是真值判断、要么作为 mask_proxy_url 的实参，
#    且脱敏调用必须真的读到 PROXY（≥2 处，防止把读取删空后守卫空转）。
#    已知边界（刻意不查，现实回归不会长这样）：别名中转
#    （`_x = _ld22; _probe22.append(_x)`）不在判据内 —— AST 绑定越深，
#    等价重构误红的风险越高（2026-12-05 第七轮复评）。
with open(os.path.join(_ROOT, "src", "selfcheck.py"),
          encoding="utf-8") as _fh:
    _src = _fh.read()
_tree = ast.parse(_src)
_pm = {}
for _node in ast.walk(_tree):
    for _ch in ast.iter_child_nodes(_node):
        _pm[id(_ch)] = _node


def _ancestors(node):
    _cur = _pm.get(id(node))
    while _cur is not None:
        yield _cur
        _cur = _pm.get(id(_cur))


def _calls_named(tree, name):
    return [n for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name) and n.func.id == name]


def _in_dead_branch(node):
    """调用是否位于常量死分支或布尔短路死判里。"""
    for _a in _ancestors(node):
        if (isinstance(_a, ast.If) and isinstance(_a.test, ast.Constant)
                and not _a.test.value):
            return True
        if isinstance(_a, ast.BoolOp):
            _vals = _a.values
            for _i, _v in enumerate(_vals):
                if any(_t is node for _t in ast.walk(_v)):
                    for _pre in _vals[:_i]:
                        if not isinstance(_pre, ast.Constant):
                            continue
                        if ((isinstance(_a.op, ast.And) and not _pre.value)
                                or (isinstance(_a.op, ast.Or)
                                    and _pre.value)):
                            return True
                    break
    return False


def _in_if_test(node):
    """调用是否作为最近一层 If 的 test（含 not/and 子树）出现。"""
    for _a in _ancestors(node):
        if isinstance(_a, ast.If):
            return any(_t is node for _t in ast.walk(_a.test))
    return False


_wh_calls = _calls_named(_tree, "_webhook_host_ok")
check(any(_in_if_test(_c) and not _in_dead_branch(_c)
          for _c in _wh_calls),
      "webhook 域名判据没接在 [推送通道] 的条件上")

_dir_fn = [n for n in ast.walk(_tree)
           if isinstance(n, ast.FunctionDef) and n.name == "_dir_link_bad22"]
check(_dir_fn, "selfcheck 里找不到 _dir_link_bad22")
_dir_ok = False
for _df in _dir_fn:
    for _if in (n for n in ast.walk(_df) if isinstance(n, ast.If)):
        for _c in ast.walk(_if.test):
            if (isinstance(_c, ast.Call)
                    and isinstance(_c.func, ast.Name)
                    and _c.func.id == "_dir_link_exempt"
                    and not _in_dead_branch(_c)):
                _dir_ok = True
check(_dir_ok, "venv 豁免判据没接在 _dir_link_bad22 的条件上")

_cs_calls = _calls_named(_tree, "_clean_stale_probe")
check(len(_cs_calls) >= 1
      and not any(_in_dead_branch(_c) for _c in _cs_calls),
      "探针残骸回收没接在真实目录探针上（或位于死分支）")
check(_calls_named(_tree, "_unlink_probe_link"),
      "软链回收没接在探针 finally 上")

# 两个探针路径不得再交给 `_probe22` 的无条件 os.remove 清理（否则
# 同名普通文件会被静默删除，2026-12-05 第七轮审查 P2）。
_bad_appends = []
for _n in ast.walk(_tree):
    if (isinstance(_n, ast.Call) and isinstance(_n.func, ast.Attribute)
            and _n.func.attr == "append"
            and isinstance(_n.func.value, ast.Name)
            and _n.func.value.id == "_probe22"):
        _bad_appends += [_a.id for _a in _n.args
                         if isinstance(_a, ast.Name)
                         and _a.id in ("_ld22", "_rld22")]
    if (isinstance(_n, ast.AugAssign)
            and isinstance(_n.target, ast.Name)
            and _n.target.id == "_probe22"):
        _bad_appends.append("AugAssign")
check(not _bad_appends,
      f"探针路径又被交给 _probe22 清理：{_bad_appends}")

_mask_calls = [n for n in ast.walk(_tree)
               if isinstance(n, ast.Call)
               and isinstance(n.func, ast.Attribute)
               and n.func.attr == "mask_proxy_url"]
check(len(_mask_calls) >= 2,
      "自检代理脱敏没复用 marketlib.mask_proxy_url")

_bad_reads = []
_masked_reads = 0
for _n in ast.walk(_tree):
    if not (isinstance(_n, ast.Attribute) and _n.attr == "PROXY"
            and isinstance(_n.value, ast.Name) and _n.value.id == "_Mfb"):
        continue
    _par = _pm.get(id(_n))
    if isinstance(_par, ast.If) and any(t is _n for t in ast.walk(_par.test)):
        continue
    _masked = False
    for _a in _ancestors(_n):
        if (isinstance(_a, ast.Call) and isinstance(_a.func, ast.Attribute)
                and _a.func.attr == "mask_proxy_url"):
            _args = list(_a.args) + [_k.value for _k in _a.keywords]
            _masked = any(_t is _n for _arg in _args
                          for _t in ast.walk(_arg))
            break
    if _masked:
        _masked_reads += 1
    else:
        _bad_reads.append(_n.lineno)
check(not _bad_reads, f"存在未脱敏的 _Mfb.PROXY 读取（行 {_bad_reads}）")
check(_masked_reads >= 2,
      "脱敏回显没有真的读取 PROXY（读取被删空后守卫会空转）")

check(not any(isinstance(n, ast.FunctionDef) and n.name == "_mask_proxy_px"
              for n in ast.walk(_tree)),
      "自检又出现了本地版 _mask_proxy_px（应与 marketlib 统一）")

# 5. 告警去重窗口：同指纹 3 天内跳过、换指纹立即提醒、超窗重新提醒；
#    日期缺失/解析失败/未来日期（时钟回拨）fail-open 照推 —— 宁可多推
#    一条，不能把告警吞掉（2026-12-06 用户反馈连续两天同一条播报）。
check(SC.ALERT_REALERT_DAYS == 3, "重新提醒窗口被改动（应保持 3 天）")
_v = SC._alert_dedup_verdict
check(_v({"date": "2026-12-06", "sig": "1:x"}, "1:x", "2026-12-06")
      == (True, 0), "同日同指纹没被去重")
check(_v({"date": "2026-12-05", "sig": "1:x"}, "1:x", "2026-12-06")
      == (True, 1), "1 天前同指纹应跳过")
check(_v({"date": "2026-12-03", "sig": "1:x"}, "1:x", "2026-12-06")
      == (False, 3), "满 3 天应重新提醒")
check(_v({"date": "2026-12-02", "sig": "1:x"}, "1:x", "2026-12-06")
      == (False, 4), "超窗应重新提醒")
check(_v({"date": "2026-12-06", "sig": "1:x"}, "1:y", "2026-12-06")
      == (False, None), "换了指纹（新缺陷）应立即提醒")
check(_v({"date": "2026-12-06", "sig": ""}, "1:x", "2026-12-06")
      == (False, None), "上次指纹为空应照推")
check(_v({}, "1:x", "2026-12-06") == (False, None), "空去重文件应照推")
check(_v(None, "1:x", "2026-12-06") == (False, None),
      "去重文件不是字典应照推")
check(_v({"date": "2026-13-40", "sig": "1:x"}, "1:x", "2026-12-06")
      == (False, None), "坏日期应 fail-open 照推")
check(_v({"date": "", "sig": "1:x"}, "1:x", "2026-12-06")
      == (False, None), "缺日期应 fail-open 照推")
_fv = _v({"date": "2026-12-08", "sig": "1:x"}, "1:x", "2026-12-06")
check(_fv[0] is False and _fv[1] is not None and _fv[1] < 0,
      "未来日期（时钟回拨）应 fail-open 照推")
# 「today 缺省」只能取真实时钟：构造 last 与函数内取当天之间跨午夜时
# 会得到 (True, 1)，两种都合法（与 ④b/④c 的夹逼同理）。
_dv = _v({"date": time.strftime("%Y-%m-%d"), "sig": "1:x"}, "1:x")
check(_dv in ((True, 0), (True, 1)),
      f"today 缺省应取当天（同日同指纹仍去重），实得 {_dv!r}")

# 去重判据必须真的接线（2026-12-06 两轮复评 P3）：只查「函数被调用」能被
# 「调用在、返回值丢弃、`_deduped` 写死」骗过（告警被永久吞掉或去重空转）；
# 只查「某个 If 读了 _deduped」也挡不住把跳过条件反转成 `if not _deduped:`
# （首次播报全被吞）或赋值后再 `_deduped = True` 覆盖。要求四件事：
#   ① 调用是赋值右值，元组目标同时绑定 `_deduped`+`_days_since`；
#   ② 「跳过重复告警」日志所在 If 的 test 必须**正面**读 `_deduped`；
#   ③ `_deduped` 的 Store 只有两处：初始 `= False` 与①的赋值；
#   ④ `_days_since` 的 Store 只有①这一处。
# 已知边界（刻意不查，静态判据的极限）：别名中转、表达式级数据流改写、
# 分支体整体互换（body/orelse 对调，结构级改动），以及刻意构造的更深层
# 诱饵 print（极性判据 last-match-wins）。
_dd_assign = None
for _c in _calls_named(_tree, "_alert_dedup_verdict"):
    if _in_dead_branch(_c):
        continue
    _par = _pm.get(id(_c))
    if not (isinstance(_par, ast.Assign) and _par.value is _c):
        continue
    _tgts = []
    for _tg in _par.targets:
        _tgts += list(_tg.elts) if isinstance(_tg, ast.Tuple) else [_tg]
    _bound = {_e.id for _e in _tgts if isinstance(_e, ast.Name)}
    if {"_deduped", "_days_since"} <= _bound:
        _dd_assign = _par
        break
check(_dd_assign is not None,
      "告警去重判据没真的接线（须赋值给 _deduped/_days_since）")

_dd_polarity_ok = False
for _n in ast.walk(_tree):
    if not (isinstance(_n, ast.Call) and isinstance(_n.func, ast.Name)
            and _n.func.id == "print"):
        continue
    if not any(isinstance(_s, ast.Constant) and isinstance(_s.value, str)
               and "跳过重复告警" in _s.value
               for _a in _n.args for _s in ast.walk(_a)):
        continue
    for _a in _ancestors(_n):
        if isinstance(_a, ast.If):
            _dd_polarity_ok = (isinstance(_a.test, ast.Name)
                               and _a.test.id == "_deduped")
            break
check(_dd_polarity_ok,
      "跳过告警日志所在的 If 没有正面判断 _deduped"
      "（反转条件会把首次播报吞掉）")

_dd_bad_store = []
for _n in ast.walk(_tree):
    if not (isinstance(_n, ast.Name) and isinstance(_n.ctx, ast.Store)
            and _n.id in ("_deduped", "_days_since")):
        continue
    _p1 = _pm.get(id(_n))
    _p2 = _pm.get(id(_p1)) if isinstance(_p1, ast.Tuple) else _p1
    if _p2 is _dd_assign:
        continue
    if (_n.id == "_deduped" and isinstance(_p2, ast.Assign)
            and isinstance(_p2.value, ast.Constant)
            and _p2.value.value is False):
        continue
    _dd_bad_store.append((_n.id, _n.lineno))
check(not _dd_bad_store, f"去重变量被覆盖写死：{_dd_bad_store}")

# 清理本用例的临时目录（多数用例不清理、留给 /tmp 系统清理；
# 本文件顺手做掉，减少残留）。
for _cleanup in (_SANDBOX, _t, _tl):
    shutil.rmtree(_cleanup, ignore_errors=True)

print(f"ALL PASS ({_ok} 断言)")
