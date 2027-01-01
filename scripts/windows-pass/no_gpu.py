
# TESTING BRANCH ONLY. Runs inside cv2's loader in the packaged worker, before detectors.py loads onnxruntime:
# with TEST_REFUSE, DirectML takes on no model (detector) or only the first one (check), with onnxruntime's own error.
def _refuse():
    how = os.environ.get("TEST_REFUSE")
    if not how:
        return
    import onnxruntime as ort
    from onnxruntime.capi.onnxruntime_pybind11_state import Fail
    class InferenceSession(ort.InferenceSession):
        asked = 0
        def __init__(self, model, sess_options=None, providers=None, **more):
            self.on_gpu = "Dml" in str(providers)
            InferenceSession.asked += self.on_gpu
            if self.on_gpu and how == "hang":  # a driver that never answers
                import time
                time.sleep(86400)
            if self.on_gpu and (how == "detector" or InferenceSession.asked == 2):
                raise Fail("[ONNXRuntimeError] : 1 : FAIL : Exception during initialization: DmlGraphFusionHelper.cpp(400): 80070057 The parameter is incorrect.")
            super().__init__(model, sess_options=sess_options, providers=["CPUExecutionProvider"] if self.on_gpu else providers, **more)
        def get_providers(self):
            return ["DmlExecutionProvider", "CPUExecutionProvider"] if self.on_gpu else super().get_providers()
    ort.InferenceSession = InferenceSession
_refuse()
