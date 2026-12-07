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
#    ⚠️ 2026-12-07（第八轮 Codex 评审 P2）：首尾空白一律拒 —— 旧实现先
#    strip 再校验、探针却用未 strip 的原值（校验与使用不一致）；此前
#    「 qyapi.weixin.qq.com」被当作合法写在这个放行清单里，属错误锚。
for _h in ("qyapi.weixin.qq.com", "weixin.qq.com", "foo.weixin.qq.com",
           "QYAPI.WEIXIN.QQ.COM", "qyapi.weixin.qq.com.", "weixin.qq.com."):
    check(SC._webhook_host_ok(_h), f"企微域名被拒：{_h!r}")
for _h in ("evilweixin.qq.com", "evilweixin.qq.com.",
           "weixin.qq.com.evil.example", "qyapi.weixin.qq.com.evil",
           "weixin.qq.com.cn", "weixin.qq.com..", "foo..weixin.qq.com",
           ".weixin.qq.com", "qyapi.weixin.qq.com\\",
           "ho\x1bst.weixin.qq.com", "qyapi.weixin.qq.com\x00",
           "-foo.weixin.qq.com", "foo-.weixin.qq.com",
           ("a" * 64) + ".weixin.qq.com", "example.com", "", None,
           " qyapi.weixin.qq.com", "qyapi.weixin.qq.com ",
           "\tqyapi.weixin.qq.com", "qyapi.weixin.qq.com\n"):
    check(not SC._webhook_host_ok(_h), f"非企微域名被放行：{_h!r}")

# 1b. 告警文本脱敏必须覆盖**转义形态**（2026-12-07 第八轮 Codex 评审 P1）：
#     urllib 的 InvalidURL 用 %r 拼 URL，key 里的换行变成 `\n` 字面转义，
#     只替换原文匹配不到 —— key 会原样落进 selfcheck.err（已实测漏）。
#     同时锚住兜底正则：URL 被截断/未知转义时 `key=` 后的值也要被掩掉。
_hk = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=SECRET\nTAIL"
for _t2 in (f"URL can't contain control characters. "
            f"'/cgi-bin/webhook/send?key=SECRET\\nTAIL' (found at least '\\n')",
            f"URL can't contain control characters. "
            f"'/cgi-bin/webhook/send?key=SECRET\\rTAIL' (found at least '\\r')",
            f"boom {_hk} boom",
            "trace: key=SECRET%0ATAIL&x=1",
            '{"errcode":93000,"errmsg":"invalid key=SECRETTAIL"}'):
    check("SECRET" not in SC._redact_hook_text(_t2, _hk),
          f"脱敏漏掉转义/截断形态里的 key：{_t2!r}")
check("SECRET" not in SC._redact_hook_text(repr(_hk), _hk),
      "脱敏漏掉 repr 形态里的 key")
check(SC._redact_hook_text("普通文本 ok", _hk) == "普通文本 ok",
      "脱敏误改无关文本")
check(SC._redact_hook_text(_hk, None) == _hk,
      "hook 为空时脱敏不应改动文本或抛异常")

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
#    等价重构误红的风险越高（2026-12-05 第七轮复评）。同理不查
#    Lambda/Comprehension 作用域内的调用，以及调用**顺序**挪动
#    （如 `_clean_stale_probe` 挪到 lexists 检查之后）—— 后者行为影响
#    可见（每轮多一条未验证 ⚠️），留档不设锚（2026-12-07 复评 P3）。
#    `_hook` 接线同理不查「先 `.get("webhook")`、再经**恒抛错的嵌套
#    分支**把 `_hook = None`」这类对抗形态（F1）：静态判据无法证明路径
#    互斥，继续加码收益递减（2026-12-07 S2 终审，留档不设锚）。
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
    """调用是否位于常量死分支或布尔短路死判里。

    2026-12-07 评审 P2 补齐两类漏网：`if not f(x) and False:`（常量在
    调用**之后**同样让 If 体恒不执行）与 `while False:`。And 出现常量假
    （或 Or 出现常量真）时，同层表达式恒假/恒真、判据不再由调用结果
    决定，一律视为死判。
    """
    for _a in _ancestors(node):
        if (isinstance(_a, (ast.If, ast.While))
                and isinstance(_a.test, ast.Constant) and not _a.test.value):
            return True
        if isinstance(_a, ast.BoolOp):
            for _cv in _a.values:
                if not isinstance(_cv, ast.Constant):
                    continue
                if ((isinstance(_a.op, ast.And) and not _cv.value)
                        or (isinstance(_a.op, ast.Or) and _cv.value)):
                    return True
    return False


