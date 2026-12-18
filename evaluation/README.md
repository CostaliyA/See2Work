# See2Work evaluation

This directory implements the See2Work scoring protocol.
Each task is scored in three stages:

1. **Artifact validation.** Every required deliverable must exist, open and render (or play),
   and must meet the delivery parameters the task states (page count, frame rate, loudness and
   so on). A confirmed submission failure gives the whole task zero credit. A tool or
   environment problem blocks the task instead; it never counts as a failure.
2. **Content assessment.** Each positive or negative criterion is judged on one designated
   artifact. GPT-6.1-Sol and Haiku 5.5 judge independently; when they agree, their verdict
   stands, and GPT-6-Astra adjudicates disagreements without receiving the earlier judges'
   trajectories. Audio criteria go to Qwen-3.5-Omni-Plus, whose verdict is used directly, with
   no text fallback.
3. **Functional verification.** Agentic checks are run by GPT-6.1-Sol in Codex and Haiku 5.5
   in Claude Code, each operating on an isolated copy of the submission. Agreement sets the
   verdict; GPT-6-Astra judges disagreements independently, without either evaluator's
   trajectory.

Each scored item (positive criterion, negative criterion or agentic check) receives one final
binary verdict and carries equal weight. Validation checks are not scored items. A task's score
is the number of met items divided by K, the number of scored items in its rubric.

## Requirements

- Python 3.10 or newer, and `python -m pip install -r requirements.txt`
  (PyMuPDF, Pillow, defusedxml, CairoSVG, nbformat and ezdxf).
