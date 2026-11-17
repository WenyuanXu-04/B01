# configs 目录说明

保存实验配置和官方模型文件身份清单。

**实际交付状态：模型文件清单已用于下载/加载校验；三个 YAML 仅注释占位，未被运行入口读取。**

## 先读什么

- [根开发规范](../../AGENTS.md)；[统一进度与待办](../../docs/PROJECT_CONTEXT.md)。
- [L1 需求、验收与追溯](L1-requirements.md)；[L2 架构与边界](L2-architecture.md)。
- 本模块拥有需求：REQ-03, REQ-04。跨模块需求引用原编号，不重复声明。

## 输入、输出与联动

- 输入：用户确认的实验配置、官方发布元数据。
- 输出：固定的模型文件版本/摘要与未来运行配置。

| 对接目录 | 对方职责 |
| --- | --- |
| [scripts](../../scripts/docs/README.md) | 提供当前可运行的检查、下载和最小模型实验入口。 |
| [models](../../models/docs/README.md) | 管理开放权重和模型配套文件，区别于 src/b01/models 的适配代码。 |
| [src/b01/models](../../src/b01/models/docs/README.md) | 规划模型协议、构建与中枢客户端；权重资产在根 models 或服务器 data 目录。 |
| [experiments](../../experiments/docs/README.md) | 保存实验配置、方案摘要和证据引用，支撑可复现比较。 |

## 子目录与文件逐项说明

| 相对本目录的位置 | 用途与实际状态 |
| --- | --- |
| [embedding_model_manifest.json](../embedding_model_manifest.json) | 已使用：固定官方模型每个文件的版本、长度和摘要；不是权重本身。 |
| [baseline.yaml](../baseline.yaml) | 占位：未来基线配置。 |
| [inference.yaml](../inference.yaml) | 占位：未来推理配置。 |
| [train.yaml](../train.yaml) | 占位：未来训练配置。 |
| `docs/` | 本说明及 L1/L2；文档容器不继续创建 docs/docs。 |
| `AGENTS.md` | 修改本目录前的阅读入口与变更规则。 |

## 如何运行或验收

从工程根目录按 [根 README 的快速上手](../../README.md) 执行。已实现的命令和输入/输出以对应入口说明为准；本目录为空或只管理资产时没有独立启动命令。

不要对占位文件执行后仅凭退出码认定功能成功。运行证据和限制见本模块 L1；官方赛题答案、训练结果、容器和完整任务链尚未因本说明而实现。

## 维护

职责、输入输出、子目录、代码入口或运行方式变化时，同轮更新本说明、受影响 L1/L2、父目录导航和 PROJECT_CONTEXT。新建运行产物目录按身份/用途命名，不为每个缓存或 run 递归建文档。
