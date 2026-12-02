"""An international batch must carry a customs declaration.

The failure this pins: a GB sender importing five US recipients got "5 rows
loaded — 5 valid, 0 with errors", created the batch against a live account, and
only then saw every label fail with the carrier's wording —

    At least one item per package must be provided.

Nothing said "customs". The rows had passed validation, the batch existed, and
a batch cannot be amended, so the only way out was to start again. The cause was
structural: `customs_info` was assembled inside CreateShipmentView, so the batch
path had no access to it and no test asserted it should.
"""

import pytest

from app.services.batches import (
    CSV_COLUMNS,
    _row_to_shipment_params,
    _validate_row,
    create_batch,
    parse_import,
    revalidate,
    write_csv_template,
)

DECLARATION = {"customs_signer": "S Fields", "contents_type": "merchandise"}


def _flagged(row) -> set[str]:
    """Which columns a row's errors name.

    Preview errors are translated sentences ("customs_value is required"), not
    bare column names, so assert the column is named rather than pinning the
    English wording.
    """
    return {col for col in CSV_COLUMNS if any(col in e for e in row.errors)}


def _row(**overrides):
    fields = {
        "to_name": "Karen Fields", "to_street1": "1 Sunset Blvd",
        "to_city": "Los Angeles", "to_state": "CA", "to_zip": "90001",
        "to_country": "US", "weight": "3.5", "predefined_package": "Letter",
    }
    fields.update(overrides)
    return fields


def _customs_row(**overrides):
    customs = {
        "customs_description": "Cotton t-shirt",
        "customs_quantity": "2",
        "customs_value": "12.50",
        "customs_hs_tariff": "610910",
    }
    customs.update(overrides)
    return _row(**customs)


def test_template_carries_the_customs_columns():
    for column in ("customs_description", "customs_value", "customs_origin_country"):
        assert column in CSV_COLUMNS


def test_template_still_round_trips(tmp_path):
    path = tmp_path / "t.csv"
    write_csv_template(str(path))
    rows = parse_import(str(path), from_country="GB")
    assert rows[0].is_valid, rows[0].errors


def test_domestic_row_needs_no_customs():
    row = _validate_row(2, _row(), from_country="US")
    assert row.is_valid, row.errors


def test_international_row_without_customs_is_rejected():
    row = _validate_row(2, _row(), from_country="GB")
    assert not row.is_valid
    assert "customs_description" in _flagged(row)
    assert "customs_value" in _flagged(row)


def test_international_row_with_customs_is_accepted():
    row = _validate_row(2, _customs_row(), from_country="GB")
    assert row.is_valid, row.errors


def test_unknown_sender_country_does_not_demand_customs():
    """A file can be parsed before a sender is chosen; guessing would demand a
    declaration for a domestic parcel."""
    row = _validate_row(2, _row(), from_country=None)
    assert row.is_valid, row.errors


def test_switching_sender_country_revalidates():
    rows = [_validate_row(2, _row(), from_country="US")]
    assert rows[0].is_valid
    again = revalidate(rows, from_country="GB")
    assert not again[0].is_valid
    assert "customs_description" in _flagged(again[0])


def test_domestic_shipment_carries_no_customs_info():
    params = _row_to_shipment_params(
        _validate_row(2, _row(), from_country="US"), "adr_1",
        from_country="US", declaration=DECLARATION,
    )
    assert "customs_info" not in params


def test_international_shipment_carries_a_full_declaration():
    params = _row_to_shipment_params(
        _validate_row(2, _customs_row(), from_country="GB"), "adr_1",
        from_country="GB", declaration=DECLARATION,
    )
    info = params["customs_info"]
    assert info["customs_certify"] is True
    assert info["customs_signer"] == "S Fields"
    assert info["contents_type"] == "merchandise"
    assert info["non_delivery_option"] == "return"
    assert info["eel_pfc"]                      # some carriers reject a label without one

    item, = info["customs_items"]
    assert item["description"] == "Cotton t-shirt"
    assert item["quantity"] == 2
    # Text, not a float: money reaches the payload exactly as it was read.
    # EasyPost accepts the string form (checked live in test mode).
    assert item["value"] == "12.50"
    assert item["hs_tariff_number"] == "610910"
    # The parcel weight doubles as the item weight, already in ounces.
    assert item["weight"] == 3.5


