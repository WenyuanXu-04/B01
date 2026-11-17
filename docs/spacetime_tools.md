# 精确时空工具与验证

本工具提供已观测数据的时间和区域事实，不选择题目选项、不生成行为/意图标签，也不生成 submission.jsonl。官方时间和区域口径参照任务书 7、10、16、22–24 页及 stage2 README；下述边界和精度策略为显式工程契约，不冒充官方已确定规则。

## 1. 时间工具

`src/b01/tools/temporal.py` 提供：

- `parse_utc(text)`：解析带时区的扩展 ISO 时间，统一 UTC，拒绝无日期/无时区输入；不解析自然语言题意。
- `absolute_time(start, offset)` 与 `relative_seconds(start, instant)`：绝对时刻和相对秒互转，支持跨日、跨月和负偏移。datetime 不能精确表示时明确报错，不静默舍入。
- `absolute_epoch_seconds(start, offset)`：以 Fraction 保留任意有限十进制偏移对应的精确时间，支持小于微秒的值。
- `TimeWindow(start, end, include_start, include_end)`：调用方必须明确时间窗的两个端点是否包含。时刻和时长不混用。
- `select_observations`：只筛选实际样本，不创建时间窗端点数据。`group_observations` 稳定按时刻分组，保留原行号、完全重复和冲突观测。

读取器的 UTC 解析/CSV 时间差和 `Trajectory.time_at` 已委托相同的公开时间原语，避免重复实现。原始相对秒仍为 Decimal。

## 2. 几何工具

`src/b01/tools/geometry.py` 提供：

- `prepare_polygon(region)`：准备一个简单多边形环，支持凹多边形、顺逆时针和隐式/显式闭合，拒绝自交、非相邻接触/重叠、退化及重复顶点。
- `point_location(lon, lat, polygon)`：结果为 inside、outside、boundary 三类；使用 Fraction 精确方向判定，不用任意浮点 epsilon 把邻近点当边界。
- `region_observation_facts(track, region, window=..., boundary_policy=...)`：生成带数据版本、原始位置、缺失掩码和冲突标志的观测事实。两个关键口径均要求调用者显式传入。

几何模型为“输入经纬度数值平面的直线边界”。不计算米制距离，不将其当成球面大地线。跨度超过 180 度的环、跨日界线解释、多环和洞暂不支持，必须明确报错，不能猜测。

边界策略：

| 显式策略 | 边界点的 membership |
|---|---|
| unresolved | null，保留未明确状态 |
| include | true，明确由调用方选择包含 |
| exclude | false，明确由调用方选择排除 |

同刻观测有内外分歧时，membership 为 null；高度/速度冲突但区域归属一致时，可以保留一致的区域事实，同时标记观测冲突。缺失值不转成 0，不自动删除完全重复观测。

输出的 sample_state_changes 只表示相邻可判定观测的状态改变，两端是样本时刻；不是精确出入事件。遇到未知组不跨过它连推状态。连续进入时刻和停留时长始终为 null，原因是尚未采用连续运动/插值口径。初始样本已在内部不会凭空产生一次进入。

## 3. 合成测试与演示

在工程根目录运行全部测试：

```bash
python -m unittest discover -s tests -p 'test_*.py' -v
```

只运行时空测试可将模式换成 `test_geometry.py`。当前为 27 个时空用例和 23 个数据用例，共 50 个（本轮新增 CSV 时间差精度回归）。用矩形/三角形解析条件核对网格点，并测试凹形、方向/起点变换、边界邻近、无效多边形、跨月和小数精度、同刻冲突、缺失和空窗口。

无需比赛输入的演示：

```bash
python scripts/check_spacetime.py --output outputs/spacetime/demo.json
```

该演示仅使用人工构造的独立轨迹和区域，展示边界未知、冲突未知、原始行号与精确时间，不是比赛测试答案。

## 4. 发布数据兼容性检查

```bash
python scripts/check_spacetime.py --data-root data/raw --stage stage1 --stage stage2 --output outputs/spacetime/local.json
```

该命令只检查真实题目内的时间可表示性和多边形有效性，不计算真实题目的航迹-区域归属，不解析选项或生成答案。检查前后核对源文件指纹。

本地实测：

| 项目 | stage1 | stage2 |
|---|---:|---:|
| 问题数 | 150 | 300 |
| task1 相对时间值 | 38932 | 102545 |
| 可精确 datetime 往返 | 38932 | 75648 |
| 需精确有理数保留的亚微秒偏移 | 0 | 26897 |
| 多边形准备检查 | 265 | 480 |
| 简单平面多边形通过数 | 265 | 480 |

这些是输入兼容性结果，不是官方准确率。26,897 个偏移不强制修正为微秒，直接用精确时间表示及 Decimal 时间窗处理；调用 datetime 接口时明确抛出 TimePrecisionError。

## 5. 服务器复验方式

使用 cj 的独立 Python 3.12 环境，不安装第三方库、不用 GPU：

```bash
cd /home/cj/B01
/home/cj/.conda/envs/b01/bin/python -m unittest discover -s tests -p 'test_*.py' -v
/home/cj/.conda/envs/b01/bin/python scripts/check_spacetime.py --data-root /data/cj/b01/raw --stage stage1 --stage stage2 --output outputs/spacetime/server.json
/home/cj/.conda/envs/b01/bin/python scripts/inspect_data.py --data-root /data/cj/b01/raw --stage stage1 --stage stage2 --output outputs/spacetime/data_regression_server.json
```

本次服务器复验已完成：50 项测试通过；合成演示及发布数据兼容性 JSON 与本地逐字段相同；原数据层全量检查无结构性错误，统计及源文件 manifest 与本地一致。部署快照 9 个文件 SHA-256 核验一致，最后补充的文档另行同步校验。原始输入指纹不变，未安装依赖或使用 GPU。

本地回收报告位于 `outputs/spacetime/server_artifacts/`：`tests_server.log`、`server.json`、`data_regression_server.json`、`deployment_verification.json`；服务器原件位于 `/home/cj/B01/outputs/spacetime/`。

本轮代码采用 Windows SSH 暂存文件后用服务器 rsync 更新，未使用 --delete，旧文件留有备份。此为当前工具无法访问 WSL 的替代传输流程，用户本人仍可继续使用 WSL rsync。

## 6. 参考资料与后续

- [Python Fraction 文档](https://docs.python.org/3.12/library/fractions.html)：Decimal 到 Fraction 的精确表示；当前仅使用 Python 标准库。
- [CGAL 2D Polygon 文档](https://doc.cgal.org/latest/Polygon/group__PkgPolygon2Functions.html)：简单多边形、内部/外部/边界的几何概念；本工程没有安装或调用 CGAL。

待明确官方边界/插值口径后，再决定是否增加连续进入/离开时间和停留时长估计。距离、运动学、自然语言条件解释与模型判断不在本轮实现范围。
