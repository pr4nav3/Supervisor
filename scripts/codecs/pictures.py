
# Test only: a picture instead of the camera this machine does not have. Runs inside cv2's loader.
def _stand_in(names, folder):
    import time
    class VideoCapture:
        def __init__(self, *args):
            picture = names["resize"](names["imread"](os.path.join(folder, "picture.png")), (1280, 720))
            self.frames = [picture, picture[:, ::-1].copy()]; self.count = 0
        def isOpened(self): return True
        def set(self, *args): return True
        def read(self):
            time.sleep(0.03); self.count += 1
            return True, self.frames[self.count // 60 % 2].copy()
        def release(self): pass
    names["VideoCapture"] = VideoCapture
_stand_in(globals(), LOADER_DIR)
