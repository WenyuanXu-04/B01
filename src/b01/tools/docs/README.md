# src/b01/tools 目录说明

承担可追溯的确定性时间与几何计算，保留未确定边界和冲突。

**实际交付状态：时间和区域观测工具可用。P1 新增连续窗口事实和可复用的诊断候选。**

## 先读什么

- [根开发规范](../../../../AGENTS.md)；[统一进度与待办](../../../../docs/PROJECT_CONTEXT.md)。
- [L1 需求、验收与追溯](L1-requirements.md)；[L2 架构与边界](L2-architecture.md)。
- 本模块拥有需求：REQ-28, REQ-29, REQ-30, REQ-49, REQ-50。跨模块需求引用原编号，不重复声明。

[连续事件补充](../continuous_events.py) 供任务二检索使用，沿用原时空观测。合并区间由原样本的相容方向、速度和高度支撑，传统检测窗保留不同的合理起点。

## 输入、输出与联动

- 输入：有来源的观测、时间窗、区域和显式边界策略。
- 输出：精确时间值、窗口观测和带不确定性的区域事实。

| 对接目录 | 对方职责 |
| --- | --- |
| [src/b01/data](../../data/docs/README.md) | 将发布包转换为保留精度、缺失与来源的统一内部对象，并做只读校验。 |
| [scripts](../../../../scripts/docs/README.md) | 提供当前可运行的检查、下载和最小模型实验入口。 |
| [src/b01/tasks](../../tasks/docs/README.md) | 规划三个正式赛题的求解流程。 |
| [src/b01/retrieval](../../retrieval/docs/README.md) | 规划航迹库索引与查询排序，服务任务二。 |
| [tests](../../../../tests/docs/README.md) | 保存独立合成验收与回归测试，不读取官方答案造标签。 |

## 子目录与文件逐项说明

| 相对本目录的位置 | 用途与实际状态 |
| --- | --- |
| [temporal.py](../temporal.py) | 已实现：UTC/相对秒互转、精确绝对时间、显式开闭窗、稳定同刻分组；无法无损转换为微秒时拒绝舍入。 |
| [geometry.py](../geometry.py) | 已实现：简单平面多边形有效性、点内外/边界、观测组区域事实；同刻分歧保持未知。 |
| [kinematics.py](../kinematics.py) | 时间线性插值、距离和净转角、窗口极值、平均高度率、连续区域和数值带区间。 |
| [region_intervals.py](../region_intervals.py) | P13 区域时间轴，保存线性交点和采样夹逼，并单独记录受支持的单采样缺口。 |
| [events.py](../events.py) | 地面与飞行阶段、水平机动、高度和速度变化的诊断候选。区域规则问答与任务二共用。 |
| [event_timeline.py](../event_timeline.py) | P2 为事件添加置信等级、时间夹逼和观测支持区间，按访问范围截取时保留原始起点。 |
| [P10 阶段证据](../../../../scripts/p10_phases.py) | 使用既有平飞、方向和跑道形观测，补充直线平飞与往返巡航，并保留多个观测支持的候选边界。 |
| [event_coverage.py](../event_coverage.py) | P2 补充重复的同向机动、平移后起飞和持续垂直趋势的候选。 |
| [__init__.py](../__init__.py) | 包标记。 |
| `docs/` | 本说明及 L1/L2；文档容器不继续创建 docs/docs。 |
| `AGENTS.md` | 修改本目录前的阅读入口与变更规则。 |

## 现有代码入口索引

以下是源码导航，名称存在不表示已经接入正式任务管线。

| 位置 / 名称 | 作用 |
| --- | --- |
| [geometry.py](../geometry.py) / `GeometryError` | Input is invalid or unsupported under the declared planar model. |
| [geometry.py](../geometry.py) / `PointLocation` | Keep boundary separate from interior and exterior. |
| [geometry.py](../geometry.py) / `BoundaryPolicy` | Caller policy, not a claim about the competition's official convention. |
| [geometry.py](../geometry.py) / `PreparedPolygon` | Validated simple ring; construct with prepare_polygon. |
| [geometry.py](../geometry.py) / `prepare_polygon` | Validate a single ring, rejecting self-intersection and date-line wrapping. |
| [geometry.py](../geometry.py) / `point_location` | Classify an observed coordinate with exact winding-number predicates. |
| [geometry.py](../geometry.py) / `ObservationEvidence` | Trace a location fact and missing-value mask to an original observation. |
| [geometry.py](../geometry.py) / `GroupMembership` | Aggregate only consistent same-time membership; retain uncertainty flags. |
| [geometry.py](../geometry.py) / `SampleStateChange` | Different observed states at two samples, never an exact crossing event. |
| [geometry.py](../geometry.py) / `RegionFacts` | Observed evidence with explicit model, time window and boundary policy. |
| [geometry.py](../geometry.py) / `region_observation_facts` | Compute sample facts; never infer movement between missing/uncertain samples. |
| [temporal.py](../temporal.py) / `TimePrecisionError` | A time cannot be represented by datetime without rounding. |
| [temporal.py](../temporal.py) / `decimal_seconds` | Accept finite exact seconds; refuse floats and bools to avoid coercion. |
| [temporal.py](../temporal.py) / `as_utc` | Require an aware datetime and normalize its represented instant to UTC. |
| [temporal.py](../temporal.py) / `parse_utc` | Parse aware ISO time and reject unrepresentable significant fractions. |
| [temporal.py](../temporal.py) / `absolute_time` | Add exact relative seconds; never silently round below a microsecond. |
| [temporal.py](../temporal.py) / `relative_seconds` | Convert an aware instant to exact decimal seconds relative to start. |
| [temporal.py](../temporal.py) / `absolute_epoch_seconds` | Expose exact sub-microsecond instants as rationals, without datetime loss. |
| [temporal.py](../temporal.py) / `TimeWindow` | Relative-second window with caller-specified endpoint conventions. |
| [temporal.py](../temporal.py) / `TimeGroup` | All observations at one instant, in original relative input order. |
| [temporal.py](../temporal.py) / `select_observations` | Select observed points only, preserving source order and all duplicates. |
| [temporal.py](../temporal.py) / `group_observations` | Return sorted time groups without deleting or resolving observations. |

## 如何运行或验收

从工程根目录按 [根 README 的快速上手](../../../../README.md) 执行。已实现的命令和输入/输出以对应入口说明为准；本目录为空或只管理资产时没有独立启动命令。

不要对占位文件执行后仅凭退出码认定功能成功。运行证据和限制见本模块 L1；官方赛题答案、训练结果、容器和完整任务链尚未因本说明而实现。

## 维护

职责、输入输出、子目录、代码入口或运行方式变化时，同轮更新本说明、受影响 L1/L2、父目录导航和 PROJECT_CONTEXT。新建运行产物目录按身份/用途命名，不为每个缓存或 run 递归建文档。
