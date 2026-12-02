# Desktop Session Handoff

**Branch:** `claude/easypost-outstanding-work-x0x0bu`
**Date:** 2026-12-02
**Source:** cloud session (see conversation history)

---

## Pull first

```bash
cd <EasyPost repo>
git fetch origin
git merge origin/claude/easypost-outstanding-work-x0x0bu
```

---

## What was done (3 commits, all pushed)

### Commit 1 — `0c09d89` — Original three tasks

1. **INDIRECT formula sanitization** (`app/services/batches.py`)
   - `write_xlsx_template()` now uses `_sanitize_for_named_range()` for named ranges and `_indirect_sanitize()` for the INDIRECT formula
   - The INDIRECT formula builds nested `SUBSTITUTE()` calls to replace the same 10 unsafe characters (`-`, ` `, `+`, `/`, `(`, `)`, `&`, `'`, `#`, `!`) that the Python regex replaces with `_`
   - Tested with a hyphenated carrier code (`spee-dee` → named range `pkg_spee_dee`)

2. **Deleted `EasyPost_Batch_Template.xlsx`** — `git rm`

3. **Royal Mail V3 30-char reference validation** (`app/services/batches.py`, `app/ui/views/batch_view.py`)
   - `_validate_row()` accepts optional `carrier` parameter for batch-level carrier
   - Checks `effective_carrier = row_carrier or (carrier or "")` — if `royalmailv3` (case-insensitive) and `reference` > 30 chars, adds `reference_too_long` error
   - `revalidate()` passes carrier through
   - `batch_view.py` now connects `_service_picker.changed` → `_on_service_changed()` which revalidates rows with the current carrier
   - Locale key `batch_errors.reference_too_long` added to all 50 locale files
   - 7 new tests in `tests/test_batches.py`

### Commit 2 — `94f3210` — Manifest double-fire fix

1. **`filter_manifestable()`** added to `app/services/manifests.py`
   - Takes a list of shipment IDs, returns only those not already in a scan form and not voided
   - SQL query joins `shipments` ↔ `scan_forms` by tracking code

2. **Batch Manifest button** (`app/ui/views/batch_view.py` `_on_manifest()`)
   - Now calls `filter_manifestable(ids)` before the API call
   - Shows "All shipments in this batch have already been manifested" when nothing remains
   - Prevents the "Cannot manifest previously voided or manifested shipments" API error

3. **`save_scan_form_locally()` now writes `scan_form_id` back to shipments**
   - After inserting/updating the scan_forms row, runs `UPDATE shipments SET scan_form_id = ? WHERE tracking_code IN (...)`
   - Fixes the History view Manifest column always showing "—" in production (was only set in demo data)

4. **8 new tests** in `tests/test_manifests.py`

### Commit 3 — `2c443b7` — Manifests tab crash fix

- `ManifestsView` was imported twice, instantiated twice, and registered in two nav sections (Shipping + Track & manage)
- A QWidget with two parents causes Qt to crash when the orphaned stack tries to show it
- Removed the duplicate import, instantiation, and second nav entry
- Manifests stays in the Shipping section

---

## Test plan

After pulling, restart the app and verify:

- [ ] **Manifests tab opens** without crashing (was segfaulting)
- [ ] **Manifests tab shows existing scan forms** — the ones from the batch that errored should appear here with View PDF buttons
- [ ] **History → Manifest column** shows checkmarks for manifested shipments (previously always "—" in production). Note: only newly saved scan forms will populate `scan_form_id`; existing manifested shipments won't retroactively get checkmarks until their scan forms are refreshed from the Manifests page
- [ ] **Batch → Manifest button** on a fully-manifested batch shows "All shipments in this batch have already been manifested" instead of an API error
- [ ] **Download template** → open the xlsx → carrier dropdown with a hyphenated code (e.g. `spee-dee`) → the package dropdown resolves correctly via INDIRECT
- [ ] **Batch import with Royal Mail V3** → reference > 30 chars → preview error appears
- [ ] **`EasyPost_Batch_Template.xlsx`** no longer exists in the repo root

---

## Not yet done

1. **Customs not required when rows provide it individually** — requested by the user. The architecture is clear (need to add `contents_type`, `non_delivery_option`, `customs_signer` to `CSV_COLUMNS` and gate the batch-level customs form on whether all international rows already supply them). No code written yet.

2. **History Status "Unknown"** — Not a bug. EasyPost returns `"unknown"` as the initial status for freshly purchased labels. The status updates after first carrier scan. The app doesn't poll for status updates after the initial save.

3. **Backfill `scan_form_id` for existing shipments** — The fix only populates `scan_form_id` going forward (when `save_scan_form_locally` runs). To retroactively mark already-manifested shipments, either: (a) open the Manifests tab and click Refresh on each scan form, which re-saves it and triggers the new UPDATE, or (b) a one-time migration script.

---

## Do NOT merge or release without the owner's explicit OK.
