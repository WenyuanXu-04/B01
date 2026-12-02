# src/b01/submission 目录说明

校验并原子写入符合当前官方字段契约的 JSONL 提交文件，同时生成本地追溯清单。

**实际交付状态：任务一/二及任务三已公开 schema 的校验、完整样本覆盖检查、原子写入和追溯清单已实现；尚未接入正式任务求解器或统一 CLI。**

## 先读什么

- [根开发规范](../../../../AGENTS.md)；[统一进度与待办](../../../../docs/PROJECT_CONTEXT.md)。
- [L1 需求、验收与追溯](L1-requirements.md)；[L2 架构与边界](L2-architecture.md)。
- 本模块拥有需求：REQ-43, REQ-44。跨模块需求引用原编号，不重复声明。

## 输入、输出与联动

- 输入：任务求解结果、样本身份与官方输出约定。
- 输出：格式合规的提交结果或校验错误。

| 对接目录 | 对方职责 |
| --- | --- |
| [src/b01/tasks](../../tasks/docs/README.md) | 规划三个正式赛题的求解流程。 |
| [src/b01/retrieval](../../retrieval/docs/README.md) | 规划航迹库索引与查询排序，服务任务二。 |
| [src/b01/evaluation](../../evaluation/docs/README.md) | 规划严格按官方口径计算指标的评估边界。 |
| [scripts](../../../../scripts/docs/README.md) | 提供当前可运行的检查、下载和最小模型实验入口。 |
| [outputs](../../../../outputs/docs/README.md) | 保存检查报告、图表、向量及实际运行证据。 |

## 子目录与文件逐项说明

| 相对本目录的位置 | 用途与实际状态 |
| --- | --- |
| [validator.py](../validator.py) | 已实现：按样本规格校验顶层字段、结果类型、任务约束、完整覆盖和重复编号。 |
| [writer.py](../writer.py) | 已实现：验证后以 UTF-8/LF 原子写入 JSONL，并写出不混入正式 schema 的本地 manifest。 |
| [__init__.py](../__init__.py) | 包标记。 |
| `docs/` | 本说明及 L1/L2；文档容器不继续创建 docs/docs。 |
| `AGENTS.md` | 修改本目录前的阅读入口与变更规则。 |

## 如何运行或验收

从工程根目录执行 `python -m unittest tests.test_submission -v`。调用方先为每个样本构造 `SubmissionSampleSpec`，再调用 `validate_submission` 或 `write_submission`；写入器默认拒绝覆盖已有文件。

本模块不生成语义答案。任务二每题必须使用输入给定的 `top_k`；任务一可由调用方提供合法选项集合；任务三仅校验任务书已公开的结构。正式 `submission.jsonl` 只含官方字段，数据/模型/配置身份写入旁路 manifest。

## 维护

职责、输入输出、子目录、代码入口或运行方式变化时，同轮更新本说明、受影响 L1/L2、父目录导航和 PROJECT_CONTEXT。新建运行产物目录按身份/用途命名，不为每个缓存或 run 递归建文档。
