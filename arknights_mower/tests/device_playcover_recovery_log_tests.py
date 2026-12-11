"""Tests for the PlayCover service recovery log.

The recovery path used to fail silently for its whole budget, which left a
restarted game with no record of why the service stayed unreachable.
"""

import logging
from types import SimpleNamespace

import pytest

from arknights_mower.utils.device.playcover import device as playcover_device
from arknights_mower.utils.device.playcover.client import PlayToolsError
from arknights_mower.utils.device.playcover.device import (
    DeviceUnavailable,
    PlayCoverDevice,
)


class Unreachable:
    """A service that rejects every connection with a chosen reason."""

    def __init__(self, *messages):
        self.messages = list(messages)
        self.connected = False
        self.connects = 0

    def connect(self):
        self.connects += 1
        index = min(self.connects, len(self.messages)) - 1
        raise PlayToolsError(self.messages[index])

    def close(self):
        self.connected = False


class Clock:
    """Advance time only through the poll interval the loop asks for."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def build(messages):
    device = PlayCoverDevice("127.0.0.1:1717")
    client = Unreachable(*messages)
    device._client = client
    return device, client


def lines(caplog, level):
    return [record.getMessage() for record in caplog.records if record.levelno == level]


@pytest.fixture(autouse=True)
def fake_time(monkeypatch):
    """Keep the polling loops from sleeping out their real budget."""
    clock = Clock()
    monkeypatch.setattr(playcover_device.time, "sleep", clock.sleep)
    monkeypatch.setattr(playcover_device.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(playcover_device, "_game_running", lambda: False)


def test_repeated_failures_are_reported_once_until_the_reason_changes(caplog):
    caplog.set_level(logging.DEBUG, logger=playcover_device.logger.name)
    device, client = build(["拒绝连接", "拒绝连接", "读取失败"])
    assert device._connect_within(3) is False
    failures = [line for line in lines(caplog, logging.DEBUG) if "未成功" in line]
    assert client.connects == 4
    assert len(failures) == 2
    assert "第 1 次" in failures[0] and "拒绝连接" in failures[0]
    assert "第 3 次" in failures[1] and "读取失败" in failures[1]


def test_a_service_that_never_answers_reports_the_last_error(caplog):
    caplog.set_level(logging.DEBUG, logger=playcover_device.logger.name)
    device, client = build(["拒绝连接"])
    assert device._connect_within(2) is False
    warnings = lines(caplog, logging.WARNING)
    assert len(warnings) == 1
    assert "始终未应答" in warnings[0]
    assert f"共尝试 {client.connects} 次" in warnings[0]
    assert "拒绝连接" in warnings[0]


def test_recovery_that_fails_is_reported_to_the_caller(caplog, monkeypatch):
    caplog.set_level(logging.DEBUG, logger=playcover_device.logger.name)
    device, _ = build(["拒绝连接"])
    monkeypatch.setattr(
        device,
        "launch",
        lambda: (_ for _ in ()).throw(DeviceUnavailable("启动后 0s 内未能连接")),
    )
    assert device.check_current_focus() is False
    warnings = lines(caplog, logging.WARNING)
    assert any("恢复服务失败" in line for line in warnings)


def test_a_game_that_will_not_open_reports_why(caplog, monkeypatch):
    caplog.set_level(logging.DEBUG, logger=playcover_device.logger.name)
    monkeypatch.setattr(
        playcover_device.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=1, stdout="", stderr="Unable to find application\n"
        ),
    )
    playcover_device._open_game()
    warnings = lines(caplog, logging.WARNING)
    assert len(warnings) == 1
    assert "启动游戏失败" in warnings[0]
    assert "Unable to find application" in warnings[0]
