# scripts 目录说明

提供当前可运行的检查、下载和最小模型实验入口。

**实际交付状态：检查、实验和 B 榜打包入口已实现。**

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
| [p7_retrieval.py](../p7_retrieval.py) | 复算连续事件的严格覆盖，生成软评分前 20 候选并调用模型选出逐题 top_k。 |
| [p7_witness.py](../p7_witness.py) | 导出各题最接近航迹、最近的未严格命中航迹与选定航迹原始观测。 |
| [p10_task1.py](../p10_task1.py) 与 [p10_phases.py](../p10_phases.py) | 复用直线平飞和往返运动证据，在 P9 并列题及全量上复算阶段断言。 |
| [p10_retrieval.py](../p10_retrieval.py) | 对 P9 的 11 道零严格命中题输出全库单约束计数、连贯约束链漏斗和诊断用查询图校正。 |
| [p10_pair_probe.py](../p10_pair_probe.py) | 用既有 4B 客户端比较 20 道仍并列题的双事实卡，记录与可用本地序列参照的一致率。 |
| [p11_rescan.py](../p11_rescan.py) | 以 P8 全库为配对基准，复扫检测和查询关系改动后的严格候选。 |
| [p12_near_miss.py](../p12_near_miss.py) 与 [p12_report.py](../p12_report.py) | 全库复核近失、单因素容差和严格优先的本地分级。 |
| [p13_regions.py](../p13_regions.py) 与 [p13_rescan.py](../p13_rescan.py) | 检查近失航迹是否真实接触区域，配对复扫区域区间、跨界时刻及单采样缺口。 |
| [p14_region_supply.py](../p14_region_supply.py)、[p14_synthetic.py](../p14_synthetic.py)、[p14_detection.py](../p14_detection.py) | 逐题统计接触区域的航迹数，用解析形状和独立事件时间做合成正例，再复扫真实库。 |
| [p15_time_audit.py](../p15_time_audit.py) | 列出逐题绝对时间窗，配对对照自然时段的三种 UTC 解释和 080 证据。 |
| [p16_strictfirst.py](../p16_strictfirst.py) | 比较 P8 与严格优先排序的前十覆盖，代理提升后写出并回读校验合并文件。 |
| [p17_raw_probe.py](../p17_raw_probe.py) | 用原始数值块和区域时刻让模型逐约束复核五道零命中题。 |
| [p18_semantics.py](../p18_semantics.py) | 冻结检测后在 31 道零命中题上独立对照累计时长、后序事件和包含改重叠。 |
| [p27_aspect_audit.py](../p27_aspect_audit.py) | CPU 对照题干方面匹配、选项长度和已支持断言数，复用 P2/P9/P26 留档证据。 |
| [p28_center_audit.py](../p28_center_audit.py) | 用字符 n-gram、同类数值和明确时间验证选项中心性，复用 P27 三组题目。 |
| [p30_probe_globe_history.py](../p30_probe_globe_history.py) | P30 外部归档只读探测：仓库元数据、按日资产解析、分段 Range 下载、tar 成员与 trace JSON 结构。 |
| [p30_scan_globe_day.py](../p30_scan_globe_day.py) | P30 整日扫描：流式读入分割 tar，统计全球与竞赛包围盒内的航迹、时长与采样分布。 |
| [p30_probe_adsblol_api.py](../p30_probe_adsblol_api.py) | P30 实时 API 探测：OpenAPI 端点、无 key 可用性、赛题区域与两地对照的即时覆盖。 |
| [p30_domain_profile.py](../p30_domain_profile.py) | P30 赛题库只读画像：地理集中度、时长、采样间隔、高度速度与小时分布。 |
| [p30_tie_anatomy.py](../p30_tie_anatomy.py) | P30 任务一并列解剖：按题类统计零矛盾选项数，按断言族统计 unknown 份额。 |
| [p30_task1_geography.py](../p30_task1_geography.py) | P30 赛题库地理总体：分段题/区域题航迹与台海盒、南海北部、南沙三区的归属。 |
| [p31_label_factory.py](../p31_label_factory.py) | P31 标签工厂：稠密航迹切段切窗、确定性标签、按赛题稀疏度重采样并检验标签一致性。 |
| [p31_predicates.py](../p31_predicates.py) | P31 实验 A：12 个行为谓词的确定性检测（先切段再裁盒、按天续跑），输出正例窗/飞机/日期、判据参数与可复核样本。 |
| [p31_build_review_page.py](../p31_build_review_page.py)、[p31_review_page.html](../p31_review_page.html) | P31 实验 B：由复核样本和模板生成离线页面，保留题号、判定区间和三条曲线所需数据。 |
| [p31_p26_external.py](../p31_p26_external.py) | P31 实验 B：验证并解包 p26，对外部窗口运行冻结事实层，记录区间映射、事件和指纹。 |
| [p31_scan_sixday.py](../p31_scan_sixday.py) | P31 六天整航段扫描：逐日保存往返候选、高度平台、小盒供给及转换点，合并机场参考簇。 |
| [p31_event_dataset.py](../p31_event_dataset.py)、[p31_train_event.py](../p31_train_event.py) | P31 事件数据集与时序训练。原始观测先生成监督，模型输入另行稀疏化。分片保存日期、飞机、航段与事件分组。 |
| [p31_build_benchmark.py](../p31_build_benchmark.py) | P31 合成四选一基准：干扰项取自其它真实航迹，报告只看选项的捷径命中率。 |
| [p31_train_verifier.py](../p31_train_verifier.py) | P31 判定器训练（当前为选项点积 + 交叉熵，待按 12 路 BCE + 掩码重写）。 |
| [export_team_brief_docx.py](../export_team_brief_docx.py) | 文档工具（不承载需求）：把 `docs/p31_team_brief.md` 导出为便于分发的 DOCX，含东亚字体与表格分页控制。 |
| [package_submission.py](../package_submission.py) | 打包 B 榜源码、运行支持和独立交付 README，ZIP 保留执行权限和同名顶层目录。 |
| [download_embedding.py](../download_embedding.py) | 已实现：按清单从官方魔搭下载，分段大文件并验证摘要。 |
| [smoke_embedding.py](../smoke_embedding.py) | 已实现：准备少量图表，或显式绑定单设备后离线编码；保存向量、显存和耗时。 |
| [check_environment.py](../check_environment.py) | 空占位：当前没有通用环境检查命令。 |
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

