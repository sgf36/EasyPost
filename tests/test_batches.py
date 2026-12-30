from unittest.mock import Mock, patch

from openpyxl import load_workbook

from app.services.batches import (
    CSV_COLUMNS,
    _validate_row,
    _row_to_shipment_params,
    carrier_code_from_choice,
    parse_csv,
    parse_import,
    revalidate,
    write_csv_template,
    write_xlsx_template,
)

# Preview errors are user-facing sentences translated into fifty languages
# ("to_state is required"), not bare column names. Assert that the offending
# column is named, which is the behaviour that matters, rather than pinning the
# English wording — pinning it would make every future rewording a test failure
# and tell us nothing about whether the user can find the column.
CSV_COLUMN_NAMES = set(CSV_COLUMNS)


def _flagged(row) -> set[str]:
    return {col for col in CSV_COLUMN_NAMES if any(col in e for e in row.errors)}


def test_template_round_trips_as_valid(tmp_path):
    path = tmp_path / "template.csv"
    write_csv_template(str(path))

    rows = parse_csv(str(path))

    assert len(rows) == 1
    assert rows[0].is_valid
    assert rows[0].fields["to_city"] == "Boston"


def test_missing_required_column_raises(tmp_path):
    path = tmp_path / "bad.csv"
    path.write_text("to_street1,to_city\n123 Main St,Boston\n", encoding="utf-8")

    try:
        parse_csv(str(path))
        assert False, "expected ValueError for missing required columns"
    except ValueError as exc:
        assert "missing required columns" in str(exc).lower()


def test_non_numeric_dimension_is_flagged(tmp_path):
    path = tmp_path / "rows.csv"
    header = ",".join(CSV_COLUMNS)
    # length "ten" is non-numeric; trailing empty package + reference columns.
    row = "Jane,,123 Main St,,Boston,MA,02110,US,,,ten,6,4,16,,"
    path.write_text(f"{header}\n{row}\n", encoding="utf-8")

    rows = parse_csv(str(path))

    assert len(rows) == 1
    assert not rows[0].is_valid
    assert any("length" in e for e in rows[0].errors)


def test_predefined_package_makes_dimensions_optional(tmp_path):
    """A row that names a carrier package needs no length/width/height."""
    path = tmp_path / "predef.csv"
    header = ",".join(CSV_COLUMNS)
    # No dimensions at all, but predefined_package = FlatRateEnvelope.
    row = "Jane,,123 Main St,,Boston,MA,02110,US,,,,,,16,FlatRateEnvelope,ref-1"
    path.write_text(f"{header}\n{row}\n", encoding="utf-8")

    rows = parse_csv(str(path))

    assert len(rows) == 1
    assert rows[0].is_valid, rows[0].errors
    assert rows[0].fields["predefined_package"] == "FlatRateEnvelope"


def test_row_without_package_still_requires_dimensions(tmp_path):
    path = tmp_path / "nopredef.csv"
    header = ",".join(CSV_COLUMNS)
    row = "Jane,,123 Main St,,Boston,MA,02110,US,,,,,,16,,ref-1"  # no dims, no package
    path.write_text(f"{header}\n{row}\n", encoding="utf-8")

    rows = parse_csv(str(path))

    assert not rows[0].is_valid
    assert {"length", "width", "height"}.issubset(_flagged(rows[0]))


def test_predefined_package_param_omits_dimensions():
    """The parcel sent to EasyPost carries the code alone, not dimensions."""
    from app.services.batches import BatchRow

    row = BatchRow(
        line_number=2,
        fields={
            "to_street1": "123 Main St", "to_city": "Boston", "to_state": "MA",
            "to_zip": "02110", "to_country": "US", "weight": "16",
            "predefined_package": "FlatRateEnvelope",
        },
        errors=[],
    )
    params = _row_to_shipment_params(row, "adr_123")
    assert params["parcel"] == {"weight": 16.0, "predefined_package": "FlatRateEnvelope"}
    assert "length" not in params["parcel"]


