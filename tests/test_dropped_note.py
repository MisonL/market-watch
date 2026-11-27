"""被合规闸门剔掉的句子，读者必须看得见（2026-11-27）。

现场：当天摘要被剔除的句子里有

    第 2 日:PCB 主力连续第 2 日为正且守 9261（+11.85%）；
    第1日:恒科未触 3367.15、收站 3395.38 上方第1日，假摔待明日确认；
    100万:已证实（公告/产业链）：剑桥科技月产能约100万支…
    6.3 万:③11/6 21:30 美国 10 月非农（预期 6.3 万、前值 2.9 万）

这些恰恰是「明天验证什么」的**触发条件**。读者拿到一份少了这些的研判，
会以为"今天本来就没有观察点"——实际是被过滤吃掉了。
日志里有记录（stderr 的 `[摘要质量-JSON]`），但**读者不看日志**。

这里锁两件事：
  ① 剔除过句子时，推送正文里必须出现一行说明（句数 + 涉及主题）
  ② 没有剔除时**一个字都不许加**（不刷噪声，否则读者会习惯性忽略它）
"""
import os, sys, ast

_MAIN = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "..", "agent", "src", "mw_agent", "__main__.py")
# ⚠️ `agent/` 是**独立仓库**，不在主仓库版本库里（见 .gitignore）。
# CI 只 checkout 主仓库，那里根本没有这个文件——直接 open() 会把整条 CI
# 打红（2026-11-24 在 test_agent_hard_cap.py 上已经踩过一次）。
# 显式跳过并说清楚：**本项在 CI 上从未真正验证过**，真正跑它的是生产机。
if not os.path.exists(_MAIN):
    print("SKIP（agent/ 不在本 checkout 里 —— 独立仓库、CI 只拿主仓库。"
          "本项在**生产机**上验证，CI 上未验证）")
    sys.exit(0)

_src = open(_MAIN, encoding="utf-8").read()

# 只摘出 _dropped_note 单独编译执行（整份 __main__ 依赖 SDK）
_tree = ast.parse(_src)
_fn = next((n for n in _tree.body
            if isinstance(n, ast.FunctionDef) and n.name == "_dropped_note"), None)
if _fn is None:
    raise SystemExit("FAIL: 源码里找不到 _dropped_note")
_ns = {}
exec(compile(ast.Module(body=[_fn], type_ignores=[]), _MAIN, "exec"), _ns)
note = _ns["_dropped_note"]

_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


def main():
    # ② 没剔除 → 空串（不许刷噪声）
    check(note([]) == "", "无剔除时必须返回空串")
    check(note(None) == "", "None 时必须返回空串")
    check(note(["", "  "]) == "", "全是空白条目时也必须返回空串")

    # ① 有剔除 → 句数与主题都要出现
    real = [
        "第 2 日:PCB 主力连续第 2 日为正且守 9261（+11.85%）；",
        "第1日:恒科未触 3367.15、收站 3395.38 上方第1日，假摔待明日确认；",
        "100万:已证实（公告/产业链）：剑桥科技月产能约100万支…",
        "6.3 万:③11/6 21:30 美国 10 月非农（预期 6.3 万、前值 2.9 万）",
    ]
    n = note(real)
    check("4 句" in n, f"必须写明剔了几句，实际：{n!r}")
    check("合规过滤" in n, f"必须让读者知道这是过滤造成的，实际：{n!r}")
    for theme in ("第 2 日", "第1日", "100万", "6.3 万"):
        check(theme in n, f"主题「{theme}」必须出现，实际：{n!r}")
    check("被剔内容不在上文" in n,
          "必须明说被剔内容不在正文里（否则读者以为只是标注）")

    # 主题去重
    dup = ["成本:甲", "成本:乙", "其他:丙"]
    n2 = note(dup)
    check(n2.count("成本") == 1, f"同一主题只该出现一次，实际：{n2!r}")
    check("3 句" in n2, f"三条剔除要写 3 句，实际：{n2!r}")

    # 主题过多时要有上限，不能把一整段日志糊到推送里
    many = [f"主题{i}:内容{i}" for i in range(10)]
    n3 = note(many)
    check("10 句" in n3, "句数要如实写")
    check("等 10 类" in n3 or "等 10" in n3,
          f"主题太多时要折叠成「等 N 类」，实际：{n3!r}")
    check(len(n3) < 200, f"注记不许过长（会占掉正文篇幅），实际 {len(n3)} 字")

    # 非字符串条目不许让它抛
    try:
        note([None, 123, "正常:内容"])
    except Exception as e:
        raise SystemExit(f"FAIL: 脏条目让 _dropped_note 抛了 {e!r}")

    # 生产接线：_prepare 必须把注记拼进正文
    check("_dropped_note(_LAST_SAFE_DROPPED)" in _src,
          "生产代码必须调用 _dropped_note(_LAST_SAFE_DROPPED)")
    # 必须连**条件**一起查：只查赋值语句的话，把 `if _note:` 改成
    # `if False:` 测试照样绿（注入验证实测过）。
    check("if _note:\n        text = text.rstrip() + _note" in _src,
          "注记必须真的拼进返回正文（`if _note:` + 赋值缺一不可；"
          "只打印到 stderr 读者看不到）")

    print(f"PASS: {_ok} checks")


if __name__ == "__main__":
    main()
