
# Test only: a picture instead of the camera this machine does not have. Runs inside cv2's loader.
def _stand_in(names, folder):
    import time
    # With LOAD_OUT: times every look, and with LOAD_BOXES the detector also sees that many likely phones, look after look.
    def _load():
        import json, sys, time
        out, boxes = os.environ.get("LOAD_OUT"), int(os.environ.get("LOAD_BOXES", 0))
        if not out: return
        detectors, times = sys.modules["detectors"], {"detector": [], "check": []}
        def timed(owner, name, what, more=lambda found: found):
            real = getattr(owner, name)
            def call(*args):
                began = time.perf_counter(); found = more(real(*args)); times[what].append(1000 * (time.perf_counter() - began))
                if len(times[what]) % 10 == 0:
                    with open(out, "w") as file: json.dump(times, file)
                return found
            setattr(owner, name, call)
        phone = detectors.CELL_PHONE_CLASS
        timed(detectors.UltralyticsYoloDetector, "detect", "detector",
              lambda found: [b for b in found if b.class_id != phone] + [detectors.Box(300 + 300 * i, 200, 90, 160, 0.5, phone) for i in range(boxes)])
        if hasattr(detectors, "PhoneVerifier"): timed(detectors.PhoneVerifier, "check", "check")
        if boxes: sys.modules["labels"].Hysteresis.recent_hit = lambda self: True
    class VideoCapture:
        def __init__(self, *args):
            picture = names["resize"](names["imread"](os.path.join(folder, "picture.png")), (1280, 720))
            self.frames = [picture, picture[:, ::-1].copy()]; self.count = 0
        def isOpened(self): return True
        def set(self, *args): return True
        def read(self):
            if not self.count: _load()
            time.sleep(0.03); self.count += 1
            return True, self.frames[self.count // 60 % 2].copy()
        def release(self): pass
    names["VideoCapture"] = VideoCapture
_stand_in(globals(), LOADER_DIR)
