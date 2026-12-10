"""Verify a live PlayCover endpoint the way Mower actually uses it.

``calibrate`` answers "where is the game inside the window"; this answers "can
Mower drive it". It opens the device, captures frames, and runs the real
``Recognizer`` on them, so a green result means the capture and recognition
paths both work against the running game rather than against a fixture.

    python -m arknights_mower.utils.device.playcover.verify --address 127.0.0.1:1717

Pass ``--tap X,Y`` to also check that input reaches the game: the tool captures
before and after, reports how much the frame changed, and writes both frames to
``--out`` so the result can be checked by eye. Without ``--tap`` nothing is
injected, which is the safe default for a session someone is watching.
"""

import argparse
import time
from pathlib import Path

import numpy as np

from arknights_mower.utils.device.playcover.client import (
    PlayToolsError,
    PlayToolsTimeout,
)
from arknights_mower.utils.device.playcover.device import (
    DeviceUnavailable,
    PlayCoverDevice,
)
from arknights_mower.utils.device.playcover.geometry import (
    STANDARD_FRAME_HEIGHT,
    STANDARD_FRAME_WIDTH,
    GeometryError,
)

#: Fraction of pixels that must change for a tap to count as having reached
#: the game. A tap that lands nowhere visible changes almost nothing; a real
#: screen transition changes far more than this.
TAP_CHANGE_THRESHOLD = 0.005
#: Pause between connection attempts while the service is starting.
CONNECT_POLL_SECONDS = 1.0
#: What a handshake that succeeds but never yields a frame usually means.
CAPTURE_TIMEOUT_HINT = (
    "服务接受了连接但不返回画面：确认游戏窗口可见、屏幕未锁定、窗口未最小化"
)


def scene_label(value: int) -> str:
    """Name a ``Scene`` value, falling back to the number when unknown."""
    from arknights_mower.utils.scene import Scene

    for name, member in vars(Scene).items():
        # Class attributes such as ``__firstlineno__`` are ints too.
        if name.startswith("__") or not isinstance(member, int):
            continue
        if member == value:
            return name
    return str(value)


def verify_connection(device: PlayCoverDevice, *, wait: float = 0.0) -> dict:
    """Connect, optionally waiting for the service to start answering.

    Right after the game launches, PlayTools accepts the TCP connection but
    does not reply to commands until it is ready, so a single attempt reports a
    healthy endpoint as broken.
    """
    deadline = time.monotonic() + max(wait, 0.0)
    attempts = 0
    while True:
        attempts += 1
        try:
            device.connect()
            break
        except (DeviceUnavailable, PlayToolsError, OSError):
            if time.monotonic() >= deadline:
                raise
            device.close()
            time.sleep(CONNECT_POLL_SECONDS)
    width, height = device.window_size
    rect = device.content_rect
    return {
        "stage": "connection",
        "ok": True,
        "window": [width, height],
        "content_rect": [rect.x, rect.y, rect.width, rect.height],
        "aspect": round(rect.aspect, 4),
        "attempts": attempts,
    }


def verify_capture(device: PlayCoverDevice, *, frames: int = 3) -> dict:
    """Capture several frames and confirm shape, dtype and live updates."""
    timings: list[float] = []
    signatures: list[float] = []
    shape: tuple[int, ...] | None = None
    dtype = ""
    for _ in range(max(frames, 1)):
        started = time.monotonic()
        try:
            frame = device.capture_frame()
        except PlayToolsTimeout as exc:
            # The service answered the handshake but never returned a frame.
            # That is a distinct failure from an unreachable endpoint and has
            # its own usual cause, so say which one this is.
            return {
                "stage": "capture",
                "ok": False,
                "error": str(exc),
                "hint": CAPTURE_TIMEOUT_HINT,
            }
        timings.append((time.monotonic() - started) * 1000)
        shape = frame.shape
        dtype = str(frame.dtype)
        signatures.append(round(float(frame.mean()), 2))
    expected = (STANDARD_FRAME_HEIGHT, STANDARD_FRAME_WIDTH, 3)
    return {
        "stage": "capture",
        "ok": shape == expected and dtype == "uint8",
        "frame_shape": list(shape or ()),
        "expected_shape": list(expected),
        "dtype": dtype,
        "timing_ms": [round(value, 1) for value in timings],
        "mean": signatures,
        "frames_differ": len(set(signatures)) > 1,
    }


def verify_recognition(device: PlayCoverDevice) -> dict:
    """Run the real recognizer and report the scene it settles on."""
    from arknights_mower.utils.recognize import Recognizer

    recognizer = Recognizer(device)
    frame = recognizer.img
    black = recognizer.is_black()
    index_like = recognizer.detect_index_scene()
    scene = recognizer.get_scene()
    # The recognizer answers in numpy scalars; the report is plain Python so it
    # can be serialised and compared without surprises.
    black = bool(black)
    return {
        "stage": "recognition",
        "ok": frame.shape == (STANDARD_FRAME_HEIGHT, STANDARD_FRAME_WIDTH, 3),
        "frame_shape": list(frame.shape),
        "black": black,
        "index_scene": bool(index_like),
        "scene": int(scene),
        "scene_name": scene_label(scene),
        # A black frame is captured successfully but proves nothing about the
        # game being on a screen Mower can act on.
        "usable": not black,
    }


