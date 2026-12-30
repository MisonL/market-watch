# 下一轮优化决策（2026-12-30 更新，按实际使用场景选定）

## 已完成（12-30 收口）
- 个股 quotes 兜底 TTL 去重：上线后首日实测归因榜 push2=8（预期 ≤30，大幅达标），
  付费残余=push2his 日K 6 次。原条目关闭。
- AI 会话轮换 80k 阈值：调研稿 `docs/process/2026-12-30-ai-session-optimization-research.md`
  评审清零后当日落地（D 缓存探针判负 → 走 B；改动与验证见 CHANGELOG）。
- 调研 Agent MCP 归因盲区：`agent/src/mw_agent/_run_cli` 单点接
  `_fb_host_bump(chan,"mw-agent")`，只进归因榜不污染兜底健康度；
  守卫 `tests/test_agent_web_attribution.py`（14 项断言 + 变异红）。

## 待观察（上线后）
- 轮换三日验收（口径见调研稿 §6）：各轮成本拍平 ≤$0.65、轮转次数符合该日
  轮序重放、质量回退两判据（重复整句 / 同主题 ≥3 轮重复，基线参照 12-30）。
  无回退则评估升级到「每轮全新」（再省 ~20pp）。
- 自检 10:35：确认 `[会话轮换上限]` 段绿、`plan.md 过期` 闸转绿（Agent 已刷新）。

## 暂缓（有明确复活条件才做）
- prompt 前移 + 消 `{wordmax}`/`{extra}`/`{_advice_rule}` 变体：复活条件 = 网关
  缓存 TTL 改善或换直连（D 探针证实当前 TTL ≤10min，做了也没有兑现渠道）。
- Agent 搜索量若再上台阶（>50 次/日），给 mw-agent 桶加面板独立行与告警阈值。
