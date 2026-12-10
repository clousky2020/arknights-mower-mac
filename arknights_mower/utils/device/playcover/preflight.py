"""Verify a PlayTools endpoint without touching adb.

PlayCover reaches the game over a TCP socket served by the MaaTools runtime
injected into the app, so there is no adb device, package or boot state to
inspect. The connection itself is the whole verification.
"""

import platform

from arknights_mower.utils.device.preflight import PreflightError, PreflightResult

from .client import PlayToolsError, PlayToolsTimeout
from .device import GAME_BUNDLE_ID, DeviceUnavailable, PlayCoverDevice

WINDOW_HINT = "确认游戏已启动、窗口可见，且屏幕未锁定（锁屏时截图会得到全黑画面）"


def _host_platform() -> str:
    return platform.system().lower()


class PlayCoverPreflight:
    """Check that the configured address answers with a real game frame."""

    def host_platform(self) -> str:
        return _host_platform()

    def check(
        self,
        profile,
        *,
        confirmed_package: str | None = None,
        **_unused,
    ) -> PreflightResult:
        host = _host_platform()
        address = (profile.last_serial or "").strip()
        if not address:
            return PreflightResult(
                False,
                host,
                "absent",
                "",
                error=PreflightError(
                    "playcover_address_missing",
                    "请填写 PlayTools 连接地址，例如 127.0.0.1:1717。",
                    "retry",
                    ["last_serial"],
                ),
            )

        device = PlayCoverDevice(
            address, content_rect=profile.playcover_content_rect or None
        )
        try:
            device.connect()
            frame = device.capture_frame()
        except (DeviceUnavailable, PlayToolsError, PlayToolsTimeout, OSError) as exc:
            return PreflightResult(
                False,
                host,
                "absent",
                address,
                error=PreflightError(
                    "playcover_unreachable",
                    f"{exc}。{WINDOW_HINT}。",
                    "retry",
                    ["last_serial"],
                ),
            )
        finally:
            device.close()

        height, width = frame.shape[0], frame.shape[1]
        return PreflightResult(
            True,
            host,
            "connected",
            address,
            # The UI stores the verified package as the confirmed choice, so the
            # result must carry one: an empty value fails DeviceProfile's literal.
            game_package=GAME_BUNDLE_ID,
            packages=[GAME_BUNDLE_ID],
            observations={"frame": [width, height]},
        )