def verify_input(
    device: PlayCoverDevice, point: tuple[int, int], *, out_dir: Path | None = None
) -> dict:
    """Tap once and measure whether the frame moved.

    Saves ``before.png`` and ``after.png`` so the change can be inspected by a
    human; the pixel fraction alone cannot tell a correct tap from a wrong one.
    """
    before = device.capture_frame()
    device.tap(point)
    time.sleep(0.6)
    after = device.capture_frame()
    changed = float(np.mean(np.any(before != after, axis=2)))
    paths: dict[str, str] = {}
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        paths = _save_pair(before, after, out_dir)
    return {
        "stage": "input",
        "ok": changed >= TAP_CHANGE_THRESHOLD,
        "point": list(point),
        "changed_fraction": round(changed, 4),
        "threshold": TAP_CHANGE_THRESHOLD,
        "images": paths,
    }


def _save_pair(before: np.ndarray, after: np.ndarray, out_dir: Path) -> dict[str, str]:
    import cv2

    saved = {}
    for name, frame in (("before", before), ("after", after)):
        path = out_dir / f"{name}.png"
        cv2.imwrite(str(path), cv2.cvtColor(frame, cv2.COLOR_RGB2BGR))
        saved[name] = str(path)
    return saved


def verify(
    address: str,
    *,
    content_rect: list[int] | None = None,
    tap: tuple[int, int] | None = None,
    frames: int = 3,
    out_dir: Path | None = None,
    wait: float = 0.0,
) -> dict:
    """Run every stage and return the collected report."""
    device = PlayCoverDevice(address, content_rect=content_rect or None)
    report: dict = {"address": address, "stages": [], "ok": True}
    try:
        stage = verify_connection(device, wait=wait)
        report["stages"].append(stage)
        report["ok"] = report["ok"] and stage["ok"]
        # Appended one at a time so an earlier pass stays visible in the report
        # when a later stage fails.
        stage = verify_capture(device, frames=frames)
        report["stages"].append(stage)
        report["ok"] = report["ok"] and stage["ok"]
        recognition = verify_recognition(device)
        report["stages"].append(recognition)
        # Recognition only gates the run when the game actually rendered; a
        # black frame means the window is up but the game is not, which the
        # caller needs told rather than scored as a backend failure.
        report["ok"] = report["ok"] and recognition["usable"]
        if tap is not None:
            stage = verify_input(device, tap, out_dir=out_dir)
            report["stages"].append(stage)
            report["ok"] = report["ok"] and stage["ok"]
    except (DeviceUnavailable, PlayToolsError, GeometryError) as exc:
        report["ok"] = False
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        device.close()
    return report


def format_report(report: dict) -> str:
    """Render a report as readable lines."""
    lines = [f"地址 {report['address']}"]
    for stage in report["stages"]:
        mark = "通过" if stage["ok"] else "失败"
        name = stage["stage"]
        if name == "connection":
            lines.append(
                f"[{mark}] 连接  窗口 {stage['window']}  内容矩形 {stage['content_rect']}"
                f"  宽高比 {stage['aspect']}"
            )
        elif name == "capture" and "error" in stage:
            lines.append(f"[{mark}] 截图  {stage['error']}")
            lines.append(f"         {stage['hint']}")
        elif name == "capture":
            lines.append(
                f"[{mark}] 截图  {stage['frame_shape']} {stage['dtype']}"
                f"  耗时 {stage['timing_ms']} ms  亮度 {stage['mean']}"
            )
        elif name == "recognition":
            usable = "" if stage["usable"] else "（黑屏，无法判定画面）"
            lines.append(
                f"[{mark}] 识别  场景 {stage['scene']} {stage['scene_name']}{usable}"
                f"  首页判定 {stage['index_scene']}"
            )
        elif name == "input":
            lines.append(
                f"[{mark}] 输入  点击 {stage['point']}  画面变化 {stage['changed_fraction']}"
                f"（阈值 {stage['threshold']}）"
            )
            for key, path in stage["images"].items():
                lines.append(f"         {key}: {path}")
    if "error" in report:
        lines.append(f"[失败] {report['error']}")
    lines.append("结论：" + ("可用" if report["ok"] else "未通过"))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="验证 PlayCover 后端能否驱动游戏")
    parser.add_argument(
        "--address", required=True, help="MaaTools 地址，如 127.0.0.1:1717"
    )
    parser.add_argument(
        "--rect",
        help="游戏画面在窗口中的位置 x,y,w,h；省略则按窗口尺寸推算",
    )
    parser.add_argument("--tap", help="额外验证输入：在标准帧坐标点击一次，如 960,540")
    parser.add_argument("--frames", type=int, default=3, help="截图次数，默认 3")
    parser.add_argument(
        "--wait",
        type=float,
        default=0.0,
        help="等待服务可响应连接的最长秒数；游戏刚启动时用得到",
    )
    parser.add_argument("--out", default="", help="保存点击前后画面的目录")
    args = parser.parse_args(argv)

    from arknights_mower.utils.config import load_conf

    load_conf()
    rect = None
    if args.rect:
        values = [int(part) for part in args.rect.split(",")]
        if len(values) != 4:
            parser.error("--rect 需要 4 个整数：x,y,w,h")
        rect = values
    tap = None
    if args.tap:
        values = [int(part) for part in args.tap.split(",")]
        if len(values) != 2:
            parser.error("--tap 需要 2 个整数：x,y")
        tap = (values[0], values[1])

    report = verify(
        args.address,
        content_rect=rect,
        tap=tap,
        frames=args.frames,
        out_dir=Path(args.out) if args.out else None,
        wait=args.wait,
    )
    print(format_report(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