def _gb_row(**over):
    from app.services.batches import BatchRow

    fields = {
        "to_street1": "10 Downing St", "to_city": "London", "to_state": "",
        "to_zip": "SW1A 2AA", "to_country": "GB", "weight": "3.5",
        "predefined_package": "LETTER",
    }
    fields.update(over)
    return BatchRow(line_number=2, fields=fields, errors=[])


def test_gb_row_without_state_is_valid(tmp_path):
    """EasyPost's own documented GB example carries no `state`; requiring one
    rejected valid UK rows outright."""
    path = tmp_path / "gb.csv"
    header = ",".join(CSV_COLUMNS)
    row = "Jane,,10 Downing St,,London,,SW1A 2AA,GB,,,,,,3.5,LETTER,ref-gb"
    path.write_text(f"{header}\n{row}\n", encoding="utf-8")

    rows = parse_csv(str(path))

    assert len(rows) == 1
    assert rows[0].is_valid, rows[0].errors


def test_us_row_still_requires_state(tmp_path):
    path = tmp_path / "us.csv"
    header = ",".join(CSV_COLUMNS)
    row = "Jane,,123 Main St,,Boston,,02110,US,,,,,,16,,ref-us"
    path.write_text(f"{header}\n{row}\n", encoding="utf-8")

    rows = parse_csv(str(path))

    assert not rows[0].is_valid
    assert "to_state" in _flagged(rows[0])


def test_carrier_and_service_are_top_level_not_in_options():
    """Batch buy fails without these: EasyPost never rates batch shipments and
    `batch.buy` takes no body, so the service must be declared at create time."""
    params = _row_to_shipment_params(
        _gb_row(), "adr_uk",
        carrier="RoyalMailV3", service="RoyalMail2ndClassSignedFor",
        carrier_account_id="ca_test", delivery_confirmation="SIGNATURE",
        insurance="20.00",
    )
    assert params["carrier"] == "RoyalMailV3"
    assert params["service"] == "RoyalMail2ndClassSignedFor"
    assert params["carrier_accounts"] == ["ca_test"]
    assert params["insurance"] == "20.00"
    # Signature belongs in options; carrier/service must NOT be nested there.
    assert params["options"]["delivery_confirmation"] == "SIGNATURE"
    assert "carrier" not in params["options"]
    assert "service" not in params["options"]


def test_unrated_batch_row_fills_one_carrier_account_id():
    """Live 30 Dec 2026: omitting carrier_accounts made EasyPost attach every
    account on the user, then refuse create with 'Only one carrier_account_id
    can be supplied when purchasing a shipment without rating.'"""
    with patch(
        "app.services.batches.account_id_for_carrier",
        return_value="ca_royalmailv3",
    ):
        params = _row_to_shipment_params(
            _gb_row(), "adr_uk",
            carrier="RoyalMailV3", service="RoyalMail2ndClass",
        )
    assert params["carrier_accounts"] == ["ca_royalmailv3"]


def test_explicit_carrier_account_id_is_not_replaced_by_lookup():
    with patch(
        "app.services.batches.account_id_for_carrier",
        return_value="ca_other",
    ) as lookup:
        params = _row_to_shipment_params(
            _gb_row(), "adr_uk",
            carrier="RoyalMailV3", service="RoyalMail2ndClass",
            carrier_account_id="ca_explicit",
        )
    assert params["carrier_accounts"] == ["ca_explicit"]
    lookup.assert_not_called()


def test_unrated_batch_omits_carrier_accounts_when_lookup_unknown():
    """Test keys cannot list accounts. Omit rather than guess, same as before."""
    with patch("app.services.batches.account_id_for_carrier", return_value=None):
        params = _row_to_shipment_params(
            _gb_row(), "adr_uk",
            carrier="RoyalMailV3", service="RoyalMail2ndClass",
        )
    assert "carrier_accounts" not in params


