"""PlayCover preflight: the socket connection is the whole verification."""

import numpy as np
import pytest

from arknights_mower.utils.config.device_profile import DeviceProfile
from arknights_mower.utils.device.playcover import preflight as module
from arknights_mower.utils.device.playcover.client import PlayToolsTimeout
from arknights_mower.utils.device.playcover.preflight import PlayCoverPreflight


class FakePlayCoverDevice:
    def __init__(self, address, content_rect=None):
        self.address = address
        self.content_rect = content_rect
        self.connected = False
        self.closed = False
        self.failure = None

    def connect(self):
        if self.failure:
            raise self.failure
        self.connected = True

    def capture_frame(self):
        if self.failure:
            raise self.failure
        return np.zeros((1080, 1920, 3), dtype=np.uint8)

    def close(self):
        self.closed = True


@pytest.fixture
def device(monkeypatch):
    created = []

    def build(address, content_rect=None):
        instance = FakePlayCoverDevice(address, content_rect)
        created.append(instance)
        return instance

    monkeypatch.setattr(module, "PlayCoverDevice", build)
    return created


def test_missing_address_is_reported_without_connecting(device):
    result = PlayCoverPreflight().check(DeviceProfile(preset_id="macos.playcover"))
    assert not result.ok
    assert result.error.code == "playcover_address_missing"
    assert result.error.fields == ["last_serial"]
    assert device == []


def test_connected_endpoint_reports_the_captured_frame(device):
    result = PlayCoverPreflight().check(
        DeviceProfile(preset_id="macos.playcover", last_serial="127.0.0.1:1717")
    )
    assert result.ok
    assert result.status == "connected"
    assert result.serial == "127.0.0.1:1717"
    assert result.observations == {"frame": [1920, 1080]}
    assert device[0].closed


def test_connected_endpoint_reports_the_package_it_verified(device):
    """The UI persists ``result.game_package`` as the confirmed choice."""
    result = PlayCoverPreflight().check(
        DeviceProfile(preset_id="macos.playcover", last_serial="127.0.0.1:1717")
    )
    assert result.game_package == "com.hypergryph.arknights"
    assert result.packages == ["com.hypergryph.arknights"]
    # An empty value would be rejected by DeviceProfile's literal on save.
    DeviceProfile(preset_id="macos.playcover", game_package=result.game_package)


def test_unreachable_endpoint_explains_the_window_requirement(device):
    device_instance = FakePlayCoverDevice("127.0.0.1:1")
    device_instance.failure = PlayToolsTimeout("读取 4 字节超时，已收到 0 字节")
    module.PlayCoverDevice = lambda address, content_rect=None: device_instance

    result = PlayCoverPreflight().check(
        DeviceProfile(preset_id="macos.playcover", last_serial="127.0.0.1:1")
    )
    assert not result.ok
    assert result.error.code == "playcover_unreachable"
    assert "屏幕未锁定" in result.error.message
    assert device_instance.closed


def test_content_rect_is_forwarded_to_the_device(device):
    PlayCoverPreflight().check(
        DeviceProfile(
            preset_id="macos.playcover",
            last_serial="127.0.0.1:1717",
            playcover_content_rect=[0, 0, 2560, 1440],
        )
    )
    assert device[0].content_rect == [0, 0, 2560, 1440]
