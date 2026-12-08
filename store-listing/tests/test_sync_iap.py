"""Offline unit tests for store_listing.sync_iap."""

from __future__ import annotations

import json
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from typing import Any
from unittest import mock

from store_listing import sync_iap as siap
from store_listing import sync_store_listing as ssl


def sample_common_json() -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "iosBundleIdentifier": "com.example.demo",
        "androidApplicationId": "com.example.demo",
        "basePricingCurrency": "JPY",
        "inAppPurchases": [
            {
                "productId": "com.example.demo.leaf.mini",
                "type": "consumable",
                "basePriceJpy": 100,
                "locales": {
                    "en-US": {
                        "displayName": "Sprout · 20 Leaf",
                        "description": "20 Leaf for Kokage Cloud AI tools",
                    },
                    "ja": {
                        "displayName": "芽吹き・言の葉 20",
                        "description": "Kokage Cloud の機能に使える言の葉 20",
                    },
                    "zh-Hans": {
                        "displayName": "新芽 · 言の葉 20",
                        "description": "用于 Kokage Cloud 功能的 20 言の葉",
                    },
                    "zh-Hant": {
                        "displayName": "新芽 · 言の葉 20",
                        "description": "用於 Kokage Cloud 功能的 20 言の葉",
                    },
                },
            },
            {
                "productId": "com.example.demo.leaf.small",
                "type": "consumable",
                "basePriceJpy": 500,
                "locales": {
                    "en-US": {
                        "displayName": "100 Leaf",
                        "description": "100 Leaf for Kokage Cloud AI tools",
                    },
                    "ja": {
                        "displayName": "言の葉 100",
                        "description": "Kokage Cloud の機能に使える言の葉 100",
                    },
                    "zh-Hans": {
                        "displayName": "言の葉 100",
                        "description": "用于 Kokage Cloud 功能的 100 言の葉",
                    },
                    "zh-Hant": {
                        "displayName": "言の葉 100",
                        "description": "用於 Kokage Cloud 功能的 100 言の葉",
                    },
                },
            },
            {
                "productId": "com.example.demo.leaf.medium",
                "type": "consumable",
                "basePriceJpy": 1500,
                "locales": {
                    "en-US": {
                        "displayName": "500 Leaf",
                        "description": "500 Leaf for Kokage Cloud AI tools",
                    },
                    "ja": {
                        "displayName": "言の葉 500",
                        "description": "Kokage Cloud の機能に使える言の葉 500",
                    },
                    "zh-Hans": {
                        "displayName": "言の葉 500",
                        "description": "用于 Kokage Cloud 功能的 500 言の葉",
                    },
                    "zh-Hant": {
                        "displayName": "言の葉 500",
                        "description": "用於 Kokage Cloud 功能的 500 言の葉",
                    },
                },
            },
            {
                "productId": "com.example.demo.leaf.large",
                "type": "consumable",
                "basePriceJpy": 5000,
                "locales": {
                    "en-US": {
                        "displayName": "2,000 Leaf",
                        "description": "2,000 Leaf for Kokage Cloud AI tools",
                    },
                    "ja": {
                        "displayName": "言の葉 2,000",
                        "description": "Kokage Cloud の機能に使える言の葉 2,000",
                    },
                    "zh-Hans": {
                        "displayName": "言の葉 2,000",
                        "description": "用于 Kokage Cloud 功能的 2,000 言の葉",
                    },
                    "zh-Hant": {
                        "displayName": "言の葉 2,000",
                        "description": "用於 Kokage Cloud 功能的 2,000 言の葉",
                    },
                },
            },
        ],
    }


