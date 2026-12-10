"""PlayTools framing and content-rect geometry are verified without a device.

Both modules are pure: the protocol owns byte layout and the geometry owns
array transforms. The tests below pin the wire format documented in the
reference client and prove the capture and input directions share one mapping.
"""

import struct

import numpy as np
import pytest

from arknights_mower.utils.device.playcover.geometry import (
    STANDARD_FRAME_HEIGHT,
    STANDARD_FRAME_WIDTH,
    ContentRect,
    GeometryError,
    assert_standard_frame,
    crop_and_resize,
    detect_content_rect,
    frame_to_window,
    gesture_to_window,
    standard_content_rect,
    window_to_frame,
)
from arknights_mower.utils.device.playcover.protocol import (
    COMMAND_SCRN,
    COMMAND_SIZE,
    COMMAND_TERM,
    COMMAND_VERN,
    HANDSHAKE_REQUEST,
    MAX_TOUCH_STEP,
    MIN_PROTOCOL_VERSION,
    ProtocolError,
    ShortRead,
    TouchPhase,
    VersionRejected,
    check_screencap_length,
    decode_handshake,
    decode_screencap_length,
    decode_size,
    decode_version,
    encode_request,
    encode_touch,
    expected_screencap_length,
    iter_touch_points,
)


class TestRequestFraming:
    def test_length_prefix_counts_only_the_command_bytes(self):
        assert encode_request(b"SCRN") == b"\x00\x04SCRN"

    def test_every_command_uses_the_same_prefix(self):
        for command in (COMMAND_VERN, COMMAND_SIZE, COMMAND_SCRN, COMMAND_TERM):
            assert encode_request(command)[:6] == b"\x00\x04" + command

    def test_command_length_is_big_endian(self):
        assert encode_request(b"X" * 10) == b"\x00\x0a" + b"X" * 10

    def test_empty_command_is_rejected(self):
        with pytest.raises(ValueError, match="不能为空"):
            encode_request(b"")

    def test_handshake_is_the_documented_literal(self):
        assert HANDSHAKE_REQUEST == b"MAA\x00"


class TestResponseDecoding:
    def test_handshake_accepts_okay(self):
        decode_handshake(b"OKAY")

    def test_handshake_rejects_anything_else(self):
        with pytest.raises(ProtocolError, match="握手应答无效"):
            decode_handshake(b"NOPE")

    def test_version_is_read_big_endian(self):
        assert decode_version(b"\x00\x00\x00\x02") == 2

    def test_version_below_minimum_is_rejected(self):
        with pytest.raises(VersionRejected) as caught:
            decode_version(b"\x00\x00\x00\x01")
        assert caught.value.version == 1
        assert caught.value.minimum == MIN_PROTOCOL_VERSION

    def test_version_requires_four_bytes(self):
        with pytest.raises(ShortRead):
            decode_version(b"\x00\x00")

    def test_size_is_width_then_height(self):
        assert decode_size(b"\x04\x38\x07\x80") == (1080, 1920)

    def test_zero_size_is_rejected(self):
        with pytest.raises(ProtocolError, match="尺寸应答无效"):
            decode_size(b"\x00\x00\x07\x80")

    def test_screencap_length_is_big_endian(self):
        assert decode_screencap_length(b"\x00\x7e\x90\x00") == 0x7E9000

    def test_zero_screencap_length_is_rejected(self):
        with pytest.raises(ProtocolError, match="截图长度为零"):
            decode_screencap_length(b"\x00\x00\x00\x00")


class TestScreencapLengthAgreement:
    def test_rgba_length_for_1080_by_1920(self):
        assert expected_screencap_length(1080, 1920) == 1080 * 1920 * 4

    def test_matching_length_passes(self):
        check_screencap_length(1080 * 1920 * 4, 1080, 1920)

    def test_mismatched_length_is_an_error(self):
        # The reference client only warns here and resizes the buffer anyway.
        with pytest.raises(ProtocolError, match="不符"):
            check_screencap_length(1080 * 1920 * 3, 1080, 1920)


