# 把 P31 交接包推到 GitHub

本机**没有安装 git，也没有 GitHub token / SSH key**，所以我无法直接推送。下面两种方式任选其一。

## 方式 A：在你自己的机器上推（推荐，最快）

1. 克隆仓库（如果还没有）：

```bash
git clone https://github.com/WenyuanXu-04/B01.git
cd B01
```

2. 解压 `B01_P31_handover_20261209.zip` 到仓库根目录（包内 `docs/`、`scripts/` 路径与仓库一致，直接覆盖/新增）：

```bash
unzip B01_P31_handover_20261209.zip -d .
```

3. 把证据目录一起纳入（`/outputs/**` 被 `.gitignore` 忽略，所以证据放在 `p31_evidence/`，不受影响）：

```bash
git add docs scripts p31_evidence
git status --short
git commit -m "P31: v3 event model, 83-question evaluation and A-board candidate"
git push origin main
```

4. 用 `MANIFEST.json` 校验包内文件哈希：

```bash
python - <<'PY'
import json, hashlib, pathlib
m=json.load(open('MANIFEST.json'))
bad=[k for k,v in m.items() if hashlib.sha256(pathlib.Path(k).read_bytes()).hexdigest()!=v['sha256']]
print('mismatch:', bad)
PY
```

## 方式 B：让我在本机推（需要你提供凭据）

本机没有 git，需要先安装 MinGit（约 40 MB），再用 **Personal Access Token** 推送：

```powershell
# 1) 下载并解压 MinGit（示例版本，按需替换）
# 2) 设置远端为 https://<TOKEN>@github.com/WenyuanXu-04/B01.git
# 3) git add docs scripts p31_evidence && git commit && git push
```

请把 token 通过安全方式提供（不要贴进聊天记录以外的文件）；或者你直接运行方式 A。

## 包内重要文件

| 路径 | 内容 |
|---|---|
| `HANDOVER.md` | 交接说明：状态、瓶颈、代码地图、复现命令、下一步 |
| `docs/p31_progress/` | 000–023 全部轮次记录（含 83 题结果与失败分析） |
| `docs/p31_handover_20261209.md` | 同一份交接文档 |
| `scripts/p31_*.py` | 数据集/训练/推理/解析/核验/扫描全部脚本 |
| `p31_evidence/` | v1/v2/v3 训练摘要、20/83 题逐题证据、A 榜候选结果与代码包、覆盖证据 |
| `MANIFEST.json` | 每个文件的 SHA-256 |

## 注意

- `p31_evidence/Geclaudex_Harness_code_p31_20261209.zip` 是**代码包候选**（p26 代码 + `p31_override`），不是 B 榜端到端求解器；
- A 榜结果只覆盖 8 道任务一题，其余沿用 p26；
- 不要提交 `data/external/` 下的原始归档（ODbL，不分发）。
