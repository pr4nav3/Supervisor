; An update copies over what is there and deletes nothing, so a file a new version no longer has
; stays for good, after an uninstall too. Name it here.
!macro NSIS_HOOK_POSTINSTALL
  Delete "$INSTDIR\webcam\models\yolo26s.onnx" ; the camera model of 1.0.0, 38 MB
!macroend
