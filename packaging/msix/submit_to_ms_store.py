"""Submit an MSIX to the Microsoft Store via the Partner Center Submission API.

Called by CI after ``build_msix.py`` produces the MSIX.  The script creates
a submission draft, uploads the new package, sets per-locale release notes,
commits for certification, and polls until the result is known.

Requires Azure AD / Entra ID credentials as environment variables:
    PARTNER_CENTER_TENANT_ID, PARTNER_CENTER_CLIENT_ID,
    PARTNER_CENTER_CLIENT_SECRET

Usage:
    python packaging/msix/submit_to_ms_store.py \
        dist/EasyPostDesktop.msix \
        --release-notes "Sharper label printing..." \
        --release-notes-translations store_assets/release-notes-1.8.0-translations.json

    python packaging/msix/submit_to_ms_store.py dist/EasyPostDesktop.msix --dry-run
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
import zipfile

PRODUCT_ID = "9NDSDL5LV5B5"
TOKEN_URL = "https://login.microsoftonline.com/{tenant}/oauth2/token"
API_BASE = "https://manage.devcenter.microsoft.com/v1.0/my"
RESOURCE = "https://manage.devcenter.microsoft.com"
POLL_INTERVAL = 60
POLL_TIMEOUT = 3600


class PartnerCenterClient:
    def __init__(self, tenant_id: str, client_id: str, client_secret: str):
        self._token = self._get_token(tenant_id, client_id, client_secret)

    @staticmethod
    def _get_token(tenant_id: str, client_id: str, client_secret: str) -> str:
        body = urllib.parse.urlencode({
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
            "resource": RESOURCE,
        }).encode()
        url = TOKEN_URL.format(tenant=tenant_id)
        req = urllib.request.Request(url, data=body, method="POST")
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())["access_token"]

    def _request(self, method: str, path: str, body: dict | None = None,
                 timeout: int = 60) -> dict | None:
        url = f"{API_BASE}{path}"
        data = json.dumps(body).encode() if body else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self._token}")
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            err = e.read().decode()[:500]
            print(f"  API error {e.code}: {err}")
            raise

    def get(self, path: str) -> dict:
        return self._request("GET", path)

    def post(self, path: str, body: dict | None = None) -> dict:
        return self._request("POST", path, body)

    def put(self, path: str, body: dict) -> dict:
        return self._request("PUT", path, body, timeout=120)

    def delete(self, path: str) -> None:
        self._request("DELETE", path)

    def commit(self, path: str) -> dict:
        return self._request("POST", path)


def find_app(client: PartnerCenterClient) -> str:
    data = client.get("/applications")
    for app in data.get("value", []):
        store_id = app.get("primaryName", "") or ""
        app_id = app["id"]
        if PRODUCT_ID in json.dumps(app):
            print(f"  Found app: {app.get('primaryName', '?')} ({app_id})")
            return app_id
    for app in data.get("value", []):
        print(f"  App: {app.get('primaryName', '?')} ({app['id']})")
    sys.exit(f"App with Store ID {PRODUCT_ID} not found")


def delete_pending(client: PartnerCenterClient, app_id: str) -> None:
    """Delete any pending submission so we can create a fresh one."""
    app = client.get(f"/applications/{app_id}")
    pending = app.get("pendingApplicationSubmission")
    if pending:
        sub_id = pending["id"]
        print(f"  Deleting pending submission {sub_id}...")
        client.delete(f"/applications/{app_id}/submissions/{sub_id}")
        print("  Deleted")


def create_submission(client: PartnerCenterClient, app_id: str) -> tuple[str, dict]:
    """Create a new submission (clones the last published one)."""
    sub = client.post(f"/applications/{app_id}/submissions")
    sub_id = sub["id"]
    print(f"  Created submission {sub_id}")
    return sub_id, sub


def update_submission(client: PartnerCenterClient, app_id: str, sub_id: str,
                      sub: dict, msix_name: str, release_notes: str,
                      translations: dict[str, str] | None) -> str:
    """Modify the submission: add new package, set release notes, PUT it back."""
    for pkg in sub.get("applicationPackages", []):
        pkg["fileStatus"] = "PendingDelete"
    sub["applicationPackages"].append({
        "fileName": msix_name,
        "fileStatus": "PendingUpload",
    })

    for locale, listing in sub.get("listings", {}).items():
        lang = locale.lower()
        text = release_notes
        if translations:
            text = translations.get(lang, translations.get(lang.split("-")[0], release_notes))
        listing["baseListing"]["releaseNotes"] = text

    upload_url = sub.get("fileUploadUrl", "")

    for key in ("id", "status", "statusDetails", "fileUploadUrl"):
        sub.pop(key, None)

    client.put(f"/applications/{app_id}/submissions/{sub_id}", sub)
    print("  Submission updated")
    return upload_url


def upload_package(upload_url: str, msix_path: str) -> None:
    """ZIP the MSIX and upload it to the Azure Blob URL."""
    zip_path = msix_path + ".zip"
    print(f"  Creating ZIP from {os.path.basename(msix_path)}...")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(msix_path, os.path.basename(msix_path))

    with open(zip_path, "rb") as f:
        data = f.read()
    print(f"  Uploading {len(data) / (1024*1024):.1f} MB...")

    req = urllib.request.Request(upload_url, data=data, method="PUT")
    req.add_header("x-ms-blob-type", "BlockBlob")
    req.add_header("Content-Type", "application/zip")
    req.add_header("Content-Length", str(len(data)))
    with urllib.request.urlopen(req, timeout=600) as resp:
        print(f"  Upload complete ({resp.status})")


def commit_submission(client: PartnerCenterClient, app_id: str, sub_id: str) -> None:
    client.commit(f"/applications/{app_id}/submissions/{sub_id}/commit")
    print("  Committed for certification")


def poll_status(client: PartnerCenterClient, app_id: str, sub_id: str) -> str:
    deadline = time.time() + POLL_TIMEOUT
    while time.time() < deadline:
        data = client.get(f"/applications/{app_id}/submissions/{sub_id}/status")
        status = data.get("status", "Unknown")
        print(f"  Status: {status}")
        if status in ("Published", "Release"):
            return status
        if status in ("CommitFailed", "Failed"):
            details = data.get("statusDetails", {})
            errors = details.get("errors", [])
            for err in errors[:5]:
                print(f"    Error: {err.get('code', '?')}: {err.get('details', '?')}")
            return status
        if status in ("CommitStarted", "PreProcessing", "Certification", "Publishing"):
            time.sleep(POLL_INTERVAL)
            continue
        time.sleep(POLL_INTERVAL)
    print(f"  Timed out after {POLL_TIMEOUT}s")
    return "Timeout"


def main() -> int:
    import urllib.parse

    ap = argparse.ArgumentParser(
        description="Submit an MSIX to the Microsoft Store",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("msix", help="path to the .msix file")
    ap.add_argument("--release-notes", default="",
                    help="English release notes text")
    ap.add_argument("--release-notes-translations",
                    help="JSON file mapping Partner Center locale codes to "
                         "translated release notes (locales not in the file "
                         "fall back to --release-notes)")
    ap.add_argument("--no-poll", action="store_true",
                    help="skip polling after commit")
    ap.add_argument("--dry-run", action="store_true",
                    help="authenticate and read submission but do not modify")
    args = ap.parse_args()

    msix = os.path.abspath(args.msix)
    if not os.path.isfile(msix):
        sys.exit(f"MSIX not found: {msix}")

    tenant_id = os.environ.get("PARTNER_CENTER_TENANT_ID")
    client_id = os.environ.get("PARTNER_CENTER_CLIENT_ID")
    client_secret = os.environ.get("PARTNER_CENTER_CLIENT_SECRET")
    if not all([tenant_id, client_id, client_secret]):
        sys.exit("PARTNER_CENTER_TENANT_ID, PARTNER_CENTER_CLIENT_ID, and "
                 "PARTNER_CENTER_CLIENT_SECRET must be set")

    translations = None
    if args.release_notes_translations:
        with open(args.release_notes_translations, encoding="utf-8") as f:
            translations = json.load(f)
        print(f"Loaded translations for {len(translations)} locales")

    print("Authenticating with Partner Center...")
    client = PartnerCenterClient(tenant_id, client_id, client_secret)
    print("  Authenticated")

    print("\nStep 1: Finding app...")
    app_id = find_app(client)

    if args.dry_run:
        print("\nDry run — stopping before changes.")
        return 0

    print("\nStep 2: Clearing any pending submission...")
    delete_pending(client, app_id)

    print("\nStep 3: Creating draft submission...")
    sub_id, sub = create_submission(client, app_id)

    upload_url = sub.get("fileUploadUrl", "")

    print("\nStep 4: Updating submission metadata + package...")
    update_submission(client, app_id, sub_id, sub,
                      os.path.basename(msix), args.release_notes, translations)

    print("\nStep 5: Uploading MSIX package...")
    if not upload_url:
        sub_data = client.get(f"/applications/{app_id}/submissions/{sub_id}")
        upload_url = sub_data.get("fileUploadUrl", "")
    if not upload_url:
        sys.exit("No fileUploadUrl in submission")
    upload_package(upload_url, msix)

    print("\nStep 6: Committing for certification...")
    commit_submission(client, app_id, sub_id)

    if args.no_poll:
        print("\nSubmitted. Poll manually or wait for email from Partner Center.")
        return 0

    print("\nStep 7: Polling certification status...")
    final = poll_status(client, app_id, sub_id)
    if final in ("Published", "Release"):
        print(f"\nMicrosoft Store submission succeeded ({final}).")
        return 0
    print(f"\nSubmission ended with status: {final}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