class TestTouchFraming:
    def test_began_payload_layout(self):
        assert encode_touch(TouchPhase.BEGAN, 0x0102, 0x0304, 0) == (
            b"\x00\x01\x02\x03\x04\x00"
        )

    def test_payload_is_six_bytes(self):
        assert len(encode_touch(TouchPhase.MOVED, 10, 20, 0)) == 6

    def test_contact_is_the_sixth_byte(self):
        assert encode_touch(TouchPhase.ENDED, 1, 1, 7)[5] == 7

    def test_unknown_phase_is_rejected(self):
        with pytest.raises(ValueError, match="未知触控阶段"):
            encode_touch(2, 0, 0, 0)

    def test_contact_outside_one_byte_is_rejected(self):
        with pytest.raises(ValueError, match="contact"):
            encode_touch(TouchPhase.BEGAN, 0, 0, 256)

    def test_coordinates_clamp_instead_of_wrapping(self):
        # A negative or oversized value must not wrap to the opposite edge.
        assert (
            encode_touch(TouchPhase.MOVED, -5, 70_000, 0) == b"\x01\x00\x00\xff\xff\x00"
        )


class TestGestureSequence:
    def test_gesture_opens_moves_and_releases_at_the_last_point(self):
        payloads = list(iter_touch_points([(10, 20), (30, 40), (50, 60)]))
        assert [payload[0] for payload in payloads] == [
            TouchPhase.BEGAN,
            TouchPhase.MOVED,
            TouchPhase.ENDED,
        ]
        assert payloads[-1] == encode_touch(TouchPhase.ENDED, 50, 60, 0)

    def test_the_release_itself_carries_the_final_point(self):
        # No separate move repeats the endpoint, so the last payload is the
        # only one that names it.
        payloads = list(iter_touch_points([(1, 1), (2, 2), (3, 3), (4, 4)]))
        encoded = [payload[1:5] for payload in payloads]
        assert encoded[-1] == encode_touch(0, 4, 4, 0)[1:5]
        assert encoded.count(encoded[-1]) == 1

    def test_consecutive_duplicates_collapse(self):
        payloads = list(iter_touch_points([(5, 5), (5, 5), (6, 6)]))
        assert [payload[0] for payload in payloads] == [
            TouchPhase.BEGAN,
            TouchPhase.ENDED,
        ]

    def test_single_point_gesture_still_releases(self):
        payloads = list(iter_touch_points([(7, 8)]))
        assert [payload[0] for payload in payloads] == [
            TouchPhase.BEGAN,
            TouchPhase.ENDED,
        ]

    def test_empty_gesture_is_rejected(self):
        with pytest.raises(ValueError, match="至少需要一个点"):
            list(iter_touch_points([]))

    def test_two_endpoints_still_produce_move_payloads(self):
        # A press and a release at different places, with nothing in between,
        # is read by the game as a tap: scrolling would never move.
        payloads = list(iter_touch_points([(100, 100), (100, 900)]))
        phases = [payload[0] for payload in payloads]
        assert phases[0] == TouchPhase.BEGAN
        assert phases[-1] == TouchPhase.ENDED
        assert phases.count(TouchPhase.MOVED) >= 1

    def test_subdivision_keeps_every_step_within_the_cap(self):
        payloads = list(iter_touch_points([(0, 0), (1000, 0)]))
        coords = [struct.unpack(">HH", payload[1:5]) for payload in payloads]
        spans = [
            abs(later[0] - earlier[0]) for earlier, later in zip(coords, coords[1:])
        ]
        assert spans and max(spans) <= MAX_TOUCH_STEP

    def test_subdivision_interpolates_along_the_original_path(self):
        payloads = list(iter_touch_points([(0, 0), (0, 640)]))
        coords = [struct.unpack(">HH", payload[1:5]) for payload in payloads]
        assert all(x == 0 for x, _ in coords)
        assert coords[0][1] == 0 and coords[-1][1] == 640
        assert coords[1][1] < coords[len(coords) // 2][1] < coords[-2][1]

    def test_short_hop_is_not_subdivided(self):
        payloads = list(iter_touch_points([(10, 10), (30, 20)]))
        assert [payload[0] for payload in payloads] == [
            TouchPhase.BEGAN,
            TouchPhase.ENDED,
        ]


@pytest.fixture
def window_rgba():
    """A 1080×1920 RGBA window whose content is a distinguishable fill."""
    frame = np.zeros((1920, 1080, 4), dtype=np.uint8)
    frame[:, :, 3] = 255
    frame[100:1100, 40:1040, :3] = 200
    return frame


def letterboxed(width=1180, height=820, bar=90, content=128):
    """A window with black bars above and below a 16:9 content area."""
    frame = np.zeros((height, width, 4), dtype=np.uint8)
    frame[:, :, 3] = 255
    frame[bar : bar + (height - 2 * bar), :, :3] = content
    return frame, bar


class TestContentRect:
    def test_rejects_empty_rect(self):
        with pytest.raises(GeometryError, match="尺寸无效"):
            ContentRect(0, 0, 0, 100)

    def test_rejects_negative_origin(self):
        with pytest.raises(GeometryError, match="起点为负"):
            ContentRect(-1, 0, 10, 10)

    def test_rect_outside_window_is_rejected(self):
        with pytest.raises(GeometryError, match="超出窗口"):
            ContentRect(0, 0, 500, 500).within(400, 400)

    def test_full_window_rect_is_the_whole_window(self):
        assert ContentRect.full(1180, 820) == ContentRect(0, 0, 1180, 820)


class TestStandardContentRect:
    def test_centers_a_sixteen_by_nine_band(self):
        rect = standard_content_rect(1180, 820)
        assert rect.aspect == pytest.approx(16 / 9, rel=1e-3)
        assert rect.x == 0
        assert rect.height <= 820

    def test_wide_window_keeps_full_height(self):
        rect = standard_content_rect(2000, 1000).within(2000, 1000)
        assert rect.height == 1000
        assert rect.width == pytest.approx(1778, abs=2)

    def test_narrow_window_drops_height(self):
        rect = standard_content_rect(1080, 1920).within(1080, 1920)
        assert rect.width == 1080
        assert rect.height == pytest.approx(608, abs=2)

    def test_zero_window_is_rejected(self):
        with pytest.raises(GeometryError, match="窗口尺寸无效"):
            standard_content_rect(0, 820)


class TestContentDetection:
    def test_finds_symmetric_letterbox_bars(self):
        frame, bar = letterboxed()
        rect = detect_content_rect(frame)
        assert rect.y == bar
        assert rect.height == frame.shape[0] - 2 * bar
        assert rect.width == frame.shape[1]

    def test_full_frame_without_bars_is_returned_whole(self):
        frame = np.random.default_rng(0).integers(0, 255, (120, 160, 4), dtype=np.uint8)
        assert detect_content_rect(frame) == ContentRect.full(160, 120)

    def test_uniform_frame_has_nothing_to_trim(self):
        frame = np.full((60, 80, 4), 30, dtype=np.uint8)
        assert detect_content_rect(frame) == ContentRect.full(80, 60)

    def test_flat_strip_inside_textured_content_survives(self):
        # A flat UI strip inside real content must survive: only rows that are
        # entirely the corner colour count as background.
        rng = np.random.default_rng(7)
        frame = np.zeros((400, 600, 4), dtype=np.uint8)
        frame[:, :, 3] = 255
        frame[:, :, :3] = rng.integers(40, 200, (400, 600, 3), dtype=np.uint8)
        frame[200:260, :, :3] = 240
        assert detect_content_rect(frame) == ContentRect.full(600, 400)

    def test_content_matching_the_corner_colour_cannot_be_separated(self):
        # Documented limitation: the corner colour is the only background
        # signal, so content painted in it reads as a bar.
        frame = np.zeros((400, 600, 4), dtype=np.uint8)
        frame[200:260, :, :3] = 240
        assert detect_content_rect(frame) != ContentRect.full(600, 400)

    def test_rejects_bad_dimensions(self):
        with pytest.raises(GeometryError, match="维度无效"):
            detect_content_rect(np.zeros((10, 10), dtype=np.uint8))


class TestCropAndResize:
    def test_output_satisfies_the_capture_contract(self, window_rgba):
        rect = ContentRect(40, 100, 1000, 1000)
        frame = crop_and_resize(window_rgba, rect)
        assert_standard_frame(frame)
        assert frame.dtype == np.uint8
        assert frame.ndim == 3 and frame.shape[2] == 3

    def test_alpha_channel_is_dropped(self, window_rgba):
        frame = crop_and_resize(window_rgba, ContentRect(40, 100, 1000, 1000))
        assert frame.shape[2] == 3

    def test_content_rect_outside_the_window_is_rejected(self, window_rgba):
        with pytest.raises(GeometryError, match="超出窗口"):
            crop_and_resize(window_rgba, ContentRect(500, 100, 1000, 1000))

    def test_already_sized_input_is_returned_contiguous(self):
        frame = np.zeros((STANDARD_FRAME_HEIGHT, STANDARD_FRAME_WIDTH, 3), np.uint8)
        out = crop_and_resize(frame, ContentRect.full(1920, 1080))
        assert out.flags["C_CONTIGUOUS"]
        assert_standard_frame(out)

    def test_assert_standard_frame_names_the_mismatch(self):
        with pytest.raises(GeometryError, match="标准帧要求"):
            assert_standard_frame(np.zeros((1080, 1920, 4), np.uint8))


class TestCoordinateMapping:
    def test_frame_origin_maps_to_rect_origin(self):
        rect = ContentRect(40, 100, 1000, 1000)
        assert frame_to_window((0, 0), rect) == (40, 100)

    def test_round_trip_within_one_pixel(self):
        rect = ContentRect(40, 100, 1000, 1000)
        for point in [(0, 0), (960, 540), (1919, 1079), (300, 800)]:
            window = frame_to_window(point, rect)
            assert window_to_frame(window, rect) == pytest.approx(point, abs=1)

    def test_mapping_stays_inside_the_content_rect(self):
        rect = ContentRect(40, 100, 1000, 1000)
        # Out-of-frame input is clamped to the content, never to the bars.
        assert frame_to_window((-50, -50), rect) == (40, 100)
        assert frame_to_window((5000, 5000), rect) == (40 + 999, 100 + 999)

    def test_identity_rect_keeps_frame_coordinates(self):
        rect = ContentRect(0, 0, STANDARD_FRAME_WIDTH, STANDARD_FRAME_HEIGHT)
        assert frame_to_window((640, 360), rect) == (640, 360)

    def test_window_to_frame_clamps_outside_points(self):
        rect = ContentRect(40, 100, 1000, 1000)
        assert window_to_frame((0, 0), rect) == (0, 0)


class TestGestureMapping:
    def test_gesture_maps_every_point(self):
        rect = ContentRect(40, 100, 1000, 1000)
        mapped = gesture_to_window([(0, 0), (960, 540)], rect)
        assert mapped == [(40, 100), (40 + 500, 100 + 500)]

    def test_consecutive_duplicates_collapse(self):
        rect = ContentRect(0, 0, 1920, 1080)
        assert gesture_to_window([(5, 5), (5, 5), (6, 6)], rect) == [(5, 5), (6, 6)]

    def test_empty_gesture_maps_to_nothing(self):
        assert gesture_to_window([], ContentRect.full(1920, 1080)) == []