def test_create_batch_pins_one_account_per_row_carrier():
    """A mixed file must not stamp one batch-level account onto every row."""
    from app.services.batches import create_batch
    from app.services.carriers import CarrierAccountRef

    rm = _gb_row(carrier="RoyalMailV3", service="RoyalMail2ndClass")
    dhl = _gb_row(
        carrier="DHLExpress", service="ExpressWorldwide",
        to_city="Augsburg", to_zip="86150", to_country="DE",
        customs_description="Cards", customs_value="5.00",
        customs_origin_country="GB",
    )
    client = Mock()
    client.batch.create.return_value = Mock(id="batch_1")
    accounts = [
        CarrierAccountRef(id="ca_rm", type="RoyalMailV3Account", readable="Royal Mail V3"),
        CarrierAccountRef(id="ca_dhl", type="DhlExpressAccount", readable="DHL Express"),
    ]
    with patch("app.services.batches.client_manager") as manager, \
            patch("app.services.batches.list_carrier_accounts", return_value=accounts), \
            patch("app.services.batches.account_id_for_carrier", side_effect=lambda carrier, accounts=None: {
                "royalmailv3": "ca_rm", "dhlexpress": "ca_dhl",
            }.get(carrier.casefold())):
        manager.get_client.return_value = client
        manager.is_production.return_value = True
        create_batch(
            "adr_uk", [rm, dhl],
            from_country="GB",
            declaration={"customs_signer": "S Fields", "contents_type": "merchandise"},
        )
    sent = client.batch.create.call_args.kwargs["shipments"]
    assert sent[0]["carrier_accounts"] == ["ca_rm"]
    assert sent[1]["carrier_accounts"] == ["ca_dhl"]


def test_create_batch_fails_in_production_when_account_unresolved():
    from app.services.batches import create_batch

    row = _gb_row(carrier="RoyalMailV3", service="RoyalMail2ndClass")
    with patch("app.services.batches.client_manager") as manager, \
            patch("app.services.batches.list_carrier_accounts", return_value=[]), \
            patch("app.services.batches.account_id_for_carrier", return_value=None):
        manager.is_production.return_value = True
        try:
            create_batch("adr_uk", [row], carrier="RoyalMailV3", service="RoyalMail2ndClass")
            assert False, "expected ValueError when production cannot pin an account"
        except ValueError as exc:
            assert "carrier account" in str(exc).lower()
    manager.get_client.assert_not_called()


def test_absent_carrier_service_are_omitted_not_null():
    params = _row_to_shipment_params(_gb_row(), "adr_uk")
    for key in ("carrier", "service", "carrier_accounts", "insurance"):
        assert key not in params
    assert "delivery_confirmation" not in params["options"]


def test_blank_state_is_sent_as_none():
    params = _row_to_shipment_params(_gb_row(), "adr_uk")
    assert params["to_address"]["state"] is None


def test_carrier_qualified_package_reduces_to_bare_code():
    """A dropdown choice like "Royal Mail — LETTER" is sent to EasyPost as the
    bare code "LETTER", not the whole carrier-qualified label."""
    from app.services.batches import BatchRow

    row = BatchRow(
        line_number=2,
        fields={
            "to_street1": "10 Downing St", "to_city": "London", "to_state": "",
            "to_zip": "SW1A 2AA", "to_country": "GB", "weight": "3.5",
            "predefined_package": "Royal Mail — LETTER",
        },
        errors=[],
    )
    params = _row_to_shipment_params(row, "adr_uk")
    assert params["parcel"]["predefined_package"] == "LETTER"


