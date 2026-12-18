"""Deterministic, read-only delivery checks. Unknown measurements remain blocked."""

import json
import re
import zipfile
from fractions import Fraction
from pathlib import Path

from .native import Blocked, command, digest, within


def measure(p, metric, out, cache):
    key = (str(p), metric)
    if key in cache:
        return cache[key]
    ext = p.suffix.lower()
    if metric in ("width", "height") and ext in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
        from PIL import Image

        with Image.open(p) as im:
            value = im.size[metric == "height"]
    elif metric in ("pages", "page_size_mm", "trim_size_mm") and ext == ".pdf":
        import pymupdf as fitz

        with fitz.open(p) as doc:
            value = (
                len(doc)
                if metric == "pages"
                else [
                    [
                        round(x * 25.4 / 72, 1)
                        for x in (
                            (page.trimbox if metric == "trim_size_mm" else page.rect).width,
                            (page.trimbox if metric == "trim_size_mm" else page.rect).height,
                        )
                    ]
                    for page in doc
                ]
            )
    elif metric in ("pages", "aspect_ratio") and ext == ".pptx":
        from defusedxml import ElementTree as ET

        with zipfile.ZipFile(p) as z:
            root = ET.fromstring(z.read("ppt/presentation.xml"))
        ns = {"p": "http://schemas.openxmlformats.org/presentationml/2006/main"}
        if metric == "pages":
            value = len(root.find("p:sldIdLst", ns))
        else:
            size = root.find("p:sldSz", ns)
            value = str(Fraction(int(size.get("cx")), int(size.get("cy"))))
    elif metric == "pages" and ext == ".docx":
        raise Blocked(
            "DOCX page count requires the actual native-rendered PDF; ZIP metadata is not a page count"
        )
    elif metric == "xml_fps" and ext == ".xml":
        from defusedxml import ElementTree as ET

        root = ET.parse(p).getroot()
        profile = root.find("profile")
        if profile is None:
            raise Blocked(
                "MLT profile missing; frame-rate interpretation requires native inspection"
            )
        value = str(
            Fraction(int(profile.get("frame_rate_num")), int(profile.get("frame_rate_den")))
        )
    elif metric in ("image_sizes_include", "media_member_max_bytes") and ext == ".zip":
        import io

        from PIL import Image

        sizes = []
        byte_sizes = []
        with zipfile.ZipFile(p) as z:
            for item in z.infolist():
                if Path(item.filename).suffix.lower() not in (".png", ".jpg", ".jpeg", ".gif"):
                    continue
                if item.file_size > 100000000:
                    raise Blocked("media member exceeds inspection budget")
                with Image.open(io.BytesIO(z.read(item))) as im:
                    sizes.append(list(im.size))
                byte_sizes.append(item.file_size)
        if not byte_sizes:
            raise Blocked("no publication image members observed")
        value = sizes if metric == "image_sizes_include" else max(byte_sizes)
    elif metric in ("lufs_integrated", "true_peak_db"):
        k = (str(p), "loudness")
        if k not in cache:
            # loudnorm reports input measurements, not normalized output. No submission is changed.
            import shutil
            import subprocess

            if not shutil.which("ffmpeg"):
                raise Blocked("ffmpeg unavailable")
            r = subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "info",
                    "-nostdin",
                    "-i",
                    str(p),
                    "-map",
                    "0:a:0",
                    "-af",
                    "loudnorm=I=-16:TP=-1:LRA=11:print_format=json",
                    "-f",
                    "null",
                    "-",
                ],
                capture_output=True,
                timeout=900,
            )
            if r.returncode:
                raise Blocked("loudness measurement failed")
            matches = re.findall(r'\{\s*"input_i".*?\}', r.stderr.decode(errors="replace"), re.S)
            if not matches:
                raise Blocked("no full-track loudness report")
            cache[k] = json.loads(matches[-1])
        value = float(cache[k]["input_i" if metric == "lufs_integrated" else "input_tp"])
    elif ext in (".mp4", ".mov", ".wav", ".mp3", ".flac", ".ogg"):
        k = (str(p), "media")
        if k not in cache:
            cache[k] = json.loads(
                command(
                    ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", p]
                )
            )
        meta = cache[k]
        streams = meta.get("streams", [])
        v = next((s for s in streams if s["codec_type"] == "video"), {})
        a = next((s for s in streams if s["codec_type"] == "audio"), {})
        values = {
            "width": v.get("width"),
            "height": v.get("height"),
            "duration_seconds": meta.get("format", {}).get("duration"),
            "fps": v.get("avg_frame_rate"),
            "sample_rate": a.get("sample_rate"),
            "channels": a.get("channels"),
            "video_codec": v.get("codec_name"),
            "audio_codec": a.get("codec_name"),
            "pixel_format": v.get("pix_fmt"),
            "audio_streams": sum(s["codec_type"] == "audio" for s in streams),
        }
        if metric == "aspect_ratio":
            if not v.get("width") or not v.get("height"):
                raise Blocked("video dimensions unavailable")
            sar = Fraction(v.get("sample_aspect_ratio", "1:1").replace(":", "/"))
            value = str(Fraction(v["width"], v["height"]) * sar)
        else:
            value = values.get(metric)
        if metric == "fps" and value:
            # Verify actual frame timestamps too. Tolerance is exactly one stream clock tick.
            f = json.loads(
                command(
                    [
                        "ffprobe",
                        "-v",
                        "error",
                        "-select_streams",
                        "v:0",
                        "-show_frames",
                        "-show_entries",
                        "frame=best_effort_timestamp",
                        "-of",
                        "json",
                        p,
                    ],
                    timeout=900,
                )
            )
            pts = [
                int(x["best_effort_timestamp"]) for x in f["frames"] if "best_effort_timestamp" in x
            ]
            if len(pts) != len(f["frames"]) or len(pts) < 2:
                raise Blocked("insufficient timestamp coverage for frame rate")
            tick = Fraction(v["time_base"])
            step = 1 / Fraction(value)
            if any(abs((b - a) * tick - step) > tick for a, b in zip(pts, pts[1:])):
                value = "variable_frame_intervals"
        if value is None:
            raise Blocked("measurement unavailable: " + metric)
    else:
        raise Blocked("no deterministic measurement implemented for " + metric + " in " + ext)
    cache[key] = value
    return value


