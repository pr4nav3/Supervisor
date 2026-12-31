"""TESTING BRANCH ONLY. The doubtful lines again: whole, slower, and their first phrase by itself; and
the same line in the other voice and in 1.0, for comparison."""
import subprocess, sys, wave
import numpy, onnx_asr
from faster_whisper import WhisperModel

models = {size: WhisperModel(size, device="cpu", compute_type="int8") for size in ("small.en", "medium.en")}
other = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v2")


def read(path):
    with wave.open(path) as clip:
        return clip.getframerate(), numpy.frombuffer(clip.readframes(clip.getnframes()), dtype="<i2") / 32768


def at16(rate, x, slower=1.0):
    wanted = int(len(x) * 16000 / rate * slower)
    spectrum = numpy.fft.rfft(x)
    full = numpy.zeros(wanted // 2 + 1, complex)
    n = min(len(full), len(spectrum))
    full[:n] = spectrum[:n]
    return (numpy.fft.irfft(full, wanted) * wanted / len(x)).astype("float32")


def first_phrase(rate, x):
    """Up to the longest quiet stretch inside the speech."""
    step = rate // 100
    level = numpy.array([numpy.sqrt(numpy.mean(x[i:i + step] ** 2)) for i in range(0, len(x) - step, step)])
    loud = numpy.flatnonzero(level > level.max() * 0.04)
    gaps = numpy.diff(loud)
    k = gaps.argmax()
    return loud[0] / 100, loud[k] / 100, gaps[k] / 100, x[:(loud[k] + 3) * step]


def hear(x):
    pad = numpy.concatenate([numpy.zeros(4800, "float32"), x, numpy.zeros(8000, "float32")])
    said = []
    for size, model in models.items():
        parts = list(model.transcribe(pad, language="en", beam_size=5, temperature=0.0, word_timestamps=True)[0])
        said.append(f"{size}: " + " ".join(f"{w.word.strip()}({w.probability:.2f})" for p in parts for w in p.words))
    return said + ["parakeet: " + other.recognize(pad, sample_rate=16000)]


for line in ("stern_enough", "mom_phone_not_asking_twice", "stern_phone_until_done", "gentle_come_on_back"):
    for tree, voice in (("HEAD", "elise"), ("v1.0", "elise"), ("HEAD", "derek")):
        path = f"/tmp/{tree}-{voice}-{line}.wav"
        with open(path, "wb") as file:
            subprocess.run(["git", "show", f"{tree}:src-tauri/voices/{voice}/{line}.wav"], stdout=file, check=True)
        rate, x = read(path)
        start, end, gap, phrase = first_phrase(rate, x)
        print(f"\n== {line}, {voice}, {'today' if tree == 'HEAD' else '1.0'}: {len(x) / rate:.2f} s, first phrase {start:.2f} to {end:.2f} s, then {gap:.2f} s quiet")
        for name, sound in (("whole", at16(rate, x)), ("slower", at16(rate, x, 1.25)), ("first phrase", at16(rate, phrase)), ("first phrase, slower", at16(rate, phrase, 1.25))):
            print(f"  {name}: " + " | ".join(hear(sound)), flush=True)
