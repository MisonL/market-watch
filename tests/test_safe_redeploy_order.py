"""生产部署脚本的三条顺序契约（都是实际踩过的坑，不是风格检查）。

`tools/safe_redeploy.sh` 是现在唯一的上线通道，12-22/12-23 三天里在它身上
抓到三个缺陷，全都属于"代码写在错误的顺序上"而不是"缺某个判断"：

  ① `--dry-run` 排在睡到 `NOT_BEFORE` 的循环**之后** —— dry-run 睡了两小时，
     ssh 断了远端进程还活着（11:06 实测），完全违背"只看不做、立刻回话"；
  ② RESULT 新鲜度只比日期 —— 傍晚读到大午间的旧 RESULT 就报 OK（15:11 那条
     在 18:25 被判成"部署后新自检"），会掩盖启动自检真失败；
  ③ 窗口保护用"现在"判定 —— 17:24 想挂**夜里**的上线被自己拦住，
     等于把"稍后动手"当成"此刻动手"。

所以这三条按**先后位置**断言，改坏顺序就会红。
"""
import os
import re

_HERE = os.path.dirname(os.path.abspath(__file__))
_P = os.path.join(_HERE, "..", "tools", "safe_redeploy.sh")
bad = 0


def check(cond, msg):
    global bad
    if not cond:
        bad += 1
        print(f"  ❌ {msg}")


s = open(_P, encoding="utf-8").read()


def pos(pat, desc):
    m = re.search(pat, s, re.M)
    check(m is not None, f"脚本里找不到{desc}（模式 {pat!r}）")
    return m.start() if m else -1


# ① dry-run 的 exit 必须早于睡到 NOT_BEFORE 的循环
_p_dry = pos(r'if \[ "\$DRY" = "1" \]; then', "dry-run 分支")
_p_wait = pos(r'while \[ "\$\(date \+%H%M\)" -lt "\$NOT_BEFORE" \]', "睡到 NOT_BEFORE 的等待循环")
if _p_dry >= 0 and _p_wait >= 0:
    check(_p_dry < _p_wait,
          "dry-run 分支写在等待循环**之后**：--dry-run 会先睡进 NOT_BEFORE")

# ② RESULT 新鲜度要比到"分钟"，且比的是重启那一刻
_p_t0 = pos(r'_t0=\$\(date \'\+%Y-%m-%d %H:%M\'\)', "重启时刻 _t0 的取值")
check("_rt" in s and "_t0d" in s, "RESULT 新鲜度判定变量不见了")
check(re.search(r'\[\[ "\$_rt" > "\$_t0d" \|\| "\$_rt" == "\$_t0d" \]\]', s) is not None,
      "RESULT 新鲜度没按『晚于或等于重启分钟』比较（只比日期会把旧结果当新）")

# ③ 窗口判定：NOT_BEFORE 自身落窗口要当场拒绝；睡完再查一次
check(re.search(r'_num_in_window "\$NOT_BEFORE"', s) is not None,
      "没校验 NOT_BEFORE 自身是否落在代理窗口")
_p_after = s.find("不动手", _p_wait if _p_wait > 0 else 0)
check(_p_after > _p_wait and _p_wait > 0,
      "睡完之后没有再查一次窗口（等于把保护睡过去了）")

# ④ 失败路径必须还原 compose 并回滚镜像
check(s.count('cp -a "$BK" "$OVERRIDE"') >= 2, "compose 校验失败/改行失败没有还原备份")
check("回滚" in s and "--force-recreate" in s, "healthy 失败后没有回滚分支")

assert bad == 0, f"{bad} 处不符合预期"
print("ALL PASS (部署脚本三条顺序契约：dry-run 先退、RESULT 比到分钟、睡完再查窗口)")
