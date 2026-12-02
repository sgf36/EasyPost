"""Manifest helpers: filter_manifestable and save_scan_form_locally."""

from types import SimpleNamespace

import pytest

from app.core.db import db_cursor, init_db
import app.services.manifests as manifests
from app.services.manifests import filter_manifestable, save_scan_form_locally


@pytest.fixture(autouse=True)
def _clean_db():
    init_db()
    with db_cursor() as cur:
        for table in ("shipments", "scan_forms"):
            cur.execute(f"DELETE FROM {table}")
    yield


def _insert_shipment(sid, tracking_code="TRK123", refund_status=None, mode="test"):
    with db_cursor() as cur:
        cur.execute(
            "INSERT INTO shipments (id, mode, tracking_code, refund_status) VALUES (?, ?, ?, ?)",
            (sid, mode, tracking_code, refund_status),
        )


def _insert_scan_form(sf_id, tracking_codes, mode="test"):
    with db_cursor() as cur:
        cur.execute(
            "INSERT INTO scan_forms (id, mode, tracking_codes) VALUES (?, ?, ?)",
            (sf_id, mode, ",".join(tracking_codes)),
        )


def test_all_manifestable_when_no_scan_forms():
    _insert_shipment("shp_1", "TRK_1")
    _insert_shipment("shp_2", "TRK_2")
    result = filter_manifestable(["shp_1", "shp_2"])
    assert set(result) == {"shp_1", "shp_2"}


def test_excludes_already_manifested():
    _insert_shipment("shp_1", "TRK_1")
    _insert_shipment("shp_2", "TRK_2")
    _insert_scan_form("sf_1", ["TRK_1"])
    result = filter_manifestable(["shp_1", "shp_2"])
    assert result == ["shp_2"]


def test_excludes_voided_shipments():
    _insert_shipment("shp_1", "TRK_1", refund_status="submitted")
    _insert_shipment("shp_2", "TRK_2")
    result = filter_manifestable(["shp_1", "shp_2"])
    assert result == ["shp_2"]


def test_returns_empty_when_all_manifested():
    _insert_shipment("shp_1", "TRK_1")
    _insert_shipment("shp_2", "TRK_2")
    _insert_scan_form("sf_1", ["TRK_1", "TRK_2"])
    result = filter_manifestable(["shp_1", "shp_2"])
    assert result == []


def test_empty_input_returns_empty():
    assert filter_manifestable([]) == []


def test_unrecorded_shipments_are_kept():
    """No local record is not evidence that a shipment was manifested."""
    _insert_shipment("shp_1", "TRK_1")
    assert filter_manifestable(["shp_unknown", "shp_1"]) == ["shp_unknown", "shp_1"]


def test_save_scan_form_sets_scan_form_id_on_shipments():
    """save_scan_form_locally must write scan_form_id back to the shipments table."""
    _insert_shipment("shp_1", "TRK_A")
    _insert_shipment("shp_2", "TRK_B")
    _insert_shipment("shp_3", "TRK_C")

    sf = SimpleNamespace(
        id="sf_42",
        status="created",
        message=None,
        address=None,
        tracking_codes=["TRK_A", "TRK_B"],
        form_url="https://example.com/sf.pdf",
        batch_id=None,
        created_at="2026-01-01T00:00:00Z",
    )
    save_scan_form_locally(sf)

    with db_cursor() as cur:
        cur.execute("SELECT id, scan_form_id FROM shipments ORDER BY id")
        rows = {r["id"]: r["scan_form_id"] for r in cur.fetchall()}
    assert rows["shp_1"] == "sf_42"
    assert rows["shp_2"] == "sf_42"
    assert rows["shp_3"] is None


def test_save_scan_form_then_filter_excludes_manifested():
    """End-to-end: after saving a scan form, filter_manifestable skips those shipments."""
    _insert_shipment("shp_1", "TRK_X")
    _insert_shipment("shp_2", "TRK_Y")

    sf = SimpleNamespace(
        id="sf_99", status="created", message=None, address=None,
        tracking_codes=["TRK_X"], form_url=None, batch_id=None,
        created_at="2026-01-01T00:00:00Z",
    )
    save_scan_form_locally(sf)

    result = filter_manifestable(["shp_1", "shp_2"])
    assert result == ["shp_2"]


def _form(sf_id, codes, status="created"):
    return SimpleNamespace(
        id=sf_id, status=status, message=None, address=None, tracking_codes=codes,
        form_url=None, batch_id=None, created_at="2026-12-02",
    )


def _linked(sid):
    with db_cursor() as cur:
        cur.execute("SELECT scan_form_id FROM shipments WHERE id = ?", (sid,))
        return cur.fetchone()["scan_form_id"]


def test_failed_form_neither_marks_nor_locks_its_shipments():
    _insert_shipment("shp_1", "TRK_1")
    save_scan_form_locally(_form("sf_1", ["TRK_1"], "failed"))
    assert _linked("shp_1") is None
    assert filter_manifestable(["shp_1"]) == ["shp_1"]
    assert [r["id"] for r in manifests.manifestable_shipment_ids()] == ["shp_1"]


def test_form_that_fails_later_releases_its_shipments():
    _insert_shipment("shp_1", "TRK_1")
    save_scan_form_locally(_form("sf_1", [], "creating"), ["shp_1"])
    assert filter_manifestable(["shp_1"]) == []
    assert manifests.manifestable_shipment_ids() == []
    save_scan_form_locally(_form("sf_1", ["TRK_1"], "failed"))
    assert filter_manifestable(["shp_1"]) == ["shp_1"]


def test_old_failed_form_does_not_release_a_later_success():
    _insert_shipment("shp_1", "TRK_1")
    manifests.save_scan_forms_locally(
        [_form("sf_new", ["TRK_1"]), _form("sf_old", ["TRK_1"], "failed")])
    assert _linked("shp_1") == "sf_new"


def test_first_manifest_is_kept_when_the_second_fails(monkeypatch):
    _insert_shipment("shp_gb", "TRK_GB")
    _insert_shipment("shp_us", "TRK_US")
    monkeypatch.setattr(
        manifests, "_split_domestic_international", lambda ids: (["shp_gb"], ["shp_us"]))

    def create(ids):
        if ids == ["shp_us"]:
            raise RuntimeError("refused")
        return _form("sf_gb", ["TRK_GB"])

    monkeypatch.setattr(manifests, "create_scan_form", create)
    with pytest.raises(RuntimeError):
        manifests.create_scan_forms_split(["shp_gb", "shp_us"])
    assert _linked("shp_gb") == "sf_gb"
    assert filter_manifestable(["shp_gb", "shp_us"]) == ["shp_us"]


def test_backfill_follows_pages_and_links_shipments(monkeypatch):
    _insert_shipment("shp_1", "TRK_1")
    pages = {
        None: {"scan_forms": [_form("sf_2", ["TRK_X"])], "has_more": True},
        "sf_2": {"scan_forms": [_form("sf_1", ["TRK_1"])], "has_more": False},
    }
    monkeypatch.setattr(
        manifests, "list_scan_forms", lambda *, page_size, before_id=None: pages[before_id])
    manifests.save_scan_forms_locally(manifests.fetch_all_scan_forms())
    assert _linked("shp_1") == "sf_1"
    assert {r.id for r in manifests.list_local_scan_forms()} == {"sf_1", "sf_2"}
