# src/b01 目录说明

定义业务包的分层与初赛统一入口。

**实际交付状态：P11 的 CLI 连接两项初赛任务、模型与事实降级，并校验统一输出。**

## 先读什么

- [根开发规范](../../../AGENTS.md)；[统一进度与待办](../../../docs/PROJECT_CONTEXT.md)。
- [L1 需求、验收与追溯](L1-requirements.md)；[L2 架构与边界](L2-architecture.md)。
- 本模块拥有需求：REQ-23, REQ-24。跨模块需求引用原编号，不重复声明。

## 输入、输出与联动

- 输入：入口传入的任务数据与运行身份。
- 输出：底层事实、表示和初赛统一 JSONL。

| 对接目录 | 对方职责 |
| --- | --- |
| [scripts](../../../scripts/docs/README.md) | 提供当前可运行的检查、下载和最小模型实验入口。 |
| [src/b01/data](../data/docs/README.md) | 将发布包转换为保留精度、缺失与来源的统一内部对象，并做只读校验。 |
| [src/b01/tools](../tools/docs/README.md) | 承担可追溯的确定性时间与几何计算，保留未确定边界和冲突。 |
| [src/b01/representations](../representations/docs/README.md) | 探索将航迹事实转换为模型可用表示，保持原始数值权威性。 |
| [src/b01/models](../models/docs/README.md) | 规划模型协议、构建与中枢客户端；权重资产在根 models 或服务器 data 目录。 |
| [src/b01/tasks](../tasks/docs/README.md) | 规划三个正式赛题的求解流程。 |
| [src/b01/retrieval](../retrieval/docs/README.md) | 规划航迹库索引与查询排序，服务任务二。 |
| [src/b01/submission](../submission/docs/README.md) | 规划任务结果校验和正式 JSONL 提交生成。 |

## 子目录与文件逐项说明

| 相对本目录的位置 | 用途与实际状态 |
| --- | --- |
| [__init__.py](../__init__.py) | 空包标记，不提供业务能力。 |
| [cli.py](../cli.py) | B 榜命令行，默认使用 `/input` 和 `/output`。 |
| [pipeline.py](../pipeline.py) | 从两项任务输入到模型、事实降级和提交校验的编排。 |
| [settings.py](../settings.py) | 空占位：未来配置装配。 |
| `data` | 已实现数据契约，splits 仍占位。 |
| `tools` | 时间/区域已实现，运动学仍占位。 |
| `representations` | 图表最小实验已实现，数值编码占位。 |
| `models` | 统一模型适配占位，当前真实编码直接在根 scripts 中。 |
| `tasks` | 任务二预计算向量实验入口已接通；任务一和任务三待实现。 |
| `retrieval` | 内存余弦索引、排序及可恢复向量缓存已通过合成验证。 |
| `evaluation` | 本地指标已实现；官方细则和统一评分入口待补。 |
| `submission` | 提交结构校验、写入和摘要已实现。 |
| `training` | 训练数据构建与训练器均占位。 |
| `agent` | MCP 与中枢编排均占位。 |
| `docs/` | 本说明及 L1/L2；文档容器不继续创建 docs/docs。 |
| `AGENTS.md` | 修改本目录前的阅读入口与变更规则。 |

独立子模块入口：[agent](../agent/docs/README.md)、[data](../data/docs/README.md)、[evaluation](../evaluation/docs/README.md)、[models](../models/docs/README.md)、[representations](../representations/docs/README.md)、[retrieval](../retrieval/docs/README.md)、[submission](../submission/docs/README.md)、[tasks](../tasks/docs/README.md)、[tools](../tools/docs/README.md)、[training](../training/docs/README.md)。

## 如何运行或验收

从工程根目录按 [根 README 的快速上手](../../../README.md) 执行。已实现的命令和输入/输出以对应入口说明为准；本目录为空或只管理资产时没有独立启动命令。

初赛容器的启动命令见 [根 README](../../../README.md#b-榜本地闭环)。运行摘要区分模型、网关异常、事实模式和预算降级，`--budget-seconds` 默认 600 秒。

## 维护

职责、输入输出、子目录、代码入口或运行方式变化时，同轮更新本说明、受影响 L1/L2、父目录导航和 PROJECT_CONTEXT。新建运行产物目录按身份/用途命名，不为每个缓存或 run 递归建文档。
