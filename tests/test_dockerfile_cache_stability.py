"""构建链的缓存稳定性与上下文卫生（2026-12-28 加）。

盯的是两件事，都是这次实测踩出来的：

**一、依赖层不能被源码拖着重复缓存。**
`[实测]` 改之前 `Dockerfile.ai` 是 `FROM 应用镜像`，而应用镜像每次部署都因为
`COPY src/` 内容变化而换 image id → 下面所有重层全部重跑重缓存：953 条缓存记录里
`npm i -g @anthropic-ai/claude-code`（642.6MB/份）留了 32 份、pip 层（256.3MB/份）
44 份，Build Cache 66.39GB（本项目占 47GB），磁盘到 82%。
现在的链：`Dockerfile` 拆 `deps`/`app` 两 stage，`Dockerfile.ai` 用 `FROM ${DEPS}`，
应用代码在所有重层**之后**用 `COPY --from=appimg /app /app` 落地 —— 源码改动只
失效这一层与其后的版本自检层。这个"顺序"是判据，不是风格，所以钉住。

**二、构建上下文不能把凭据和个人数据带进镜像层。**
`conf/config.json`（webhook key）、`conf/plan.md`（交易计划）、`agent/memory.md`、
`agent/state/` 一旦进了层，`docker save`/推 registry 就带出去了，而且**删不掉**
（只能加 whiteout 遮住，原字节还在）。两份 ignore 文件是唯一的闸门。

顺序回退（把 `COPY --from=appimg` 上移）、哨兵退化成真实默认值（漏传 build-arg
就静默用旧依赖镜像做出混血产物）、ignore 漏一行 —— 这些都要让本文件变红。
"""
import os, re, subprocess, sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.join(_HERE, "..")


