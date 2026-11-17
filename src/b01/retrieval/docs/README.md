# src/b01/retrieval 目录说明

规划航迹库索引与查询排序，服务任务二。

**实际交付状态：代码为空占位；下列需求与架构为 DRAFT，不能宣称已实现。**

## 先读什么

- [根开发规范](../../../../AGENTS.md)；[统一进度与待办](../../../../docs/PROJECT_CONTEXT.md)。
- [L1 需求、验收与追溯](L1-requirements.md)；[L2 架构与边界](L2-architecture.md)。
- 本模块拥有需求：REQ-37, REQ-38。跨模块需求引用原编号，不重复声明。

## 输入、输出与联动

- 输入：有版本的航迹表示、查询表示和必要精确事实。
- 输出：候选航迹及相关性顺序。

| 对接目录 | 对方职责 |
| --- | --- |
| [src/b01/data](../../data/docs/README.md) | 将发布包转换为保留精度、缺失与来源的统一内部对象，并做只读校验。 |
| [src/b01/representations](../../representations/docs/README.md) | 探索将航迹事实转换为模型可用表示，保持原始数值权威性。 |
| [src/b01/models](../../models/docs/README.md) | 规划模型协议、构建与中枢客户端；权重资产在根 models 或服务器 data 目录。 |
| [src/b01/tasks](../../tasks/docs/README.md) | 规划三个正式赛题的求解流程。 |
| [src/b01/evaluation](../../evaluation/docs/README.md) | 规划严格按官方口径计算指标的评估边界。 |
| [src/b01/submission](../../submission/docs/README.md) | 规划任务结果校验和正式 JSONL 提交生成。 |

## 子目录与文件逐项说明

| 相对本目录的位置 | 用途与实际状态 |
| --- | --- |
| [index.py](../index.py) | 空占位：未来按数据/模型版本隔离的索引。 |
| [ranking.py](../ranking.py) | 空占位：未来候选排序与结果约束。 |
| [__init__.py](../__init__.py) | 包标记。 |
| `docs/` | 本说明及 L1/L2；文档容器不继续创建 docs/docs。 |
| `AGENTS.md` | 修改本目录前的阅读入口与变更规则。 |

## 如何运行或验收

从工程根目录按 [根 README 的快速上手](../../../../README.md) 执行。已实现的命令和输入/输出以对应入口说明为准；本目录为空或只管理资产时没有独立启动命令。

不要对占位文件执行后仅凭退出码认定功能成功。运行证据和限制见本模块 L1；官方赛题答案、训练结果、容器和完整任务链尚未因本说明而实现。

## 维护

职责、输入输出、子目录、代码入口或运行方式变化时，同轮更新本说明、受影响 L1/L2、父目录导航和 PROJECT_CONTEXT。新建运行产物目录按身份/用途命名，不为每个缓存或 run 递归建文档。
