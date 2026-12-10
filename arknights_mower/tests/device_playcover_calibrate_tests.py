"""The calibration report is assembled from a frame without touching a device."""

import numpy as np
import pytest

from arknights_mower.utils.device.playcover.calibrate import (
    PROBE_POINTS,
    calibration_report,
    describe_frame,
    format_report,
    main,
)
from arknights_mower.utils.device.playcover.geometry import (
    STANDARD_FRAME_HEIGHT,
    STANDARD_FRAME_WIDTH,
    ContentRect,
    GeometryError,
)


def letterboxed_window(width=1180, height=820, bar=90):
    frame = np.zeros((height, width, 4), dtype=np.uint8)
    frame[:, :, 3] = 255
    frame[bar : height - bar, :, :3] = 120
    return frame, bar


class TestDescribeFrame:
    def test_reports_size_channels_and_corner(self):
        frame, _ = letterboxed_window()
        summary = describe_frame(frame)
        assert summary["size"] == (1180, 820)
        assert summary["channels"] == 4
        assert summary["corner"] == [0, 0, 0]

    def test_mean_is_rounded(self):
        frame = np.zeros((4, 4, 4), dtype=np.uint8)
        frame[:, :, :3] = 10
        assert describe_frame(frame)["mean"] == [10.0, 10.0, 10.0]


class TestCalibrationReport:
    def test_detects_the_bars_and_reports_the_rect(self):
        frame, bar = letterboxed_window()
        report = calibration_report(frame)
        assert report["rect"]["y"] == bar
        assert report["rect"]["height"] == frame.shape[0] - 2 * bar
        assert report["rect"]["width"] == frame.shape[1]

    def test_produces_a_standard_frame(self):
        frame, _ = letterboxed_window()
        report = calibration_report(frame)
        assert report["standard_frame"] == [
            STANDARD_FRAME_HEIGHT,
            STANDARD_FRAME_WIDTH,
            3,
        ]

    def test_explicit_rect_is_used_verbatim(self):
        frame, _ = letterboxed_window()
        rect = ContentRect(10, 20, 400, 300)
        report = calibration_report(frame, rect)
        assert report["rect"]["describe"] == "400×300@(10,20)"
        assert report["note"] == "使用命令行指定的矩形"

    def test_explicit_rect_outside_the_window_is_rejected(self):
        frame, _ = letterboxed_window()
        with pytest.raises(GeometryError, match="超出窗口"):
            calibration_report(frame, ContentRect(100, 100, 2000, 2000))

    def test_agreement_with_the_centered_rect_is_reported(self):
        # A window that is already 16:9 has no bars and matches the centred
        # rectangle exactly, so no manual correction is implied.
        frame = np.zeros((720, 1280, 4), dtype=np.uint8)
        frame[:, :, :3] = 75
        report = calibration_report(frame)
        assert "一致" in report["note"]

    def test_probe_points_are_mapped_into_the_content_rect(self):
        frame, _ = letterboxed_window()
        report = calibration_report(frame)
        assert [probe["frame"] for probe in report["probes"]] == PROBE_POINTS
        rect = ContentRect(
            **{k: report["rect"][k] for k in ("x", "y", "width", "height")}
        )
        for probe in report["probes"]:
            window_x, window_y = probe["window"]
            assert rect.x <= window_x < rect.x + rect.width
            assert rect.y <= window_y < rect.y + rect.height


class TestFormatReport:
    def test_includes_the_rect_line_ready_to_paste(self):
        frame, bar = letterboxed_window()
        text = format_report(calibration_report(frame))
        assert "content_rect:" in text
        assert f"[0, {bar}, 1180, {820 - 2 * bar}]" in text

    def test_names_the_protocol_window_and_frame(self):
        frame, _ = letterboxed_window()
        text = format_report(calibration_report(frame))
        assert "1180×820" in text
        assert "1920×1080" in text


class TestCommandLine:
    def test_missing_address_is_a_usage_error(self):
        with pytest.raises(SystemExit):
            main([])

    def test_unreachable_address_exits_two(self, capsys):
        import socket

        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        code = main(["--address", f"127.0.0.1:{port}", "--timeout", "0.2"])
        assert code == 2
        assert "失败" in capsys.readouterr().err

    def test_malformed_rect_is_a_usage_error(self, tmp_path):
        import socket

        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        with pytest.raises(SystemExit, match="四个整数"):
            main(["--address", f"127.0.0.1:{port}", "--rect", "1,2,3"])
