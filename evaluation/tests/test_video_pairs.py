from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

import evaluate
from gates.video_pairs import compare_frame_pairs


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg unavailable")
class VideoFramePairTests(unittest.TestCase):
    def test_measures_actual_crops_instead_of_review_labels(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            media = root / "review.mp4"
            subprocess.run([
                "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
                "-i", "color=black:s=32x16:d=1",
                "-vf", "drawbox=x=16:y=0:w=16:h=16:color=white:t=fill",
                "-pix_fmt", "yuv420p", str(media),
            ], check=True, timeout=30)
            left = {"seconds": 0.25, "box": [0, 0, 16, 16]}
            right = {"seconds": 0.25, "box": [16, 0, 32, 16]}
            same, changed = compare_frame_pairs(media, [
                {"before": left, "after": left}, {"before": left, "after": right},
            ], root / "observations")
            self.assertEqual(same["mean_max_rgb_difference"], 0)
            self.assertEqual(same["pixels_with_rgb_difference_over_16"], 0)
            self.assertEqual(changed["pixels_with_rgb_difference_over_16"], 256)
            self.assertTrue(all(path.is_file() for path in changed["images"].values()))

    def test_independent_state_calibration_and_unsupported_judgment(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            media = root / "review.mp4"
            subprocess.run([
                "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
                "-i", "color=black:s=32x16:d=1",
                "-vf", "drawbox=x=16:y=0:w=16:h=16:color=white:t=fill",
                "-pix_fmt", "yuv420p", str(media),
            ], check=True, timeout=30)
            paths = {}
            for name, value in (("before", 0), ("after", 255)):
                path = root / f"{name}.png"
                Image.new("RGB", (16, 16), (value,) * 3).save(path)
                paths[name] = path
            left = {"seconds": 0.25, "box": [0, 0, 16, 16]}
            right = {"seconds": 0.25, "box": [16, 0, 32, 16]}
            same, changed = compare_frame_pairs(media, [
                {"before": left, "after": left, "reference_states": paths},
                {"before": left, "after": right, "reference_states": paths},
            ], root / "observations")
            self.assertEqual(same["state_match"]["status"], "unchanged")
            self.assertEqual(changed["state_match"]["status"], "changed")
            criterion = {"require_verified_video_change": True, "target_artifacts": ["review.mp4"]}
            affirmative = {"status": "resolved", "verdict": "met"}
            for comparison, expected in ((same, "blocked"), (changed, "resolved")):
                proof = evaluate._pair_verification([comparison], "All claimed states", "sha")
                observations = {"sample": {"review.mp4": {"video_state_verification": proof}}}
                state = evaluate._video_change_state(criterion, observations, {"review.mp4": "sha"})
                self.assertEqual(evaluate._supported_video_judgment(state, affirmative)["status"], expected)
                self.assertEqual(evaluate._video_change_state(criterion, observations, {"review.mp4": "different"}), "inconclusive")
