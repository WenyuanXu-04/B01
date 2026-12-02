# scripts 目录说明

提供当前可运行的检查、下载和最小模型实验入口。

**实际交付状态：四个入口已有实现；环境检查和提交打包脚本为空。**

## 先读什么

- [根开发规范](../../AGENTS.md)；[统一进度与待办](../../docs/PROJECT_CONTEXT.md)。
- [L1 需求、验收与追溯](L1-requirements.md)；[L2 架构与边界](L2-architecture.md)。
- 本模块拥有需求：REQ-15, REQ-16。跨模块需求引用原编号，不重复声明。

## 输入、输出与联动

- 输入：命令行参数、原始数据路径、模型资产和已获准设备绑定。
- 输出：检查报告、固定模型资产、图表和向量证据。

| 对接目录 | 对方职责 |
| --- | --- |
| [src/b01/data](../../src/b01/data/docs/README.md) | 将发布包转换为保留精度、缺失与来源的统一内部对象，并做只读校验。 |
| [src/b01/tools](../../src/b01/tools/docs/README.md) | 承担可追溯的确定性时间与几何计算，保留未确定边界和冲突。 |
| [src/b01/representations](../../src/b01/representations/docs/README.md) | 探索将航迹事实转换为模型可用表示，保持原始数值权威性。 |
| [configs](../../configs/docs/README.md) | 保存实验配置和官方模型文件身份清单。 |
| [models](../../models/docs/README.md) | 管理开放权重和模型配套文件，区别于 src/b01/models 的适配代码。 |
| [outputs](../../outputs/docs/README.md) | 保存检查报告、图表、向量及实际运行证据。 |
| [tests](../../tests/docs/README.md) | 保存独立合成验收与回归测试，不读取官方答案造标签。 |

## 子目录与文件逐项说明

| 相对本目录的位置 | 用途与实际状态 |
| --- | --- |
| [inspect_data.py](../inspect_data.py) | 已实现：转入数据层检查 CLI，全量读题目和 CSV，输出质量报告与退出状态。 |
| [check_spacetime.py](../check_spacetime.py) | 已实现：独立合成演示、真实时间与多边形形状兼容性检查；不解答区域题。 |
| [p0_audit.py](../p0_audit.py) | P0 CPU 取证和本地提交格式演练。读原始发布包，输出事实诊断、候选计数和独立的占位格式产物。 |
| [p1_audit.py](../p1_audit.py) | P1 CPU 断言、事件及持续检索诊断。先冻结 50/50/100 分层和容差，再独立评估两个任务。 |
| [p2_audit.py](../p2_audit.py) | P2 为每题输出阶段时间轴、三类核验及未知原因分布。 |
| [p2_recall.py](../p2_recall.py) | P2 导出五条零命中查询的区域候选，结合逐轨人工复核统计阶段漏检和持续漏检。 |
| [p3_live_audit.py](../p3_live_audit.py) | 固定分层的 30 题真实端点联调，保存摘要、逐题用量、时延和 P2 一致率。 |
| [p5_graphs.py](../p5_graphs.py) | 将检索文本转换为通用约束图。 |
| [p5_candidates.py](../p5_candidates.py) | 流式扫描航迹库，逐档放宽并保留 top_k 条候选及事件证据。 |
| [p5_retrieval.py](../p5_retrieval.py) | 生成候选证据，调用模型做列表重排并保存本地任务二结果。 |
| [p5_submission.py](../p5_submission.py) | 对照 P2 统计任务一并合并两个任务，回读校验完整提交。 |
| [p6_task1_compare.py](../p6_task1_compare.py) | 核验显示字母映射并对照两版任务一的 P2 矛盾和分布。 |
| [p6_recall_diagnostic.py](../p6_recall_diagnostic.py) | 全库扫描五道覆盖补足题，对比独立放宽对严格候选的影响。 |
| [download_embedding.py](../download_embedding.py) | 已实现：按清单从官方魔搭下载，分段大文件并验证摘要。 |
| [smoke_embedding.py](../smoke_embedding.py) | 已实现：准备少量图表，或显式绑定单设备后离线编码；保存向量、显存和耗时。 |
| [check_environment.py](../check_environment.py) | 空占位：当前没有通用环境检查命令。 |
| [package_submission.py](../package_submission.py) | 空占位：当前不能生成合规交付包。 |
| `docs/` | 本说明及 L1/L2；文档容器不继续创建 docs/docs。 |
| `AGENTS.md` | 修改本目录前的阅读入口与变更规则。 |