def _enclosing_fn(node):
    for _a in _ancestors(node):
        if isinstance(_a, ast.FunctionDef):
            return _a.name
    return None


def _nearest_if(node):
    for _a in _ancestors(node):
        if isinstance(_a, ast.If):
            return _a
    return None


def _in_not_test(node):
    """调用是否**直接**位于最近一层 If.test 的 `not` 之后。

    ⚠️ 2026-12-07 复评 P3：旧实现用 `ast.walk(operand)` 找调用，`not not
    f(x)`（双否定 = 极性反转的等价形态）也能通过。现在要求 `not` 的
    操作数**就是**这个调用本身 —— 双否定时操作数是内层 UnaryOp，不等于
    调用，不认；夹在布尔运算里的形态同理。
    """
    _if = _nearest_if(node)
    if _if is None:
        return False
    _t = _if.test
    if not (isinstance(_t, ast.UnaryOp) and isinstance(_t.op, ast.Not)):
        return False
    return _t.operand is node


def _in_finally_block(node):
    """node 是否位于某个 Try 的 finalbody 里。"""
    for _a in _ancestors(node):
        if isinstance(_a, ast.Try):
            for _s in _a.finalbody:
                if any(_x is node for _x in ast.walk(_s)):
                    return True
    return False


_wh_calls = _calls_named(_tree, "_webhook_host_ok")
# 2026-12-07 评审 P2：只查「调用出现在某个 If 的 test 里」会被四种形态
# 骗过（极性反转、实参换成别的字段、If 体丢后果、调用搬进从不执行的
# 诱饵函数）。要求：最近一层 If 的 test 是 `not _webhook_host_ok(...)`，
# 体内有 `_shape_bad.append(...)`，且调用位于 `_main`。
_wh_ok = False
for _c in _wh_calls:
    if _in_dead_branch(_c) or _enclosing_fn(_c) != "_main":
        continue
    if not _in_not_test(_c):
        continue
    # 实参必须是被校验的 `_host2`（2026-12-07 复评 P2）：换成 `_u2.path`
    # 生产会恒红（loud），但写死常量 `"qyapi.weixin.qq.com"` 是**双层
    # 静默**（自检绿 + 坏主机永久放行）；旧的极性/后果判据对两者全绿。
    if (len(_c.args) != 1 or _c.keywords
            or not isinstance(_c.args[0], ast.Name)
            or _c.args[0].id != "_host2"):
        continue
    _if = _nearest_if(_c)
    _has_append = any(
        isinstance(_x, ast.Call) and isinstance(_x.func, ast.Attribute)
        and _x.func.attr == "append" and isinstance(_x.func.value, ast.Name)
        and _x.func.value.id == "_shape_bad"
        for _stmt in _if.body for _x in ast.walk(_stmt))
    if _has_append:
        _wh_ok = True
check(_wh_ok, "webhook 域名判据没接成 `if not _webhook_host_ok(...): "
              "_shape_bad.append(...)` 的形态（极性/后果/调用点任一失效）")

_dir_fn = [n for n in ast.walk(_tree)
           if isinstance(n, ast.FunctionDef) and n.name == "_dir_link_bad22"]
check(_dir_fn, "selfcheck 里找不到 _dir_link_bad22")
# 2026-12-07 评审 P2：极性反转（`if not _dir_link_exempt(...)`）同样能
# 通过「调用在 If.test 里」的旧判据。要求 test 是**正面**调用，体内
# `return False`（豁免 → 不算坏）—— 极性或后果任一失效即红。
_dir_ok = False
for _df in _dir_fn:
    for _if in (n for n in ast.walk(_df) if isinstance(n, ast.If)):
        _tst = _if.test
        if not (isinstance(_tst, ast.Call) and isinstance(_tst.func, ast.Name)
                and _tst.func.id == "_dir_link_exempt"
                and not _in_dead_branch(_tst)):
            continue
        _has_ret = any(
            isinstance(_x, ast.Return) and isinstance(_x.value, ast.Constant)
            and _x.value.value is False
            for _stmt in _if.body for _x in ast.walk(_stmt))
        if _has_ret:
            _dir_ok = True
