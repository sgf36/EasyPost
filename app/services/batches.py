"""Batch shipments: import/validation, bulk rate + buy, combined labels.

Recipients are imported from either a plain ``.csv`` or an Excel ``.xlsx``
workbook. The workbook template additionally carries a real dropdown on the
``predefined_package`` column — a data-validation list of carrier-qualified
package labels ("Royal Mail — LETTER"), so a code that several carriers share
still names its carrier — which a flat CSV cannot express. Either format parses
to the same :class:`BatchRow` list, and the carrier-qualified label is reduced
back to the bare code EasyPost expects at submission time.
"""

import csv
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.core.amounts import AmountError, parse_file_number
from app.core.client import client_manager
from app.core.countries import COUNTRIES
from app.core.customs import build_customs_info, currency_for, customs_item, is_international
from app.core.db import db_cursor
from app.i18n import tr
from app.services.carriers import (
    account_id_for_carrier,
    all_carrier_codes,
    carrier_display_name,
    carrier_is_known,
    carrier_matches,
    list_carrier_accounts,
    service_levels_for_carrier,
    service_requires_signature,
)
from app.services.packages import package_code_from_choice
from app.services.shipments import preferred_label_options

logger = logging.getLogger(__name__)

_COUNTRY_CODES = {code for code, _ in COUNTRIES}
# Offered as the spreadsheet dropdown, and reduced back to the bare code at
# import (see country_code_from_choice). The name is what makes 197 codes
# navigable — nobody scrolling a list of bare pairs finds "GB" by looking.
COUNTRY_CHOICES = [f"{code} — {name}" for code, name in COUNTRIES]

CSV_COLUMNS = [
    "to_name",
    "to_company",
    "to_street1",
    "to_street2",
    "to_city",
    "to_state",
    "to_zip",
    "to_country",
    "to_phone",
    "to_email",
    "length",
    "width",
    "height",
    "weight",
    # A carrier package code (e.g. "FlatRateEnvelope"). When set, the carrier's
    # own fixed dimensions apply and length/width/height are ignored — so they
    # stop being required for that row. The .xlsx template offers this as a
    # dropdown; see write_xlsx_template.
    "predefined_package",
    "reference",
    # Customs. Required only on rows that cross a border, and ignored on those
    # that do not — see _validate_row. One item per parcel, which is the shape a
    # batch almost always has; a parcel needing several declared lines is a
    # single shipment, not a spreadsheet row.
    #
    # The item's weight is taken from the parcel `weight` above rather than
    # asking twice: for a one-item parcel they are the same number, and two
    # columns that must agree is two columns that can disagree.
    "customs_description",
    "customs_quantity",
    "customs_value",
    "customs_hs_tariff",
    "customs_origin_country",
    # Per-row carrier and service override. When blank, the batch-level
    # selection from the ServicePicker applies. When set, the row ships by
    # its own carrier/service — which is what lets a single spreadsheet mix
    # Royal Mail domestic rows with DHL eCS international ones.
    "carrier",
    "service",
    # Per-row declaration overrides. When blank, the Batch page's answer
    # applies. Certification is never read from a file: someone has to tick it.
    "customs_contents_type",
    "customs_non_delivery_option",
    "customs_signer",
]

CUSTOMS_CHOICES = {
    "customs_contents_type": (
        "merchandise", "documents", "gift", "sample", "returned_goods",
    ),
    "customs_non_delivery_option": ("return", "abandon"),
}
# Spreadsheet column -> build_customs_info argument.
DECLARATION_COLUMNS = {
    "customs_contents_type": "contents_type",
    "customs_non_delivery_option": "non_delivery_option",
    "customs_signer": "customs_signer",
}

# Needed on any row whose destination country differs from the sender's. Sending
# an international shipment without them creates the batch and then fails every
# label at purchase, with the carrier's own wording and no mention of customs:
# "At least one item per package must be provided."
CUSTOMS_REQUIRED_COLUMNS = ("customs_description", "customs_value")

# Header-level requirement: these columns must exist. length/width/height are
# additionally required *per row* only when that row names no predefined
# package (see _validate_row) — a predefined package supplies its own.
#
# `to_state` is deliberately NOT here. It is required only for the countries
# that actually use a state/province in their addressing (see
# STATE_REQUIRED_COUNTRIES). EasyPost's own documented GB example carries no
# `state` at all, and requiring it rejected valid United Kingdom rows before
# they ever reached the API.
REQUIRED_COLUMNS = {"to_street1", "to_city", "to_zip", "to_country", "weight"}

# Countries whose addresses genuinely need a state, province or territory.
# Everywhere else it is optional, and EasyPost fills in a normalised value of
# its own where one applies.
STATE_REQUIRED_COUNTRIES = {"US", "CA", "AU", "IN", "BR", "MX", "MY", "AR"}

DIMENSION_COLUMNS = ("length", "width", "height")

# Columns holding an ISO country code, checked against the real list.
#
# Nothing validated these before, and a wrong code is not a harmless typo. "UK"
# is the one everybody types: EasyPost rejects it, and on the way there it also
# makes a London-to-London parcel look international — GB != UK — so the row is
# asked for customs details it does not need. A code that is merely wrong is
# easier to explain here than at the carrier.
COUNTRY_COLUMNS = ("to_country", "customs_origin_country")


def country_code_from_choice(value: str) -> str:
    """Reduce a dropdown label ("GB — United Kingdom") to its code.

    A bare code typed straight into a CSV passes through unchanged, the same
    contract as package_code_from_choice.
    """
    return (value or "").split("—")[0].strip().upper()