def compare(actual, rule):
    expected = rule["value"]
    op = rule["op"]
    if rule["metric"] == "image_sizes_include":
        return all(x in actual for x in expected)
    if op == "all_unordered_equal":
        return bool(actual) and all(sorted(x) == sorted(expected) for x in actual)
    if op == "all_equal":
        return bool(actual) and all(x == expected for x in actual)
    try:
        a = Fraction(str(actual))
        b = Fraction(str(expected))
    except (ValueError, ZeroDivisionError):
        a, b = actual, expected
    if op == "eq":
        return a == b
    if op == "ge":
        return a >= b
    if op == "le":
        return a <= b
    raise ValueError("unknown comparison operator")


def check_file(check, submission, out, cache, render_cache):
    name = check["artifact"]
    p = within(Path(submission), name)
    sha = digest(p) if p.is_file() else "MISSING"
    if not p.is_file():
        return {
            "status": "fail",
            "cause": "submission",
            "reason": "required artifact missing",
            "artifact_sha256": "MISSING",
            "evidence": {"artifact": name},
        }
    rule = check["rule"]
    try:
        if rule["metric"] == "pages" and p.suffix.lower() == ".docx":
            ev = render_cache.get(name, {})
            if ev.get("status") != "pass" or "pages" not in ev.get("evidence", {}):
                raise Blocked("native DOCX page render unavailable")
            actual = ev["evidence"]["pages"]
        else:
            actual = measure(p, rule["metric"], out, cache)
        passed = compare(actual, rule)
        result = {
            "status": "pass" if passed else "fail",
            "reason": "measured delivery requirement " + ("satisfied" if passed else "violated"),
            "artifact_sha256": sha,
            "evidence": {
                "artifact": name,
                "metric": rule["metric"],
                "actual": actual,
                "op": rule["op"],
                "expected": rule["value"],
                "basis": check["requirement_basis"],
                "method": "read-only programmatic measurement",
            },
        }
        if not passed:
            result["cause"] = "submission"
        return result
    except Exception as e:
        return {
            "status": "blocked",
            "reason": type(e).__name__ + ": " + str(e),
            "artifact_sha256": sha,
        }