check(_dir_ok, "venv 豁免判据没接成 `if _dir_link_exempt(_rel): return False`"
               "（极性反转或丢后果）")

# 2026-12-07 评审 P2：旧判据只查「调用存在」。把调用搬进从不执行的
# 诱饵函数（`_clean_stale_probe`）或塞进 `if False:`（`_unlink_probe_link`）
# 都能全绿。现在要求：前者在 `_main` 且不在死分支；后者必须位于某个
# Try 的 finally 体、实参恰为 (_ld22, DIR) —— 这才是探针回收的真实接线。
_cs_calls = _calls_named(_tree, "_clean_stale_probe")
check(any(_enclosing_fn(_c) == "_main" and not _in_dead_branch(_c)
          for _c in _cs_calls),
      "探针残骸回收没接在自检主流程里（_main 之外 = 诱饵函数，永不执行）")
_ul_ok = False
for _c in _calls_named(_tree, "_unlink_probe_link"):
    if _in_dead_branch(_c) or not _in_finally_block(_c):
        continue
    _an = [_a.id if isinstance(_a, ast.Name) else None for _a in _c.args]
    if _an == ["_ld22", "DIR"]:
        _ul_ok = True
check(_ul_ok, "软链回收没接在探针 finally 上（实参须为 (_ld22, DIR)）")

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
    # ⚠️ 实参绑定也必须钉死（2026-12-07 评审 P2）：(last, sig, today)
    # 互换后纯函数对字符串 last 永远 fail-open → 去重彻底失效，而旧
    # 守卫只查赋值形态，实参互换全绿。
    # 位置与关键字两种写法都接受（等价改写不误红，2026-12-07 优化）：
    # 钉的是**绑定后的形参** —— 按函数签名 `(last, sig, today)` 归一，
    # 每个形参必须拿到同名变量（last→_last、sig→_sig_sc、
    # today→_today_sc）；位置互换、关键字错绑、*args 展开、缺参/多参
    # 一律红。
    _dd_params = ("last", "sig", "today")
    _dd_want = {"last": "_last", "sig": "_sig_sc", "today": "_today_sc"}
    _eff = {}
    _form_bad = False
    for _i2, _a2 in enumerate(_c.args):
        if _i2 >= len(_dd_params):
            _form_bad = True
            break
        _eff[_dd_params[_i2]] = _a2
    for _kw in _c.keywords:
        if _kw.arg is None or _kw.arg not in _dd_params or _kw.arg in _eff:
            _form_bad = True
            break
        _eff[_kw.arg] = _kw.value
    if _form_bad or set(_eff) != set(_dd_params):
        continue
    if not all(isinstance(_eff[_p3], ast.Name)
               and _eff[_p3].id == _dd_want[_p3] for _p3 in _dd_params):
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
      "告警去重判据没真的接线（须 `_deduped, _days_since = "
      "_alert_dedup_verdict(_last, _sig_sc, _today_sc)`）")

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
# ⚠️ 动态写（2026-12-07 评审 P2）：`globals()["_deduped"] = True`、
# `setattr(x, "_deduped", ...)`、`globals().update({"_deduped": True})`、
# 以及全常量 f-string 键（`globals()[f"_deduped"]`）、exec/eval 里含
# 变量名的常量串，都会绕过上面的 Name-Store 扫描（实测全绿而 `_deduped`
# 恒 True = 告警永久被吞）。`_hook` 同属告警链，一并覆盖。
# 已知边界：变量名由**运行时拼接**的动态写无法静态捕获（刻意不查）。
_DYN_NAMES = ("_deduped", "_days_since", "_hook")


