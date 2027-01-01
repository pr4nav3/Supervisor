# Fine-tuning the phone detector

The shipped detector is Ultralytics' YOLO26s, trained on COCO. These scripts fine-tune it on
desk-webcam pictures so it catches a phone held the way people hold one at a laptop, without
losing what it already knew. Every picture is labelled with all 80 COCO classes, in COCO's
numbering, so the worker's detector code does not change.

The teacher is YOLO26x, the same family's largest model. Set to raise as many false alarms on
COCO photos with no phone as YOLO26s does at the app's threshold, it catches 78 % of the webcam
test phones against YOLO26s's 66 %, and more on desk-webcam pictures labelled by people (63 %
against 53 % on laptop-and-phone). Running YOLO26s on a bigger picture (960 or 1280) does not
help. So the small model is taught to see phones the way the big one does: distillation.

## Run it

Python 3.11, in its own environment (torch with CUDA; the worker's environment stays as it is):

```bash
py -3.11 -m venv .venv-train
.venv-train/Scripts/python -m pip install ultralytics onnxruntime onnx onnxslim
.venv-train/Scripts/python -m pip install --force-reinstall --no-deps torch==2.6.0 torchvision==0.21.0 --index-url https://download.pytorch.org/whl/cu124
```

A Roboflow API key goes in `~/.supervisor-train/roboflow.key`, outside the repo. Then, from this folder:

```bash
python dataset.py fetch
python dataset.py build
python train.py distil2-head
python train.py distil2-neck freeze=16 distill_model=yolo26x.pt lr0=0.001 batch=8
python evaluate.py select data/yolo26s.pt runs/distil2-head/weights/epoch*.pt runs/distil2-neck/weights/epoch*.pt
python train.py blend distil2-head epoch12 0.5
python train.py export distil2-head epoch12-blend-0.5
python evaluate.py score base ../models/yolo26s.onnx data/yolo26s.pt
python evaluate.py score distil2 runs/distil2-head/epoch12-blend-0.5.onnx runs/distil2-head/weights/epoch12-blend-0.5.pt
python evaluate.py speed base ../models/yolo26s.onnx distil2 runs/distil2-head/epoch12-blend-0.5.onnx
python evaluate.py compare base distil2
```

The model that ships since 2026-12-22 (people holding things; see the last section):

```bash
python held.py fetch && python held.py candidates && python held.py sheets   # then the eye check, into data/held-cache/review.json
python held.py build
python dataset.py build held2
python dataset.py repeat held2 runs/distil2-neck/epoch8.onnx   # mine hard pictures with run B, the model shipped before
python train.py heldB data=$PWD/data/held2/data.yaml epochs=8 close_mosaic=8 save_period=1 freeze=16 distill_model=yolo26x.pt lr0=0.001 batch=8
python train.py export heldB epoch0
python evaluate.py held heldB-epoch0 runs/heldB/epoch0.onnx runs/heldB/weights/epoch0.pt
python evaluate.py operating shipped@0.36 stock heldB-epoch0
python evaluate.py presence stock=data/yolo26s-stock.onnx heldB=runs/heldB/epoch0.onnx
```

`heldscore.py` keeps all 80 class scores of the top anchors per picture, which is how the cause below was found.

`data/` and `runs/` are ignored by git.

## Data

| Source | Use | Licence |
|---|---|---|
| [Online Proctoring System](https://universe.roboflow.com/project-2morrow-software-limited/online-proctoring-system-x27ou), Project 2morrow | train, val | CC BY 4.0 on Universe, but "Private" in the export's `data.yaml`: to be settled before the weights are published |
| [laptop and phone detection](https://universe.roboflow.com/detection-gbx6c/laptop-and-phone-detection), relabelled by eye (`desk-labels.csv`) | desk test (the app's own view) | CC BY 4.0 |
| [Open Images V7](https://storage.googleapis.com/openimages/web/index.html), mobile phones and look-alikes (validation and test splits) | train, val | annotations CC BY 4.0, images CC BY 2.0 |
| [COCO](https://cocodataset.org) train2017: every photo with a phone, photos of look-alikes and of people, hard negatives | train, val | CC BY 4.0 |
| COCO train2017: 3,000 other photos of people with no phone | selection set | CC BY 4.0 |
| [Phone_detection](https://universe.roboflow.com/hackhounds/phone_detection-txozd), hackhounds | test | public domain |
| [mobile_detection](https://universe.roboflow.com/college-aivcu/mobile_detection-leiya), College | test | CC BY 4.0 |
| [Phone Usage Detection](https://universe.roboflow.com/dwarkadas-j-sanghvi/phone-usage-detection), Dwarkadas J Sanghvi | test | CC BY 4.0 |
| [Mobile Usage Detection](https://universe.roboflow.com/rose-epnzt/mobile-usage-detection-so4ig), Rose | test | CC BY 4.0 |
| COCO val2017: the 605 photos in `../RESULTS.md`, and every photo with a person or a phone | test | CC BY 4.0 |
| People holding pens, earbud cases, remotes, phones...: 17 Roboflow Universe sets, Open Images, COCO val2017 (`held.py`; per set in `data/held/SOURCES.md` and `data/heldtrain/SOURCES.md`) | held test, held training pool | CC BY 4.0 (Roboflow sets; the two HaGRID ones derive from a CC BY-SA variant), CC BY 2.0 images (Open Images) |

How the set is built, and why:

- **One copy of each frame.** Roboflow exports a frame several times with flips and rotations. Training adds its own.
- **No near-identical video frames.** Neighbouring frames from the same video are dropped, so the count is of different pictures.
- **Split by stretch of video, not by frame.** The proctoring set is one long recording of many sittings, so it is cut into stretches of 300 frames and whole stretches go to validation. Otherwise a frame's neighbour lands in validation and flatters the score.
- **Tested on other people's data.** The test sets come from unrelated sources. Any test picture that matches a training picture is removed. The four webcam sets are mostly phones in the hand at arm's length or across a courtyard.
- **A desk test in the app's own view.** Laptop-and-phone is one five-minute video of people at a laptop webcam, held out of training. Its own labels were wrong too often to judge by (most of its "phones" the teacher never saw were chair backs and scarves), so every frame was relabelled by eye: one upright copy per frame, two independent labellers, and the 22 frames they were unsure of or disagreed on left out. 569 frames, 195 with a phone, in video order, so the app's reminder rule can be replayed over them.
- **Webcam frames are restored to 16:9.** Roboflow exported both webcam videos squashed into 640x640 squares. The app sees 16:9 frames with padding, so the frames go back to 640x360 before labelling, training and testing; otherwise every desk phone is 1.78 times too tall.
- **Nothing left unboxed.** A source's boxes are kept for the COCO classes it has (phone, laptop, book, TV); YOLO26x draws every other class at confidence 0.5, people included, since these sources draw people looser than COCO. The first run labelled only people and phones, so every laptop and remote was taught as background: it caught more phones but lost 4.5 points of person mAP and took 18 % of COCO's look-alikes for phones.
- **Outside COCO, the phones are YOLO26x's.** Every teacher phone at confidence 0.15 or more is a phone box (0.15 is where YOLO26x raises as many false alarms on COCO photos as the app's model does at its own 0.15). A picture is left out if the teacher sees a phone it is unsure of (0.05 to 0.15), or if a phone the source's labellers drew has no sure teacher phone on it. An earlier run kept the human boxes whenever the teacher saw them at 0.1; in the proctoring room people hold laptops, tablets and paper up to the camera, and that model learned that anything small in a hand is a phone. A cut at 0.5 was tried too (run D below) and changed nothing.
- **Hard negatives.** COCO photos of people with no phone in which YOLO26s sees a phone (0.1 or more) and YOLO26x sees none, mined from 20,000 (223 found): the mistakes themselves, rather than random look-alike photos. Adding a fine-tuned model's own 477 false phones from the same pool (run D) changed nothing either.
- **COCO replay.** 9,303 COCO training photos with COCO's own boxes: all 4,803 with a phone, 3,000 of people holding a look-alike (remote, mouse, book, cup, keyboard, bottle, clock) with no phone, and 1,500 of people with no phone. They keep the model's sense of people and phones in general, and teach what is not a phone. Another 3,000 people photos with no phone are the selection set, and 20,000 the mining pool; none of the three overlaps.

## How it is trained

Only the detection head learns (`freeze=23`); the backbone and neck stay as Ultralytics trained them, with their BatchNorm statistics fixed. SGD at lr 0.002 falling to a tenth, one warm-up round with the bias warm-up off: Ultralytics' default (0.1) is meant for training from scratch, and with it on, the second run lost two points of person mAP in its first round.

YOLO26 trains two heads, and the app's ONNX runs the one-to-many one (with the worker's own NMS). Ultralytics shifts the loss from that head to the other over a run, 0.8 down to 0.1, which in a short fine-tune sends about half the learning to a head the app never uses; `train.py` holds the app's head at 0.8. Early stopping is off and a checkpoint is kept every two rounds, because Ultralytics picks `best.pt` by all-class accuracy on validation and that is not the question; `evaluate.py select` picks the checkpoint by phones caught at a fixed false-alarm rate. A second run lets the neck learn too (`freeze=16`) with Ultralytics' feature distillation from YOLO26x, since matching the teacher may need more than the head.

A run can be blended with the stock weights (WiSE-FT, Wortsman et al. 2022): `train.py blend NAME SHARE` moves SHARE of the way from the stock weights to the fine-tuned ones, which keeps more of what the stock model knew.

## How it is judged

`evaluate.py` scores a picture as "phone" when any phone box clears the threshold, through the worker's own `detectors.py`, as in `../RESULTS.md`. Three kinds of pictures, kept apart:

- **Selection set:** 3,000 COCO training photos of people with no phone that nothing trains on. Each model's threshold is the one at which it raises as many false alarms there as the shipped model does at 0.15. Validation pictures cannot do this: they come from the training sources, and a fine-tuned model is quieter on them than anywhere else, which is how an earlier run looked better than it was.
- **Validation:** picks among runs and blends (`evaluate.py select`), by phones caught at that threshold.
- **Tests:** scored once, at the end, through the app's ONNX path.

`compare` gives McNemar's exact test on the pictures the two models disagree on. A fine-tuned model replaces the shipped one only if every check passes: more phones caught on the webcam tests, at least as many on the desk-webcam test, no more than 15 % more false alarms on the 2,929 COCO val photos with no phone, more webcam phones caught when both models raise the same number of those, no more look-alikes taken for phones, phone F1 on the 605 COCO photos within a point of the shipped model's, person accuracy on COCO val within half a point, and the same speed.

## Where it stands

No fine-tuned model passes every check above. The published 1.0 has the stock model at 0.15. Builds from 2026-11-22 had run B at round 8, threshold 0.36 (the last table in this section), and no release carried it; run held-B at round 1, threshold 0.24, no longer takes a pen in a hand for a phone (next section), and the phone check came after it (last section). The worker here runs run B again.

Every run raises the phone scores of photos with no phone in them. At the app's threshold the stock model alarms on 45 of the 3,000 selection photos; the distilled heads alarm on 107 to 160, and the new alarms are Wii remotes, TV remotes and other things held up like a phone, on which neither the stock model nor the teacher sees a phone. So each fine-tune has to run at a threshold of 0.3 to 0.45 to be as quiet as the stock model at 0.15, and there it catches fewer COCO phones (62 to 67 % of the validation ones against 69 %) and a few more desk-webcam ones (at best 74 % against 68 % of 121, run C round 8; blends in between). On the 569-frame desk test, at five false alarms each, the fine-tunes catch 65 to 73 % of the phones against the stock model's 70 %, and the order changes with the budget: noise. Four runs on the rebuilt set:

| Run | Change | At the stock model's false-alarm rate |
|---|---|---|
| A `distil2-head` | head only, teacher phones at 0.15 | desk 70 %, COCO 64 % (stock 69 / 70) |
| B `distil2-neck` | neck too, feature distillation from YOLO26x, 10 rounds | desk 64 to 68 %, COCO 61 to 63 % |
| C `distil3-head` | A plus 3,000 COCO photos of people holding look-alikes and 500 more of people | desk 74 %, COCO 62 % at round 8; blends 0.3 and 0.5 a wash |
| D `distil4-head` | C plus teacher phones at 0.5 only and run C's own 477 false phones as hard negatives | below the stock model on both |

Neither cleaner labels nor more, or more targeted, pictures of what is not a phone move the threshold, so the shift is not label noise and not a shortage of negatives. The likeliest remaining cause is the mix itself: a third of the training pictures have a phone in them, large and close, against one in twenty-five in COCO, so the head learns a higher prior for "phone" wherever a person is. YOLO26x at the same false-alarm rate catches 78 % of the webcam test phones and 78 % of the desk test ones with one false alarm, so the gain exists; hard labels from the teacher carry only part of it over to the small model. A fifth run, E (`distil5-neck`, run B's recipe on run C's set, 12 rounds), landed in run B's band and below it on the desk test.

### Judged in the desk view instead

The checks above hold every model to the stock model's false-alarm rate on COCO photos of people, which the app never sees. Held instead to its false-alarm rate on desk-webcam frames, the picture changes. The threshold comes from the proctoring validation frames (the only desk-webcam frames outside the test): the one at which a model raises as many false alarms on the 646 no-phone frames as the stock model does at 0.15. Run B at round 8 gets 0.36 there, its 0.7 blend 0.25; the thresholds did not use the test. The choice of run B did: twelve models were scored on the desk test before it was picked, so its desk numbers flatter it. Through the app's detector path on CPU:

| | stock at 0.15 | run B round 8 at 0.36 | its 0.7 blend at 0.25 |
|---|---|---|---|
| Desk test, phones caught (195) | 70.8 % | 79.0 % (20 only new, 4 only stock, p 0.0015) | 76.9 % (14 / 2, p 0.004) |
| Desk test, false alarms (374 frames) | 8 | 9 (3 / 2) | 10 (3 / 1) |
| Reminder rule replayed: episodes caught of 114, of the 18 lasting a second or more | 33, 12 | 34, 15 | 34, 13 |
| Reminder rule replayed: false switch-ons | 2 | 1 | 2 |
| Webcam tests, phones caught (1,039) | 65.8 % | 66.5 % (50 / 43, p 0.53) | 69.3 % (55 / 19, p 3e-5) |
| COCO val photos with no phone, false alarms (2,929) | 64 | 83 (32 / 13, p 0.007) | 97 (38 / 5, p 3e-7) |
| COCO val person mAP50-95 | 0.598 | 0.580 | 0.589 |
| COCO val phone mAP50-95 | 0.417 | 0.388 | 0.406 |
| COCO 605 phone F1 | 0.798 | 0.712 | 0.747 |
| CPU ms a frame in the worker, two threads | 109 | 109 | not timed |

So run B at round 8 catches eight more desk phones in a hundred at the same number of desk false alarms, and the phones it newly catches are ones held right in front of the face that the stock model scores near zero. It pays with 30 % more false alarms on COCO photos of people (Wii remotes and other things held like a phone), 1.8 points of person box accuracy on COCO, and most of the stock model's accuracy on small, distant COCO phones. The blend gives back half of the forgetting and gains on the outdoor webcam sets too, for more COCO false alarms and a smaller desk gain. One five-minute desk video is a thin basis for the main number; frames in it are correlated, so the p-values overstate the certainty. Run B at round 8 shipped from 2026-11-22 to 2026-12-22.

Not tried: a phone share near COCO's (sample the phone pictures down), the teacher's soft scores as targets, and a 16:9 input (832x480) so the desk view is not padded.

## People holding things (2026-12-22)

Run B at round 8 took a pen held at a desk for a phone and ended a session. A test set of people holding
things (`held.py`, `data/held`): 718 pictures looked at one by one, 301 phones in a hand and 417 other things
held (149 pens, 51 earbud cases, 44 empty hands, 38 remotes, and mugs, wallets, glasses, combs...). None is
near a training picture. Most of the pens come from one session filmed from the side, and most of the
phones from one webcam set of a few people.

**Why.** The whole family does it: at its threshold the stock model takes 28 % of the pens for phones and
the teacher YOLO26x 23 %; run B 34 %. Nothing in training said otherwise: pens are no COCO class, and every
desk frame on which the teacher was unsure of a phone had been left out, so the desk pictures without a
phone were only easy ones. (A slip also meant the "people holding look-alikes" replay held beds and
skateboards rather than remotes and cups; fixed.) Checking that phone beats every other class on a box does
not help: on pens run B gives phone as the top class 133 times in 150, because hard one-class labels push
every other class to near zero wherever something looks like a phone.

**What changed.** 4,566 more pictures of people holding things (`data/heldtrain`, other sets and splits
than the test), whose "no phone" stands whatever the teacher says, with feature distillation switched off
on them (the teacher makes the same mistake); each shown twice, and five times when run B saw a phone in it
(1,085 of 2,926). Mosaic off, so training sees single padded frames as the app does. From the stock
weights, run B's recipe otherwise; round 1 is best (later rounds lose desk phones).

**Threshold.** The lowest at which it raises no more false alarms than run B at 0.36 on the desk test (9 of
374) and on the proctoring validation frames (17 of 646): 0.24. Through the worker's detector:

| | stock at 0.15 | run B round 8 at 0.36 | held-B round 1 at 0.24 |
|---|---|---|---|
| Pens taken for phones (149) | 42 | 50 | 9 |
| Earbud cases (51) / remotes (38) / empty hands (44) | 26 / 2 / 2 | 22 / 5 / 3 | 17 / 4 / 4 |
| All held look-alikes (417) | 93 | 98 | 48 |
| Held phones caught (301) | 277 | 272 | 270 |
| Desk test phones caught (195) / false alarms (374) | 138 / 8 | 154 / 9 | 142 / 3 |
| Reminder rule replayed over the desk video: episodes caught (114), of the 18 of a second or more, false switch-ons | 33, 12, 2 | 34, 15, 1 | 30, 13, 0 |
| Person found at the desk (545 frames with one) | 97.4 % | 96.5 % | 98.0 % |
| Webcam test sets, phones caught (1,039) | 65.8 % | 66.5 % | 65.8 % |
| COCO val photos with no phone, false alarms (2,929) | 64 | 83 | 87 |
| COCO val person mAP50-95 | 0.598 | 0.580 | 0.582 |

The release gate was: no more than 15 pens; no more held look-alikes than the stock model; person found at
the desk within half a point of stock; reminder episodes within 3 of run B's, long ones within 2, and no
more false switch-ons. COCO person accuracy is reported, not gating: the app uses person boxes only to tell
that someone is at the desk. The desk test is one five-minute video, so a few episodes either way is noise.

Also tried, none better: continuing from run B (pens down to 13, desk a phone or two under), that run
blended back toward stock (gives the pen fix back with the forgetting), a pull toward the stock weights
after every step (`pull=`, L2-SP; person accuracy unchanged, so the loss comes from the labels, not from how
far the weights move) and the head alone (`freeze=23`; person still drops a point).

**A labelling slip (found 2026-12-23).** Three training sources box a region with a phone in it, not the
phone: hold-oghj8's "Holding Phone" and exam_cheating's "Use_phone" the hand and phone, phoneinhand's
"phone_in_hand" the head on a call. Those boxes were dropped, so the 84 of their phone pictures the teacher
saw no phone in (71, 10, 3) went into held2 and held5 as pictures with no phone, and held-B saw them about 250
times as held negatives, most of them phones held up close to the camera. Now a sure teacher phone must sit
inside each such region or the picture is left out, both builds stop if a phone picture would be kept with
no phone box (`python -m unittest test_held_labels`), and the verifier's box fixes go in before the repeats:

```bash
python held.py build-train
python dataset.py build held6 0.25 clear phones
python dataset.py fix held6 data/verify/labelfix.csv
python dataset.py repeat held6 runs/distil2-neck/epoch8.onnx
```

**The data audit (2026-12-23), held7.** An audit of the pictures and labels (lists in `data/verify/audit`,
its `report.md` first) found more. held7 is held6's recipe with these corrections: every picture the audit
found wrongly or ambiguously labelled is left out (`training-fixes.csv`; Open Images pictures judged not a
phone or unsure in `oi-drop.csv`; Open Images cordless and corded handsets), never relabelled; a drawn
desk phone that holds 70 % or more of a sure teacher phone is the same phone drawn loosely, not a second
phone; outline labels are read as boxes; a study-detection copy without labels no longer hides one with
them; test pictures and their near copies (`test-overlap.csv`, 10 bits) are out; no HaGRID, nor the COCO
pictures near it; the validation pool held out from both models (`data/verify/val3-final.csv`, and the
frames near it) is in no training split; the proctoring validation labels the audit corrected are fixed
(`proctval-fixes-held7.csv`). study-detection, hold-oghj8 and exam_cheating were exported stretched to
squares: each picture gets its upload's shape where Roboflow's image search gives one that is not square,
and otherwise a random width (0.75 to 1.33, new in every stored copy).

```bash
python held.py shapes
python held.py train-candidates heldtrain7 && python held.py build-train heldtrain7
python dataset.py build held7 0.25 clear phones audit pool=heldtrain7
python dataset.py fix held7 data/verify/labelfix.csv pool=heldtrain7
python dataset.py fix held7 data/verify/audit/proctval-fixes-held7.csv
python dataset.py repeat held7 runs/distil2-neck/epoch8.onnx
```

The fine-tuned weights are a derivative of Ultralytics' AGPL-3.0 model, like the rest of this folder.

## The phone verifier (2026-12-23)

A second look at each phone box the detector proposes (`verifier.py`, data in `data/verify`, see
`verifier_data.py` for the candidate indexes). DINOv2 ViT-S/14 (Apache 2.0) scores a square crop around
the box: 1.8 times its longest side, 168 px. Its last 4 blocks and a linear head on the CLS and mean patch
tokens are fine-tuned on the held5 training split (with `labelfix.csv`) and Open Images / COCO training
look-alikes, with webcam conditions added (box jitter, low resolution, low light, blur, noise, JPEG 30-70).
Each candidate (detector score 0.02 or more, top 3) is scored
`sigmoid((logit(det) + 0.5 * verifier_logit) / 1.5)`, a frame has a phone at 0.185 or more.

```bash
python verifier.py feats && python verifier.py probe          # frozen features and logistic heads
python verifier.py tune ft168 size=168 scale=1.8 blocks=4      # the pick
python verifier.py export ft168 && python verifier.py ship ft168 fp32
../../.venv-webcam/Scripts/python verifier.py bench runs/verifier/phone_verifier.onnx
python verifier.py final ft168
python evaluate.py replay verifierft168@0.185 heldB-epoch0@0.24 shipped@0.36
```

Every choice was made on validation: 20 % of the training groups of each source, and the proctoring
validation frames. The threshold is the lowest at which the proctoring frames raise no more than 16 of 646
false alarms and the validation pictures no more false alarms than the detector alone at 0.24. Fine-tuning
beat a frozen backbone (validation plus proctoring phones caught: 1,276 against 1,211 at best), 168 px
matched 224 at less cost, 112 px and a 2.4 crop were worse, 2 blocks worse than 4. The synthetic inpainted
look-alikes did not help on real validation pictures and are left out. The threshold rule spends what
the verifier gains on phones caught, not on fewer false alarms:

| Test (pictures) | detector alone at 0.24 | with the verifier | McNemar p |
|---|---|---|---|
| Desk phones (195) / false alarms (374) | 142 / 3 | 161 / 6 | 2e-5 / 0.25 |
| Held phones (301) / look-alikes (417) | 270 / 48 | 290 / 42 | 2e-6 / 0.41 |
| Pens (149) / earbud cases (51) | 9 / 17 | 4 / 16 | |
| Everyday look-alikes, tablets aside (1,562) / tablets (26) | 119 / 19 | 85 / 22 | 1e-4 / 0.25 |
| Fresh phones (181) / false alarms (241) | 127 / 5 | 153 / 9 | 2e-7 / 0.22 |
| Proctoring phones (121) / false alarms (646) | 81 / 16 | 103 / 16 | 3e-5 / 1 |
| Reminder replay: episodes (114), 1 s+ (18), false switch-ons | 30, 13, 0 | 38, 16, 0 | |

86.5 MB (fp32; int8 is 22.9 MB and twice as fast, a little weaker on validation). About 40 ms a crop at 2
threads next to a 130 ms detector frame. On DirectML one crop at a time is fastest: batches of 2 or 3
take 6 times as long.

A second operating point (`verifier.py quiet`, `runs/verifier/config-recall.json`), chosen on validation
after the tests above had been seen: the highest threshold that still catches the detector's validation
and proctoring phones, the fusion with the fewest false alarms there (w 1, floor 0.02, T 0.83). On the tests:
desk 125 / 1, held 274 phones and 12 look-alikes (pens 0, earbud cases 3), everyday 14 (tablets 3), fresh
120 / 0, proctoring 82 / 1; replay 24 episodes, 9 long, no false switch-ons.

Checked after (validation only): the held5 negatives on phone pictures of hold-oghj8, phoneinhand and
exam_cheating (56 rows on 41 pictures) were all already fixed by `labelfix.csv`. Leaving the everyday
tablets out, or weighting look-alikes beside a person and the inpainted ones three times, changed nothing
beyond the spread between two seeds (`verifier.py compare`). The whole path (crop, model, fusion) costs
0.32 of a detector frame for one candidate and 0.88 for three (`verifier.py path`).

### The set-up with the phone check (2026-12-23, night)

The worker here doesn't run it: it runs run B round 8 at 0.36 on its own ("Where it stands").
This is the set-up that was frozen then.

It was frozen on validation before any test look (diary: `notes/plans/phone-finetune.md`,
"Frozen set-up"): the detector heldI round 1 (`runs/heldI/epoch0.onnx`, the worker's `phone_detector.onnx`)
proposes phone boxes at 0.02 or more; the phone check looks at the top 2, one crop at a time, and a frame
has a phone at `sigmoid((logit(det) + 4 * verifier_logit) / 5) >= 0.545`. The phone check is the mean of
three seeds' weights of the ft168 recipe trained on `train-heldI-v2.csv` (`runs/verifier/ft168v2-avg`),
shipped in fp16 (`runs/verifier/v2/phone_verifier-fp16.onnx`, the worker's `phone_check.onnx`; fp16 changed
1 of 2,518 validation decisions against fp32). Ultralytics' export writes the training data's full path
into the ONNX "description" metadata; the shipped `phone_detector.onnx` (sha256 129b3232…) is
`runs/heldI/epoch0.onnx` (1b1f8b43…) with that one entry deleted (`onnx`: drop it from
`metadata_props`, `onnx.save`), and gives byte-identical outputs on 200 val3-v2 frames on CPU and DirectML.
`phone_check.onnx` (43c85dcd…) has no metadata. Neither file holds a user path or name.

Its training list (`verifier.py pictures held7 pictures-held7-v2.csv`) is held7's training split as trained
(put-back and renamed pictures included), the object pictures and the everyday look-alikes, without
synthetic pictures, the audit's lists, val3-v2 (val3-final less the 63 pictures sharing a capture session
with training) by group and by capture session (`session_key`), and any validation or test picture or
mirror image of one. On object and everyday pictures a detector box on no labelled object is skipped, not
taught as "no phone". The threshold rule (`verifier.py rule3`): on val3-v2, at most half of the shipped
detector's 83 false alarms at 0.24, at least its 165 proctoring and 99 other phones; then most phones.
The pick catches 232 + 111 with 41 false alarms.

```bash
python verifier.py pictures held7 pictures-held7-v2.csv && python verifier.py labelfix-carry pictures-held7-v2.csv
python verifier.py train-rows runs/heldI/epoch0.onnx pictures-held7-v2.csv train-heldI-v2.csv   # DirectML: .venv-webcam
python verifier.py seeds ft168v2 train=train-heldI-v2.csv det=heldI
python verifier.py average ft168v2-avg ft168v2-s0 ft168v2-s1 ft168v2-s2
python verifier.py rule3 ft168v2-s0 ft168v2-avg det=heldI
../../.venv-webcam/Scripts/python score_desk.py data/desk-own/<date-time>   # a desk test of your own (record_desk.py)
```

Development tests: this set-up was scored on them once, but earlier runs were scored on the same pictures many
times and choices were made from them, so none of them is unseen. Against the shipped detector alone at 0.24
(exact McNemar, which treats related frames as independent, so the p-values are too small):

| Test (pictures) | shipped | new | p |
|---|---|---|---|
| Desk phones (195) / false alarms (374) | 142 / 3 | 166 / 5 | 3e-6 / 0.62 |
| Held phones (301) / look-alikes (417) | 270 / 48 | 290 / 26 | 2e-4 / 0.003 |
| Pens (149) / earbuds cases (20) / earbuds (31) | 9 / 10 / 7 | 3 / 3 / 6 | |
| Everyday look-alikes, tablets aside (1,559) / tablets (26) | 117 / 19 | 41 / 13 | 1e-13 / 0.11 |
| Fresh phones (186) / false alarms (236) | 137 / 2 | 159 / 4 | 1e-4 / 0.62 |
| Proctoring phones (114) / false alarms (653) | 77 / 20 | 103 / 7 | 3e-6 / 0.019 |
| Roboflow coco605 phones (210) / false alarms (395) | 146 / 17 | 167 / 22 | 5e-4 / 0.36 |
| Reminder replay: episodes (114), 1 s+ (18), false switch-ons | 30, 13, 0 | 41, 15, 0 | |

The fresh row was corrected on 2026-12-25: it had said 130, because the old detector's boxes away from the labelled
phone were dropped and the new set-up's were not.

The phone check learned earbuds cases from one case (15 pictures) and no hand-held remote; remote
controls appear only as COCO and Open Images pictures.
