# B01 P31 交接说明（2026-12-09 16:10）

> 给接手的队友/Agent：先读本文，再读 `docs/p31_progress/round_023_20261209.md` 与 `docs/p31_progress/round_012_20261208.md`（原子/组合设计）。**p26 两份 ZIP、`docs/technical_report_draft.md`、`docs/final_handover.md` 禁止改动。**

## 1. 现在到哪一步了

| 项 | 状态 |
|---|---|
| A 榜 | **52.62**（用户口述，未独立核验） |
| 已冻结交付 | p26（两份 ZIP，哈希在 `docs/PROJECT_CONTEXT.md`） |
| 训练语料 | 21 天 adsb.lol 归档（12 月 7 天 + 10 月 7 天 + 9 月 7 天，73 GB，在服务器） |
| 事件模型 | v1 高度专家（hold F1 0.96，超 p26 +6~7pp）；v2 十二类多尺度；**v3 原子模型（15 原子 + 逐点 + 边界 + 几何）窗级宏 F1 0.864** |
| 任务一集成 | 断言图核验器：20 道开发题 17/20 唯一可判，但**未参与开发的 55 题只有 4 题可判** |
| 83 题全量 | 分段 75 题完成，**唯一可判 21/75（28%）**；区域 8 题因证据未绑定全部拒判 |
| A 榜候选 | 已生成：保守覆盖 8 题，其余 292 行沿用 p26（结果包与代码包见 §4） |

## 2. 瓶颈（按影响排序）

1. **顺序链不完整**：留出 55 题里 42 题有未解顺序链（阶段边界缺失、事件重叠）。
2. **共享未知原子**：39 题；高频缺项：定高 19、匀速 15、跑道形 15、八字 12、盘旋 11。
3. **事件过多/重复**：单题事件中位 17 已可接受，但最大仍 137；跨尺度重复未完全收敛。
4. **赛题航迹触发率低**：加速 7.2%/10.7%、减速 7.5%/11.7%（归档标签率 57.5%/67.3%、29.2%/42.6%）；根因是采样稀疏（042 中位间隔 24 s、120 s 窗 0 个）+ 解码连续性。
5. **区域题**：8 题没有把区域访问/违规区间/极值时刻绑定到 P31 断言。
6. **真歧义/证据不足**：024 两条平面顺序都成立；044 最大连续转角 118.27° < 跑道形 150° 门槛。

## 3. 代码地图（P31 新增/修改）

| 文件 | 作用 |
|---|---|
| `scripts/p31_event_dataset.py` | 数据集：`--profile v1_6class / v2_12class / v3_atoms`，`--window-s 180/300`，v3 含 15 原子、逐点、边界、几何、字段掩码 |
| `scripts/p31_train_event.py` | 训练：v1/v2/v3 自动识别；v3 五头（窗/逐点/边界/几何/方向）；`--allow-partial`、`--threshold-sweep`、`--save-preds` |
| `scripts/p31_infer_events.py` | 推理：多尺度窗、v2/v3 解码、事件去重合并、阶段/几何层、盘旋/转弯原始点重拟合；`--window-config A/B`、`--phase-events` |
| `scripts/p31_phase_events.py` | 确定性阶段（直线/巡航/爬升/下降/起飞）+ 形态（跑道形/八字/平行往返）+ 速度阶梯 |
| `scripts/p31_phrase_parser.py` | 题目词 → 原子组合/别名（巡航=直线+保持+匀速 等），输出断言图 |
| `scripts/p31_task1_verify.py` | 断言图核验：闭世界反证、互斥、去重、完全核验优先破并列；`--limit all` 跑 83 题 |
| `scripts/p31_scan_sixday.py` | 六天整航段扫描（平台/台阶/闭合往返/地面转换/机场簇） |
| `scripts/p31_predicates.py` | 实验 A：12 谓词可计算性（v1 判据冻结） |
| `scripts/p31_build_review_cases.py` / `p31_build_review_page.py` | 实验 B 120 窗盲测包与页面 |
| `outputs/p31_event_3day/` | v1/v2/v3 训练摘要与权重（seed1/seed7） |
| `outputs/p31_task1_pilot*` | 20/83 题逐题证据 JSON |
| `outputs/p31_20261208/` | 六天扫描、180 窗盲测包、p26 外部对照 |

## 4. A 榜候选包（已生成）

- `outputs/B01_结果文件_20261209_p31.zip` → `submission.jsonl`（300 行，LF，SHA-256 见 manifest）
- `outputs/Geclaudex_Harness_code_p31_20261209.zip` → p26 代码 + `p31_override/`（覆盖表、证据、`apply_overrides.py`、README）
- 结果：**只覆盖 8 道任务一题**（完全核验且与 p26 不同），其余 292 行保持 p26。

覆盖题号：seg_000025→B、027→A、028→C、033→D、037→A、038→D、042→B、043→D。

**风险**：8 题全部来自开发集 20 题，存在过拟合；无官方标签，正确率未知。若 A 榜 Δ<+0.60，回滚 p26。

## 5. 服务器与复现

```bash
ssh -p 330 -i ~/.ssh/id_ed25519_b01 cj@120.234.94.210
cd /data/cj/b01/p31
py=/home/cj/.conda/envs/b01/bin/python
PYTHONPATH=/data/cj/b01/p31/code/src:/data/cj/b01/p31/code/scripts
```

- 数据：`data/external/globe_history/`（21 天，`.aa`+`.ab`）
- v3 数据：`out/p31_event_v3_6day`（91,674 样本，train 81,463/val 4,430/test 5,781）
- v3 权重：`out/p31_event_v3_6day/run_20261208T142014198084Z/model.pt`（SHA-256 `510dc52b…`）
- 83 题命令：

```bash
PYTHONPATH=/data/cj/b01/p31/code/src:/data/cj/b01/p31/code/scripts \
  $py -B code/scripts/p31_task1_verify.py \
  --questions stage2/task1/01_segment_questions.jsonl \
  --ties p9/task1_ties.json \
  --checkpoint out/p31_event_v3_6day/run_20261208T142014198084Z/model.pt \
  --phase-events --phase-chain gapfill --sparse-fallback off --window-config A \
  --limit all --out out/p31_task1_pilot/round023_C2_all83.json
```

## 6. 接下来的工作（建议顺序）

1. **以 83 题为唯一评估集**（禁止再用 20 题调参）：把 83 题分成开发 40 / 留出 43，所有改动只看留出。
2. **攻顺序链**：阶段边界连续性、事件重叠消解、每原子代表事件上限；目标留出唯一率从 7% 提到 25%。
3. **补高频缺项**：定高/匀速的触发（触发率仅 7~11%）、跑道形/八字的组合规则（044 已证明 118° 转角不足）。
4. **区域 8 题**：把区域访问/违规区间/极值时刻绑定到 P31 事件；否则明确放弃、回滚 p26。
5. **重训（可选）**：若触发率修复后仍低，用赛题风格增广（采样抖动、窗口长度、高度段重采样）重训 v3；合成数据须过真伪门与真实留出。
6. **决策**：留出唯一率 ≥30% 且人工抽检证据精度 ≥80% 再做第二次 A 榜探针；否则保持 p26。

## 7. 红线与合规

- 不改 p26 两份 ZIP、`docs/technical_report_draft.md`、`docs/final_handover.md`；
- 不用外部归档查竞赛航迹身份/反推答案；不人工标注测试答案；
- 推理链路不联网；ODbL 数据不分发；
- 没有出处的数字标“估计”；估计不写成已验证。