def carrier_code_from_choice(value: str) -> str:
    """Reduce a dropdown label ("RoyalMailV3 — Royal Mail V3") to its code.

    A bare code typed straight into a CSV passes through unchanged, the same
    contract as country_code_from_choice.
    """
    return (value or "").split("—")[0].strip()


def carrier_choices() -> list[str]:
    """Carrier dropdown labels for the xlsx template, built from the cached
    catalogue. Returns "code — Display Name" pairs that
    :func:`carrier_code_from_choice` strips back to the bare code."""
    return [
        f"{code} — {carrier_display_name(code)}"
        for code in all_carrier_codes()
    ]


def service_reference_rows() -> list[tuple[str, str, str]]:
    """(carrier_code, service_code, human_readable) for the xlsx reference sheet.

    Every service the cached catalogue knows, grouped by carrier. The reference
    sheet is visible (not hidden) so the user can look up valid service codes
    before filling the service column."""
    rows: list[tuple[str, str, str]] = []
    for code in all_carrier_codes():
        for svc in service_levels_for_carrier(code):
            rows.append((code, svc.name, svc.human_readable or ""))
    return rows


def package_reference_rows() -> list[tuple[str, str]]:
    """(carrier_code, package_code) for every predefined package, grouped by
    carrier.  Used by :func:`write_xlsx_template` to build a dependent
    package dropdown keyed on the carrier column."""
    from app.services.packages import list_predefined_packages

    seen: set[tuple[str, str]] = set()
    rows: list[tuple[str, str]] = []
    for p in list_predefined_packages():
        if not p.carrier or not p.name:
            continue
        key = (p.carrier, p.name)
        if key not in seen:
            seen.add(key)
            rows.append(key)
    return sorted(rows, key=lambda r: (r[0].casefold(), r[1].casefold()))


_SAMPLE_ROW = {
    "to_name": "Jane Doe", "to_company": "", "to_street1": "123 Main St",
    "to_street2": "", "to_city": "Boston", "to_state": "MA", "to_zip": "02110",
    "to_country": "US", "to_phone": "5551234567", "to_email": "jane@example.com",
    "length": "10", "width": "6", "height": "4", "weight": "16",
    "predefined_package": "", "reference": "order-1001",
    # Filled in on the sample row so the columns are self-explanatory, and
    # harmless on a domestic row, where they are ignored.
    "customs_description": "Cotton t-shirt", "customs_quantity": "1",
    "customs_value": "12.50", "customs_hs_tariff": "610910",
    "customs_origin_country": "GB",
    "carrier": "", "service": "",
    "customs_contents_type": "merchandise",
    "customs_non_delivery_option": "return", "customs_signer": "",
}


def write_csv_template(path: str) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_COLUMNS)
        writer.writerow([_SAMPLE_ROW[col] for col in CSV_COLUMNS])