def _const_str(n):
    """常量字符串、或全常量 f-string 的字面值；其它形态返回 None。"""
    if isinstance(n, ast.Constant) and isinstance(n.value, str):
        return n.value
    if (isinstance(n, ast.JoinedStr) and n.values
            and all(isinstance(_v, ast.Constant)
                    and isinstance(_v.value, str) for _v in n.values)):
        return "".join(_v.value for _v in n.values)
    return None


# globals()/vars() 的**别名容器**（`_g = globals(); _g.update({...})` /
# `_g["_deduped"] = True`）同样绕过上面所有扫描 —— 先收一层别名赋值
# （Assign 与带注解的 AnnAssign 都算），再对别名上的下标写 / update
# 按同一名单判（2026-12-07 优化）。
_G_ALIASES = set()
for _n in ast.walk(_tree):
    if not (isinstance(_n, (ast.Assign, ast.AnnAssign))
            and isinstance(_n.value, ast.Call)
            and isinstance(_n.value.func, ast.Name)
            and _n.value.func.id in ("globals", "vars")):
        continue
    if (isinstance(_n, ast.Assign) and len(_n.targets) == 1
            and isinstance(_n.targets[0], ast.Name)):
        _G_ALIASES.add(_n.targets[0].id)
    elif isinstance(_n, ast.AnnAssign) and isinstance(_n.target, ast.Name):
        _G_ALIASES.add(_n.target.id)


for _n in ast.walk(_tree):
    if isinstance(_n, (ast.Assign, ast.AugAssign)):
        _tg3 = _n.targets if isinstance(_n, ast.Assign) else [_n.target]
        for _tgt2 in _tg3:
            if isinstance(_tgt2, ast.Subscript):
                _k3 = _const_str(_tgt2.slice)
                if _k3 in _DYN_NAMES:
                    _dd_bad_store.append(("subscript", _k3, _n.lineno))
                # 别名容器上的下标写：`_g = globals(); _g["_deduped"] = True`
                elif (isinstance(_tgt2.value, ast.Name)
                        and _tgt2.value.id in _G_ALIASES
                        and _k3 in _DYN_NAMES):
                    _dd_bad_store.append(("alias-subscript", _k3, _n.lineno))
            # Attribute 目标：`sys.modules[__name__]._hook = None` 这类
            # 绕过 Name/Subscript/setattr 三个扫描面的写法（2026-12-07 优化）。
            if isinstance(_tgt2, ast.Attribute) and _tgt2.attr in _DYN_NAMES:
                _dd_bad_store.append(("attribute", _tgt2.attr, _n.lineno))
    # `.update({...})` 的常量键检测对**任意接收者**生效（2026-12-07 优化，
    # S2 的 E2）：`sys.modules[__name__].__dict__.update({"_hook": None})`
    # 这类绕过 globals/vars 接收者的写法同样按名单判；源码里没有对
    # `_deduped`/`_days_since`/`_hook` 用常量键 update 的合法用例，
    # 误红面为零。
    if (isinstance(_n, ast.Call) and isinstance(_n.func, ast.Attribute)
            and _n.func.attr == "update"
            and _n.args and isinstance(_n.args[0], ast.Dict)):
        for _dk in _n.args[0].keys:
            _k3 = _const_str(_dk) if _dk is not None else None
            if _k3 in _DYN_NAMES:
                _dd_bad_store.append(("update", _k3, _n.lineno))
    if not (isinstance(_n, ast.Call) and isinstance(_n.func, ast.Name)):
        continue
    if _n.func.id == "setattr" and len(_n.args) >= 2:
        _k3 = _const_str(_n.args[1])
        if _k3 in _DYN_NAMES:
            _dd_bad_store.append(("setattr", _k3, _n.lineno))
    if _n.func.id in ("exec", "eval"):
        for _a in _n.args:
            for _s in ast.walk(_a):
                if (isinstance(_s, ast.Constant)
                        and isinstance(_s.value, str)
                        and any(_nm3 in _s.value for _nm3 in _DYN_NAMES)):
                    _dd_bad_store.append(("exec/eval", _n.lineno))
check(not _dd_bad_store, f"去重变量被覆盖写死：{_dd_bad_store}")

