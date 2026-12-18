#!/usr/bin/env python3
"""Evaluate one submission for one task with the See2Work scoring protocol.

A trusted deployment adapter supplies judge models and optional native tools. Without one,
the evaluator writes the judge jobs and reports the criteria as blocked.
"""

import argparse
import base64
import hashlib
import importlib.util
import json
import math
import mimetypes
import os
import shutil
import stat
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

import judges
import pipeline
from gates.native import Blocked, Gate, command, digest, within

VIDEO_SAMPLE_COUNT = 12
MAX_INLINE_VIDEO_BYTES = 16 * 1024**2

JUDGE_FIELDS = (
    "id",
    "stage",
    "necessary_conditions",
    "blocked_if",
    "conditional_rule",
    "procedure",
    "target_artifacts",
    "task_requirement_quote",
    "audio_requirement",
    "event_check_rule",
    "check_object",
    "evidence_locator",
    "decision_checks",
    "example",
    "example_is_illustrative",
    "action",
    "expected_result",
    "comparison_artifacts",
    "professional_focus",
    "assessment_type",
    "coverage_required",
    "polarity",
    "statement",
    "title",
    "error_trigger",
    "allowed_case",
    "required_error_evidence",
    "assessment_scope",
    "scope_exclusions",
    "require_verified_video_change",
)
REFERENCE_FIELDS = (
    "id",
    "summary",
    "source_label",
    "locator",
    "coverage",
    "scope",
    "limits",
    "limitations",
)


