# Easy-Post Desktop — release notes 1.8.0

## What is in 1.8.0 for a customer

**Sharp label printing.** Print sheets now auto-detect the DPI of each label
(600 DPI for Royal Mail, 300 DPI for most others) and compose at the highest
resolution present. Labels are saved as lossless grayscale instead of lossy
JPEG compression, so barcodes stay crisp and scan reliably on every printer.

**Smart dropdown filtering.** Address, carrier, and service dropdowns now
support type-ahead substring matching — start typing anywhere in a name or
code to filter the list instantly.

**Inline recipient entry.** Create a one-off recipient directly on the
shipment form without visiting the address book first. The address is saved
automatically after a successful purchase.

**Address verification.** Addresses are verified against the EasyPost
database before purchase. Unverified or corrected addresses are flagged
with a clear indicator, and verification results are stored locally.

**Simplified manifesting.** End-of-day manifesting uses the EasyPost
ScanForm API directly — fewer steps, no local PDF generation, and the
manifest barcode document is fetched from EasyPost's servers.

## Copy for the store listings

English master. The same copy applies on both stores.

> Sharper label printing — barcodes render at the label's native DPI (up to
> 600) with lossless compression, so they scan perfectly every time.
>
> * Type-ahead filtering in address, carrier, and service dropdowns.
> * Create recipients inline on the shipment form — no detour to the address
>   book.
> * Addresses are verified before purchase, with clear pass/fail indicators.
> * Streamlined end-of-day manifesting with EasyPost ScanForms.
