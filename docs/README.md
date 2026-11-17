# 文档导航

本目录保存官方材料、规则核对、架构导航和唯一项目进度，不是运行时业务模块。不创建 docs/docs，不在这里重复系统级 L1/L2。

## 工程阅读顺序

1. [根 README：目标、输入输出、当前链路与快速上手](../README.md)。
2. [根 AGENTS：开发规则](../AGENTS.md) 和 [PROJECT_CONTEXT：进度/决策/待办](PROJECT_CONTEXT.md)。
3. 本页模块索引中的 README → L1/追溯 → L2，再阅读实现。

## 本目录文件与证据

| 文档 | 负责内容 |
| --- | --- |
| [competition/官方任务书](competition/B01多模态数据语义理解-赛题任务详情.pdf) | 赛题唯一规则依据；这里不修改原文件。 |
| [rules_checklist.md](rules_checklist.md) | 官方条款位置、发布差异与待澄清问题。 |
| [PROJECT_CONTEXT.md](PROJECT_CONTEXT.md) | 唯一当前进度、已确认决策与改动记录；不另外建待办或 progress 文档。 |
| [architecture.md](architecture.md) | 项目级分层导航；具体契约归模块 L1/L2。 |
| [model_registry.md](model_registry.md) | 候选模型来源、许可、规模与验证状态。 |
| [data_audit.md](data_audit.md) | 两批原始包的质量和字段核查。 |
| [data_layer_validation.md](data_layer_validation.md) | 已实现数据层的两端验证摘要。 |
| [spacetime_tools.md](spacetime_tools.md) | 精确时间/几何工具当前接口与限制。 |
| [embedding_smoke.md](embedding_smoke.md) | 首次模型编码运行命令、结果与边界。 |

## 模块文档索引

每一行都有 README、L1、L2 和本目录 AGENTS 入口。原始数据/权重/缓存/运行子目录不递归生成功能文档。

| 目录 | 需求所有权 | 导览 | 需求/追溯 | 架构 |
| --- | --- | --- | --- | --- |
| `cache` | REQ-01, REQ-02 | [README](../cache/docs/README.md) | [L1](../cache/docs/L1-requirements.md) | [L2](../cache/docs/L2-architecture.md) |
| `configs` | REQ-03, REQ-04 | [README](../configs/docs/README.md) | [L1](../configs/docs/L1-requirements.md) | [L2](../configs/docs/L2-architecture.md) |
| `data` | REQ-05, REQ-06 | [README](../data/docs/README.md) | [L1](../data/docs/L1-requirements.md) | [L2](../data/docs/L2-architecture.md) |
| `demo` | REQ-07, REQ-08 | [README](../demo/docs/README.md) | [L1](../demo/docs/L1-requirements.md) | [L2](../demo/docs/L2-architecture.md) |
| `experiments` | REQ-09, REQ-10 | [README](../experiments/docs/README.md) | [L1](../experiments/docs/L1-requirements.md) | [L2](../experiments/docs/L2-architecture.md) |
| `models` | REQ-11, REQ-12 | [README](../models/docs/README.md) | [L1](../models/docs/L1-requirements.md) | [L2](../models/docs/L2-architecture.md) |
| `outputs` | REQ-13, REQ-14 | [README](../outputs/docs/README.md) | [L1](../outputs/docs/L1-requirements.md) | [L2](../outputs/docs/L2-architecture.md) |
| `scripts` | REQ-15, REQ-16 | [README](../scripts/docs/README.md) | [L1](../scripts/docs/L1-requirements.md) | [L2](../scripts/docs/L2-architecture.md) |
| `src` | REQ-17, REQ-18 | [README](../src/docs/README.md) | [L1](../src/docs/L1-requirements.md) | [L2](../src/docs/L2-architecture.md) |
| `tests` | REQ-19, REQ-20 | [README](../tests/docs/README.md) | [L1](../tests/docs/L1-requirements.md) | [L2](../tests/docs/L2-architecture.md) |
| `tmp` | REQ-21, REQ-22 | [README](../tmp/docs/README.md) | [L1](../tmp/docs/L1-requirements.md) | [L2](../tmp/docs/L2-architecture.md) |
| `src/b01` | REQ-23, REQ-24 | [README](../src/b01/docs/README.md) | [L1](../src/b01/docs/L1-requirements.md) | [L2](../src/b01/docs/L2-architecture.md) |
| `src/b01/data` | REQ-25, REQ-26, REQ-27 | [README](../src/b01/data/docs/README.md) | [L1](../src/b01/data/docs/L1-requirements.md) | [L2](../src/b01/data/docs/L2-architecture.md) |
| `src/b01/tools` | REQ-28, REQ-29, REQ-30 | [README](../src/b01/tools/docs/README.md) | [L1](../src/b01/tools/docs/L1-requirements.md) | [L2](../src/b01/tools/docs/L2-architecture.md) |
| `src/b01/representations` | REQ-31, REQ-32 | [README](../src/b01/representations/docs/README.md) | [L1](../src/b01/representations/docs/L1-requirements.md) | [L2](../src/b01/representations/docs/L2-architecture.md) |
| `src/b01/models` | REQ-33, REQ-34 | [README](../src/b01/models/docs/README.md) | [L1](../src/b01/models/docs/L1-requirements.md) | [L2](../src/b01/models/docs/L2-architecture.md) |
| `src/b01/models/adapters` | REQ-35, REQ-36 | [README](../src/b01/models/adapters/docs/README.md) | [L1](../src/b01/models/adapters/docs/L1-requirements.md) | [L2](../src/b01/models/adapters/docs/L2-architecture.md) |
| `src/b01/retrieval` | REQ-37, REQ-38 | [README](../src/b01/retrieval/docs/README.md) | [L1](../src/b01/retrieval/docs/L1-requirements.md) | [L2](../src/b01/retrieval/docs/L2-architecture.md) |
| `src/b01/tasks` | REQ-39, REQ-40 | [README](../src/b01/tasks/docs/README.md) | [L1](../src/b01/tasks/docs/L1-requirements.md) | [L2](../src/b01/tasks/docs/L2-architecture.md) |
| `src/b01/evaluation` | REQ-41, REQ-42 | [README](../src/b01/evaluation/docs/README.md) | [L1](../src/b01/evaluation/docs/L1-requirements.md) | [L2](../src/b01/evaluation/docs/L2-architecture.md) |
| `src/b01/submission` | REQ-43, REQ-44 | [README](../src/b01/submission/docs/README.md) | [L1](../src/b01/submission/docs/L1-requirements.md) | [L2](../src/b01/submission/docs/L2-architecture.md) |
| `src/b01/training` | REQ-45, REQ-46 | [README](../src/b01/training/docs/README.md) | [L1](../src/b01/training/docs/L1-requirements.md) | [L2](../src/b01/training/docs/L2-architecture.md) |
| `src/b01/agent` | REQ-47, REQ-48 | [README](../src/b01/agent/docs/README.md) | [L1](../src/b01/agent/docs/L1-requirements.md) | [L2](../src/b01/agent/docs/L2-architecture.md) |

## 维护边界

历史报告与忽略产物是证据，不替代当前需求和架构。开发修改后同步受影响模块及此索引，进度仍写 PROJECT_CONTEXT。新增文档的实测时刻使用实际 Asia/Shanghai 时间，不给历史事件补造时刻。
