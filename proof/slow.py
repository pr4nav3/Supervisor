"""Test only: detectors.py whose phone check takes that many seconds more to load in GPU mode. slow.py <in> <out> <seconds>"""
import sys
from pathlib import Path
text = Path(sys.argv[1]).read_text(encoding="utf-8")
before = "    if sys.platform not in GPU_PROVIDERS:"; assert text.count(before) == 1
Path(sys.argv[2]).write_text(text.replace(before, f"    if 'phone_check' in str(onnx_path) and '--self-test' not in sys.argv: __import__('time').sleep({sys.argv[3]})\n" + before), encoding="utf-8")
