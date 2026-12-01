"""Shipment creation, rate shopping, label purchase, and local history sync."""

from dataclasses import dataclass
from typing import Optional

from app.core.client import client_manager
from app.core.db import db_cursor
from app.core.label_options import build_options
from app.core.settings import load_settings


def preferred_label_options() -> dict:
    """The user's preferred label format/size, as EasyPost shipment options.

    Read per call rather than cached so a change in Settings takes effect on
    the very next shipment without an app restart.
    """
    settings = load_settings()
    return build_options(settings.label_format, settings.label_size)


def create_shipment(
    *,
    to_address_id: str = "",
    from_address_id: str,
    to_address: Optional[dict] = None,
    weight: float,
    length: Optional[float] = None,
    width: Optional[float] = None,
    height: Optional[float] = None,
    predefined_package: Optional[str] = None,
    reference: str = "",
    customs_info: Optional[dict] = None,
    delivery_confirmation: Optional[str] = None,
):
    """Create a shipment and get back live carrier rates.

    The recipient can be given as ``to_address_id`` (an EasyPost address id
    from the address book) *or* ``to_address`` (a dict of address fields for
    a new recipient entered inline).

    Exactly one of `predefined_package` (a carrier box/envelope code, e.g.
    "FedExPak" — see app/services/packages.py) or `length`/`width`/`height`
    should be supplied; a predefined package already has fixed dimensions,
    so custom ones are omitted from the parcel rather than sent alongside.

    `customs_info` must be supplied for international shipments — carriers
    reject the label purchase (a raw 400 from EasyPost) without it, and it
    can only be attached at creation time, not added later before buying.

    `delivery_confirmation` ("SIGNATURE" / "ADULT_SIGNATURE") changes which
    services carriers quote — SIGNATURE surfaces Royal Mail's SignedFor set,
    ADULT_SIGNATURE the age-verification set — so it rides in the shipment
    options alongside the label-format preferences rather than in the parcel.
    """
    parcel = {"weight": weight}
    if predefined_package:
        parcel["predefined_package"] = predefined_package
    else:
        parcel.update({"length": length, "width": width, "height": height})

    options = preferred_label_options()
    if delivery_confirmation:
        options["delivery_confirmation"] = delivery_confirmation

    client = client_manager.get_client()
    params = dict(
        to_address=to_address if to_address else {"id": to_address_id},
        from_address={"id": from_address_id},
        parcel=parcel,
        reference=reference or None,
        options=options,
    )
    if customs_info:
        params["customs_info"] = customs_info
    return client.shipment.create(**params)


def create_rate_quote(
    *,
    from_postal_code: str,
    to_postal_code: str,
    from_country: str = "US",
    to_country: str = "US",
    weight: float,
    length: Optional[float] = None,
    width: Optional[float] = None,
    height: Optional[float] = None,
    predefined_package: Optional[str] = None,
    delivery_confirmation: Optional[str] = None,
):
    """Price-check a route from postal codes alone, without an address book
    entry at either end.

    Carriers can rate on postal code + country, which is enough to answer
    "roughly what will this cost?" before anyone has typed a full address.
    The resulting shipment is **quote-only**: a label cannot be bought from
    it, because carriers require a complete, verified recipient address to
    generate one. Callers must keep the Buy action disabled for these.

    `delivery_confirmation` is honoured here too so the quote reflects the
    signature-dependent services (SignedFor / age-verification) the real
    shipment would be offered.
    """
    parcel = {"weight": weight}
    if predefined_package:
        parcel["predefined_package"] = predefined_package
    else:
        parcel.update({"length": length, "width": width, "height": height})

    # Same merge as create_shipment: keep the label-format options and only
    # add the signature option when the caller actually picked one.
    options = preferred_label_options()
    if delivery_confirmation:
        options["delivery_confirmation"] = delivery_confirmation

    client = client_manager.get_client()
    return client.shipment.create(
        to_address={"zip": to_postal_code, "country": to_country},
        from_address={"zip": from_postal_code, "country": from_country},
        parcel=parcel,
        options=options,
    )


def buy_shipment(shipment_id: str, rate_id: str, insurance: Optional[str] = None):
    """Buy the chosen rate's label. When `insurance` is a positive amount (in
    the shipment's own currency), EasyPost purchases coverage for that declared
    value at the same time — loss/damage up to that amount — so it is bought
    atomically with the label rather than added afterwards."""
    client = client_manager.get_client()
    params = {"rate": {"id": rate_id}}
    if insurance:
        params["insurance"] = insurance
    return client.shipment.buy(shipment_id, **params)


def regenerate_label(shipment_id: str, file_format: str = "PDF"):
    client = client_manager.get_client()
    return client.shipment.label(shipment_id, file_format=file_format)


def retrieve_shipment(shipment_id: str):
    client = client_manager.get_client()
    return client.shipment.retrieve(shipment_id)


