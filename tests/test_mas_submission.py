"""A withdrawn version is reused; one still with Apple is never touched."""

import importlib.util
from pathlib import Path

import pytest
import requests

pytest.importorskip("cryptography")

_PATH = Path(__file__).resolve().parents[1] / "packaging" / "mas" / "submit_for_review.py"
_spec = importlib.util.spec_from_file_location("mas_submit_for_review", _PATH)
mas = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mas)


class FakeClient:
    def __init__(self, state):
        self.version = {"id": "v1", "attributes": {
            "versionString": "1.8.0", "platform": "MAC_OS", "appStoreState": state}}
        self.patched = []

    def get(self, path, **params):
        return {"data": []}

    def get_all(self, path, **params):
        return [self.version]

    def post(self, path, body):
        response = requests.Response()
        response.status_code = 409
        response._content = b"{}"
        raise requests.exceptions.HTTPError(response=response)

    def patch(self, path, body):
        self.patched.append((path, body["data"]["attributes"]["versionString"]))
        return {"data": {"id": "v1"}}


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch):
    monkeypatch.setattr(mas.time, "sleep", lambda s: None)


@pytest.mark.parametrize("state", mas.REUSABLE_STATES)
def test_a_version_out_of_review_is_renamed(state):
    client = FakeClient(state)
    assert mas.find_or_create_version(client, "app", "1.8.1") == "v1"
    assert client.patched == [("/appStoreVersions/v1", "1.8.1")]


@pytest.mark.parametrize("state", mas.BLOCKING_STATES)
def test_a_version_still_with_apple_stops_the_submission(state):
    client = FakeClient(state)
    with pytest.raises(RuntimeError, match="1.8.0 is " + state):
        mas.find_or_create_version(client, "app", "1.8.1")
    assert client.patched == []
