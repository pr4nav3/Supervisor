"""The voice engine with and without pykakasi, built here: the same files otherwise, the same sound, the right words?

    python proof.py build VOICE_REPO WORK      both builds, and the published engine and model
    python proof.py speak VOICE_REPO WORK      the same lines with the same seed from each, compared
    python proof.py hear VOICE_REPO WORK       what a speech recognizer hears in them (faster-whisper)
"""
import hashlib, json, re, subprocess, sys, time, urllib.request, wave, zipfile
from pathlib import Path

what, repo, work = sys.argv[1], Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve()
MAC = sys.platform == "darwin"
RELEASE = "https://github.com/pr4nav3/Supervisor/releases/download/voice-runtime"
EXE = "supervisor-voice-worker" + ("" if MAC else ".exe")
ENGINES = ("published", "with", "without")
lines = json.loads((repo / "scripts/starter_lines.json").read_text(encoding="utf-8"))["phrases"][::9][:5]


def fetch(url, target, sha256):
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=120) as answer, open(target, "wb") as file:
        while block := answer.read(1 << 20):
            file.write(block); digest.update(block)
    if digest.hexdigest() != sha256: sys.exit(f"{target.name}: wrong sha256")


def unpack(archive, folder):
    if MAC: subprocess.run(["ditto", "-x", "-k", archive, folder], check=True)
    else: zipfile.ZipFile(archive).extractall(folder)
    archive.unlink()


if what == "build":
    script = repo / "scripts/build_voice_runtime.py"
    changed = script.read_text(encoding="utf-8")
    assert changed.count('    "pykakasi",\n') == 1
    for kind, text in (("with", changed.replace('    "pykakasi",\n', "")), ("without", changed)):
        script.write_text(text, encoding="utf-8"); began = time.time()
        log = open(work.parent / f"build-{kind}.txt", "w")
        subprocess.run([sys.executable, str(script)], check=True, stdout=log, stderr=subprocess.STDOUT)
        (archive,) = (repo / "build/voice-runtime").glob("*.zip")
        print(kind, archive.stat().st_size, "bytes,", round(time.time() - began), "s", flush=True)
        unpack(archive, work / kind)
    files = {kind: {p.relative_to(work / kind).as_posix() for p in (work / kind).rglob("*") if p.is_file()} for kind in ("with", "without")}
    print("only with:", sorted(files["with"] - files["without"])); print("only without:", sorted(files["without"] - files["with"]))
    print("still named pykakasi:", [f for f in files["without"] if "kakasi" in f.lower()])
    texts = sorted(f for f in files["without"] if f.startswith("licenses/"))
    print("licence texts:", len(texts), "longest path", max(map(len, files["without"])), "longest licence path", max(map(len, texts)))
    print((work / "without/licenses/PACKAGES.txt").read_text(encoding="utf-8"))
    with urllib.request.urlopen(f"{RELEASE}/voice-runtime-manifest.json", timeout=60) as answer: manifest = json.load(answer)
    engine = next(e for e in manifest["runtimes"] if e["target"] == ("macos-arm64" if MAC else "windows-x64"))
    fetch(engine["url"], work / "published.zip", engine["sha256"]); unpack(work / "published.zip", work / "published")
    source = (repo / "src-tauri/src/voice.rs").read_text(encoding="utf-8")
    for path, sha256 in re.findall(r'ModelFile \{\s*path: "([^"]+)",\s*bytes: [\d_]+,\s*sha256: "([0-9a-f]{64})"', source):
        fetch(f"{RELEASE}/chatterbox-nano-{path}", work / "model" / path, sha256)
elif what == "speak":
    (work / "lines.json").write_text(json.dumps({"phrases": lines}), encoding="utf-8")
    sounds = {}
    for name in ("with", "with again", "without", "published"):
        for voice in ("derek", "elise"):
            out = work / "takes" / name / voice; began = time.time()
            done = subprocess.run([str(work / name.split()[0] / EXE), "--model-dir", str(work / "model"), "--reference", str(repo / f"src-tauri/voices/{voice}.wav"),
                "--phrases", str(work / "lines.json"), "--out-dir", str(out), "--cache-dir", str(work / "cache" / name.split()[0]), "--seed", "11", "--overwrite"], capture_output=True, text=True, errors="replace")
            print(f"{name}, {voice}: ended with {done.returncode}, {time.time() - began:.0f} s", flush=True)
            if done.returncode: print(done.stderr[-2500:])
            for clip in sorted(out.glob("clips/*.wav")):
                with wave.open(str(clip)) as w: sounds.setdefault(name, {})[f"{voice}/{clip.name}"] = (hashlib.sha256(w.readframes(w.getnframes())).hexdigest(), round(w.getnframes() / w.getframerate(), 2))
    base = sounds["with"]
    for name, clips in sounds.items():
        print(f"{name}: {len(clips)} lines, {sum(clips.get(k) == v for k, v in base.items())} of {len(base)} the same sound as 'with', sample for sample; seconds {[s for _, s in clips.values()]}")
else:
    from faster_whisper import WhisperModel
    ears = WhisperModel("base.en", device="cpu", compute_type="int8")
    plain = lambda text: re.sub(r"[^a-z0-9 ]", "", text.lower().replace("-", " ").replace("’", "'")).split()
    for name in ("published", "without"):
        right = 0
        for voice in ("derek", "elise"):
            for clip, line in zip(sorted((work / "takes" / name / voice / "clips").glob("*.wav")), lines):
                heard = " ".join(s.text.strip() for s in ears.transcribe(str(clip), language="en")[0]); ok = plain(heard) == plain(line["text"]); right += ok
                print(f"{name:9} {voice} {'same  ' if ok else 'DIFFER'} wanted: {line['text']} | heard: {heard}")
        print(f"{name}: {right} of {2 * len(lines)} word for word")
