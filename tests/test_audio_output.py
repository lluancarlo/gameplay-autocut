"""The players' audio follows the system's default device."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_moves_to_the_new_default_device(app, monkeypatch):
    from PySide6.QtCore import QObject
    from PySide6.QtMultimedia import QAudioDevice, QMediaDevices

    from src.audio_output import default_audio_output

    parent = QObject()
    output = default_audio_output(parent)
    moved = []
    monkeypatch.setattr(output, "setDevice", moved.append)
    devices = output.findChild(QMediaDevices)

    monkeypatch.setattr(QMediaDevices, "defaultAudioOutput", staticmethod(lambda: output.device()))
    devices.audioOutputsChanged.emit()
    assert moved == []                          # the default is still the same: nothing to move

    other = QAudioDevice()                      # a null device stands for "another one"
    monkeypatch.setattr(output, "device", lambda: "the old one")
    monkeypatch.setattr(QMediaDevices, "defaultAudioOutput", staticmethod(lambda: other))
    devices.audioOutputsChanged.emit()
    assert moved == [other]
