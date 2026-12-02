# src/b01/tasks 目录说明

规划三个正式赛题的求解流程。

**实际交付状态：任务二预计算向量入口已通过合成端到端测试。真实模型编码、区域约束、任务一和任务三待接入。**

## 先读什么

- [根开发规范](../../../../AGENTS.md)；[统一进度与待办](../../../../docs/PROJECT_CONTEXT.md)。
- [L1 需求、验收与追溯](L1-requirements.md)；[L2 架构与边界](L2-architecture.md)。
- 本模块拥有需求：REQ-39, REQ-40。跨模块需求引用原编号，不重复声明。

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
| [task1.py](../task1.py) | 空占位：分段运动/区域关系单选问答。 |
| [task2.py](../task2.py) | 核验发布包与预计算向量身份，逐题排序并写出任务二实验结果及摘要。 |
| [task3.py](../task3.py) | 空占位：航迹与候选文本的联合研判。 |
| [__init__.py](../__init__.py) | 包标记。 |
| `docs/` | 本说明及 L1/L2；文档容器不继续创建 docs/docs。 |
| `AGENTS.md` | 修改本目录前的阅读入口与变更规则。 |

## 如何运行或验收

在工程根目录运行 `python -m unittest tests.test_task2 -v` 可复现合成测试。安装项目或把 `src` 加入 `PYTHONPATH` 后，命令入口如下。

```text
python -m b01.tasks.task2 --stage-root PATH_TO_STAGE --stage stage1 --vectors PATH_TO_BUNDLE --output-dir outputs/task2_local
```

向量包使用 UTF-8 JSON。顶层包含 `schema_version`（整数 1）、`identity`、`tracks` 和 `queries`。身份包含 `stage`、`dataset_version`（数据检查输出的版本）、`model_id`、`model_revision`、`representation_id`、`vector_dimension`。两个向量对象分别用航迹编号和题目编号映射到数值数组。入口要求完整覆盖同批次航迹库和任务二题目。

包含区域的输入默认报错。仅在运行无区域约束的对照实验时加 `--ignore-regions`，运行摘要会记录忽略数量。输出目录必须是原始包外的新目录，生成一份任务二 JSONL 和带 SHA-256 的旁路清单。初赛提交仍需任务一结果。

## 维护

职责、输入输出、子目录、代码入口或运行方式变化时，同轮更新本说明、受影响 L1/L2、父目录导航和 PROJECT_CONTEXT。新建运行产物目录按身份/用途命名，不为每个缓存或 run 递归建文档。
