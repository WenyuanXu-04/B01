# src/b01：L2 架构

本文件只描述粗粒度 How；需求见 [L1](L1-requirements.md)，具体文件和命令见 [README](README.md)。

## 职责与当前边界

定义业务包的分层与未来统一入口。

数据/工具/图表已有实现；cli、pipeline、settings 仍为空。

## 上下游与数据边界

| 边界 | 内容 |
| --- | --- |
| 输入 | 入口传入的任务数据与运行身份 |
| 输出 | 底层事实、表示或未来统一任务结果 |
| 写入所有权 | 本模块只拥有其明确输出；原始发布包、他人资源与共享配置不因可见而成为可写资产。 |

关联边界：[scripts](../../../scripts/docs/README.md)、[src/b01/data](../data/docs/README.md)、[src/b01/tools](../tools/docs/README.md)、[src/b01/representations](../representations/docs/README.md)、[src/b01/models](../models/docs/README.md)、[src/b01/tasks](../tasks/docs/README.md)、[src/b01/retrieval](../retrieval/docs/README.md)、[src/b01/submission](../submission/docs/README.md)。

## 组合、并发与通信

包内数据层先产生有身份的输入，精确工具生成事实，表示层供给模型，未来任务层与检索层形成正式结果，再交由提交层。当前实际组合发生在脚本层；统一管线、配置装配与中枢编排不能画成已实现。

## 状态与恢复

已读入 → 底层已验证 → 实验表示可用；统一任务成功与提交成功状态仍待定义及实现。

恢复必须保留输入身份和失败证据，不允许静默伪造结果；尚未实现的重试、服务或并发策略不视为当前能力。

## 设计决策

- 将可用事实、实验表示和未来语义能力分开记录，避免一个局部成功扩展成整条业务链已验证。
- 以显式上下游边界减少重复实现，需求、架构、实现分别维护；未来边界变化先更新受影响 L1/L2。
- 运行参数留在配置/运行快照，接口、算法和具体执行步骤留在源码及注释，不在本层复制。