P31 五类 B 页位于 `outputs/p31_20261208/review_pack/b30/index.html`。如需复现，在工程根目录指定新输出路径。复刻同一份 B 页时使用该版本的存储键。

```powershell
python -B scripts/p31_build_review_page.py --cases outputs/p31_20261208/review_pack/cases_b30.json --out tmp/b30_replay.html --title "30 窗一致性复核 · B 标注人 · 五类版" --storage-key b01-p31-review-b30-v2
```

B 页旁的 `validate_review.py` 和 `make_result_package.py` 按该页 30 题验收。两位标注人均完成后，先用 A 版校验器检查完整 120 条，再按 B 页的 30 个 `case_id` 筛出 A 的同题结果，用 B 版校验器的 `--second` 比较两份 30 条结果。

从工程根目录运行 P31 的 p26 外窗对照，复跑时使用新输出文件。需要时用 `--p26-zip` 指定冻结代码包的副本。解包目录为 `tmp/p26_readonly/`，已有逐文件一致的解包可复用。

```powershell
python -B scripts/p31_p26_external.py --cases outputs/p31_20261208/review_pack/cases.json --out outputs/p31_20261208/p26_external/cases_p26.json
```

给已存在的外窗对照追加五类证据时，在同一命令后加 `--update-label5`。适配器验证旧记录和重跑的一致性，再原子更新输出。五类标签使用冻结事实层的整窗断言，并按判定区间覆盖率选出支持的类别。

P31 六天扫描需要把 `p31_scan_sixday.py` 和同版本的 `p31_predicates.py` 上传到同一目录。以下命令从服务器 Shell 启动后台任务，先做真实归档的 192 MiB 冒烟，再逐日扫描并合并。重跑会复用与输入和代码指纹一致的完整检查点。

