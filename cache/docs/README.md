# cache 目录说明

保存可再生成的派生缓存，避免重复准备；不保存唯一原始数据。

**实际交付状态：任务二向量缓存支持按批续跑，已通过本地合成验收。**

## 先读什么

- [根开发规范](../../AGENTS.md)；[统一进度与待办](../../docs/PROJECT_CONTEXT.md)。
- [L1 需求、验收与追溯](L1-requirements.md)；[L2 架构与边界](L2-architecture.md)。
- 本模块拥有需求：REQ-01, REQ-02。跨模块需求引用原编号，不重复声明。

## 输入、输出与联动

- 输入：输入数据/模型/配置的版本身份与计算产物。
- 输出：可安全判定命中或失效的缓存。

| 对接目录 | 对方职责 |
| --- | --- |
| [data](../../data/docs/README.md) | 管理赛方原始输入、未来派生数据和划分清单。 |
| [models](../../models/docs/README.md) | 管理开放权重和模型配套文件，区别于 src/b01/models 的适配代码。 |
| [configs](../../configs/docs/README.md) | 保存实验配置和官方模型文件身份清单。 |
| [scripts](../../scripts/docs/README.md) | 提供当前可运行的检查、下载和最小模型实验入口。 |
| [outputs](../../outputs/docs/README.md) | 保存检查报告、图表、向量及实际运行证据。 |

## 子目录与文件逐项说明

| 相对本目录的位置 | 用途与实际状态 |
| --- | --- |
| `.` | 供调用方保存可再生成的 SQLite 向量库及数据库临时文件；源码位于 [检索模块](../../src/b01/retrieval/docs/README.md)。 |
| `docs/` | 本说明及 L1/L2；文档容器不继续创建 docs/docs。 |
| `AGENTS.md` | 修改本目录前的阅读入口与变更规则。 |

## 如何运行或验收

从工程根目录执行 `python -m unittest tests.test_embedding_cache tests.test_task2 -v`。缓存路径由调用方指定，建议使用原始包之外的独立运行目录。

## 维护

职责、输入输出、子目录、代码入口或运行方式变化时，同轮更新本说明、受影响 L1/L2、父目录导航和 PROJECT_CONTEXT。新建运行产物目录按身份/用途命名，不为每个缓存或 run 递归建文档。