def refund_shipment(shipment_id: str):
    """Requests a refund for a purchased-but-unused label. EasyPost sets
    refund_status to 'submitted' immediately; the carrier confirms
    'refunded' or 'rejected' asynchronously, so callers should re-check via
    retrieve_shipment/refresh_refund_status later.
    """
    client = client_manager.get_client()
    return client.shipment.refund(shipment_id)


def refresh_refund_status(shipment_id: str) -> Optional[str]:
    shipment = retrieve_shipment(shipment_id)
    status = getattr(shipment, "refund_status", None)
    update_refund_status(shipment_id, status)
    return status


def is_refund_pending(refund_status: Optional[str]) -> bool:
    """Asked for, and not yet confirmed or rejected by the carrier.

    One definition, because History decides from this which button to offer
    and the Dashboard counts from it what is still outstanding.
    """
    return str(refund_status or "").lower() == "submitted"


def is_refunded(refund_status: Optional[str]) -> bool:
    """The carrier has confirmed the refund, so the postage has come back.

    Only this state takes a label out of spend. A submitted refund can still be
    rejected (a label that was already scanned, for one), and a total that left
    it out would understate spend and jump back up when the carrier said no.
    """
    return str(refund_status or "").lower() == "refunded"


def update_refund_status(shipment_id: str, refund_status: Optional[str]) -> None:
    with db_cursor() as cur:
        cur.execute(
            "UPDATE shipments SET refund_status = ? WHERE id = ?",
            (refund_status, shipment_id),
        )


def _address_summary(address) -> str:
    if address is None:
        return ""
    parts = [
        getattr(address, "name", None) or getattr(address, "company", None),
        getattr(address, "city", None),
        getattr(address, "state", None),
    ]
    return ", ".join(p for p in parts if p)


def save_shipment_locally(shipment, mode: Optional[str] = None) -> None:
    """Record a shipment under `mode`, or the active mode when none is given.

    A purchase should pass the mode it was bought in. The mode banner can be
    flipped while the request is in flight, and reading the active mode on the
    reply filed a production label under test, where production History never
    shows it and it can never be refunded from the app.
    """
    mode = mode or client_manager.active_mode
    selected_rate = getattr(shipment, "selected_rate", None)
    postage_label = getattr(shipment, "postage_label", None)
    insurance = getattr(shipment, "insurance", None)

    to_addr = getattr(shipment, "to_address", None)
    from_addr = getattr(shipment, "from_address", None)

    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO shipments (
                id, mode, status, to_address, from_address,
                to_country, from_country,
                carrier, service,
                rate_amount, rate_currency, tracking_code, label_url,
                insured_amount, refund_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                status=excluded.status, carrier=excluded.carrier,
                service=excluded.service, rate_amount=excluded.rate_amount,
                rate_currency=excluded.rate_currency,
                tracking_code=excluded.tracking_code,
                label_url=excluded.label_url,
                insured_amount=excluded.insured_amount,
                refund_status=excluded.refund_status,
                to_country=excluded.to_country,
                from_country=excluded.from_country
            """,
            (
                shipment.id,
                mode,
                getattr(shipment, "status", None),
                _address_summary(to_addr),
                _address_summary(from_addr),
                getattr(to_addr, "country", None) if to_addr else None,
                getattr(from_addr, "country", None) if from_addr else None,
                getattr(selected_rate, "carrier", None) if selected_rate else None,
                getattr(selected_rate, "service", None) if selected_rate else None,
                getattr(selected_rate, "rate", None) if selected_rate else None,
                getattr(selected_rate, "currency", None) if selected_rate else None,
                getattr(shipment, "tracking_code", None),
                getattr(postage_label, "label_url", None) if postage_label else None,
                str(insurance) if insurance else None,
                getattr(shipment, "refund_status", None),
            ),
        )


@dataclass
class ShipmentRecord:
    id: str
    mode: str
    status: Optional[str]
    to_address: Optional[str]
    from_address: Optional[str]
    carrier: Optional[str]
    service: Optional[str]
    rate_amount: Optional[str]
    rate_currency: Optional[str]
    tracking_code: Optional[str]
    label_url: Optional[str]
    insured_amount: Optional[str]
    refund_status: Optional[str]
    scan_form_id: Optional[str] = None
    created_at: Optional[str] = None
    provider: Optional[str] = None
    to_country: Optional[str] = None
    from_country: Optional[str] = None


_SHIPMENT_FIELDS = [f for f in ShipmentRecord.__dataclass_fields__]


def list_shipments() -> list[ShipmentRecord]:
    mode = client_manager.active_mode
    with db_cursor() as cur:
        cur.execute(
            "SELECT * FROM shipments WHERE mode = ? ORDER BY created_at DESC",
            (mode,),
        )
        rows = cur.fetchall()
    return [ShipmentRecord(**{k: row[k] for k in _SHIPMENT_FIELDS}) for row in rows]
