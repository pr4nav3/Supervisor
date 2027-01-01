# Webcam detector results

Eval set: 605 COCO val2017 photos (`eval/build_eval_set.py`). 214 contain a phone. 62 of those also contain a person and a phone covering at least 1% of the photo (the webcam-like slice). 250 are look-alikes (remote, mouse, book, cup, keyboard, bottle, clock) with no phone.

CPU times below are one full-frame pass on this laptop (i5-13450HX, 4 threads). GPU times use DirectML on the RTX 4050.

## Phone detection, full frame, threshold 0.15

| Model | File | Phone F1 | Webcam-like recall | Look-alike false phones | CPU ms | GPU ms |
| --- | --- | --- | --- | --- | --- | --- |
| YOLO26n | 10 MB | 0.66 | 0.79 | 2% | 44 |  |
| YOLO11n | 10 MB | 0.67 | 0.77 | 3% | 70 |  |
| **YOLO26s** | **37 MB** | **0.80** | **0.90** | **4%** | **95** | **35** |
| YOLO11s | 38 MB | 0.77 | 0.82 | 4% | 97 |  |
| YOLO26m | 80 MB | 0.83 | 0.89 | 4% | 242 | 36 |

**Shipped: YOLO26s, full frame only, person threshold 0.35, 2 frames per second.** This bakeoff chose the size; the app ships that model fine-tuned on desk-webcam pictures and on people holding things that are not phones. From 2026-12-22 a frame had a phone when the detector alone reached 0.24. Since 2026-12-23 a phone check looks closer at the two likeliest phones in each frame, and a frame has a phone when the detector's score and the check's together reach 0.545 (`README.md`, `train/README.md`).

A second pass on the lower half of the frame found a few more phones and a lot more look-alikes, and doubled the time. It is off.

YOLO26 medium is a little more accurate and just as fast on a GPU, but more than twice as slow on a CPU. CPU is the default, because not every laptop has a usable GPU.

The old shipped stack was YOLO11n at threshold 0.06 with two views: phone F1 0.76 and 14% look-alike false phones on this larger set.

Presence (YuNet face or YOLO person) is about 0.98 F1 for every model here. Gaze stays off.

## What can still go wrong

- A remote or a thick case that scores above the threshold looks like a phone on every frame. Hysteresis cannot filter that, because it never misses. The stock model at 0.15 took 29 % of pens held in a hand for phones and half of earbud cases; the fine-tune of 2026-12-22 took 6 % of pens and half of earbuds cases, and the phone check brings that to 2 % of pens and 3 of 20 earbuds cases on the same test (`train/README.md`).
- These numbers are COCO photos, not a webcam at a desk. Check it on a real camera before trusting the threshold.
- GPU mode keeps a laptop GPU awake. It is a setting, off by default, and it reports an error if the GPU provider cannot start.

The bakeoff scripts (`benchmark.py`, `eval/build_eval_set.py`) and the two-view detector are in git history: `git show dd9482e:webcam_worker/benchmark.py`. Their result rows were never committed.
