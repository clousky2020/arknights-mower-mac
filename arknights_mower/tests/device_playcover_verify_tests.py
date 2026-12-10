"""Tests for the live verification tool."""

import numpy as np
import pytest

from arknights_mower.utils.device.playcover import verify as verify_module
from arknights_mower.utils.device.playcover.client import PlayToolsError
from arknights_mower.utils.device.playcover.device import DeviceUnavailable
from arknights_mower.utils.device.playcover.geometry import (
    STANDARD_FRAME_HEIGHT,
    STANDARD_FRAME_WIDTH,
    ContentRect,
)
from arknights_mower.utils.device.playcover.verify import (
    TAP_CHANGE_THRESHOLD,
    format_report,
    scene_label,
    verify,
    verify_capture,
    verify_connection,
    verify_input,
    verify_recognition,
)


class FakeDevice:
    """A device whose frames and window size a test controls."""

    def __init__(self, size=(2560, 1440), frame_value=120):
        self.window_size = size
        self.content_rect = ContentRect(0, 0, *size)
        self.frame_value = frame_value
        self.taps: list[tuple[int, int]] = []
        self.closed = False
        self.frames = []

    def connect(self):
        pass

    def check_current_focus(self):
        return True

    def close(self):
        self.closed = True

    def capture_frame(self):
        if self.frames:
            return self.frames.pop(0)
        return np.full(
            (STANDARD_FRAME_HEIGHT, STANDARD_FRAME_WIDTH, 3),
            self.frame_value,
            dtype=np.uint8,
        )

    def tap(self, point):
        self.taps.append(point)

    def screencap(self, *, recover=True):
        import cv2

        img = self.capture_frame()
        return None, img, cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)


def black_frame():
    return np.zeros((STANDARD_FRAME_HEIGHT, STANDARD_FRAME_WIDTH, 3), dtype=np.uint8)


class TestSceneLabel:
    def test_known_value_is_named(self):
        assert scene_label(1) == "INDEX"

    def test_unknown_value_falls_back_to_number(self):
        assert scene_label(424242) == "424242"


class TestConnectionStage:
    def test_reports_window_and_rect(self):
        stage = verify_connection(FakeDevice())
        assert stage["ok"] is True
        assert stage["window"] == [2560, 1440]
        assert stage["content_rect"] == [0, 0, 2560, 1440]
        assert stage["aspect"] == pytest.approx(1.7778, abs=1e-3)


class TestCaptureStage:
    def test_passes_on_standard_frames(self):
        stage = verify_capture(FakeDevice())
        assert stage["ok"] is True
        assert stage["frame_shape"] == [
            STANDARD_FRAME_HEIGHT,
            STANDARD_FRAME_WIDTH,
            3,
        ]
        assert stage["dtype"] == "uint8"

    def test_fails_when_frame_has_wrong_shape(self):
        device = FakeDevice()
        device.frames = [np.zeros((10, 10, 3), dtype=np.uint8)]
        assert verify_capture(device, frames=1)["ok"] is False

    def test_reports_timing_per_frame(self):
        stage = verify_capture(FakeDevice(), frames=3)
        assert len(stage["timing_ms"]) == 3

    def test_detects_live_updates(self):
        device = FakeDevice()
        device.frames = [
            np.full((STANDARD_FRAME_HEIGHT, STANDARD_FRAME_WIDTH, 3), value, np.uint8)
            for value in (10, 20, 30)
        ]
        assert verify_capture(device, frames=3)["frames_differ"] is True

    def test_static_frames_are_reported_as_not_differing(self):
        assert verify_capture(FakeDevice(), frames=2)["frames_differ"] is False


class TestRecognitionStage:
    def test_black_frame_is_captured_but_not_usable(self):
        stage = verify_recognition(FakeDevice(frame_value=0))
        assert stage["ok"] is True
        assert stage["black"] is True
        assert stage["usable"] is False

    def test_scene_value_has_a_name(self):
        stage = verify_recognition(FakeDevice(frame_value=0))
        assert stage["scene_name"] == scene_label(stage["scene"])


class TestInputStage:
    def test_change_above_threshold_passes(self):
        device = FakeDevice()
        before = np.zeros((STANDARD_FRAME_HEIGHT, STANDARD_FRAME_WIDTH, 3), np.uint8)
        after = np.full((STANDARD_FRAME_HEIGHT, STANDARD_FRAME_WIDTH, 3), 250, np.uint8)
        device.frames = [before, after]
        stage = verify_input(device, (960, 540))
        assert stage["ok"] is True
        assert stage["changed_fraction"] == 1.0
        assert device.taps == [(960, 540)]

    def test_identical_frames_fail(self):
        device = FakeDevice()
        frame = np.full((STANDARD_FRAME_HEIGHT, STANDARD_FRAME_WIDTH, 3), 5, np.uint8)
        device.frames = [frame, frame.copy()]
        stage = verify_input(device, (10, 10))
        assert stage["ok"] is False
        assert stage["changed_fraction"] == 0.0

    def test_small_change_below_threshold_fails(self):
        device = FakeDevice()
        before = np.zeros((STANDARD_FRAME_HEIGHT, STANDARD_FRAME_WIDTH, 3), np.uint8)
        after = before.copy()
        after[0, 0] = 255
        device.frames = [before, after]
        stage = verify_input(device, (10, 10))
        assert stage["changed_fraction"] < TAP_CHANGE_THRESHOLD
        assert stage["ok"] is False

    def test_saves_before_and_after_images(self, tmp_path):
        device = FakeDevice()
        before = np.zeros((STANDARD_FRAME_HEIGHT, STANDARD_FRAME_WIDTH, 3), np.uint8)
        after = np.full((STANDARD_FRAME_HEIGHT, STANDARD_FRAME_WIDTH, 3), 90, np.uint8)
        device.frames = [before, after]
        stage = verify_input(device, (1, 1), out_dir=tmp_path)
        assert (tmp_path / "before.png").is_file()
        assert (tmp_path / "after.png").is_file()
        assert stage["images"]["before"].endswith("before.png")


