"""Royal Mail manifesting via EasyPost ScanForms.

Manifesting is mandatory for Royal Mail (v3): all shipments must be
manifested before pickup. A ScanForm groups purchased shipments sharing
the same origin address into a manifest document with a scannable barcode
the pickup driver scans at collection.

ScanForms are immutable once created. A shipment can belong to at most one
ScanForm, and return shipments cannot be manifested.

Royal Mail requires separate physical bags for domestic and international
parcels. Each bag needs its own manifest document, so a mixed set of
shipments produces one ScanForm per group (domestic, international).
"""

import logging
import time
from dataclasses import dataclass
from typing import Optional

from app.core.client import client_manager
from app.core.customs import is_international
from app.core.db import db_cursor

logger = logging.getLogger(__name__)


def create_scan_form(shipment_ids: list[str]):
    """Create a ScanForm for the given purchased shipments.

    All shipments must share the same origin address and carrier account.
    Returns the ScanForm object (status may be ``creating`` — poll with
    ``retrieve_scan_form`` until ``created`` or ``failed``).
    """
    if not shipment_ids:
        raise ValueError("At least one shipment is required.")
    client = client_manager.get_client()
    shipments = [{"id": sid} for sid in shipment_ids]
    return client.scan_form.create(shipments=shipments)


def _split_domestic_international(
    shipment_ids: list[str],
) -> tuple[list[str], list[str]]:
    """Split shipment IDs into (domestic, international) based on stored countries.

    Shipments whose country data is missing (pre-migration rows) are treated
    as domestic — a single combined manifest is the existing behaviour, and
    forcing those into an international bag would be worse than the status quo.
    """
    if not shipment_ids:
        return [], []
    mode = client_manager.active_mode
    placeholders = ",".join("?" * len(shipment_ids))
    with db_cursor() as cur:
        cur.execute(
            f"SELECT id, from_country, to_country FROM shipments "
            f"WHERE mode = ? AND id IN ({placeholders})",
            [mode, *shipment_ids],
        )
        rows = {row["id"]: row for row in cur.fetchall()}

    domestic, international = [], []
    for sid in shipment_ids:
        row = rows.get(sid)
        if row and is_international(row["from_country"], row["to_country"]):
            international.append(sid)
        else:
            domestic.append(sid)
    return domestic, international


def create_scan_forms_split(shipment_ids: list[str]) -> list:
    """Create separate ScanForms for domestic and international shipments.

    Returns a list of ScanForm objects (one or two, depending on the mix).

    Each form is saved as soon as it exists. A ScanForm cannot be undone, so if
    the second request fails the first must already be on record: otherwise its
    shipments still look unmanifested and every retry is refused by the carrier.
    """
    domestic, international = _split_domestic_international(shipment_ids)
    scan_forms = []
    if domestic:
        logger.info("Creating domestic ScanForm for %d shipments", len(domestic))
        scan_forms.append(_create_and_save(domestic))
    if international:
        logger.info("Creating international ScanForm for %d shipments", len(international))
        scan_forms.append(_create_and_save(international))
    return scan_forms


def _create_and_save(shipment_ids: list[str]):
    scan_form = create_scan_form(shipment_ids)
    try:
        save_scan_form_locally(scan_form, shipment_ids)
    except Exception:
        # The form exists at the carrier whatever happened here. Reporting the
        # request as failed would invite a second one; sync can recover this.
        logger.exception("Could not save ScanForm %s locally", scan_form.id)
    return wait_until_scan_form_ready(scan_form)


# EasyPost documents Royal Mail manifests as asynchronous: the create call
# returns status ``creating`` with no ``form_url``, and the PDF can take up to
# five minutes. Polling here (on the worker thread) is what lets Create
# Manifest open the document instead of leaving an empty history row.
_SCAN_FORM_POLL_SECONDS = 3
_SCAN_FORM_WAIT_SECONDS = 300