def test_xlsx_template_has_package_dependent_dropdown(tmp_path):
    path = tmp_path / "template.xlsx"
    pkg_ref = [("USPS", "FlatRateEnvelope"), ("USPS", "SmallFlatRateBox"), ("FedEx", "FedExEnvelope")]
    write_xlsx_template(str(path), package_ref=pkg_ref)

    rows = parse_import(str(path))
    assert len(rows) == 1
    assert rows[0].is_valid
    assert rows[0].fields["to_city"] == "Boston"

    wb = load_workbook(str(path))
    ws = wb["Recipients"]
    pkg_dvs = [
        dv for dv in ws.data_validations.dataValidation if "pkg_" in dv.formula1
    ]
    assert len(pkg_dvs) == 1
    assert pkg_dvs[0].errorStyle == "warning"
    assert "PackagesByCarrier" in wb.sheetnames
    pkg_ws = wb["PackagesByCarrier"]
    assert pkg_ws.sheet_state == "hidden"


def test_xlsx_template_without_package_ref_has_no_package_dropdown(tmp_path):
    """No carrier catalogue (offline, empty cache) leaves the package column as
    free text. The country lists are built in and stay regardless."""
    path = tmp_path / "template.xlsx"
    write_xlsx_template(str(path))

    wb = load_workbook(str(path))
    ws = wb["Recipients"]
    assert "PackagesByCarrier" not in wb.sheetnames
    assert "Countries" in wb.sheetnames
    rows = parse_import(str(path))
    assert len(rows) == 1 and rows[0].is_valid


# ---------------------------------------------------------------------------
# Carrier / service per-row validation
# ---------------------------------------------------------------------------


def test_carrier_code_from_choice_strips_label():
    assert carrier_code_from_choice("RoyalMailV3 — Royal Mail V3") == "RoyalMailV3"
    assert carrier_code_from_choice("FedEx") == "FedEx"
    assert carrier_code_from_choice("") == ""


def test_carrier_without_service_is_flagged(tmp_path):
    path = tmp_path / "half.csv"
    header = ",".join(CSV_COLUMNS)
    row = "Jane,,123 Main St,,Boston,MA,02110,US,,,10,6,4,16,,ref-1,,,,,,SomeCarrier,"
    path.write_text(f"{header}\n{row}\n", encoding="utf-8")

    rows = parse_csv(str(path))

    assert not rows[0].is_valid
    assert "service" in _flagged(rows[0])


def test_service_without_carrier_is_flagged(tmp_path):
    path = tmp_path / "half2.csv"
    header = ",".join(CSV_COLUMNS)
    row = "Jane,,123 Main St,,Boston,MA,02110,US,,,10,6,4,16,,ref-1,,,,,,,SomeService"
    path.write_text(f"{header}\n{row}\n", encoding="utf-8")

    rows = parse_csv(str(path))

    assert not rows[0].is_valid
    assert "carrier" in _flagged(rows[0])


def test_both_carrier_and_service_no_error_when_empty(tmp_path):
    """Rows without per-row carrier/service are valid (batch-level applies)."""
    path = tmp_path / "none.csv"
    header = ",".join(CSV_COLUMNS)
    row = "Jane,,123 Main St,,Boston,MA,02110,US,,,10,6,4,16,,ref-1"
    path.write_text(f"{header}\n{row}\n", encoding="utf-8")

    rows = parse_csv(str(path))

    assert rows[0].is_valid


def test_per_row_carrier_service_passes_to_shipment_params():
    from app.services.batches import BatchRow

    row = BatchRow(
        line_number=2,
        fields={
            "to_street1": "10 Downing St", "to_city": "London", "to_state": "",
            "to_zip": "SW1A 2AA", "to_country": "GB", "weight": "3.5",
            "predefined_package": "LETTER",
            "carrier": "RoyalMailV3", "service": "RoyalMail2ndClassSignedFor",
        },
        errors=[],
    )
    params = _row_to_shipment_params(row, "adr_uk")
    assert params["carrier"] == "RoyalMailV3"
    assert params["service"] == "RoyalMail2ndClassSignedFor"
    # Skip-picker trap: a per-row SignedFor service must still carry SIGNATURE
    # even though the batch ServicePicker never ran.
    assert params["options"]["delivery_confirmation"] == "SIGNATURE"