```bash
scan_root=/data/cj/b01/p31
scan_code="$scan_root/sixday_code/p31_scan_sixday.py"
scan_input="$scan_root/data/external/globe_history"
scan_out="$scan_root/out/sixday"
scan_py=/home/cj/.conda/envs/b01/bin/python
mkdir -p "$scan_out"
nohup bash -c '
  set -e
  "$1" -B "$2" --archive-dir "$3" --out-dir "$4" --day 2026-12-01 --prefix-mib 192
  exec "$1" -B "$2" --archive-dir "$3" --out-dir "$4"
' p31-sixday "$scan_py" "$scan_code" "$scan_input" "$scan_out" </dev/null >>"$scan_out/run.log" 2>&1 &
echo "PID $!"
```

结束后核对 `sixday_events.json` 中的 `complete_sixday`，再拉取该文件及六份 `sixday_day_YYYY-MM-DD.json`。完整报告记录每个分片的 SHA-256，冒烟只记录实际读取的前缀。地理比例按去陈旧和去重复后的点计数。高度平台从连续高度源中按 ±30 m 中点带提取，地面段和转换点采用不超过 30 秒的观测间隔。

P31 事件数据集需要原始分包、逐日整航段结果和 120 窗题目清单。脚本按整航段的偏移回读原始观测，并用逐日扫描清单核对完整分片的 SHA-256。`--window-s` 支持 180 和 300 秒，默认 300 秒。单日 `--prefix-mib` 限制实际读取的归档字节，`--smoke-limit` 限制宽盒样本数。稀有类按整航段候选补充。

新分片有 11 个输入通道，`dataset_stats.json` 的 `channels` 记录宽度。观测掩码仍在索引 7。索引 8 至 10 依次为相邻稀疏点的垂直率、转弯率和地速变化率，分别除以 10、5、2。首点、缺失值对应的差分、超过 30 秒的间隔及补齐位置置零。训练器可读取旧 8 通道分片，并按训练输入宽度编码人工窗。实际训练需环境已有 PyTorch。

```powershell
python -B scripts/p31_event_dataset.py --days 2026-12-01 --window-s 180 --prefix-mib 192 --out tmp/p31_event_smoke_11ch
python -B scripts/p31_train_event.py --data tmp/p31_event_smoke_11ch --epochs 1 --device cpu --smoke
```

`--profile v2_12class` 使用 [12 类定义表](../../docs/p31_progress/round_006_20261208.md)，分片记录每窗的 `scale`、`window_s` 和标签来源，采用独立 schema。训练器按 schema 加载 v1 或 v2 分片。新增月份构建时，将同格式的逐日索引传给 `--scan-dir`。跨出原六日的日期集合按倒数第二日验证、最后一日测试，其余日期训练，并继续与飞机哈希桶取交集。 [时间轴协议](../../docs/p31_timeline_protocol.md)

v2 构建额外生成 `events_meta_YYYY-MM-DD.json`。按分片 `event_id` 查找圆弧的圆心、半径、起止、转向、拟合残差及支持窗。绕飞代理另存圆心到同航段最近观测的距离。`dataset_stats.json` 中的日期记录包含旁路文件名和 SHA-256。

```powershell
python -B scripts/p31_event_dataset.py --profile v2_12class --days 2026-12-01 --prefix-mib 192 --out tmp/p31_v2_smoke
```

[p31_infer_events.py](../p31_infer_events.py) 接收单条复核窗口或赛题航迹 JSON。输入为 `cases.json` 列表时使用 `--case-id`。模型运行自动识别 v2/v3 `model.pt` 并读取相邻 `summary.json`，在 CPU 上扫描多尺度窗口。v3 从原子头解码时间边界，并用原始支持点重拟合几何。`--reference` 使用 `lat,lon`，`--reference-region` 使用 GeoJSON `Polygon` 或 `MultiPolygon`。默认 5 km 匹配阈值，`--reference-time START END` 使用航迹相对秒，省略时使用输入中的人工判定区间。独立几何诊断使用 `--geometry-only`。 [v3 时间轴和 20 题入口](../../docs/p31_progress/round_017_20261209.md)

```bash
python -B scripts/p31_infer_events.py --input case.json --checkpoint run/model.pt \
  --reference '22.101,113.441' --reference-time 32300 32500 --out events.json
```

模型路径中的 `geometry_candidates` 保留原始几何候选，`events` 记录达到模型阈值的时间轴事件。高分圆弧没有可定位拟合时，保留在 `unlocalized_arc_windows`。参照匹配分为距离和时间两项，语义匹配要求两项均成立。 [实测记录](../../docs/p31_progress/round_008_20261208.md)