def write_xlsx_template(
    path: str,
    carrier_dropdown: Optional[list[str]] = None,
    package_ref: Optional[list[tuple[str, str]]] = None,
    service_ref: Optional[list[tuple[str, str, str]]] = None,
) -> None:
    """Write the batch template as an Excel workbook with dropdowns.

    ``carrier_dropdown`` populates a flat data-validation list on the
    ``carrier`` column. ``package_ref`` and ``service_ref`` each build a
    **dependent** dropdown (predefined_package and service, respectively)
    that filters to the options offered by the carrier chosen in the same
    row. The mechanism is INDIRECT + per-carrier named ranges: each carrier's
    options live in a column on a hidden sheet, and an INDIRECT formula
    resolves the carrier cell's value to the right named range at selection
    time. ``errorStyle="warning"`` lets users type a value when no carrier
    is selected yet.
    """
    import re

    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter
    from openpyxl.workbook.defined_name import DefinedName
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = Workbook()
    ws = wb.active
    ws.title = "Recipients"
    ws.append(CSV_COLUMNS)
    ws.append([_SAMPLE_ROW[col] for col in CSV_COLUMNS])
    ws.freeze_panes = "A2"

    carrier_col_letter = get_column_letter(CSV_COLUMNS.index("carrier") + 1)

    def add_dropdown(sheet_name: str, column: str, choices: list[str]) -> None:
        """Back a column with a flat dropdown via a hidden sheet."""
        choices = [c for c in choices if c]
        if not choices:
            return
        opts = wb.create_sheet(sheet_name)
        opts.append([column])
        for name in choices:
            opts.append([name])
        opts.sheet_state = "hidden"

        letter = get_column_letter(CSV_COLUMNS.index(column) + 1)
        ref = f"{sheet_name}!$A$2:$A${len(choices) + 1}"
        dv = DataValidation(type="list", formula1=f"={ref}", allow_blank=True)
        dv.add(f"{letter}2:{letter}1048576")
        ws.add_data_validation(dv)

    def _sanitize_for_named_range(raw: str) -> str:
        """Apply the same sanitization to *raw* that named ranges use."""
        return re.sub(r"[^A-Za-z0-9_.]", "_", raw)

    def _indirect_sanitize(cell_expr: str) -> str:
        """Wrap *cell_expr* in SUBSTITUTE calls that replicate the named-range
        sanitization inside an Excel formula (no regex in Excel)."""
        result = cell_expr
        for ch in ("-", " ", "+", "/", "(", ")", "&", "'", "#", "!"):
            result = f'SUBSTITUTE({result},"{ch}","_")'
        return result

    def add_dependent_dropdown(
        sheet_name: str,
        column: str,
        prefix: str,
        groups: dict[str, list[str]],
    ) -> None:
        """Back a column with a carrier-dependent dropdown using INDIRECT.

        One column per carrier on a hidden sheet, a named range per carrier,
        and an INDIRECT formula that resolves the carrier cell to the matching
        named range."""
        if not groups:
            return
        dep_ws = wb.create_sheet(sheet_name)
        dep_ws.sheet_state = "hidden"
        for col_idx, (carrier_code, labels) in enumerate(
            sorted(groups.items(), key=lambda kv: kv[0].casefold()), 1
        ):
            col_letter = get_column_letter(col_idx)
            dep_ws.cell(row=1, column=col_idx, value=carrier_code)
            for row_idx, label in enumerate(labels, 2):
                dep_ws.cell(row=row_idx, column=col_idx, value=label)
            safe_name = prefix + _sanitize_for_named_range(carrier_code)
            range_ref = (
                f"'{sheet_name}'!${col_letter}$2:${col_letter}${len(labels) + 1}"
            )
            wb.defined_names.add(DefinedName(safe_name, attr_text=range_ref))

        target_col = get_column_letter(CSV_COLUMNS.index(column) + 1)
        raw_code = (
            f"LEFT({carrier_col_letter}2,"
            f'FIND(" —",{carrier_col_letter}2)-1)'
        )
        sanitized_code = _indirect_sanitize(raw_code)
        formula = f'=INDIRECT("{prefix}"&{sanitized_code})'
        dv = DataValidation(type="list", formula1=formula, allow_blank=True)
        dv.errorStyle = "warning"
        dv.add(f"{target_col}2:{target_col}1048576")
        ws.add_data_validation(dv)

    add_dropdown("Countries", "to_country", COUNTRY_CHOICES)
    add_dropdown("OriginCountries", "customs_origin_country", COUNTRY_CHOICES)
    add_dropdown("ContentsTypes", "customs_contents_type",
                 list(CUSTOMS_CHOICES["customs_contents_type"]))
    add_dropdown("NonDelivery", "customs_non_delivery_option",
                 list(CUSTOMS_CHOICES["customs_non_delivery_option"]))
    add_dropdown("Carriers", "carrier", carrier_dropdown or [])

    if package_ref:
        pkg_groups: dict[str, list[str]] = {}
        for carrier_code, pkg_code in package_ref:
            pkg_groups.setdefault(carrier_code, []).append(pkg_code)
        add_dependent_dropdown(
            "PackagesByCarrier", "predefined_package", "pkg_", pkg_groups,
        )

    if service_ref:
        svc_groups: dict[str, list[str]] = {}
        for carrier_code, svc_code, readable in service_ref:
            label = f"{svc_code} — {readable}" if readable else svc_code
            svc_groups.setdefault(carrier_code, []).append(label)
        add_dependent_dropdown(
            "ServicesByCarrier", "service", "svc_", svc_groups,
        )

        ref_ws = wb.create_sheet("Service Reference")
        ref_ws.append(["carrier", "service", "description"])
        for carrier_code, svc_code, readable in service_ref:
            ref_ws.append([carrier_code, svc_code, readable])
        ref_ws.freeze_panes = "A2"
        for col in ref_ws.columns:
            ref_ws.column_dimensions[col[0].column_letter].width = 30

    wb.save(path)


@dataclass
class BatchRow:
    line_number: int
    fields: dict
    errors: list[str]

    @property
    def is_valid(self) -> bool:
        return not self.errors


def _row_error(kind: str, field: str) -> str:
    """One preview-table error, in the user's language.

    These used to be bare English: a missing postcode appeared as "to_zip", a
    bad figure as "weight is not a number". The application is translated into
    fifty languages and this column was the one place it still spoke English —
    the more conspicuous because it is the column a user is sent to read.

    The **column name stays untranslated inside the sentence**, deliberately.
    It is not prose: it is the literal heading the user must find in their own
    spreadsheet to fix the row, and translating it would send them looking for
    a column that is not there.
    """
    return tr(f"batch_errors.{kind}", field=field)


def _number_error(column: str, value: str, *, positive: bool = False) -> Optional[str]:
    """The preview error for a numeric cell, or None when it reads cleanly.

    Read as a file number, not in the interface language: the same spreadsheet
    can be opened anywhere, so a dot is always the decimal separator and a comma
    is one only when it cannot be grouping (app/core/amounts.py). Bare float()
    also accepted "nan", "inf" and negative weights and values, all of which
    reached EasyPost as a declaration or a parcel.
    """
    try:
        number = parse_file_number(value)
    except AmountError as exc:
        kind = "ambiguous_number" if exc.kind == "ambiguous" else "not_a_number"
        return _row_error(kind, column)
    if positive and number <= 0:
        return _row_error("must_be_positive", column)
    return None