def wait_until_scan_form_ready(scan_form):
    """Poll until the ScanForm is ``created``/``failed`` or the wait elapses."""
    deadline = time.monotonic() + _SCAN_FORM_WAIT_SECONDS
    sf = scan_form
    while True:
        status = getattr(sf, "status", None)
        if status in ("created", "failed") or getattr(sf, "form_url", None):
            return sf
        if time.monotonic() >= deadline:
            return sf
        time.sleep(_SCAN_FORM_POLL_SECONDS)
        try:
            sf = retrieve_scan_form(sf.id)
        except Exception:
            logger.exception(
                "Could not retrieve ScanForm %s while polling", getattr(sf, "id", "?")
            )
            continue
        try:
            save_scan_form_locally(sf)
        except Exception:
            logger.exception("Could not save ScanForm %s while polling", sf.id)


def retrieve_scan_form(scan_form_id: str):
    client = client_manager.get_client()
    return client.scan_form.retrieve(scan_form_id)


def list_scan_forms(
    *,
    page_size: int = 20,
    before_id: Optional[str] = None,
    after_id: Optional[str] = None,
) -> dict:
    client = client_manager.get_client()
    params: dict = {"page_size": page_size}
    if before_id:
        params["before_id"] = before_id
    if after_id:
        params["after_id"] = after_id
    return client.scan_form.all(**params)


def fetch_all_scan_forms(page_size: int = 100) -> list:
    """Every ScanForm on the account, following pagination to the end."""
    forms: list = []
    before_id = None
    while True:
        page = list_scan_forms(page_size=page_size, before_id=before_id)
        batch = list(page.get("scan_forms") or [])
        forms.extend(batch)
        if not batch or not page.get("has_more"):
            return forms
        before_id = batch[-1].id


def save_scan_forms_locally(scan_forms: list) -> None:
    """Backfill: record forms fetched from EasyPost and link their shipments."""
    for scan_form in scan_forms:
        save_scan_form_locally(scan_form)