## 现有代码入口索引

以下是源码导航，名称存在不表示已经接入正式任务管线。

| 位置 / 名称 | 作用 |
| --- | --- |
| [check_spacetime.py](../check_spacetime.py) / `synthetic_demo` | Show explicit uncertainty using handmade observations, not official inputs. |
| [check_spacetime.py](../check_spacetime.py) / `check_release` | Check all embedded times and polygon representations, not task answers. |
| [check_spacetime.py](../check_spacetime.py) / `main` | Write a synthetic demonstration and optional release-compatibility report. |
| [download_embedding.py](../download_embedding.py) / `digest` | 执行该文件职责；细节见源码。 |
| [download_embedding.py](../download_embedding.py) / `main` | 执行该文件职责；细节见源码。 |
| [smoke_embedding.py](../smoke_embedding.py) / `write_json` | 执行该文件职责；细节见源码。 |
| [smoke_embedding.py](../smoke_embedding.py) / `prepare` | Select CSV tracks in source order, without consulting questions. |
| [smoke_embedding.py](../smoke_embedding.py) / `FailOnVisionError` | Prevent the official helper substituting NULL after image errors. |
| [smoke_embedding.py](../smoke_embedding.py) / `infer` | 执行该文件职责；细节见源码。 |
| [smoke_embedding.py](../smoke_embedding.py) / `main` | 执行该文件职责；细节见源码。 |

## 如何运行或验收

从工程根目录按 [根 README 的快速上手](../../README.md) 执行。已实现的命令和输入/输出以对应入口说明为准；本目录为空或只管理资产时没有独立启动命令。

P0 口径见 [结论](../../docs/p0_findings.md) 和 [20 题措辞对照](../../docs/p0_phase_review.md)。[任务一取证](../p0_task1.py)、[任务二取证](../p0_task2.py) 由 P0 入口调用，查询约束在 [人工拆解表](../p0_retrieval_cases.json)。

从工程根目录使用下列命令。`--input-dir` 指向官方 stage2 解包目录，`--output-dir` 使用新的运行目录。

```powershell
$py = (Get-Command python -ErrorAction Stop).Source
$release = 'E:\网信杯\数据集\B01赛题初赛数据集-stage2-A榜打榜使用\B01-初赛A榜打榜数据-发布版'
& $py -B scripts/p0_audit.py --mode all --input-dir $release --output-dir outputs/p0_replay
& $py -B scripts/p0_audit.py --mode examples
```

`--mode all` 生成任务一逐题断言和速度统计、任务二逐查询计数、合成样例及输入摘要。占位文件写到 `FORMAT_ONLY_DO_NOT_UPLOAD/output`。`--mode format` 可单独验证格式，显式指定本地输出目录。Linux 可将官方数据只读挂载到 `/input` 并将独立本地演练目录挂载到 `/output`。脚本只在 CPU 上运行。

P1 单独使用一个输出目录。`--mode task1` 需要读 P0 的逐题证据，可用 `--p0-assertions` 指定复跑后的路径。两项评估都检查源文件、划分和策略指纹。

```powershell
$p1Output = 'outputs/p1_replay'
& $py -B scripts/p1_audit.py --mode freeze --input-dir $release --output-dir $p1Output
& $py -B scripts/p1_audit.py --mode task1 --input-dir $release --output-dir $p1Output --p0-assertions outputs/p0_replay/task1_assertions.jsonl
& $py -B scripts/p1_audit.py --mode retrieval --input-dir $release --output-dir $p1Output
```

[P1 报告](../../docs/p1_findings.md) 记录分层结果、检测器适用范围与 30 条查询计数。

P2 可复用前述 P1 产物。导出后检查候选迹线并填写复核文件。已有复核记录可以通过 `--manual-review` 复用，导出和分析均在本地执行。

