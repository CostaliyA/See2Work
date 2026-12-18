<h1 align="center">SEE2WORK</h1>

<h3 align="center">面向真实视觉工作场景的智能体评测</h3>

<p align="center">
  <a href="https://see2work.github.io/"><img src="https://img.shields.io/badge/Project-Website-795E9E?style=flat&amp;labelColor=545B69&amp;logo=googlechrome&amp;logoColor=white" alt="See2Work 项目主页"></a>&nbsp;
  <a href="https://huggingface.co/datasets/CostaliyA/See2Work"><img src="https://img.shields.io/badge/Dataset-Hugging%20Face-EABE6E?style=flat&amp;labelColor=545B69&amp;logo=huggingface" alt="Hugging Face 上的 See2Work 数据集"></a>&nbsp;
  <a href="https://github.com/CostaliyA/See2Work"><img src="https://img.shields.io/badge/Code-GitHub-4A6E92?style=flat&amp;labelColor=545B69&amp;logo=github&amp;logoColor=white" alt="GitHub 上的 See2Work 代码"></a>
</p>

<p align="center"><a href="./README.md">English</a> · <strong>简体中文</strong></p>

See2Work 评测智能体能否根据图片和视频完成实际工作。以绘制操作指南为例，智能体要从演示视频中看出哪个部件先动、往哪个方向转，再用图示把每一步讲清楚。

See2Work 共有 120 项任务，覆盖 9 个职业领域和 24 类场景。本仓库的评测工具可以给交付物打分，并汇总各项任务的评测结果。

![See2Work 的职业领域、代表性任务、配套材料和交付物格式](assets/see2work-overview.png)

*左侧按职业领域整理任务，右侧展示代表性任务，底部列出了交付物的格式。*

## 快速开始

在仓库根目录打开 Bash，后续命令都在这个终端里运行。下载任务后，可以用 Harbor 让智能体作答，也可以直接[给已有交付物打分](#给已有交付物打分)。

评分前，在 `bindings.json` 中为每个评委角色指定模型，并编写 Python 适配器来调用这些模型。用 `verify` 实现内容评审，涉及功能检查的任务还需要实现 `verify_function`。
[评委适配器](evaluation/README.md#adapter) · [模型绑定](evaluation/README.md#bindings)

### 下载一道题

下面的命令通过 `hf` 下载 Brompton 任务，并将审查版评分细则复制到本地任务目录。
如需使用原版评分细则，设置 `RUBRIC_VERSION=raw`。换题时，将 `TASK_ID` 改为数据集 `tasks/` 下对应的目录名。
[评分细则版本](https://huggingface.co/datasets/CostaliyA/See2Work#rubric-versions) ·
[Hugging Face CLI 指南](https://huggingface.co/docs/huggingface_hub/en/guides/cli#hf-download)

```bash
TASK_ID=brompton-folding-graphic
RUBRIC_VERSION=reviewed
DATA_DIR=../see2work-data
TASK_DIR="$DATA_DIR/tasks/$TASK_ID"
RUBRIC="$RUBRIC_VERSION/$TASK_ID/rubric.json"

hf download CostaliyA/See2Work --repo-type dataset \
  --include "tasks/$TASK_ID/**" --include "$RUBRIC" --local-dir "$DATA_DIR" &&
  cp "$DATA_DIR/$RUBRIC" "$TASK_DIR/tests/data/tasks/$TASK_ID/rubric.json"
```

### 用 Harbor 跑一道题

按 `$TASK_DIR/input-sources.csv` 中的清单恢复输入文件，将 `evaluation/` 复制到 `$TASK_DIR/tests/evaluation/`。
在任务目录下编写评测启动脚本。Linux 评测环境使用 `tests/test.sh`，`regression-testing` 任务的 Windows 评测环境使用 `tests/test.bat`。
构建评测镜像时，将任务的 `tests/` 目录、评委适配器和模型绑定文件一起打包。
[恢复输入材料](https://huggingface.co/datasets/CostaliyA/See2Work#get-the-source-materials) ·
[配置评测器](https://huggingface.co/datasets/CostaliyA/See2Work#attach-the-evaluator)

设置 `AGENT` 和 `MODEL`，并通过宿主机环境提供凭据。将模型和评委服务的域名分别加入智能体和评测器的白名单，
并使用支持该配置的 Harbor 环境。
[Harbor 运行指南](https://docs.harborframework.com/jobs/run-a-job) ·
[运行配置](evaluation/README.md#harbor-benchmark-runs)

```bash
harbor run -p "$TASK_DIR" -a "$AGENT" -m "$MODEL" -n 1
```

### 给已有交付物打分

使用 Python 3.10 或更高版本，并安装任务所需的工具。Brompton 任务需要用 Cairo 渲染 SVG。想先检查交付文件，可以参考[本地运行示例](evaluation/README.md#running)。

将 `SUBMISSION` 设为交付物目录。把评委适配器、模型绑定文件和技术检查配置放在同一目录下，将 `CONFIG_DIR` 指向该目录。通过环境变量提供适配器所需的凭据。
[环境依赖](evaluation/README.md#requirements) · [技术检查配置](evaluation/README.md#gate-configuration)

```bash
SUBMISSION=../outputs
CONFIG_DIR=../see2work-config

python -m pip install -r evaluation/requirements.txt
python evaluation/evaluate.py --task "$TASK_ID" --data-root "$TASK_DIR/tests/data" \
  --submission "$SUBMISSION" --out "../see2work-results/$TASK_ID" \
  --adapter "$CONFIG_DIR/adapter.py" --bindings "$CONFIG_DIR/bindings.json" \
  --config "$CONFIG_DIR/gate.json"
```

评分完成后，`result.json` 中的 `summary.task_score` 会给出 0 到 1 之间的分数。如果值为 `null`，可以在 `validation` 和 `results` 中查看评分未完成的原因。

用 `python evaluation/aggregate.py ../see2work-results/*/result.json` 汇总同一个模型和运行框架的评测结果。
[评测命令与输出格式](evaluation/README.md#running)

## 评测

评测器先检查必需文件能否打开、是否符合交付要求，再评估内容并测试指定功能。若确认文件检查失败是
提交本身造成的，整题计 0 分。[评测指南](evaluation/README.md)

- **评分条目通过率（RPR）**。用各任务通过的条目总数除以评分条目总数。正向条目、负向条目和功能检查等权。
- **任务成功率（TSR，也称 All-pass）**。所有评分条目都通过的任务占比。

## 许可证

代码采用 Apache License 2.0。任务材料及其出处见数据卡和各题的来源清单。
[代码许可证](LICENSE) · [数据卡](https://huggingface.co/datasets/CostaliyA/See2Work)
