"""Submit a processed build to App Store Connect for review.

Called by CI after ``altool --upload-app`` uploads the .pkg.  Apple takes
a few minutes to process the binary before it appears in the API, so this
script polls until the build is ready, attaches it to the app store version,
sets the "What's New" text across all locales, and submits for review.

Requires the same three ASC API-key env vars the upload step already has:
    ASC_KEY_ID, ASC_ISSUER_ID, ASC_API_KEY_P8_BASE64

Usage:
    python packaging/mas/submit_for_review.py \
        --version 1.6.0 --build-number 347 \
        --whats-new "Ship with Royal Mail directly..." \
        --whats-new-translations store_assets/mas-whats-new-1.8.0.json
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time

import requests
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.serialization import load_pem_private_key

API = "https://api.appstoreconnect.apple.com/v1"
BUNDLE_ID = "com.spencerfields.easypostdesktop"
PLATFORM = "MAC_OS"
BUILD_POLL_INTERVAL = 30
BUILD_POLL_TIMEOUT = 900  # 15 minutes


def _make_token(key_id: str, issuer_id: str, key_pem: bytes) -> str:
    """Mint a short-lived ES256 JWT for the App Store Connect API."""
    from cryptography.hazmat.primitives import hashes

    def _b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    header = {"alg": "ES256", "kid": key_id, "typ": "JWT"}
    now = int(time.time())
    payload = {"iss": issuer_id, "iat": now, "exp": now + 1200, "aud": "appstoreconnect-v1"}

    segments = _b64(json.dumps(header).encode()) + "." + _b64(json.dumps(payload).encode())

    key = load_pem_private_key(key_pem, password=None)
    der_sig = key.sign(segments.encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der_sig)
    raw_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return segments + "." + _b64(raw_sig)


class ASCClient:
    def __init__(self, key_id: str, issuer_id: str, key_pem: bytes):
        self._token = _make_token(key_id, issuer_id, key_pem)
        self._session = requests.Session()
        self._session.headers.update({
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        })

    def get(self, path: str, **params) -> dict:
        r = self._session.get(f"{API}{path}", params=params, timeout=30)
        r.raise_for_status()
        return r.json()

    def get_all(self, path: str, **params) -> list[dict]:
        """GET with automatic pagination — returns all items across pages."""
        url = f"{API}{path}"
        items: list[dict] = []
        while url:
            r = self._session.get(url, params=params, timeout=30)
            r.raise_for_status()
            body = r.json()
            items.extend(body.get("data", []))
            url = body.get("links", {}).get("next")
            params = {}  # params are baked into the next URL
        return items

    def post(self, path: str, body: dict) -> dict:
        r = self._session.post(f"{API}{path}", json=body, timeout=30)
        r.raise_for_status()
        return r.json()

    def patch(self, path: str, body: dict) -> dict:
        r = self._session.patch(f"{API}{path}", json=body, timeout=30)
        r.raise_for_status()
        return r.json()


def find_app(client: ASCClient) -> str:
    data = client.get("/apps", **{"filter[bundleId]": BUNDLE_ID})
    apps = data["data"]
    if not apps:
        sys.exit(f"No app found with bundle ID {BUNDLE_ID}")
    app_id = apps[0]["id"]
    print(f"App: {apps[0]['attributes']['name']} ({app_id})")
    return app_id


def wait_for_build(client: ASCClient, app_id: str, version: str, build_number: str) -> str:
    """Poll until the uploaded build finishes processing."""
    print(f"Waiting for build {version} ({build_number}) to finish processing...")
    deadline = time.time() + BUILD_POLL_TIMEOUT
    while time.time() < deadline:
        data = client.get(
            f"/builds",
            **{
                "filter[app]": app_id,
                "filter[version]": build_number,
                "filter[preReleaseVersion.version]": version,
                "filter[processingState]": "PROCESSING,VALID,INVALID",
                "limit": 1,
            },
        )
        builds = data["data"]
        if builds:
            state = builds[0]["attributes"]["processingState"]
            print(f"  Build state: {state}")
            if state == "VALID":
                build_id = builds[0]["id"]
                print(f"  Build ready: {build_id}")
                return build_id
            if state == "INVALID":
                sys.exit("Build processing failed — marked INVALID by Apple.")
        else:
            print("  Build not yet visible in API...")
        time.sleep(BUILD_POLL_INTERVAL)
    sys.exit(f"Build did not finish processing within {BUILD_POLL_TIMEOUT}s")


# Apple allows one unreleased version at a time. A version in one of these states
# is no longer in review, so it can be renamed to the version being submitted.
REUSABLE_STATES = (
    "PREPARE_FOR_SUBMISSION",
    "DEVELOPER_REJECTED",
    "REJECTED",
    "METADATA_REJECTED",
    "INVALID_BINARY",
)
# These block a new version until Apple finishes or someone withdraws them.
BLOCKING_STATES = (
    "WAITING_FOR_REVIEW",
    "IN_REVIEW",
    "PENDING_APPLE_RELEASE",
    "PENDING_DEVELOPER_RELEASE",
    "PROCESSING_FOR_APP_STORE",
)


def find_or_create_version(client: ASCClient, app_id: str, version: str) -> str:
    """Find an editable appStoreVersion for this version string, or create one."""
    data = client.get(
        f"/apps/{app_id}/appStoreVersions",
        **{
            "filter[versionString]": version,
            "filter[platform]": PLATFORM,
        },
    )
    for v in data["data"]:
        state = v["attributes"]["appStoreState"]
        if state in (
            "PREPARE_FOR_SUBMISSION",
            "DEVELOPER_REJECTED",
            "REJECTED",
            "METADATA_REJECTED",
            "WAITING_FOR_REVIEW",
            "IN_REVIEW",
            "READY_FOR_SALE",
            "PENDING_DEVELOPER_RELEASE",
            "READY_FOR_DISTRIBUTION",
        ):
            print(f"  Found version {version} in state {state} ({v['id']})")
            return v["id"]
        print(f"  Skipping version {version} in state {state} ({v['id']})")

    print(f"  Creating new version {version}...")
    body = {
        "data": {
            "type": "appStoreVersions",
            "attributes": {
                "versionString": version,
                "platform": PLATFORM,
            },
            "relationships": {
                "app": {"data": {"type": "apps", "id": app_id}},
            },
        }
    }
    try:
        result = client.post("/appStoreVersions", body)
    except requests.exceptions.HTTPError as e:
        if e.response is not None and e.response.status_code == 409:
            try:
                err_body = e.response.json()
                print(f"  409 response: {json.dumps(err_body, indent=2)}")
            except Exception:
                print(f"  409 response text: {e.response.text[:500]}")
            print(f"  Version {version} already exists (409 Conflict), reusing...")
            for attempt in range(3):
                if attempt:
                    time.sleep(2)
                    print(f"  Retry {attempt}/2...")
                data = client.get(
                    f"/apps/{app_id}/appStoreVersions",
                    **{
                        "filter[versionString]": version,
                        "filter[platform]": PLATFORM,
                    },
                )
                for v in data["data"]:
                    print(f"  Found existing version in state {v['attributes']['appStoreState']} ({v['id']})")
                    return v["id"]
            # Filtered query failed — try paginated unfiltered scan
            print("  Filtered query returned nothing, scanning all versions (paginated)...")
            all_versions = client.get_all(f"/apps/{app_id}/appStoreVersions")
            print(f"  Total versions found: {len(all_versions)}")
            for v in all_versions:
                vs = v["attributes"]["versionString"]
                pl = v["attributes"]["platform"]
                st = v["attributes"]["appStoreState"]
                print(f"    {vs} ({pl}) — {st} [{v['id']}]")
                if vs == version and pl == PLATFORM:
                    print(f"  Matched via unfiltered scan")
                    return v["id"]
            # Version exists (409) but isn't returned — it may be stuck
            # in REPLACED or another terminal state. Delete and recreate.
            print(f"  Version {version} not found in any state.")
            blocking = [
                v for v in all_versions
                if v["attributes"]["platform"] == PLATFORM
                and v["attributes"]["appStoreState"] in BLOCKING_STATES
            ]
            if blocking:
                a = blocking[0]["attributes"]
                raise RuntimeError(
                    f"Version {a['versionString']} is {a['appStoreState']}. Release or "
                    f"withdraw it in App Store Connect before submitting {version}."
                ) from e
            print("  Checking for an unreleased version that can be reused...")
            for v in all_versions:
                vs = v["attributes"]["versionString"]
                pl = v["attributes"]["platform"]
                st = v["attributes"]["appStoreState"]
                if pl == PLATFORM and st in REUSABLE_STATES and vs != version:
                    print(f"  Found {vs} in {st} — repurposing for {version}...")
                    # Patch the stale version's versionString to our target
                    # instead of delete+create (ASC often refuses DELETE).
                    try:
                        patched = client.patch(f"/appStoreVersions/{v['id']}", {
                            "data": {
                                "type": "appStoreVersions",
                                "id": v["id"],
                                "attributes": {"versionString": version},
                            }
                        })
                        version_id = patched["data"]["id"]
                        print(f"  Patched {vs} → {version} ({version_id})")
                        return version_id
                    except requests.exceptions.HTTPError as patch_err:
                        print(f"  PATCH failed: {patch_err}")
                        if st != "PREPARE_FOR_SUBMISSION":
                            raise
                    # Fallback: try delete + create
                    print(f"  Trying DELETE {vs} ({v['id']})...")
                    r = client._session.delete(
                        f"{API}/appStoreVersions/{v['id']}", timeout=30,
                    )
                    if r.status_code < 300:
                        print(f"  Deleted {vs} ({v['id']}), retrying version creation...")
                        time.sleep(2)
                        result = client.post("/appStoreVersions", body)
                        version_id = result["data"]["id"]
                        print(f"  Created version {version_id}")
                        return version_id
                    print(f"  DELETE also failed ({r.status_code}): {r.text[:300]}")
            raise RuntimeError(
                f"409 Conflict but no version {version} found across "
                f"{len(all_versions)} versions"
            ) from e
        raise
    version_id = result["data"]["id"]
    print(f"  Created version {version_id}")
    return version_id


def set_build(client: ASCClient, version_id: str, build_id: str) -> None:
    """Attach the build to the app store version."""
    body = {
        "data": {"type": "builds", "id": build_id},
    }
    r = client._session.patch(
        f"{API}/appStoreVersions/{version_id}/relationships/build",
        json=body,
        timeout=30,
    )
    r.raise_for_status()
    print(f"  Build {build_id} attached to version {version_id}")


def set_whats_new(client: ASCClient, version_id: str, whats_new: str,
                  translations: dict[str, str] | None = None) -> None:
    """Set the 'What's New' text on every localisation.

    *translations* maps ASC locale codes (e.g. "fr-FR") to translated text.
    Any locale not in the map falls back to *whats_new* (the English text).
    """
    data = client.get(f"/appStoreVersions/{version_id}/appStoreVersionLocalizations")
    updated, skipped = 0, 0
    for loc in data["data"]:
        locale = loc["attributes"]["locale"]
        loc_id = loc["id"]
        text = (translations or {}).get(locale, whats_new)
        try:
            client.patch(f"/appStoreVersionLocalizations/{loc_id}", {
                "data": {
                    "type": "appStoreVersionLocalizations",
                    "id": loc_id,
                    "attributes": {"whatsNew": text},
                }
            })
            updated += 1
        except Exception as exc:
            print(f"  WARNING: failed to update {locale}: {exc}")
            skipped += 1
    source = "translated" if translations else "English"
    print(f"  Updated 'What's New' on {updated} locales ({source})"
          + (f", {skipped} failed" if skipped else ""))


def submit_for_review(client: ASCClient, version_id: str, app_id: str = "") -> None:
    """Create the submission — this sends the version to Apple's review queue."""
    body = {
        "data": {
            "type": "appStoreVersionSubmissions",
            "relationships": {
                "appStoreVersion": {
                    "data": {"type": "appStoreVersions", "id": version_id},
                },
            },
        }
    }
    try:
        client.post("/appStoreVersionSubmissions", body)
        print("  Submitted for App Review.")
        return
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 409:
            print("  Already submitted (409 Conflict) — nothing to do.")
            return
        if e.response is not None and e.response.status_code in (403, 405):
            try:
                print(f"  {e.response.status_code} response: {e.response.json()}")
            except Exception:
                print(f"  {e.response.status_code} response: {e.response.text[:500]}")
            print("  Legacy endpoint failed, trying reviewSubmissions API...")
        else:
            raise
    # Newer App Store Connect review submission API
    if not app_id:
        ver_data = client.get(f"/appStoreVersions/{version_id}",
                              **{"include": "app"})
        app_id = ver_data["included"][0]["id"]
    print(f"  Creating reviewSubmission for app {app_id}...")
    sub = client.post("/reviewSubmissions", {
        "data": {
            "type": "reviewSubmissions",
            "attributes": {"platform": PLATFORM},
            "relationships": {
                "app": {"data": {"type": "apps", "id": app_id}},
            },
        }
    })
    sub_id = sub["data"]["id"]
    print(f"  Review submission created: {sub_id}")
    # Add the version as an item
    client.post("/reviewSubmissionItems", {
        "data": {
            "type": "reviewSubmissionItems",
            "relationships": {
                "reviewSubmission": {
                    "data": {"type": "reviewSubmissions", "id": sub_id},
                },
                "appStoreVersion": {
                    "data": {"type": "appStoreVersions", "id": version_id},
                },
            },
        }
    })
    print(f"  Added version {version_id} to submission")
    # Confirm
    client.patch(f"/reviewSubmissions/{sub_id}", {
        "data": {
            "type": "reviewSubmissions",
            "id": sub_id,
            "attributes": {"submitted": True},
        }
    })
    print("  Submitted for App Review (via reviewSubmissions API).")