def test_declared_value_uses_the_senders_currency():
    """A London sender entering 12.50 means pounds. Declaring dollars misstates
    a customs document."""
    params = _row_to_shipment_params(
        _validate_row(2, _customs_row(), from_country="GB"), "adr_1",
        from_country="GB", declaration=DECLARATION,
    )
    assert params["customs_info"]["customs_items"][0]["currency"] == "GBP"


def test_origin_country_defaults_to_the_sender():
    params = _row_to_shipment_params(
        _validate_row(2, _customs_row(), from_country="GB"), "adr_1",
        from_country="GB", declaration=DECLARATION,
    )
    assert params["customs_info"]["customs_items"][0]["origin_country"] == "GB"


def test_blank_tariff_number_is_omitted_not_nulled():
    row = _validate_row(2, _customs_row(customs_hs_tariff=""), from_country="GB")
    params = _row_to_shipment_params(row, "adr_1", from_country="GB", declaration=DECLARATION)
    item = params["customs_info"]["customs_items"][0]
    assert "hs_tariff_number" not in item
    assert "code" not in item


def test_tariff_number_is_also_sent_as_code():
    """DHL eCS maps its tariff requirement to ``code``, not ``hs_tariff_number``."""
    row = _validate_row(2, _customs_row(customs_hs_tariff="610910"), from_country="GB")
    params = _row_to_shipment_params(row, "adr_1", from_country="GB", declaration=DECLARATION)
    item = params["customs_info"]["customs_items"][0]
    assert item["hs_tariff_number"] == "610910"
    assert item["code"] == "610910"


def test_per_row_carrier_service_overrides_batch_defaults():
    fields = _customs_row()
    fields["carrier"] = "DhlEcs"
    fields["service"] = "DhlEcsParcel"
    row = _validate_row(2, fields, from_country="GB")
    params = _row_to_shipment_params(
        row, "adr_1", carrier="RoyalMailV3", service="InternationalStandard",
        from_country="GB", declaration=DECLARATION,
    )
    assert params["carrier"] == "DhlEcs"
    assert params["service"] == "DhlEcsParcel"


def test_empty_per_row_carrier_falls_back_to_batch_default():
    fields = _customs_row()
    fields["carrier"] = ""
    fields["service"] = ""
    row = _validate_row(2, fields, from_country="GB")
    params = _row_to_shipment_params(
        row, "adr_1", carrier="RoyalMailV3", service="InternationalStandard",
        from_country="GB", declaration=DECLARATION,
    )
    assert params["carrier"] == "RoyalMailV3"
    assert params["service"] == "InternationalStandard"


def test_creating_an_international_batch_without_a_declaration_is_refused():
    """Before the API call. A batch cannot be amended, so discovering this at
    purchase means the batch is already spent."""
    rows = [_validate_row(2, _customs_row(), from_country="GB")]
    with pytest.raises(ValueError, match="missing_customs_declaration"):
        create_batch("adr_1", rows, carrier="RoyalMailV3",
                     service="InternationalStandardOnAccount", from_country="GB")


def test_uk_is_not_a_country_code():
    """The one everybody types. EasyPost rejects it, and before reaching the
    API it also makes a London-to-London parcel look international, because
    "GB" != "UK" — so the row is asked for customs details it does not need."""
    row = _validate_row(2, _row(to_country="UK"), from_country="GB")
    assert not row.is_valid
    assert "to_country" in _flagged(row)