class TestVerifyAggregation:
    def _patch(self, monkeypatch, device):
        monkeypatch.setattr(verify_module, "PlayCoverDevice", lambda *a, **k: device)

    def test_all_stages_pass_and_device_is_closed(self, monkeypatch):
        device = FakeDevice()
        self._patch(monkeypatch, device)
        report = verify("127.0.0.1:1717")
        assert [stage["stage"] for stage in report["stages"]] == [
            "connection",
            "capture",
            "recognition",
        ]
        assert device.closed is True

    def test_black_screen_fails_the_run(self, monkeypatch):
        self._patch(monkeypatch, FakeDevice(frame_value=0))
        report = verify("127.0.0.1:1717")
        assert report["ok"] is False

    def test_connection_failure_is_reported_not_raised(self, monkeypatch):
        class Broken(FakeDevice):
            def connect(self):
                raise DeviceUnavailable("拒绝连接")

        device = Broken()
        self._patch(monkeypatch, device)
        report = verify("127.0.0.1:1717")
        assert report["ok"] is False
        assert "拒绝连接" in report["error"]
        assert device.closed is True

    def test_protocol_error_is_reported(self, monkeypatch):
        class Broken(FakeDevice):
            def connect(self):
                raise PlayToolsError("版本不支持")

        self._patch(monkeypatch, Broken())
        report = verify("127.0.0.1:1717")
        assert "版本不支持" in report["error"]

    def test_tap_stage_only_runs_when_requested(self, monkeypatch):
        self._patch(monkeypatch, FakeDevice())
        assert "input" not in [s["stage"] for s in verify("x")["stages"]]

    def test_tap_stage_runs_and_is_recorded(self, monkeypatch):
        device = FakeDevice()
        before = np.zeros((STANDARD_FRAME_HEIGHT, STANDARD_FRAME_WIDTH, 3), np.uint8)
        after = np.full((STANDARD_FRAME_HEIGHT, STANDARD_FRAME_WIDTH, 3), 200, np.uint8)
        device.frames = [before, after]
        self._patch(monkeypatch, device)
        report = verify("x", tap=(100, 200))
        assert "input" in [s["stage"] for s in report["stages"]]
        assert device.taps == [(100, 200)]


class TestFormatReport:
    def test_renders_each_stage_and_verdict(self, monkeypatch):
        device = FakeDevice()
        monkeypatch.setattr(verify_module, "PlayCoverDevice", lambda *a, **k: device)
        text = format_report(verify("127.0.0.1:1717"))
        assert "连接" in text
        assert "截图" in text
        assert "识别" in text
        assert "结论：" in text

    def test_reports_failure_text(self, monkeypatch):
        monkeypatch.setattr(
            verify_module, "PlayCoverDevice", lambda *a, **k: FakeDevice(frame_value=0)
        )
        assert "未通过" in format_report(verify("127.0.0.1:1717"))

    def test_includes_error_line(self):
        report = {"address": "x", "stages": [], "ok": False, "error": "拒绝连接"}
        assert "拒绝连接" in format_report(report)


class TestCaptureTimeout:
    """A service that handshakes but never renders has its own diagnosis."""

    def _device(self):
        from arknights_mower.utils.device.playcover.client import PlayToolsTimeout

        class Silent(FakeDevice):
            def capture_frame(self):
                raise PlayToolsTimeout("读取 4 字节超时，已收到 0 字节")

        return Silent()

    def test_stage_fails_without_raising(self):
        stage = verify_capture(self._device())
        assert stage["ok"] is False
        assert "超时" in stage["error"]

    def test_hint_names_the_usual_cause(self):
        stage = verify_capture(self._device())
        assert "窗口可见" in stage["hint"]

    def test_connection_stage_stays_in_the_report(self, monkeypatch):
        monkeypatch.setattr(
            verify_module, "PlayCoverDevice", lambda *a, **k: self._device()
        )
        report = verify("127.0.0.1:1717")
        stages = [stage["stage"] for stage in report["stages"]]
        assert stages == ["connection", "capture"]
        assert report["stages"][0]["ok"] is True

    def test_report_renders_the_hint(self, monkeypatch):
        monkeypatch.setattr(
            verify_module, "PlayCoverDevice", lambda *a, **k: self._device()
        )
        assert "窗口可见" in format_report(verify("127.0.0.1:1717"))