def _validate_row(line_number: int, fields: dict, from_country: Optional[str] = None, carrier: Optional[str] = None) -> BatchRow:
    fields = {k: (str(v) if v is not None else "").strip() for k, v in fields.items()}
    # Country columns are reduced to a bare code up front, so the dropdown's
    # "GB — United Kingdom" and a hand-typed "gb" both become "GB" before
    # anything else — including the international test — looks at them.
    for column in COUNTRY_COLUMNS:
        if fields.get(column):
            fields[column] = country_code_from_choice(fields[column])

    errors = [_row_error("required", col) for col in REQUIRED_COLUMNS if not fields.get(col)]

    for column in COUNTRY_COLUMNS:
        value = fields.get(column)
        if value and value not in _COUNTRY_CODES:
            errors.append(_row_error("not_a_country_code", column))

    # State only where the destination country actually uses one.
    if fields.get("to_country", "").upper() in STATE_REQUIRED_COUNTRIES and not fields.get("to_state"):
        errors.append(_row_error("required", "to_state"))

    # Customs, on rows that cross a border. Checked here so an incomplete row is
    # refused in the preview, before a batch exists — the alternative is what
    # this fixes: a batch created against a live account, then every label
    # failing at purchase.
    #
    # `from_country` is unknown when a file is parsed before a sender is chosen.
    # In that case the row is left alone rather than guessed at; the view
    # re-validates once the sender is known.
    if is_international(from_country, fields.get("to_country")):
        errors.extend(_row_error("required", col)
                      for col in CUSTOMS_REQUIRED_COLUMNS if not fields.get(col))
        quantity = fields.get("customs_quantity")
        if quantity:
            error = _number_error("customs_quantity", quantity)
            if not error:
                number = parse_file_number(quantity)
                # "2.9" used to be declared as 2 without a word. A quantity is
                # a count, so a fraction is a mistake in the file, not a figure
                # to round.
                if number != number.to_integral_value():
                    error = _row_error("not_a_whole_number", "customs_quantity")
                elif number < 1:
                    error = _row_error("at_least_one", "customs_quantity")
            if error:
                errors.append(error)
        value = fields.get("customs_value")
        if value:
            error = _number_error("customs_value", value, positive=True)
            if error:
                errors.append(error)

        for column, choices in CUSTOMS_CHOICES.items():
            choice = fields.get(column, "")
            if choice:
                fields[column] = choice.casefold().replace(" ", "_")
                if fields[column] not in choices:
                    errors.append(_row_error("invalid_choice", column))

    # Per-row carrier and service: reduce dropdown labels to bare codes (like
    # countries), then validate that both or neither are present and that the
    # values name something the catalogue recognises.
    for col in ("carrier", "service"):
        if fields.get(col):
            fields[col] = carrier_code_from_choice(fields[col])
    row_carrier = fields.get("carrier", "")
    row_service = fields.get("service", "")
    if row_carrier and not row_service:
        errors.append(_row_error("service_required_with_carrier", "service"))
    elif row_service and not row_carrier:
        errors.append(_row_error("carrier_required_with_service", "carrier"))
    try:
        if row_carrier and not carrier_is_known(row_carrier):
            errors.append(_row_error("unknown_carrier", "carrier"))
        if row_carrier and row_service:
            known = service_levels_for_carrier(row_carrier)
            if known and not any(s.name == row_service for s in known):
                errors.append(_row_error("unknown_service", "service"))
    except Exception:
        pass

    effective_carrier = row_carrier or (carrier or "")
    if effective_carrier.casefold() == "royalmailv3":
        ref = fields.get("reference", "")
        if len(ref) > 30:
            errors.append(_row_error("reference_too_long", "reference"))

    # A predefined package brings its own dimensions, so length/width/height
    # are only required when no package is named. When they are supplied either
    # way, they must still be numeric.
    if not fields.get("predefined_package"):
        errors.extend(_row_error("required", col)
                      for col in DIMENSION_COLUMNS if not fields.get(col))

    for numeric_col in (*DIMENSION_COLUMNS, "weight"):
        value = fields.get(numeric_col)
        if value:
            error = _number_error(numeric_col, value, positive=True)
            if error:
                errors.append(error)

    return BatchRow(line_number=line_number, fields=fields, errors=errors)


def _check_header(fieldnames) -> None:
    missing = REQUIRED_COLUMNS - set(fieldnames or [])
    if missing:
        raise ValueError(f"File is missing required columns: {', '.join(sorted(missing))}")


def _parse_xlsx(path: str, from_country: Optional[str] = None) -> list[BatchRow]:
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb["Recipients"] if "Recipients" in wb.sheetnames else wb.worksheets[0]
    it = ws.iter_rows(values_only=True)
    header = [str(c).strip() if c is not None else "" for c in next(it, []) or []]
    _check_header(header)

    rows: list[BatchRow] = []
    for line_number, raw in enumerate(it, start=2):
        if raw is None or all(c is None or str(c).strip() == "" for c in raw):
            continue  # skip fully blank rows Excel often trails with
        fields = {header[i]: raw[i] if i < len(raw) else "" for i in range(len(header)) if header[i]}
        rows.append(_validate_row(line_number, fields, from_country))
    return rows


def _parse_csv(path: str, from_country: Optional[str] = None) -> list[BatchRow]:
    rows: list[BatchRow] = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        _check_header(reader.fieldnames)
        for line_number, raw_row in enumerate(reader, start=2):
            rows.append(_validate_row(line_number, raw_row, from_country))
    return rows


def parse_import(path: str, from_country: Optional[str] = None) -> list[BatchRow]:
    """Parse a recipient file, dispatching on extension (.xlsx or .csv).

    ``from_country`` is the sender's country, and is what makes a row
    international. Without it customs columns cannot be required, because
    whether they are needed at all depends on where the parcel is going *from*.
    """
    if Path(path).suffix.lower() in (".xlsx", ".xlsm"):
        return _parse_xlsx(path, from_country)
    return _parse_csv(path, from_country)


def revalidate(rows: list[BatchRow], from_country: Optional[str], carrier: Optional[str] = None) -> list[BatchRow]:
    """Re-run validation against a (possibly changed) sender country or carrier.

    The sender can be switched after a file is loaded, and that alone can turn
    every row international. Re-checking beats leaving a stale "5 valid, 0 with
    errors" on screen. The batch-level carrier is passed so carrier-specific
    checks (e.g. Royal Mail V3 reference length) fire in the preview.
    """
    return [_validate_row(r.line_number, dict(r.fields), from_country, carrier) for r in rows]


