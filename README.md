<h1 align="center">SEE2WORK</h1>

<h3 align="center">Benchmarking Working Agents in Realistic Visual Workspaces</h3>

<p align="center">
  <a href="https://arxiv.org/abs/2612.39200"><img src="https://img.shields.io/badge/arXiv-2612.39200-FFADA8?style=flat&amp;labelColor=53617A&amp;logo=arxiv&amp;logoColor=white" width="117" alt="See2Work on arXiv"></a>
  <a href="https://see2work.github.io/"><img src="https://img.shields.io/badge/Project-Page-8FDECD?style=flat&amp;labelColor=53617A&amp;logo=googlechrome&amp;logoColor=white" width="91" alt="See2Work project website"></a>
  <a href="https://github.com/CostaliyA/See2Work"><img src="https://img.shields.io/badge/Code-GitHub-9CCCF8?style=flat&amp;labelColor=53617A&amp;logo=github&amp;logoColor=white" width="89" alt="See2Work code on GitHub"></a>
  <a href="https://huggingface.co/datasets/CostaliyA/See2Work"><img src="https://img.shields.io/badge/Dataset-Hugging%20Face-FFD083?style=flat&amp;labelColor=53617A&amp;logo=huggingface" width="136" alt="See2Work dataset on Hugging Face"></a>
  <a href="https://huggingface.co/papers/2612.39200"><img src="https://img.shields.io/badge/HF-Daily%20Papers-CBB9F6?style=flat&amp;labelColor=53617A&amp;logo=huggingface" width="106" alt="See2Work on Hugging Face Daily Papers"></a>
</p>

<p align="center"><strong>English</strong> · <a href="./README.zh-CN.md">简体中文</a></p>

