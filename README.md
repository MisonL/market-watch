# market-watch

[![test](https://github.com/MisonL/market-watch/actions/workflows/test.yml/badge.svg)](https://github.com/MisonL/market-watch/actions/workflows/test.yml)
[![release](https://img.shields.io/github/v/release/MisonL/market-watch?label=release)](https://github.com/MisonL/market-watch/releases)
[![license](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

A 股 / 港股盘中盯盘与推送系统。定时抓取行情、判断异动、生成简报并推送
到企业微信群。

面向**个人自用**，在 macOS 上用 `launchd` 常驻运行。不依赖数据库，
不依赖付费数据源，全部配置为纯 JSON 文件。

---

## 它做什么

- **定时采集**：交易日盘中每 5 分钟抓取一次行情
- **异动判断**：板块资金异动（主力净额占比越过阈值）、指数破位、
  港股触发线穿越等
- **简报生成**：调用 LLM 把原始数据组织成人类可读的盘面叙事，
  失败时退回确定性模板
- **推送**：企业微信群机器人（markdown 消息）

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

## 目录结构

源码、测试、工具与数据目录见 `docs/ARCHITECTURE.md`。

## 快速开始

### 1. 依赖

- Python **3.11+**（用了 `typing.NotRequired`，3.10 没有）
- `curl`（取数用子进程调用）

```bash
python3 -m pip install -r requirements.txt   # 目前无第三方依赖
```

### 2. 配置

```bash
cp conf/config.example.json conf/config.json
# 编辑 conf/config.json，填入你的企业微信 webhook
chmod 600 conf/config.json
```

`conf/sectors.json` 定义监控哪些板块、触发阈值是多少。改完即时生效，
不需要重启。`watch` 条目可加 `"no_trigger": true`：只取数、不单独产出
异动事件（适合"只作某类数据备用口径"的板块）。

`conf/plan.md` 是**注入 AI prompt 的市场语境**（当前结构位置、关键位、
写法要求）。它由模板生成，需要你自己维护：

```bash
cp conf/plan.example.md conf/plan.md
```

它已被 `.gitignore` 排除（属于个人市场判断）。自检有个
`[plan.md 新鲜度]` 项会检查它的日期标注 —— 超过 5 个交易日未更新会报 ❌，
因为过期认知会被 AI 当成"当前市场"写进推送。

### 3. 运行

```bash
# 手动跑一轮
python3 src/collect.py
python3 src/analyze.py

# 自检
python3 src/selfcheck.py

#单元测试（本仓库 122 个用例；CI 缺 agent/.venv 时为 114 通过 + 8 跳过 ——
#agent/ 是独立仓库、不随本仓库分发）
bash tests/run_all.sh
#注意：run_all 给每个用例导出独立的 MW_DIR 与 MW_FC_PACE_FILE，
#     新增用例不要写生产状态/配额窗口。用例数下限 122，删/改名会直接报错。
```

### 4. 常驻（macOS）

系统用 `launchd` 调度。需要你自己创建 plist，示例见
`conf/launchd.example.plist`。

**标签前缀可配置**：默认 `com.mison.market*`，用环境变量
`MW_LAUNCHD_PREFIX` 改成你自己的。

### 5. 常驻（Docker / Linux）

容器里**没有 launchd**，调度改由 `src/scheduler.py` 接管。它复现了
launchd 的两条隐式语义：

- **同一 job 不并发** —— 上一轮没结束就跳过本轮（`analyze` 慢轮能跑十几分钟）
- **webui 常驻 + 退避重启** —— 挂了按 5→10→…→300s 退避，不会疯狂重启刷日志

```bash
cp conf/config.example.json conf/config.json   # 填 webhook
cp conf/plan.example.md     conf/plan.md       # 填市场判断
docker compose up -d
docker compose logs -f
```

⚠️ **时区必须显式给 `TZ=Asia/Shanghai`。** 容器默认 UTC，而这个程序的一切
时段判断（09:25/10:00/…/15:00、盘中盘前、`plan.md` 新鲜度）都基于北京时间。
设错的后果**不是报错**，是"能跑但全错"—— 盘中不推、半夜推。
`scheduler.py` 会在启动时校验实际偏移，不是 UTC+8 就 `exit 2`。

三个配置文件的区别：

| 文件 | 进镜像？ | 原因 |
|---|---|---|
| `conf/sectors.json` | ✅ | 无可执行凭据，是公开的板块与阈值定义 |
| `conf/config.json` | ❌ 挂载 | 含 webhook key —— 进了镜像层就删不掉 |
| `conf/plan.md` | ❌ 挂载 | 个人交易计划 |

**面板访问**：`webui` 无认证（设计前提是"本机即信任边界"），且
**绑非回环地址时会拒绝启动**。compose 里容器内绑 `0.0.0.0`（否则端口映射
进不来）、但只把它映射到宿主机 `127.0.0.1`，边界由端口前缀守住。

**容器里自检会显示几项 ❌，这是预期内的**：
`claude CLI` / `firecrawl CLI` / `keenable CLI` 未安装（AI 摘要会退化成
模板兜底、云端取数兜底依次缺失）、以及全新卷上 `history/*.jsonl` 还不存在
（跑一轮就有了）。
`[定时任务]` 一项会显示 `⏭️ 不适用` —— 那是**标记为未验证**，既不算通过
也不算故障。

---

## 配置与数据源

环境变量、数据源优先级、降级链与已知限制见 `docs/CONFIGURATION.md`。

## 自检与测试

```bash
# 自检：健康检查 + 契约校验（约 1~3 分钟）
python3 src/selfcheck.py

# 单元测试
bash tests/run_all.sh

# 变异测试：逐条注入缺陷，验证自检能否抓住（全量约 2~6 小时）
python3 src/selfcheck_mutation.py
```

**变异测试是本项目的核心质量保障**：它不检查「代码写对没有」，而是
检查「自检有没有判别力」——往源码里注入一个已知缺陷，看自检是否
报错。413 条变异体覆盖全部检查段。变异回归默认设置
`MW_PROBE_NO_CLOUD=1`，避免探针消耗云端账号额度。

自检除了数据源/契约检查，还会看 `[预热任务]`（最近一次完整预热的
rc 与按交易日计龄）和 `[代理隧道]`（marketproxy 是否已加载且运行）。

---

## 版本与发布

- 版本用日期 tag `release-YYYY-MM-DD`，变更见 `CHANGELOG.md`。
- 发版顺序：目标提交 CI 全绿 → annotated tag → push tag → GitHub Release；
  **已推送的 tag 不移动、不删除**，CI 红了用新 commit 和新 tag。
- 项目内开发、测试、生产操作约定见 `AGENTS.md`；提交流程见
  `CONTRIBUTING.md`；回滚、备份与发布失败处理见 `docs/RELEASE.md`。

---

## 已知限制

见 `docs/CONFIGURATION.md` 的「已知限制」一节。

## 许可

MIT
