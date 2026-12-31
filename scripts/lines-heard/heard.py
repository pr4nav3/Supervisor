"""TESTING BRANCH ONLY. What speech-to-text models hear in every clip the app ships, against its text.

    python heard.py OUT

Three models: two of one family (small and large), one of another kind that leans less on what a
sentence ought to say. The control: the same clips with the end cut off, which must be noticed.
"""
import array, json, math, pathlib, re, sys, time, wave

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from make_starter_clips import INTROS

VOICES, OUT = ROOT / "src-tauri/voices", pathlib.Path(sys.argv[1])
OUT.mkdir(parents=True, exist_ok=True)
texts = {p["id"]: p["text"] for p in json.loads((ROOT / "scripts/starter_lines.json").read_text(encoding="utf-8"))["phrases"]}
clips = {f"{voice}/{id}.wav": text for voice in ("derek", "elise") for id, text in texts.items()}
clips |= {f"{voice}-intro.wav": text for voice, text in INTROS.items()}
assert len(clips) == 110 and all((VOICES / name).is_file() for name in clips)


def cut(name):
    """The clip up to the quietest moment between a half and four fifths of its speech."""
    with wave.open(str(VOICES / name)) as clip:
        rate, samples = clip.getframerate(), array.array("h", clip.readframes(clip.getnframes()))
        kind = clip.getparams()
    step = rate // 50
    level = [math.sqrt(sum(x * x for x in samples[i:i + step]) / step) for i in range(0, len(samples) - step, step)]
    loud = [i for i, x in enumerate(level) if x > max(level) * 0.03]
    first, length = loud[0], loud[-1] - loud[0]
    at = min(range(first + length // 2, first + length * 4 // 5), key=lambda i: level[i])
    path = OUT / "cut" / name.replace("/", "-")
    path.parent.mkdir(exist_ok=True)
    with wave.open(str(path), "wb") as clip:
        clip.setparams(kind)
        clip.writeframes(samples[:at * step].tobytes() + bytes(2 * (rate // 5)))
    return path


files = {name: VOICES / name for name in clips}
shorter = {name: cut(name) for name in clips}
numbers = {"4k": "four k", "20": "twenty", "5": "five", "25": "twenty five", "2": "two", "1": "one", "4": "four", "6": "six", "10": "ten"}


def plain(text):
    text = re.sub(r"[^a-z0-9' ]", " ", text.lower().replace("\u2019", "'").replace("-", " "))
    return " ".join(numbers.get(word, word) for word in text.split())


def sixteen(path):
    """The clip at 16 kHz as numbers: the package's own reader does not work with today's PyAV."""
    import numpy
    with wave.open(str(path)) as clip:
        rate, count = clip.getframerate(), clip.getnframes()
        samples = numpy.frombuffer(clip.readframes(count), dtype="<i2") / 32768
    wanted = count * 16000 // rate
    return (numpy.fft.irfft(numpy.fft.rfft(samples)[:wanted // 2 + 1], wanted) * wanted / count).astype("float32")


def whisper(size):
    from faster_whisper import WhisperModel
    model = WhisperModel(size, device="cpu", compute_type="int8")

    def hear(path):
        parts, _ = model.transcribe(sixteen(path), language="en", beam_size=5, temperature=0.0, word_timestamps=True, condition_on_previous_text=False)
        parts = list(parts)
        words = [(word.word.strip(), round(word.probability, 2)) for part in parts for word in part.words]
        return " ".join(part.text.strip() for part in parts), sorted(words, key=lambda word: word[1])[:2]
    return hear


def parakeet():
    import onnx_asr
    model = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v2")
    return lambda path: (model.recognize(str(path)), [])


found = {name: {"text": text} for name, text in clips.items()}
control = {name: {"text": text} for name, text in clips.items()}
for label, load in [("small", lambda: whisper("small.en")), ("large", lambda: whisper("large-v3")), ("parakeet", parakeet)]:
    try:
        hear, began = load(), time.time()
        for name in clips:
            said, unsure = hear(files[name])
            found[name][label] = {"heard": said, "same": plain(said) == plain(clips[name]), "unsure": unsure}
        print(f"\n== {label}: {sum(row[label]['same'] for row in found.values())} of {len(clips)} the same, {time.time() - began:.0f} s", flush=True)
        for name, row in found.items():
            if not row[label]["same"]:
                print(f"{name}\n    text   {row['text']}\n    heard  {row[label]['heard']}   unsure {row[label]['unsure']}")
        if label != "large":  # slow, and the other two show whether a missing end is noticed
            for name in clips:
                said, _ = hear(shorter[name])
                control[name][label] = {"heard": said, "same": plain(said) == plain(clips[name])}
            missed = [name for name, row in control.items() if row[label]["same"]]
            print(f"control: end cut off, noticed in {len(clips) - len(missed)} of {len(clips)}; not in {missed}", flush=True)
    except Exception as error:
        print(f"== {label} could not run: {error!r}", flush=True)
(OUT / "found.json").write_text(json.dumps(found, indent=1, ensure_ascii=False), encoding="utf-8")
(OUT / "control.json").write_text(json.dumps(control, indent=1, ensure_ascii=False), encoding="utf-8")
