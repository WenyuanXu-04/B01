# 最小图文编码验证

本轮验证输入准备和最小 GPU 推理链路，不训练、不生成赛题答案、不计算无标签准确率。

## 输入与输出

`scripts/smoke_embedding.py` 默认从 stage1 CSV 源顺序取前 3 条航迹，保留全部观测，生成 640×768 三视图（经纬度、高度—时间、速度—时间）。缺失值断开曲线，不填值；float 仅用于绘图。独立坐标轴缩放、绘图直线、图像精度和异常观测可能影响语义，图像不能视为精确时空事实。两条通用中英文描述只用于接口验证，不是航迹标签。

本地只准备输入：

```powershell
python scripts/smoke_embedding.py --prepare-only --output outputs/embedding_smoke/local_run
```

输出目录必须不存在，且不可放到 data/raw 下。生成 `track_00.png` 等图片及 `inputs.json`（批次/版本、源文件指纹、观测数、图像 SHA-256、固定文本）。准备前后验证源文件 manifest 不变。

## 服务器运行方式（最小 GPU 验证已通过）

保持 `/opt/envs/ml-base` 不变，模型实验使用 `/home/cj/.conda/envs/b01/bin/python`（Python 3.12）。CPU 准备只需 Pillow；模型的候选依赖见根目录 `requirements-embedding.txt`，对应的完整实测环境 freeze 见下方结果位置。

在确认网络、GPU 分配后，先安装官方匹配的 CUDA wheel，再装少量推理依赖：

```bash
/home/cj/.conda/envs/b01/bin/python -m pip install torch==2.8.0 torchvision==0.23.0 --index-url https://download.pytorch.org/whl/cu128
/home/cj/.conda/envs/b01/bin/python -m pip install -r requirements-embedding.txt
```

缓存、权重、大型产物优先存放 `/data/cj/b01/`，不要写入学校共享配置或清理他人缓存。实际安装后需 pip check、保存 freeze，再检查 wheel 的 Blackwell 支持。

官方 MS 发布元数据的权重/配置/推理脚本摘要已与 HF 核对。下载入口锁定每个文件的提交与 SHA-256，下载完成后再运行：

```bash
CUDA_VISIBLE_DEVICES='' /home/cj/.conda/envs/b01/bin/python scripts/download_embedding.py \
  --output /data/cj/b01/models/Qwen3-VL-Embedding-2B/9f2f7e7
```

大文件使用 4 个分段连接，全部组装后核验全文件摘要；未通过核验不成为正式权重。中断的 .part 与 .seg-* 只属于本次下载，不是可用模型。

只通过官方 HF/ModelScope 取得已登记版本的完整模型包，建议目录 `/data/cj/b01/models/Qwen3-VL-Embedding-2B/9f2f7e7/`。不得把第三方同名模型或不同版本的 ModelScope 文件自动视为相同权重。模型包需包含 tokenizer/processor 配置、权重和已审阅官方 scripts/qwen3_vl_embedding.py。

cj 当前采用正式租约方式：先执行 `gpu claim 0.5 "B01 minimal inference"`，再用 `gpu status` 确认当前持有者是自己。若排队，等到实际获分配后再运行。CLI 当前控制物理 GPU2，需再次核对设备 UUID。

以下为本轮实测绑定，未来设备变化时不能直接沿用；输出目录每次使用新名称。执行结束用 `gpu release` 释放：

```bash
cd /home/cj/B01
CUDA_VISIBLE_DEVICES=GPU-d464af4e-d771-c183-0e8d-0055d3453736 PYTHONNOUSERSITE=1 \
  /home/cj/.conda/envs/b01/bin/python scripts/smoke_embedding.py \
  --data-root /data/cj/b01/raw --stage stage1 \
  --model-dir /data/cj/b01/models/Qwen3-VL-Embedding-2B/9f2f7e7 \
  --output /data/cj/b01/outputs/embedding_smoke/run01
```

