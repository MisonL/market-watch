# 目录结构

```
src/            源码
  marketlib.py    行情抓取、降级链、交易日历、工具函数
  feeds.py        备用数据源（腾讯 / 新浪）
  collect.py      定时采集，写快照
  analyze.py      异动检测 + 简报生成 + 推送
  hot.py          热点板块算法
  alert.py        紧急告警
  news.py         资讯抓取
  webui.py        本地面板
  runlog.py       执行流水
  paths.py        路径真值源
  selfcheck.py    自检（健康检查 + 契约校验）
  selfcheck_mutation.py  变异测试（注入缺陷，验证自检能否抓住）
  concurrency.py  并发度自适应（含 cgroup 感知）
  scheduler.py    容器/无 launchd 环境的调度器
conf/           配置
  config.json         主配置（含 webhook，**不入库**）
  config.example.json 主配置模板
  sectors.json        监控板块与阈值
  plan.example.md     注入 AI 的市场语境模板
tools/          运维工具（预热、成员抓取等一次性/定时脚本）
  warm_members.py     板块成员预热（launchd 每日 08:30）
agent/          调研 Agent（2026-12-10 起并入本仓库，subtree 保留原历史）
docs/           文档（架构、配置、发布 runbook）
state/          运行数据（**不入库**）：history 推送流水、cache 缓存/熔断/去重
logs/           运行日志（**不入库**，含轮转）：watch/collect/webui/selfcheck
tests/          测试
docker/         容器入口
Dockerfile      镜像定义
docker-compose.yml  编排示例
```

---

