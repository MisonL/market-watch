# 贡献指南

## 先读这一节：本项目的代码不是「随便改」的

本仓库有两层测试，第二层对**源码文本**有硬依赖。不了解这一点就改代码，
会把测试搞坏而自己毫无察觉。

### 第一层：单元测试 + 自检

```bash
bash tests/run_all.sh        # 128 个测试文件，分钟级（并发度自适应）
python3 src/selfcheck.py     # 契约校验 + 健康检查，1~3 分钟
```

这一层跟普通项目一样，改坏了会红。

`run_all` 对每个用例导出独立的 `MW_DIR` 与 `MW_FC_PACE_FILE`，用例不得写
生产状态或 firecrawl 账号级配额窗口。用例数下限 128（删/改名一个文件会
直接判失败，改测试时同步调 `tests/run_all.sh` 的 `_MIN_TESTS`）。

### 第二层：变异测试（关键）

```bash
python3 src/selfcheck_mutation.py          # 增量（按基线，只跑变更的）
python3 src/selfcheck_mutation.py          # 全量约 2~6 小时
MW_FULL=1 python3 src/selfcheck_mutation.py
```

它的逻辑是：**往源码里注入一个已知缺陷，看自检能不能抓住**。
422 个变异体，每个都是一条 `(name, file, old, new, desc, must_contain)`：

```python
("hk-calendar-emptied",
 "marketlib.py",
 "    \"2026-10-19\",        ← old：要在源码里**逐字**找到的文本
 ...",
 "    （删掉这一行）",        ← new：替换成什么
 "[节假日表] 港股休市日必须被判休市",   ← desc
 "港股休市日 2026-10-19"),             ← must_contain：报错里必须出现的锚
```

**`old` 是逐字匹配的**。所以：

- 改缩进、改空格、改换行位置 → 锚点失配 → 回归报「锚点未匹配」
- 全库有 **189 条**锚含换行（跨行锚），改相关代码时必然一起动

### 因此：不要直接跑 `black src/`

```bash
black --check src/    # 12 个文件全都要重排
```

跑完 `black` 会让 189 条锚点集体失配。**本项目刻意不做全量格式化**。

要格式化新写的文件，请只对**新文件**用 black，或手工遵守周边代码风格
（两空格缩进、紧凑赋值这类既有习惯优先于 black 默认值）。

### 改源码后的正确流程

```bash
# 1. 改代码
# 2. 单元测试
bash tests/run_all.sh
# 3. 自检
python3 src/selfcheck.py
# 4. 增量变异（只跑目标文件相关的变异体）
MW_ONLY='关键字1|关键字2' python3 src/selfcheck_mutation.py
# 5. 改动较大时跑全量
MW_FULL=1 MW_JOBS=6 python3 src/selfcheck_mutation.py
```

冷备机（不跑生产的机器）跑全量前，先用 `bash tools/sync_snapshot.sh <生产宿主>`
把基线判据文件（pending.json、history 流水、marketwarm-status.json）从生产
只读同步回来；否则基线闸门会因数据陈旧带 ❌ 而拒绝出结论（最小集清单与
设计取舍在脚本头部）。

**看到「锚点未匹配」不要急着改 `must_contain`** —— 先确认是代码真的变了
（那就同步更新锚点和 `old`），还是并发/环境导致的假漏网。

---

## 提交前自查

- [ ] `bash tests/run_all.sh` 全绿
- [ ] `python3 src/selfcheck.py` 无 ❌
- [ ] `pyflakes src/*.py` 无输出
- [ ] 没有把 webhook key、内网 IP、个人持仓写进代码或配置
- [ ] 新增的 `must_contain` 在**干净基线输出**里不出现（否则恒真、判别力为零）
- [ ] **变异回归运行期间禁止 `git add -A` / 全树提交**：变异会短暂改写
      `src/*.py`（注入→还原），此时全树 add 会把注入的缺陷代码带进提交。
      只 `git add` 明确列出的文件；不确定时先 `git status` 看有没有异常的
      `src/` 改动（变异进程存在判据：`ps -Ao command | grep [s]elfcheck_mutation`）。
      提交前跑 `git diff --cached` 过一遍，确认没有变异注入特征
      （形如 `# 注入：` 的注释或与本次改动无关的 src 行）。

## 新增变异体的注意事项

1. `old` 必须是源码里**唯一**出现的片段（超出一处会拒绝注入）
2. `must_contain` 必须只在**缺陷触发时**出现 —— 写一条在正常输出里就有的
   字符串，等于没有判别力（自检的「恒真锚」守卫会拦，但别指望它兜底）
3. 五元组（没有 `must_contain`）必须在 `_MUST_EXTRA` 里登记

## 代码风格

- 中文注释，解释**为什么**而不是**做了什么**
- 重要的坑要带日期和实测证据（仓库里大量注释是这个格式，请沿用）
- 两空格缩进（不是 PEP 8 的四空格）—— 这是历史选择，改它等于重排全库

## 数据源相关的改动

- 板块数据（`90.BKxxxx`）**以东财为主源**；其板块列表整段不可达时，
  涨跌榜降级到新浪行业（`feeds.sina_sector_rows`，49 个粗分类，无
  `f62`/`f184`/`f104`/`f105`）。降级口径由 `hot.fetch_sectors` 的分段
  状态机统一产出（`_sector_meta`），不要在渲染层另判一套
- 资金流字段 `f62`/`f184` 是东财独有加工数据，降级源没有
- 降级链改动请先读 `marketlib.py` 里 `DEAD_TTL` / `_host_dead` / `_fallback_get`
  的长注释 —— 那里记录了 2026-11-17 一次真实事故的教训

## 分支、提交与发布

- 小改可直接提交 `main`；功能、重构、跨文件改动走分支 + PR，CI 绿再合。
  主分支不 force-push，不重写共享历史。
- 提交信息用 Conventional Commits；一个提交只做一件事，功能/格式化/重构
  不混在一起。
- `push`、打 tag、发 Release 必须得到用户明确授权。
- 版本用日期 tag `release-YYYY-MM-DD`；每次发布更新 `CHANGELOG.md`。
- 发版顺序固定：目标 commit CI 全绿 → annotated tag → push tag →
  GitHub Release；已推送 tag 不移动。CI 红了用新 commit 和新 tag。

发布前检查清单：

1. `git status` 干净；没有密钥/生成物/无关改动。
2. `bash tests/run_all.sh`：本机满配（含 agent/.venv）128 通过/0 跳过/
   0 失败（rc=0）；无 agent/.venv 的检出与 CI 是 119 通过/8 跳过/0 失败
   （rc=2 —— 跳过不算验证过，见 run_all.sh 文件尾的返回码说明）。
3. `python3 src/selfcheck.py` rc=0。
4. `python3 tests/test_anchor_integrity.py`：422 条变异体、0 条失配
   （29 条特殊注入器跳过、393 条逐字匹配）。
5. 大改跑全量变异，或在发布说明里写明“未跑全量”。
6. 在目标 commit 上跑 CI 并等绿，再打 tag / 发 Release。
7. 按 `docs/RELEASE.md` 确认备份与回滚路径；发布后盯一轮核心推送与自检。
