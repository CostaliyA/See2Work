<h1 align="center">SEE2WORK</h1>

<h3 align="center">面向真实视觉工作场景的智能体评测</h3>

<p align="center">
  <a href="https://arxiv.org/abs/2612.39200"><img src="https://img.shields.io/badge/arXiv-2612.39200-FFADA8?style=flat&amp;labelColor=53617A&amp;logo=arxiv&amp;logoColor=white" width="117" alt="arXiv 上的 See2Work 论文"></a>
  <a href="https://see2work.github.io/"><img src="https://img.shields.io/badge/Project-Page-8FDECD?style=flat&amp;labelColor=53617A&amp;logo=googlechrome&amp;logoColor=white" width="91" alt="See2Work 项目主页"></a>
  <a href="https://github.com/CostaliyA/See2Work"><img src="https://img.shields.io/badge/Code-GitHub-9CCCF8?style=flat&amp;labelColor=53617A&amp;logo=github&amp;logoColor=white" width="89" alt="GitHub 上的 See2Work 代码"></a>
  <a href="https://huggingface.co/datasets/CostaliyA/See2Work"><img src="https://img.shields.io/badge/Dataset-Hugging%20Face-FFD083?style=flat&amp;labelColor=53617A&amp;logo=huggingface" width="136" alt="Hugging Face 上的 See2Work 数据集"></a>
  <a href="https://huggingface.co/papers/2612.39200"><img src="https://img.shields.io/badge/HF-Daily%20Papers-CBB9F6?style=flat&amp;labelColor=53617A&amp;logo=huggingface" width="106" alt="Hugging Face Daily Papers 上的 See2Work 论文"></a>
</p>

<p align="center"><a href="./README.md">English</a> · <strong>简体中文</strong></p>