# Back-compat alias: the import entry point was CSV-only before .xlsx support.
parse_csv = parse_import


def _row_customs_info(f: dict, from_country: Optional[str], declaration: Optional[dict]) -> Optional[dict]:
    """The declaration for one row, or None when the row is domestic.

    One customs item, built from the row's own columns; the parcel weight is
    reused as the item weight (see CSV_COLUMNS). The declaration-level fields —
    contents type, signer, non-delivery option — come from the row where it
    fills them in, and otherwise from the Batch page.
    """
    if not is_international(from_country, f.get("to_country")):
        return None

    declaration = dict(declaration or {})
    for column, argument in DECLARATION_COLUMNS.items():
        if f.get(column):
            declaration[argument] = f[column]
    # build_customs_info takes this as a required argument and reports a blank
    # one itself; without the key the caller would see a TypeError instead.
    declaration.setdefault("customs_signer", "")
    quantity = f.get("customs_quantity") or "1"
    item = customs_item(
        description=f.get("customs_description", ""),
        quantity=int(parse_file_number(quantity)),
        # Decimal, not float: the declared value is money, and it is sent as
        # the exact text that was read (see customs_item).
        value=parse_file_number(f.get("customs_value") or "0"),
        # The CSV's weight column is already ounces, which is what a customs
        # item wants, so it passes through rather than being converted.
        weight_oz=float(parse_file_number(f["weight"])),
        origin_country=f.get("customs_origin_country") or (from_country or ""),
        currency=currency_for(from_country),
        hs_tariff_number=f.get("customs_hs_tariff", ""),
    )
    return build_customs_info([item], **declaration)


def _row_to_shipment_params(
    row: BatchRow,
    from_address_id: str,
    *,
    carrier: Optional[str] = None,
    service: Optional[str] = None,
    carrier_account_id: Optional[str] = None,
    delivery_confirmation: Optional[str] = None,
    insurance: Optional[str] = None,
    from_country: Optional[str] = None,
    declaration: Optional[dict] = None,
    resolve_carrier_account: bool = True,
) -> dict:
    f = row.fields
    # A predefined package carries fixed dimensions, so send its code alone and
    # omit length/width/height — the same rule as a single Create Shipment
    # (app/services/shipments.py). Otherwise send the parcel's own dimensions.
    parcel = {"weight": float(parse_file_number(f["weight"]))}
    if f.get("predefined_package"):
        # The .xlsx dropdown offers carrier-qualified labels ("Royal Mail —
        # LETTER"); EasyPost's predefined_package wants the bare code alone. A
        # bare code typed straight into a CSV passes through unchanged.
        parcel["predefined_package"] = package_code_from_choice(f["predefined_package"])
    else:
        parcel.update({
            "length": float(parse_file_number(f["length"])),
            "width": float(parse_file_number(f["width"])),
            "height": float(parse_file_number(f["height"])),
        })
    # THE reason a batch can be bought at all. Unlike a single shipment — where
    # the user picks a rate from the rates table and buys that rate id — a batch
    # is never rated: `batch.buy` takes no body and EasyPost selects nothing for
    # you. The carrier and service must be declared here, at creation time, or
    # every shipment fails at purchase with "A carrier and service must be
    # provided to purchase through a Batch."
    #
    # Per-row values override the batch-level defaults, so a single spreadsheet
    # can mix carriers (e.g. Royal Mail domestic + DHL eCS international).
    row_carrier = f.get("carrier", "").strip()
    row_service = f.get("service", "").strip()
    effective_carrier = row_carrier or carrier
    effective_service = row_service or service

    # Same printed-label format/size as a single shipment — label_size is only
    # honoured at creation time, so a batch has to carry it too. A signature
    # request rides along in the same options object.
    #
    # Live trap, 17 Dec 2026: when every row names its own carrier/service the
    # Batch page skips the ServicePicker, so SIGNATURE was never set. Royal Mail
    # then refused SignedFor / InternationalSigned at purchase with "does not
    # offer service … for this shipment". The picker already locks the checkbox
    # on for a *batch-level* signed service; a per-row signed service needs the
    # same option on that shipment only, so unsigned rows in the same file stay
    # unsigned.
    options = dict(preferred_label_options())
    if delivery_confirmation:
        options["delivery_confirmation"] = delivery_confirmation
    elif service_requires_signature(effective_service or ""):
        options["delivery_confirmation"] = "SIGNATURE"

    params = {
        "to_address": {
            "name": f.get("to_name") or None,
            "company": f.get("to_company") or None,
            "street1": f["to_street1"],
            "street2": f.get("to_street2") or None,
            "city": f["to_city"],
            # Optional: only some countries use one (STATE_REQUIRED_COUNTRIES).
            "state": f.get("to_state") or None,
            "zip": f["to_zip"],
            "country": f["to_country"],
            "phone": f.get("to_phone") or None,
            "email": f.get("to_email") or None,
        },
        "from_address": {"id": from_address_id},
        "parcel": parcel,
        "reference": f.get("reference") or None,
        "options": options,
    }

    if effective_carrier:
        params["carrier"] = effective_carrier
    if effective_service:
        params["service"] = effective_service
    # EasyPost batch-buy criteria: each shipment needs carrier, service, and
    # a carrier_accounts array with the single account for that service.
    # Naming carrier + service without that id is a purchase without rating.
    # Omitting the id lets EasyPost attach every account on the user, which
    # production then refuses ("Only one carrier_account_id can be supplied
    # when purchasing a shipment without rating") — live, 30 Dec 2026.
    # Resolve from the named carrier when the caller did not pass an id.
    account_id = carrier_account_id
    if (
        resolve_carrier_account
        and not account_id
        and effective_carrier
        and effective_service
    ):
        account_id = account_id_for_carrier(effective_carrier)
    if account_id:
        params["carrier_accounts"] = [account_id]
    if insurance:
        params["insurance"] = insurance

    # Only attachable at creation. A batch cannot be amended before purchase, so
    # a shipment that leaves here without a declaration can never acquire one —
    # it can only fail at the till.
    customs_info = _row_customs_info(f, from_country, declaration)
    if customs_info:
        params["customs_info"] = customs_info

    return params