```powershell
$p2Output = 'outputs/p2_replay'
& $py -B scripts/p2_audit.py --input-dir $release --p1-output $p1Output --output-dir $p2Output
& $py -B scripts/p2_recall.py --mode export --input-dir $release --p1-report "$p1Output/task2_summary.json" --output-dir $p2Output
& $py -B scripts/p2_recall.py --mode review --output-dir $p2Output --p1-calibration "$p1Output/frozen_calibration.json" --manual-review outputs/p2_20261202/recall_manual_review.json
```

[P2 报告](../../docs/p2_findings.md) 记录三类阶段核验、无事实选项构成和召回复核。

配置获准的模型端点后，可用冻结的 P2 产物复现 P3 的 30 题分层审计。入口固定抽样种子、并发 4 和单次尝试，输出逐题结果、统计与实际提示内容。

```powershell
python -B scripts/p3_live_audit.py --input-dir $release --p2-output $p2Output --output-dir outputs/p3_live_replay
```

使用原 P3 的逐题结果可复现 P4 同批对照。P4 保持并发 4，每题最多两次尝试。审计报告首发、终态格式、所选项中已核验的矛盾条数及含重试的实际用量。

```powershell
python -B scripts/p3_live_audit.py --input-dir $release --p2-output $p2Output --assertion-digest --reference-results outputs/p3_live_20261202_v2/results.json --output-dir outputs/p4_live_replay
```

### P5 任务二与本地合并

沿用 P1 的图关系与 P2 的事件补充。与 P1 源摘要一致时可复用之前审阅的图，其余由查询文本生成。分档为严格、放宽时序、放宽时长、放宽区域重叠。前四档加总仍不足时，从全库补足，优先保留查询的绝对时间窗，再按已满足约束排序，单独记录覆盖补足档。候选集恰好逐题 `top_k`。模型重排短编号，客户端验证完整排列后映射到原航迹 ID。失败重试一次，兜底使用候选顺序。

```powershell
python -B scripts/p5_retrieval.py prepare --input-dir $release --p1-output $p1Output --output-dir outputs/p5_candidates
python -B scripts/p5_retrieval.py rank --input-dir $release --candidate-file outputs/p5_candidates/candidates.json --output-dir outputs/p5_ranked
python -B scripts/p5_submission.py --input-dir $release --phase-evidence $p2Output --task1-dir outputs/p5_task1 --task2-dir outputs/p5_ranked --candidate-file outputs/p5_candidates/candidates.json --output-dir outputs/p5_combined
```

任务一须另用包入口完成，`--phase-evidence` 使用同一个 P2 目录。任务二重排沿用同一端点环境变量。合并前核对数据、模型和产物指纹，并回读验证逐题数量、库内编号、去重、连续序号与 300 行覆盖。

需要补跑重排失败项时，`--reuse-ranking` 可指向同一候选集的旧重排目录。入口核对端点配置、提示、候选集和旧结果，复用合法的模型顺序并重新请求剩余项，写入新的输出目录。

### P6 置换对照与召回诊断

任务一新版用独立目录，通过配对入口记录原字母分布、矛盾变化和采用结论。任务二从冻结的 P5 覆盖补足清单先按约束类型覆盖取样，再在同类中优先取原严格候选比例接近 `top_k` 的题。实验逐项调整直接转段、跑道形圈数代理或高度带。圈数代理仅基于已检出的跑道形区间，2 圈是诊断对照。摘要和逐航迹证据写到独立诊断目录。

```powershell
python -B scripts/p6_task1_compare.py --input-dir $release --phase-evidence $p2Output --baseline-dir outputs/p5_20261202/task1_complete --trial-dir outputs/p6_20261202/task1_permuted
python -B scripts/p6_recall_diagnostic.py --input-dir $release --p5-candidates outputs/p5_20261202/task2_candidates_final/candidates.json --p1-output $p1Output --output-dir outputs/p6_diagnostic_replay
```

不要对占位文件执行后仅凭退出码认定功能成功。运行证据和限制见本模块 L1；官方赛题答案、训练结果、容器和完整任务链尚未因本说明而实现。

## 维护

职责、输入输出、子目录、代码入口或运行方式变化时，同轮更新本说明、受影响 L1/L2、父目录导航和 PROJECT_CONTEXT。新建运行产物目录按身份/用途命名，不为每个缓存或 run 递归建文档。