See2Work tests whether agents can use visual evidence to complete professional work.
The [120 tasks](https://see2work.github.io/#tasks) span **9 occupational domains**
and **24 scenarios**. This repository provides the evaluator that checks the files
agents deliver, from editable 3D scenes to interactive prototypes and finished videos.

<p align="center">
  <a href="#results">Results</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#score-existing-outputs">Scoring</a> ·
  <a href="#run-a-task-with-harbor">Harbor</a>
</p>

![See2Work task distribution, examples of visual source materials and deliverable formats](assets/see2work-overview.png)

## Results

Opus-5.5 with Claude Code passed **68.9% of rubric items**, the highest rate among
the nine configurations. It met every requirement on **14 of 120 tasks**.

| Model (harness) | Rubric pass rate | Task success rate |
| --- | ---: | ---: |
| Opus-5.5 (Claude Code) | **68.9%** | **11.7%** (14/120) |
| GPT-6-Astra (Codex CLI) | 66.7% | 10.0% (12/120) |
| DeepSeek-V4.1-Flash (OpenCode) | 61.7% | 5.0% (6/120) |

For each harness, the table shows the model with the highest rubric pass rate in
the paper (Table 2). Each configuration ran once per task.
[Compare all nine configurations](https://see2work.github.io/#leaderboard).

## Quick start

Run the local example in a fresh Python 3.10+ environment. Use the same Bash session
for all commands. You can try the file checks without Harbor or API keys.

### Install

```bash
git clone https://github.com/CostaliyA/See2Work.git
cd See2Work
python -m pip install -r evaluation/requirements.txt huggingface_hub
```

### Download a task

The [Brompton task](https://huggingface.co/datasets/CostaliyA/See2Work/blob/main/tasks/brompton-folding-graphic/instruction.md)
asks for a poster that shows how to fold a bicycle, an editable SVG and a web preview.

Each task has [two rubric versions](https://huggingface.co/datasets/CostaliyA/See2Work#rubric-versions).
`raw` contains the criteria from the first release. For `reviewed`, we checked each
criterion against the task brief and reference materials, clarified what to assess
in each file and removed duplicate checks.

The [Hugging Face CLI](https://huggingface.co/docs/huggingface_hub/en/guides/cli#hf-download)
example below downloads the task and selects `reviewed`.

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

This download is enough to check a Brompton submission. To have an agent solve the
task, [restore the source materials](#run-a-task-with-harbor) first.

- **Switch rubrics.** Set `RUBRIC_VERSION=raw` to use the original rubric. Use the same
  version for all runs you compare.
- **Switch tasks.** Set `TASK_ID` to the task's directory name under `tasks/`.

### Check the files locally

Start with an empty directory to see how the evaluator reports a missing file.

```bash
CHECK_DIR=$(mktemp -d)
mkdir "$CHECK_DIR/empty"
SUBMISSION="$CHECK_DIR/empty"

python evaluation/evaluate.py --task "$TASK_ID" --data-root "$TASK_DIR/tests/data" \
  --submission "$SUBMISSION" --out "$CHECK_DIR/report"
```

**Expected result** · The terminal shows `gate.status` as `fail` and `task_score`
as `0.0`. The report at `$CHECK_DIR/report/result.json` identifies the missing file.

To check real files, [install Cairo](evaluation/README.md#requirements) for SVG rendering.
Point `SUBMISSION` at the directory containing `folding-guide.pdf`, `parts-annotations.svg`
and `web-graphic.png`. Rerun the Python command with a fresh `--out` directory.

If the files pass, the evaluator writes judge requests to `jobs/` under the output
directory. The score is `null` because this command calls no judges.

## Score existing outputs

Use the same task and rubric you downloaded above. Install the
[tools your task needs](evaluation/README.md#requirements), set `SUBMISSION` to the
agent's output directory and prepare these files in `CONFIG_DIR`.

| File | What to provide |
| --- | --- |
| [`adapter.py`](evaluation/README.md#adapter) | Implement `verify` to call the judges. Add `verify_function` for tasks with functional checks. |
| [`bindings.json`](evaluation/README.md#bindings) | Assign the specified model to each judge role. |
| [`gate.json`](evaluation/README.md#gate-configuration) | Configure the renderers. For Brompton with Cairo installed, you can omit the `--config` line. |

Pass credentials through environment variables. Use a fresh `RESULTS_DIR` for each
model and harness run. The command reruns the file checks before calling the judges.

```bash
SUBMISSION=../outputs
CONFIG_DIR=../see2work-config
RESULTS_DIR=../see2work-results

python evaluation/evaluate.py --task "$TASK_ID" --data-root "$TASK_DIR/tests/data" \
  --submission "$SUBMISSION" --out "$RESULTS_DIR/$TASK_ID" \
  --config "$CONFIG_DIR/gate.json" \
  --adapter "$CONFIG_DIR/adapter.py" --bindings "$CONFIG_DIR/bindings.json"
```

Read `summary.task_score` in `$RESULTS_DIR/$TASK_ID/result.json`. The final score
ranges from 0 to 1. If it is `null`, check `validation` and `results` for the cause.

To [aggregate scores](evaluation/README.md#running), include only reports from the
same run. Record the rubric version, dataset revision and evaluator commit alongside
your results.

```bash
python evaluation/aggregate.py "$RESULTS_DIR"/*/result.json
```

## Run a task with Harbor

1. **Restore the inputs.** Follow the [source instructions](https://huggingface.co/datasets/CostaliyA/See2Work#get-the-source-materials)
   in `$TASK_DIR/input-sources.csv`. Resolve each path relative to the task directory.
2. **Prepare the verifier.** Copy `evaluation/` into `$TASK_DIR/tests/evaluation/`.
   Write a [verifier script](https://huggingface.co/datasets/CostaliyA/See2Work#attach-the-evaluator)
   that runs the evaluator. Use `tests/test.sh` on Linux and `tests/test.bat` for the
   Windows task `regression-testing`. Include the task's `tests/` directory, adapter
   and model bindings in the verifier image.
3. **Report the score.** Write numeric scores, including 0, to `reward.txt`. For
   `null`, exit with a nonzero status without creating the file.
4. **Configure access.** Apply the [benchmark settings](evaluation/README.md#harbor-benchmark-runs)
   to `task.toml`. Allow the agent to reach the model host and the verifier to reach
   the judge hosts. Choose a provider that enforces both allowlists and pass credentials
   through the host environment.

Set `AGENT` and `MODEL` for your [Harbor run](https://docs.harborframework.com/jobs/run-a-job).
To match the paper, limit each run to 200 steps or two hours, whichever comes first.

```bash
harbor run -p "$TASK_DIR" -a "$AGENT" -m "$MODEL" -n 1
```

## Evaluation

The [evaluator](evaluation/README.md) checks that required files open and meet the
delivery specifications. A missing or invalid deliverable gives the task a score of zero.
If the files pass, judges compare their content with the reference evidence and test
requested features on separate copies.

After validation, the task score is the fraction of rubric items met. Positive, negative and functional
items carry equal weight. A negative item passes when inspection confirms that the
specified error is absent.

- **Rubric Pass Rate (RPR)** is the percentage of items met, pooled across all tasks.
- **Task Success Rate (TSR, All-pass)** is the percentage of tasks that pass every item.

## License

The code is available under the [Apache License 2.0](LICENSE). See the
[dataset card](https://huggingface.co/datasets/CostaliyA/See2Work) and each task's
`input-sources.csv` for the sources of the task materials.