def rate_representative_row(
    from_address_id: str,
    row: BatchRow,
    *,
    from_country: Optional[str] = None,
    declaration: Optional[dict] = None,
    delivery_confirmation: Optional[str] = None,
    insurance: Optional[str] = None,
):
    """Rate ONE row as an ordinary shipment, to find out what carriers quote.

    A batch is never rated, so the carrier and service have to be named before
    anything is priced — which means choosing them blind from a catalogue where
    Royal Mail alone publishes 243 services. Naming one the route does not
    support creates a batch that fails at purchase, and that failure is the
    expensive kind.

    A single shipment *is* rated, so this creates one from a real row and reads
    the answer. Deliberately built by the same `_row_to_shipment_params` the
    batch will use, minus the carrier and service: rating a differently-shaped
    payload would answer a question nobody asked. Creating a shipment costs
    nothing — only buying does — and an unbought shipment simply expires.

    Carrier and service are omitted on purpose. Naming them is what narrows
    EasyPost's reply to that one service instead of everything available.
    """
    params = _row_to_shipment_params(
        row,
        from_address_id,
        from_country=from_country,
        declaration=declaration,
        delivery_confirmation=delivery_confirmation,
        insurance=insurance,
    )
    client = client_manager.get_client()
    return client.shipment.create(**params)


def quoted_services(shipment) -> list[dict]:
    """Flatten a rated shipment into the carrier/service pairs it quoted.

    Only what the picker needs: which pairs exist, and what each costs so the
    list can show a price beside a name.
    """
    quotes = []
    for rate in getattr(shipment, "rates", None) or []:
        carrier = getattr(rate, "carrier", None)
        service = getattr(rate, "service", None)
        if not carrier or not service:
            continue
        quotes.append({
            "carrier": carrier,
            "service": service,
            "rate": getattr(rate, "rate", None),
            "currency": getattr(rate, "currency", None),
        })
    return quotes


def create_batch(
    from_address_id: str,
    rows: list[BatchRow],
    *,
    carrier: Optional[str] = None,
    service: Optional[str] = None,
    carrier_account_id: Optional[str] = None,
    delivery_confirmation: Optional[str] = None,
    insurance: Optional[str] = None,
    from_country: Optional[str] = None,
    declaration: Optional[dict] = None,
):
    """Create a batch. ``carrier`` and ``service`` are the batch-level defaults,
    overridden by per-row ``carrier``/``service`` columns in the spreadsheet.
    Every row must end up with a carrier and service — either its own or the
    batch default — or it fails at purchase.

    ``from_country`` and ``declaration`` carry the customs details for rows
    that cross a border. A declaration is required when any row is
    international; domestic rows ignore it."""
    valid_rows = [r for r in rows if r.is_valid]
    if not valid_rows:
        raise ValueError("No valid rows to submit.")

    # Fail before the API call, not after. Creating the batch and discovering
    # this at purchase is the failure being fixed.
    if any(is_international(from_country, r.fields.get("to_country")) for r in valid_rows):
        if not declaration:
            raise ValueError("missing_customs_declaration")

    # One accounts fetch for the whole file. list_carrier_accounts() is a
    # production-only endpoint; a test key returns None and the id is omitted,
    # which is what test-mode batch create has always done.
    accounts = list_carrier_accounts()
    if client_manager.is_production() and accounts is None:
        raise ValueError(
            "Could not list EasyPost carrier accounts. A production batch "
            "needs exactly one carrier account on each shipment."
        )

    resolved: dict[str, Optional[str]] = {}

    def _account_for_row(row: BatchRow) -> Optional[str]:
        row_carrier = (row.fields.get("carrier") or "").strip()
        effective = row_carrier or carrier
        # A caller-supplied id belongs to the batch-level carrier. A mixed
        # spreadsheet names its own carrier per row, so those rows look up
        # their own account rather than inheriting the batch default's.
        if (
            carrier_account_id
            and carrier
            and effective
            and carrier_matches(effective, carrier)
        ):
            return carrier_account_id
        if not effective:
            return None
        key = effective.casefold()
        if key not in resolved:
            resolved[key] = account_id_for_carrier(effective, accounts=accounts)
        return resolved[key]

    shipments = []
    for r in valid_rows:
        account_id = _account_for_row(r)
        params = _row_to_shipment_params(
            r,
            from_address_id,
            carrier=carrier,
            service=service,
            carrier_account_id=account_id,
            delivery_confirmation=delivery_confirmation,
            insurance=insurance,
            from_country=from_country,
            declaration=declaration,
            resolve_carrier_account=False,
        )
        if (
            client_manager.is_production()
            and params.get("carrier")
            and params.get("service")
            and not params.get("carrier_accounts")
        ):
            raise ValueError(
                "No EasyPost carrier account found for "
                f"{params['carrier']}. A production batch needs exactly one "
                "carrier account on each shipment."
            )
        shipments.append(params)
    client = client_manager.get_client()
    return client.batch.create(shipments=shipments)


