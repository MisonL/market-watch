"""面板文案里不许残留 Markdown 标记（2026-11-28 真机发现）。

现场：数据源完整度的告警块，文案写的是

    这时说「无异动」，只代表**已取到的那部分里**没有异动…

面板是**字符串拼出来的 HTML 模板**，Markdown 的 `**粗体**` 不会被渲染，
浏览器会把这四个星号**原样显示**给读者。

为什么之前的测试都没抓到：
  · 纯文本断言（`innerText.includes("已取到的那部分里")`）照样通过 ——
    星号在文本里，子串仍是它；
  · 只有**真实浏览器里看一眼**才暴露。

所以这里换一种判据：**扫描模板里落在字符串字面量内部的 `**`**。
注释里的 `**` 是正常的（本仓库注释大量用它强调），必须排除 ——
否则这条守卫会因为注释而永远为红、然后被关掉。

同时锁住它的修法：要加粗必须写 `<b>`。
"""
import os, re, io

_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                    "..", "src", "webui.py")
_ok = 0


def check(cond, msg):
    global _ok
    if not cond:
        raise SystemExit("FAIL: " + msg)
    _ok += 1


def _page_template(src: str) -> str:
    """取出内嵌页面模板（PAGE = r\"\"\"…\"\"\"）。"""
    i = src.index('PAGE = r"""')
    j = src.index('"""', i + len('PAGE = r"""'))
    return src[i + len('PAGE = r"""'):j]


def _render_strings(page: str):
    """抽出模板里**会被渲染进 HTML 的字符串片段**。

    做法：逐行找双引号/反引号包裹的片段，跳过注释行与 CSS/HTML 属性值
    （属性里出现 `**` 极少见，且真出现也是缺陷）。返回 (行号, 片段)。
    """
    out = []
    for ln, line in enumerate(page.split("\n"), 1):
        st = line.strip()
        if st.startswith("//") or st.startswith("*") or st.startswith("/*"):
            continue
        for m in re.finditer(r'(?<![\w\\])"([^"\\]*(?:\\.[^"\\]*)*)"', line):
            out.append((ln, m.group(1)))
        for m in re.finditer(r"`([^`]*)`", line):
            out.append((ln, m.group(1)))
    return out


def main():
    src = io.open(_SRC, encoding="utf-8").read()
    page = _page_template(src)
    check(len(page) > 5000, f"页面模板应被取到（实际 {len(page)} 字符）")

    # 1) 渲染字符串里不许有 Markdown 粗体
    leaked = []
    for ln, seg in _render_strings(page):
        if re.search(r"\*\*[^*\n]+\*\*", seg):
            leaked.append((ln, seg.strip()[:100]))
    check(not leaked,
          "面板渲染文案里出现 Markdown 加粗（浏览器会原样显示星号，"
          "要加粗请用 <b>）：\n" +
          "\n".join(f"    L{ln}: {t}" for ln, t in leaked))

    # 2) 渲染字符串里不许有 Markdown 链接 / 行内代码
    for pat, name in ((r"\[[^\]\n]+\]\([^)\n]+\)", "Markdown 链接"),
                      (r"(?<!`)`[^`\n]+`(?!`)", "行内代码")):
        bad = [(ln, seg.strip()[:80]) for ln, seg in _render_strings(page)
               if re.search(pat, seg)]
        check(not bad,
              f"面板渲染文案里出现{name}（HTML 里不会渲染）：{bad[:3]}")

    # 3) 注释里的 `**` 必须被排除 —— 否则这条守卫会因注释恒红
    check(re.search(r'//.*\*\*[^*]+\*\*', page) is not None,
          "本守卫的判据前提不成立：模板里已找不到注释形式的 **强调**，"
          "说明 _render_strings() 的排除逻辑需要重新核对")

    # 4) 数据源完整度那几句必须用 <b>（本次修复的具体形态）
    for key in ("已取到的那部分里", "没看到"):
        check(key in page, f"面板文案里应保留「{key}」")
    check("<b>已取到的那部分里</b>" in page,
          "「已取到的那部分里」必须用 <b> 加粗，而不是 Markdown 的 **")

    print(f"PASS: {_ok} checks")


if __name__ == "__main__":
    main()
