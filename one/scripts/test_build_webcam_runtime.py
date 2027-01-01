import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))

import build_webcam_runtime as build

CAMERA = "/System/Library/Frameworks/AVFoundation.framework/Versions/A/AVFoundation"


def otool(minos="14.0", needs=(CAMERA,)):
    """What otool -l prints, as far as the check reads it. The linker's own version is in it too."""
    text = f"    minos {minos}\n      sdk 15.5\n  version 1167.5\n" + "".join(f"         name {need} (offset 24)\n" for need in needs)
    return mock.patch.object(build.subprocess, "run", return_value=mock.Mock(stdout=text))


class LibraryProblemsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def check(self, system, *names):
        for name in names:
            (self.folder / name).write_bytes(b"\xcf\xfa\xed\xfe")
        with mock.patch.object(build.platform, "system", return_value=system):
            return build.library_problems(self.folder)

    def test_video_libraries_are_found_by_name_everywhere(self):
        bad = [
            "libavcodec.61.19.101.dylib",
            "libpostproc.58.3.100.dylib",
            "libswscale.8.3.100.dylib",
            "libx264.164.dylib",
            "libx265.215.dylib",
            "opencv_videoio_ffmpeg4140_64.dll",
        ]
        problems = self.check("Windows", *bad, "cv2.pyd", "libavif.16.3.0.dylib", "libssl.3.dylib")
        self.assertEqual(problems, [f"{name} is a video library" for name in bad])

    def test_a_mac_worker_with_the_camera_and_the_right_macos_passes(self):
        with otool():
            self.assertEqual(self.check("Darwin", "cv2.abi3.so"), [])

    def test_a_mac_worker_stops_on_each_problem(self):
        for patched, words in (
            (otool(needs=()), "without AVFoundation"),
            (otool(minos="15.0"), "needs macOS 15.0"),
            (otool(needs=(CAMERA, "@rpath/libavcodec.61.19.101.dylib")), "needs @rpath/libavcodec"),
        ):
            with self.subTest(words), patched:
                (problem,) = self.check("Darwin", "cv2.abi3.so")
                self.assertIn(words, problem)


if __name__ == "__main__":
    unittest.main()
