"""Calibrate a PlayCover window against Mower's fixed capture frame.

Run against a live MaaTools endpoint while the game is on the screen you
intend to drive. The tool prints the window size, the content rectangle it
detected, and where three reference points land in both coordinate systems.
It can also save the raw frame so the rectangle can be checked by eye.

    python -m arknights_mower.utils.device.playcover.calibrate --address 127.0.0.1:1717
    python -m arknights_mower.utils.device.playcover.calibrate --address ... --save shot.npy

Nothing here writes configuration. The values are reported for a human to
copy into the device profile after confirming them.
"""

import argparse
import sys
from pathlib import Path

import numpy as np

from arknights_mower.utils.device.playcover.client import (
    PlayToolsConnection,
    PlayToolsError,
)
from arknights_mower.utils.device.playcover.geometry import (
    STANDARD_FRAME_HEIGHT,
    STANDARD_FRAME_WIDTH,
    ContentRect,
    GeometryError,
    crop_and_resize,
    detect_content_rect,
    frame_to_window,
    standard_content_rect,
)

#: Points whose frame position is easy to recognise on screen, used to confirm
#: the mapping by eye: top-left, centre, bottom-right of the standard frame.
PROBE_POINTS = [
    (0, 0),
    (STANDARD_FRAME_WIDTH // 2, STANDARD_FRAME_HEIGHT // 2),
    (STANDARD_FRAME_WIDTH - 1, STANDARD_FRAME_HEIGHT - 1),
]


def describe_frame(frame: np.ndarray) -> dict:
    """Summarise a raw capture for calibration output."""
    height, width = frame.shape[:2]
    rgb = frame[:, :, :3]
    return {
        "size": (width, height),
        "channels": frame.shape[2] if frame.ndim == 3 else 0,
        "dtype": str(frame.dtype),
        "corner": rgb[0, 0].tolist(),
        "mean": [round(float(value), 1) for value in rgb.reshape(-1, 3).mean(axis=0)],
    }


def calibration_report(frame: np.ndarray, rect: ContentRect | None = None) -> dict:
    """Build the report without printing it, so it can be asserted in tests."""
    summary = describe_frame(frame)
    width, height = summary["size"]
    if rect is None:
        detected = detect_content_rect(frame)
        centered = standard_content_rect(width, height)
        rect = detected
        note = (
            "检测到的矩形与居中的 16:9 矩形一致"
            if detected == centered
            else "检测到的矩形与居中的 16:9 矩形不同，请核对截图"
        )
    else:
        rect = rect.within(width, height)
        note = "使用命令行指定的矩形"
    scaled = crop_and_resize(frame, rect)
    return {
        "window": summary,
        "rect": {
            "x": rect.x,
            "y": rect.y,
            "width": rect.width,
            "height": rect.height,
            "aspect": round(rect.aspect, 4),
            "describe": rect.describe(),
        },
        "standard_frame": list(scaled.shape),
        "note": note,
        "probes": [
            {"frame": point, "window": frame_to_window(point, rect)}
            for point in PROBE_POINTS
        ],
    }


def format_report(report: dict) -> str:
    window = report["window"]
    rect = report["rect"]
    lines = [
        f"窗口：      {window['size'][0]}×{window['size'][1]}  {window['channels']} 通道",
        f"角落颜色：  {window['corner']}",
        f"内容矩形：  {rect['describe']}  宽高比 {rect['aspect']}",
        f"标准帧：    {report['standard_frame'][1]}×{report['standard_frame'][0]}",
        f"说明：      {report['note']}",
        "",
        "基准点对照（标准帧 → 窗口像素）：",
    ]
    for probe in report["probes"]:
        frame_point = probe["frame"]
        window_point = probe["window"]
        lines.append(
            f"  ({frame_point[0]:>4}, {frame_point[1]:>4}) → "
            f"({window_point[0]:>5}, {window_point[1]:>5})"
        )
    lines.extend(
        [
            "",
            "把这一行写进设备配置：",
            f"  content_rect: [{rect['x']}, {rect['y']}, {rect['width']}, {rect['height']}]",
        ]
    )
    return "\n".join(lines)


def _parse_rect(text: str | None) -> ContentRect | None:
    if not text:
        return None
    parts = [part.strip() for part in text.replace("，", ",").split(",")]
    if len(parts) != 4:
        raise SystemExit("--rect 需要四个整数：x,y,width,height")
    try:
        x, y, width, height = (int(part) for part in parts)
    except ValueError as exc:
        raise SystemExit(f"--rect 含非整数：{text}") from exc
    return ContentRect(x, y, width, height)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PlayCover 窗口标定")
    parser.add_argument("--address", required=True, help="MaaTools 地址 host:port")
    parser.add_argument(
        "--rect",
        default=None,
        help="直接指定内容矩形 x,y,width,height；省略则自动检测",
    )
    parser.add_argument("--save", default=None, help="把原始帧另存为 .npy 以便核对")
    parser.add_argument(
        "--timeout", type=float, default=5.0, help="连接与截图超时（秒）"
    )
    arguments = parser.parse_args(argv)
    # Validate the rectangle before dialling out: a typo in the arguments
    # should be reported as such even when no service is listening.
    rect = _parse_rect(arguments.rect)

    connection = PlayToolsConnection(
        arguments.address,
        handshake_timeout=arguments.timeout,
        io_timeout=arguments.timeout,
    )
    try:
        connection.connect()
        print(f"已连接 {arguments.address}，协议版本 {connection.version}")
        frame = connection.screencap()
    except PlayToolsError as exc:
        print(f"连接或截图失败：{exc}", file=sys.stderr)
        return 2
    finally:
        connection.close()

    if arguments.save:
        destination = Path(arguments.save).expanduser()
        np.save(destination, frame)
        print(f"原始帧已保存到 {destination}")

    try:
        report = calibration_report(frame, rect)
    except GeometryError as exc:
        print(f"无法标定：{exc}", file=sys.stderr)
        return 1
    print()
    print(format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