Round 019 的 v3 时间轴按观测密度构造窗口，事件使用中文规范名，保留实测覆盖、缺口及空地未知。试点默认输出到 `outputs/p31_task1_pilot/round019/`，使用 `--compare-legacy-windows` 时按同一权重回收新旧窗逐原子触发。逐题 JSON 另有加减速六级漏斗。 [规则和服务器入口](../../docs/p31_progress/round_019_20261209.md)

Round 020 试点输出到 `outputs/p31_task1_pilot/round020/`。用 `--window-config A` 或 `--window-config B` 分别执行同版推理。可用 `--replay-events` 在相同题库上归并和重新核验对应配置的历史事件。结果保存成员身份、非重叠阶段见证及失败时的区间。 [对照与服务器入口](../../docs/p31_progress/round_020_20261209.md)

Round 021 试点输出到 `outputs/p31_task1_pilot/round021/`。窗记录保存过阈概率以复算定位回退。逐题时间线保存回退分组、高度分区及跑道形所需的转弯和直线审计。旧留档缺逐窗概率时保留候选和原因。 [证据与服务器入口](../../docs/p31_progress/round_021_20261209.md)

Round 022 试点输出到 `outputs/p31_task1_pilot/round022/`。使用 `--sparse-fallback off|strict` 与 `--phase-chain off|gapfill` 组成四组消融。回放可用 `--replay-window-scores` 提供来自同权重、同窗且直接定位一致的概率留档。代表事件 ID 和回退来源保存在逐题时间线。 [对照与服务器入口](../../docs/p31_progress/round_022_20261209.md)

Round 023 的 `--limit` 默认 20，接受正整数和 `all`，上限为名单实际题量。`all` 读取 P9 83 道四选项零反证题，区域数据从发布版 `task1/02_region_questions.jsonl` 读取，与 `--questions` 指定的分段文件同目录。`questions` 和 `statistics` 保留分段核验日志，`region_diagnostics` 保存区域观测和可用的模型事件，`groups` 汇总题型覆盖。诊断或区域证据尚未绑定的唯一可判数为 `null`，C2 门槛标记未评估题量。默认输出写入 `outputs/p31_task1_pilot/round023/`。 [结果与服务器命令](../../docs/p31_progress/round_023_20261209.md)

[p31_phrase_parser.py](../p31_phrase_parser.py) 将任务一选项编译成带原文跨度的原子与时序图。[p31_task1_verify.py](../p31_task1_verify.py) 用任务一分段题 JSONL、P9 并列清单和 v2 或 v3 检查点核验四项。`--limit 5` 使用固定 20 题的前 5 题，`--limit 20` 使用完整试点名单。`--geometry-only --phase-events` 保存本地几何和阶段诊断，逐题结果记录 `tiebreak_reason` 和待核验断言。`P31_RAISE=1` 可在首个错误处立即抛出。 [Round 015 核验规则](../../docs/p31_progress/round_015_20261208.md)

`--profile v3_atoms` 输出 15 原子监督、12×64 输入及字段掩码，默认写入 `outputs/p31_event_v3`。单日冒烟和 21 天构建命令、分片字段和供给统计见 [Round 016a](../../docs/p31_progress/round_016a_20261208.md)。训练器按 schema 自动选择 v1、v2 或 v3。v3 报告窗级和逐点指标、边界和几何误差。 [CPU 冒烟及六天 GPU 命令](../../docs/p31_progress/round_016b_20261208.md)

[p31_phase_events.py](../p31_phase_events.py) 提取直线、巡航、爬升、下降、起飞、跑道形、八字和平行往返。推理和试点均支持 `--phase-events`（默认开）、`--no-phase-events` 与 `--phase-criteria <json>`。开启时将观测阶段及模型候选逐源归并，模型和阶段的重叠事件均可回读。 [阈值与消融](../../docs/p31_progress/round_010_20261208.md)

CPU 冒烟通过后，完整构建用 `python -B scripts/p31_event_dataset.py`，服务器上通过 `--archive-dir` 指定归档根目录。默认以 12-01 至 12-04 训练、12-05 验证、12-06 测试，同时各自交集全局飞机哈希的 70/15/15 桶。人工复核涉及的飞机从六天构建中排除。`dataset_stats.json` 的 `gates_passed` 决定能否正式训练，分片内容按 SHA-256 验证。