def retrieve_batch(batch_id: str):
    client = client_manager.get_client()
    return client.batch.retrieve(batch_id)


def buy_batch(batch_id: str):
    client = client_manager.get_client()
    return client.batch.buy(batch_id)


def generate_batch_label(batch_id: str, file_format: str = "PDF"):
    client = client_manager.get_client()
    return client.batch.label(batch_id, file_format=file_format)


def _batch_state(batch) -> Optional[str]:
    return getattr(batch, "state", None) or getattr(batch, "status", None)


def batch_failure_messages(batch) -> list[str]:
    """Per-shipment failure messages carried inside a batch.

    Batch creation and purchase are asynchronous and never raise for a shipment
    that failed: the call returns normally and the batch reports the failure in
    each shipment's ``batch_status``/``batch_message``. A caller that only
    watches for exceptions therefore sees a batch that bought nothing and says
    nothing about why. This is where the explanation lives — for example
    "RoyalMailV3 does not offer service RoyalMail2ndClassSignedFor for this
    shipment", which is what a missing signature option produces.
    """
    messages: list[str] = []
    for shipment in getattr(batch, "shipments", None) or []:
        status = shipment.get("batch_status")
        if status not in ("creation_failed", "postage_purchase_failed"):
            continue
        message = shipment.get("batch_message") or status
        reference = shipment.get("reference") or shipment.get("id") or ""
        messages.append(f"{reference}: {message}" if reference else str(message))
    # One repeated cause across 200 shipments should read as one line, not 200.
    seen: set[str] = set()
    unique: list[str] = []
    for message in messages:
        body = message.split(": ", 1)[-1]
        if body in seen:
            continue
        seen.add(body)
        unique.append(message)
    return unique


def bought_shipment_ids(batch) -> list[str]:
    """Ids of the shipments in this batch that actually bought postage."""
    return [
        shipment.get("id")
        for shipment in getattr(batch, "shipments", None) or []
        if shipment.get("id") and shipment.get("tracking_code")
    ]


# A stub's batch_status from the moment `batch.buy` accepts it until its label is
# bought or refused. Before purchase the stubs say "created" instead.
PURCHASE_QUEUED_STATUS = "queued_for_purchase"


def purchase_in_progress(batch) -> bool:
    """Whether EasyPost is still buying labels for this batch.

    Read from the shipment stubs, because the batch's own state does not say.
    Verified live in test mode: `batch.buy` answers ``state: created`` with every
    stub queued and no tracking code, the stubs then turn ``postage_purchased``
    one at a time, and the batch still says ``created`` until the last one has
    settled. Going by the state alone, a purchase looks finished before it has
    bought a single label — which is how every batch purchase went unrecorded.
    """
    if _batch_state(batch) == "purchasing":
        return True
    return any(
        shipment.get("batch_status") == PURCHASE_QUEUED_STATUS
        for shipment in getattr(batch, "shipments", None) or []
    )


def _retrieve_shipments(shipment_ids) -> list:
    client = client_manager.get_client()
    shipments = []
    for shipment_id in shipment_ids:
        try:
            shipments.append(client.shipment.retrieve(shipment_id))
        except Exception:
            logger.exception("Could not retrieve batch shipment %s", shipment_id)
    return shipments


def unrecorded_shipment_ids(batch) -> list[str]:
    """Bought shipments in this batch that are not yet in the local History.

    What makes recording idempotent at the price of one local query. The rows
    themselves are upserts and would never duplicate, but each label costs a
    request to retrieve, and a batch is handed back on every poll, refresh and
    pushed event: without this a 200-label batch would be fetched again each
    time."""
    bought = bought_shipment_ids(batch)
    if not bought:
        return []
    placeholders = ", ".join("?" for _ in bought)
    with db_cursor() as cur:
        cur.execute(f"SELECT id FROM shipments WHERE id IN ({placeholders})", bought)
        recorded = {row["id"] for row in cur.fetchall()}
    return [shipment_id for shipment_id in bought if shipment_id not in recorded]


def full_shipments(batch) -> list:
    """Retrieve each bought shipment in full.

    The shipments embedded in a batch are **stubs**. Verified against a real
    purchased batch, each one carries only ``id``, ``reference``,
    ``tracking_code``, ``batch_status`` and ``batch_message`` — no
    ``postage_label``, no ``tracker``, no ``carrier``. Anything that needs a
    label URL or a tracker has to fetch the shipment itself, which is what this
    does. One request per shipment, so callers should treat it as a network
    operation and keep it off the UI thread.
    """
    return _retrieve_shipments(bought_shipment_ids(batch))


def batch_label_urls(batch) -> list[str]:
    """Per-shipment label URLs for a bought batch, for the print sheet.

    Reads them off fully retrieved shipments rather than the batch's own stub
    entries, which carry no ``postage_label`` at all — checking the stubs
    returned nothing every time, leaving the print-sheet export permanently
    disabled after a batch purchase.
    """
    urls = []
    for shipment in full_shipments(batch):
        label = getattr(shipment, "postage_label", None)
        url = getattr(label, "label_url", None) if label else None
        if url:
            urls.append(url)
    return urls