入口要求显式单设备绑定，进程内设备为 cuda:0。固定 BF16、SDPA、batch=1、max_length=2048、像素预算 640×768；禁用 HF 联网并校验官方实现 SHA-256。官方实现会在视觉处理失败时回退到 NULL，本工程将相关错误升级为异常，避免把假向量当作成功。

已验证会输出 `embeddings.npy`（3 张图和 2 条文本时为 5×2048）、`report.json`（版本、代码摘要、实际参数数、设备、显存峰值、模型加载与逐条编码耗时、范数、2×3 相似度）；失败写 `failure.json` 并退出非零。没有报告就不能认定模型运行成功。相似度不是官方得分。

## GPU 分配核查

2026-11-17 只读检查：

- 学生绑定脚本：`/usr/local/bin/get-mig-device.sh`；按当前用户名查询 `/data/shared/student_mig_assignment.json`，导出 CUDA_VISIBLE_DEVICES。
- 脚本对 cj 直接返回，cj 当前未绑定；enine 也无分配记录。不要因可见设备多就视为可用。
- 8 个 24GB 实例均已分配。分配表为 enine:users、0644，cj 无文件写权限；不要通过替换共享文件等方式改分配。
- `/usr/local/bin/mig-setup.sh` 是重建切分与分配的管理脚本，不能运行来给 cj 加卡。
- 用户说明完整 96GB 需申请并排队；`/usr/local/bin/gpu` 有 claim/release/status 等接口，但物理卡序号已变化。用户随后授权正式申请，已获得本轮 GPU2 租约并完成基础 BF16 运算；模型验证结果与释放状态见 PROJECT_CONTEXT 本轮记录。
- `/data/shared/README.md` 是简版环境说明，不能替代针对 cj 的资源授权；用户正在确认正式使用手册和分配方式。

服务器有 6 张物理卡的当前快照与旧文档不同，不按旧 GPU2 名称推断新设备对应关系。未改任何 GPU 配置、未运行他人账号任务。


## 本轮结果与限制

GPU2 的最小编码已通过，实际加载参数为 2,127,532,032，输出为 5×2048，分配/预留显存峰值为 4.0644/4.1191 GiB。模型加载约 1.364 秒，5 次编码合计约 1.238 秒（首条包含预热），未报告官方得分。

本地结果根目录：`outputs/embedding_smoke/server_artifacts/`。其中 `embedding_smoke/server_run01/` 含实际模型输入图像、inputs.json、embeddings.npy、report.json；`embedding_setup/` 含下载/安装/推理日志、依赖 freeze、基础 CUDA 检查、权重下载校验报告及运行源摘要。原始数据指纹和两端输入版本一致；本地对保存向量重新计算了相似度，见 `outputs/embedding_smoke/deployment_verification.json`。

模型从本地路径离线加载，未调用在线模型服务或训练。完整卡租约已释放；尚无学生 MIG 实例分配，24GB 仍需另做实际验证。图片轴缩放与异常观测会影响表示，本实验不判断图像方案是否最终有效。

当前唯一运行提示是 torch_dtype 参数弃用警告，非失败。环境与模型已具备后续小规模基线所需条件，下一步应接入正式检索/任务链路与输出校验，而不是直接开始大规模微调。

## 2026-11-20 独立服务器复核

以独立源码副本和每次运行独立的缓存、临时目录及输出目录重现验证。90 项 CPU 测试通过，两阶段原始数据清单与本地一致。RTX 6000D 产出 5×2048 向量，分配显存峰值约 4.06 GiB。模型加载约 1.43 秒，五条输入的编码耗时合计约 1.20 秒。租约释放后确认设备空闲。回收的向量、范数、相似度、图片和源码摘要已在本地复核，详见 [项目记录](PROJECT_CONTEXT.md)。证据位于本地 Git 忽略目录 `outputs/verify_20261120_1125_6f48051e/`。