def write_repo(tmp: Path, doc: dict[str, Any]) -> Path:
    meta = tmp / "store" / "metadata"
    meta.mkdir(parents=True, exist_ok=True)
    (meta / "common.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return tmp


class FakeAscServer:
    def __init__(self, *, app_id: str = "app_100", bundle_id: str = "com.example.demo") -> None:
        self.app_id = app_id
        self.bundle_id = bundle_id
        self.territories = ["JPN", "USA", "CAN", "DEU", "GBR"]
        self.next_id = 1
        self.iaps: dict[str, dict[str, Any]] = {}
        self.locs: dict[str, dict[str, dict[str, Any]]] = {}
        self.avail: dict[str, dict[str, Any]] = {}
        self.prices: dict[str, dict[str, Any]] = {}
        self.writes = 0

    def transport(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
    ) -> tuple[int, bytes]:
        del headers, timeout
        parsed = urllib.parse.urlsplit(url)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        if method in ("POST", "PATCH", "DELETE"):
            self.writes += 1

        def ok(obj: dict[str, Any], code: int = 200) -> tuple[int, bytes]:
            return code, json.dumps(obj).encode("utf-8")

        if method == "GET" and path == "/v1/apps":
            return ok(
                {
                    "data": [
                        {
                            "type": "apps",
                            "id": self.app_id,
                            "attributes": {"bundleId": self.bundle_id, "name": "Demo App"},
                        }
                    ]
                }
            )

        if method == "GET" and path == "/v1/territories":
            return ok({"data": [{"type": "territories", "id": t} for t in self.territories]})

        if method == "GET" and path == f"/v1/apps/{self.app_id}/inAppPurchasesV2":
            return ok({"data": list(self.iaps.values())})

        if method == "POST" and path == "/v2/inAppPurchases":
            req = json.loads(body.decode("utf-8"))["data"]
            iap_id = f"iap_{self.next_id}"
            self.next_id += 1
            attrs = dict(req["attributes"])
            attrs["state"] = "MISSING_METADATA"
            rec = {"type": "inAppPurchases", "id": iap_id, "attributes": attrs}
            self.iaps[iap_id] = rec
            self.locs[iap_id] = {}
            return ok({"data": rec}, 201)

        if method == "GET" and path.startswith("/v2/inAppPurchases/") and path.endswith(
            "/inAppPurchaseLocalizations"
        ):
            iap_id = path.split("/")[3]
            return ok({"data": list(self.locs.get(iap_id, {}).values())})

        if method == "POST" and path == "/v1/inAppPurchaseLocalizations":
            req = json.loads(body.decode("utf-8"))["data"]
            iap_id = req["relationships"]["inAppPurchaseV2"]["data"]["id"]
            loc_id = f"loc_{self.next_id}"
            self.next_id += 1
            rec = {
                "type": "inAppPurchaseLocalizations",
                "id": loc_id,
                "attributes": dict(req["attributes"]),
            }
            self.locs.setdefault(iap_id, {})[loc_id] = rec
            return ok({"data": rec}, 201)

        if method == "PATCH" and path.startswith("/v1/inAppPurchaseLocalizations/"):
            loc_id = path.split("/")[3]
            req = json.loads(body.decode("utf-8"))["data"]
            for loc_map in self.locs.values():
                if loc_id in loc_map:
                    loc_map[loc_id]["attributes"].update(req["attributes"])
                    return ok({"data": loc_map[loc_id]})
            return 404, b'{"errors":[{"detail":"not found"}]}'

        if method == "GET" and path.startswith("/v2/inAppPurchases/") and path.endswith(
            "/inAppPurchaseAvailability"
        ):
            iap_id = path.split("/")[3]
            if iap_id not in self.avail:
                return 404, b'{"errors":[{"detail":"not found"}]}'
            av = self.avail[iap_id]
            return ok(
                {
                    "data": {
                        "type": "inAppPurchaseAvailabilities",
                        "id": iap_id,
                        "attributes": {
                            "availableInNewTerritories": av["availableInNewTerritories"]
                        },
                    }
                }
            )

        if method == "GET" and path.startswith("/v1/inAppPurchaseAvailabilities/") and path.endswith(
            "/availableTerritories"
        ):
            iap_id = path.split("/")[3]
            terrs = self.avail[iap_id]["territories"]
            return ok({"data": [{"type": "territories", "id": t} for t in terrs]})

        if method == "POST" and path == "/v1/inAppPurchaseAvailabilities":
            req = json.loads(body.decode("utf-8"))["data"]
            iap_id = req["relationships"]["inAppPurchase"]["data"]["id"]
            terrs = [t["id"] for t in req["relationships"]["availableTerritories"]["data"]]
            self.avail[iap_id] = {
                "availableInNewTerritories": req["attributes"]["availableInNewTerritories"],
                "territories": terrs,
            }
            return ok({"data": {"type": "inAppPurchaseAvailabilities", "id": iap_id}}, 201)

        if method == "GET" and path.startswith("/v2/inAppPurchases/") and path.endswith(
            "/pricePoints"
        ):
            iap_id = path.split("/")[3]
            page = qs.get("page", ["1"])[0]
            if page == "1":
                return ok(
                    {
                        "data": [
                            {
                                "type": "inAppPurchasePricePoints",
                                "id": f"pp_{iap_id}_100",
                                "attributes": {"customerPrice": "100", "proceeds": "85"},
                            },
                            {
                                "type": "inAppPurchasePricePoints",
                                "id": f"pp_{iap_id}_500",
                                "attributes": {"customerPrice": "500", "proceeds": "425"},
                            },
                        ],
                        "links": {
                            "next": f"https://api.appstoreconnect.apple.com/v2/inAppPurchases/{iap_id}/pricePoints?filter%5Bterritory%5D=JPN&page=2"
                        },
                    }
                )
            return ok(
                {
                    "data": [
                        {
                            "type": "inAppPurchasePricePoints",
                            "id": f"pp_{iap_id}_1500",
                            "attributes": {"customerPrice": "1500.0", "proceeds": "1275"},
                        },
                        {
                            "type": "inAppPurchasePricePoints",
                            "id": f"pp_{iap_id}_5000",
                            "attributes": {"customerPrice": "5000", "proceeds": "4250"},
                        },
                    ]
                }
            )

        if method == "POST" and path == "/v1/inAppPurchasePriceSchedules":
            doc = json.loads(body.decode("utf-8"))
            iap_id = doc["data"]["relationships"]["inAppPurchase"]["data"]["id"]
            base_t = doc["data"]["relationships"]["baseTerritory"]["data"]["id"]
            inc = doc["included"][0]
            pp_id = inc["relationships"]["inAppPurchasePricePoint"]["data"]["id"]
            price_str = pp_id.rsplit("_", 1)[-1]
            self.prices[iap_id] = {
                "baseTerritory": base_t,
                "pricePointId": pp_id,
                "customerPrice": price_str,
            }
            return ok({"data": {"type": "inAppPurchasePriceSchedules", "id": iap_id}}, 201)

        if method == "GET" and path.startswith("/v2/inAppPurchases/") and path.endswith(
            "/iapPriceSchedule"
        ):
            iap_id = path.split("/")[3]
            if iap_id not in self.prices:
                return 404, b'{"errors":[{"detail":"not found"}]}'
            pr = self.prices[iap_id]
            return ok(
                {
                    "data": {
                        "type": "inAppPurchasePriceSchedules",
                        "id": iap_id,
                        "relationships": {
                            "baseTerritory": {"data": {"type": "territories", "id": pr["baseTerritory"]}}
                        },
                    }
                }
            )

        if method == "GET" and path.startswith("/v1/inAppPurchasePriceSchedules/") and path.endswith(
            "/manualPrices"
        ):
            assert qs.get("filter[territory]") == ["JPN"]
            iap_id = path.split("/")[3]
            pr = self.prices[iap_id]
            return ok(
                {
                    "data": [
                        {
                            "type": "inAppPurchasePrices",
                            "id": f"mp_{iap_id}",
                            "attributes": {"startDate": None},
                            "relationships": {
                                "inAppPurchasePricePoint": {
                                    "data": {
                                        "type": "inAppPurchasePricePoints",
                                        "id": pr["pricePointId"],
                                    }
                                }
                            },
                        }
                    ],
                    "included": [
                        {
                            "type": "inAppPurchasePricePoints",
                            "id": pr["pricePointId"],
                            "attributes": {"customerPrice": pr["customerPrice"]},
                        }
                    ],
                }
            )

        raise AssertionError(f"Unexpected ASC request: {method} {url}")


class FakeGooglePlayServer:
    def __init__(
        self,
        *,
        package_name: str = "com.example.demo",
        forbid_convert_on_target: bool = False,
    ) -> None:
        self.package_name = package_name
        self.forbid_convert_on_target = forbid_convert_on_target
        self.products: dict[str, dict[str, Any]] = {}
        self.writes = 0

    def transport(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
    ) -> tuple[int, bytes]:
        del headers, timeout
        parsed = urllib.parse.urlsplit(url)
        path = parsed.path

        if method == "POST" and parsed.netloc == "oauth2.googleapis.com":
            return 200, json.dumps({"access_token": "gp-fake-token", "expires_in": 3600}).encode("utf-8")

        if method == "POST" and path.endswith("/pricing:convertRegionPrices"):
            pkg = path.split("/")[4]
            if self.forbid_convert_on_target and pkg == self.package_name:
                return 403, b'{"error":{"code":403,"message":"The caller does not have permission"}}'
            req = json.loads(body.decode("utf-8"))
            units = req["price"]["units"]
            return 200, json.dumps(
                {
                    "regionVersion": {"version": "2026/01"},
                    "convertedRegionPrices": {
                        "JP": {"regionCode": "JP", "price": {"currencyCode": "JPY", "units": units}},
                        "US": {"regionCode": "US", "price": {"currencyCode": "USD", "units": "1", "nanos": 0}},
                    },
                    "convertedOtherRegionsPrice": {
                        "usdPrice": {"currencyCode": "USD", "units": "1", "nanos": 0},
                        "eurPrice": {"currencyCode": "EUR", "units": "1", "nanos": 0},
                    },
                }
            ).encode("utf-8")

        if method in ("PATCH", "POST"):
            self.writes += 1

        if method == "GET" and path == f"/androidpublisher/v3/applications/{self.package_name}/oneTimeProducts":
            if not self.products:
                return 204, b""
            return 200, json.dumps({"oneTimeProducts": list(self.products.values())}).encode("utf-8")

        prefix = f"/androidpublisher/v3/applications/{self.package_name}/onetimeproducts/"
        if method == "PATCH" and path.startswith(prefix):
            pid = urllib.parse.unquote(path[len(prefix) :])
            qs = urllib.parse.parse_qs(parsed.query)
            assert qs.get("allowMissing") == ["true"]
            assert qs.get("regionsVersion.version") == ["2026/01"]
            doc = json.loads(body.decode("utf-8"))
            assert "regionsVersion" not in doc, "regionsVersion is output-only"
            # Preserve existing purchaseOption states by ID; new ones start DRAFT.
            prev_states: dict[str, str] = {}
            if pid in self.products:
                for prev_po in self.products[pid].get("purchaseOptions") or []:
                    if isinstance(prev_po, dict) and prev_po.get("purchaseOptionId"):
                        prev_states[prev_po["purchaseOptionId"]] = prev_po.get("state", "DRAFT")
            for po in doc["purchaseOptions"]:
                po["state"] = prev_states.get(po["purchaseOptionId"], "DRAFT")
            self.products[pid] = doc
            return 200, json.dumps(doc).encode("utf-8")

        if method == "POST" and path == (
            f"/androidpublisher/v3/applications/{self.package_name}/oneTimeProducts/-/purchaseOptions:batchUpdateStates"
        ):
            doc = json.loads(body.decode("utf-8"))
            updated = []
            for req in doc["requests"]:
                act = req["activatePurchaseOptionRequest"]
                prod = self.products[act["productId"]]
                for po in prod["purchaseOptions"]:
                    if po["purchaseOptionId"] == act["purchaseOptionId"]:
                        po["state"] = "ACTIVE"
                updated.append(prod)
            return 200, json.dumps({"oneTimeProducts": updated}).encode("utf-8")

        raise AssertionError(f"Unexpected GooglePlay request: {method} {url}")


class TestOfflineValidation(unittest.TestCase):
    def test_valid_catalog_loads_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = write_repo(Path(td), sample_common_json())
            catalog = siap.load_iap_catalog(repo)
            self.assertEqual(catalog.ios_bundle_id, "com.example.demo")
            self.assertEqual(catalog.android_package, "com.example.demo")
            self.assertEqual(len(catalog.products), 4)
            self.assertEqual(catalog.products[0].reference_name, "Leaf Mini")
            self.assertEqual(catalog.products[3].reference_name, "Leaf Large")

    def test_rejects_overlong_description_and_bad_fields(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad = sample_common_json()
            bad["inAppPurchases"][0]["locales"]["en-US"]["description"] = "x" * 46
            with self.assertRaises(ssl.StoreSyncError):
                siap.load_iap_catalog(write_repo(Path(td), bad))

            bad_name = sample_common_json()
            bad_name["inAppPurchases"][0]["locales"]["en-US"]["displayName"] = "y" * 31
            with self.assertRaises(ssl.StoreSyncError):
                siap.load_iap_catalog(write_repo(Path(td), bad_name))

            bad_price = sample_common_json()
            bad_price["inAppPurchases"][0]["basePriceJpy"] = 0
            with self.assertRaises(ssl.StoreSyncError):
                siap.load_iap_catalog(write_repo(Path(td), bad_price))

            bad_dup = sample_common_json()
            bad_dup["inAppPurchases"][1]["productId"] = bad_dup["inAppPurchases"][0]["productId"]
            with self.assertRaises(ssl.StoreSyncError):
                siap.load_iap_catalog(write_repo(Path(td), bad_dup))

            bad_placeholder = sample_common_json()
            bad_placeholder["inAppPurchases"][0]["locales"]["en-US"]["description"] = "PENDING_COPY"
            with self.assertRaises(ssl.StoreSyncError):
                siap.load_iap_catalog(write_repo(Path(td), bad_placeholder))


class TestAppStoreIapSync(unittest.TestCase):
    def test_dry_run_apply_idempotency_and_drift_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            catalog = siap.load_iap_catalog(write_repo(Path(td), sample_common_json()))
            server = FakeAscServer()
            creds = ssl.AppStoreCredentials(
                key_path=Path("/tmp/fake.p8"),
                key_id="1234567890",
                issuer_id="00000000-0000-0000-0000-000000000000",
            )
            logs: list[str] = []
            with mock.patch.object(ssl, "sign_es256_jwt", return_value="fake-jwt"):
                syncer = siap.AppStoreIapSync(
                    credentials=creds,
                    ios_bundle_id=catalog.ios_bundle_id,
                    transport=server.transport,
                    log=logs.append,
                )

                self.assertFalse(syncer.sync(catalog, mode="verify"))
                self.assertTrue(syncer.sync(catalog, mode="dry-run"))
                self.assertEqual(server.writes, 0)

                self.assertTrue(syncer.sync(catalog, mode="apply"))
                self.assertEqual(len(server.iaps), 4)
                for iap_id in server.iaps:
                    self.assertEqual(len(server.locs[iap_id]), 4)
                    self.assertEqual(
                        server.avail[iap_id]["territories"], sorted(server.territories)
                    )
                    self.assertEqual(server.prices[iap_id]["baseTerritory"], "JPN")
                writes_after_apply = server.writes
                # 4 IAPs + 16 locs + 4 availabilities + 4 price schedules = 28 writes.
                self.assertEqual(writes_after_apply, 28)

                # Idempotent verify and second apply perform zero writes.
                self.assertTrue(syncer.sync(catalog, mode="verify"))
                self.assertTrue(syncer.sync(catalog, mode="apply"))
                self.assertEqual(server.writes, writes_after_apply)

                # Drift in a localization is detected and patched cleanly.
                first_iap = next(iter(server.iaps))
                first_loc = next(iter(server.locs[first_iap]))
                server.locs[first_iap][first_loc]["attributes"]["description"] = "Stale copy"
                self.assertFalse(syncer.sync(catalog, mode="verify"))
                self.assertTrue(syncer.sync(catalog, mode="apply"))
                self.assertEqual(server.writes, writes_after_apply + 1)

                # Non-consumable type drift blocks apply without mutating.
                server.iaps[first_iap]["attributes"]["inAppPurchaseType"] = "NON_CONSUMABLE"
                before = server.writes
                with self.assertRaises(ssl.StoreSyncError):
                    syncer.sync(catalog, mode="apply")
                self.assertEqual(server.writes, before)

    def test_explicit_asc_app_id_skips_apps_lookup_and_validates_format(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            catalog = siap.load_iap_catalog(write_repo(Path(td), sample_common_json()))
            server = FakeAscServer(app_id="6843923355")
            creds = ssl.AppStoreCredentials(
                key_path=Path("/tmp/fake.p8"),
                key_id="1234567890",
                issuer_id="00000000-0000-0000-0000-000000000000",
            )
            with self.assertRaises(ssl.StoreSyncError):
                siap.AppStoreIapSync(
                    credentials=creds,
                    ios_bundle_id=catalog.ios_bundle_id,
                    asc_app_id="not-numeric",
                )

            def transport_forbidding_apps(
                method: str,
                url: str,
                headers: dict[str, str],
                body: bytes | None,
                timeout: float,
            ) -> tuple[int, bytes]:
                if urllib.parse.urlsplit(url).path == "/v1/apps":
                    return 500, b'{"errors":[{"code":"UNEXPECTED_ERROR"}]}'
                return server.transport(method, url, headers, body, timeout)

            with mock.patch.object(ssl, "sign_es256_jwt", return_value="fake-jwt"):
                syncer = siap.AppStoreIapSync(
                    credentials=creds,
                    ios_bundle_id=catalog.ios_bundle_id,
                    asc_app_id="6843923355",
                    transport=transport_forbidding_apps,
                    log=lambda _: None,
                )
                self.assertTrue(syncer.sync(catalog, mode="dry-run"))
                self.assertEqual(server.writes, 0)


class TestGooglePlayIapSync(unittest.TestCase):
    def test_dry_run_apply_activation_idempotency_and_pricing_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            catalog = siap.load_iap_catalog(write_repo(Path(td), sample_common_json()))
            server = FakeGooglePlayServer(forbid_convert_on_target=True)
            creds = ssl.GooglePlayCredentials(
                service_account_path=Path("/tmp/fake-sa.json"),
                client_email="test@example.iam.gserviceaccount.com",
                private_key_pem="FAKE-KEY",
                token_uri="https://oauth2.googleapis.com/token",
            )
            logs: list[str] = []
            with mock.patch.object(ssl, "sign_rs256_jwt", return_value="fake-rs256"):
                syncer = siap.GooglePlayIapSync(
                    credentials=creds,
                    package_name=catalog.android_package,
                    pricing_source_package="com.example.reference",
                    transport=server.transport,
                    log=logs.append,
                )

                self.assertFalse(syncer.sync(catalog, mode="verify"))
                self.assertTrue(syncer.sync(catalog, mode="dry-run"))
                self.assertEqual(server.writes, 0)

                self.assertTrue(syncer.sync(catalog, mode="apply"))
                self.assertEqual(len(server.products), 4)
                for pid, prod in server.products.items():
                    self.assertEqual(len(prod["listings"]), 4)
                    po = prod["purchaseOptions"][0]
                    self.assertEqual(po["state"], "ACTIVE")
                    self.assertTrue(po["buyOption"]["legacyCompatible"])
                # 4 PATCHes + 1 batchUpdateStates = 5 writes.
                self.assertEqual(server.writes, 5)

                # Second verify and apply are no-ops.
                self.assertTrue(syncer.sync(catalog, mode="verify"))
                self.assertTrue(syncer.sync(catalog, mode="apply"))
                self.assertEqual(server.writes, 5)

                # Deactivating one purchase option is detected and re-activated.
                first_pid = catalog.products[0].product_id
                server.products[first_pid]["purchaseOptions"][0]["state"] = "INACTIVE"
                self.assertFalse(syncer.sync(catalog, mode="verify"))
                self.assertTrue(syncer.sync(catalog, mode="apply"))
                self.assertEqual(server.products[first_pid]["purchaseOptions"][0]["state"], "ACTIVE")
                self.assertEqual(server.writes, 6)

                # Extra pre-existing listings and purchaseOptions are preserved on PATCH.
                server.products[first_pid]["listings"].append(
                    {"languageCode": "ko-KR", "title": "Leaf 20", "description": "Existing KO"}
                )
                server.products[first_pid]["purchaseOptions"].append(
                    {"purchaseOptionId": "promo", "state": "ACTIVE", "buyOption": {}}
                )
                # Verify stays green when extra listings/options exist.
                self.assertTrue(syncer.sync(catalog, mode="verify"))
                # Trigger a listing update and confirm ko-KR and promo survive.
                for item in server.products[first_pid]["listings"]:
                    if item["languageCode"] == "en-US":
                        item["description"] = "Stale EN"
                self.assertTrue(syncer.sync(catalog, mode="apply"))
                langs = {item["languageCode"] for item in server.products[first_pid]["listings"]}
                po_ids = {po["purchaseOptionId"] for po in server.products[first_pid]["purchaseOptions"]}
                self.assertIn("ko-KR", langs)
                self.assertIn("promo", po_ids)

    def test_cli_check_mode_and_exclude_territory_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = write_repo(Path(td), sample_common_json())
            self.assertEqual(siap.main(["--repo-root", str(repo), "--mode", "check"]), 0)
            self.assertEqual(
                siap.main(["--repo-root", str(repo), "--mode", "check", "--exclude-territory", "BAD1"]),
                1,
            )


if __name__ == "__main__":
    unittest.main()