def save_scan_form_locally(
    scan_form, shipment_ids: Optional[list[str]] = None
) -> None:
    """Record a ScanForm and mark its shipments as manifested.

    ``shipment_ids`` links shipments by ID too, because a form still being
    created may not list tracking codes yet. A failed form manifests nothing,
    so its shipments are released instead.
    """
    mode = client_manager.active_mode
    address = getattr(scan_form, "address", None)
    address_str = None
    if address:
        parts = [
            getattr(address, "street1", ""),
            getattr(address, "city", ""),
            getattr(address, "state", ""),
            getattr(address, "zip", ""),
            getattr(address, "country", ""),
        ]
        address_str = ", ".join(p for p in parts if p)

    tracking_codes = getattr(scan_form, "tracking_codes", None) or []
    codes_str = ",".join(tracking_codes) if tracking_codes else None

    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO scan_forms (id, mode, status, message, address,
                                    tracking_codes, form_url, batch_id,
                                    num_shipments, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                status=excluded.status, message=excluded.message,
                form_url=excluded.form_url,
                tracking_codes=COALESCE(excluded.tracking_codes, scan_forms.tracking_codes),
                num_shipments=MAX(COALESCE(scan_forms.num_shipments, 0), excluded.num_shipments)
            """,
            (
                scan_form.id,
                mode,
                getattr(scan_form, "status", None),
                getattr(scan_form, "message", None),
                address_str,
                codes_str,
                getattr(scan_form, "form_url", None),
                getattr(scan_form, "batch_id", None),
                len(tracking_codes) or len(shipment_ids or []),
                getattr(scan_form, "created_at", None),
            ),
        )
        if getattr(scan_form, "status", None) == "failed":
            cur.execute(
                "UPDATE shipments SET scan_form_id = NULL WHERE mode = ? AND scan_form_id = ?",
                (mode, scan_form.id),
            )
            return
        if shipment_ids:
            placeholders = ",".join("?" * len(shipment_ids))
            cur.execute(
                f"""UPDATE shipments SET scan_form_id = ?
                    WHERE mode = ? AND id IN ({placeholders})""",
                [scan_form.id, mode, *shipment_ids],
            )
        if tracking_codes:
            placeholders = ",".join("?" * len(tracking_codes))
            cur.execute(
                f"""UPDATE shipments SET scan_form_id = ?
                    WHERE mode = ? AND tracking_code IN ({placeholders})""",
                [scan_form.id, mode, *tracking_codes],
            )


@dataclass
class ScanFormRecord:
    id: str
    mode: str
    status: Optional[str]
    message: Optional[str]
    address: Optional[str]
    tracking_codes: Optional[str]
    form_url: Optional[str]
    batch_id: Optional[str]
    num_shipments: Optional[int]
    created_at: Optional[str]


def _row_get(row, *keys, default=None):
    """Read a sqlite3.Row column that may be missing on a pre-1.8 database."""
    names = row.keys()
    for key in keys:
        if key in names:
            val = row[key]
            if val is not None:
                return val
    return default


def list_local_scan_forms() -> list[ScanFormRecord]:
    mode = client_manager.active_mode
    with db_cursor() as cur:
        cur.execute(
            "SELECT * FROM scan_forms WHERE mode = ? ORDER BY created_at DESC",
            (mode,),
        )
        rows = cur.fetchall()
    return [
        ScanFormRecord(
            id=row["id"],
            mode=row["mode"],
            status=_row_get(row, "status"),
            message=_row_get(row, "message"),
            address=_row_get(row, "address"),
            tracking_codes=_row_get(row, "tracking_codes"),
            form_url=_row_get(row, "form_url"),
            batch_id=_row_get(row, "batch_id"),
            num_shipments=_row_get(row, "num_shipments", "shipment_count"),
            created_at=_row_get(row, "created_at"),
        )
        for row in rows
    ]


# True when shipment ``s`` is in a ScanForm that has not failed. A form with no
# recorded status counts: refusing a retry is safer than repeating a manifest.
# tracking_codes is comma-separated on 1.8+ writes and a JSON array on 1.6/1.7.
_MANIFESTED_SQL = """(
    s.scan_form_id IS NOT NULL
    OR EXISTS (
        SELECT 1 FROM scan_forms sf
        WHERE sf.mode = s.mode
          AND COALESCE(sf.status, '') <> 'failed'
          AND (
              (',' || sf.tracking_codes || ',')
                  LIKE ('%,' || s.tracking_code || ',%')
              OR sf.tracking_codes LIKE ('%"' || s.tracking_code || '"%')
          )
    )
)"""


def filter_manifestable(shipment_ids: list[str]) -> list[str]:
    """Return only the IDs that are still eligible for manifesting.

    Drops shipments that are voided or already in a scan form. An ID with no
    local record is kept: nothing says it has been manifested, and dropping it
    would report the batch as done when it is not.
    """
    if not shipment_ids:
        return []
    mode = client_manager.active_mode
    placeholders = ",".join("?" * len(shipment_ids))
    with db_cursor() as cur:
        cur.execute(
            f"""SELECT s.id FROM shipments s
                WHERE s.mode = ?
                  AND s.id IN ({placeholders})
                  AND (s.refund_status IS NOT NULL OR {_MANIFESTED_SQL})""",
            [mode, *shipment_ids],
        )
        excluded = {row["id"] for row in cur.fetchall()}
    return [sid for sid in shipment_ids if sid not in excluded]


def manifestable_shipment_ids() -> list[dict]:
    """Shipments eligible for manifesting: purchased, with a tracking code,
    not yet in any scan form."""
    mode = client_manager.active_mode
    with db_cursor() as cur:
        cur.execute(
            f"""
            SELECT s.id, s.tracking_code, s.carrier, s.service,
                   s.to_address, s.from_address, s.to_country, s.from_country,
                   s.created_at
            FROM shipments s
            WHERE s.mode = ?
              AND s.tracking_code IS NOT NULL
              AND s.refund_status IS NULL
              AND NOT {_MANIFESTED_SQL}
            ORDER BY s.created_at DESC
            """,
            (mode,),
        )
        return [dict(row) for row in cur.fetchall()]