def record_batch_shipments(batch, *, track: bool = True) -> tuple[int, int]:
    """Copy a bought batch's shipments into the local History and Tracking.

    Returns ``(shipments_recorded, trackers_recorded)``.

    History recording is unconditional and is the point of this function: a
    batch purchase used to write only the ``batches`` row and its trackers, so
    the shipments it bought never reached the ``shipments`` table that the
    History view reads. Labels bought in bulk were therefore invisible there —
    they could not be listed, re-opened, or ticked for a combined print sheet,
    even though History already supports multi-select. Recording them here is
    what makes a batch behave like any other purchase.

    ``track`` follows the user's auto-track choice and governs only the
    tracker copy.

    Buying a label always creates a tracker on EasyPost's side — that is not
    optional and there is no way to opt out of carrier tracking. What is
    optional, and what this does, is copying those trackers into the app's own
    Tracking page so a batch does not vanish the moment it is bought. Returns
    the number recorded.

    The tracker is taken from the retrieved shipment rather than created afresh
    from the tracking code. Creating one is both redundant — buying the label
    already made it — and rejected outright in test mode, where EasyPost accepts
    only its own EZ-prefixed test tracking numbers.

    Best effort by design: the labels are already paid for, so a local
    bookkeeping failure must never be reported as a failed purchase.

    Safe to call as often as a batch is seen. Only labels bought and not yet in
    History are fetched and written (see unrecorded_shipment_ids), so partial
    purchases record their bought labels as they appear and a label is recorded
    once however many times the batch is handed back. Once nothing is queued and
    nothing is left unrecorded, the batch is marked done so the start-up
    backfill stops looking at it.
    """
    from app.services.shipments import save_shipment_locally
    from app.services.tracking import save_tracker_locally

    shipments_recorded = 0
    trackers_recorded = 0
    # One pass over the retrieved shipments: each is a request, so History and
    # Tracking must not each fetch their own copy.
    for shipment in _retrieve_shipments(unrecorded_shipment_ids(batch)):
        try:
            save_shipment_locally(shipment)
            shipments_recorded += 1
        except Exception:
            logger.exception("Could not record batch shipment %s", shipment.id)
        if not track:
            continue
        tracker = getattr(shipment, "tracker", None)
        if tracker is None:
            continue
        try:
            save_tracker_locally(tracker)
            trackers_recorded += 1
        except Exception:
            logger.exception("Could not record tracker for shipment %s", shipment.id)

    # A shipment whose retrieval or save failed above is still unrecorded, and
    # leaving the batch open is what gives it another try.
    if not purchase_in_progress(batch) and not unrecorded_shipment_ids(batch):
        with db_cursor() as cur:
            cur.execute("UPDATE batches SET shipments_recorded = 1 WHERE id = ?", (batch.id,))
    return shipments_recorded, trackers_recorded


def backfill_batch_shipments(*, skip_batch_id: Optional[str] = None) -> int:
    """Record the labels of batches an earlier session bought but never recorded.

    Until recording waited for a purchase to settle, no batch purchase reached
    History at all, and a purchase can still be cut short by closing the app
    while labels are queued. Every saved batch in the active mode not yet marked
    recorded is retrieved and handed to record_batch_shipments, which records
    what has been bought and marks the batch done once it has settled — so each
    batch costs requests until then, and nothing after.

    ``skip_batch_id`` is the batch the Batch page is already following; its own
    polling records it, and a second recorder would only fetch the same labels.

    The auto-track choice saved with the batch is honoured. Batches saved before
    it was kept fall back to the picker's default, which is to track.

    Returns the number of shipments recorded. Best effort per batch: one that
    cannot be retrieved is left for the next time and does not stop the rest.
    """
    mode = client_manager.active_mode
    with db_cursor() as cur:
        cur.execute(
            "SELECT id, auto_track FROM batches"
            " WHERE mode = ? AND shipments_recorded = 0 ORDER BY created_at",
            (mode,),
        )
        pending = [(row["id"], row["auto_track"]) for row in cur.fetchall()]

    recorded = 0
    for batch_id, auto_track in pending:
        if batch_id == skip_batch_id:
            continue
        try:
            batch = retrieve_batch(batch_id)
            save_batch_locally(batch)
            track = True if auto_track is None else bool(auto_track)
            recorded += record_batch_shipments(batch, track=track)[0]
        except Exception:
            logger.exception("Could not backfill the shipments of batch %s", batch_id)
    return recorded


def save_batch_locally(batch, source_csv: str = "", *, auto_track: Optional[bool] = None) -> None:
    mode = client_manager.active_mode
    with db_cursor() as cur:
        # A purchase under way reopens the batch for the backfill. A batch can be
        # marked done before it is bought (a sweep that saw it merely created),
        # and closing the app while its labels are queued must still leave them
        # to be recorded at the next launch.
        cur.execute(
            """
            INSERT INTO batches (id, mode, status, num_shipments, source_csv, auto_track)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                status=excluded.status, num_shipments=excluded.num_shipments,
                auto_track=COALESCE(excluded.auto_track, batches.auto_track),
                shipments_recorded=CASE WHEN ? THEN 0 ELSE batches.shipments_recorded END
            """,
            (
                batch.id,
                mode,
                _batch_state(batch),
                getattr(batch, "num_shipments", None),
                source_csv or None,
                None if auto_track is None else int(auto_track),
                int(purchase_in_progress(batch)),
            ),
        )


@dataclass
class BatchRecord:
    id: str
    mode: str
    status: Optional[str]
    num_shipments: Optional[int]
    source_csv: Optional[str]


_BATCH_FIELDS = [f for f in BatchRecord.__dataclass_fields__]


def list_batches() -> list[BatchRecord]:
    mode = client_manager.active_mode
    with db_cursor() as cur:
        cur.execute(
            "SELECT * FROM batches WHERE mode = ? ORDER BY created_at DESC", (mode,)
        )
        rows = cur.fetchall()
    return [BatchRecord(**{k: row[k] for k in _BATCH_FIELDS}) for row in rows]
