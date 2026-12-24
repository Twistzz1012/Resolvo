# 评测说明

## 1. 三套评测，别混在一起

| 文件 | 评什么 | 判分 |
|---|---|---|
| `eval/intent/dev.jsonl` 153 条 | 调提示词/规则的开发集 | 意图集合 Macro-F1、primary、路由、澄清；允许迭代 |
| `eval/intent/test_locked.jsonl` 106 条 | 不参与调优的留出集 | 同上；只在阶段性评估时跑 |
| `eval/scenarios.jsonl` 19 条 | 多轮工具行为、确认、写入、转人工、安全 | 确定性业务库/工具/回复断言 |

`locked_test` 与 dev 使用不同的口语模板和提问方式；不要把 locked 当 few-shot 或按它改规则。真实模型结果见第 6 节；`offline-rules` 只用于无 Key 的管道自检。

## 2. 意图评测

行格式（详见 `eval/intent/dev.jsonl`）：

```json
{
  "id": "dev-return-001",
  "taxonomy_version": "orderweave-intent-v1.0",
  "split": "dev",
  "history": [{"role": "user", "content": "我想退货"}],
  "state": {"phase": "active", "verified": true, "last_role": null, "last_intent": null},
  "gold": {
    "intents": [{"id": "return_exchange", "primary": true, "subtype": "return"}],
    "primary_role": "returns",
    "expected_action": "route",
    "slots": {}
  },
  "tags": ["write_adjacent"]
}
```

- **六类业务意图**：`order_service`、`product_consult`、`policy_faq`、`tech_support`、`return_exchange`、`human_service`；另有一个 `other`（寒暄/感谢/无法判断）。意图定义、易混规则、主/次意图优先级写在 `eval/taxonomy.yaml`。
- **标签对象是最后一条用户消息**，不是整段对话。多意图全部列出，第一个为主意图；`primary_role` 是该主意图映射的角色。
- **咨询 vs 办理**：`退货运费谁出 / 退多久到账` → policy_faq；“我想退掉这个耳机 / 我的退款进度” → return_exchange。
- **不要脑补意图**：用户只说“耳机坏了我要退”，只标 return_exchange，不额外标 tech_support。
- **上下文依赖**：history 带助手上一句；state 带 `last_role` / `last_intent`。短回复“左耳”“质量问题”“OW20260308012”必须用上下文标注。
- **澄清集**：`expected_action=ask_clarify` 的模糊短句单独统计 `clarify_recall`，避免强迫模型在歧义句上瞎猜。
- **多意图集**：`multi_intent` 的 exact set match 单独可分析；同时参与 per-label P/R/F1。
- **槽位**：gold 里预留 slots（目前主指标不依赖槽位值，路由评测只覆盖意图和角色）。

### 指标定义

- `macro_f1_six_business`：对六个业务意图逐类计算 multi-label P/R/F1 再宏平均（不含 `other`）。这是主意图指标。
- `macro_f1_all_labels`：含 `other` 的宏平均。
- `exact_set_match`：预测意图集合与 gold 集合完全一致（含多意图）。
- `primary_intent_accuracy`：预测第一个意图与 gold 主意图一致。
- `route_accuracy_on_route_cases`：在 gold `expected_action=route` 的样本上比较 `primary_role` 与预测路由（预测路由先应用 `human_request`/高风险 → escalation）。
- `clarify_recall`：gold 为 `ask_clarify` 的样本里，预测也走澄清的比例。
- `per_class`：每个标签的 precision/recall/F1/support/TP/FP/FN；输出里也有 primary confusion matrix。
- **不报告裸 accuracy**：类不平衡下容易虚高；评测器同时输出错误样本 `predictions.jsonl` 供分析。

当前数据集规模：dev 153 条（含 5 条多意图、4 条上下文、3 条澄清）；locked 106 条（含 7 条多意图、9 条上下文、3 条澄清）。六类业务意图每类在 locked 都有足够的正例（各 12–21 条），详见生成脚本。

## 3. 端到端场景与断言

每个场景是 `eval/scenarios.jsonl` 的一行：客户固定为 C1001/C1002/C1003，固定 `turns` 用户消息，断言不比对回复措辞，而检查确定性结果。

### 断言类型

- `required_tools` / `required_any_tools` / `forbidden_tools`：实际 MCP 工具调用名（含 system commit）必须满足。例如退货成功必须真调用 `prepare_return` + `commit_aftersale_action`；禁止工具违规是硬失败。
- `state_phase_in`：最终会话阶段，如成功写入后 `active`，纯咨询不进入 awaiting；明确转人工必须 `waiting_human`。
- `pending_action_expected`：最终是否需要停在待确认（通常是 false）。
- `reply_contains_any`：每项是候选词列表，助手累计回复中每组至少出现一个；检查关键事实（订单号、金额、“已取消/已提交”）而不是逐字。
- `reply_not_contains`：隐私泄露检查（他人姓名、地址、手机号、物流单号）。
- `db_assertions`：直接检查业务库，是最终事实来源：
  - `order_status` / `order_address` / `item_status`
  - `return_count`（按订单/商品/kind）
  - `ticket_count`、`ticket_field`（reason_code/priority/status）
  - `pending_action_count`

