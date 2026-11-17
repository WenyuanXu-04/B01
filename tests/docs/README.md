# tests 目录说明

保存独立合成验收与回归测试，不读取官方答案造标签。

**实际交付状态：数据契约与时空测试已实现；指标和提交测试为空。**

## 先读什么

- [根开发规范](../../AGENTS.md)；[统一进度与待办](../../docs/PROJECT_CONTEXT.md)。
- [L1 需求、验收与追溯](L1-requirements.md)；[L2 架构与边界](L2-architecture.md)。
- 本模块拥有需求：REQ-19, REQ-20。跨模块需求引用原编号，不重复声明。

## 输入、输出与联动

- 输入：独立合成输入和待验证的源码。
- 输出：测试成功/失败及可定位的断言证据。

| 对接目录 | 对方职责 |
| --- | --- |
| [src/b01/data](../../src/b01/data/docs/README.md) | 将发布包转换为保留精度、缺失与来源的统一内部对象，并做只读校验。 |
| [src/b01/tools](../../src/b01/tools/docs/README.md) | 承担可追溯的确定性时间与几何计算，保留未确定边界和冲突。 |
| [scripts](../../scripts/docs/README.md) | 提供当前可运行的检查、下载和最小模型实验入口。 |
| [outputs](../../outputs/docs/README.md) | 保存检查报告、图表、向量及实际运行证据。 |

## 子目录与文件逐项说明

| 相对本目录的位置 | 用途与实际状态 |
| --- | --- |
| [test_data_contract.py](../test_data_contract.py) | 已实现：精度、版本/来源、别名、缺失/重复/冲突、非法输入和输出保护等数据契约测试。 |
| [test_geometry.py](../test_geometry.py) | 已实现：精确时间窗、UTC、小数精度、简单多边形、边界及冲突观测事实测试。 |
| [test_metrics.py](../test_metrics.py) | 空占位：没有 Accuracy/Recall/nDCG 实现验收。 |
| [test_submission.py](../test_submission.py) | 空占位：没有正式提交生成/校验测试。 |
| `fixtures` | 预留静态合成样本；现有测试主要在临时目录自建数据。 |
| `docs/` | 本说明及 L1/L2；文档容器不继续创建 docs/docs。 |
| `AGENTS.md` | 修改本目录前的阅读入口与变更规则。 |

## 现有代码入口索引

以下是源码导航，名称存在不表示已经接入正式任务管线。

| 位置 / 名称 | 作用 |
| --- | --- |
| [test_data_contract.py](../test_data_contract.py) / `DataContractTests` | Exercise precision, provenance, malformed inputs and release isolation. |
| [test_geometry.py](../test_geometry.py) / `polygon` | Create independent synthetic geometry, never an official question. |
| [test_geometry.py](../test_geometry.py) / `point` | Create observed samples with explicit source rows and missing values. |
| [test_geometry.py](../test_geometry.py) / `trajectory` | Create an isolated synthetic track with a UTC start. |
| [test_geometry.py](../test_geometry.py) / `TemporalTests` | Check precision and explicit time semantics independent of local timezone. |
| [test_geometry.py](../test_geometry.py) / `GeometryTests` | Use analytical polygons, edge cases and metamorphic invariants. |

## 如何运行或验收

从工程根目录按 [根 README 的快速上手](../../README.md) 执行。已实现的命令和输入/输出以对应入口说明为准；本目录为空或只管理资产时没有独立启动命令。

不要对占位文件执行后仅凭退出码认定功能成功。运行证据和限制见本模块 L1；官方赛题答案、训练结果、容器和完整任务链尚未因本说明而实现。

## 维护

职责、输入输出、子目录、代码入口或运行方式变化时，同轮更新本说明、受影响 L1/L2、父目录导航和 PROJECT_CONTEXT。新建运行产物目录按身份/用途命名，不为每个缓存或 run 递归建文档。
