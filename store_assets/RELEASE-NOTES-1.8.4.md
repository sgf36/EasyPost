# Easy-Post Desktop — release notes 1.8.4

## What is in 1.8.4 for a customer

**Create batch now works when more than one carrier is enabled.** A batch
shipment names its carrier and service up front, because EasyPost never rates
a batch. That path is a purchase without rating, and EasyPost then requires
exactly one carrier account on each shipment. The app sent none, so EasyPost
attached every account on the production key and refused create with "Only
one carrier_account_id can be supplied when purchasing a shipment without
rating." Each row now carries the matching account. A mixed spreadsheet still
pins each row to its own carrier.

## Copy for the store listings

English master.

> Create batch now names the matching carrier account, so a production batch succeeds when more than one carrier is enabled.
