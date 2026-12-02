# src/b01/models 目录说明

规划模型协议、构建与中枢客户端；权重资产在根 models 或服务器 data 目录。

**当前交付：任务一聊天客户端已有本地协议、校验和故障测试，统一编码接口与模型构建仍预留。**

## 先读什么

- [根开发规范](../../../../AGENTS.md)；[统一进度与待办](../../../../docs/PROJECT_CONTEXT.md)。
- [L1 需求、验收与追溯](L1-requirements.md)；[L2 架构与边界](L2-architecture.md)。
- 本模块拥有需求：REQ-33, REQ-34, REQ-51。跨模块需求引用原编号，不重复声明。

## 输入、输出与联动

- 输入：已核验模型资产、表示和运行配置。
- 输出：未来统一编码/推理结果及模型身份。

| 对接目录 | 对方职责 |
| --- | --- |
| [models](../../../../models/docs/README.md) | 管理开放权重和模型配套文件，区别于 src/b01/models 的适配代码。 |
| [configs](../../../../configs/docs/README.md) | 保存实验配置和官方模型文件身份清单。 |
| [scripts](../../../../scripts/docs/README.md) | 提供当前可运行的检查、下载和最小模型实验入口。 |
| [src/b01/representations](../../representations/docs/README.md) | 探索将航迹事实转换为模型可用表示，保持原始数值权威性。 |
| [src/b01/tasks](../../tasks/docs/README.md) | 规划三个正式赛题的求解流程。 |
| [src/b01/models/adapters](../adapters/docs/README.md) | 预留具体预训练模型与统一业务协议之间的适配边界。 |

## 子目录与文件逐项说明

| 相对本目录的位置 | 用途与实际状态 |
| --- | --- |
| [interfaces.py](../interfaces.py) | 空占位：未来统一模型接口。 |
| [factory.py](../factory.py) | 空占位：未来模型构建和资源生命周期。 |
| [llm_client.py](../llm_client.py) | 从进程环境读取中枢配置。兼容 chat.completions，带超时、并发限制、重试和严格选择校验。 |
| `adapters` | 空包：未来具体模型适配。 |
| [__init__.py](../__init__.py) | 包标记。 |
| `docs/` | 本说明及 L1/L2；文档容器不继续创建 docs/docs。 |
| `AGENTS.md` | 修改本目录前的阅读入口与变更规则。 |

独立子模块入口：[adapters](../adapters/docs/README.md)。

## 如何运行或验收

从工程根目录按 [根 README 的快速上手](../../../../README.md) 执行。已实现的命令和输入/输出以对应入口说明为准；本目录为空或只管理资产时没有独立启动命令。

任务一通过 [包入口](../../tasks/docs/README.md#任务一聊天入口) 使用客户端。`LLM_MODEL` 使用服务实际发布的名称，`LLM_BASE_URL` 使用兼容基址，例如 `http://host:8000/v1`，`LLM_API_KEY` 可为空以支持无鉴权的本地服务。默认每次网络 I/O 超时 30 秒，最多尝试 3 次，同时最多 4 个请求。连接类错误、408、429、5xx 或短暂响应格式错误会按策略重试。鉴权、端点、TLS 等错误直接报出类别。

Qwen3 请求通过聊天模板参数关闭思考。成功回应须为含 `choice` 和 `reason` 的 JSON，其中 `choice` 为单个大写字母 A–D，理由去除首尾空白后最多 80 字。理由超长或生成截断时，可在预算内用更短的提示重试。客户端累计服务为各次尝试返回的 token 用量。

不要对占位文件执行后仅凭退出码认定功能成功。运行证据和限制见本模块 L1；官方赛题答案、训练结果、容器和完整任务链尚未因本说明而实现。

## 维护

职责、输入输出、子目录、代码入口或运行方式变化时，同轮更新本说明、受影响 L1/L2、父目录导航和 PROJECT_CONTEXT。新建运行产物目录按身份/用途命名，不为每个缓存或 run 递归建文档。
