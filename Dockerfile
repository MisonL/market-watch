# market-watch —— 容器镜像
#
# ## 为什么基础镜像选 debian-slim 而不是 alpine
#
# 运行时要起 `curl`（所有行情请求都走它，见 `marketlib.cj`）。alpine 用
# musl libc，`curl` 的证书链与 DNS 解析行为和 glibc 有差异 —— 对一个
# **靠每天 288 次 HTTP 请求活着**的程序，这类差异会在半夜以"取数全失败"
# 的形式出现。debian-slim 的 glibc 与 CI（ubuntu-latest）一致，
# 测试通过的行为在生产大概率也一致。
#
# 体积代价约 +40MB，换取"和 CI 同构"，值得。
# ⚠️ 2026-12-19（供应链/可重复构建）：基础镜像**钉到 digest**（原先只钉 tag）。
# tag 是可变引用，同一条 FROM 今天和明天可能拉到不同内容 ——「构建一次、
# 产物不可变」就少一块。digest 取自本机已验证过的镜像（与它 image id 一致）：
#   docker image inspect python:3.12-slim-bookworm --format '{{json .RepoDigests}}'
# 升级基础镜像时：docker pull 后重新取 digest 替换本行，并走一遍构建 + 自检；
# 别只改 tag（那等于把「当前 tag 指向什么」这个外部状态又放回构建里）。
FROM python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df

# 时区数据：调度器会校验 TZ=Asia/Shanghai，缺 tzdata 时无法正确定位
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      curl ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/*

# ⚠️ 非 root 运行。程序会读写 state/、logs/，但不需要任何系统权限。
# UID/GID 固定为 10001，方便挂载卷时对齐宿主权限。
RUN groupadd -g 10001 mw \
 && useradd -u 10001 -g mw -m -s /usr/sbin/nologin mw

WORKDIR /app

# 先只拷依赖清单，让依赖层可缓存（改代码不必重装依赖）
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ ./src/
# ⚠️ tools/ 必须进镜像：调度表的 warm 任务跑 tools/warm_members.py，而
# `scheduler._present_jobs` 会把缺失脚本**静默摘出调度表**（只留一行启动
# 日志）。漏拷的后果不是报错，而是成分股缓存永远没人预热 —— 两个交易日
# 后 [预热任务] 判红，且容器里没有任何东西会自己恢复。
COPY tools/ ./tools/
COPY conf/*.example.* ./conf/
# ⚠️ sectors.json 是**唯一随镜像发布**的配置文件（无可执行凭据，
# 见 docker/entrypoint.sh 的校验段）。原先漏了这行 —— 镜像里根本没有
# 这个文件，于是「不挂载 conf」的默认用法一启动就被 entrypoint 判缺文件；
# 而 entrypoint 的文案又写着"唯一随镜像发布"，两处自相矛盾。
COPY conf/sectors.json ./conf/
COPY README.md LICENSE ./
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
# ⚠️ 必须显式 755，不能只 `chmod +x`。
# `[实测]` 第一版用的是 `chmod +x`，结果镜像里是 **711**（-rwx--x--x）——
# 属主是 root，而运行用户是 mw(10001)，它对脚本只有 x 没有 r。
# shell 脚本**必须可读**才能被解释器解析，于是报
# `/bin/sh: 0: cannot open ...: Permission denied`。
# `+x` 只在原有 r 位上叠加 x，不会补 r —— 所以显式写 755。
RUN chmod 755 /usr/local/bin/entrypoint.sh

# 数据目录：state/ 与 logs/ 挂卷，logs 便于 `docker logs` 之外再留档
RUN mkdir -p /app/state /app/logs /app/conf \
 && chown -R mw:mw /app

# ⚠️ 时区**默认就设成北京时间**：这是最容易漏、后果最静默的一项。
# 设成 UTC 时程序能启动、能跑，只是所有时段判断偏 8 小时（盘中不推、半夜推）。
ENV TZ=Asia/Shanghai \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MW_DIR=/app \
    MW_CONTAINER=1

# ⚠️ `MW_DIR=/app` 是必须的，不是顺手加的。
# `src/paths.py` 的运行根默认是 `~/.market-watch`，容器里 HOME=/home/mw，
# 于是它会去找 `/home/mw/.market-watch/state/...` —— 而我们挂在 /app。
# `[实测]` 不加这句时自检报：
#     ❌ 历史推送回放失败: FileNotFoundError:
#        '/home/mw/.market-watch/state/history/pushes.jsonl'
#     ❌ [Errno 2] '/home/mw/.market-watch/conf/config.json'
# 表现是"容器能起来、webui 能开、但每一轮都失败"—— 最难查的形态。
# `MW_DIR` 是本项目官方的沙箱/重定向入口（paths.py 的"铁律"），
# 用它而不是改代码，生产与容器的路径逻辑就完全同构。

USER mw

# 健康检查：webui 的 /api/health（只读，不产生副作用）
# ⚠️ 2026-12-15：面板设了 `MW_PANEL_TOKEN` 时，健康检查**也必须带令牌** ——
# 否则探针拿到 401、`curl -f` 判失败，容器恒 unhealthy（实测：加鉴权那版
# 一上线就 unhealthy，8787 探不到）。不设 token 时行为完全不变。
# 健康检查**只在 docker-compose.yml 里定义**（2026-12-15）。
#
# ⚠️ 原先这里也有一份，于是"改镜像"和"改 compose"会各自生效 —— 这次就踩了：
# 镜像里已经改成带令牌的探针，运行中的容器却仍按 compose 的旧定义跑，
# 结果面板 401/200/302 全对、容器恒 unhealthy。一份真值源比方便重要。

# 暴露 webui 端口（仅容器内部使用时可不映射）
EXPOSE 8787

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["python3", "-B", "src/scheduler.py"]