def canonical(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def attachment(p, kind, expected=None):
    p = Path(p)
    data = p.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    if expected and sha != expected:
        raise ValueError("attachment hash mismatch")
    return {
        "type": kind,
        "mime_type": mimetypes.guess_type(p.name)[0] or "application/octet-stream",
        "sha256": sha,
        "data_base64": base64.b64encode(data).decode(),
    }


def judge_input(task, criterion, design, observations, data_root):
    refs = []
    for rid in criterion.get("reference_ids", []):
        card = design["reference_cards"][rid]
        ref = {k: card[k] for k in REFERENCE_FIELDS if k in card}
        ref["images"] = [
            {
                **attachment(within(data_root, im["path"]), "reference_image", im["sha256"]),
                "time_seconds": im.get("time_seconds"),
                "source_locator": im.get("source_locator"),
            }
            for im in card.get("images", [])
        ]
        refs.append(ref)
    return {
        "evaluation_scope": {
            "excluded_artifacts": design.get("excluded_artifacts", []),
            "rule": "Score the designated artifact. Use other artifacts only as context.",
        },
        "original_task": task,
        "one_criterion": {k: criterion[k] for k in JUDGE_FIELDS if k in criterion},
        "criterion_reference_text_and_images": refs,
        "required_submission_observations": observations,
    }


def validate_audio_payload(payload, source_sha=None):
    if isinstance(payload, dict):
        if payload.get("type") in ("submission_audio", "submission_video_with_audio"):
            sha = payload.get("sha256")
            if source_sha is not None and source_sha not in (
                sha,
                payload.get("derived_from_submission_sha256"),
            ):
                return False
            try:
                raw = base64.b64decode(payload.get("data_base64", ""), validate=True)
            except (TypeError, ValueError):
                return False
            return bool(raw) and hashlib.sha256(raw).hexdigest() == sha
        return any(validate_audio_payload(value, source_sha) for value in payload.values())
    return isinstance(payload, list) and any(
        validate_audio_payload(value, source_sha) for value in payload
    )


def load_task(task_id, data_root):
    task_dir = within(Path(data_root) / "tasks", task_id)
    design = json.loads((task_dir / "rubric.json").read_text(encoding="utf-8"))
    task_bytes = (task_dir / "TASK.md").read_bytes()
    if hashlib.sha256(task_bytes).hexdigest() != design["task_sha256"]:
        raise ValueError("TASK.md does not match the rubric's task_sha256")
    if design.get("protocol_version") not in pipeline.RUBRIC_VERSIONS:
        raise ValueError("Scoring requires an independent positive, negative and functional rubric")
    task = task_bytes.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    return task, design


def evaluate(
    task_id,
    submission,
    out,
    bindings=None,
    adapter=None,
    config=None,
    *,
    data_root,
    allow_missing_submission=False,
):
    data_root = Path(data_root).resolve()
    task, design = load_task(task_id, data_root)
    submission, out = Path(submission).resolve(), Path(out).resolve()
    if out.is_relative_to(submission):
        raise ValueError("Evaluation output must be outside the submission")
    with TemporaryDirectory(prefix="see2work-submission-") as tmp:
        frozen = Path(tmp) / "submission"
        freeze_submission(submission, frozen, allow_missing_submission)
        return _evaluate_submission(
            task_id, task, design, frozen, out, bindings, adapter, config, data_root
        )


def freeze_submission(submission, destination, allow_missing=False):
    """Copy the submission so evaluation tools never touch the original."""
    if not submission.is_dir():
        if allow_missing and not submission.exists():
            destination.mkdir()
            return
        raise ValueError(f"Submission directory not found: {submission}")
    for root, folders, files in os.walk(submission):
        for name in [*folders, *files]:
            info = (Path(root) / name).lstat()
            reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            if reparse or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                raise ValueError(
                    "Submissions must contain only regular files and folders (no links)"
                )
    shutil.copytree(submission, destination)


def _submission_files(root):
    return {p.relative_to(root).as_posix(): digest(p) for p in root.rglob("*") if p.is_file()}


def _portable(evidence, artifact):
    """Drop host paths from gate evidence so judge jobs are reproducible across runs."""
    evidence = {k: v for k, v in evidence.items() if k not in ("images", "media")}
    fmt = evidence.get("metadata", {}).get("format")
    if isinstance(fmt, dict) and "filename" in fmt:
        evidence["metadata"] = {**evidence["metadata"], "format": {**fmt, "filename": artifact}}
    if "media_members" in evidence:
        evidence["media_members"] = {
            name: _portable(member, name) for name, member in evidence["media_members"].items()
        }
    return evidence


def _video_change_state(criterion, observations, snapshot):
    """Read a trusted, artifact-bound comparison from the actual observation."""
    if not criterion.get("require_verified_video_change"):
        return None
    artifact = criterion["target_artifacts"][0]
    verified = set()
    for observation in observations.values():
        evidence = observation.get(artifact, {}).get("video_state_verification", {})
        scope = evidence.get("scope")
        if evidence.get("artifact_sha256") == snapshot[artifact] and isinstance(scope, str) and scope.strip():
            if evidence.get("status") in ("changed", "unchanged"):
                verified.add(evidence["status"])
    return verified.pop() if len(verified) == 1 else "inconclusive"


def _pair_verification(reports, scope, artifact_sha):
    states = {report.get("state_match", {}).get("status") for report in reports}
    if "changed" in states:
        status = "changed"
    elif states == {"unchanged"}:
        status = "unchanged"
    else:
        status = "inconclusive"
    return {"status": status, "scope": scope, "artifact_sha256": artifact_sha}


def _supported_video_judgment(state, result):
    if state == "unchanged" and result.get("verdict") == "met":
        return {
            **pipeline.blocked("judge's pass conflicts with the verified unchanged video states"),
            "unsupported_judgment": result,
        }
    return result


def _evaluate_submission(
    task_id, task, design, submission, out, bindings, adapter, config, data_root
):
    out.mkdir(parents=True, exist_ok=True)
    (out / "stage1").mkdir(exist_ok=True)
    gate = Gate(submission, Path(mkdtemp(prefix="attempt-", dir=out / "stage1")), config)
    paths = {name: within(submission, name) for name in design["artifacts"]}
    files = _submission_files(submission)
    snapshot = {
        name: files.get(path.relative_to(submission).as_posix(), "MISSING")
        for name, path in paths.items()
    }
    ctx = {
        "submission": str(submission),
        "output": str(out),
        "task_id": task_id,
        "snapshot": snapshot,
        "design": design,
    }
    video_cache = {}
    html_audio_cache = {}
    pair_cache = {}
    frame_pairs = (config or {}).get("video_frame_pairs", {})

    def validate(check):
        report = None
        artifact = check["artifact"]
        native = check["kind"] in ("open", "render")
        if native and adapter and hasattr(adapter, "native_validate"):
            report = adapter.native_validate(check, ctx)
        if report is None:
            report = gate(check)
        pipeline.validate_report(report)
        if report["status"] != "blocked" and report["artifact_sha256"] != snapshot[artifact]:
            gate.cache.pop(artifact, None)
            return pipeline.blocked("validation report does not match the frozen artifact")
        if native and report["status"] == "pass":
            gate.cache[artifact] = report
        return report

    def observe(node):
        if adapter and hasattr(adapter, "observe"):
            return adapter.observe(node, ctx)
        data = {}
        criterion = next(c for c in design["criteria"] if c["id"] == node["criterion_id"])
        for a in dict.fromkeys(node["target_artifacts"] + node.get("comparison_artifacts", [])):
            if a not in gate.cache or gate.cache[a]["status"] != "pass":
                continue
            raw = gate.cache[a]["evidence"]
            ev = _portable(raw, a)
            ev["rendered_images"] = [
                attachment(p, "submission_image") for p in raw.get("images", [])
            ]
            if media := raw.get("media"):
                sha = snapshot[a]
                if sha not in video_cache:
                    video_cache[sha] = _video(gate.out, Path(media), raw.get("metadata", {}), sha)
                frames, video = video_cache[sha]
                ev["rendered_images"].extend(frames)
                ev.update(video)
                if "audio_specialist" in criterion["routes"]:
                    ev["audio"] = _audio(out, media, sha)
                if criterion.get("reference_program_data"):
                    reference = within(data_root, criterion["reference_program_data"][0])
                    ev["locked_picture_comparison"] = _locked_picture(out, media, reference, sha)
                if a in criterion["target_artifacts"] and (plan := frame_pairs.get(criterion["id"])):
                    from gates.video_pairs import compare_frame_pairs

                    pairs = plan["pairs"] if isinstance(plan, dict) else plan
                    key = (criterion["id"], sha)
                    if key not in pair_cache:
                        reports = compare_frame_pairs(media, pairs, mkdtemp(prefix="frame-pairs-", dir=out))
                        for report in reports:
                            report["images"] = {
                                stage: attachment(path, f"selected_video_region_{stage}")
                                for stage, path in report["images"].items()
                            }
                        pair_cache[key] = reports
                    ev["selected_frame_pairs"] = pair_cache[key]
                    if isinstance(plan, dict) and "verified_scope" in plan:
                        scope = plan["verified_scope"]
                        if not isinstance(scope, str) or not scope.strip():
                            return pipeline.blocked("verified video comparison requires a described scope")
                        if digest(Path(media)) != sha:
                            return pipeline.blocked("verified video comparison needs the designated media bytes")
                        ev["video_state_verification"] = _pair_verification(
                            pair_cache[key], scope, sha,
                        )
            if (a in criterion["target_artifacts"] and "audio_specialist" in criterion["routes"]
                    and Path(a).suffix.lower() in {".html", ".htm"}):
                from gates.html_audio import observe_html_audio

                if a not in html_audio_cache:
                    try:
                        html_audio_cache[a] = observe_html_audio(
                            submission, paths[a], snapshot[a], files, out, attachment,
                        )
                    except Blocked as exc:
                        html_audio_cache[a] = pipeline.blocked(str(exc))
                ev["linked_audio"] = html_audio_cache[a]
            data[a] = ev
        if data:
            return {"status": "ready", "payload": data}
        return pipeline.blocked("no rendered submission evidence")

    def verify(c, observations, selected):
        job = judge_input(task, c, design, observations, data_root)
        job["instructions"] = judges.instructions(c["stage"] == 3)
        if c["stage"] == 2:
            job["request"] = judges.CONTENT_REQUEST
        else:
            job["functional_checks"] = [
                {
                    k: node[k]
                    for k in ("procedure", "target_artifacts", "comparison_artifacts")
                    if k in node
                }
                for node in design["observation_nodes"]
                if node["id"] in c["requires"]
            ]
        fingerprint = hashlib.sha256(canonical({"job": job, "snapshot": files})).hexdigest()
        saved = {
            "request_sha256": fingerprint,
            "submission_sha256": snapshot,
            "routes": c["routes"],
            "payload": job,
        }
        dest = out / "jobs" / f"{c['id']}.json"
        dest.parent.mkdir(exist_ok=True)
        dest.write_text(json.dumps(saved, ensure_ascii=False, indent=2), encoding="utf-8")
        if c["stage"] == 2 and "audio_specialist" in c["routes"]:
            target = c["target_artifacts"][0]
            if not validate_audio_payload(observations, snapshot[target]):
                reason = html_audio_cache.get(target, {}).get(
                    "reason", "actual audio attachment from the scored submission artifact is required",
                )
                return pipeline.blocked(reason)
        video_state = _video_change_state(c, observations, snapshot)
        if video_state == "inconclusive":
            return pipeline.blocked("verified comparison of the visible video states is missing or inconclusive")
        result = judges.judge(
            job, c, bindings or {}, adapter, submission, task_id, output_root=out / "judges"
        )
        return _supported_video_judgment(video_state, result)

    result = pipeline.run(design, validate, observe, verify, bindings)
    if _submission_files(submission) != files:
        raise ValueError("An evaluation tool modified the frozen submission")
    result["submission_files_sha256"] = files
    result["submission_sha256"] = snapshot
    (out / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return result


def _video(out, media, metadata, artifact_sha):
    stream = next(
        (
            s
            for s in metadata.get("streams", [])
            if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    if stream is None:
        return [], {}

    duration = None
    for value in (stream.get("duration"), metadata.get("format", {}).get("duration")):
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(seconds) and seconds > 0:
            duration = seconds
            break
    interval = duration / VIDEO_SAMPLE_COUNT if duration is not None else 1.0
    with TemporaryDirectory(prefix="video-", dir=out) as work:
        directory = Path(work)
        command(
            [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-i",
                media,
                "-map",
                "0:V:0",
                "-vf",
                f"setpts=PTS-STARTPTS,fps={1 / interval:.12g}:start_time=0,"
                "scale=640:640:force_original_aspect_ratio=decrease:force_divisible_by=2",
                "-start_number",
                "0",
                "-frames:v",
                VIDEO_SAMPLE_COUNT,
                directory / "frame-%02d.jpg",
            ]
        )
        frames = [
            {
                **attachment(p, "submission_image"),
                "time_seconds": round(index * interval, 6),
                "derived_from_submission_sha256": artifact_sha,
            }
            for index, p in enumerate(sorted(directory.glob("frame-*.jpg")))
        ]
    if not frames:
        raise Blocked("could not extract viewable frames from the submitted video")
    evidence = {
        "video_coverage": {"duration_seconds": duration, "frame_interval_seconds": interval}
    }
    if media.stat().st_size <= MAX_INLINE_VIDEO_BYTES:
        evidence["video"] = attachment(media, "submission_video", artifact_sha)
    return frames, evidence


def _audio(out, media, artifact_sha):
    audio_path = out / "stage2-audio" / f"audio-{artifact_sha}.wav"
    audio_path.parent.mkdir(exist_ok=True)
    if not audio_path.exists():
        with TemporaryDirectory(dir=audio_path.parent) as work:
            decoded = Path(work) / "audio.wav"
            command(
                ["ffmpeg", "-v", "error", "-nostdin", "-i", media, "-map", "0:a:0", "-vn"]
                + ["-c:a", "pcm_f32le", decoded]
            )
            decoded.replace(audio_path)
    audio = attachment(audio_path, "submission_audio")
    audio["derived_from_submission_sha256"] = artifact_sha
    return audio


def _locked_picture(out, media, reference, artifact_sha):
    from gates.locked_picture import compare

    key = hashlib.sha256(canonical([artifact_sha, digest(reference)])).hexdigest()
    cached = out / f"locked-picture-comparison-{key}.json"
    if not cached.exists():
        comparison = compare(media, reference)
        cached.write_text(json.dumps(comparison, ensure_ascii=False, indent=2), encoding="utf-8")
    return json.loads(cached.read_text(encoding="utf-8"))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--task", required=True, help="task ID under <data-root>/tasks/")
    p.add_argument("--submission", required=True, help="directory with the agent's outputs")
    p.add_argument("--out", required=True, help="result directory (outside the submission)")
    p.add_argument(
        "--data-root",
        required=True,
        help="directory containing tasks/<id>/{TASK.md,rubric.json} and reference files",
    )
    p.add_argument("--bindings", help="JSON file mapping judge roles to models")
    p.add_argument("--adapter", help="trusted Python file implementing the judge adapter")
    p.add_argument("--config", help="JSON file with gate settings such as container images")
    p.add_argument(
        "--allow-missing-submission",
        action="store_true",
        help="score a missing submission directory as an empty submission",
    )
    a = p.parse_args(argv)
    adapter = None
    if a.adapter:
        # The adapter is trusted deployment code; never load code from a submission.
        spec = importlib.util.spec_from_file_location("deployment_adapter", a.adapter)
        adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(adapter)

    def load(path):
        return json.loads(Path(path).read_text(encoding="utf-8")) if path else {}

    try:
        r = evaluate(
            a.task,
            a.submission,
            a.out,
            load(a.bindings),
            adapter,
            load(a.config),
            data_root=a.data_root,
            allow_missing_submission=a.allow_missing_submission,
        )
    except (OSError, KeyError, ValueError) as exc:
        print(f"evaluation error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(r["summary"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
