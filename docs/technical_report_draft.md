# B01 航迹语义理解技术报告

## 1. 交付版本与技术路线

最终交付使用 `Geclaudex_Harness_code_p26.zip` 和 Qwen3-4B-AWQ。程序先用 CPU 将原始航迹转成带时间窗的观测证据。任务一让模型读逐选项核对表后作答，任务二让模型对证据短名单做相关性重排。两项结果在同一个入口生成并回读校验。p26 代码包 SHA-256 为 `84ef7924c73e871959de139102832453ca7494c79161b156b6d6f22691162db6`。 [包检查](../outputs/p26_20261204/package_check.json)

配套 `B01_结果文件_20261204b.zip` 直接封装 p26 代码 ZIP 在干净 Linux 目录中解包构建、使用 stage2 和真实 4B 网关运行后导出的 JSONL。根级唯一成员 `submission.jsonl` 解压后与该次运行输出逐字节相同。结果 ZIP SHA-256 为 `fc096854197a838445e54571a0c75b7c7cc20285861b33a58cb33cb8646c0bea`，JSONL SHA-256 为 `27b6e1f6b2d33ea2f47f03b2feeabf15d3b8c13b48f9fec66a56a754571e0546`。p26 两份文件待上传，P19 与 P21 保留作历史交付记录。 [容器脚本](../outputs/p26_20261204/run_container.sh) · [构建日志](../outputs/p26_20261204/build.log) · [端到端验收](../outputs/p26_20261204/delivery_verification.json)

## 2. 数据与事实层