def main() -> int:
    p = argparse.ArgumentParser(description="Submit a MAS build for App Review")
    p.add_argument("--version", required=True, help="Marketing version (e.g. 1.6.0)")
    p.add_argument("--build-number", required=True, help="CFBundleVersion (github.run_number)")
    p.add_argument("--whats-new", required=True, help="'What's New' text for the listing")
    p.add_argument("--whats-new-translations",
                   help="JSON file mapping ASC locale codes to translated "
                        "'What's New' text (locales not in the file fall back "
                        "to --whats-new)")
    args = p.parse_args()

    key_id = os.environ.get("ASC_KEY_ID")
    issuer_id = os.environ.get("ASC_ISSUER_ID")
    key_b64 = os.environ.get("ASC_API_KEY_P8_BASE64")
    if not all([key_id, issuer_id, key_b64]):
        sys.exit("ASC_KEY_ID, ASC_ISSUER_ID, and ASC_API_KEY_P8_BASE64 must be set")

    translations = None
    if args.whats_new_translations:
        with open(args.whats_new_translations, encoding="utf-8") as f:
            translations = json.load(f)
        print(f"Loaded translations for {len(translations)} locales")

    key_pem = base64.b64decode(key_b64)
    client = ASCClient(key_id, issuer_id, key_pem)

    app_id = find_app(client)
    build_id = wait_for_build(client, app_id, args.version, args.build_number)
    version_id = find_or_create_version(client, app_id, args.version)
    set_build(client, version_id, build_id)
    set_whats_new(client, version_id, args.whats_new, translations)
    submit_for_review(client, version_id, app_id)

    print("\nMac App Store submission complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