GPU 首训在账号获授权且 GPU 2 空闲时启动。在同一个 Shell 中成功运行 `gpu claim 2 "B01 event model first training"` 后，配置该租约授予的单一 `CUDA_VISIBLE_DEVICES`，设置 `trap 'gpu release' EXIT`，用服务器 b01 环境运行 `python -B scripts/p31_train_event.py --data outputs/p31_event --epochs 24 --device cuda`。若确有显存不足，用 `--steps 32 --hidden 32` 重试一次。退出时复核 `gpu status`。人工评估只读取判定区间，记录压缩采样不足时的重试次数，与 p26 在同一批有人工二分类标签的窗上比较宏 F1。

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

### P7 连续阶段与软评分

实验使用冻结 P5 覆盖补足题及查询图。严格计数沿用查询图的时间、持续和区域约束，连续阶段以观测核对。软评分只硬筛航迹总时长下界和必要区域接触，显式时刻、阶段、状态和关系按满足度计分。检索器在一条共同事件链上计算满足度，每题保留至多 20 条唯一候选。模型从候选中返回逐题 `top_k`，校验编号范围与去重。必要候选不足 `top_k` 的题记录为缺口。

```powershell
python -B scripts/p7_retrieval.py prepare --input-dir $release --p5-candidates outputs/p5_20261202/task2_candidates_final/candidates.json --calibration "$p1Output/frozen_calibration.json" --output-dir outputs/p7_scan_replay
python -B scripts/p7_witness.py --input-dir $release --scan-dir outputs/p7_scan_replay
python -B scripts/p7_retrieval.py rank --input-dir $release --shortlists outputs/p7_scan_replay/shortlists.json --output-dir outputs/p7_rank_replay
```

逐题差距见扫描目录的 `closest_per_query.md`。指定 `--sample` 和名单中的 `--track` 可导出该轨的前后时间轴与原始采样。重评连续事件时可给重排入口传 `--reuse-rank`，仅复用端点、模型、提示与所选编号映射相同的已验证结果。

### P8 全量软重排与提交文件

准备入口加 `--all-queries` 扫描全部 100 道任务二查询，同时记录严格、软评分和补齐来源。必要候选不足时优先在保留时长下界的宽区域池补齐。重排保留已有必要候选，逐题验证短名单成员、数量与去重。合并入口校验短名单的合法子集并回读 300 行结果。

```powershell
python -B scripts/p7_retrieval.py prepare --all-queries --input-dir $release --p5-candidates outputs/p5_20261202/task2_candidates_final/candidates.json --calibration "$p1Output/frozen_calibration.json" --output-dir outputs/p8_20261202/retrieval_scan
python -B scripts/p7_retrieval.py rank --input-dir $release --shortlists outputs/p8_20261202/retrieval_scan/shortlists.json --reuse-rank outputs/p7_20261202/retrieval_ranked_final --output-dir outputs/p8_20261202/retrieval_ranked
python -B scripts/p5_submission.py --input-dir $release --phase-evidence $p2Output --task1-dir outputs/p6_20261202/task1_permuted --task2-dir outputs/p8_20261202/retrieval_ranked --candidate-file outputs/p8_20261202/retrieval_scan/shortlists.json --output-dir outputs/p8_20261202/combined_soft
```

### P10 阶段和零命中诊断

CPU 诊断读取 P1、P2、P8 和 P9 的冻结记录。阶段输出可以作为任务一摘要的 `--phase-evidence` 输入。二选一实验需要已启动的 Qwen3-4B-AWQ 兼容端点，读取既有的三个 LLM 环境变量。

```powershell
python -B scripts/p10_task1.py --input-dir $release --output-dir outputs/p10_replay/task1
python -B scripts/p10_retrieval.py --input-dir $release --output outputs/p10_replay/task2_scan.json
python -B scripts/p10_pair_probe.py --input-dir $release --phase-dir outputs/p10_replay/task1 --output outputs/p10_replay/task1_pair_probe.json
```

### P11 复扫和打包

```powershell
python -B scripts/p11_rescan.py --input-dir $release --output outputs/p11_replay/retrieval_scan.json
python -B scripts/package_submission.py --output outputs/p11_replay/team_code_p11.zip
```

### P12 近失取证