- **输入规模。** stage1 用于熟悉接口，含 50 道分段、50 道区域、50 道检索题和 2,000 条库航迹。公开 stage2 含 100 道分段、100 道区域、100 道检索题与 15,000 条库航迹，共 1,798,279 个库观测点。两批按测试数据管理，随包提交示例是格式占位。模型使用既有权重推理。P19 以三个题目 JSONL 和航迹 CSV 的内容清单生成版本指纹 `74a96bb6eaa3a5cbd4350acdb73ac7b12a2cbcd96cf789d856fe73f5df90642c`。 [数据审计](data_audit.md) · [读取实现](../src/b01/data/readers.py)
- **时间与单位。** 问答航迹由 UTC 起始时刻和相对秒定位，检索 CSV 使用绝对时刻。事实层统一以秒计算持续时间，并保留 UTC 起点以核对日期。经纬度按角度输入，距离和高度用米、速度用 m/s，按文本单位解释速度，km/h 以 3.6 换算。坐标、速度或高度缺失时保留证据缺口。对可插值的采样对按时间插值，在查询窗里计算距离、极值、转角和高度率。 [官方任务书第 21–24 页](competition/B01多模态数据语义理解-赛题任务详情.pdf) · [时空工具说明](spacetime_tools.md) · [数值实现](../src/b01/tools/kinematics.py)
- **区域与事件。** 多边形接触、停留与新进入分别提供证据。按发布说明，区内起点可贡献停留，不算新进入。事件检测提供起止、来源区间和可用置信证据，覆盖平飞或巡航、升降、转弯、跑道形等观测模式。检索可合并相邻相容事件，并检查同一事件链上的持续、转段、重叠和区域关系。下文的区域插值及合成样本调整是对照实验，交付路径以冻结 ZIP 为准。 [发布差异](data_audit.md#2-读取契约必须修正的地方) · [事件实现](../src/b01/tools/events.py) · [连续事件实现](../src/b01/tools/continuous_events.py)

## 3. 两项任务如何生成结果

**任务一。** 拆分题干与四个选项，提取时刻、时间窗、时长、速度、高度、方向、转向、阶段及顺序等断言。根据时间窗、锚点或序列检索对应观测，将每条断言记为支持、矛盾或未知。模型输入包含逐选项断言、观测值与矛盾标记，并以样本编号派生稳定置换。模型返回一个显示字母及简短理由，客户端校验后将字母映回原题。提交侧仅写原题的 A–D 字母。 [摘要实现](../src/b01/tasks/task1_digest.py) · [任务一模型接入](../src/b01/tasks/task1.py) · [阶段核验](p2_findings.md)

**任务二。** P19 从每道输入查询原文编译通用约束图，流式扫描全库。必要候选需达到题意可推出的航迹总时长下界，并接触要求的区域。同一事件链内，约束按满足、部分满足或不满足加权计分。必要候选不足 `top_k` 时先补缺区域接触的较长航迹，再使用时长也不足的候选，保留来源标记。stage2 每题至多 20 条进入模型，候选卡含关键事件区间、区域观测和约束差距。模型执行列表式重排，程序检查结果归属、去重及恰好 `top_k` 条。P8 使用历史冻结查询图和名单，P16 在 P8 基础上调整严格命中顺序，P19 运行时重新编译和召回。 [统一入口](../src/b01/pipeline.py) · [查询编译](../scripts/p5_graphs.py) · [扫描和候选](../scripts/p7_retrieval.py) · [同链评分](../scripts/p7_scoring.py)

## 4. 技术路线筛选

“严格命中”指同一航迹的一条事件链满足冻结本地查询图的要求。以下配对均以查询编号和航迹编号为键。复跑从仓库根目录执行，`$release` 沿用 `P21 归档验收` 中的 stage2 解包目录，`outputs/report_replay` 用于保存新结果。P12、P13、P15 和 P18 复用各自脚本中指定的历史冻结证据。

### 4.1 区域插值（P13）

**假设。** 航迹可能在相邻采样之间穿越多边形，或者区内时段被单个缺测点拆开，现有区域计算因此漏掉了连续停留。

**做法。** 逐条核对 27 个缺连续区域证据的近失配对，将原因分为从未接触、在内时长不足、跨界未插值、单点缺口切断和排除边界。随后以默认边界排除策略，全库对照线段交点插值和单采样缺口合并。区内起点计停留，遵守发布说明中的新进入口径。

**证据与结论。** 27 个配对的 12,747 个可定位采样组全在区外，也无受支持的跨界线段。全库 2,777 个严格配对逐一相同，零命中恢复、达到十条和仅由插值带来的命中均为 0。该口径修正解决不了这批候选的供给缺口。 [区域诊断](../outputs/p13_20261203/region_diagnosis.json) · [全库复扫](../outputs/p13_20261203/retrieval_scan.json)

```powershell
python -B scripts/p13_regions.py --input-dir $release --output outputs/report_replay/p13/region_diagnosis.json
python -B scripts/p13_rescan.py --input-dir $release --output outputs/report_replay/p13/retrieval_scan.json --boundary exclude
```

### 4.2 阈值缩放（P12）

**假设。** 严格候选不足可能由多个候选刚好擦过原有数值阈值造成，少量放宽就能让这些题达到十条。

**做法。** 固定种子从 31 道零命中中取 10 道，取每题满足约束最多的前 5 条，区分缺证据、偏差超过 20% 和所有剩余差距均在 20% 内三类。保持其余条件不变，全库分别对照时长下界 ×0.90、直接转段间隔上限 ×1.50 和重叠下界 ×0.80。

**证据与结论。** 50 条近失只有 4 条是边界擦肩。三组各新增 10、2、4 个配对，分别有 0、2、0 道零命中题恢复。原本不足十条的题仅获得 2 条新增候选，三组均无题跨过十条，未采用全局缩放。 [逐轨差距和扫描统计](../outputs/p12_20261203/diagnostics.json) · [汇总](../outputs/p12_20261203/near_miss_report.md)

```powershell
python -B scripts/p12_near_miss.py --input-dir $release --output outputs/report_replay/p12/diagnostics.json
python -B scripts/p12_report.py outputs/report_replay/p12/diagnostics.json
```

### 4.3 时间窗口径（P15）

**假设。** 把题面的“夜间”等时段直接当作 UTC，有可能在最早的时间过滤中排掉原本满足其他约束的候选。

**做法。** 列出 100 道题的时间条件，对 27 道含自然时段的题分别采用字面 UTC、上海同一自然日和上海跨夜。用 080 的 401 条满足其余条件的航迹核对起始时刻，再冻结检测器作全库配对复扫。

**证据与结论。** 080 的 401 条见证分别有 0、4、4 条入窗。全库三套严格配对总数为 2,777、2,772、2,778。两种上海口径各恢复 2 道，却各新增 7 和 6 道零命中，均无题达到十条。保留字面 UTC。 [逐题窗口和 080 见证](../outputs/p15_20261203/period_comparison.md) · [配对清单](../outputs/p15_20261203/time_audit.json)

```powershell
python -B scripts/p15_time_audit.py --input-dir $release --output outputs/report_replay/p15/time_audit.json
```

### 4.4 模型当判官（P17）

**假设。** 4B 可以直接从分块数值中识别检测器未覆盖的真实机动，并引用正确时间窗逐条判约束。

**做法。** 选 5 道零严格命中的题，候选池只用区域接触和可推出的总时长下界。小池全取，大池按题面日期接近度和固定种子抽样。向模型提供查询、数值块和区域进出证据，要求逐条给满足状态及秒窗，最后回读全部模型阳性的原始观测。

**证据与结论。** 145 条候选中模型判满足 4 条，均在 044，回读后 0 条通过日期与时段核对。005 有 6780–7200 秒的区内近直线片段，模型却只用开头 0–210 秒否定全程存在性。含重试平均 4.06 秒、约 4,090 token/条。停止扩大此实验。 [候选与数值块](../outputs/p17_20261203/cards.json) · [模型摘要](../outputs/p17_20261203/summary_bounded.json) · [原始观测复核](../outputs/p17_20261203/manual_audit.md)

先生成候选卡。下面三条请求命令仅在已有授权的 4B 网关时运行，令牌和地址通过环境传入。

```powershell
python -B scripts/p17_raw_probe.py --input-dir $release --output-dir outputs/report_replay/p17 --prepare-only
$env:LLM_MODEL = 'Qwen3-4B-AWQ'
python -B scripts/p17_raw_probe.py --input-dir $release --output-dir outputs/report_replay/p17
python -B scripts/p17_raw_probe.py --input-dir $release --output-dir outputs/report_replay/p17 --retry-errors
python -B scripts/p17_raw_probe.py --input-dir $release --output-dir outputs/report_replay/p17 --bounded-retry
```

CPU 可按第 7.2 节的命令复核已保存的三轮回复，再用手审记录检查 4 条阳性。

### 4.5 语义重解释（P18）

**假设。** 我们对“连续”“直接转为”和“包含”的语义理解比出题人更严，单纯缩放阈值无法恢复这类候选。

**做法。** 固定检测器和其余约束，单因素复扫 31 道零命中题。时长改取同类区间的累计并集，“直接转为”改为结束后首个目标类型事件且不限间隔，“包含”改为有正持续时间的重叠并保留题面明确的重叠门槛。记录单项独占配对及三组去重并集。

**证据与结论。** 三组分别恢复 3、2、0 道，各独占 2、1、0 个配对。并集恢复 4 道且每题仅 1 条，零题达到十条。001 放宽后实际间隔达 2,244 秒，说明语义改口可能纳入偏离原文直接转段的样本。未达到重做提交的门槛。 [逐题复扫](../outputs/p18_20261203/semantics_report.md) · [机器记录](../outputs/p18_20261203/semantics_scan.json)

```powershell
python -B scripts/p18_semantics.py --input-dir $release --output-dir outputs/report_replay/p18
```

### 4.6 题干与选项的方面匹配（P27）

**假设。** 已知事实无法区分选项时，与题干所问方面更贴合的措辞可以提供额外证据。

**做法。** 将 200 道题分为高度、速度、整体轨迹、阶段顺序、区域关系和其他。固定抽 20 道先按题干手审，分类器与标注 20/20 一致。选项分数由题干所问子方面的覆盖率和相关提示词占比组成，同批对比选项长度与本地支持断言数。

**证据与结论。** 以 68 道 P26 同意其唯一零矛盾项的题为主验证，以完整 71 道唯一零矛盾题复核。方面匹配命中 16.8% 和 16.4%，最长项为 22.8% 和 21.8%，支持最多项为 90.4% 和 88.5%。完整验证组中，支持数在区域题为 61/61，分段题仅 18.3%，且支持数与参照来自同一事实层。方面匹配未达预设 40% 门槛，排除为自动破并列规则。 [实验报告及复现命令](p27_findings.md) · [逐题证据](../outputs/p27_20261204/summary.json)

### 4.7 文本、数值与时间中心性（P28）

**假设。** 如果错项由同一原项扰动产生，原项更可能位于四个选项的中心。

**做法。** 文本用字符 2-gram 和 3-gram 的平均余弦相似度，数值和时间比较同类字段相对其他三项的中位数距离。沿用 P27 的 68 道主验证和 71 道全量复核。四选一随机基线为 25%，预设采用门槛为 35%，最高分并列按等概率计命中。

**证据与结论。** 三个方法在 68 道分别为 27.94%、23.53%、23.04%，完整 71 道为 26.76%、23.59%、23.12%。数值和时间分别只有 16 和 14 道能缩小选项范围。这组中心性信号与随机基线接近，排除为任务一选项决策依据。105 道并列题保留证据诊断，任务一实验收口。 [实验报告及复现命令](p28_findings.md) · [逐题证据](../outputs/p28_20261204/questions.jsonl)

### 附加对照

P14 合成正例的严格检出由 38/70 升至 70/70，扰动形态与采样分区由 20/30 升至 30/30。对应真实库的 2,777 个严格配对仍逐一相同。合成覆盖可以验证已设计形态下的实现，真实相关集的召回仍需标签验证。 [合成自测](../outputs/p14_20261203/synthetic_after.json) · [真实库复扫](../outputs/p14_20261203/retrieval_scan.json)

## 5. 本地与线上指标

初赛任务一占 40 分，按 Accuracy 评测。任务二占 60 分，Recall@10 与 nDCG@10 在任务二内部占 40% 和 60%。榜单只给总分，本地没有按官方相关集计算分项的条件。 [官方任务书第 28 页](competition/B01多模态数据语义理解-赛题任务详情.pdf) · [计分核对](rules_checklist.md)

| 版本 | A 榜总分 | 任务二本地前十严格命中代理 |
| --- | ---: | ---: |
| 早期 v1 | 14.44 | — |
| P8 / 4B | 52.01 | 337/400（84.25%） |
| P16 / 4B | 51.74 | 347/400（86.75%） |
| P19 / 4B | 历史留档 | 332/400（83.00%） |
| P20 / 8B 对照 | 未提交 | 333/400（83.25%） |
| p26 / 4B | 待上传 | 332/400（83.00%） |

线上总分来自此前的用户提交记录。表内代理的分子是进入提交前十的本地严格命中数，分母为逐题 `min(全库本地严格命中数, top_k)` 之和。31 题零严格候选，48 题有 1–9 条，21 题至少 10 条。 [P16 逐题排名](../outputs/p16_20261203/retrieval_audit.md) · [P19/P20 统一口径比较](../outputs/p20_20261204/comparison.json) · [p26 留档复核](../outputs/p29_20261204/handover_verification.json)

P19/4B 输出 300 行并通过 validator，任务一 200 行、任务二 100 行、库内排名共 1,261 条，逐题 `top_k` 为 10–15，编号唯一且序号连续。任务一字母分布 46/53/55/46。按 P2 的 `phase_assertions`，选中带本地矛盾项 27/200，180 道至少有一项无已知矛盾的题里有 7 道选中带矛盾项。P20 同管线 8B 对照分别为 32/200 和 12/180，保留 4B。未知和多项零矛盾使这些本地数字无法直接换算成准确率。 [逐选项断言](../outputs/p2_20261202/phase_assertions.jsonl) · [对照](../outputs/p20_20261204/comparison.json)

P19 对 P16 的任务一选择差 **0/200**。任务二完整列表差 **81/100**，其中 54 道成员变化、27 道仅顺序变化，81 道的有序前十不同。P19 对 P8 的任务二完整列表差 **47/100**。整理结果 ZIP 的目的是使用已交代码包的实际输出，线上新分数待测。 [逐题差异](../outputs/p21_20261204/verification.json)

## 6. 与官方口径的差异分析

**赛制与实测。** 任务书第 28 页规定任务一按 Accuracy 计 40 分，任务二计 60 分，其中 Recall@10 和 nDCG@10 分别权重 40% 和 60%。平台给出的 P8 与 P16 总分分别为 **52.01** 和 **51.74**，没有分项。两次提交的任务一 200 个选项完全相同，任务二 100 题中有 54 道的有序前十不同，其中 37 道前十成员变化。在同一评分口径下，0.27 分的差值对应任务二排序变更，但缺少官方分项和重复评测，无法判断差额来自 Recall、nDCG 或评测波动。 [任务书第 28 页](competition/B01多模态数据语义理解-赛题任务详情.pdf) · [P16 逐题审计](../outputs/p16_20261203/retrieval_audit.json)

**严格集与官方相关集可能不同。** P16 优先放入通过本地全约束验证的航迹，前十严格命中由 337 增至 347，代理从 84.25% 升至 86.75%。如果官方相关性覆盖更宽，一些只有轻微时间偏差或缺少本地检测证据的航迹仍可能得分。将它们挤出前十可能损失官方召回，把高相关项移到低名次也可能损失 nDCG。这里只有总分与代理方向相反的观测，官方是否认定这些具体航迹相关仍待验证。同一文件没有重复评分记录，无法把 0.27 分判为噪声。 [严格命中及名次](../outputs/p16_20261203/retrieval_audit.md) · [近失证据](../outputs/p12_20261203/near_miss_report.md)

**为什么代理不能预测小改动。** 本地代理只计自定义严格集在前十出现的条数，忽略前十内部的顺序，31 道零严格命中题也不给分子或分母贡献。逐题分母以 `top_k` 封顶，可大于 10。官方 Recall@10 依赖官方相关集，nDCG@10 还依赖相关性增益及位置折扣，两项的逐题标签和聚合细节均不可见。因此代理可用来查本地严格证据是否被遗漏，小幅升降无法换算或预测官方分数方向。最终 p26 配套结果直接取自该代码包的模型主路径。 [本地代理定义与分层](../outputs/p16_20261203/retrieval_audit.md) · [计分核对](rules_checklist.md)

## 7. B 榜运行和复现

入口为 `/app/program/solution/run.sh`，运行环境为 Python 3.12，运行依赖为标准库。`/input` 放三个 JSONL 和一个 CSV，详见下面的路径。输出为 `/output/submission.jsonl`。随包 `.env` 声明标准模型 ID `Qwen/Qwen3-4B-AWQ`，网关和令牌由评测环境注入。本地联调使用服务别名 `Qwen3-4B-AWQ`，关闭思考，并发 4。p26 代码包的 61 个文件中静态检查未发现数据、模型权重或敏感条目，`run.sh` 为 LF 且模式 0755。 [官方任务书第 30–31 页](competition/B01多模态数据语义理解-赛题任务详情.pdf) · [独立运行说明](b_board_readme.md) · [包检查](../outputs/p26_20261204/package_check.json)

| 冻结包、同份 stage2 | 总耗时 | 请求和 token | 逐题路径 |
| --- | ---: | --- | --- |
| p26 真实 4B 网关 | 397.20 秒 | 323 次，1,061,970 token | 模型选择 200/200，模型重排 100/100 |
| P19 留档真实 4B 网关 | 396.94 秒 | 322 次，1,057,702 token | 模型选择 200/200，模型重排 100/100 |
| P19 留档容器断网 | 278.26 秒 | 8 次失败连接，0 token | 两项均走本地事实降级 |

p26 的 300 行和 1,261 条排名通过独立校验，思考适配和预算降级均为 0。相对 P19/4B 留档有 4/300 题不同，任务一 1 题、任务二 3 题，位于第 7.4 节记录的本地波动范围内。主仓在 Python 3.12.16 和 3.14.7 上各有 185 项测试通过。 [p26 验收](../outputs/p26_20261204/delivery_verification.json) · [Python 3.12](../outputs/p26_20261204/python312_tests.log) · [Python 3.14](../outputs/p26_20261204/python314_tests.log)

### 7.1 P21 归档验收（PowerShell，CPU）

从仓库根目录运行。`$release` 可直接指定官方 stage2 解包根目录。验收脚本以发布数据和原始库内 ID 重跑 validator，并核对上一日待提交目录中的 P16 ZIP、代码 ZIP 及 P19 的历史运行证据。下例写入独立的复跑目录。

```powershell
$release = (Get-ChildItem ../数据集 -Recurse -Filter 01_segment_questions.jsonl |
    Where-Object FullName -Match 'stage2').Directory.Parent.FullName
python -B outputs/p21_20261204/verify_and_package.py --input-dir $release --delivery-20261203 ../提交_20261203 --zip outputs/report_replay/p21/B01_结果文件_20261204.zip --audit outputs/report_replay/p21/verification.json
Get-FileHash -Algorithm SHA256 outputs/report_replay/p21/B01_结果文件_20261204.zip
```

### 7.2 离线核对归档证据（PowerShell）

仅核对归档的 P17 回复时，可以按键合并三轮记录。后轮覆盖前轮的同一配对，核对所有阳性在手审表中的 UTC 起点、区间和高度。 [手审原始数据](../outputs/p17_20261203/manual_raw_evidence.json)

```powershell
@'
from collections import Counter
from pathlib import Path
import json

folder = Path("outputs/p17_20261203")
final = {}
for name in ("responses.jsonl", "responses_retried.jsonl", "responses_bounded.jsonl"):
    for line in (folder / name).read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        final[row["query_id"], row["track_id"]] = row
print(Counter(row["decision"]["verdict"] for row in final.values()))
print([key for key, row in final.items() if row["decision"]["verdict"] == "yes"])
'@ | python -B -
```

从同一冻结证据独立重算四版的任务一矛盾和任务二前十代理。命令复用 P20 的计算函数，仅读取留档，不刷新比较文件。

```powershell
@'
import json
from pathlib import Path
from runpy import run_path

base = Path("outputs")
metrics = run_path(str(base / "p20_20261204/compare.py"))
phase = base / "p2_20261202/phase_assertions.jsonl"
evidence = {row["sample_id"]: row for row in map(json.loads, phase.read_text(encoding="utf-8").splitlines())}
p12 = base / "p12_20261203/diagnostics.json"
strict = {key: set(ids) for key, ids in metrics["read"](p12)["strict_ids"].items()}
for name in (
    "p8_20261202/combined_soft/submission.jsonl",
    "p16_20261203/combined_strictfirst/submission.jsonl",
    "p19_20261203/verified/model_submission.jsonl",
    "p20_20261204/combined_8b/submission.jsonl",
):
    rows = {row["样本编号"]: row["结果"] for row in metrics["load_submission"](base / name)}
    first = metrics["quality"]({key: rows[key] for key in evidence}, evidence)
    second = metrics["proxy"]({key: rows[key] for key in strict}, strict)
    print(name, first["distribution"], first["contradicted"],
          first["with_clean_alternative"], second["hits"], second["denominator"])
'@ | python -B -
```

复跑 P16 严格优先排序可用 `python -B scripts/p16_strictfirst.py --input-dir $release --output-dir outputs/report_replay/p16`。 [完整实验参数](../scripts/docs/README.md)

### 7.3 p26 冻结包容器回放（Linux / WSL）

从仓库根目录执行，将 `RELEASE` 指向官方 stage2 解包根目录的绝对路径。从最终交接标签检出时，将 `P26_ARCHIVE` 指向快照内 `delivery/Geclaudex_Harness_code_p26.zip`。历史验收使用本机可访问的 4B 网关和 host networking。模型回放需已有兼容网关，通过环境传入 `LLM_MODEL`、`LLM_BASE_URL`、`LLM_API_KEY`。跑断网用例可直接跳过模型那条 `docker run`。

```bash
set -euo pipefail
: "${RELEASE:?请设为官方 stage2 解包根目录的绝对路径}"
zip="${P26_ARCHIVE:-$PWD/../提交_20261204/Geclaudex_Harness_code_p26.zip}"
work=$(mktemp -d)
mkdir -p "$work/input/task1" "$work/input/task2" "$work/model" "$work/fallback"
cp "$RELEASE"/task1/{01_segment_questions,02_region_questions}.jsonl "$work/input/task1/"
cp "$RELEASE"/task2/{01_retrieval_questions.jsonl,02_tracks.csv} "$work/input/task2/"
python3 - "$zip" "$work" <<'PY'
from pathlib import Path
import sys
from zipfile import ZipFile

with ZipFile(sys.argv[1]) as archive:
    assert archive.testzip() is None
    for member in archive.infolist():
        path = Path(archive.extract(member, sys.argv[2]))
        path.chmod((member.external_attr >> 16) & 0o777)
PY
code="$work/Geclaudex_Harness_code_p26"
image=b01-p26:report-replay
test -x "$code/run.sh"
docker build -t "$image" "$code"
docker run --rm --entrypoint python3 "$image" --version
docker run --rm --read-only --network host -e LLM_MODEL -e LLM_BASE_URL -e LLM_API_KEY \
  -v "$work/input:/input:ro" -v "$work/model:/output" "$image" | tee "$work/model.log"
docker run --rm --read-only --network none \
  -e LLM_MODEL=Qwen3-4B-AWQ -e LLM_BASE_URL=http://127.0.0.1:9/v1 -e LLM_API_KEY=dummy \
  -v "$work/input:/input:ro" -v "$work/fallback:/output" "$image" | tee "$work/fallback.log"
sha256sum "$work"/{model,fallback}/submission.jsonl
wc -l "$work"/{model,fallback}/submission.jsonl
```

查看真实回放日志末行的 `task1_paths` 和 `task2_paths`，应为模型 200、100，且服务端 token 为正数。检查 `gateway_thinking` 和 `wall_budget.fallbacks` 是否触发。断网回放预期为零模型 token，两份都应为 `status=validated`、300 行。重新构建时基础镜像标签的补丁版本可能变化，复核环境时保留实际 Python 版本和构建日志。 [p26 构建和挂载方式](../outputs/p26_20261204/run_container.sh)

### 7.4 同网关重复推理与复现判据

P25 在同一个 Qwen3-4B-AWQ 网关、相同 stage2 数据指纹、并发 4 和 Python 3.12.16 容器环境下，连续运行两次冻结 P19，再复跑一次 P24 候选。每次均校验覆盖、`top_k`、唯一航迹编号和连续序号，记录模型路径、运行容器、请求数、token、耗时及输出 SHA-256。各次 300 行均走模型，P24 两次思考与预算兜底均未触发。 [复跑脚本](../outputs/p25_20261204/replay_matrix.sh) · [完整结果与逐题对照](../outputs/p25_20261204/comparison.json)

P25 的重复推理对照实测相差 **4–9/300 题**。冻结 P19 的版本内差异为 5/300，P24 的版本内差异为 9/300，四组跨版本对照相差 4–6/300。P24 初跑相对 P19 留档的三处变化，在 P24 复跑时都回到留档结果。这些统计描述本地逐题差异的量级，尚未测得官方分数的波动区间。 [结果矩阵](../outputs/p25_20261204/comparison.md)

SHA-256 用于核对实际交付文件与生成记录。重新推理时，以逐题差异是否与已观察到的波动处于同一量级描述本地统计等价性。根据任务书第 5 页，主办方在相同环境重新运行并计算 A 榜分数，正式复现以复评分数和提交分数的差异是否落在允许误差内验收。容差数值及这些变化的官方得分影响仍待正式复评。 [官方任务书第 5 页](competition/B01多模态数据语义理解-赛题任务详情.pdf)

## 8. 已知风险

| 风险 | 已有证据 | 仍待确认 |
| --- | --- | --- |
| **官方网关兼容性** | p26 已验收学校 vLLM 兼容网关。对明确拒绝可选模板字段、忽略该字段并返回推理、以及慢响应的本地测试均已通过。 | 正式网关注入的模型名、字段接受情况、限流及异常分类。核查正式日志中的模型路径题数、用量和错误类别。 [p26 网关日志](../outputs/p26_20261204/model_run.log) · [假网关测试](../tests/test_p23_gateway.py) |
| **总时限未知** | 同份公开 stage2 的 p26 模型主路径用时 397.20 秒，默认墙钟预算 600 秒。接口慢响应可保留已准备的完整事实结果。 | 官方总运行预算、计时起止与资源配置。事实准备和写入须能在评测硬件预算内完成。 [阶段耗时](../outputs/p26_20261204/delivery_verification.json) · [未明确规则](rules_checklist.md) |
| **隐藏集分布** | 任务书第 6 页称隐藏集同任务、同分布。现有证据来自公开 stage2 的 300 道题和 15,000 条库航迹。 | 隐藏集实际规模、采样稀疏程度、事件和查询组合的频率。它们会影响全库扫描时间、证据覆盖和排序质量。 [规则核对](rules_checklist.md) · [公开数据审计](data_audit.md) |
| **复现误差与相关性** | P21 结果 ZIP 和 p19r1 留档容器输出逐字节一致。P25 重复推理中，冻结 P19 的两次输出相差 5 题。 | 核对正式复现分数与 A 榜提交分数之差、主办方允许的容差，以及这些逐题差异对总分的影响。 [任务书](competition/B01多模态数据语义理解-赛题任务详情.pdf) · [归档核验](../outputs/p21_20261204/verification.json) · [P25 重复推理](../outputs/p25_20261204/comparison.md) |

截止前的负责人动作和状态见 [一页收官说明](final_handover.md)及 [12/15 交付清单](delivery_checklist_20261215.md)。
