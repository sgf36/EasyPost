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


def test_pre_1_8_scan_forms_schema_lists_and_saves_after_migration():
    """1.6/1.7 databases have shipment_count and no address/batch_id/num_shipments.

    1.8.2 listed those rows by ScanFormRecord(**row[k] for k in new fields),
    which KeyError'd, and INSERT used the new columns, so history stayed blank
    and Create Manifest never persisted (17 Dec 2026).
    """
    from app.core.db import init_db

    with db_cursor() as cur:
        cur.execute("DROP TABLE scan_forms")
        cur.execute(
            """
            CREATE TABLE scan_forms (
                id TEXT PRIMARY KEY,
                mode TEXT NOT NULL,
                status TEXT,
                form_url TEXT,
                tracking_codes TEXT,
                shipment_count INTEGER,
                message TEXT,
                created_at TEXT,
                local_form_path TEXT
            )
            """
        )
        cur.execute(
            "INSERT INTO scan_forms "
            "(id, mode, status, form_url, tracking_codes, shipment_count, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "sf_old",
                "test",
                "created",
                "https://example.com/m.pdf",
                '["OK872640186GB"]',
                1,
                "2026-12-01 14:16:25",
            ),
        )
    init_db()
    records = manifests.list_local_scan_forms()
    assert [r.id for r in records] == ["sf_old"]
    assert records[0].num_shipments == 1
    assert records[0].form_url.endswith("m.pdf")
    assert records[0].address is None
    save_scan_form_locally(_form("sf_new", ["TRK_NEW"]))
    assert {r.id for r in manifests.list_local_scan_forms()} == {"sf_old", "sf_new"}


def test_json_tracking_codes_count_as_manifested():
    _insert_shipment("shp_1", "OK872640186GB")
    with db_cursor() as cur:
        cur.execute(
            "INSERT INTO scan_forms (id, mode, tracking_codes, status) VALUES (?, ?, ?, ?)",
            ("sf_json", "test", '["OK872640186GB"]', "created"),
        )
    assert filter_manifestable(["shp_1"]) == []


def test_wait_returns_immediately_when_already_created(monkeypatch):
    sf = _form("sf_1", ["TRK_1"])
    monkeypatch.setattr(
        manifests, "retrieve_scan_form", lambda _id: (_ for _ in ()).throw(AssertionError("poll"))
    )
    assert manifests.wait_until_scan_form_ready(sf) is sf


def test_wait_keeps_polling_after_retrieve_error(monkeypatch):
    creating = SimpleNamespace(
        id="sf_1", status="creating", message=None, address=None,
        tracking_codes=[], form_url=None, batch_id=None, created_at="2026-12-17",
    )
    ready = _form("sf_1", ["TRK_1"])
    calls = {"n": 0}

    def retrieve(_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient")
        return ready

    monkeypatch.setattr(manifests, "_SCAN_FORM_POLL_SECONDS", 0)
    monkeypatch.setattr(manifests, "retrieve_scan_form", retrieve)
    monkeypatch.setattr(manifests, "save_scan_form_locally", lambda *a, **k: None)
    assert manifests.wait_until_scan_form_ready(creating) is ready


def test_manifests_pdf_opens_through_open_label(monkeypatch):
    """MAS Guideline 4: never QDesktopServices on the https ScanForm URL."""
    pytest.importorskip("PySide6")
    from app.ui.views.manifests_view import ManifestsView

    seen = []
    monkeypatch.setattr(
        "app.ui.views.manifests_view.open_label",
        lambda url, file_type=None: seen.append((url, file_type)),
    )
    ManifestsView._open_pdf("https://example.com/m.pdf")
    assert seen == [("https://example.com/m.pdf", "application/pdf")]


def test_wait_polls_until_created(monkeypatch):
    creating = SimpleNamespace(
        id="sf_1", status="creating", message=None, address=None,
        tracking_codes=[], form_url=None, batch_id=None, created_at="2026-12-17",
    )
    ready = _form("sf_1", ["TRK_1"])
    monkeypatch.setattr(manifests, "_SCAN_FORM_POLL_SECONDS", 0)
    monkeypatch.setattr(manifests, "retrieve_scan_form", lambda _id: ready)
    monkeypatch.setattr(manifests, "save_scan_form_locally", lambda *a, **k: None)
    assert manifests.wait_until_scan_form_ready(creating) is ready