# ⚠️ `_hook` 的 Store 面（2026-12-07 复评 P2）：只钉「存在一次 .get(...)
# 赋值」挡不住**后置覆盖** —— 在 try/except 之后、`if _deduped:` 之前插
# 一行 `_hook = None`，`elif _hook:` 永假、唯一远程告警静默死亡，而全量
# 自检也只多一行「无 webhook」文案（与修复前 F3 同后果）。允许的 Store
# 只有两种：① try 之前唯一的初始 `_hook = None`；② 告警 try（含 except
# 处理器）子树内 —— `.get(...)` 调用，或异常兜底的 None（None 仅限
# except 处理器内，且该处理器或更外层处理器的子树里必须真有一次
# `.get("webhook")` 取用尝试；try 体里再置 None 同样是覆盖）。
_dd_try = None
for _a in _ancestors(_dd_assign):
    if isinstance(_a, ast.Try):
        _dd_try = _a
        break
check(_dd_try is not None, "找不到包住去重接线的 try 块")
_hook_stores = sorted(
    (n for n in ast.walk(_tree)
     if isinstance(n, ast.Name) and n.id == "_hook"
     and isinstance(n.ctx, ast.Store)),
    key=lambda n: n.lineno)
check(_hook_stores, "源码里没有 `_hook` 赋值（取用链消失）")


def _is_hook_get(_n_):
    """Name-Store 且值为 `<...>.get("webhook")` 的赋值。"""
    if not (isinstance(_n_, ast.Name) and _n_.id == "_hook"
            and isinstance(_n_.ctx, ast.Store)):
        return False
    _asg_ = _pm.get(id(_n_))
    _v_ = _asg_.value if isinstance(_asg_, ast.Assign) else None
    return (isinstance(_v_, ast.Call) and isinstance(_v_.func, ast.Attribute)
            and _v_.func.attr == "get" and _v_.args
            and isinstance(_v_.args[0], ast.Constant)
            and _v_.args[0].value == "webhook")


# 哪些 except 处理器真正做过 `.get("webhook")` 取用尝试：处理器内 None
# 兜底只有在**同一（或更外层）处理器的子树里真有一次取用**时才合法
# （2026-12-07 优化，S2 的 D2）—— 否则「把整段 config 兜底换成
# `_hook = None`」也能过白名单，去重文件坏 JSON + 需要告警的路径少一次
# 兜底读取。生产形态：外层 except 内嵌 try 取用、内嵌 except 兜底 None，
# None 的祖先处理器里包含外层处理器 → 放行。
_hook_get_handler_ids = set()
for _hs2 in _hook_stores:
    if not _is_hook_get(_hs2):
        continue
    for _a2 in _ancestors(_hs2):
        if isinstance(_a2, ast.ExceptHandler):
            _hook_get_handler_ids.add(id(_a2))
            break
_hook_bad = []
for _i, _hs in enumerate(_hook_stores):
    _asg = _pm.get(id(_hs))
    if any(_a is _dd_try for _a in _ancestors(_hs)):
        _val = _asg.value if isinstance(_asg, ast.Assign) else None
        _is_get = _is_hook_get(_hs)
        _is_none = isinstance(_val, ast.Constant) and _val.value is None
        # None 只允许被**比它最近处理器更外层**的记功处理器放行
        # （2026-12-07 优化，S2 的 E1b）：同一处理器里先 `.get("webhook")`
        # 后 `_hook = None` 的「先取后覆盖」不算合法 —— 运行时读到 config
        # 又被置空，告警同样丢失。生产形态：get 在外层处理器、None 在内层
        # 处理器，外层比最近处理器更外 → 放行。
        _none_ok = False
        _seen_nearest = False
        for _a in _ancestors(_hs):
            if not isinstance(_a, ast.ExceptHandler):
                continue
            if not _seen_nearest:
                _seen_nearest = True
                continue
            if id(_a) in _hook_get_handler_ids:
                _none_ok = True
                break
        if not (_is_get or (_is_none and _none_ok)):
            _hook_bad.append(("in-try", _hs.lineno))
        continue
    _is_init = (_i == 0 and isinstance(_asg, ast.Assign)
                and isinstance(_asg.value, ast.Constant)
                and _asg.value.value is None
                and _hs.lineno < _dd_try.lineno)
    if not _is_init:
        _hook_bad.append(("outside-try", _hs.lineno))
