# outputs：L1 需求

本文件负责 What / Why、验收和追溯；架构见 [L2](L2-architecture.md)，操作与文件说明见 [README](README.md)。

职责：保存检查报告、图表、向量及实际运行证据。

当前交付：已有数据检查、时空检查和最小 GPU 编码产物；大部分为本地忽略文件。

需求状态与实现状态分别记录。ACTIVE 不等于已实现；DRAFT 为待确认方向。官方事实以根规则核对表和任务书为准。

## @req REQ-13 运行证据须与实际输入和版本对应

- 需求状态：ACTIVE。
- 功能：运行证据须与实际输入和版本对应。
- 原因：使同学可判断哪些结论已验证。
- 验收条件：报告包含来源身份和结果状态，能定位原始运行证据。
- 错误语义：缺少报告不能认定运行已成功。
- 对外状态：已生成/部分生成/失败。
- 验收测试定义 TC-13：正常场景检查上述验收条件；异常场景检查上述错误语义。可执行测试覆盖与实际执行范围见下表，不因存在测试定义就认定通过。

## @req REQ-14 产物不得写入原始输入或包含凭据

- 需求状态：ACTIVE。
- 功能：产物不得写入原始输入或包含凭据。
- 原因：保护原始数据与协作安全。
- 验收条件：输出归属明确，原始数据指纹不变；文档/日志无凭据。
- 错误语义：非法输出位置拒绝，失败不能伪装完整报告。
- 对外状态：可用产物/拒绝写入/失败。
- 验收测试定义 TC-14：正常场景检查上述验收条件；异常场景检查上述错误语义。可执行测试覆盖与实际执行范围见下表，不因存在测试定义就认定通过。

## 需求—测试—实现追溯矩阵

| 需求 | 状态 | 实现定位与交付 | 验收标识 / 可执行测试 | 已有证据与验证范围 |
| --- | --- | --- | --- | --- |
| REQ-13 | ACTIVE | [scripts/inspect_data.py](../../scripts/inspect_data.py)、[scripts/check_spacetime.py](../../scripts/check_spacetime.py)、[scripts/smoke_embedding.py](../../scripts/smoke_embedding.py) | TC-13；[tests/test_data_contract.py](../../tests/test_data_contract.py) | docs/data_layer_validation.md、docs/spacetime_tools.md、docs/embedding_smoke.md：已回收多类证据 |
| REQ-14 | ACTIVE | [src/b01/data/validation.py](../../src/b01/data/validation.py)、[scripts/check_spacetime.py](../../scripts/check_spacetime.py)、[scripts/smoke_embedding.py](../../scripts/smoke_embedding.py) | TC-14；[tests/test_data_contract.py](../../tests/test_data_contract.py) | 数据契约输出路径测试及实际准备前后指纹检查通过；并非完整日志安全扫描 |

## 迁移与维护边界

- 这是对已有工程的补建契约。既有实现和测试尚未全面带 @req 注释；本轮保持源码不变，后续修改对应文件时补齐，不能宣称注释覆盖完成。
- 空文件的路径可用作计划定位，但不是实现证据；未执行、部分通过与完整通过分别记录。
- 历史运行原始证据部分位于 Git 忽略的 outputs；同学拿到纯源码后需按根 README 复现，不能假定证据包随仓库存在。
- 未来需求废弃时保留本条及矩阵，标记 DEPRECATED、原因、替代需求和共享影响；不复用编号。
