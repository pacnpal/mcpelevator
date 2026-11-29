"""Recovery keeps configured destinations offline until a normal boot."""

from queue import Empty

import pytest
from app.config import get_settings
from conftest import LOOPBACK
from fastapi.testclient import TestClient
from test_lifecycle_subscriber import (
    SUBSCRIBER,
    _fail_activation,
    lifecycle_env,
    receiver,
    subscriber_app,
)

__all__ = ["lifecycle_env", "receiver", "subscriber_app"]


def test_recovery_holds_lifecycle_delivery_for_normal_boot(
    subscriber_app, receiver, monkeypatch
):
    queue, _ = receiver
    monkeypatch.setattr(get_settings(), "plugin_recovery", True)
    with TestClient(subscriber_app, headers=LOOPBACK) as client:
        _fail_activation(client)
        assert client.get(SUBSCRIBER).json()["pending"] == 1
        with pytest.raises(Empty):
            queue.get(timeout=1)
    monkeypatch.setattr(get_settings(), "plugin_recovery", False)
    with TestClient(subscriber_app, headers=LOOPBACK):
        assert queue.get(timeout=5)["state"] == "failed"
