# src/b01/data 目录说明

将发布包转换为保留精度、缺失与来源的统一内部对象，并做只读校验。

**实际交付状态：schemas/readers/validation 已实现并在两端验证；splits 为空。**

## 先读什么

- [根开发规范](../../../../AGENTS.md)；[统一进度与待办](../../../../docs/PROJECT_CONTEXT.md)。
- [L1 需求、验收与追溯](L1-requirements.md)；[L2 架构与边界](L2-architecture.md)。
- 本模块拥有需求：REQ-25, REQ-26, REQ-27。跨模块需求引用原编号，不重复声明。

## 输入、输出与联动

- 输入：按 stage 隔离的 JSONL、CSV 和随包说明。
- 输出：有身份的题目/航迹/区域对象及诊断报告。

| 对接目录 | 对方职责 |
| --- | --- |
| [data](../../../../data/docs/README.md) | 管理赛方原始输入、未来派生数据和划分清单。 |
| [scripts](../../../../scripts/docs/README.md) | 提供当前可运行的检查、下载和最小模型实验入口。 |
| [src/b01/tools](../../tools/docs/README.md) | 承担可追溯的确定性时间与几何计算，保留未确定边界和冲突。 |
| [src/b01/representations](../../representations/docs/README.md) | 探索将航迹事实转换为模型可用表示，保持原始数值权威性。 |
| [src/b01/tasks](../../tasks/docs/README.md) | 规划三个正式赛题的求解流程。 |
| [src/b01/retrieval](../../retrieval/docs/README.md) | 规划航迹库索引与查询排序，服务任务二。 |
| [tests](../../../../tests/docs/README.md) | 保存独立合成验收与回归测试，不读取官方答案造标签。 |

## 子目录与文件逐项说明

| 相对本目录的位置 | 用途与实际状态 |
| --- | --- |
| [schemas.py](../schemas.py) | 已实现：不可变批次、来源、观测、航迹、区域和题目结构；提供缺失掩码与稳定排序视图。 |
| [readers.py](../readers.py) | 已实现：严格解析 JSONL/CSV、字段别名、原始数值和 UTC；计算发布指纹，拒绝冲突键和非连续航迹分组。 |
| [validation.py](../validation.py) | 已实现：聚合质量诊断、重复/冲突/倒序与缺失统计，检查源文件未变并写报告。 |
| [splits.py](../splits.py) | 空占位：未建立训练/验证划分。 |
| [__init__.py](../__init__.py) | 包标记。 |
| `docs/` | 本说明及 L1/L2；文档容器不继续创建 docs/docs。 |
| `AGENTS.md` | 修改本目录前的阅读入口与变更规则。 |

## 现有代码入口索引

以下是源码导航，名称存在不表示已经接入正式任务管线。

| 位置 / 名称 | 作用 |
| --- | --- |
| [readers.py](../readers.py) / `DataFormatError` | Identify invalid input and its source location. |
| [readers.py](../readers.py) / `read_manifest` | Hash task inputs and release notes; exclude generated artifacts. |
| [readers.py](../readers.py) / `make_context` | Bind identifiers to content and an explicit published unit convention. |
| [readers.py](../readers.py) / `iter_questions` | Yield strict task inputs with original file and JSONL line numbers. |
| [readers.py](../readers.py) / `iter_csv_tracks` | Stream contiguous ID groups, rejecting reappearing IDs instead of splitting. |
| [schemas.py](../schemas.py) / `DatasetContext` | Namespace identifiers by release and source-content version. |
| [schemas.py](../schemas.py) / `SourceLocation` | Locate a record in a source file; lines are one-based. |
| [schemas.py](../schemas.py) / `Observation` | Keep exact values, absence, original order and optional raw timestamp. |
| [schemas.py](../schemas.py) / `Trajectory` | Retain source order, exposing stable chronological order separately. |
| [schemas.py](../schemas.py) / `Region` | Preserve polygon input order and its original coordinate field. |
| [schemas.py](../schemas.py) / `Question` | Represent a question without loading its possible answer value. |
| [validation.py](../validation.py) / `Diagnostics` | Count all issues and bound examples per issue to keep reports small. |
| [validation.py](../validation.py) / `TrajectoryStats` | Accumulate structural and numerical quality facts in one pass. |
| [validation.py](../validation.py) / `validate_question` | Check polygon representation and duplicate region identities. |
| [validation.py](../validation.py) / `validate_trajectory` | Return quality statistics and diagnostics for a single trajectory. |
| [validation.py](../validation.py) / `inspect_stage` | Read every input and hash before/after to detect concurrent source changes. |
| [validation.py](../validation.py) / `main` | Write an input-quality report; exit 1 on validation errors, 2 on read failure. |

## 如何运行或验收

从工程根目录按 [根 README 的快速上手](../../../../README.md) 执行。已实现的命令和输入/输出以对应入口说明为准；本目录为空或只管理资产时没有独立启动命令。

不要对占位文件执行后仅凭退出码认定功能成功。运行证据和限制见本模块 L1；官方赛题答案、训练结果、容器和完整任务链尚未因本说明而实现。

## 维护

职责、输入输出、子目录、代码入口或运行方式变化时，同轮更新本说明、受影响 L1/L2、父目录导航和 PROJECT_CONTEXT。新建运行产物目录按身份/用途命名，不为每个缓存或 run 递归建文档。