See2Work 评测智能体能否根据图片和视频中的信息完成专业工作。[120 道题](https://see2work.github.io/#tasks)覆盖 **9 个职业领域**、**24 类工作场景**。本仓库的评测器直接检查智能体交付的文件，包括可编辑的三维场景、交互原型和视频成片。

<p align="center">
  <a href="#实验结果">实验结果</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#给已有交付物打分">正式评分</a> ·
  <a href="#用-harbor-跑一道题">Harbor</a>
</p>

![See2Work 的任务分布、图片与视频素材示例，以及交付文件的格式](assets/see2work-overview.png)

## 实验结果

Opus-5.5 搭配 Claude Code 通过了 **68.9% 的评分条目**，在 9 组配置中排名第一。按整道题计算，这一组合在 120 道题中仅有 **14 道**满足了全部要求。

| 模型（运行框架） | 条目通过率 | 任务成功率 |
| --- | ---: | ---: |
| Opus-5.5（Claude Code） | **68.9%** | **11.7%** (14/120) |
| GPT-6-Astra（Codex CLI） | 66.7% | 10.0% (12/120) |
| DeepSeek-V4.1-Flash（OpenCode） | 61.7% | 5.0% (6/120) |

数据摘自论文表 2。这里列出每种框架下条目通过率最高的模型，每组配置在每道题上运行一次。[查看全部 9 组结果](https://see2work.github.io/#leaderboard)。

## 快速开始

使用 Python 3.10 或更高版本即可在本地试跑，无需 Harbor 或 API 密钥。建议新建一个 Python 虚拟环境，在同一个 Bash 终端里依次运行以下命令。

### 安装

```bash
git clone https://github.com/CostaliyA/See2Work.git
cd See2Work
python -m pip install -r evaluation/requirements.txt huggingface_hub
```

### 下载一道题

[Brompton 任务](https://huggingface.co/datasets/CostaliyA/See2Work/blob/main/tasks/brompton-folding-graphic/instruction.md)要求用海报图解自行车的折叠步骤，同时交付可编辑的 SVG 源文件和网页预览图。

每道题都有[两版评分细则](https://huggingface.co/datasets/CostaliyA/See2Work#rubric-versions)。`raw` 是初版，`reviewed` 是修订版。修订时，我们对照任务说明和参考材料逐项复核，明确了每份交付物要检查的内容，并去掉了重复计分的条目。

下面用 [Hugging Face CLI](https://huggingface.co/docs/huggingface_hub/en/guides/cli#hf-download) 下载任务，选用 `reviewed`。

```bash
TASK_ID=brompton-folding-graphic
RUBRIC_VERSION=reviewed
DATA_DIR=../see2work-data
TASK_DIR="$DATA_DIR/tasks/$TASK_ID"
RUBRIC="$RUBRIC_VERSION/$TASK_ID/rubric.json"

hf download CostaliyA/See2Work --repo-type dataset \
  --include "tasks/$TASK_ID/**" --include "$RUBRIC" --local-dir "$DATA_DIR"
cp "$DATA_DIR/$RUBRIC" "$TASK_DIR/tests/data/tasks/$TASK_ID/rubric.json"
```

下载完成后，就可以检查已有的 Brompton 作品。要让智能体从头作答，还需先[恢复输入材料](#用-harbor-跑一道题)。

- **切换评分细则**　将 `RUBRIC_VERSION` 改为 `raw` 即可使用初版。比较不同评测结果时，请使用同一版评分细则。
- **换一道题**　将 `TASK_ID` 改成数据集 `tasks/` 下对应的目录名。

### 在本地检查文件

先提交一个空目录，看看评测器如何报告缺失的文件。

```bash
CHECK_DIR=$(mktemp -d)
mkdir "$CHECK_DIR/empty"
SUBMISSION="$CHECK_DIR/empty"

python evaluation/evaluate.py --task "$TASK_ID" --data-root "$TASK_DIR/tests/data" \
  --submission "$SUBMISSION" --out "$CHECK_DIR/report"
```

**预期结果**　终端显示 `gate.status` 为 `fail`，`task_score` 为 `0.0`。打开 `$CHECK_DIR/report/result.json`，可以看到缺少的文件名。

检查实际作品时，先[安装 Cairo](evaluation/README.md#requirements) 来渲染 SVG。把 `SUBMISSION` 指向包含 `folding-guide.pdf`、`parts-annotations.svg` 和 `web-graphic.png` 的目录。为 `--out` 指定一个新目录，再运行上面的 Python 命令。

文件检查通过后，评测器会把评审请求写入结果目录下的 `jobs/`。这条命令没有调用评委，因此分数为 `null`。

## 给已有交付物打分

沿用上面下载的任务和评分细则。安装[任务所需的工具](evaluation/README.md#requirements)，将 `SUBMISSION` 指向智能体的交付物目录，在 `CONFIG_DIR` 下准备以下文件。

| 文件 | 用途 |
| --- | --- |
| [`adapter.py`](evaluation/README.md#adapter) | 实现 `verify`，调用评委模型评审内容。需要检查功能时，还要实现 `verify_function`。 |
| [`bindings.json`](evaluation/README.md#bindings) | 按评测协议为每个评委角色指定模型。 |
| [`gate.json`](evaluation/README.md#gate-configuration) | 配置渲染工具。评测 Brompton 任务时，装好 Cairo 即可省略 `--config` 这一行。 |

通过环境变量提供密钥。每次评测一组模型和运行框架时，用新的 `RESULTS_DIR` 存放这一轮的结果。以下命令会重新检查文件，再调用评委打分。

```bash
SUBMISSION=../outputs
CONFIG_DIR=../see2work-config
RESULTS_DIR=../see2work-results

python evaluation/evaluate.py --task "$TASK_ID" --data-root "$TASK_DIR/tests/data" \
  --submission "$SUBMISSION" --out "$RESULTS_DIR/$TASK_ID" \
  --config "$CONFIG_DIR/gate.json" \
  --adapter "$CONFIG_DIR/adapter.py" --bindings "$CONFIG_DIR/bindings.json"
```

打开 `$RESULTS_DIR/$TASK_ID/result.json`，查看 `summary.task_score`。最终得分介于 0 和 1 之间。若为 `null`，可在 `validation` 和 `results` 中查看原因。

[汇总分数](evaluation/README.md#running)时，只使用同一轮评测的报告。记录结果时，请一并注明评分细则版本、数据集版本和评测代码的提交号。

```bash
python evaluation/aggregate.py "$RESULTS_DIR"/*/result.json
```

## 用 Harbor 跑一道题

1. **恢复输入材料**　按 `$TASK_DIR/input-sources.csv` 的清单[获取原始素材](https://huggingface.co/datasets/CostaliyA/See2Work#get-the-source-materials)。清单中的路径都以任务目录为起点。
2. **准备评测环境**　将 `evaluation/` 复制到 `$TASK_DIR/tests/evaluation/`，编写[启动脚本](https://huggingface.co/datasets/CostaliyA/See2Work#attach-the-evaluator)调用评测器。Linux 使用 `tests/test.sh`，Windows 任务 `regression-testing` 使用 `tests/test.bat`。构建评测镜像时，一并打包任务的 `tests/` 目录、评委适配器和模型绑定文件。
3. **写入得分**　脚本将最终得分写入 `reward.txt`，0 分也要写入。如果分数为 `null`，则以非零状态退出，不创建该文件。
4. **配置网络**　按[基准测试配置](evaluation/README.md#harbor-benchmark-runs)更新 `task.toml`。将作答模型和评委服务的域名分别加入智能体和评测器的网络白名单。选择支持这两份白名单的 Harbor 环境，通过宿主机的环境变量提供密钥。

设置 `AGENT` 和 `MODEL` 后[运行 Harbor](https://docs.harborframework.com/jobs/run-a-job)。论文实验中，每道题最多运行 200 步或 2 小时，达到任一上限即停止。

```bash
harbor run -p "$TASK_DIR" -a "$AGENT" -m "$MODEL" -n 1
```

## 评测方式

[评测器](evaluation/README.md)先检查必交文件能否打开、是否符合交付规格。必交文件缺失或不符合规格时，整题计 0 分。检查通过后，评委对照参考材料核查作品内容，并在独立副本上操作，验证任务要求的功能。

任务得分等于通过的条目数除以该题的评分条目总数。正向条目、负向条目和功能检查等权。对于负向条目，评委确认指定错误没有出现，就算通过。

- **评分条目通过率（RPR）** 是所有任务中通过的条目数占评分条目总数的比例。
- **任务成功率（TSR，也称 All-pass）** 是所有条目都通过的任务占任务总数的比例。

## 许可证

代码采用 [Apache License 2.0](LICENSE)。任务素材及其出处见[数据卡](https://huggingface.co/datasets/CostaliyA/See2Work)及各题的 `input-sources.csv`。
