# src/b01/models 开发入口

规划模型协议、构建与中枢客户端；权重资产在根 models 或服务器 data 目录。

先读 [根 AGENTS.md](../../../AGENTS.md) 与 [PROJECT_CONTEXT](../../../docs/PROJECT_CONTEXT.md)，再完整读本目录 [README](docs/README.md)、[L1 与矩阵](docs/L1-requirements.md)、[L2](docs/L2-architecture.md)。跨模块同时读所有受影响入口。

本目录约束补充根规范，不放宽来源、数据只读、资源授权或验证边界。

- L1 定义需求、验收、错误与追溯；L2 定义粗粒度结构/通信/状态；L3 只在源码/测试/注释，不单建文档。
- 新增：L1 追加唯一 REQ → 更新 L2 → 实现 → 验证回填。删除：先 DEPRECATED → 更新关联 L2 → 删除对应实现/测试 → 保留历史。
- 修改：先判层级并更新受影响文档 → 实现 → 验证。Debug：读契约 → 定位修复 → 适当回归 → 必要文档 → 回填；改变契约时转修改流程。
- 根目录的改动授权边界同样适用；阅读文档不产生新的改动授权。
- 当前交付：任务一聊天客户端已通过本地协议测试，统一模型接口和构建仍待实现。
- 每次改动同步相关 README、L1/L2、追溯及 PROJECT_CONTEXT；纯文档工作不启动 GPU 或训练。