def test_per_row_unsigned_service_does_not_set_signature():
    params = _row_to_shipment_params(
        _gb_row(carrier="RoyalMailV3", service="RoyalMail2ndClass"),
        "adr_uk",
    )
    assert params["carrier"] == "RoyalMailV3"
    assert params["service"] == "RoyalMail2ndClass"
    assert "delivery_confirmation" not in params["options"]


def test_per_row_international_signed_sets_signature():
    params = _row_to_shipment_params(
        _gb_row(
            to_city="Augsburg", to_zip="86150", to_country="DE",
            carrier="RoyalMailV3", service="InternationalSignedOnAccount",
        ),
        "adr_uk",
    )
    assert params["service"] == "InternationalSignedOnAccount"
    assert params["options"]["delivery_confirmation"] == "SIGNATURE"


def test_picker_delivery_confirmation_is_kept_on_unsigned_row():
    """A batch-level checkbox still wins over the per-row heuristic."""
    params = _row_to_shipment_params(
        _gb_row(carrier="RoyalMailV3", service="RoyalMail2ndClass"),
        "adr_uk",
        delivery_confirmation="ADULT_SIGNATURE",
    )
    assert params["options"]["delivery_confirmation"] == "ADULT_SIGNATURE"


def test_per_row_carrier_service_overrides_batch_level():
    from app.services.batches import BatchRow

    row = BatchRow(
        line_number=2,
        fields={
            "to_street1": "10 Downing St", "to_city": "London", "to_state": "",
            "to_zip": "SW1A 2AA", "to_country": "GB", "weight": "3.5",
            "predefined_package": "LETTER",
            "carrier": "DHLExpress", "service": "ExpressWorldwide",
        },
        errors=[],
    )
    params = _row_to_shipment_params(
        row, "adr_uk", carrier="RoyalMailV3", service="RoyalMail1stClass",
    )
    assert params["carrier"] == "DHLExpress"
    assert params["service"] == "ExpressWorldwide"


def test_xlsx_template_has_carrier_dropdown(tmp_path):
    path = tmp_path / "template.xlsx"
    carriers = ["RoyalMailV3 — Royal Mail V3", "FedEx — FedEx"]
    write_xlsx_template(str(path), carrier_dropdown=carriers)

    wb = load_workbook(str(path))
    carrier_dvs = [
        dv for dv in wb["Recipients"].data_validations.dataValidation
        if "Carriers" in dv.formula1
    ]
    assert len(carrier_dvs) == 1
    opts = wb["Carriers"]
    assert opts.sheet_state == "hidden"
    listed = [row[0].value for row in opts.iter_rows(min_row=2)]
    assert listed == carriers


def test_xlsx_template_has_service_dependent_dropdown(tmp_path):
    path = tmp_path / "template.xlsx"
    ref = [
        ("RoyalMailV3", "RoyalMail1stClass", "1st Class"),
        ("RoyalMailV3", "RoyalMail2ndClass", "2nd Class"),
        ("FedEx", "FedExGround", "Ground"),
    ]
    write_xlsx_template(str(path), service_ref=ref)

    wb = load_workbook(str(path))
    ws = wb["Recipients"]
    svc_dvs = [
        dv for dv in ws.data_validations.dataValidation if "svc_" in dv.formula1
    ]
    assert len(svc_dvs) == 1
    assert svc_dvs[0].errorStyle == "warning"
    assert "ServicesByCarrier" in wb.sheetnames
    svc_ws = wb["ServicesByCarrier"]
    assert svc_ws.sheet_state == "hidden"
    assert "Service Reference" in wb.sheetnames


def test_xlsx_template_has_service_reference_sheet(tmp_path):
    path = tmp_path / "template.xlsx"
    ref = [
        ("RoyalMailV3", "RoyalMail1stClass", "1st Class"),
        ("RoyalMailV3", "RoyalMail2ndClass", "2nd Class"),
    ]
    write_xlsx_template(str(path), service_ref=ref)

    wb = load_workbook(str(path))
    assert "Service Reference" in wb.sheetnames
    ref_ws = wb["Service Reference"]
    rows = list(ref_ws.iter_rows(min_row=2, values_only=True))
    assert rows[0] == ("RoyalMailV3", "RoyalMail1stClass", "1st Class")
    assert rows[1] == ("RoyalMailV3", "RoyalMail2ndClass", "2nd Class")


