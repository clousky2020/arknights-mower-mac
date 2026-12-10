"""Geometry for presenting a PlayCover window as Mower's capture frame.

PlayTools returns the whole application window, which carries letterbox bars
and, on an iPad-sized window, an aspect ratio that is not 16:9. The device
layer above this one requires exactly ``(1080, 1920, 3)`` (see
``screenshot_backend.validate_frame``), so the backend owns two conversions:

* a capture from the service is cropped to the game content rectangle and
  resampled onto the fixed frame;
* a tap or gesture expressed in the fixed frame is mapped back onto service
  coordinates.

Both directions derive from one ``ContentRect`` so a change of window size
cannot leave capture and input disagreeing about where a button sits.
"""

from dataclasses import dataclass

import cv2
import numpy as np

#: The frame every capture backend in this project must return.
STANDARD_FRAME_WIDTH = 1920
STANDARD_FRAME_HEIGHT = 1080


class GeometryError(Exception):
    """The window cannot be presented as the standard frame."""


@dataclass(frozen=True)
class ContentRect:
    """The game content inside the window, in window pixels.

    ``x`` and ``y`` are offsets from the window origin; ``width`` and ``height``
    are the size of the content itself, excluding letterbox bars.
    """

    x: int
    y: int
    width: int
    height: int

    def __post_init__(self):
        if self.width <= 0 or self.height <= 0:
            raise GeometryError(
                f"游戏内容矩形尺寸无效：{self.width}×{self.height}，需要正数"
            )
        if self.x < 0 or self.y < 0:
            raise GeometryError(f"游戏内容矩形起点为负：({self.x}, {self.y})")

    @classmethod
    def full(cls, width: int, height: int) -> "ContentRect":
        """Treat the entire window as game content."""
        return cls(0, 0, width, height)

    def within(self, window_width: int, window_height: int) -> "ContentRect":
        """Reject a rectangle that runs outside the announced window."""
        if self.x + self.width > window_width or self.y + self.height > window_height:
            raise GeometryError(
                f"游戏内容矩形 ({self.x}, {self.y}, {self.width}×{self.height}) "
                f"超出窗口 {window_width}×{window_height}"
            )
        return self

    @property
    def aspect(self) -> float:
        return self.width / self.height

    def describe(self) -> str:
        return f"{self.width}×{self.height}@({self.x},{self.y})"


def standard_content_rect(window_width: int, window_height: int) -> ContentRect:
    """Pick the largest 16:9 rectangle centered in the window.

    This covers the common case where the window is the game in its native
    aspect and the bars are the only thing to remove. A window whose bars are
    not symmetric, or whose content is not 16:9, needs an explicit rectangle.
    """
    if window_width <= 0 or window_height <= 0:
        raise GeometryError(f"窗口尺寸无效：{window_width}×{window_height}")
    target = STANDARD_FRAME_WIDTH / STANDARD_FRAME_HEIGHT
    width = window_width
    height = int(round(width / target))
    if height > window_height:
        height = window_height
        width = int(round(height * target))
    if width <= 0 or height <= 0:
        raise GeometryError(f"窗口 {window_width}×{window_height} 无法容纳 16:9 内容")
    return ContentRect(
        x=(window_width - width) // 2,
        y=(window_height - height) // 2,
        width=width,
        height=height,
    )


def detect_content_rect(frame: np.ndarray) -> ContentRect:
    """Find the content area by trimming bars that match the window corner.

    A letterbox bar is the window's background showing through, so its colour
    equals the pixel at the window corner. Trimming rows and columns that hold
    only that colour removes the bars while leaving content untouched — unlike
    a "uniform row" test, which would also eat a flat-coloured strip of UI.

    This is a starting point for calibration, not a substitute for it: content
    drawn in exactly the corner colour has no detectable boundary, and the
    result for such a frame is the full window.

    Returns the full frame when no bar is found.
    """
    if frame.ndim != 3 or frame.shape[2] < 3:
        raise GeometryError(f"截图维度无效：{frame.shape}")
    height, width = frame.shape[:2]
    if height <= 0 or width <= 0:
        raise GeometryError(f"截图尺寸无效：{width}×{height}")

    rgb = frame[:, :, :3].astype(np.int16)
    corner = np.median(
        np.stack([rgb[0, 0], rgb[0, -1], rgb[-1, 0], rgb[-1, -1]]), axis=0
    )
    background = np.all(np.abs(rgb - corner) <= _BAR_TOLERANCE, axis=2)
    row_is_bar = background.all(axis=1)
    column_is_bar = background.all(axis=0)

    top, bottom = _leading_and_trailing_runs(row_is_bar)
    left, right = _leading_and_trailing_runs(column_is_bar)

    remaining_height = height - top - bottom
    remaining_width = width - left - right
    if remaining_height <= 0 or remaining_width <= 0:
        return ContentRect.full(width, height)
    return ContentRect(x=left, y=top, width=remaining_width, height=remaining_height)


