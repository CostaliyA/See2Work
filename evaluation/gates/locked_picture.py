"""Frame-order comparison evidence for judges; it applies no pass/fail threshold."""

import json
from pathlib import Path

from .native import command


def compare(submission, reference):
    ref = json.loads(Path(reference).read_text(encoding="utf-8"))
    raw = command(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-i",
            submission,
            "-vf",
            "scale=33:32,format=gray",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "-",
        ],
        timeout=900,
    )
    size = 33 * 32
    if len(raw) % size:
        raise ValueError("incomplete frame descriptor output")
    distances = []
    for i in range(min(len(raw) // size, len(ref["frame_features"]))):
        b = raw[i * size : (i + 1) * size]
        bits = [int(b[y * 33 + x + 1] >= b[y * 33 + x]) for y in range(32) for x in range(32)]
        encoded = bytes(sum(bits[k + j] << (7 - j) for j in range(8)) for k in range(0, 1024, 8))
        expected = bytes.fromhex(ref["frame_features"][i]["dhash1024"])
        distance = sum((x ^ y).bit_count() for x, y in zip(encoded, expected))
        distances.append(
            {"frame": i, "seconds": i / ref["fps"], "different_descriptor_bits": distance}
        )
    return {
        "reference_source_sha256": ref["source_sha256"],
        "reference_frames": ref["frames"],
        "submission_decoded_frames": len(raw) // size,
        "reference_fps": ref["fps"],
        "compared_frames": len(distances),
        "nonidentical_descriptors": sum(x["different_descriptor_bits"] != 0 for x in distances),
        "largest_differences": sorted(
            distances, key=lambda x: x["different_descriptor_bits"], reverse=True
        )[:30],
        "decision_limit": "Frame count and order are programmatic evidence. Equal descriptors do not prove identical pixels, and different descriptors do not by themselves prove a violation. Do not derive met/unmet from an unvalidated distance threshold; judge with the rendered frames and the allowed encoding differences.",
    }