在冻结的 P11 查询图上复算严格候选，以同一事件链比较抽样题的约束差距，独立统计三组单因素容差的增量。

```powershell
python -B scripts/p12_near_miss.py --input-dir $release --output outputs/p12_replay/diagnostics.json
python -B scripts/p12_report.py outputs/p12_replay/diagnostics.json
```

### P13 区域证据

诊断使用原始坐标归因。复扫按 P11/P12 的查询图和命中编号对照。边界策略可通过 `--boundary exclude|include|unresolved` 切换，默认保持严格内点口径。

```powershell
python -B scripts/p13_regions.py --input-dir $release --output outputs/p13_replay/region_diagnosis.json
python -B scripts/p13_rescan.py --input-dir $release --output outputs/p13_replay/retrieval_scan.json --boundary exclude
```

### P14 候选供给与合成召回

供给扫描使用 P13 的区域接触口径。合成正例按秒离散化，报告干净样本、随机噪声、随机缺秒和连续缺秒条件下的全约束检出。原始与实验检测使用同一批样本和查询图。

```powershell
python -B scripts/p14_region_supply.py --input-dir $release --output outputs/p14_replay/region_supply.json
python -B scripts/p14_synthetic.py --input-dir $release --detector baseline --output outputs/p14_replay/synthetic_before.json
python -B scripts/p14_synthetic.py --input-dir $release --detector cadence --output outputs/p14_replay/synthetic_after.json
python -B scripts/p14_synthetic.py --input-dir $release --detector cadence --partition shape --output outputs/p14_replay/synthetic_shape.json
python -B scripts/p14_detection.py --input-dir $release --output outputs/p14_replay/retrieval_scan.json
```

### P15 时间窗审计

对自然语言时段比较现行字面 UTC、上海同一自然日、上海跨夜三种解释。区域接触统计按航迹起始时间。严格复扫保留特殊事件时间锚点和冻结查询图的其他条件。

```powershell
python -B scripts/p15_time_audit.py --input-dir $release --output outputs/p15_replay/time_audit.json
```

### P16 严格优先重排

严格编号以 P15 字面 UTC 对照复核的 P14 证据为准。前十分子按实际排名计数，逐题分母为全库严格数与 `top_k` 的较小值。严格组保留已提交的严格候选，剩余严格位置按同链余量从全库补齐。其后优先补入按原图重新核验的边界近失，剩余位置沿用 P8 顺序。

```powershell
python -B scripts/p16_strictfirst.py --input-dir $release --output-dir outputs/p16_replay
```

### P17 原始特征判约束

候选硬条件只用目标区域接触和题面可推出的总时长下界。小池全取，大池一半按题面日期接近度抽取，余下按固定种子抽样。输入为定时块统计和区域跨界观测，不含任何事件检测结果。回复和秒窗可在 JSONL 中逐条复核。

```powershell
python -B scripts/p17_raw_probe.py --input-dir $release --output-dir outputs/p17_replay --prepare-only
python -B scripts/p17_raw_probe.py --input-dir $release --output-dir outputs/p17_replay
python -B scripts/p17_raw_probe.py --input-dir $release --output-dir outputs/p17_replay --retry-errors
python -B scripts/p17_raw_probe.py --input-dir $release --output-dir outputs/p17_replay --bounded-retry
```

真实运行复用当前 `LLM_MODEL`、`LLM_BASE_URL` 与 `LLM_API_KEY` 的模型接入配置。两条补跑命令仅处理上一轮无有效 JSON 的记录，保留已得到的语义判断。

### P18 语义重解释

累计采用同事件区间的并集长度，不填补间断。直接转段按结束后的首个同类事件组核对顺序，无间隔上限。包含改为正时长重叠，原文有明确的重叠下限时保留。另保留任意后序和把内层事件门槛用于重叠的敏感性计数。

```powershell
python -B scripts/p18_semantics.py --input-dir $release --output-dir outputs/p18_replay
```

运行证据和限制见本模块 L1。B 榜闭环验收检查可运行性和输出契约，隐藏集表现以正式评测为准。

## 维护

职责、输入输出、子目录、代码入口或运行方式变化时，同轮更新本说明、受影响 L1/L2、父目录导航和 PROJECT_CONTEXT。新建运行产物目录按身份/用途命名，不为每个缓存或 run 递归建文档。
