<h1 align="center">SEE2WORK</h1>

<h3 align="center">Benchmarking Working Agents in Realistic Visual Workspaces</h3>

<p align="center">
  <a href="https://see2work.github.io/"><img src="https://img.shields.io/badge/Project-Website-795E9E?style=flat&amp;labelColor=545B69&amp;logo=googlechrome&amp;logoColor=white" alt="See2Work project website"></a>&nbsp;
  <a href="https://huggingface.co/datasets/CostaliyA/See2Work"><img src="https://img.shields.io/badge/Dataset-Hugging%20Face-EABE6E?style=flat&amp;labelColor=545B69&amp;logo=huggingface" alt="See2Work dataset on Hugging Face"></a>&nbsp;
  <a href="https://github.com/CostaliyA/See2Work"><img src="https://img.shields.io/badge/Code-GitHub-4A6E92?style=flat&amp;labelColor=545B69&amp;logo=github&amp;logoColor=white" alt="See2Work code on GitHub"></a>
</p>

<p align="center"><strong>English</strong> · <a href="./README.zh-CN.md">简体中文</a></p>

See2Work tests how well agents use images and video to complete professional tasks.
To turn a video demonstration into an illustrated guide, for example, an agent has to
show readers which part to move first and in which direction.

The benchmark covers 120 tasks across nine occupational domains and 24 scenarios.
Use the evaluator in this repository to score submissions and summarize results across tasks.

![See2Work domains, representative tasks, supporting materials and deliverable formats](assets/see2work-overview.png)

*The left side groups tasks by occupation. The right side shows representative tasks,
with deliverable formats along the bottom.*

## Quick start

Run the examples from the repository root in the same Bash session. Once you download a
task, you can run an agent with Harbor or [score existing outputs](#score-existing-outputs).

To score a submission, specify the model for each judge role in `bindings.json` and write a
Python adapter to call those models. Implement `verify` for content review and
`verify_function` for tasks with functional checks.
[Judge adapter](evaluation/README.md#adapter) · [Model bindings](evaluation/README.md#bindings)

### Download a task

This example downloads the Brompton task with the `hf` CLI and copies the reviewed rubric
into the local task directory. For the original rubric, set `RUBRIC_VERSION=raw`.
To try another task, set `TASK_ID` to its directory name under `tasks/`.
[Rubric versions](https://huggingface.co/datasets/CostaliyA/See2Work#rubric-versions) ·
[Hugging Face CLI guide](https://huggingface.co/docs/huggingface_hub/en/guides/cli#hf-download)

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

### Run a task with Harbor

Restore the files listed in `$TASK_DIR/input-sources.csv` and copy `evaluation/` to
`$TASK_DIR/tests/evaluation/`. Write a script to run the evaluator in Harbor. Linux verifiers
use `tests/test.sh`. The Windows verifier for `regression-testing` uses `tests/test.bat`.
Include the task's `tests/` directory, your adapter and model bindings in the verifier image.
[Restore inputs](https://huggingface.co/datasets/CostaliyA/See2Work#get-the-source-materials) ·
[Set up the verifier](https://huggingface.co/datasets/CostaliyA/See2Work#attach-the-evaluator)

Set `AGENT` and `MODEL` and provide the agent and verifier credentials through the host
environment. Add the model and judge hosts to the agent and verifier allowlists, respectively,
and use a Harbor provider that enforces those rules.
[Harbor run guide](https://docs.harborframework.com/jobs/run-a-job) ·
[Benchmark run configuration](evaluation/README.md#harbor-benchmark-runs)

```bash
harbor run -p "$TASK_DIR" -a "$AGENT" -m "$MODEL" -n 1
```

### Score existing outputs

Use Python 3.10 or later and install the tools your task needs. The Brompton task requires
Cairo to render SVG files. To try the file checks first, follow the
[local example](evaluation/README.md#running).

Set `SUBMISSION` to the agent's output directory and `CONFIG_DIR` to the directory containing
your adapter, model bindings and gate settings. Pass credentials through environment variables.
[Requirements](evaluation/README.md#requirements) · [Gate configuration](evaluation/README.md#gate-configuration)

```bash
SUBMISSION=../outputs
CONFIG_DIR=../see2work-config

python -m pip install -r evaluation/requirements.txt
python evaluation/evaluate.py --task "$TASK_ID" --data-root "$TASK_DIR/tests/data" \
  --submission "$SUBMISSION" --out "../see2work-results/$TASK_ID" \
  --adapter "$CONFIG_DIR/adapter.py" --bindings "$CONFIG_DIR/bindings.json" \
  --config "$CONFIG_DIR/gate.json"
```

The evaluator writes the final score (0 to 1) to `summary.task_score` in `result.json`.
If the value is `null`, see `validation` and `results` to find out why scoring is incomplete.

To combine results for one model and harness, run
`python evaluation/aggregate.py ../see2work-results/*/result.json`.
[Evaluation commands and output format](evaluation/README.md#running)

## Evaluation

The evaluator checks whether the required files open and meet the task's delivery
specifications. It then assesses their content and tests the requested functionality. A
confirmed submission failure during file validation gives the task zero credit.
[Evaluation guide](evaluation/README.md)

- **Rubric Pass Rate (RPR).** Divide all passed items by the total number of scored items
  across tasks. Positive, negative and functional items count equally.
- **Task Success Rate (TSR, All-pass).** Measure the share of tasks that pass every scored item.

## License

The code is available under the Apache License 2.0. The dataset card and each task's source
manifest describe the task materials and their sources.
[Code license](LICENSE) · [Dataset card](https://huggingface.co/datasets/CostaliyA/See2Work)