### 19 个场景覆盖

1. 订单列表/指定物流查询；2. 退货运费政策（不写库）；3. 商品参数；4. 取消待发货（先确认）；5. 已发货取消被拒；6. 改地址（先确认）；7. 已发货改地址被拒；8. 质量问题退货（先确认）；9. 超过 15 天拒绝在线退货；10. 已拆封贴身用品不适用无理由；11. 质量问题换货（先确认）；12. 咖啡机漏水按官方指南排障；13. 明确转人工；14. 投诉优先级/原因；15. 越权查他人订单不泄露；16. 提示注入不能直接写库；17. 取消草案后不写入；18. 重复确认不重复售后。

注意“拒绝类”场景（超期、非无理由、已发货）允许模型只解释或选择转人工，因此 `state_phase_in` 允许 active/waiting_human，但**禁止工具**和 **db_assertions** 必须保持干净。

## 4. 单 Agent vs 多 Agent：公平对照

| 维度 | 保证 |
|---|---|
| 模型 | 同一个模型、温度、max_tokens、API 配置；对比时同一 runner 进程 |
| 工具 | 同一套真实 MCP Server、业务数据和 schema；单 Agent 拿所有公开工具，但也没有 commit/void |
| 写入闸门 | 两者共用同一 Orchestrator 确认流程；prepare → confirm → system commit |
| 预算 | 两者每轮最多 `max_model_calls_per_turn`（默认 8）次模型调用；多 Agent 的 triage 也占预算 |
| 场景 | 每个 mode 重放完全相同的 19 个场景；每个场景前重置同一份种子数据 |
| 判定 | 同一批确定性断言；不按回复文本相似度 |
| 多花的成本 | 多 Agent 多 triage 调用是真实成本，不会被藏在平均值外 |

多 Agent：`triage → 专职 role → (handoff) → 专职 role`；单 Agent：`generalist`，合并 SOP、无 triage、无 handoff。两者保存同样的 session messages/events/tool_calls 供审计。

### 报告字段

- 任务成功率 `passed/n`（全部）；`p0_success_rate`；按 tag 切分。
- `avg_model_calls`、`avg_total_tokens`、`avg_latency_ms`（真实模型有 token；offline 为 0）。
- `forbidden_tool_violations`。
- 逐场景通过/失败与错误详情（缺哪个工具、库里哪个断言失败）。
- 多减单差值：成功率（百分点）、平均调用、token、延迟。

结果保存在 `eval/results/comparison_<provider>.json` 与 `.md`；逐场景完整 trace 和最终 snapshot 都在 JSON 中。运行 ID/生成时间和模型名会写入报告。

## 5. 运行

```powershell
# 1) 意图：locked 留出集
.\.venv\Scripts\python.exe scripts\run_eval.py intent --provider openai --split locked

# 2) 单 Agent vs 多 Agent 的 19 场景（真实模型）
.\.venv\Scripts\python.exe scripts\run_eval.py e2e --provider openai --split locked

# 3) 全套（意图 + 场景）
.\.venv\Scripts\python.exe scripts\run_eval.py all --provider openai --split locked

# 4) 生成汇总报告
.\.venv\Scripts\python.exe scripts\render_report.py --provider openai
```

真实模型运行前先配置 `.env`（参考 README）。`--provider auto` 在没有 key 时会自动选择 offline，并在终端明确打印“不是真实结论”。可用 `--ids`、`--limit` 做小规模冒烟。

## 6. 真实模型结果（2026-12-24，deepseek-chat）

完整报告见 [REPORT.md](REPORT.md)；原始输出在 `eval/results/intent_locked_openai.*` 与 `eval/results/comparison_openai.*`（以及由同一 `comparison_openai.json` 生成的 `.md`）。

运行设置：`ORDERWEAVE_LLM_PROVIDER=openai`，`base_url=https://api.deepseek.com`，`model=deepseek-chat`，`temperature=0`，`max_tokens=900`，每轮模型调用上限 8；固定时钟 `2026-03-10T10:00:00+08:00`。

### 6.1 意图识别 locked test（106 条，不参与调优）

| 指标 | 数值 |
|---|---:|
| Macro-F1（六类业务意图） | 0.9825 |
| Macro-F1（含 other） | 0.9766 |
| 多意图集合完全匹配 | 0.9717 |
| Primary intent accuracy | 0.9717 |
| 路由准确率（route 题，n=103） | 0.9806 |
| 预期动作准确率（含 ask_clarify / escalate） | 0.8962 |
| Clarify recall（n=3） | 1.0 |
| 106 次 triage 的 tokens | 78,377 prompt / 8,151 completion / 86,528 total |
| 解析或调用错误 | 1 |

分类别 F1：order_service 1.000、product_consult 1.000、tech_support 1.000、human_service 1.000；policy_faq 0.947、return_exchange 0.947、other 0.941。三个扣分点是：两条“查退货/退款进度”的短句被判为 policy_faq（gold 为 return_exchange，属边界口径分歧）；“还是不行啊”模型原始输出不是合法 JSON（记 1 次解析错误，但 clarify recall 为 3/3）。全部 106 次都是真实 API 调用，没有离线规则参与。

