"""An audio output that stays on the system's default device.

QAudioOutput takes the device that is the default when it is created and keeps it, so changing the
default in Windows would leave the app playing on the old one until it is restarted.
"""

from __future__ import annotations

from PySide6.QtCore import QObject
from PySide6.QtMultimedia import QAudioOutput, QMediaDevices


def default_audio_output(parent: QObject) -> QAudioOutput:
    output = QAudioOutput(parent)
    devices = QMediaDevices(output)     # lives and dies with the output

    def follow() -> None:
        device = QMediaDevices.defaultAudioOutput()
        if output.device() != device:   # the signal is also sent for devices that are not the default
            output.setDevice(device)

    devices.audioOutputsChanged.connect(follow)
    return output