def _read(rel):
    with open(os.path.join(_ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


D = _read("Dockerfile")
DA = _read("Dockerfile.ai")
IGN = _read(".dockerignore")
IGN_AI = _read("Dockerfile.ai.dockerignore")
BUILD = _read("tools/build_images.sh")

_ok = 0


def check(cond, msg):
    global _ok
    assert cond, "❌ " + msg
    _ok += 1


def _instrs(text):
    """把 Dockerfile 切成**指令**列表（合并 `\\` 续行，丢掉注释行与空行）。

    ⚠️ 判顺序绝不能在原文上 index/正则 —— 本文件与 Dockerfile.ai 的注释里
    就原样写着 `COPY --from=appimg /app /app`、`--target deps` 这些字样，
    拿字符串定位会把判据量到注释上（变异验证时实测漏网三条）。
    """
    out, cur = [], []
    for ln in text.splitlines():
        st = ln.strip()
        if not cur:
            if not st or st.startswith("#"):
                continue
            cur = [ln]
        else:
            if cur[-1].rstrip().endswith("\\") or not re.match(r"^[A-Z]+\s", st):
                cur.append(ln)
            else:
                out.append("\n".join(cur))
                cur = [ln]
    if cur:
        out.append("\n".join(cur))
    return out


DA_I = _instrs(DA)


def _find(frag):
    """返回**包含 frag 的第一条指令**的下标。"""
    for _i, _x in enumerate(DA_I):
        if frag in _x:
            return _i
    raise AssertionError(f"Dockerfile.ai 里没有包含 {frag!r} 的指令")


# 允许中间夹 flag（`COPY --chown=mw:mw --from=appimg /app /app` 也算落地那条）
_copy_i = [i for i, x in enumerate(DA_I)
           if re.match(r"^COPY\b", x.strip()) and "--from=appimg /app /app" in x]
check(len(_copy_i) == 1,
      f"`COPY --from=appimg /app /app` 指令有 {len(_copy_i)} 条（应恰好 1 条，"
      "重复=源码被拷两次，位置判据也会失真）")
_pos_copy = _copy_i[0]

def _line_re(pat, text):
    return re.search(pat, text, re.M)


# ---------- 1. Dockerfile 必须有 deps/app 两个 stage，且源码只在 app ----------
check(_line_re(r"^FROM python:[0-9.]+-[a-z]+-[a-z]+@sha256:[0-9a-f]{64} AS deps$", D),
      "Dockerfile 的 deps stage 不在，或基础镜像没钉 digest")
check(_line_re(r"^FROM deps AS app$", D),
      "Dockerfile 没有 `FROM deps AS app` —— 没拆开就等于没治理")
_split = D.split("FROM deps AS app")
check(len(_split) == 2, "Dockerfile 的 app stage 边界出现多次")
_deps_sec, _app_sec = _split
check("COPY requirements.txt" in _deps_sec and
      "pip install --no-cache-dir -r requirements.txt" in _deps_sec,
      "deps 段里没有 requirements 安装 —— 公共层没含依赖，等于每层白拆")
check("COPY src/" not in _deps_sec,
      "源码 COPY 落在 deps 段里：deps 会随每次部署换 id，重层继续全部重缓存")
check("COPY src/" in _app_sec and "COPY tools/" in _app_sec
      and "COPY conf/sectors.json" in _app_sec and "COPY docker/entrypoint.sh" in _app_sec,
      "app 段缺源码 COPY —— 产物镜像会没有 src/tools/conf")

# ---------- 2. ENV/EXPOSE/ENTRYPOINT/CMD 只在 deps 一份（两个产物同源） ----------
for _k in ("ENV TZ=Asia/Shanghai", "EXPOSE 8787",
           'ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]',
           'CMD ["python3", "-B", "src/scheduler.py"]'):
    check(_k in _deps_sec, f"`{_k}` 不在 deps 段 —— AI 镜像 FROM ${{DEPS}} 就继承不到它")
check(D.count('ENTRYPOINT [') == 1,
      f"Dockerfile 里有 {D.count('ENTRYPOINT [')} 份 ENTRYPOINT（多源必然漂移）")
check(D.count("\nCMD [") == 1, "Dockerfile 里有两份 CMD")
check(not _line_re(r"^(ENTRYPOINT|CMD)\s", DA),
      "Dockerfile.ai 自己又写了一份 ENTRYPOINT/CMD —— 与 Dockerfile 不同源，"
      "改一处就会让 AI 镜像起不来")

# ---------- 3. Dockerfile.ai：父层必须是 DEPS，BASE 只作被拷贝来源 ----------
check(_line_re(r"^ARG DEPS=__must-pass-build-arg-deps__$", DA),
      "ARG DEPS 没有哨兵默认值：漏传 --build-arg 时会静默用某个旧依赖镜像做出混血产物")
check(_line_re(r"^ARG BASE=__must-pass-build-arg-base__$", DA),
      "ARG BASE 的哨兵被改掉了（原先就是防漏传）")
check(_line_re(r"^FROM \{BASE\} AS appimg$", DA.replace("${BASE}", "{BASE}")),
      "Dockerfile.ai 没有把应用镜像降成 `FROM ${BASE} AS appimg`")
_froms = [x.strip() for x in DA_I if x.strip().upper().startswith("FROM ")]
check(len(_froms) >= 2 and _froms[-1] == "FROM ${DEPS}",
      f"Dockerfile.ai 最终产物的父层不是 DEPS（{_froms}）—— 又回到「FROM 应用镜像」"
      "的旧链，每次改 src 全部重层重跑")

# ---------- 4. 关键顺序：应用代码必须在所有重层之后落地 ----------

_heavy = {
    "npm 装 claude-code": "npm i -g",
    "node 发行包解包": "node-v22.14.0-linux-x64.tar.xz",
    "keenable 安装": "keenable-cli-installer.sh",
    "pip 装 claude-agent-sdk": "pip install --no-cache-dir claude-agent-sdk",
    "uv sync 建 agent venv": "uv sync --frozen --no-dev",
}
for _n, _frag in _heavy.items():
    check(_frag in DA, f"Dockerfile.ai 里找不到「{_n}」这一层（判据要盯它的位置）")
    check(_find(_frag) < _pos_copy,
          f"「{_n}」被挪到了应用代码落地**之后** —— src 一变这层就得重跑重缓存，"
          "正是这次要治的根因")
check(_pos_copy < _find("RUN claude --version"),
      "应用代码落地必须在版本自检 RUN 之前，否则自检等于没验最终镜像")
# ---------- 4b. /app 之外的产物必须单独落地（首版 .39 实测漏了 entrypoint） ----------
_app_sec = D.split("FROM deps AS app", 1)[1]
_ai_text = "\n".join(DA_I)
_outside = []
for _x in _instrs(_app_sec):
    if not _x.strip().startswith("COPY "):
        continue
    _parts = [w for w in _x.split() if not w.startswith("--")]
    if len(_parts) < 3:
        continue
    for _dst in _parts[2:]:
        if _dst.startswith("/"):          # 绝对目标 = /app 之外
            _outside.append(_dst)
check("/usr/local/bin/entrypoint.sh" in _outside,
      f"app stage 的非 /app 产物清单异常（{_outside}）—— 判据前提变了")
for _dst in _outside:
    check(_dst in _ai_text,
          f"应用镜像里 `{_dst}` 不在 /app 下，Dockerfile.ai 没单独拷它 —— "
          "AI 镜像会缺这个文件（实测首版就是 entrypoint.sh 丢了、容器起不来）")
check(any(x.strip().startswith("COPY --chown=mw:mw --from=appimg /app /app")
          for x in DA_I),
      "落地 /app 没带 `--chown=mw:mw` —— 合并拷贝不改目录属主，运行用户写不了 state/logs")
check("chown -R mw:mw /app" in _deps_sec,
      "deps 段没有 `chown -R mw:mw /app` —— /app 会以 root 属主传给下游（WORKDIR 是 root 建的）")

check(DA_I[-1].strip().startswith("USER mw")
      and _find("RUN claude --version") == len(DA_I) - 2,
      "最后一条 RUN 不再是版本自检（自检必须排在所有落地之后，才等于验最终镜像）")

# ---------- 5. 上下文卫生：凭据/个人数据不许进上下文 ----------
for _p in ("conf/config.json", "conf/plan.md", "conf/claude-plan.md",
           "conf/private-notes.md", "agent/", "state/", "logs/", ".env",
           "secrets/", ".git/", "tests/"):
    check(re.search(r"^%s$" % re.escape(_p), IGN, re.M),
          f".dockerignore 少了 `{_p}` —— 它会进构建上下文，进层之后删不掉")
check(re.search(r"^tools/build_images\.sh$", IGN, re.M),
      "tools/build_images.sh 没排除：构建脚本不该进运行镜像")

# ---------- 6. AI 构建上下文只允许 agent 源码 ----------
for _w in ("!agent/pyproject.toml", "!agent/uv.lock", "!agent/run.py",
           "!agent/CLAUDE.md", "!agent/memory.example.md", "!agent/src/"):
    check(_w in IGN_AI, f"Dockerfile.ai.dockerignore 少了 `{_w}` —— AI 层会缺文件")
check(IGN_AI.splitlines()[0].strip() != "!agent/" and "**" in IGN_AI,
      "AI 的 ignore 不再是「默认全排除 + 白名单」结构")
_forbidden = ("agent/memory.md", "agent/state", "agent/.venv", "agent/logs")
check(not any(re.search(r"^!%s" % re.escape(f), IGN_AI, re.M) for f in _forbidden),
      f"AI 上下文白名单放进来了私有/体积物：{[f for f in _forbidden if re.search('^!' + re.escape(f), IGN_AI, re.M)]}")
check(not any(re.search(r"^!conf/(config|plan|claude-plan|private-notes)", IGN_AI, re.M)
              for _ in [0]), "AI 上下文白名单放进来了 conf 里的凭据/计划文件")

# ---------- 7. 构建脚本的链顺序与失败可见性 ----------
# ⚠️ 只认 `docker build` 那一行：脚本的说明注释里也写着 `--target deps`，
# 用整文 in 判断会让"漏跑 deps target"这种真缺陷漏网（变异验证实测）。
# 先按 `\`+换行把续行合并，再取整条 `docker build` 命令 —— 只看 `docker build`
# 那一行的话，写在续行里的 `--build-arg` 会被漏掉（实测假失败）。
_norm = re.sub(r"\\\s*\n\s*", " ", BUILD)
# 注释行先去掉：脚本抬头就写着 `docker build -t mw-<版本> .` 和 `--target deps`
# 作为说明，留着会让"漏跑 deps target"这类缺陷看着仍然存在（变异验证实测漏网）。
_code = "\n".join(l for l in _norm.splitlines() if not l.strip().startswith("#"))
_bl = "\n".join(re.findall(r"docker build[^\n]*", _code))
check(len(re.findall(r"docker build", _bl)) == 3,
      f"构建命令应有 3 条（deps/app/sdk），实际 {len(re.findall(r'docker build', _bl))} 条")
for _frag in ("--target deps", "--target app",
              '--build-arg DEPS="$DEPS_TAG"', '--build-arg BASE="$APP_TAG"'):
    check(_frag in _bl,
          f"构建命令行里少了 `{_frag}`（只在注释里出现不算）—— 顺序漏一步就退回旧链")
check("mw-img-clean.sh" in BUILD, "构建脚本没调镜像/缓存清理钩子")

# ---------- 7b. deps 镜像必须「存在即复用」，清理钩子必须留着它 ----------
# 实测教训：deps 每条层都命中缓存的情况下，只要重新 build 一次，镜像 ID 仍会变
# （config 带 created 时间戳），BuildKit 认 `FROM <本地镜像>` 按 ID 认亲 →
# AI 段 apt/node/npm/keenable/pip/uv 又全跑一遍（第一版就是这么 3m12s 白建）。
check(re.search(r'^if .*docker image inspect "\$DEPS_TAG"', BUILD, re.M),
      "deps 没有「已存在就复用」的分支 —— 每次重建就等于每次换镜像 ID，下游全废")
check("DEPS_HASH=" in BUILD and "mw-deps-${DEPS_HASH}" in BUILD,
      "deps tag 没按内容哈希打 —— 靠人工 bump 版本号迟早忘")
check("requirements.txt" in BUILD and "AS deps" in BUILD,
      "deps 哈希的输入没包含 requirements.txt 与 deps 段（依赖变了却复用旧镜像）")
check("FORCE_DEPS" in BUILD, "缺 FORCE_DEPS 逃生阀（依赖没变但基础 digest 换时要能强制重建）")
check(re.search(r'^DEPS_TAG=market-watch:mw-\$\{VER\}-deps', BUILD, re.M) is None,
      "还留着按部署版本号给 deps 打 tag 的旧写法")

CLEAN = _read("tools/img_clean.sh")
check(re.search(r"grep '\^market-watch:mw-deps-'", CLEAN),
      "清理脚本没保留 mw-deps-* —— 它会把依赖镜像删掉，进而毁掉整条下游缓存")
# ⚠️ 同样只认命令行：脚本注释里就写着「这版参数名是 --max-used-space」，
# 用整文 in 判断会让"把 prune 换成 true"这种缺陷漏网（变异验证实测）。
_prune = [l for l in CLEAN.splitlines()
          if not l.strip().startswith("#") and "docker builder prune" in l]
check(any("--filter" in l and "until=" in l for l in _prune),
      "prune 没按闲置时长收 —— 实测 `--max-used-space` 不兜上限（缓存超限时 "
      "Total: 0B），`--filter unused=true` 也是空操作，只有 until 真能收")
check("--max-used-space" not in "\n".join(_prune),
      "还在用 `--max-used-space` 当硬上限（实测不生效，会让人以为有兜底）")
check("CEIL_GB" in CLEAN and "docker builder prune -f" in CLEAN,
      "缺硬上限紧急制动（缓存涨回几十 GB 时得有个刹车）")
check(not _prune or "unused=true" not in "\n".join(_prune),
      "用了 `--filter unused=true`（实测对本 driver 是空操作，收不到东西）")
check("unused=true" not in CLEAN.split("docker builder prune")[-1].splitlines()[0],
      "prune 用了 `--filter unused=true`（实测对本 driver 是空操作，收不到东西）")
_rc2 = subprocess.run(["bash", "-n", os.path.join(_ROOT, "tools", "img_clean.sh")],
                      capture_output=True, text=True)
check(_rc2.returncode == 0, f"tools/img_clean.sh 语法不过: {_rc2.stderr.strip()[:160]}")
check("DEPS-BUILD-FAILED" in BUILD and "BASE-BUILD-FAILED" in BUILD
      and "AI-BUILD-FAILED" in BUILD,
      "构建脚本某一步失败时必须留下可 grep 的标记（静默失败过：漏清理钩子）")
check("未找到 ~/mw-img-clean.sh" in BUILD,
      "宿主清理脚本缺失时必须显式警告（12-20 那次就是没人发现被手抄漏掉）")
_rc = subprocess.run(["bash", "-n", os.path.join(_ROOT, "tools", "build_images.sh")],
                     capture_output=True, text=True)
check(_rc.returncode == 0, f"tools/build_images.sh 语法不过: {_rc.stderr.strip()[:160]}")

print(f"ALL PASS ({_ok} 个断言)")
