# 项目架构

## 当前阶段

已建立工程分层，数据结构、只读读取、质量校验、精确时间转换和区域观测工具已实现，inspect_data.py/check_spacetime.py 提供检查入口，使用 Python 3.12 标准库。最小图文 GPU 编码入口已通过服务器验证；正式任务求解、训练、提交生成和演示模块仍为占位；Dockerfile/run.sh 不具备评测运行能力。采用该工程分层不代表已确定模型架构。

## 职责与数据流

`src/b01/data` 统一官方输入与内部结构；`tools` 承担精确几何、时间和数值计算；`representations` 对比数值与图表表示；`models` 适配合规模型；`tasks` 组织三个任务；`retrieval` 管理索引与排序；`evaluation` 和 `submission` 分别负责指标与官方输出。

初赛预期链路：`/input → 读取校验 → 航迹表示与精确工具 → 任务一/二模型推理 → 结果校验 → /output/submission.jsonl`。

规则与工具不能替代模型的核心语义判断。任务间是否共享模型、是否采用图像表示及是否增加重排模型，均由后续实验决定。

`training`、`agent`、`demo` 已预留位置，分别用于后续训练、MCP 工具与智能体编排、本地演示。批量入口与演示应复用同一任务实现。

## 文件树

```text
B01/
├── AGENTS.md / README.md       全局规范与快速上手
├── configs/                   固定模型清单；其他运行配置预留
├── data/                      raw/stage1、raw/stage2；processed/splits 预留
├── scripts/                   当前检查、下载、最小编码入口
├── src/
│   ├── AGENTS.md / docs/       源码总体边界
│   └── b01/
│       ├── data/              读取、结构、质量校验
│       ├── tools/             精确时间/几何；运动学预留
│       ├── representations/   图表实验；数值编码预留
│       ├── models/adapters/   模型适配预留
│       ├── tasks/             正式三任务求解预留
│       ├── retrieval/         索引/排序预留
│       ├── submission/        输出校验/写入预留
│       ├── evaluation/        官方评分预留
│       ├── training/          训练预留
│       └── agent/             MCP/编排预留
├── tests/                     已有数据/时空合成测试，其他测试预留
├── models/、cache/            权重资产与可再生成缓存
├── outputs/、experiments/     运行证据与未来实验描述
├── demo/、tmp/                演示预留与工具暂存
└── docs/                      官方材料、统一进度及模块索引
```

除文档容器和隐藏/运行产物目录外，上述根目录及独立源码模块均有 `AGENTS.md` 和 `docs/{README.md,L1-requirements.md,L2-architecture.md}`。细化文件职责与现有代码入口见 [模块文档总索引](README.md)，当前已运行与未来链路图见 [根 README](../README.md)。这里不再复制每个模块的需求和架构契约。


## 数据和产物

`data/raw` 保留原始数据；`data/processed` 保存派生数据；`data/splits` 保存划分清单。根目录 `models` 保存权重，`src/b01/models` 保存模型适配代码。`cache` 保存可再生成缓存，`outputs` 保存输出，`experiments` 保存实验配置与摘要。大型数据、权重、缓存及运行输出不进入 Git；`.gitkeep` 仅用于保留目录。

## 实现顺序

先完成规则核对和真实数据检查，再实现最小数据流、模型推理及评估。确认服务器授权后检查环境并建立独立 Python 3.12 环境。训练、智能体和演示在基线验证后展开。


## 首个模型实验的增量入口

- `scripts/smoke_embedding.py`：最小输入准备/离线单设备编码，不是完整任务求解或提交入口。
- `scripts/download_embedding.py` 与 `configs/embedding_model_manifest.json`：从官方 ModelScope 按文件版本下载并校验完整 SHA-256；不调用在线推理。
- `src/b01/representations/charts.py`：三视图实验表示，原始数值不变，缺失曲线断开，显示坐标不能代替精确事实。
- `requirements-embedding.txt`：与标准库数据层隔离的可选模型依赖；完整环境版本另存实验 freeze。
- `docs/embedding_smoke.md`：运行流程、GPU 分配核查和当前验证范围。

任务一/二正式模型求解、训练、评测/提交和智能体仍需后续实现，不能将该实验入口称作完整基线系统。
