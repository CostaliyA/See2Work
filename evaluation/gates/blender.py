"""Scene inspector and still renderer; runs inside Blender started by gates/native.py.

Usage: blender --background --factory-startup --disable-autoexec --python blender.py --
<artifact> <out> <submission-root>. The artifact is opened with scripts disabled and never saved.
"""

import json
import math
import sys
from pathlib import Path

import bpy
from mathutils import Vector

REPORT = "SEE2WORK_BLENDER="
artifact, out, root = (Path(x) for x in sys.argv[sys.argv.index("--") + 1 :][:3])
root = root.resolve()


def emit(data):
    print(REPORT + json.dumps(data), flush=True)


def load():
    if artifact.suffix.lower() == ".blend":
        bpy.ops.wm.open_mainfile(filepath=str(artifact), load_ui=False, use_scripts=False)
        if Path(bpy.data.filepath).resolve() != artifact.resolve():
            raise RuntimeError("Blender did not load the requested file")
    else:
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.import_scene.gltf(filepath=str(artifact))


def strips_of(scene):
    editor = scene.sequence_editor
    if not editor:
        return []
    return list(getattr(editor, "strips_all", getattr(editor, "sequences_all", ())))


def resources():
    paths = []
    for image in bpy.data.images:
        if (
            image.users > int(image.use_fake_user)
            and image.source in {"FILE", "SEQUENCE", "MOVIE"}
            and image.filepath
            and not image.packed_file
        ):
            paths.append(image.filepath)
    for collection in (bpy.data.movieclips, bpy.data.sounds, bpy.data.libraries):
        for item in collection:
            if item.filepath and not getattr(item, "packed_file", None):
                paths.append(item.filepath)
    for scene in bpy.data.scenes:
        for strip in strips_of(scene):
            if strip.type in {"MOVIE", "SOUND"}:
                sound = getattr(strip, "sound", None)
                paths.append(getattr(strip, "filepath", "") or getattr(sound, "filepath", ""))
            elif strip.type == "IMAGE":
                paths.extend(
                    str(Path(bpy.path.abspath(strip.directory)) / element.filename)
                    for element in strip.elements
                )
    unresolved = []
    for raw in sorted({x for x in paths if x}):
        target = Path(bpy.path.abspath(raw)).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            unresolved.append(raw)
    return unresolved


def configure(scene, width, height):
    render = scene.render
    render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 16
    scene.cycles.use_denoising = False
    if hasattr(scene.cycles, "time_limit"):
        scene.cycles.time_limit = 120
    render.resolution_x, render.resolution_y = width, height
    render.resolution_percentage = 100
    render.film_transparent = False
    render.image_settings.file_format = "PNG"


def still(scene, name):
    scene.render.filepath = str(out / name)
    bpy.ops.render.render(write_still=True, scene=scene.name)
    return name


def camera_size(scene):
    width = scene.render.resolution_x * scene.render.pixel_aspect_x
    height = scene.render.resolution_y * scene.render.pixel_aspect_y
    scale = 960 / max(width, height, 1)
    return max(2, round(width * scale / 2) * 2), max(2, round(height * scale / 2) * 2)


def overview(scene, meshes):
    points = [o.matrix_world @ Vector(corner) for o in meshes for corner in o.bound_box]
    low = Vector([min(p[i] for p in points) for i in range(3)])
    high = Vector([max(p[i] for p in points) for i in range(3)])
    center = (low + high) / 2
    radius = max(max((p - center).length for p in points), 1e-3)
    if scene.world is None:
        scene.world = bpy.data.worlds.new("see2work-overview")
    sun = bpy.data.objects.new("see2work-sun", bpy.data.lights.new("see2work-sun", "SUN"))
    sun.data.energy = 3
    sun.rotation_euler = (math.radians(50), 0, math.radians(30))
    camera = bpy.data.objects.new("see2work-camera", bpy.data.cameras.new("see2work-camera"))
    camera.data.clip_start = radius * 1e-3
    camera.data.clip_end = radius * 100
    scene.collection.objects.link(sun)
    scene.collection.objects.link(camera)
    scene.camera = camera
    scene.render.use_sequencer = False
    configure(scene, 960, 540)
    distance = radius / math.sin(min(camera.data.angle_x, camera.data.angle_y) / 2) * 1.1
    names = []
    for name, direction in (
        ("overview-front.png", Vector((0.35, -1, 0.4))),
        ("overview-side.png", Vector((1, 0.35, 0.4))),
        ("overview-top.png", Vector((0.001, -0.001, 1))),
    ):
        camera.location = center + direction.normalized() * distance
        camera.rotation_euler = (center - camera.location).to_track_quat("-Z", "Y").to_euler()
        names.append(still(scene, name))
    return names


def main():
    out.mkdir(parents=True, exist_ok=True)
    try:
        load()
    except RuntimeError as exc:
        emit({"error": str(exc)})
        return
    scene = bpy.context.scene
    meshes = [o for o in scene.objects if o.type == "MESH" and not o.hide_render]
    strips = [s for s in strips_of(scene) if not s.mute]
    vertices = sum(len(o.data.vertices) for o in meshes)
    report = {
        "objects": len(bpy.data.objects),
        "mesh_objects": len(meshes),
        "vertices": vertices,
        "cameras": sum(o.type == "CAMERA" for o in bpy.data.objects),
        "scenes": len(bpy.data.scenes),
        "timeline_strips": len(strips),
        "frame_range": [scene.frame_start, scene.frame_end],
        "unresolved_resources": resources(),
        "images": [],
    }
    if artifact.suffix.lower() == ".blend":
        report["has_content"] = bool(report["objects"] or strips)
        report["empty_reason"] = "Blender project has no objects or editable timeline strips"
    else:
        report["has_content"] = bool(meshes and vertices >= 3)
        report["empty_reason"] = "GLB has no renderable mesh geometry"
    if not report["has_content"] or report["unresolved_resources"]:
        emit(report)
        return
    if strips:
        scene.render.use_sequencer = True
        configure(scene, *camera_size(scene))
        middle = (scene.frame_start + scene.frame_end) // 2
        for frame in dict.fromkeys((scene.frame_start, middle)):
            scene.frame_set(frame)
            report["images"].append(still(scene, f"timeline-{frame:05}.png"))
        scene.frame_set(scene.frame_start)
    if scene.camera and meshes:
        scene.render.use_sequencer = False
        configure(scene, *camera_size(scene))
        report["images"].append(still(scene, "scene-camera.png"))
    if meshes:
        report["images"].extend(overview(scene, meshes))
    emit(report)


main()