- SVG rendering requires the Cairo system library. Install `libcairo2` on Debian or Ubuntu
  (`apt install libcairo2`) or `cairo` on macOS (`brew install cairo`). On Windows, install
  Cairo through a GTK runtime and add the directory containing the Cairo DLL to `PATH`.
  Check the evaluator environment with `python -c "import cairosvg"`.
  [CairoSVG installation](https://cairosvg.org/documentation/#installation)
- `ffmpeg` and `ffprobe` on `PATH` for audio and video artifacts.
- For Office documents and web pages, either Docker or local renderers:
  - Docker (default): files are rendered in containers without network access. Set the images
    in the gate configuration (see below): `native_container_image` must provide
    `libreoffice`; `browser_container_image` must provide `python3` with Playwright 1.51 or
    later and its Chromium browser.
  - Local renderers: set `"local_renderers": true` in the gate configuration and provide
    `libreoffice` (Office), Playwright 1.51 or later with Chromium (web pages) and Blender (BLEND/GLB)
    in the evaluator environment. Use this where Docker is unavailable, for example inside a
    task's own verifier container. Submission files are then opened by native applications in
    the same environment that holds the judge credentials, so prefer the Docker mode wherever
    the evaluator host can run containers.

A missing tool blocks the affected checks instead of failing the submission.

## Data layout

`--data-root` points to a directory with one folder per task:

```
<data-root>/
  tasks/<task-id>/TASK.md       # the task statement given to the agent
  tasks/<task-id>/rubric.json   # validation checks, criteria and reference cards
  ...                           # reference images and program data named in rubric.json
```

`rubric.json` records the SHA-256 of `TASK.md` (`task_sha256`), and the evaluator refuses to
run when they differ. Paths inside `rubric.json` resolve against `--data-root`. The main
fields are:

| Field | Meaning |
| --- | --- |
| `artifacts` | Deliverable paths, relative to the submission directory |
| `stage1_checks` | Validation checks with `kind` in `exists`, `open`, `render`, `parameters` |
| `criteria` | Criteria with `stage` (2 or 3), `polarity` (`positive`, `negative`, `functional`), `routes`, `target_artifacts` and `requires` |
| `observation_nodes` | Evidence for content review and procedures for functional checks |
| `reference_cards` | Reference text and images shown to judges |
| `rubric_complete` | Only complete rubrics produce a final score |

`pipeline.check_design` documents every structural rule a rubric must satisfy.

## Running

To check the Brompton deliverables locally, [download the task](../README.md#download-a-task),
install the [required tools](#requirements) and set `SUBMISSION` to the directory containing
the PDF, SVG and PNG. Run this example from the repository root.

```bash
TASK_ID=brompton-folding-graphic
TASK_DIR="../see2work-data/tasks/$TASK_ID"
SUBMISSION=../outputs

python evaluation/evaluate.py --task "$TASK_ID" --data-root "$TASK_DIR/tests/data" \
  --submission "$SUBMISSION" --out "../see2work-checks/$TASK_ID"
```

This command checks the files and prepares judge requests in `jobs/` for criteria with
enough evidence. To have the judges score the work, run the
[scoring command](../README.md#score-existing-outputs) with your adapter and model bindings.

The evaluator works on a copy of the submission. Choose an output directory outside the
submission. By default, a missing submission directory raises an input error. Use
`--allow-missing-submission` to treat it as an empty submission that fails validation.

The command exits with code 2 for input errors and 0 when it finishes writing the report.
Read `summary.task_score` in `result.json` to get the outcome.

- A number from 0 to 1 is the final score. A confirmed submission failure during validation
  gives the task a score of 0.
- `null` means scoring is incomplete. Check `summary.gate.status` and `validation` for file
  checks, `results` for individual judgments and `summary.rubric_complete` for rubric status.

To combine results for one model and harness, run
`python evaluation/aggregate.py ../see2work-results/*/result.json` on the reports from the
scoring command. Rubric Pass Rate (RPR) is the share of all scored items that pass.
Task Success Rate (TSR) is the share of tasks that pass every item. Both rates stay `null`
until every task in the group has a final score. The report also shows how often Sol
and Haiku agreed before adjudication.

### Harbor benchmark runs

Restore the task inputs and copy `evaluation/` into the task's `tests/evaluation/` directory.
Write a verifier script that calls `evaluate.py` with the task's `tests/data/` as `--data-root`
and writes the numeric `summary.task_score` to Harbor's `reward.txt`, including a score of 0.
If the score is `null`, report the reason and exit with a nonzero status without creating
the reward file.

Use `tests/test.sh` for Linux verifiers and `tests/test.bat` for Windows verifiers.
The `regression-testing` task uses Windows. Build the verifier image with the task's `tests/`
directory, the required tools, your judge adapter and model bindings.
[Harbor verifier setup](https://docs.harborframework.com/tasks/separate-verifier)

Merge the fields from [`harbor-benchmark.toml`](harbor-benchmark.toml) into the task's
`task.toml`, keeping its image, resources and verifier environment variables. Add the model
API or gateway hosts to the corresponding agent and verifier allowlists. Choose a provider
that enforces both lists.

Set the agent harness to 200 steps and the wall time to 7,200 seconds. End the run when
the agent reaches either limit. Record the harness and its step budget with the results.

### Bindings

Use these role and model names in `bindings.json`. The evaluator marks a criterion as
`blocked` if its judge binding is missing or specifies a different model.

```json
{
  "sol": {"model": "gpt-6.1-sol", "harness": "codex"},
  "haiku": {"model": "haiku-5.5", "harness": "claude-code"},
  "astra": {"model": "gpt-6-astra"},
  "audio_specialist": {
    "model": "qwen-3.5-omni-plus",
    "capabilities": ["native_audio_input", "non_speech_audio_perception", "timestamped_evidence"]
  }
}
```

### Gate configuration

```json
{
  "native_container_image": "<image with libreoffice>",
  "browser_container_image": "<image with python3, playwright and chromium>"
}
```

Without Docker, pass `{"local_renderers": true}` instead. In that mode Office documents are
converted by a locally installed LibreOffice, web pages are rendered by the same
`gates/browser.py` script under the local Playwright, and BLEND/GLB scenes are opened by a
locally installed Blender (with scripts disabled) and rendered to stills. A converted copy is
used, so the submission is never modified.

For GeoPackage and QGIS projects, use a verifier with PyQGIS and the OGR GeoPackage
provider installed. Set `"qgis_python": "/usr/bin/python3"` in the gate configuration
if that interpreter provides PyQGIS, or enable `local_renderers` when the evaluator's
own interpreter provides it. Run the verifier in an isolated offline environment.
QGIS opens a private copy, resolves relative GeoPackage links within the submission
and renders vector layers and print layouts. GeoPackage evidence includes field names,
feature counts and up to 500 rows per table with up to 512 characters per value.

The Notebook check renders source cells and saved outputs. Running the code belongs
to functional verification. The DXF check renders drawing layouts and records layer
and entity information. Externally linked raster images are omitted.

For a ZIP that delivers an offline browser application, declare
`"archive_kind": "browser_app"` on its `open` and `render` checks. The gate
checks archive paths, extracts into a private directory and renders the launch page.
The archive must contain an `.html` or `.htm` file. A missing entry page fails validation.
The gate uses the package instructions, a conventional `index.html` or a single HTML
page to select the entry. If several pages could be the entry, the check is blocked.
The browser reads runtime resources from the extracted
directory at an intercepted local origin, so relative data loads work without a
network listener. The gate reports the launch page and its initial render.

## Adapter

Write the adapter in Python and pass its path to `--adapter`. The evaluator runs this file
as trusted deployment code, so keep it outside the submission. Implement `verify` to call
your content judges and `verify_function` to run functional checks on a private copy of
the submission. If a method is missing, the corresponding criteria are marked `blocked`.
The evaluator saves each request it prepares in `<out>/jobs/`.

For video submissions, `rendered_images` includes timestamped sample frames. A video of up to
16 MiB is also attached under `video` for judges that accept native video. The adapter should
preserve timestamps and deliver the actual attachments to the judge. If a criterion requires
continuous inspection and the available media or sample coverage is insufficient, return a
blocked verdict. An adapter can supply additional clips or observations through `observe`.

For an audio-specialist criterion on an HTML artifact, the built-in observation follows
unambiguous local media and caption references declared by the page. It checks the
frozen submission hashes and attaches the decoded audio with its source interval.
When a page derives the media source at runtime, an adapter can provide the actual
audio observed from the offline player with equivalent provenance. Text or subtitles
by themselves cannot establish what the submission plays.

For a video with an explicit before/after comparison, a reviewer can add
`video_frame_pairs` to the gate configuration. Its keys are stage-2 criterion IDs.
Each value is a list of up to eight pairs, with `before` and `after` entries containing
`seconds` and an optional `box` of `[left, top, right, bottom]` pixels. Select comparable
regions from the designated video as delivered. The judge receives the two decoded
regions, their image difference, and descriptive measurements. The measurements
help check what changed visually, while the rubric still determines the verdict.

A stage-2 video criterion may set `require_verified_video_change` when a claimed change
needs independent corroboration. Reviewers can supply an object instead of a list
for that criterion in `video_frame_pairs`. Use `pairs` as described above and set
`verified_scope` to identify the comparable views and the claimed change they cover.
In each pair, `reference_states` holds `before` and `after` paths to independently captured
baseline and changed images aligned with the selected regions. Store these images
outside the submission. Matching is relative to the distance between the two
reference states. Inconclusive matches do not verify the change. Comparable
side-by-side, sequential and other layouts can use different region selections.

A trusted adapter can instead supply a `video_state_verification` observation for
the designated video, with its frozen `artifact_sha256`, a described `scope`, and
`status` of `changed` or `unchanged`. This lets the reviewer verify the change
with another suitable observation when aligned reference images are unavailable.
Apply `unchanged` only when the comparison covers the claimed change. A missing
or inconclusive verification blocks the criterion. If the judge returns a pass
despite verified unchanged states, the evaluator preserves the original response
and blocks the result. The comparison supports the existing content judgment.

Stage-2 SVG observations include `svg_structure` alongside the rendered image. It records
style-filtered native text, vector shapes, groups and embedded images. Image samples
include referenced crop objects and their native geometry when resolvable, as well as
applicable viewport and image-fit parameters. Check these relationships against the
rendered design. The source counts do not establish what remains visible after clipping
or occlusion and do not expand referenced clones.

```python
def verify(job, selected, context):
    """Judge one stage-2 criterion.

    job: the judge input (task, one criterion, reference cards, submission observations,
         instructions); also saved to <out>/jobs/<criterion>.json.
    selected: {role: binding} for the single judge being called.
    context: {"task_id": ..., "output": <private review directory>}.
    Returns the judge's JSON reply.
    """


def verify_function(job, selected, context):
    """Like verify, for a stage-3 criterion. context["submission"] is a private copy of the
    submission that the judge may operate on. The reply must also report
    observed_initial_state, operation and observed_end_state."""


def observe(node, context):
    """Optional. Replace the built-in stage-2 evidence (rendered pages and frames, decoded
    audio) for one observation node. Return {"status": "ready", "payload": ...} or
    {"status": "blocked", "reason": ...}."""


def native_validate(check, context):
    """Optional. Run an open or render check with your own native application. Return a
    validation report, or None to use the built-in gate."""
```

A judge reply is either

```json
{"status": "resolved", "criterion_id": "...", "judge_model": "...", "verdict": "met",
 "reason": "...", "evidence": [{"artifact": "...", "locator": "...", "observation": "..."}]}
```

or `{"status": "blocked", "criterion_id": "...", "judge_model": "...", "reason": "...",
"missing_evidence": ["..."]}`. Each resolved verdict needs evidence that identifies a
designated artifact and a location within it. When a judge confirms that a specified
error is absent, the verdict is `met` and `checked_scope` must include `artifact`,
`locator` and `"complete": true`. The evaluator marks replies that fail these checks as
`blocked`. Use `judges.instructions(functional=False)` for content review and
`judges.instructions(functional=True)` for functional checks. Both include the JSON
reply format.

### Tools for functional observations

Inside a stage-3 private submission copy, a reviewer can run
`python gates/browser.py <artifact> <output-dir> --interactions '<plan-json>'`.
The plan specifies `record_selector`, an optional `record_key_attribute`, and `cases`
with an `id` and a `control` selected by CSS selector or accessible role and name.
Each case records the actual click and visible records before and after in `browser.json`.
Choose locators from the submitted interface and compare the returned records with the
task's expected membership. The stage-1 render still produces its initial observation
without applying the interaction plan. [Browser tool](gates/browser.py)

For a submitted browser ZIP, the functional runner can use
`gates.browser_archive.extract_browser_application(zip_path, new_private_root)`
and pass the returned page to the browser tool with `--local-root <new-private-root>`.
Identify observations by their page or record inside the submitted ZIP.

An interaction plan for a specific submitted interface can look like this:

```json
{
  "record_selector": "article",
  "record_key_attribute": "id",
  "cases": [
    {"id": "associated", "control": {"role": "button", "name": "Context-associated"}},
    {"id": "unresolved", "control": {"role": "button", "name": "Unresolved"}}
  ]
}
```

For a Blender project with a relevant editable translation control, run
`blender --background --factory-startup --disable-autoexec --python-exit-code 1
--python gates/blender_control_probe.py -- <private.blend> <probe.json> <new-report.json>`.
The plan chooses a scene, initial and measured frames where applicable, the control's
object and axis, and a downstream mesh whose world position or evaluated instances are
measured. Select the control and observable consequence based on the delivered project.
Use the report to support the initial state, operation and observed end state in the
verdict. [Blender tool](gates/blender_control_probe.py)

```json
{
  "scene": "Scene",
  "frame": 60,
  "warmup_from": 1,
  "control": {"object": "Stack Height", "kind": "translation", "axis": "z", "delta": 0.2},
  "target": {"object": "Stack", "measurement": "instances"}
}
```

## Outputs

| Path under `--out` | Contents |
| --- | --- |
| `result.json` | Summary, validation reports, per-criterion results with every judge vote, and trace |
| `jobs/<criterion>.json` | The exact input sent to the judges, with a request fingerprint |
| `judges/<criterion>/<role>/` | Each judge's review directory |
| `stage1/` | Rendered pages, frames and logs from validation |
| `stage2-audio/` | Audio decoded from submitted media for the audio judge |

## Code map

| File | Role |
| --- | --- |
| `evaluate.py` | Command line for one submission: task loading, submission freezing, judge jobs |
| `pipeline.py` | Rubric checks, the three-stage run, verdict validation and task scores |
| `judges.py` | Judge routing and adjudication, fixed judge instructions |
| `aggregate.py` | Command line for pooling task results into RPR, TSR and judge agreement |
| `gates/native.py` | Read-only existence, open and render checks |
| `gates/notebook.py` | Jupyter notebook cells, saved outputs and figures |
| `gates/cad.py` | DXF layout previews, layers and editable entities |
| `gates/gis.py` | GeoPackage tables and relative data links in QGIS projects |
| `gates/qgis_render.py` | Map layers and print layouts rendered with PyQGIS |
| `gates/spec.py` | Delivery parameter measurements |
| `gates/browser.py` | Web page renderer that runs inside the browser container |
| `gates/locked_picture.py` | Frame-order evidence for tasks that must keep the source picture |
| `gates/blender.py` | Blender-side scene inspector and still renderer (started by `gates/native.py`) |

## Tests

```bash
python -m unittest discover -s tests -t .
```

Tests that need FFmpeg are skipped when it is not installed. Set `QGIS_PYTHON` to the
path of a Python interpreter with PyQGIS to include the native map rendering test.
