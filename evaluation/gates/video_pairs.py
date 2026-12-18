"""Collect actual before/after images and descriptive differences from a video."""

from io import BytesIO
import math
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

from .native import Blocked, command, digest


def _region(media, selection):
    seconds = selection["seconds"]
    if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
        raise ValueError("frame time must be a finite nonnegative number")
    data = command([
        "ffmpeg", "-v", "error", "-nostdin", "-ss", str(seconds), "-i", media,
        "-map", "0:v:0", "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-",
    ], timeout=60)
    if not data:
        raise Blocked("no video frame available at the selected time")
    with Image.open(BytesIO(data)) as frame:
        image = frame.convert("RGB")
    box = selection.get("box")
    if box is None:
        return image
    if (
        not isinstance(box, list) or len(box) != 4
        or any(type(value) is not int for value in box)
    ):
        raise ValueError("a frame crop must have four integer coordinates")
    left, top, right, bottom = box
    if not (0 <= left < right <= image.width and 0 <= top < bottom <= image.height):
        raise ValueError("frame crop is outside the decoded image")
    return image.crop(box)


def _difference(first, second):
    red, green, blue = ImageChops.difference(first, second).split()
    return ImageChops.lighter(ImageChops.lighter(red, green), blue)


def _distance(first, second):
    return ImageStat.Stat(_difference(first, second)).mean[0]


def _reference_match(before, after, paths):
    references = {}
    hashes = {}
    for name in ("before", "after"):
        path = Path(paths[name])
        with Image.open(path) as image:
            references[name] = image.convert("RGB")
        if references[name].size != before.size:
            raise ValueError("calibration images must align with the selected video regions")
        hashes[name] = digest(path)
    separation = _distance(references["before"], references["after"])
    distances = {
        phase: {name: _distance(region, reference) for name, reference in references.items()}
        for phase, region in (("before", before), ("after", after))
    }

    def match(measurements):
        closest = min(measurements, key=measurements.get)
        # Use a conservative fraction of the independently rendered state separation.
        # This leaves ambiguous matches unverified and does not define a global pixel cutoff.
        return closest if separation > 0 and measurements[closest] < separation / 4 else None

    baseline = match(distances["before"])
    changed = match(distances["after"])
    status = "inconclusive"
    if baseline == "before" and changed is not None:
        status = "changed" if changed == "after" else "unchanged"
    return {
        "status": status,
        "reference_sha256": hashes,
        "reference_separation": separation,
        "distances_to_reference_states": distances,
        "method": "Aligned region matched against independently rendered before and changed states",
    }


def compare_frame_pairs(media, pairs, out):
    """Measure same-size regions selected by the reviewer, without assigning a verdict."""
    if not isinstance(pairs, list) or not 1 <= len(pairs) <= 8:
        raise ValueError("provide between one and eight frame pairs")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    reports = []
    for number, pair in enumerate(pairs, 1):
        before = _region(media, pair["before"])
        after = _region(media, pair["after"])
        if before.size != after.size:
            raise ValueError("selected frame regions must have the same dimensions")
        difference = _difference(before, after)
        images = {}
        for label, image in (("before", before), ("after", after), ("difference", difference)):
            path = out / f"pair-{number:02d}-{label}.png"
            preview = image.copy()
            preview.thumbnail((1200, 1200), Image.Resampling.LANCZOS)
            preview.save(path)
            images[label] = path
        histogram = difference.histogram()
        report = {
            "before": pair["before"],
            "after": pair["after"],
            "size": list(before.size),
            "mean_max_rgb_difference": ImageStat.Stat(difference).mean[0],
            "pixel_count": sum(histogram),
            "pixels_with_rgb_difference_over_16": sum(histogram[17:]),
            "images": images,
        }
        if "reference_states" in pair:
            report["state_match"] = _reference_match(before, after, pair["reference_states"])
        reports.append(report)
    return reports