def test_a_country_name_is_not_a_code():
    row = _validate_row(2, _row(to_country="United Kingdom"), from_country="GB")
    assert not row.is_valid


def test_lowercase_and_dropdown_labels_both_normalise():
    """The spreadsheet dropdown offers "GB — United Kingdom"; a CSV gets typed
    by hand. Both reduce to the bare code before anything else reads it."""
    for value in ("gb", "GB — United Kingdom", " gb "):
        row = _validate_row(2, _row(to_country=value), from_country="GB")
        assert row.is_valid, (value, row.errors)
        assert row.fields["to_country"] == "GB"
        # And a domestic GB row stays domestic, so no customs is demanded.
        assert "customs_description" not in _flagged(row)


def test_a_bad_origin_country_is_caught_too():
    row = _validate_row(2, _customs_row(customs_origin_country="UK"), from_country="GB")
    assert not row.is_valid
    assert "customs_origin_country" in _flagged(row)


def test_the_xlsx_template_offers_country_dropdowns(tmp_path):
    from openpyxl import load_workbook

    from app.services.batches import write_xlsx_template

    path = tmp_path / "t.xlsx"
    write_xlsx_template(str(path), package_ref=[("RoyalMailV3", "Letter")])
    wb = load_workbook(str(path))
    assert {"Countries", "OriginCountries"} <= set(wb.sheetnames)
    assert wb["Countries"].max_row - 1 == 197
    ranges = {str(dv.sqref) for dv in wb["Recipients"].data_validations.dataValidation}
    # packages, destination, origin, contents type, non-delivery
    assert len(ranges) == 5, ranges


def test_the_reported_case(tmp_path):
    """Five US recipients from a London sender, no customs columns filled in —
    the exact import that reached purchase_failed in production."""
    header = ",".join(CSV_COLUMNS)
    blank = {c: "" for c in CSV_COLUMNS}
    lines = [header]
    for city in ("Tarzana", "Los Angeles", "Los Angeles", "Los Angeles", "Beverly Hills"):
        row = dict(blank, to_name="A Recipient", to_street1="1 Main St", to_city=city,
                   to_state="CA", to_zip="90001", to_country="US", weight="3.5",
                   predefined_package="Letter")
        lines.append(",".join(row[c] for c in CSV_COLUMNS))
    path = tmp_path / "recipients.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    rows = parse_import(str(path), from_country="GB")
    assert len(rows) == 5
    assert all(not r.is_valid for r in rows), "every international row should be flagged"
    assert all("customs_description" in _flagged(r) for r in rows)


# ---------------------------------------------------------------------------
# Numbers in the file
# ---------------------------------------------------------------------------


def _customs_item(row_fields, from_country="GB"):
    row = _validate_row(2, row_fields, from_country=from_country)
    assert row.is_valid, row.errors
    params = _row_to_shipment_params(row, "adr_1", from_country=from_country,
                                     declaration=DECLARATION)
    return params, params["customs_info"]["customs_items"][0]


@pytest.mark.parametrize(
    ("value", "sent"), [("12,50", "12.50"), ("1.234,56", "1234.56"), ("1,234.56", "1234.56")]
)
def test_a_decimal_comma_in_the_file_is_read_when_unambiguous(value, sent):
    _params, item = _customs_item(_customs_row(customs_value=value))
    assert item["value"] == sent


def test_a_decimal_comma_weight_is_read():
    params, item = _customs_item(_customs_row(weight="3,5"))
    assert params["parcel"]["weight"] == 3.5
    assert item["weight"] == 3.5


@pytest.mark.parametrize("column", ["customs_value", "weight"])
def test_a_comma_before_three_digits_is_refused_as_ambiguous(column):
    row = _validate_row(2, _customs_row(**{column: "1,234"}), from_country="GB")
    assert column in _flagged(row)


