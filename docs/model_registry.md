# 候选模型登记

核验日期：2026-11-17。状态：Qwen3-VL-Embedding-2B 已完成来源和静态元数据核验，已在正式申请的完整卡上通过最小 GPU 推理；尚未最终选型或验证正式任务效果。

## Qwen3-VL-Embedding-2B

| 项目 | 核验结果 |
|---|---|
| 准确名称 | `Qwen/Qwen3-VL-Embedding-2B` |
| 来源 | Qwen 官方仓库，由 Tongyi Lab / Alibaba Group 发布；官方 README 直接链接 HF 和 ModelScope 发布页 |
| 参数规模 | HF safetensors 元数据总量 **2,127,532,032**（约 2.13B），BF16；发布元数据已与实际加载模型的参数数目复算一致 |
| 模型版本 | `9f2f7e710d6d81056aa5c0a4f04764fec6bb7bda` |
| 代码参考版本 | 官方 GitHub `393e2978d27852b0d0230d6994f37f9c15bed73c`；本次执行入口采用 HF 同版本 `scripts/qwen3_vl_embedding.py` |
| 权重许可 | 官方模型卡 metadata 为 `apache-2.0`；模型文件列表未列出单独 LICENSE 文件，保留模型卡与来源快照，不把代码许可文件冒充权重仓库中的文件 |
| 代码许可 | 官方 GitHub LICENSE 为 Apache-2.0；发布时需保留许可、版权声明及适用的修改说明 |
| 输入 | 文本、图像、截图、视频、混合输入；本次只尝试图像和文本，CSV 数值序列不是其原生接口 |
| 输出 | 2048 维语义向量；模型卡称支持 MRL 64–2048 维、32K 上下文。本次固定 2048 维、输入上限 2048 token |
| 推理/微调 | 本轮仅冻结权重、BF16、SDPA、batch=1；不微调、不引入 Reranker、不替换中枢 |
| 权重体积 | `model.safetensors` 为 4,255,140,312 bytes；仅权重约 3.96 GiB，不含运行时显存 |
| 24GB 可行性 | 小批、受限分辨率推理预计可容纳，属于工程估计，未实测；不能据此保证长序列、多图、训练不 OOM |

### 官方来源与校验

