"""[状态文件权限] 的豁免只能是「检出工件」那一条，不能扩到通配。

`[实测]` 2026-12-22 在 Mac 冷备上跑自检，`[状态文件权限]` 唯一的 ❌ 是
`agent/uv.lock 0o644` —— 而 git 索引只保存可执行位，group/other 位不落库
（100644 检出必是 644），`uv lock` 重写也按 umask 落盘。要求它 600 等于
**每次 checkout / 全新 clone 后都重新变红**，把一条守 umask 缺陷的判据
变成噪音源。

契约：
  ① `agent/uv.lock` 豁免；
  ② 我们自己的运行时锁**必须照旧敏感**（用通配 `*.lock` 就是把这些一起放过）；
  ③ 豁免按**相对路径精确匹配**，子目录同名文件不误伤；
  ④ 判据确实调用了这个纯函数（接线断言，防止只加函数不接线）。
"""
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "src"))
import selfcheck as SC  # noqa: E402

bad = 0


def check(cond, msg):
    global bad
    if not cond:
        bad += 1
        print(f"  ❌ {msg}")


# ① 检出工件豁免
check(SC._perm_exempt("agent/uv.lock") is True, "agent/uv.lock 没被豁免（每次 checkout 都会红）")
check(SC._perm_exempt("agent/uv.lock".replace("/", os.sep)) is True,
      "os.sep 形态的路径没被豁免（Windows/拼接差异会漏）")

# ② 运行时锁必须照旧敏感
for _p in ("state/pending.json.lock", "state/cache/mutation.lock",
           "state/history/pushes.json.lock", "state/run_all.lock",
           "agent-state/uv.lock"):
    check(SC._perm_exempt(_p) is False, f"运行时锁被误豁免：{_p}")

# ③ 精确匹配，不做前缀/子串通配
check(SC._perm_exempt("agent/uv.lock.bak") is False, "前缀匹配把别的文件也放过了")
check(SC._perm_exempt("src/agent/uv.lock") is False, "子目录同名文件被误豁免")
check(SC._perm_exempt("") is False, "空路径不该豁免")

# ④ 接线：判据里必须真的调用它（只定义不接线 = 等于没改）
_src = open(os.path.join(_HERE, "..", "src", "selfcheck.py"), encoding="utf-8").read()
_i = _src.index("def _sens22(")
_body = _src[_i:_i + 2600]
check("_perm_exempt(" in _body,
      "_sens22 里没调用 _perm_exempt（豁免函数成了死代码）")
check("if False:" not in _body, "_sens22 里出现 `if False:`（变异体残骸？）")

# ⑤ 豁免集必须是显式白名单，不能是 glob
check(isinstance(SC._CHECKOUT_ARTIFACTS, (set, frozenset)),
      "豁免集不是集合（改成 pattern 就会误放运行时锁）")
check(not any(("*" in x or "?" in x) for x in SC._CHECKOUT_ARTIFACTS),
      f"豁免集里出现通配符：{SC._CHECKOUT_ARTIFACTS}")

assert bad == 0, f"{bad} 处不符合预期"
print("ALL PASS (检出工件豁免；运行时锁照旧敏感；精确匹配；已接线；无通配)")
