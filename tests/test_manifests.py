"""Manifest helpers: filter_manifestable and save_scan_form_locally."""

from types import SimpleNamespace

import pytest

from app.core.db import db_cursor, init_db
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


def test_unknown_ids_excluded():
    """Shipment IDs not in the local DB are excluded (not yet recorded)."""
    _insert_shipment("shp_1", "TRK_1")
    result = filter_manifestable(["shp_1", "shp_unknown"])
    assert result == ["shp_1"]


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
