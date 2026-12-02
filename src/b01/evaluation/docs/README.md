# src/b01/evaluation 目录说明

提供可手算复核的本地 Accuracy、Recall@k 与 nDCG@k 指标边界。

**实际交付状态：本地指标及输入校验已实现；官方未公布的检索口径仍须显式配置，不能宣称逐项复刻官方评测。统一评估执行器仍为空。**

## 先读什么

- [根开发规范](../../../../AGENTS.md)；[统一进度与待办](../../../../docs/PROJECT_CONTEXT.md)。
- [L1 需求、验收与追溯](L1-requirements.md)；[L2 架构与边界](L2-architecture.md)。
- 本模块拥有需求：REQ-41, REQ-42。跨模块需求引用原编号，不重复声明。

## 输入、输出与联动

- 输入：任务预测、合法真实标签及已确认指标定义。
- 输出：可复现的指标报告。

| 对接目录 | 对方职责 |
| --- | --- |
| [src/b01/tasks](../../tasks/docs/README.md) | 规划三个正式赛题的求解流程。 |
| [src/b01/retrieval](../../retrieval/docs/README.md) | 规划航迹库索引与查询排序，服务任务二。 |
| [src/b01/submission](../../submission/docs/README.md) | 规划任务结果校验和正式 JSONL 提交生成。 |
| [experiments](../../../../experiments/docs/README.md) | 保存实验配置、方案摘要和证据引用，支撑可复现比较。 |
| [tests](../../../../tests/docs/README.md) | 保存独立合成验收与回归测试，不读取官方答案造标签。 |

## 子目录与文件逐项说明

| 相对本目录的位置 | 用途与实际状态 |
| --- | --- |
| [metrics.py](../metrics.py) | 已实现：Accuracy、宏平均 Recall@k、宏平均 nDCG@k、逐查询明细及严格输入校验。 |
| [runner.py](../runner.py) | 空占位：尚无统一评估执行器。 |
| [__init__.py](../__init__.py) | 包标记。 |
| `docs/` | 本说明及 L1/L2；文档容器不继续创建 docs/docs。 |
| `AGENTS.md` | 修改本目录前的阅读入口与变更规则。 |

## 如何运行或验收

从工程根目录执行 `python -m unittest tests.test_metrics -v`。测试使用可手算的独立合成标签，不读取赛题测试答案。

Recall/nDCG 默认拒绝无正相关项的查询，nDCG gain 必须在 `linear` 与 `exp2` 中明确选择。官方尚未给出 gain、无相关查询、宏/微平均、无效 ID 与并列处理口径，因此本实现只能作为可配置本地基线，不能冒充官方评测脚本。

## 维护

职责、输入输出、子目录、代码入口或运行方式变化时，同轮更新本说明、受影响 L1/L2、父目录导航和 PROJECT_CONTEXT。新建运行产物目录按身份/用途命名，不为每个缓存或 run 递归建文档。
