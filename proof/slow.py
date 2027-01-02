"""Test only: detectors.py whose phone check takes that many seconds more to load in GPU mode. slow.py <in> <out> <seconds> [part of the model's name; '' is all of them]"""
import sys
from pathlib import Path
text = Path(sys.argv[1]).read_text(encoding="utf-8")
before = "    if sys.platform not in GPU_PROVIDERS:"; assert text.count(before) == 1
Path(sys.argv[2]).write_text(text.replace(before, f"    if {sys.argv[4] if len(sys.argv) > 4 else 'phone_check'!r} in str(onnx_path) and '--self-test' not in sys.argv: __import__('time').sleep({sys.argv[3]})\n" + before), encoding="utf-8")
