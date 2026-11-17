# src：L1 需求

本文件负责 What / Why、验收和追溯；架构见 [L2](L2-architecture.md)，操作与文件说明见 [README](README.md)。

职责：组织 B01 源码包，规定数据、工具、模型和任务的分层。

当前交付：部分底层已实现；统一业务入口和完整任务链尚未实现。

需求状态与实现状态分别记录。ACTIVE 不等于已实现；DRAFT 为待确认方向。官方事实以根规则核对表和任务书为准。

## @req REQ-17 业务能力应分层复用而非入口复制

- 需求状态：ACTIVE。
- 功能：业务能力应分层复用而非入口复制。
- 原因：避免批处理、演示与提交出现多套求解逻辑。
- 验收条件：公共数据和精确工具可独立验证；未来任务入口复用相同实现。
- 错误语义：未实现能力不能被空入口宣称成功。
- 对外状态：底层可用/业务链未就绪。
- 验收测试定义 TC-17：正常场景检查上述验收条件；异常场景检查上述错误语义。可执行测试覆盖与实际执行范围见下表，不因存在测试定义就认定通过。

## @req REQ-18 跨模块边界应保留输入身份和不确定性

- 需求状态：ACTIVE。
- 功能：跨模块边界应保留输入身份和不确定性。
- 原因：防止精度、缺失和来源在流转中丢失。
- 验收条件：下游可追溯批次和源位置，未知事实不强制转成确定判断。
- 错误语义：身份或必要输入不足时报告不可用。
- 对外状态：有效/部分未知/无效。
- 验收测试定义 TC-18：正常场景检查上述验收条件；异常场景检查上述错误语义。可执行测试覆盖与实际执行范围见下表，不因存在测试定义就认定通过。

## 需求—测试—实现追溯矩阵

| 需求 | 状态 | 实现定位与交付 | 验收标识 / 可执行测试 | 已有证据与验证范围 |
| --- | --- | --- | --- | --- |
| REQ-17 | ACTIVE | [src/b01/data/readers.py](../b01/data/readers.py)、[src/b01/tools/temporal.py](../b01/tools/temporal.py)、[src/b01/tools/geometry.py](../b01/tools/geometry.py) | TC-17；[tests/test_data_contract.py](../../tests/test_data_contract.py)、[tests/test_geometry.py](../../tests/test_geometry.py) | 底层合成测试已通过；完整任务集成未实现 |
| REQ-18 | ACTIVE | [src/b01/data/schemas.py](../b01/data/schemas.py)、[src/b01/tools/geometry.py](../b01/tools/geometry.py) | TC-18；[tests/test_data_contract.py](../../tests/test_data_contract.py)、[tests/test_geometry.py](../../tests/test_geometry.py) | 现有数据/工具验证通过；未来模型/任务接口尚未验收 |

## 迁移与维护边界

- 这是对已有工程的补建契约。既有实现和测试尚未全面带 @req 注释；本轮保持源码不变，后续修改对应文件时补齐，不能宣称注释覆盖完成。
- 空文件的路径可用作计划定位，但不是实现证据；未执行、部分通过与完整通过分别记录。
- 历史运行原始证据部分位于 Git 忽略的 outputs；同学拿到纯源码后需按根 README 复现，不能假定证据包随仓库存在。
- 未来需求废弃时保留本条及矩阵，标记 DEPRECATED、原因、替代需求和共享影响；不复用编号。