- [Qwen 官方代码仓库](https://github.com/QwenLM/Qwen3-VL-Embedding)，README 的 Download Models 表同时指向 HF / ModelScope。
- [固定版本模型卡](https://huggingface.co/Qwen/Qwen3-VL-Embedding-2B/blob/9f2f7e710d6d81056aa5c0a4f04764fec6bb7bda/README.md)。
- [固定版本配置](https://huggingface.co/Qwen/Qwen3-VL-Embedding-2B/blob/9f2f7e710d6d81056aa5c0a4f04764fec6bb7bda/config.json)。
- [HF 发布元数据接口](https://huggingface.co/api/models/Qwen/Qwen3-VL-Embedding-2B?blobs=true)：记录参数数目、版本与权重 LFS 摘要。
- [官方代码许可](https://github.com/QwenLM/Qwen3-VL-Embedding/blob/393e2978d27852b0d0230d6994f37f9c15bed73c/LICENSE)。
- [官方完整环境清单](https://github.com/QwenLM/Qwen3-VL-Embedding/blob/393e2978d27852b0d0230d6994f37f9c15bed73c/pyproject.toml) 包含 Notebook、视频等依赖，本工程不整体安装。
- [PyTorch 官方版本配对](https://pytorch.org/get-started/previous-versions/)：候选 torch 2.8.0 / torchvision 0.23.0，CUDA 12.8 wheel；完整卡 Blackwell 已实测通过，MIG 仍需实测。

官方实现文件 SHA-256：`8ffa74a1a6bb759610c57865ea416fd4daf9936cb787520e1112a3e1d547f36a`。

权重 SHA-256（官方 LFS 元数据）：`c73fa9caeddeb3ff831d46c085a7a5708343248ca777e90f2d486964464509c1`。服务器已下载并独立校验全部权重，加载前再次校验全部登记文件。

只读资料快照保存在本地忽略目录 `outputs/model_audit/`，含 hf_metadata.json、hf_blobs.json、模型卡、配置、官方实现、GitHub README/pyproject/LICENSE；不是模型运行结果。

### 与赛事要求的关系

依据本地任务书第 8–9 页，专用基座限制为 4B、国内厂商、可商用开放权重。该候选的发布来源、参数元数据与许可声明支持进入受控试验；尚不能宣称最终合规或有效。

它不属于标准中枢四选一清单。专用模型能否承担中枢是另一个需明确申报的决定，本轮不作此决定。未适配 Embedding 的模型计数口径仍需官方澄清（rules_checklist Q03），暂保守预留一个专用模型名额。

模型卡中的向量量化能力不能当成 AWQ 权重量化支持。图像表示仅为候选方案，不能替代原始精确数值与时空工具。没有真实答案，运行输出不能解释为 Recall@10、nDCG@10 或准确率。

### 最小实验与当前限制

入口和命令见 [embedding_smoke.md](embedding_smoke.md)。本地已实现准备入口与离线 GPU 调用入口，服务器 GPU 路径已验证，详细结果见下节。

学校共享说明 `/data/shared/README.md` 建议沿用学生已分配的绑定。但 `cj` 被 `/usr/local/bin/get-mig-device.sh` 明确跳过，分配表中也没有它；8 个 MIG 实例均已分配。需要管理员明确分配，不能手工占用其他学生实例。`enine` 账号存在但也不在此表中。

服务器从 b01 Python 访问 HF 返回 Network is unreachable，改用可达的官方 ModelScope。MS 权重、配置和推理脚本摘要与 HF 交叉核对；configs/embedding_model_manifest.json 固定逐文件提交和 SHA-256。独立环境安装成功，GPU 通过学校 gpu claim 申请，不占用学生 MIG。


### 最小 GPU 实测（2026-11-17）

- 设备：学校调度 CLI 正式分配的 GPU2，RTX 6000D，约 83.05 GiB 可见显存；显式按物理 UUID 绑定，进程内仅 1 张卡。不是 24GB MIG 实例。
- 环境：Python 3.12.15、torch 2.8.0+cu128、torchvision 0.23.0+cu128、transformers 4.57.3、qwen-vl-utils 0.0.14、Pillow 12.2.0；pip check 无冲突。
- 模型：实际加载参数 2,127,532,032；权重及登记的 18 个文件均通过摘要校验；BF16 / SDPA / batch=1 / max_length=2048 / max_pixels=491520。
- 输出：3 张航迹图和 2 条通用文本得到 5×2048 个 float32 存储向量；数值有限、范数约 1，2×3 相似度可由保存向量重新计算，未生成赛题答案。
- 显存：PyTorch 分配峰值 4.0644 GiB、预留峰值 4.1191 GiB；不是 NVML 所有显存开销统计，也不能等同实际 MIG 24GB 测试。
- 时间：模型加载 1.364 秒；3 张图分别 1.0877 / 0.0499 / 0.0493 秒，2 条文本 0.0354 / 0.0161 秒；首条含预热开销，小样本不能视为稳态吞吐基准。
- 执行退出码 0；模型权重无训练更新。租约已提前释放，后续运行需要重新申请。
- 本地报告：outputs/embedding_smoke/server_artifacts/embedding_smoke/server_run01/report.json；向量同目录 embeddings.npy；详细依赖 freeze 和安装/下载日志位于 server_artifacts/embedding_setup/。
- 跨端核查：outputs/embedding_smoke/deployment_verification.json，运行源文件摘要、数据版本/轨迹编号与点数一致，保存向量和相似度复算通过。
- 限制：官方示例使用 torch_dtype 参数，当前 Transformers 给出弃用提示，未影响结果；正式任务评分、领域语义效果、MIG 吞吐和更长输入仍未验证。
