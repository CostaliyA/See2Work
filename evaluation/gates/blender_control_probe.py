"""Measure one editable Blender control on a private working copy.

Run with Blender's --background --factory-startup --disable-autoexec and
--python-exit-code 1 flags. Script arguments after -- are the private .blend,
probe JSON, and output JSON. Select an existing control and downstream target
independently of the submission. The file is reopened for each observation
and never saved. This tool supplies evidence; it does not assign a verdict.
"""

import hashlib
import json
import math
import sys
from pathlib import Path

import bpy


AXES = {"x": 0, "y": 1, "z": 2}
MEASUREMENTS = {"instances", "world_position"}
MAX_STEPS = 600
MAX_INSTANCES = 10000
TOLERANCE = 1e-5


def snapshot(artifact, probe, *, change):
    bpy.ops.wm.open_mainfile(filepath=str(artifact), load_ui=False, use_scripts=False)
    if Path(bpy.data.filepath).resolve() != artifact.resolve():
        raise ValueError("Blender did not open the requested project")
    scene = bpy.data.scenes.get(probe["scene"])
    if scene is None:
        raise ValueError("selected scene does not exist")
    control = probe["control"]
    target = probe["target"]
    obj = scene.objects.get(control["object"])
    measured = scene.objects.get(target["object"])
    if obj is None or measured is None:
        raise ValueError("selected control or target is missing from the scene")
    if obj.library is not None or obj.is_property_readonly("delta_location"):
        raise ValueError("selected control is not editable in this project")
    if obj == measured or measured.type != "MESH" or measured.hide_render:
        raise ValueError("select a separate renderable downstream mesh object")

    frame = probe["frame"]
    first = probe.get("warmup_from", frame)
    if not all(type(n) is int for n in (first, frame)):
        raise ValueError("frame and warmup_from must be integer frame numbers")
    if not scene.frame_start <= first <= frame <= scene.frame_end or frame - first >= MAX_STEPS:
        raise ValueError("frame range is outside the scene or exceeds the evaluation limit")
    bpy.context.window.scene = scene
    scene.frame_set(first)
    axis = AXES[control["axis"]]
    original = float(obj.delta_location[axis])
    depsgraph = bpy.context.evaluated_depsgraph_get()
    if change:
        obj.delta_location[axis] = original + control["delta"]
        depsgraph.update()
    for n in range(first + 1, frame + 1):
        scene.frame_set(n)
    depsgraph.update()
    applied = float(obj.delta_location[axis])
    evaluation = obj.evaluated_get(depsgraph)
    return {
        "input_value": original,
        "applied_value": applied,
        "control_world_position": list(evaluation.matrix_world.translation),
        "target": measure(measured, depsgraph, target["measurement"]),
    }


def measure(target, depsgraph, mode):
    if mode == "world_position":
        evaluated = target.evaluated_get(depsgraph)
        return {target.name: list(evaluated.matrix_world.translation)}

    transforms = {}
    for instance in depsgraph.object_instances:
        parent = instance.parent
        if not instance.is_instance or parent is None or parent.original != target:
            continue
        key = f"{instance.object.original.name}:{','.join(map(str, instance.persistent_id))}"
        if key in transforms or len(transforms) >= MAX_INSTANCES:
            raise ValueError("cannot uniquely measure the target's instances within the limit")
        transforms[key] = [float(value) for row in instance.matrix_world for value in row]
    return transforms


def compare(before, after):
    old, new = before.keys(), after.keys()
    deltas = {
        name: max(abs(a - b) for a, b in zip(before[name], after[name]))
        for name in old & new
    }
    changed = {name for name, delta in deltas.items() if delta > TOLERANCE}
    return {
        "before_count": len(old),
        "after_count": len(new),
        "before_sha256": measurement_sha256(before),
        "after_sha256": measurement_sha256(after),
        "changed_count": len(changed),
        "added_count": len(new - old),
        "removed_count": len(old - new),
        "max_component_delta": max(deltas.values(), default=0.0),
        "examples": [
            {"element": name, "before": before.get(name), "after": after.get(name)}
            for name in sorted((new ^ old) | changed)[:8]
        ],
    }


def measurement_sha256(values):
    return hashlib.sha256(json.dumps(values, allow_nan=False, sort_keys=True).encode()).hexdigest()


def file_sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def run(artifact, probe):
    control = probe["control"]
    if control["kind"] != "translation" or control["axis"] not in AXES:
        raise ValueError("probe requires an existing object's delta-location channel")
    delta = control["delta"]
    if type(delta) not in (int, float) or not math.isfinite(delta) or not TOLERANCE < abs(delta) <= 10:
        raise ValueError("delta must be finite, nonzero and within ten Blender units")
    if probe["target"]["measurement"] not in MEASUREMENTS:
        raise ValueError("unknown target measurement")
    baseline = snapshot(artifact, probe, change=False)
    edited = snapshot(artifact, probe, change=True)
    result = compare(baseline.pop("target"), edited.pop("target"))
    input_delta = edited["applied_value"] - baseline["applied_value"]
    control_delta = math.dist(baseline["control_world_position"], edited["control_world_position"])
    if not math.isclose(input_delta, delta, abs_tol=TOLERANCE) or control_delta <= TOLERANCE:
        status = "inconclusive_control_did_not_move"
    elif result["changed_count"] or result["added_count"] or result["removed_count"]:
        status = "changed"
    elif not result["before_count"]:
        status = "inconclusive_no_target_instances"
    else:
        status = "unchanged"
    return {
        "status": status,
        "blender_version": bpy.app.version_string,
        "probe": probe,
        "baseline": baseline,
        "edited": edited,
        "control_world_delta": control_delta,
        "target": result,
        "tolerance": TOLERANCE,
    }


def main():
    artifact, request, report = (Path(arg).resolve() for arg in sys.argv[sys.argv.index("--") + 1:])
    if artifact.suffix.lower() != ".blend" or report in (artifact, request) or report.exists():
        raise ValueError("provide a .blend, a probe JSON, and a new report path")
    probe = json.loads(request.read_text(encoding="utf-8"))
    initial_sha = file_sha256(artifact)
    result = run(artifact, probe)
    if initial_sha != file_sha256(artifact):
        raise ValueError("the private project changed during the probe")
    result["artifact_sha256"] = initial_sha
    report.write_text(json.dumps(result, allow_nan=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
