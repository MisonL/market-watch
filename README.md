# market-watch

[![test](https://github.com/MisonL/market-watch/actions/workflows/test.yml/badge.svg)](https://github.com/MisonL/market-watch/actions/workflows/test.yml)
[![release](https://img.shields.io/github/v/release/MisonL/market-watch?label=release)](https://github.com/MisonL/market-watch/releases)
[![license](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

A 股 / 港股盘中盯盘与推送系统。定时抓取行情、判断异动、生成简报并推送
到企业微信群。

面向**个人自用**：不依赖数据库，全部配置为纯 JSON 文件。数据源
**免费渠道优先**（东财 `data.eastmoney.com` 的板块列表/成分股/指数行情），
付费云兜底（firecrawl/keenable）只在免费源不可达时使用、且按主机归因记账，
面板上看得见「是谁在烧」。推荐用 **Docker Compose** 部署（Linux / macOS
通用，调度由内置 `scheduler.py` 接管）；macOS 也可以用 `launchd` 常驻
（见「其他部署方式」）。

---

## 它做什么

- **定时采集**：交易日盘中每 5 分钟抓取一次行情
- **异动判断**：板块资金异动（主力净额占比越过阈值）、指数破位、
  港股触发线穿越等
- **简报生成**：调用 LLM 把原始数据组织成人类可读的盘面叙事，
  失败时退回确定性模板
- **推送**：企业微信群机器人（markdown 消息）
- **可见性**：面板展示 AI 用量（今日入/出/缓存读/成本与最大单次输入）、
  云兜底成功率与按主机归因、免费渠道当日用量——「谁在烧钱」一眼可查

典型输出：

```
> **午后开局 · 硬件链午后二次杀跌，港股独强难传导**

**触发** CPO 主力净流出 94.87 亿（占成交额 -8.3%）、印制电路板
-37.20 亿（占 -8.7%），双双越过 8% 资金异动线。

**盘面** 上证 -0.74%（涨 646 跌 1642，全面下跌）、创业板指 -3.19%…

**建议**
> 风险 硬件链主力占比越过 8% 异动线且跌幅同步扩大，反弹宜分批减仓。
```

---

## 快速开始（Docker Compose，推荐）

### 1. 配置

```bash
cp conf/config.example.json conf/config.json   # 编辑：填入你的企业微信 webhook
cp conf/plan.example.md     conf/plan.md       # 编辑：填你的市场语境（见下）
cp .env.example .env                           # **必须**：至少填 MW_PANEL_TOKEN（compose 缺它会直接拒绝启动）
```

- `conf/config.json` 必须有真实 webhook —— 还是模板占位符
  （`REPLACE_WITH_YOUR_KEY`）时容器会**拒绝启动**（静默发不出消息的
  "半死不活"形态比启动失败难查得多）。
- `conf/sectors.json` 定义监控哪些板块、触发阈值是多少，改完即时生效。
  `watch` 条目可加 `"no_trigger": true`：只取数、不单独产出异动事件。
- `conf/plan.md` 是注入 AI prompt 的市场语境（当前结构位置、关键位、
  写法要求）。自检的 `[plan.md 新鲜度]` 会检查其日期标注 —— 超过 5 个
  交易日未更新会报 ❌（过期认知会被 AI 当成"当前市场"写进推送）。

**文件权限**：`cp` 出来的配置默认 644。容器里 `conf/` 默认以**只读**方式
挂载（生产 override 把目录级挂载改成 rw —— agent 要 `os.replace` 原子写
plan.md/sectors.json —— 敏感文件仍单独只读覆盖），程序无法（也不应）改动宿主文件 —— 自检对「只读且带 group/other
位」的敏感文件记 `⚠️ 未验证`（不置红），可写文件仍照旧置红。想收紧：
`chmod 600 conf/config.json conf/plan.md conf/sectors.json`，并让属主与
容器 UID 对齐（Linux：`chown -R 10001:10001 conf`，或给 compose 的
service 加 `user: "${UID}:${GID}"`）；不对齐属主时容器会读不到。

### 2. 启动

```bash
# 面板令牌是**必填**的（容器绑 0.0.0.0，无令牌 webui 会拒绝启动）
# 幂等：先删掉同名旧行再写，重跑不会留下两行（否则首访 URL 会取到多行）
grep -v '^MW_PANEL_TOKEN=' .env > .env.tmp 2>/dev/null || true
printf 'MW_PANEL_TOKEN=%s\n' "$(openssl rand -hex 16)" >> .env.tmp
mv .env.tmp .env && chmod 600 .env
docker compose up -d
docker compose logs -f
```

面板：<http://127.0.0.1:8787>（只映射到宿主机回环，见下方安全说明）。

首次打开要带令牌：`http://127.0.0.1:8787/?t=$(grep '^MW_PANEL_TOKEN=' .env | cut -d= -f2)`
—— 服务端会种 `mw_panel_tok` cookie 并 302 掉地址栏里的令牌，之后正常访问即可。
脚本调用带 `X-Panel-Token` 头。

### 3. 验证

```bash
docker compose exec market-watch python3 src/selfcheck.py
```

全新部署第一次自检应当是 **rc=0**：未部署的可选能力（AI / 云端兜底）
显示 `ℹ️` 或"未验证"，**不会**产生 ❌ 和告警。如果有 ❌，日志里
`grep「❌」` 能直接定位每一项。

### 时区

⚠️ **时区必须显式给 `TZ=Asia/Shanghai`**（compose 文件里已给）。容器
默认 UTC，而这个程序的一切时段判断（09:25/10:00/…/15:00、盘中盘前、
`plan.md` 新鲜度）都基于北京时间。设错的后果**不是报错**，是"能跑但
全错"—— 盘中不推、半夜推。`scheduler.py` 启动时会校验实际偏移，
不是 UTC+8 就 `exit 2`。

### 配置文件与镜像的边界

| 文件 | 进镜像？ | 原因 |
|---|---|---|
| `conf/sectors.json` | ✅ | 无可执行凭据，是公开的板块与阈值定义 |
| `conf/config.json` | ❌ 挂载 | 含 webhook key —— 进了镜像层就删不掉 |
| `conf/plan.md` | ❌ 挂载 | 个人交易计划 |
| `.env` | ❌ 注入 | AI key / 代理凭据（已在 `.gitignore`） |

**代理（可选）**：行情源需要经代理访问时，`MW_PROXY`（写进 `.env`）
优先，其次 `conf/config.json` 的 `proxy` 字段；两者语义与 fake-IP
宿主机的注意事项见 `docs/CONFIGURATION.md`。

**数据卷**：`state/` 与 `logs/` 用 named volume（逻辑名 `mw_state` /
`mw_logs`，Docker 实际命名为 `<项目名>_mw_state`，默认项目名
`market-watch`）—— 容器以 UID 10001 运行，首次启动即可写，无需在宿主
预建目录或对齐属主。查看/备份：
`docker compose cp market-watch:/app/state ./state-bak`。
`state/` 里有推送去重与记账，**丢了会重复推送** —— 别
`docker compose down -v`。

**面板安全**：面板有**令牌鉴权**（`MW_PANEL_TOKEN`，`X-Panel-Token` 头或
`?t=`；页面首访会换成 `mw_panel_tok` cookie），compose 缺这个变量会
**拒绝启动**。容器内绑 `0.0.0.0`（否则端口映射进不来）、只映射到宿主机
`127.0.0.1`，这是第二层。绑非回环地址时还要 `MW_HOST_ALLOW_REMOTE=1`
**且**令牌 ≥16 字符，否则同样拒绝启动。

---

## AI 摘要（可选）

默认推送用确定性模板生成正文 —— 能用、但只有盘面事实，没有 AI 撰写的
解读与建议。启用 AI 需要两样东西：

1. **claude CLI + SDK**：基础镜像默认**不含** node/CLI/SDK。仓库提供
   `Dockerfile.ai`（AI 层：node 22 + claude CLI + firecrawl-cli + keenable +
   claude-agent-sdk + 预构建 agent venv）。它**不**以应用镜像为父层 —— 那样每次
   改源码都会把 npm/pip 那几个 GB 的层重缓存一遍；父层是只随 `requirements.txt`
   变的 `deps`，应用代码在最后一步 `COPY --from=appimg` 落地。三条命令照抄：

   ```bash
   docker build --target deps -t market-watch:mw-<V>-deps .
   docker build --target app  -t market-watch:mw-<V>      .
   docker build -f Dockerfile.ai --build-arg DEPS=market-watch:mw-<V>-deps \
     --build-arg BASE=market-watch:mw-<V> -t market-watch:mw-sdk-<V> .
   ```

   生产上直接用 `bash tools/build_images.sh <V> <日志>`（顺序入仓，别再手抄）。

   构建上下文 = 仓库根；`agent/` 已随本仓库分发（subtree 保留原历史），
   上下文白名单见 `Dockerfile.ai.dockerignore`（只有 agent 源码进上下文，
   运行时 venv/state/memory.md 永不进镜像）。
   AI 调用默认经 `src/ai_sdk_run.py` 桥用官方 SDK 驱动同一个 CLI；
   需要临时退回直接 exec CLI 时在 `.env` 设 `MW_AI_DRIVER=cli`。
2. **凭据**：把 `ANTHROPIC_API_KEY` 写进 `.env`（compose 会注入容器）。

自检 `[AI 通道]` 的口径：**从未部署**（无 `~/.claude`、无
`ANTHROPIC_API_KEY`）→ `ℹ️`，不置红；**部署过却坏了**（有痕迹但 CLI
找不到）→ ❌ 并告警。

## 云端兜底（可选）

行情源直连失败（被目标站封出口 IP）时，可经 firecrawl / keenable 两个
云端出口取数（各自需要账号与 API key，装在镜像里或宿主机上均可）。
未部署时自检显示 `ℹ️` 不置红；有使用痕迹却缺失时置红。直连正常时
这两层根本不会被调用 —— 它们只在"真正需要的那天"救场。

---

## 其他部署方式

### macOS（launchd）

```bash
python3 -m pip install -r requirements.txt   # 目前无第三方依赖
bash tests/run_all.sh                        # 单元测试
```

系统用 `launchd` 调度，plist 需要自己创建，示例见
`conf/launchd.example.plist`（含 08:30 的 `warm` 日历任务与 `selfcheck`
的 `RunAtLoad`）。**标签前缀可配置**：默认 `com.mison.market*`，用
`MW_LAUNCHD_PREFIX` 改成你自己的。环境变量要写进 plist 的
`EnvironmentVariables`（shell 里 `export` 不会进定时任务）。

### 手动 / 裸机

```bash
python3 src/collect.py     # 抓一轮行情
python3 src/analyze.py     # 判断 + 生成 + 推送
python3 src/selfcheck.py   # 健康检查（约 1~3 分钟）
```

⚠️ `analyze.py` 手工跑**会真实推送到生产 webhook**（它的推送没有语境
闸门）；只想演练先 `touch state/DRY_RUN`（dry 轮不落状态、不计数）。
`selfcheck` 与 agent 的推送有白名单闸门（只认 launchd/容器调度语境），
手工跑不会推。常驻请用容器或自己接调度器（`collect` 与 `analyze` 都是
**300s** 节拍，`analyze` 上一轮没跑完时下一轮要跳过）。

---

## 自检与测试

```bash
bash tests/run_all.sh                      # 单元测试（用例数下限 128）
python3 src/selfcheck.py                   # 健康检查 + 契约校验
python3 src/selfcheck_mutation.py          # 变异测试（全量约 2~6 小时）
```

**变异测试是本项目的核心质量保障**：它不检查「代码写对没有」，而是
检查「自检有没有判别力」——往源码里注入一个已知缺陷，看自检是否
报错。422 条变异体覆盖全部检查段。变异回归默认设置
`MW_PROBE_NO_CLOUD=1`，避免探针消耗云端账号额度。

目录结构见 `docs/ARCHITECTURE.md`；环境变量、数据源优先级、降级链与
容器内的调度/推送语境见 `docs/CONFIGURATION.md`。

---

## 版本与发布

- 版本用日期 tag `release-YYYY-MM-DD`，变更见 `CHANGELOG.md`；同一天
  第二次及以后的发布用 `release-YYYY-MM-DD.N`（N≥2，如
  `release-2026-12-08.2`）。
- 发版顺序：目标提交 CI 全绿 → annotated tag → push tag → GitHub Release；
  **已推送的 tag 不移动、不删除**，CI 红了用新 commit 和新 tag。
- 项目内开发、测试、生产操作约定见 `AGENTS.md`；提交流程见
  `CONTRIBUTING.md`；回滚、备份与发布失败处理见 `docs/RELEASE.md`。

## 已知限制

见 `docs/CONFIGURATION.md` 的「已知限制」一节。

## 许可

MIT
