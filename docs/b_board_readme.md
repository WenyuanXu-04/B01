# Geclaudex_Harness B 榜代码包

本包运行初赛的单模态语义问答和跨模态航迹检索。程序从发布文件重算数值、区域和事件证据，使用赛方提供的 Qwen3-4B-AWQ 网关进行选项判断和候选重排。

## 环境与入口

Dockerfile 使用 Python 3.12。运行端只依赖 Python 标准库。评测入口为 `/app/program/solution/run.sh`。

```sh
mkdir -p output
docker build -t b01-eval .
docker run --rm \
  --env-file .env \
  --mount "type=bind,source=$PWD/input,target=/input,readonly" \
  --mount "type=bind,source=$PWD/output,target=/output" b01-eval
```

`.env` 中的 `LLM_MODEL` 采用赛题指定的标准模型 ID，`LLM_BASE_URL` 与 `LLM_API_KEY` 由评测环境注入。运行时读取容器环境变量。故障回放可在同一入口附加 `--facts-only`。

## 输入与输出

```text
/input/task1/01_segment_questions.jsonl
/input/task1/02_region_questions.jsonl
/input/task2/01_retrieval_questions.jsonl
/input/task2/02_tracks.csv
/output/submission.jsonl
```

任务一结果为单个选项字母。任务二结果为逐题 `top_k` 个库内航迹编号，序号连续且无重复。标准输出包含模型路径、请求数、token 计量和运行耗时。模型网关不可用时，两项任务使用本地证据完成输出。

## 网关响应与时间预算

两个任务共用网关状态。检测到思考块或独立的推理字段时，先从回复移除推理内容，再校验原 JSON 格式。首次检测记录告警，后续请求的输出上限提高至 1,024 token，并增加直接给出结论的指令。思考导致答案缺失或格式不合法时，会在正常重试限额内进行一次严格校验重试。

默认墙钟预算为 600 秒，可用 `--budget-seconds` 调整。程序先完成本地事实和候选计算，写出一份已校验的完整结果，再以模型完成的行更新结果。模型请求在截止前预留最多 5 秒收尾，未完成的行保留确定性结果。标准输出 JSON 的 `wall_budget.fallbacks` 记录两项任务各有多少行因预算降级。预算能限制模型等待，前提是读取、事实计算和写入在评测硬件上能及时完成。