#: A pixel counts as background when every channel is within this distance of
#: the corner colour. PlayCover composites bars exactly, so the tolerance only
#: absorbs capture-side rounding.
_BAR_TOLERANCE = 2


def _leading_and_trailing_runs(flags: np.ndarray) -> tuple[int, int]:
    """Count the leading and trailing runs of True in ``flags``.

    An all-True input reports no run, because a frame that is entirely
    background has no content to keep.
    """
    total = len(flags)
    leading = 0
    while leading < total and flags[leading]:
        leading += 1
    if leading == total:
        return 0, 0
    trailing = 0
    while trailing < total - leading and flags[total - 1 - trailing]:
        trailing += 1
    return leading, trailing


def crop_and_resize(
    frame: np.ndarray,
    rect: ContentRect,
    width: int = STANDARD_FRAME_WIDTH,
    height: int = STANDARD_FRAME_HEIGHT,
) -> np.ndarray:
    """Cut ``rect`` out of ``frame`` and resample it to the standard frame.

    The frame is expected to carry four channels (RGBA from the service); the
    alpha channel is dropped, because the frame contract is three-channel.
    """
    window_height, window_width = frame.shape[:2]
    rect.within(window_width, window_height)
    cropped = frame[rect.y : rect.y + rect.height, rect.x : rect.x + rect.width]
    if cropped.ndim == 3 and cropped.shape[2] == 4:
        cropped = cropped[:, :, :3]
    elif cropped.ndim != 3 or cropped.shape[2] != 3:
        raise GeometryError(f"裁剪结果是 {cropped.shape}，需要三或四通道图像")
    if (cropped.shape[1], cropped.shape[0]) == (width, height):
        return np.ascontiguousarray(cropped)
    interpolation = (
        cv2.INTER_AREA
        if cropped.shape[1] > width or cropped.shape[0] > height
        else cv2.INTER_LINEAR
    )
    return cv2.resize(cropped, (width, height), interpolation=interpolation)


def frame_to_window(point: tuple[int, int], rect: ContentRect) -> tuple[int, int]:
    """Map a standard-frame point onto window pixels."""
    x, y = point
    scale_x = rect.width / STANDARD_FRAME_WIDTH
    scale_y = rect.height / STANDARD_FRAME_HEIGHT
    window_x = rect.x + int(round(x * scale_x))
    window_y = rect.y + int(round(y * scale_y))
    window_x = min(max(window_x, rect.x), rect.x + rect.width - 1)
    window_y = min(max(window_y, rect.y), rect.y + rect.height - 1)
    return window_x, window_y


def window_to_frame(point: tuple[int, int], rect: ContentRect) -> tuple[int, int]:
    """Map window pixels onto the standard frame."""
    x, y = point
    scale_x = STANDARD_FRAME_WIDTH / rect.width
    scale_y = STANDARD_FRAME_HEIGHT / rect.height
    frame_x = int(round((x - rect.x) * scale_x))
    frame_y = int(round((y - rect.y) * scale_y))
    frame_x = min(max(frame_x, 0), STANDARD_FRAME_WIDTH - 1)
    frame_y = min(max(frame_y, 0), STANDARD_FRAME_HEIGHT - 1)
    return frame_x, frame_y


def gesture_to_window(
    points: list[tuple[int, int]], rect: ContentRect
) -> list[tuple[int, int]]:
    """Map a whole gesture, dropping consecutive duplicates.

    Repeated identical points would send redundant move events and change the
    gesture timing without changing its path.
    """
    mapped: list[tuple[int, int]] = []
    for point in points:
        window_point = frame_to_window(point, rect)
        if not mapped or mapped[-1] != window_point:
            mapped.append(window_point)
    return mapped


def assert_standard_frame(frame: np.ndarray) -> None:
    """Raise unless ``frame`` already satisfies the capture contract."""
    expected = (STANDARD_FRAME_HEIGHT, STANDARD_FRAME_WIDTH, 3)
    if frame.shape != expected:
        raise GeometryError(f"帧形状为 {frame.shape}，标准帧要求 {expected}")