check(not _hook_bad,
      f"`_hook` 赋值面被扩大（后置覆盖/写死会让告警静默死亡）：{_hook_bad}")

# `_hook` 取用/发送链路（2026-12-07 评审 P2）：只钉 `_deduped` 的话，
# 把 `if not _deduped:` 反转或把 `_hook` 写死 None 都无声通过 —— 新缺陷
# 时不读 config、`elif _hook:` 永远假，唯一远程告警通道静默死亡。
_hook_get_ok = False
for _n in ast.walk(_tree):
    if not (isinstance(_n, ast.Assign) and any(
            isinstance(_t, ast.Name) and _t.id == "_hook"
            for _t in _n.targets)):
        continue
    if not (isinstance(_n.value, ast.Call)
            and isinstance(_n.value.func, ast.Attribute)
            and _n.value.func.attr == "get"):
        continue
    for _a in _ancestors(_n):
        if isinstance(_a, ast.If):
            _tst = _a.test
            if (isinstance(_tst, ast.UnaryOp) and isinstance(_tst.op, ast.Not)
                    and isinstance(_tst.operand, ast.Name)
                    and _tst.operand.id == "_deduped"
                    and not _in_dead_branch(_n)):
                _hook_get_ok = True
            break
check(_hook_get_ok,
      "webhook 取用没接在 `if not _deduped:` 分支里（去重日不得读 "
      "config，非去重日必须读）")

_hook_send_ok = False
for _if in (n for n in ast.walk(_tree) if isinstance(n, ast.If)):
    _tst = _if.test
    if not (isinstance(_tst, ast.Name) and _tst.id == "_hook"):
        continue
    if any(isinstance(_x, ast.Call) and isinstance(_x.func, ast.Attribute)
           and _x.func.attr == "urlopen" and not _in_dead_branch(_x)
           for _stmt in _if.body for _x in ast.walk(_stmt)):
        _hook_send_ok = True
check(_hook_send_ok,
      "发送分支没接在 `elif _hook:` 上（webhook 取用与发送链路断开）")

# 6. 自定义 LAUNCHD_PREFIX 的推送守卫（2026-12-07 复评 P3）：`_push_context`
#    改成按生效前缀匹配后，[推送守卫] 的 8 条行为锚仍只喂默认 label ——
#    把逻辑改回硬编码默认值，测试依旧全绿（S3 靠手工矩阵才验证到）。
#    这里 patch paths.LAUNCHD_PREFIX 加永久锚：自定义前缀的 selfcheck label
#    接受、同前缀的其它 job 拒绝；默认 label 向后兼容仍接受。
#    `_push_context` 里是调用时 `from paths import LAUNCHD_PREFIX`（每次
#    调用重新取模块属性），patch 模块属性即可生效，不用碰环境变量。
import paths as _paths_g  # noqa: E402

_old_pfx = _paths_g.LAUNCHD_PREFIX
try:
    _paths_g.LAUNCHD_PREFIX = "com.example.market"
    check(SC._push_context(
        {"XPC_SERVICE_NAME": "com.example.marketselfcheck"})[0] is True,
        "自定义 LAUNCHD_PREFIX 的 selfcheck label 被拒（前缀匹配失效）")
    check(SC._push_context(
        {"XPC_SERVICE_NAME": "com.example.marketwatch"})[0] is False,
        "自定义前缀下其它 job 的 label 被放行")
    check(SC._push_context(
        {"XPC_SERVICE_NAME": "com.mison.marketselfcheck"})[0] is True,
        "默认 label 在自定义前缀部署下不再向后兼容")
finally:
    _paths_g.LAUNCHD_PREFIX = _old_pfx

# 清理本用例的临时目录（多数用例不清理、留给 /tmp 系统清理；
# 本文件顺手做掉，减少残留）。
for _cleanup in (_SANDBOX, _t, _tl):
    shutil.rmtree(_cleanup, ignore_errors=True)

print(f"ALL PASS ({_ok} 断言)")
