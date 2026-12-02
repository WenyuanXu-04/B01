# src/b01/tasks 目录说明

规划三个正式赛题的求解流程。

**当前交付：任务一的纯函数摘要、假模型全量续跑和真实端点 30 题格式已验证。任务二预计算向量入口通过合成测试，任务三待实现。**

## 先读什么

- [根开发规范](../../../../AGENTS.md)；[统一进度与待办](../../../../docs/PROJECT_CONTEXT.md)。
- [L1 需求、验收与追溯](L1-requirements.md)；[L2 架构与边界](L2-architecture.md)。
- 本模块拥有需求：REQ-39, REQ-40, REQ-52。跨模块需求引用原编号，不重复声明。

## 输入、输出与联动

- 输入：题目、航迹/航迹库、文本指令、必要区域或候选文本。
- 输出：任务一选项、任务二排序对象、任务三关联文本与研判依据。

| 对接目录 | 对方职责 |
| --- | --- |
| [src/b01/data](../../data/docs/README.md) | 将发布包转换为保留精度、缺失与来源的统一内部对象，并做只读校验。 |
| [src/b01/tools](../../tools/docs/README.md) | 承担可追溯的确定性时间与几何计算，保留未确定边界和冲突。 |
| [src/b01/models](../../models/docs/README.md) | 规划模型协议、构建与中枢客户端；权重资产在根 models 或服务器 data 目录。 |
| [src/b01/retrieval](../../retrieval/docs/README.md) | 规划航迹库索引与查询排序，服务任务二。 |
| [src/b01/submission](../../submission/docs/README.md) | 规划任务结果校验和正式 JSONL 提交生成。 |
| [demo](../../../../demo/docs/README.md) | 预留对外演示入口，未来复用正式任务能力。 |
| [src/b01/agent](../../agent/docs/README.md) | 预留智能体编排与专用工具协议边界。 |

## 子目录与文件逐项说明

| 相对本目录的位置 | 用途与实际状态 |
| --- | --- |
| [task1.py](../task1.py) | 分段和区域单选问答入口，支持假模型、并发、失败诊断和 SQLite 续跑。 |
| [task1_digest.py](../task1_digest.py) | 纯函数生成题干、数值证据、候选阶段及四个原始选项。 |
| [task2.py](../task2.py) | 核验发布包与预计算向量身份，逐题排序并写出任务二实验结果及摘要。 |
| [task3.py](../task3.py) | 空占位：航迹与候选文本的联合研判。 |
| [__init__.py](../__init__.py) | 包标记。 |
| `docs/` | 本说明及 L1/L2；文档容器不继续创建 docs/docs。 |
| `AGENTS.md` | 修改本目录前的阅读入口与变更规则。 |

## 如何运行或验收

### 任务一聊天入口

从工程根目录指定解包后的 stage2。第一次命令保存 73 条，第二次复用同一目录继续。假模型固定选 A，且每次进程注入一次可重试限流。

```powershell
$env:PYTHONPATH = 'src'
$release = 'PATH_TO_STAGE2'
python -B -m b01.tasks.task1 --stage-root $release --output-dir outputs/task1_mock --mock --max-new 73
python -B -m b01.tasks.task1 --stage-root $release --output-dir outputs/task1_mock --mock
```

真实端点就绪后，设置 `LLM_MODEL`、`LLM_BASE_URL`、`LLM_API_KEY`，使用新运行目录并省略 `--mock`。

少量真实样本联调用 [30 题分层入口](../../../../scripts/docs/README.md)，它复用本任务的摘要和模型客户端。联调产物留在本地供复核。

P4 逐选项提示使用 `--phase-evidence` 指向由同一发布包生成的 P2 输出目录。入口核对两份题目文件的摘要和逐题覆盖，检查点绑定证据文件指纹。每项保留原文、逐条核验状态和相应观测，模型返回单字母选项及 80 字以内理由。省略此参数可重用 P3 的平铺摘要入口。

P5 对超长题压缩重复断言字段和观测值，保留原选项与状态。若重试耗尽且首份结果可解析出单个合法选项，保留首份模型的选项和原始回应，任务一统计将其计为模型格式失败。首份结果无法解析出合法选项时，检查点保持部分完成。

P6 的实测结果满足采用条件，后续任务一运行使用 `--shuffle-options` 和 `--phase-evidence`。决策明细保留显示字母和映射，写入的选项恢复为原始字母。评估须使用新目录，基线文件可由 [配对统计入口](../../../../scripts/p6_task1_compare.py) 只读对照。

```powershell
$env:LLM_MODEL = '服务发布的模型名'
$env:LLM_BASE_URL = 'http://host:8000/v1'
$env:LLM_API_KEY = ''
$phaseEvidence = 'PATH_TO_P2_OUTPUT'
python -B -m b01.tasks.task1 --stage-root $release --phase-evidence $phaseEvidence --shuffle-options --attempts 2 --output-dir outputs/task1_live_permuted
```

`run_manifest.json` 记录检查点身份、覆盖、失败、重试和实际并发。结果全覆盖后写出任务一的 `submission.jsonl`、摘要清单与 `decisions.jsonl`。后者额外保存简短理由和每题摘要指纹。假模型的结果位于 `MOCK_ONLY_DO_NOT_UPLOAD`。正式初赛仍需任务一和任务二的完整结果。

### 任务二预计算向量入口

P5 的约束图召回、模型列表重排和 300 行合并见 [P5 入口说明](../../../../scripts/docs/README.md#p5-任务二与本地合并)。预计算向量入口可继续用于向量检索实验。

在工程根目录运行 `python -m unittest tests.test_task2 -v` 可复现合成测试。安装项目或把 `src` 加入 `PYTHONPATH` 后，命令入口如下。

```text
python -m b01.tasks.task2 --stage-root PATH_TO_STAGE --stage stage1 --vectors PATH_TO_BUNDLE --output-dir outputs/task2_local
```

向量包使用 UTF-8 JSON。顶层包含 `schema_version`（整数 1）、`identity`、`tracks` 和 `queries`。身份包含 `stage`、`dataset_version`（数据检查输出的版本）、`model_id`、`model_revision`、`representation_id`、`vector_dimension`。两个向量对象分别用航迹编号和题目编号映射到数值数组。入口要求完整覆盖同批次航迹库和任务二题目。

包含区域的输入默认报错。仅在运行无区域约束的对照实验时加 `--ignore-regions`，运行摘要会记录忽略数量。输出目录必须是原始包外的新目录，生成一份任务二 JSONL 和带 SHA-256 的旁路清单。初赛提交仍需任务一结果。

## 维护

职责、输入输出、子目录、代码入口或运行方式变化时，同轮更新本说明、受影响 L1/L2、父目录导航和 PROJECT_CONTEXT。新建运行产物目录按身份/用途命名，不为每个缓存或 run 递归建文档。