# ---------------------------------------------------------------------------
# INDIRECT formula sanitization for hyphenated carrier codes
# ---------------------------------------------------------------------------


def test_xlsx_indirect_resolves_hyphenated_carrier(tmp_path):
    """A carrier code with a hyphen (e.g. spee-dee) must resolve through
    INDIRECT the same way the named range sanitizes it (hyphen → underscore)."""
    path = tmp_path / "template.xlsx"
    pkg_ref = [("spee-dee", "SpeeDeeParcel"), ("spee-dee", "SpeeDeeEnvelope")]
    write_xlsx_template(str(path), package_ref=pkg_ref)

    wb = load_workbook(str(path))
    # Named range should use underscore, not hyphen
    defined = {dn.name for dn in wb.defined_names.values()}
    assert "pkg_spee_dee" in defined
    assert "pkg_spee-dee" not in defined
    # INDIRECT formula should include SUBSTITUTE calls
    ws = wb["Recipients"]
    pkg_dvs = [
        dv for dv in ws.data_validations.dataValidation if "pkg_" in dv.formula1
    ]
    assert len(pkg_dvs) == 1
    assert "SUBSTITUTE" in pkg_dvs[0].formula1


# ---------------------------------------------------------------------------
# Royal Mail V3 reference length validation
# ---------------------------------------------------------------------------


def _valid_row_fields(**overrides):
    fields = {
        "to_street1": "10 Downing St", "to_city": "London", "to_state": "",
        "to_zip": "SW1A 2AA", "to_country": "GB", "weight": "3.5",
        "predefined_package": "LETTER",
    }
    fields.update(overrides)
    return fields


def test_royalmail_reference_over_30_chars_row_carrier():
    """A per-row Royal Mail V3 carrier with a >30 char reference is flagged."""
    fields = _valid_row_fields(
        carrier="RoyalMailV3", service="RoyalMail1stClass",
        reference="A" * 31,
    )
    row = _validate_row(2, fields)
    assert not row.is_valid
    assert any("reference" in e for e in row.errors)


def test_royalmail_reference_at_30_chars_is_valid():
    fields = _valid_row_fields(
        carrier="RoyalMailV3", service="RoyalMail1stClass",
        reference="A" * 30,
    )
    row = _validate_row(2, fields)
    assert not any("reference" in e for e in row.errors)


def test_royalmail_reference_check_batch_level_carrier():
    """The batch-level carrier (not in the row) triggers the reference check."""
    fields = _valid_row_fields(reference="A" * 31)
    row = _validate_row(2, fields, carrier="RoyalMailV3")
    assert any("reference" in e for e in row.errors)


def test_non_royalmail_long_reference_is_allowed():
    """Other carriers have no 30-character reference limit."""
    fields = _valid_row_fields(
        carrier="FedEx", service="FedExGround",
        reference="A" * 50,
    )
    row = _validate_row(2, fields)
    assert not any("reference" in e for e in row.errors)


def test_royalmail_reference_case_insensitive():
    """The carrier check is case-insensitive."""
    fields = _valid_row_fields(
        carrier="royalmailv3", service="RoyalMail1stClass",
        reference="A" * 31,
    )
    row = _validate_row(2, fields)
    assert any("reference" in e for e in row.errors)


def test_revalidate_passes_carrier_for_reference_check():
    """revalidate with a batch-level carrier catches long references."""
    from app.services.batches import BatchRow
    rows = [BatchRow(line_number=2, fields=_valid_row_fields(reference="A" * 31), errors=[])]
    result = revalidate(rows, from_country="GB", carrier="RoyalMailV3")
    assert any("reference" in e for e in result[0].errors)