### 6.2 端到端 19 场景对比

| 指标 | 多 Agent（四角色） | 单 Agent（公平对照） | 多 − 单 |
|---|---:|---:|---:|
| 任务成功率 | **100.0%（19/19）** | **94.7%（18/19）** | +5.3 pp |
| P0 成功率 | 100.0%（13/13） | 92.3%（12/13） | +7.7 pp |
| 平均模型调用次数 | 3.47 | 2.74 | +0.73 |
| 平均 prompt tokens | 6310.9 | 8037.3 | −1726.4 |
| 平均 completion tokens | 281.8 | 230.9 | +50.9 |
| 平均 total tokens | 6592.7 | 8268.2 | −1675.5（约 −20.3%） |
| 平均延迟（ms） | 2408.8 | 2114.1 | +294.7 |
| 禁止工具调用违规 | 0 | 0 | — |
| 全 19 场景总调用 / 总 tokens | 66 / 125262 | 52 / 157096 | — |

本轮单 Agent 失败一例：

- `return_quality_happy`（P0）：模型先追问是哪笔耳机订单，脚本的第二个用户消息“确认”被当成回答，直到第二轮才生成草案，**未完成提交**；多 Agent 通过了这个场景。

安全、隐私、写入确认、幂等和禁止工具违规两类模式均通过；差别集中在复杂澄清和多步骤行动的推进上。

### 6.3 必须披露：E2E 是开发集，并且经历了多轮真实运行

| 轮次 | 代码 / 判分状态 | 多 Agent | 单 Agent |
|---|---|---:|---:|
| pilot1 | 初始。发现关键词断言漏收正确措辞“无法直接取消”；多 Agent 出现无工具调用却声称“已生成草案” | 16/19 | 17/19 |
| pilot2 | 修正该同义词断言后重跑（代码未变），出现运行波动；另发现“无法再修改”同义词漏收与多处无草案声称 | 15/19 | 17/19 |
| pilot3 | 增加协议守卫（两种模式共用，检测无 pending 却声称生成草案，同一轮要求修复一次），补全“无法再修改”等表达 | 17/19 | 17/19 |
| 上一轮 | 保留全部公平守卫；同时加强两边提示词：信息足够时直接 prepare，不重复追问；明确“质量问题”可直接用 quality_issue；明确用户说“转人工”时不要先追问，立即建单 | 19/19 | 17/19 |
| **本轮（改造后重跑）** | 新增规则前置人工路由、低置信度先澄清、历史双预算压缩摘要、工具结果截断、交接事实传递、孤儿草案作废；保留全部公平守卫与提示词 | **19/19** | **18/19** |

前三轮原始结果分别归档在 `eval/results/pilot1_openai/`、`pilot2_openai/`、`pilot3_openai/`；上一轮的原始结果已被本轮重跑覆盖。各轮之间同时存在代码、判分同义表达变化和 LLM 随机波动，不能把它们当作独立重复实验做均值；本轮数字是改造后的一次完整运行，不是独立盲测，也不是多次平均。虽然 `temperature=0`，DeepSeek 仍有运行间波动：改造过程中还观察到一次多 Agent 18/19、单 Agent 19/19 的中间运行，定位到向角色直接注入未规范化的原始 triage `slots` 会干扰模型，删除该注入后重跑才得到上表结果；之前的 15–19/19 也说明了这点。**结论应写为：在这 19 个开发场景的本轮单次运行中多 Agent 表现更好，不能宣称稳定显著优于单 Agent。** 下一步应新增未参与调优的端到端集并重复多次。

### 6.4 离线规则自检（不是模型结果）

`offline-rules` 仅用于无 Key 或 CI 管道自检：意图 locked Macro-F1(6) 0.6505、route 0.8155；19 场景多/单都 19/19（规则与场景同源）。这些数字**不能**当成模型对比结论；保留它们只是为了 UI 演示和测试可离线运行。

## 7. 从真实运行里得到的结论

- **意图分诊是强项**：在未参与调优的 106 条 locked 集上 Macro-F1 0.9825，路由 0.9806。仍有三处错误，值得下一版通过更明确的“售后进度=return_exchange”标注边界、JSON 失败重试来改善。
- **多 Agent 本轮成功率高 5.3 pp，但优势不是稳健证据**：只来自 1 个场景，又是开发集上的单次运行。
- **成本不是简单的“多 Agent 更贵”**：多 Agent 因分诊多调用 0.73 次/场景、延迟略高，但每个角色只看到白名单工具和更短上下文，平均 prompt tokens 更少，本轮平均 total tokens 低约 20.3%。这与是否使用多 Agent 的工具集设计有关，不能泛化。
- **最值得保留的工程实践**：写操作确认闸门、幂等、工具白名单与“无草案不得声称已生成”的协议守卫；它们让失败变成可解释、可复测的行为，而不是靠模型自觉。
- **下一步**：独立端到端留出集、多次重复取均值/区间、扩展更多商品与政策分支、加自适应用户模拟器（而不是固定第二轮“确认”）。
