# B01 航迹与文本语义理解工程

这是网信杯 B01 比赛的工程：让模型结合航空器的时间、经纬度、高度、速度等航迹观测与自然语言，回答运动/区域问题、检索符合描述的航迹，并在后续联合相关文本给出研判及依据。

**P8 A 榜结果的公开得分为 52.01，P16 为确认保留的 A 榜版本。** P19 在 Python 3.12 容器中验证 B 榜代码包的真实模型和自动降级路径。容器从原始输入重算两项任务，正式语义决策优先走已配置的中枢模型。降级路径用于模型服务故障时的结果连续性。

**P7 已校验置换版任务一与 P5 任务二的 300 行合并基线。** 逐选项核验默认启用置换。任务二单独完成 61 道覆盖补足题的连续事件复扫和 59 道软候选重排。 [P7 运行说明](scripts/docs/README.md#p7-连续阶段与软评分)

第一次接手建议按顺序阅读本页 → [开发规范](AGENTS.md) → [当前进度与待办](docs/PROJECT_CONTEXT.md) → [模块文档总索引](docs/README.md)。只想复现今晚工作，可直接看下方“快速上手”。

CPU 阶段实验见 [P0 格式与数据取证](docs/p0_findings.md)、[P1 插值与留出结果](docs/p1_findings.md) 和 [P2 阶段时间轴与召回诊断](docs/p2_findings.md)。

## 1. 我们究竟要做什么

| 比赛任务 | 输入 | 预期正式输出 | 工程当前状态 |
| --- | --- | --- | --- |
| 任务一：单模态航迹理解 | 单条航迹、含问题/选项的文本指令、必要区域 | 正确选项 | 逐选项证据、并发和断点续跑。stage2 全量 200 行本地校验通过 |
| 任务二：航迹与文本对齐检索 | 自然语言查询、可选区域、top_k、独立 CSV 航迹库 | 按相关性排序的航迹对象数组 | 排序与缓存已用合成向量验证；真实库批量编码、性能及语义效果未验证 |
| 任务三：联合研判 | 航迹、候选文本和指令 | 相关文本编号、研判结论与依据 | 仅保留架构位置，尚未实现 |

正式提交为 UTF-8 的 `submission.jsonl`，每行有“样本编号”和“结果”，各任务的结果类型不同。以上来自 [官方任务书](docs/competition/B01多模态数据语义理解-赛题任务详情.pdf)第 3、10、15–26 页；具体字段、发布包差异和待澄清条款见 [规则核对表](docs/rules_checklist.md)。初赛仅任务一、二计分，任务三用于后续阶段，不能按自己的想象补齐规则。

目前拿到的 stage1/stage2 都是无标签测试发布包，不是训练集。stage1 用于熟悉任务，stage2 用于 A 榜；不能人工补测试答案、把占位提交文件当真值或依据相似度宣称获得准确率。

## 2. 现在已经做了什么

| 能力 | 已有成果 | 还没有证明什么 |
| --- | --- | --- |
| 数据检查 | 只读解析两批 JSONL/CSV，保留数值精度、缺失、原行号、重复/冲突和批次身份 | 没有清洗出训练标签，也没有求解题目 |
| 精确时空工具 | UTC/相对时间、开闭窗、简单平面多边形、边界/同刻冲突事实 | 没有连续进入/离开或停留模型，也没有语义分类器 |
| 合成测试 | 数据、时空、本地指标、提交、检索和任务二入口共 97 项，本机通过；此前 90 项也在服务器通过 | 本周新增缓存测试只在本机验证 |
| 本地评测/提交 | Accuracy、可配置 Recall@k/nDCG@k、三任务公开 schema 校验、UTF-8 原子写入及身份 manifest | 官方未公布的检索指标细节仍待确认；没有合法真值时不产生分数 |
| 检索核心 | 绑定数据/模型/表示身份的余弦索引、候选约束、确定性 Top-K 和任务二结果数组，支持批次级向量缓存恢复 | 真实向量、全量性能和官方得分待验证 |
| 模型准备 | 核验官方 Qwen3-VL-Embedding-2B，固定文件版本/摘要，在独立环境下载校验 | 它仍是候选，未确定最终架构或训练方案 |
| 最小 GPU 编码 | 3 张图与 2 条通用文本生成 5×2048 向量；显存分配峰值约 4.06GiB | 只验证运行与成本，未验证航迹语义效果或官方检索指标；不是 24GB MIG 实测 |

本轮实测与证据见 [最小编码说明](docs/embedding_smoke.md)、[模型登记](docs/model_registry.md)。权重和原始数据没有随源代码一起进入版本管理。

## 3. 工程怎么工作，模块如何联动

### 已经可运行的链路

```mermaid
flowchart LR
    RAW[赛方 stage1/stage2 JSONL 与 CSV] --> DATA[只读读取与校验]
    DATA --> QUALITY[质量报告与来源指纹]
    DATA --> TOOLS[精确时间与区域观测工具]
    TOOLS --> FACT[合成与输入兼容性报告]
    DATA --> CHART[少量航迹三视图]
    CHART --> EMBED[脚本加载已核验本地 Embedding]
    TEXT[固定通用中英文描述] --> EMBED
    WEIGHT[官方权重与配套文件] --> EMBED
    EMBED --> RESULT[向量 / 相似度 / 显存耗时报告]
```

数据检查、时空检查及最小编码入口位于 `scripts/`，最小编码直接加载审阅后的官方模型帮助代码。

任务一用 `python -m b01.tasks.task1` 从包入口执行。假模型验收和真实端点配置见 [P3 接入报告](docs/p3_findings.md) 与 [任务一命令](src/b01/tasks/docs/README.md#任务一聊天入口)。

### 预期完整链路（仍需实现）

```mermaid
flowchart LR
    INPUT[官方题目与航迹库] --> PARSE[统一读取校验]
    PARSE --> REPRESENT[航迹表示]
    PARSE --> EXACT[精确事实工具]
    REPRESENT --> MODEL[合规模型适配]
    MODEL --> TASK[任务一 / 二 / 三求解]
    EXACT --> TASK
    MODEL --> SEARCH[任务二索引与排序]
    SEARCH --> TASK
    TASK --> SUBMIT[结果校验与 JSONL 写入]
    SUBMIT --> OUTPUT[submission.jsonl]
    TASK --> EVAL[有合法真值时评估]
    AGENT[可选中枢与 MCP 编排] -.未来对接.-> TASK
    DEMO[未来演示] -.复用.-> TASK
```

| 源码模块 | 上游 → 本模块 → 下游 | 当前落地情况 |
| --- | --- | --- |
| [data](src/b01/data/docs/README.md) | 发布包 → 统一题目/航迹/区域及诊断 → 工具、表示、任务 | 已实现；splits 空 |
| [tools](src/b01/tools/docs/README.md) | 精确观测/显式策略 → 时间与区域事实 → 检查入口、未来任务 | temporal/geometry 已实现；kinematics 空 |
| [representations](src/b01/representations/docs/README.md) | 航迹 → 图表或未来数值表示 → 模型 | 图表实验已实现；numeric 空 |
| [models](src/b01/models/docs/README.md) | 核验权重/表示/配置 → 统一模型结果 → 任务/检索 | 统一接口、工厂、客户端、adapters 均预留 |
| [retrieval](src/b01/retrieval/docs/README.md) | 航迹/查询表示与事实 → 候选排序 → 任务二 | 向量缓存、余弦索引及排序已实现；真实模型接入及语义实验待做 |
| [tasks](src/b01/tasks/docs/README.md) | 题目/事实/模型 → 各任务结果 → 提交/展示 | 任务二已用预计算合成向量跑通 CLI；真实编码与区域约束待接入，任务一/三仍占位 |
| [submission](src/b01/submission/docs/README.md) | 任务结果 → 格式与约束校验/写入 → 正式提交文件 | validator/writer 已实现；任务求解与统一 CLI 未接入 |
| [evaluation](src/b01/evaluation/docs/README.md) | 预测+合法真值 → 显式口径指标 → 实验比较 | metrics 已实现；runner 与官方未明确口径待补 |
| [training](src/b01/training/docs/README.md) | 合法训练集/模型/配置 → 适配权重 → 后续推理 | datasets/trainer 空 |
| [agent](src/b01/agent/docs/README.md) | 用户请求/模型/工具 → 编排 → 任务与演示 | MCP/编排均空 |

精确工具负责数值事实，模型负责核心语义判断。画图是候选输入表示，不是官方原始模态，也不能替代精确数值；共享编码器、是否微调、是否加入中枢或重排器都需后续实验决定。

## 4. 目录和根文件导览

| 根目录 | 放什么、与谁联动 | 说明入口 |
| --- | --- | --- |
| `configs/` | 模型文件身份清单已生效；基线/推理/训练 YAML 仅占位 | [README / L1 / L2](configs/docs/README.md) |
| `data/` | `raw/stage1`、`raw/stage2` 原始包；processed/splits 预留，供数据层读取 | [README / L1 / L2](data/docs/README.md) |
| `src/` | 唯一业务源码树；每个独立子模块有细化文档 | [源码总览](src/docs/README.md) |
| `scripts/` | 检查、固定模型下载、最小编码；环境检查/打包脚本仍空 | [逐脚本说明](scripts/docs/README.md) |
| `tests/` | 独立合成测试；覆盖数据、时空、本地指标、提交和检索核心 | [测试范围与验收](tests/docs/README.md) |
| `models/` | 权重资产占位，区别于 src/b01/models 适配代码；实际权重在服务器 | [模型资产说明](models/docs/README.md) |
| `cache/` | 可再生成的派生缓存，如任务二向量库 | [缓存说明](cache/docs/README.md) |
| `outputs/` | 检查报告、图像、向量、日志和回收证据 | [产物说明](outputs/docs/README.md) |
| `experiments/` | 未来实验方案与证据索引；不另建项目待办 | [实验说明](experiments/docs/README.md) |
| `demo/` | 演示预留，未来复用任务层 | [演示说明](demo/docs/README.md) |
| `tmp/` | 部署、渲染、文档检查等中间件 | [暂存说明](tmp/docs/README.md) |
| `docs/` | 官方资料、统一进度、规则和模块索引；不建 docs/docs | [文档总导航](docs/README.md) |

`.codex/` 是本地工具目录，不是工程功能模块，不共享其中会话/工具配置，也不递归建立业务文档。

| 根文件 | 实际作用 |
| --- | --- |
| [AGENTS.md](AGENTS.md) | 开发规范、文档先行、资源边界与追溯要求 |
| [pyproject.toml](pyproject.toml) | Python 3.12 包元数据，当前没有强制模型运行依赖 |
| [requirements.txt](requirements.txt) | 标准库数据层的依赖说明，不安装整套模型 |
| [requirements-embedding.txt](requirements-embedding.txt) | 已用于最小编码的可选模型直接依赖；完整 freeze 在运行证据中 |
| [.gitignore](.gitignore) | 排除数据/权重/缓存/凭据/产物，保留模块说明 |
| [.rsyncignore](.rsyncignore) | 代码同步排除规则；资产目录仅同步说明，不发送数据/权重 |
| [.env.example](.env.example) | 中枢模型服务的进程环境变量示例，包内生成无凭据的 `.env` |
| [run.sh](run.sh)、[Dockerfile](Dockerfile) | Python 3.12 B 榜容器入口 |

## 5. 快速上手：本机改代码 → 同步 → 服务器验证

### 5.1 先确认路径、权限和输入

当前本机工程为 `D:\B01`；WSL 看到相同文件的路径为 `/mnt/d/B01`，不需要把代码搬进 WSL。服务器 `cj@120.234.94.210`、SSH 端口 `330`。账号须由项目/学校授权；不要把密码、私钥或 Token 写进文档、命令脚本或仓库。

| 内容 | 本机 | 服务器当前路径 |
| --- | --- | --- |
| 代码 | `D:\B01` | `/home/cj/B01` |
| 原始数据 | `data/raw/stage1`、`data/raw/stage2` | `/data/cj/b01/raw/stage1`、`/data/cj/b01/raw/stage2` |
| 解释器 | 本机 CPU 开发可用 Python 3.14 | `/home/cj/.conda/envs/b01/bin/python` |
| 已核验模型 | 本地不要求下载 | `/data/cj/b01/models/Qwen3-VL-Embedding-2B/9f2f7e7` |
| 大型运行产物 | `outputs/` | `/data/cj/b01/outputs/` |

协作者必须单独取得原始发布包与服务器访问权限。源码快照/Git 不携带 raw 数据、权重或既有完整运行证据。当前公开协作仓库已存在；原始资产、服务器工作副本和本地忽略证据仍须按摘要独立核验，不能用“服务器有文件”替代版本管理。

### 5.2 Windows 本地验证（PowerShell）

本地 CPU 开发和单元测试可用 PATH 中的 Python 3.14。评测和交付要求 Python **3.12**。交付前在容器或官方评测镜像内用 3.12 重跑单元测试、数据和入口检查。下列 Windows 命令从本工程根目录执行，直接使用 PATH 中的 `python`。虚拟环境引用的解释器若失效，用当前解释器重新创建独立环境。

```powershell
python --version
$env:PYTHONPATH = 'src'
python -B -m unittest discover -s tests -p "test_*.py"
python -B scripts/inspect_data.py --data-root data/raw --stage stage1 --stage stage2 --output outputs/onboarding/data.json
python -B scripts/check_spacetime.py --output outputs/onboarding/spacetime.json
```

### B 榜本地闭环

`/input` 包含 `task1/01_segment_questions.jsonl`、`task1/02_region_questions.jsonl`、`task2/01_retrieval_questions.jsonl` 和 `task2/02_tracks.csv`。从代码包解压后的根目录构建和启动。

```sh
docker build -t b01-p11 .
docker run --rm --network none \
  --mount "type=bind,source=$PWD/input,target=/input,readonly" \
  --mount "type=bind,source=$PWD/output,target=/output" b01-p11 --facts-only
```

联网模型模式可移除 `--facts-only` 和 `--network none`，通过进程环境提供赛方允许的 `LLM_MODEL`、`LLM_BASE_URL`、`LLM_API_KEY`。标准输出的运行摘要按任务记录决策路径、请求与 token 用量，以及各阶段耗时。结果发布前执行逐题结构、候选归属和覆盖校验，并回读 `/output/submission.jsonl`。打包入口见 [脚本说明](scripts/docs/README.md)，随包使用[交付说明](docs/b_board_readme.md)。

```powershell
docker run --rm --mount "type=bind,source=$($PWD.Path),target=/work,readonly" -w /work -e PYTHONPATH=/work/src python:3.12-slim python -B -m unittest discover -s tests
```

| 步骤 | 输入 | 输出和预期效果 |
| --- | --- | --- |
| 合成测试 | 测试自行创建的独立样本，不需官方数据/GPU | 报告全部测试通过，覆盖范围见测试目录 |
| 输入检查 | 两批真实原始数据 | `data.json`；stage1 为 150题/2000轨迹，stage2 为 300题/15000轨迹；有质量警告但无结构错误时退出 0，不生成答案 |
| 时空演示 | 内置独立合成观测 | `spacetime.json`；展示精确时间及边界/冲突的未知状态，不求解官方题目 |

若需要真实输入的时空兼容性检查，在第二个脚本添加 `--data-root data/raw --stage stage1 --stage stage2`，并指定另一输出文件。

[任务二离线向量入口](src/b01/tasks/docs/README.md) 可使用同批次的预计算向量输出任务二 JSONL。该入口以合成数据完成验收，真实向量和区域约束尚待接入。

本机准备图表只需 Pillow，不需本机安装 Torch 或 CUDA：

```powershell
python -m pip install Pillow==12.2.0
python -B scripts/smoke_embedding.py --prepare-only --output outputs/onboarding/charts_01
```

输入是 stage1 CSV 源顺序前几条航迹，输出 `track_00.png` 等三视图与 `inputs.json`；没有向量或任务答案。图表输出目录必须原本不存在，重复运行请换 `charts_02` 等新名称。

### 5.3 WSL 中预演并同步代码

以下命令在 **WSL Bash** 执行，不是 PowerShell。WSL 使用 rsync/ssh，本机 Windows 文件仍在原处。

```bash
cd /mnt/d/B01
rsync -rltzn --itemize-changes --exclude-from=.rsyncignore \
  -e "ssh -p 330" ./ cj@120.234.94.210:/home/cj/B01/
```

这是 dry-run，只展示将传什么。确认目标与文件清单后，实际同步并备份被覆盖的旧文件：

```bash
B01_SYNC_ID=$(date +%Y%m%d_%H%M%S)
rsync -rltz --itemize-changes --stats --backup \
  --backup-dir="/home/cj/B01_sync_backups/$B01_SYNC_ID" \
  --exclude-from=.rsyncignore -e "ssh -p 330" \
  ./ cj@120.234.94.210:/home/cj/B01/
rsync -rltcn --itemize-changes --exclude-from=.rsyncignore \
  -e "ssh -p 330" ./ cj@120.234.94.210:/home/cj/B01/
```

最后一步是内容校验 dry-run，无差异输出表示本次同步范围内无差异；不是整个服务器数据盘的校验。全部命令不带 `--delete`。资产目录只传 docs/ 与 AGENTS.md，raw/权重/输出/缓存仍排除；第一次的数据传输需另行规划，不能去掉排除规则盲目全传。

如果本地 Codex 工具身份访问 WSL 报 E_ACCESSDENIED，用户自己的 WSL 仍可能正常。这是工具权限限制；不要因此重装 rsync。本轮历史曾用原生 SCP 暂存再在服务器 rsync，常规协作者仍按上述 WSL 流程。

### 5.4 登录服务器验证 CPU 链路

```bash
ssh -p 330 cj@120.234.94.210
cd /home/cj/B01
CUDA_VISIBLE_DEVICES='' PYTHONNOUSERSITE=1 /home/cj/.conda/envs/b01/bin/python -m unittest discover -s tests -p 'test_*.py'
CUDA_VISIBLE_DEVICES='' PYTHONNOUSERSITE=1 /home/cj/.conda/envs/b01/bin/python scripts/inspect_data.py \
  --data-root /data/cj/b01/raw --stage stage1 --stage stage2 \
  --output /data/cj/b01/outputs/onboarding/data.json
CUDA_VISIBLE_DEVICES='' PYTHONNOUSERSITE=1 /home/cj/.conda/envs/b01/bin/python scripts/check_spacetime.py \
  --data-root /data/cj/b01/raw --stage stage1 --stage stage2 \
  --output /data/cj/b01/outputs/onboarding/spacetime.json
```

使用与本机相同入口，只替换输入/输出路径；预期测试通过、报告中输入指纹未变。警告不能当成异常已清洗，兼容性通过不能当作语义求解通过。

已有 b01 环境已安装模型依赖，无需每次重装。新账号没有该环境时，先按学校说明建立独立 Python 3.12，再参考 [模型环境与下载说明](docs/embedding_smoke.md)；不要破坏 `/opt/envs/ml-base` 或未经确认启动大包安装。共享 ml-base 的 Python 历史版本与赛题要求不同。

### 5.5 GPU 最小编码：必须先取得租约

当前 `cj` 不自动绑定学生 MIG，8 个实例均已有分配；不要因为看得到就占用。已核验的完整卡调度入口：

```bash
gpu status
gpu claim 0.5 "B01 minimal embedding validation"
gpu status
nvidia-smi -i 2 --query-gpu=index,uuid,name,memory.total --format=csv
```

**只有状态显示租约持有人是自己且设备身份已确认，才执行下一步。排队不等于已获准运行。** CLI 当前管理物理 GPU2，今晚为约 84GiB 的 RTX 6000D，与早期“96GB GPU2”说明不同。未来设备/调度变化以实际核对为准，不盲用旧卡号。学生账号使用自己已有的 MIG 绑定，不能覆盖为此租约设备。

以下 UUID 是今晚已核验设备，仅在当前调度仍指向它并已获租约时使用：

```bash
cd /home/cj/B01
CUDA_VISIBLE_DEVICES=GPU-d464af4e-d771-c183-0e8d-0055d3453736 PYTHONNOUSERSITE=1 \
  /home/cj/.conda/envs/b01/bin/python scripts/smoke_embedding.py \
  --data-root /data/cj/b01/raw --stage stage1 \
  --model-dir /data/cj/b01/models/Qwen3-VL-Embedding-2B/9f2f7e7 \
  --output /data/cj/b01/outputs/onboarding/gpu_run01
gpu release
```

输入：原始 CSV 中少量航迹、固定通用中英文文本、已核验本地权重。输出目录必须不存在，重复运行换名字。结束或出错后都应确认本次进程结束并 `gpu release`，不要留下无用租约。

| 输出文件 | 含义 | 本轮已验证的预期 |
| --- | --- | --- |
| `track_*.png`、`inputs.json` | 实际模型输入与原始来源/批次/指纹 | 不改 raw；缺失不填值 |
| `embeddings.npy` | 图像和文本的向量，顺序见输入清单 | 3图+2文时形状为 5×2048，值有限 |
| `report.json` | 参数/代码/模型/环境/设备、显存、耗时、范数和相似度 | 状态 passed_runtime_only；本轮分配/预留峰值约 4.06/4.12GiB，后续运行可有差异 |
| `failure.json`（若失败） | 本轮错误说明 | 非零退出；不能当作成功报告 |

模型从本地离线加载，不调用在线推理服务。首次编码包含预热开销，本轮结果只是一组小输入运行记录，不能视为吞吐基准、正式检索或训练结果。

### 5.6 回收证据，完成协作闭环

在本机 WSL 执行，目标改成自己这次的运行目录：

```bash
cd /mnt/d/B01
mkdir -p outputs/onboarding/server_gpu_run01
rsync -rltz -e "ssh -p 330" \
  cj@120.234.94.210:/data/cj/b01/outputs/onboarding/gpu_run01/ \
  outputs/onboarding/server_gpu_run01/
```

输入为本次服务器结果，输出为本机证据副本；检查 report 状态、模型/数据身份、退出码与文件内容。存在图像或进程退出不能代替结果检查。不要把真实测试答案用于手工标注或映射表。

多人协作时，先约定谁同步哪份服务器工作副本，不要同时覆盖同一个 `/home/cj/B01`。独立账号/工作副本需使用获准路径；每次运行用独立输出目录。当前没有已配置的 Git 协作流程，不能把“服务器上有代码”当作版本管理已完成。

## 6. 后续每次开发的文档流程

修改前读根与模块 AGENTS、模块 README、L1/L2 和追溯矩阵；新增/改需求先改文档再实现，Debug 按根规范的修复流程。完成后同步受影响说明与跨模块边界，并在 [PROJECT_CONTEXT](docs/PROJECT_CONTEXT.md) 记录实际工作、预期、验证、限制和下一步。

模块 L1 用唯一 REQ 关联验收与实现；L2 只写粗粒度架构；具体接口和算法留在代码注释，不另建 L3 文档。已有源码尚未全面带 @req 注释，当前矩阵是补建追溯，不代表注释覆盖完成。详细入口见 [文档总导航](docs/README.md)。
