# Easy-Post Desktop — release notes 1.8.3

## What is in 1.8.3 for a customer

**Manifest history on existing installs.** Opening Manifests after 1.8.x on a
database created in 1.6/1.7 showed an empty table even though scan forms were
on disk, and Create Manifest did not save or open a PDF. The missing
`address`, `batch_id` and `num_shipments` columns are now added on startup.
Create Manifest waits for the Royal Mail document (up to five minutes) and
shows every bag — domestic and international — as one PDF inside the app,
with Save PDF, the same way as Export print labels. Nothing opens in a
browser.

**Signed For rows in a mixed batch now buy.** When every spreadsheet row names
its own service, the batch picker is skipped. Royal Mail Signed For and
International Signed then need `SIGNATURE` on that row only. Unsigned services
in the same file stay unsigned.

## Copy for the store listings

English master.

> Manifest history is restored on existing installs, Create Manifest shows every bag in one in-app PDF, and Signed For rows in a mixed batch purchase correctly.
