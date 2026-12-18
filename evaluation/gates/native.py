"""Stage-1 artifact checks (existence, opening, rendering); submissions are only read."""

import csv
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import textwrap
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path


class Blocked(Exception):
    pass


class Invalid(Exception):
    pass


BLENDER_REPORT = "SEE2WORK_BLENDER="
IMAGE_FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".gif": "GIF", ".webp": "WEBP"}
VIDEO_FORMATS = {".mp4", ".mov", ".m4v"}
AUDIO_FORMATS = {".wav", ".mp3", ".flac", ".ogg"}


def digest(p):
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1048576), b""):
            h.update(b)
    return h.hexdigest()


def within(root, name):
    p = (root / name).resolve()
    if not p.is_relative_to(root.resolve()):
        raise Invalid("artifact escapes submission directory")
    return p


def command(args, timeout=300):
    if not shutil.which(str(args[0])):
        raise Blocked("tool unavailable: " + str(args[0]))
    try:
        r = subprocess.run(list(map(str, args)), capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Blocked("tool timeout; not proof of invalid submission")
    if r.returncode:
        stderr = r.stderr.decode(errors="replace")[-1500:]
        if Path(str(args[0])).stem.lower() in {"ffmpeg", "ffprobe"}:
            if "-abort_on" in args and "Empty output stream" in stderr:
                raise Invalid("required media stream contains no decodable frames")
            if "Invalid data found when processing input" in stderr or "moov atom not found" in stderr:
                raise Invalid("media parser/decoder confirms invalid input: " + stderr)
        raise Blocked("tool returned error requiring diagnosis: " + stderr)
    return r.stdout


def _svg_structure(root):
    from cairosvg.colors import color
    from cairosvg.helpers import paint

    definitions = {
        "clipPath", "defs", "desc", "filter", "linearGradient", "marker",
        "mask", "metadata", "pattern", "radialGradient", "script", "style", "symbol", "title",
    }
    vector_tags = {"circle", "ellipse", "line", "path", "polygon", "polyline", "rect"}
    text_tags = {"a", "text", "textPath", "tspan"}
    raster_types = {"image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp", "image/tiff"}
    sample_limit, text_limit = 48, 160
    image_limit, crop_limit, shape_limit = 16, 4, 6
    counts = {
        "native_text_elements": 0,
        "groups_with_native_content": 0,
        "embedded_raster_images": 0,
        "other_images": 0,
        "use_elements": 0,
        "vector_elements_with_markers": 0,
        "vector_types": {},
    }
    samples = []
    image_editing = []
    clip_definitions = {}
    clip_geometry = {}

    stack = [root]
    while stack:
        node = stack.pop()
        if node.tag in {"desc", "metadata", "script", "style", "title"}:
            continue
        if node.tag == "clipPath" and node.get("id"):
            reference = node["id"]
            clip_definitions[reference] = None if reference in clip_definitions else node
        stack.extend(node.children)

    def zero(value):
        try:
            return float(value.strip().lower().rstrip("abcdefghijklmnopqrstuvwxyz%")) <= 0
        except ValueError:
            return False

    def excluded(node):
        return node.tag in definitions or node.get("display") == "none" or zero(node.get("opacity", "1"))

    def visible(node):
        return node.get("visibility") not in ("hidden", "collapse")

    def has_paint(value):
        server, fallback = paint(value)
        return bool(server) or color(fallback)[3] > 0

    def painted(node):
        fill = node.get("fill", "none" if node.tag == "line" else "black")
        stroke = node.get("stroke", "none")
        return (
            not zero(node.get("fill-opacity", "1")) and has_paint(fill)
        ) or (
            not zero(node.get("stroke-opacity", "1"))
            and not zero(node.get("stroke-width", "1"))
            and has_paint(stroke)
        )

    def text_parts(node):
        if node.tag not in text_tags or excluded(node):
            return
        if visible(node) and not zero(node.get("font-size", "1")) and painted(node) and node.text:
            yield node.text
        for child in node.children:
            yield from text_parts(child)

    def attributes(node, keys):
        return {key: node[key][:96] for key in keys if key in node}

    def geometry(definition):
        shapes = []
        count = 0
        remaining = list(reversed(definition.children))
        while remaining:
            child = remaining.pop()
            if excluded(child):
                continue
            if child.tag in vector_tags and visible(child):
                count += 1
                if len(shapes) < shape_limit:
                    shapes.append({
                        "type": child.tag,
                        "attributes": attributes(child, (
                            "d", "points", "x", "y", "width", "height", "rx", "ry",
                            "cx", "cy", "r", "x1", "y1", "x2", "y2", "transform",
                        )),
                    })
            remaining.extend(reversed(child.children))
        return {
            "units": definition.get("clipPathUnits", "userSpaceOnUse")[:32],
            "definition_attributes": attributes(definition, ("transform",)),
            "native_vector_shapes": count,
            "shape_samples": shapes,
            "shape_samples_truncated": count > len(shapes),
        }

    def crop_context(node, path):
        ref = node.get("clip-path", "").strip()
        if ref.startswith("url(") and ref.endswith(")"):
            link = ref[4:-1].strip().strip("\"'")
            if link.startswith("#"):
                reference = link[1:]
                definition = clip_definitions.get(reference)
                if definition is not None and reference not in clip_geometry:
                    clip_geometry[reference] = geometry(definition)
                yield {
                    "kind": "clip_path",
                    "applied_at": path[-96:],
                    "reference": reference[:64],
                    "resolved": definition is not None,
                    "geometry": clip_geometry.get(reference),
                }
        if node.tag == "svg" and path != "svg":
            yield {
                "kind": "nested_viewport",
                "applied_at": path[-96:],
                "overflow": node.get("overflow", "hidden")[:32],
                "attributes": attributes(node, ("x", "y", "width", "height", "viewBox", "preserveAspectRatio")),
            }

    def visit(node, path, groups=(), crops=()):
        if excluded(node):
            return False
        if node.tag == "g":
            groups = (*groups[-2:], (node.get("id") or path)[-64:])
        crops = (*crops, *crop_context(node, path))[-crop_limit:]
        native = False
        if node.tag == "text":
            excerpt = ""
            for part in text_parts(node):
                if not excerpt:
                    part = part.lstrip()
                excerpt += part[:text_limit - len(excerpt)]
                if len(excerpt) >= text_limit:
                    break
            if excerpt.strip():
                native = True
                counts["native_text_elements"] += 1
                if len(samples) < sample_limit:
                    samples.append({
                        "locator": path[-96:],
                        "id": node.get("id", "")[:64],
                        "groups": list(groups),
                        "text": " ".join(excerpt.split()),
                    })
        elif visible(node) and node.tag in vector_tags and painted(node):
            native = True
            types = counts["vector_types"]
            types[node.tag] = types.get(node.tag, 0) + 1
            if any(node.get(key, "none") != "none" for key in (
                "marker", "marker-start", "marker-mid", "marker-end"
            )):
                counts["vector_elements_with_markers"] += 1
        elif visible(node) and node.tag == "image":
            prefix = (node.get_href() or "")[:96].partition(",")[0].partition(";")[0].lower()
            key = (
                "embedded_raster_images" if prefix.startswith("data:")
                and prefix[5:] in raster_types else "other_images"
            )
            counts[key] += 1
            if len(image_editing) < image_limit:
                image_editing.append({
                    "locator": path[-96:],
                    "id": node.get("id", "")[:64],
                    "groups": list(groups),
                    "source_kind": "raster_data" if key == "embedded_raster_images" else "other_image",
                    "placement": attributes(node, ("x", "y", "width", "height", "preserveAspectRatio", "transform")),
                    "nearest_crop_context": list(crops),
                })
        elif visible(node) and node.tag == "use":
            counts["use_elements"] += 1
        for i, child in enumerate(node.children, 1):
            native = visit(child, f"{path}/{i}", groups, crops) or native
        if native and node.tag == "g":
            counts["groups_with_native_content"] += 1
        return native

    visit(root, "svg")
    return {
        "style_visible_counts": counts,
        "native_text_samples": samples,
        "native_text_samples_truncated": counts["native_text_elements"] > len(samples),
        "image_editing_samples": image_editing,
        "image_editing_samples_truncated": counts["embedded_raster_images"] + counts["other_images"] > len(image_editing),
        "scope": (
            "Source objects filtered by SVG display, visibility, and opacity. "
            "Image samples show up to four nearest declared local clip or nested viewport contexts. "
            "Use the accompanying render for location and visibility; counts do not measure "
            "effective cropping, occlusion, viewport bounds, or cloned objects."
        ),
    }


def _check_media_format(ext, meta):
    container = meta.get("format", {})
    name = container.get("format_name")
    if not name:
        raise Blocked("ffprobe did not identify the media container")
    formats = name.split(",")
    streams = meta.get("streams", [])
    if ext in AUDIO_FORMATS:
        if ext[1:] not in formats:
            raise Invalid(f"expected {ext} audio, detected {name}")
        if not any(s.get("codec_type") == "audio" for s in streams):
            raise Invalid("audio file has no audio stream")
        return

    # FFprobe reports one shared demuxer name for QuickTime, MP4 and 3GP.
    brand = container.get("tags", {}).get("major_brand", "").strip().lower()
    expected = "mov" if ext == ".mov" else "mp4"
    if expected not in formats and not (ext == ".m4v" and "m4v" in formats):
        raise Invalid(f"expected {ext} video, detected {name}")
    if brand and ext == ".mov" and brand != "qt":
        raise Invalid(f"expected QuickTime video, detected {brand}")
    if ext != ".mov" and (brand == "qt" or brand.startswith(("3gp", "3g2"))):
        raise Invalid(f"container brand {brand} does not match {ext}")
    for stream in streams:
        flags = stream.get("disposition", {})
        if stream.get("codec_type") == "video" and not (
            flags.get("attached_pic") or flags.get("timed_thumbnails")
        ):
            return
    raise Invalid("a video stream is required; cover art and thumbnails do not count")


def _render_text(text, out, config):
    # Render the full text as pages; the file is shown as data and never executed.
    import pymupdf as fitz

    lines = []
    for line in text.splitlines():
        lines.extend(
            textwrap.wrap(line, width=55, replace_whitespace=False, drop_whitespace=False)
            or [""]
        )
    pdf = out / "data-view.pdf"
    with fitz.open() as document:
        for i in range(0, max(1, len(lines)), 45):
            page = document.new_page(width=720, height=1000)
            spare = page.insert_textbox(
                fitz.Rect(24, 24, 696, 976),
                "\n".join(lines[i : i + 45]),
                fontname="china-s",
                fontsize=10,
            )
            if spare < 0:
                raise Blocked("text renderer overflow; no truncation accepted")
        document.save(pdf)
    result = inspect(pdf, out / "pages", config)
    result.update(
        text=text,
        method="complete structured text/data view",
        render_representation="text-data",
    )
    return result


def inspect(p, out, config):
    out.mkdir(parents=True, exist_ok=True)
    ext = p.suffix.lower()
    if not p.is_file():
        raise Invalid("required artifact is missing")
    if not p.stat().st_size:
        raise Invalid("required artifact is empty")
    if ext == ".pdf":
        try:
            import pymupdf as fitz

            with fitz.open(p) as d:
                if not d.is_pdf or d.needs_pass or not len(d):
                    raise Invalid("PDF has no readable pages")
                texts = []
                images = []
                for i, page in enumerate(d):
                    dst = out / f"page-{i + 1:04}.png"
                    page.get_pixmap(matrix=fitz.Matrix(1, 1)).save(dst)
                    images.append(str(dst))
                    texts.append(page.get_text())
            return {
                "images": images,
                "texts": texts,
                "pages": len(images),
                "method": "all PDF pages rendered",
            }
        except ImportError:
            raise Blocked("PyMuPDF unavailable")
        except (RuntimeError, ValueError) as e:
            raise Invalid("PDF parse/render failure: " + str(e))
    if ext in IMAGE_FORMATS:
        try:
            from PIL import Image

            with Image.open(p) as im:
                if im.format != IMAGE_FORMATS[ext]:
                    raise Invalid(f"expected {IMAGE_FORMATS[ext]} image, detected {im.format}")
                size = im.size
                images = []
                for i in range(getattr(im, "n_frames", 1)):
                    im.seek(i)
                    im.load()
                    dst = out / f"frame-{i:04}.png"
                    im.convert("RGBA").save(dst)
                    images.append(str(dst))
            return {"images": images, "size": size, "method": "all image/animation frames decoded"}
        except ImportError:
            raise Blocked("Pillow unavailable")
        except (OSError, ValueError) as e:
            raise Invalid("image decode failure: " + str(e))
    if ext in VIDEO_FORMATS or ext in AUDIO_FORMATS:
        meta = json.loads(
            command(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", p])
        )
        _check_media_format(ext, meta)
        log = command(
            [
                "ffmpeg",
                "-v",
                "error",
                "-xerror",
                "-abort_on",
                "empty_output_stream",
                "-nostdin",
                "-i",
                p,
                "-map",
                "0:V" if ext in VIDEO_FORMATS else "0:V?",
                "-map",
                "0:a?",
                "-f",
                "null",
                "-",
            ],
            timeout=900,
        )
        (out / "media.json").write_text(json.dumps(meta), encoding="utf-8")
        return {
            "metadata": meta,
            "decode_log": log.decode(errors="replace"),
            "media": str(p),
            "method": "complete video/audio decode; not semantic judging",
        }
    if ext == ".svg":
        try:
            from defusedxml import ElementTree as safeET

            root = safeET.parse(p).getroot()
            if root.tag.split("}")[-1] != "svg":
                raise Invalid("root is not SVG")
            # Remote references are not allowed in the offline gate renderer.
            for e in root.iter():
                for key, val in e.attrib.items():
                    if key.endswith("href") and not val.startswith(("#", "data:")):
                        raise Blocked("SVG external resource requires isolated native renderer")
            source = p.read_text(encoding="utf-8", errors="replace")
            if "@import" in source or "url(http" in source:
                raise Blocked("SVG remote CSS requires isolated renderer")
            import cairosvg
            from cairosvg.parser import Tree

            cairosvg.svg2png(url=str(p), write_to=str(out / "svg.png"), unsafe=False)
            return {
                "images": [str(out / "svg.png")],
                "elements": sum(1 for _ in root.iter()),
                "svg_structure": _svg_structure(Tree(url=str(p), unsafe=False)),
                "method": "SVG parsed and rendered",
            }
        except ImportError:
            raise Blocked("SVG renderer unavailable")
        except ET.ParseError as e:
            raise Invalid("invalid SVG XML: " + str(e))
    if ext in [".csv", ".json", ".txt", ".md", ".xml"]:
        try:
            text = p.read_text(encoding="utf-8-sig")
            if ext == ".json":
                json.loads(text)
            elif ext == ".xml":
                from defusedxml import ElementTree as safeET

                safeET.fromstring(text)
            elif ext == ".csv":
                list(csv.reader(io.StringIO(text), strict=True))
        except (ValueError, UnicodeError, csv.Error, ET.ParseError) as e:
            raise Invalid("structured data parse failure: " + str(e))
        return _render_text(text, out, config)
    if ext == ".ipynb":
        from .notebook import inspect_notebook

        return inspect_notebook(p, out, config)
    if ext == ".dxf":
        from .cad import inspect_drawing

        return inspect_drawing(p, out)
    if ext in {".gpkg", ".qgz"}:
        from .gis import inspect_gis

        return inspect_gis(p, out, config)
    if ext in [".docx", ".pptx", ".xlsx"]:
        try:
            with zipfile.ZipFile(p) as z:
                if z.testzip():
                    raise Invalid("Office ZIP CRC failure")
                if "[Content_Types].xml" not in z.namelist():
                    raise Invalid("missing Office content types")
        except zipfile.BadZipFile as e:
            raise Invalid(str(e))
        if config.get("local_renderers"):
            convert_office_locally(p, out)
        else:
            convert_office_in_container(p, out, config)
        pdf = out / (p.stem + ".pdf")
        if not pdf.exists():
            raise Blocked("Office conversion produced no PDF; diagnose before submission failure")
        evidence = inspect(pdf, out / "pages", config)
        evidence["method"] = "native Office open and PDF page rendering; no input modification"
        return evidence
    if ext in [".html", ".htm"]:
        if config.get("local_renderers"):
            render_html_locally(p, out, config.get("browser_application_root"))
        else:
            render_html_in_container(p, out, config)
        result = json.loads((out / "browser.json").read_text(encoding="utf-8"))
        result["images"] = [str(out / x) for x in result["images"]]
        if result.get("oversize_resources"):
            raise Blocked("browser application resources exceed rendering budget")
        if result["missing_images"]:
            raise Invalid("required page images could not render: " + str(result["missing_images"]))
        asset_errors = result["failed_local_assets"]
        if any(error in ("net::ERR_FILE_NOT_FOUND", "HTTP 404") for error in asset_errors.values()):
            raise Invalid("page references a missing local script or stylesheet")
        if asset_errors:
            raise Blocked("local page resource could not load: " + str(asset_errors))
        if result["page_errors"] and not result["text"].strip():
            raise Invalid("page startup errors leave no rendered content")
        return result
    if ext in [".blend", ".glb"]:
        return inspect_with_blender(p, out, config)
    if ext == ".zip":
        if config.get("archive_kind") == "browser_app":
            from .browser_archive import extract_browser_application

            with tempfile.TemporaryDirectory(prefix="browser-app-", dir=out) as folder:
                root = Path(folder) / "members"
                entry = extract_browser_application(p, root)
                result = inspect(
                    entry, out / "browser",
                    {**config, "submission_root": str(root), "browser_application_root": str(root)},
                )
                result["archive_entry"] = entry.relative_to(root).as_posix()
                return result
        try:
            with zipfile.ZipFile(p) as z:
                for n in z.infolist():
                    within(out / "members", n.filename)
                    if (n.external_attr >> 16) & 0o170000 == 0o120000:
                        raise Invalid("ZIP symlinks not accepted")
                if sum(n.file_size for n in z.infolist()) > 20 * 1024**3:
                    raise Blocked("archive exceeds extraction budget")
                if z.testzip():
                    raise Invalid("ZIP CRC failure")
        except zipfile.BadZipFile as e:
            raise Invalid(str(e))
        if config.get("archive_kind") == "media_bundle":
            with zipfile.ZipFile(p) as z:
                z.extractall(out / "members")
            members = [
                f
                for f in (out / "members").rglob("*")
                if f.is_file()
                and f.suffix.lower() in [".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"]
            ]
            if not members:
                raise Invalid("declared media bundle has no image/GIF deliverables")
            result = {
                "images": [],
                "media_members": {},
                "method": "media bundle images and GIF frames decoded; not an engineering project gate",
            }
            for i, f in enumerate(members):
                ev = inspect(f, out / f"media-{i:04}", config)
                result["images"] += ev["images"]
                result["media_members"][str(f.relative_to(out / "members"))] = ev
            return result
        raise Blocked(
            "archive parsed; native project open/render adapter required (unpacking alone cannot pass)"
        )
    raise Blocked("native open/render adapter required for " + ext)


def convert_office_locally(p, out):
    office = shutil.which("libreoffice") or shutil.which("soffice") or "libreoffice"
    # LibreOffice can leave lock files beside an opened document, so convert a private copy.
    source = out / "source"
    source.mkdir(parents=True, exist_ok=True)
    copy = Path(shutil.copy2(p, source / p.name))
    with tempfile.TemporaryDirectory(prefix="see2work-office-") as profile:
        command(
            [
                office,
                "-env:UserInstallation=" + Path(profile).resolve().as_uri(),
                "--headless",
                "--convert-to",
                "pdf",
                "--outdir",
                out.resolve(),
                copy,
            ]
        )


def convert_office_in_container(p, out, config):
    # Executable/native documents are opened only in a configured no-network container.
    image = config.get("native_container_image")
    out.chmod(0o777)
    if not image:
        raise Blocked("native Office renderer container not configured")
    command(
        [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--memory=4g",
            "--pids-limit=256",
            "--user",
            "65534:65534",
            "--tmpfs",
            "/tmp:rw,size=1g",
            "-v",
            str(p.parent.resolve()) + ":/input:ro",
            "-v",
            str(out.resolve()) + ":/out:rw",
            image,
            "libreoffice",
            "-env:UserInstallation=file:///tmp/lo-profile",
            "--headless",
            "--convert-to",
            "pdf",
            "--outdir",
            "/out",
            "/input/" + p.name,
        ]
    )


def render_html_locally(p, out, application_root=None):
    import importlib.util

    if importlib.util.find_spec("playwright") is None:
        raise Blocked("Playwright unavailable for local browser rendering")
    script = Path(__file__).with_name("browser.py").resolve()
    arguments = ["--local-root", application_root] if application_root else []
    command([sys.executable, script, p.resolve(), out.resolve(), *arguments])


def render_html_in_container(p, out, config):
    image = config.get("browser_container_image")
    if not image:
        raise Blocked("isolated browser renderer container not configured")
    root = Path(config.get("submission_root", p.parent)).resolve()
    relative = p.resolve().relative_to(root)
    browser_args = ["--local-root", "/input"] if config.get("browser_application_root") else []
    out.chmod(0o777)
    script = Path(__file__).with_name("browser.py").resolve()
    command(
        [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--memory=2g",
            "--pids-limit=256",
            "--user",
            "65534:65534",
            "--tmpfs",
            "/tmp:rw,size=1g",
            "-v",
            str(root) + ":/input:ro",
            "-v",
            str(out.resolve()) + ":/out:rw",
            "-v",
            str(script) + ":/browser.py:ro",
            image,
            "python3",
            "/browser.py",
            "/input/" + relative.as_posix(),
            "/out",
            *browser_args,
        ]
    )


def check_glb_resources(p, root):
    raw = p.read_bytes()
    if len(raw) < 20 or raw[:4] != b"glTF" or raw[16:20] != b"JSON":
        raise Invalid("invalid GLB header")
    size = int.from_bytes(raw[12:16], "little")
    try:
        content = json.loads(raw[20 : 20 + size])
    except ValueError as e:
        raise Invalid("invalid GLB JSON chunk: " + str(e))
    for item in content.get("buffers", []) + content.get("images", []):
        uri = item.get("uri", "")
        if not uri or uri.startswith("data:"):
            continue
        if uri.startswith(("http:", "https:", "//")):
            raise Invalid("GLB needs online resources")
        target = (p.parent / uri).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise Invalid("GLB references a resource outside the delivered files: " + uri)


def inspect_with_blender(p, out, config):
    if not config.get("local_renderers"):
        raise Blocked("native Blender inspection requires local_renderers")
    root = Path(config.get("submission_root", p.parent)).resolve()
    if p.suffix.lower() == ".glb":
        check_glb_resources(p, root)
    out.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).with_name("blender.py").resolve()
    log = command(
        [
            "blender",
            "--background",
            "--factory-startup",
            "--disable-autoexec",
            "--python-exit-code",
            "1",
            "--python",
            script,
            "--",
            p.resolve(),
            out.resolve(),
            root,
        ],
        timeout=1800,
    ).decode(errors="replace")
    line = next((x for x in log.splitlines() if x.startswith(BLENDER_REPORT)), None)
    if line is None:
        raise Blocked("Blender produced no inspection report")
    report = json.loads(line[len(BLENDER_REPORT) :])
    if "error" in report:
        if "draco" in report["error"].lower():
            raise Blocked("Blender Draco decoder unavailable: " + report["error"])
        raise Invalid("Blender could not open the artifact: " + report["error"])
    if not report["has_content"]:
        raise Invalid(report["empty_reason"])
    if report["unresolved_resources"]:
        raise Invalid(
            "missing or out-of-package Blender resources: " + str(report["unresolved_resources"])
        )
    images = [out / name for name in report["images"]]
    if not images or any(not p.is_file() or not p.stat().st_size for p in images):
        raise Blocked(
            "Blender opened the artifact but produced no complete set of inspectable stills"
        )
    report["images"] = [str(p) for p in images]
    report["method"] = (
        "native Blender open with scripts disabled; Cycles CPU stills of the scene camera, "
        "timeline strips and automatic overview views; no playback, simulation or edits"
    )
    return report


class Gate:
    def __init__(self, submission, out, config=None):
        self.submission = Path(submission)
        self.out = Path(out)
        self.config = dict(config or {})
        self.config["submission_root"] = str(self.submission.resolve())
        self.cache = {}
        self.measurements = {}

    def __call__(self, check):
        name = check["artifact"]
        if check.get("kind") == "exists":
            p = within(self.submission, name)
            present = p.is_file()
            r = {
                "status": "pass" if present else "fail",
                "reason": "required artifact exists" if present else "required artifact missing",
                "artifact_sha256": digest(p) if present else "MISSING",
                "evidence": {"artifact": name, "exists": present},
            }
            if not present:
                r["cause"] = "submission"
            return r
        if check.get("kind") == "parameters":
            from .spec import check_file

            return check_file(check, self.submission, self.out, self.measurements, self.cache)
        if check.get("required_members"):
            p = within(self.submission, name)
            if p.is_file():
                try:
                    with zipfile.ZipFile(p) as archive:
                        missing = set(check["required_members"]) - set(archive.namelist())
                    if missing:
                        raise Invalid(
                            "required native/archive members missing: " + ", ".join(sorted(missing))
                        )
                except (Invalid, zipfile.BadZipFile) as exc:
                    return {
                        "status": "fail",
                        "cause": "submission",
                        "reason": str(exc),
                        "artifact_sha256": digest(p),
                        "evidence": {"path": name, "diagnosis": str(exc)},
                    }
        if name not in self.cache:
            p = within(self.submission, name)
            sha = digest(p) if p.is_file() else "MISSING"
            out = self.out / hashlib.sha256(name.encode()).hexdigest()[:16]
            try:
                evidence = inspect(
                    p, out, {**self.config, "archive_kind": check.get("archive_kind")}
                )
                if p.suffix.lower() == ".zip":
                    with zipfile.ZipFile(p) as z:
                        evidence["archive_members"] = z.namelist()
                self.cache[name] = {
                    "status": "pass",
                    "reason": "opened and rendered/decoded",
                    "artifact_sha256": sha,
                    "evidence": evidence,
                }
            except Invalid as e:
                self.cache[name] = {
                    "status": "fail",
                    "cause": "submission",
                    "reason": str(e),
                    "artifact_sha256": sha,
                    "evidence": {"path": name, "diagnosis": str(e)},
                }
            except Exception as e:
                self.cache[name] = {
                    "status": "blocked",
                    "reason": str(e) if isinstance(e, Blocked) else f"{type(e).__name__}: {e}",
                    "artifact_sha256": sha,
                }
        return self.cache[name]
