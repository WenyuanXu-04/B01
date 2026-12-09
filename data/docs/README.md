# data 目录说明

管理赛方原始输入、未来派生数据和划分清单。

**实际交付状态：两批原始输入已接收；processed/splits 预留。业务读取代码位于 src/b01/data，不能混淆。**

## 先读什么

- [根开发规范](../../AGENTS.md)；[统一进度与待办](../../docs/PROJECT_CONTEXT.md)。
- [L1 需求、验收与追溯](L1-requirements.md)；[L2 架构与边界](L2-architecture.md)。
- 本模块拥有需求：REQ-05, REQ-06。跨模块需求引用原编号，不重复声明。

## 输入、输出与联动

- 输入：赛方发布包及其说明。
- 输出：只读输入资产、未来派生数据与划分身份。

| 对接目录 | 对方职责 |
| --- | --- |
| [src/b01/data](../../src/b01/data/docs/README.md) | 将发布包转换为保留精度、缺失与来源的统一内部对象，并做只读校验。 |
| [scripts](../../scripts/docs/README.md) | 提供当前可运行的检查、下载和最小模型实验入口。 |
| [experiments](../../experiments/docs/README.md) | 保存实验配置、方案摘要和证据引用，支撑可复现比较。 |
| [outputs](../../outputs/docs/README.md) | 保存检查报告、图表、向量及实际运行证据。 |

## 子目录与文件逐项说明

| 相对本目录的位置 | 用途与实际状态 |
| --- | --- |
| `raw/stage1` | 第一批无标签测试发布包，用于熟悉任务；包含 task1、task2 与随包说明。 |
| `raw/stage2` | 第二批无标签测试发布包，用于 A 榜；与 stage1 独立命名空间。 |
| `raw/stage1/task1` | 01_segment_questions.jsonl、02_region_questions.jsonl：分段与区域问题。 |
| `raw/stage1/task2` | 01_retrieval_questions.jsonl、02_tracks.csv：检索问题与航迹库。 |
| `raw/stage2/task1` | 同类问题文件，但规模和发布时间/单位约定按本批说明读取。 |
| `raw/stage2/task2` | 同类检索文件；不能与 stage1 同号航迹混为一条。 |
| `processed` | 占位：未来可再生成的派生表示。 |
| `splits` | 占位：未来合法训练/验证划分；不能将测试数据直接改成训练集。 |
| `external/globe_history` | P30 外部公开归档切片（adsb.lol，ODbL 1.0）：单日 `.aa`/`.ab` 原始 tar 与抽样前缀；被 `.gitignore` 忽略，不入库、不分发。 |
| `docs/` | 本说明及 L1/L2；文档容器不继续创建 docs/docs。 |
| `AGENTS.md` | 修改本目录前的阅读入口与变更规则。 |

## 如何运行或验收

从工程根目录按 [根 README 的快速上手](../../README.md) 执行。已实现的命令和输入/输出以对应入口说明为准；本目录为空或只管理资产时没有独立启动命令。

不要对占位文件执行后仅凭退出码认定功能成功。运行证据和限制见本模块 L1；官方赛题答案、训练结果、容器和完整任务链尚未因本说明而实现。

## 维护

职责、输入输出、子目录、代码入口或运行方式变化时，同轮更新本说明、受影响 L1/L2、父目录导航和 PROJECT_CONTEXT。新建运行产物目录按身份/用途命名，不为每个缓存或 run 递归建文档。