@pytest.mark.parametrize(
    "bad",
    [{"customs_value": "nan"}, {"customs_value": "-50"}, {"customs_value": "0"},
     {"weight": "inf"}, {"weight": "-3"}, {"weight": "0"},
     {"customs_quantity": "2.9"}, {"customs_quantity": "0"}],
)
def test_nonsense_numbers_are_refused(bad):
    column, = bad
    row = _validate_row(2, _customs_row(**bad), from_country="GB")
    assert column in _flagged(row), row.errors


def test_a_whole_quantity_written_with_decimals_is_accepted():
    _params, item = _customs_item(_customs_row(customs_quantity="2.0"))
    assert item["quantity"] == 2


@pytest.mark.parametrize("column", ["length", "width", "height"])
def test_dimensions_must_be_positive(column):
    dimensions = {"length": "10", "width": "6", "height": "4", column: "-1"}
    row = _validate_row(2, _row(predefined_package="", **dimensions), from_country="US")
    assert column in _flagged(row)


def test_a_row_can_supply_the_whole_declaration():
    row = _validate_row(2, _customs_row(
        customs_contents_type="Returned goods", customs_non_delivery_option="abandon",
        customs_signer="Row Signer"), from_country="GB")
    assert row.is_valid, row.errors
    info = _row_to_shipment_params(row, "adr_1", from_country="GB")["customs_info"]
    assert info["contents_type"] == "returned_goods"
    assert info["non_delivery_option"] == "abandon"
    assert info["customs_signer"] == "Row Signer"


def test_blank_declaration_columns_fall_back_to_the_batch():
    row = _validate_row(2, _customs_row(customs_contents_type="gift"), from_country="GB")
    info = _row_to_shipment_params(
        row, "adr_1", from_country="GB", declaration=DECLARATION)["customs_info"]
    assert info["contents_type"] == "gift"
    assert info["customs_signer"] == "S Fields"


def test_no_signer_anywhere_is_refused():
    row = _validate_row(2, _customs_row(), from_country="GB")
    with pytest.raises(ValueError, match="missing_signer_or_certify"):
        _row_to_shipment_params(
            row, "adr_1", from_country="GB", declaration={"customs_signer": ""})


@pytest.mark.parametrize("column", ["customs_contents_type", "customs_non_delivery_option"])
def test_an_unknown_declaration_choice_is_flagged(column):
    row = _validate_row(2, _customs_row(**{column: "nonsense"}), from_country="GB")
    assert column in _flagged(row)


@pytest.fixture
def batch_page():
    from PySide6.QtWidgets import QApplication

    from app.core.db import init_db
    from app.ui.views.batch_view import BatchView

    app = QApplication.instance() or QApplication([])
    init_db()
    view = BatchView()
    view._from_country = lambda: "GB"
    yield view
    view.deleteLater()
    app.processEvents()


def test_the_page_asks_only_for_what_rows_leave_out_but_always_certifies(batch_page):
    view = batch_page
    view._parsed_rows = [_validate_row(2, _customs_row(
        customs_contents_type="gift", customs_non_delivery_option="return",
        customs_signer="Row Signer"), from_country="GB")]
    view._update_customs_group()
    form = view._customs_form
    assert not view._customs_group.isHidden()
    assert not form.isRowVisible(view._contents_type_combo)
    assert not form.isRowVisible(view._non_delivery_combo)
    assert not form.isRowVisible(view._customs_signer_input)
    assert form.isRowVisible(view._customs_certify_checkbox)

    view._valid_row_count = 1
    view._all_rows_have_carrier_service = lambda: True
    view._update_create_enabled()
    assert not view._create_batch_btn.isEnabled()
    view._customs_certify_checkbox.setChecked(True)
    assert view._create_batch_btn.isEnabled()

    view._parsed_rows.append(_validate_row(3, _customs_row(), from_country="GB"))
    view._update_customs_group()
    view._update_create_enabled()
    assert form.isRowVisible(view._customs_signer_input)
    assert not view._create_batch_btn.isEnabled()
