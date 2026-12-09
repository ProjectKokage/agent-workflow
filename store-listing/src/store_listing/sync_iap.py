#!/usr/bin/env python3
"""Validate and synchronize consumable in-app purchases to App Store Connect
and Google Play Developer API from an app's `store/metadata/common.json`.

Uses only Python 3 standard library plus the shared credential discovery,
JWT signing, and bounded HTTPS transport in `store_listing.sync_store_listing`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.parse
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

from store_listing.sync_store_listing import (
    AppStoreConnectSync,
    AppStoreCredentials,
    GooglePlayCredentials,
    GooglePlaySync,
    HttpTransport,
    StoreHttpError,
    StoreSyncError,
    _load_json_object_file,
    _validate_android_package,
    default_http_transport,
    discover_app_store_credentials,
    discover_google_play_credentials,
)

ASC_IAP_DISPLAY_NAME_LIMIT = 30
ASC_IAP_DESCRIPTION_LIMIT = 45
ASC_IAP_REFERENCE_NAME_LIMIT = 64
ASC_IAP_EDITABLE_VERSION_STATES = frozenset(
    {
        "PREPARE_FOR_SUBMISSION",
        "MISSING_METADATA",
        "DEVELOPER_REJECTED",
        "REJECTED",
        "METADATA_REJECTED",
    }
)
PLAY_IAP_TITLE_LIMIT = 55
PLAY_IAP_DESCRIPTION_LIMIT = 200

APPLE_TO_PLAY_LOCALE: dict[str, str] = {
    "en-US": "en-US",
    "ja": "ja-JP",
    "zh-Hans": "zh-CN",
    "zh-Hant": "zh-TW",
}

PRODUCT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._]{1,127}$")
BUNDLE_ID_RE = re.compile(r"^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
ASC_APP_ID_RE = re.compile(r"^[0-9]{1,20}$")
TERRITORY_RE = re.compile(r"^[A-Z]{3}$")
PLACEHOLDER_RE = re.compile(r"(?:PENDING_[A-Z0-9_]+|<[A-Z0-9_]+>)")

PLAY_PURCHASE_OPTION_ID = "standard"
PLAY_WITHDRAWAL_RIGHT = "WITHDRAWAL_RIGHT_DIGITAL_CONTENT"
PLAY_LATENCY_TOLERANCE = "PRODUCT_UPDATE_LATENCY_TOLERANCE_LATENCY_SENSITIVE"
MAX_PLAY_PAGES = 50


@dataclass(frozen=True)
class IapLocaleCopy:
    apple_locale: str
    play_language_code: str
    display_name: str
    description: str


@dataclass(frozen=True)
class IapProductSpec:
    product_id: str
    reference_name: str
    product_type: str
    base_price_jpy: int
    locales: tuple[IapLocaleCopy, ...]


@dataclass(frozen=True)
class IapCatalog:
    ios_bundle_id: str
    android_package: str
    base_currency: str
    products: tuple[IapProductSpec, ...]


def _derive_reference_name(product_id: str, explicit: Any) -> str:
    if explicit is not None:
        return _check_clean_text(
            explicit,
            field=f"IAP {product_id} referenceName",
            max_len=ASC_IAP_REFERENCE_NAME_LIMIT,
        )
    if ".leaf." in product_id:
        _, tier = product_id.rsplit(".leaf.", 1)
        if not tier or not re.fullmatch(r"[a-z0-9_]+", tier):
            raise StoreSyncError(f"IAP {product_id}: invalid .leaf.<tier> suffix")
        name = f"Leaf {tier[0].upper()}{tier[1:]}"
    else:
        raise StoreSyncError(
            f"IAP {product_id}: set explicit referenceName or use <app>.leaf.<tier> productId"
        )
    if len(name) > ASC_IAP_REFERENCE_NAME_LIMIT:
        raise StoreSyncError(
            f"IAP {product_id}: referenceName exceeds {ASC_IAP_REFERENCE_NAME_LIMIT} chars: {name!r}"
        )
    return name


def _check_clean_text(value: Any, *, field: str, max_len: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise StoreSyncError(f"{field} must be a non-empty string")
    text = value.strip()
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise StoreSyncError(f"{field} contains control characters")
    if PLACEHOLDER_RE.search(text):
        raise StoreSyncError(f"{field} contains an unresolved placeholder: {text!r}")
    if len(text) > max_len:
        raise StoreSyncError(
            f"{field} exceeds {max_len} characters ({len(text)}/{max_len}): {text!r}"
        )
    return text


def load_iap_catalog(repo_root: Path) -> IapCatalog:
    common_path = repo_root / "store" / "metadata" / "common.json"
    if not common_path.is_file():
        raise StoreSyncError(f"Missing store metadata file: {common_path}")
    doc = _load_json_object_file(common_path)

    ios_bundle_id = doc.get("iosBundleIdentifier")
    if not isinstance(ios_bundle_id, str) or not BUNDLE_ID_RE.fullmatch(ios_bundle_id.strip()):
        raise StoreSyncError(f"Invalid iosBundleIdentifier in {common_path}: {ios_bundle_id!r}")
    ios_bundle_id = ios_bundle_id.strip()

    android_package = _validate_android_package(
        doc.get("androidApplicationId"), context=f"androidApplicationId in {common_path}"
    )

    base_currency = doc.get("basePricingCurrency")
    if base_currency != "JPY":
        raise StoreSyncError(
            f"Unsupported basePricingCurrency in {common_path}: {base_currency!r} (expected 'JPY')"
        )

    raw_iaps = doc.get("inAppPurchases")
    if not isinstance(raw_iaps, list) or not raw_iaps:
        raise StoreSyncError(f"Missing or empty inAppPurchases array in {common_path}")

    seen_ids: set[str] = set()
    products: list[IapProductSpec] = []
    for idx, entry in enumerate(raw_iaps):
        if not isinstance(entry, dict):
            raise StoreSyncError(f"inAppPurchases[{idx}] in {common_path} must be a JSON object")
        product_id = entry.get("productId")
        if not isinstance(product_id, str) or not PRODUCT_ID_RE.fullmatch(product_id.strip()):
            raise StoreSyncError(f"Invalid inAppPurchases[{idx}].productId: {product_id!r}")
        product_id = product_id.strip()
        if product_id in seen_ids:
            raise StoreSyncError(f"Duplicate productId in {common_path}: {product_id}")
        seen_ids.add(product_id)

        product_type = entry.get("type")
        if product_type != "consumable":
            raise StoreSyncError(
                f"IAP {product_id}: unsupported type {product_type!r} (expected 'consumable')"
            )

        base_price_jpy = entry.get("basePriceJpy")
        if isinstance(base_price_jpy, bool) or not isinstance(base_price_jpy, int) or base_price_jpy <= 0:
            raise StoreSyncError(
                f"IAP {product_id}: basePriceJpy must be a positive integer, got {base_price_jpy!r}"
            )

        reference_name = _derive_reference_name(product_id, entry.get("referenceName"))

        raw_locales = entry.get("locales")
        if not isinstance(raw_locales, dict) or not raw_locales:
            raise StoreSyncError(f"IAP {product_id}: missing or empty locales map")

        locale_entries: list[IapLocaleCopy] = []
        for locale_key in sorted(raw_locales.keys()):
            if locale_key not in APPLE_TO_PLAY_LOCALE:
                supported = ", ".join(sorted(APPLE_TO_PLAY_LOCALE))
                raise StoreSyncError(
                    f"IAP {product_id}: unsupported locale {locale_key!r} (supported: {supported})"
                )
            loc_obj = raw_locales[locale_key]
            if not isinstance(loc_obj, dict):
                raise StoreSyncError(f"IAP {product_id}.locales[{locale_key!r}] must be an object")
            display_name = _check_clean_text(
                loc_obj.get("displayName"),
                field=f"IAP {product_id} [{locale_key}] displayName",
                max_len=min(ASC_IAP_DISPLAY_NAME_LIMIT, PLAY_IAP_TITLE_LIMIT),
            )
            description = _check_clean_text(
                loc_obj.get("description"),
                field=f"IAP {product_id} [{locale_key}] description",
                max_len=min(ASC_IAP_DESCRIPTION_LIMIT, PLAY_IAP_DESCRIPTION_LIMIT),
            )
            locale_entries.append(
                IapLocaleCopy(
                    apple_locale=locale_key,
                    play_language_code=APPLE_TO_PLAY_LOCALE[locale_key],
                    display_name=display_name,
                    description=description,
                )
            )

        products.append(
            IapProductSpec(
                product_id=product_id,
                reference_name=reference_name,
                product_type=product_type,
                base_price_jpy=base_price_jpy,
                locales=tuple(locale_entries),
            )
        )

    return IapCatalog(
        ios_bundle_id=ios_bundle_id,
        android_package=android_package,
        base_currency=base_currency,
        products=tuple(products),
    )


def _prices_match_jpy(raw_customer_price: Any, target_jpy: int) -> bool:
    if not isinstance(raw_customer_price, str) or not raw_customer_price.strip():
        return False
    try:
        return Decimal(raw_customer_price.strip()) == Decimal(target_jpy)
    except InvalidOperation:
        return False


def _validate_exclude_territories(codes: list[str]) -> frozenset[str]:
    out: set[str] = set()
    for raw in codes:
        code = raw.strip().upper()
        if not TERRITORY_RE.fullmatch(code):
            raise StoreSyncError(
                f"Invalid --exclude-territory value {raw!r} (expected 3-letter code like DEU, GBR, KOR)"
            )
        out.add(code)
    return frozenset(out)


# ---------------------------------------------------------------------------
# App Store Connect IAP sync
# ---------------------------------------------------------------------------


@dataclass
class AscIapState:
    iap_id: str
    product_id: str
    reference_name: str
    iap_type: str
    state: str
    inspected_version_id: str | None
    inspected_version_state: str | None
    editable_version_id: str | None
    localizations: dict[str, tuple[str, str, str]]  # locale -> (loc_id, name, description)
    available_in_new_territories: bool | None
    available_territories: frozenset[str] | None
    base_territory: str | None
    manual_jpy_price: str | None


def _select_iap_version(
    versions: list[dict[str, Any]],
) -> tuple[str | None, str | None, str | None]:
    """Select (inspected_version_id, inspected_version_state, editable_version_id)."""
    parsed: list[tuple[int, str, str]] = []
    for item in versions:
        ver_id = item.get("id")
        if not isinstance(ver_id, str) or not ver_id.strip():
            continue
        attrs = item.get("attributes") or {}
        raw_num = attrs.get("version")
        try:
            ver_num = int(raw_num) if raw_num is not None and not isinstance(raw_num, bool) else 0
        except (TypeError, ValueError):
            ver_num = 0
        state = str(attrs.get("state") or "")
        parsed.append((ver_num, ver_id, state))
    if not parsed:
        return None, None, None
    parsed.sort(key=lambda entry: entry[0], reverse=True)
    for _, ver_id, state in parsed:
        if state in ASC_IAP_EDITABLE_VERSION_STATES:
            return ver_id, state, ver_id
    _, ver_id, state = parsed[0]
    return ver_id, state, None


class AppStoreIapSync:
    def __init__(
        self,
        *,
        credentials: AppStoreCredentials,
        ios_bundle_id: str,
        asc_app_id: str | None = None,
        exclude_territories: frozenset[str] = frozenset(),
        transport: HttpTransport = default_http_transport,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        log: Callable[[str], None] = print,
        base_url: str = "https://api.appstoreconnect.apple.com",
    ) -> None:
        self._asc = AppStoreConnectSync(
            credentials=credentials,
            ios_bundle_id=ios_bundle_id,
            transport=transport,
            clock=clock,
            sleep=sleep,
            log=log,
            base_url=base_url,
        )
        self._bundle_id = ios_bundle_id
        if asc_app_id is not None:
            cleaned = asc_app_id.strip()
            if not ASC_APP_ID_RE.fullmatch(cleaned):
                raise StoreSyncError(
                    f"Invalid --asc-app-id {asc_app_id!r} (expected numeric App Store Connect Apple ID)"
                )
            self._asc_app_id: str | None = cleaned
        else:
            self._asc_app_id = None
        self._exclude_territories = exclude_territories
        self._log = log

    def _resolve_app_id(self) -> tuple[str, str]:
        if self._asc_app_id is not None:
            return self._asc_app_id, self._bundle_id
        q = urllib.parse.urlencode({"filter[bundleId]": self._bundle_id, "limit": 5})
        apps = self._asc._get_all_data(f"/v1/apps?{q}")
        matches = [
            app for app in apps if (app.get("attributes") or {}).get("bundleId") == self._bundle_id
        ]
        if len(matches) != 1:
            raise StoreSyncError(
                f"Expected 1 App Store Connect app for bundleId={self._bundle_id!r}, found {len(matches)}"
            )
        app = matches[0]
        app_id = app.get("id")
        if not isinstance(app_id, str) or not app_id.strip():
            raise StoreSyncError(f"ASC app for {self._bundle_id} has empty id")
        app_name = str((app.get("attributes") or {}).get("name") or self._bundle_id)
        return app_id, app_name

    def _target_territories(self) -> list[str]:
        items = self._asc._get_all_data("/v1/territories?limit=200")
        all_codes = sorted({str(item["id"]) for item in items if isinstance(item.get("id"), str)})
        if not all_codes:
            raise StoreSyncError("ASC /v1/territories returned no territories")
        unknown = sorted(self._exclude_territories - set(all_codes))
        if unknown:
            raise StoreSyncError(
                f"Unknown --exclude-territory code(s) not in ASC territories: {', '.join(unknown)}"
            )
        target = [code for code in all_codes if code not in self._exclude_territories]
        if "JPN" not in target:
            raise StoreSyncError("JPN territory cannot be excluded when basePricingCurrency is JPY")
        return target

    def _list_version_localizations(self, version_id: str) -> dict[str, tuple[str, str, str]]:
        q_ver = urllib.parse.quote(version_id, safe="")
        locs: dict[str, tuple[str, str, str]] = {}
        for loc in self._asc._get_all_data(
            f"/v1/inAppPurchaseVersions/{q_ver}/localizations?limit=50"
        ):
            la = loc.get("attributes") or {}
            locale_code = la.get("locale")
            loc_id = loc.get("id")
            if isinstance(locale_code, str) and isinstance(loc_id, str):
                locs[locale_code] = (
                    loc_id,
                    str(la.get("name") or ""),
                    str(la.get("description") or ""),
                )
        return locs

    def _create_iap_version(self, iap_id: str) -> str:
        created = self._asc._post(
            "/v1/inAppPurchaseVersions",
            {
                "data": {
                    "type": "inAppPurchaseVersions",
                    "relationships": {
                        "inAppPurchase": {
                            "data": {"type": "inAppPurchases", "id": iap_id}
                        }
                    },
                }
            },
        )
        ver_id = str((created.get("data") or {}).get("id") or "")
        if not ver_id:
            raise StoreSyncError(
                f"ASC POST /v1/inAppPurchaseVersions returned empty id for IAP {iap_id}"
            )
        return ver_id

    def _inspect_existing(self, app_id: str, wanted_ids: set[str]) -> tuple[dict[str, AscIapState], list[str]]:
        q_app = urllib.parse.quote(app_id, safe="")
        raw_iaps = self._asc._get_all_data(f"/v1/apps/{q_app}/inAppPurchasesV2?limit=50")
        by_product_id: dict[str, list[dict[str, Any]]] = {}
        for item in raw_iaps:
            attrs = item.get("attributes") or {}
            pid = attrs.get("productId")
            if isinstance(pid, str) and pid in wanted_ids:
                by_product_id.setdefault(pid, []).append(item)

        mismatches: list[str] = []
        states: dict[str, AscIapState] = {}
        for pid, items in sorted(by_product_id.items()):
            if len(items) != 1:
                mismatches.append(f"ASC has {len(items)} IAPs for productId={pid}")
                continue
            item = items[0]
            iap_id = str(item.get("id") or "")
            attrs = item.get("attributes") or {}
            if not iap_id:
                mismatches.append(f"ASC IAP for productId={pid} has empty id")
                continue
            q_iap = urllib.parse.quote(iap_id, safe="")

            versions = self._asc._get_all_data(f"/v2/inAppPurchases/{q_iap}/versions?limit=50")
            inspected_ver_id, inspected_ver_state, editable_ver_id = _select_iap_version(versions)
            locs = (
                self._list_version_localizations(inspected_ver_id)
                if inspected_ver_id is not None
                else {}
            )

            avail_new: bool | None = None
            avail_terrs: frozenset[str] | None = None
            st_av, av_doc = self._asc._request(
                "GET",
                f"/v2/inAppPurchases/{q_iap}/inAppPurchaseAvailability",
                allow_statuses=(404,),
            )
            if st_av == 200 and av_doc and isinstance(av_doc.get("data"), dict):
                av_data = av_doc["data"]
                av_id = av_data.get("id")
                av_attrs = av_data.get("attributes") or {}
                if isinstance(av_attrs.get("availableInNewTerritories"), bool):
                    avail_new = av_attrs["availableInNewTerritories"]
                if isinstance(av_id, str) and av_id:
                    q_av = urllib.parse.quote(av_id, safe="")
                    t_items = self._asc._get_all_data(
                        f"/v1/inAppPurchaseAvailabilities/{q_av}/availableTerritories?limit=200"
                    )
                    avail_terrs = frozenset(
                        str(t["id"]) for t in t_items if isinstance(t.get("id"), str)
                    )

            base_territory: str | None = None
            manual_jpy_price: str | None = None
            st_sc, sc_doc = self._asc._request(
                "GET",
                f"/v2/inAppPurchases/{q_iap}/iapPriceSchedule?include=baseTerritory",
                allow_statuses=(404,),
            )
            if st_sc == 200 and sc_doc and isinstance(sc_doc.get("data"), dict):
                sc_data = sc_doc["data"]
                sched_id = sc_data.get("id")
                bt_rel = ((sc_data.get("relationships") or {}).get("baseTerritory") or {}).get("data")
                if isinstance(bt_rel, dict) and isinstance(bt_rel.get("id"), str):
                    base_territory = bt_rel["id"]
                if isinstance(sched_id, str) and sched_id:
                    q_sched = urllib.parse.quote(sched_id, safe="")
                    mp_q = urllib.parse.urlencode(
                        {
                            "filter[territory]": "JPN",
                            "include": "inAppPurchasePricePoint",
                            "limit": 50,
                        }
                    )
                    st_mp, mp_doc = self._asc._request(
                        "GET",
                        f"/v1/inAppPurchasePriceSchedules/{q_sched}/manualPrices?{mp_q}",
                        allow_statuses=(404,),
                    )
                    if st_mp == 200 and mp_doc:
                        pp_map: dict[str, dict[str, Any]] = {}
                        for inc in mp_doc.get("included") or []:
                            if inc.get("type") == "inAppPurchasePricePoints" and isinstance(
                                inc.get("id"), str
                            ):
                                pp_map[inc["id"]] = inc.get("attributes") or {}
                        for entry in mp_doc.get("data") or []:
                            ea = entry.get("attributes") or {}
                            if ea.get("startDate") is not None or ea.get("endDate") is not None:
                                continue
                            pp_rel = (
                                (entry.get("relationships") or {}).get("inAppPurchasePricePoint")
                                or {}
                            ).get("data")
                            if isinstance(pp_rel, dict) and pp_rel.get("id") in pp_map:
                                cp = pp_map[pp_rel["id"]].get("customerPrice")
                                if isinstance(cp, str):
                                    manual_jpy_price = cp
                                    break

            states[pid] = AscIapState(
                iap_id=iap_id,
                product_id=pid,
                reference_name=str(attrs.get("name") or ""),
                iap_type=str(attrs.get("inAppPurchaseType") or ""),
                state=str(attrs.get("state") or ""),
                inspected_version_id=inspected_ver_id,
                inspected_version_state=inspected_ver_state,
                editable_version_id=editable_ver_id,
                localizations=locs,
                available_in_new_territories=avail_new,
                available_territories=avail_terrs,
                base_territory=base_territory,
                manual_jpy_price=manual_jpy_price,
            )

        return states, mismatches

    def _find_jpn_price_point(self, iap_id: str, target_jpy: int) -> str:
        q_iap = urllib.parse.quote(iap_id, safe="")
        q = urllib.parse.urlencode({"filter[territory]": "JPN", "limit": 200})
        points = self._asc._get_all_data(f"/v2/inAppPurchases/{q_iap}/pricePoints?{q}")
        for pt in points:
            attrs = pt.get("attributes") or {}
            if _prices_match_jpy(attrs.get("customerPrice"), target_jpy):
                pt_id = pt.get("id")
                if isinstance(pt_id, str) and pt_id:
                    return pt_id
        raise StoreSyncError(
            f"No App Store Connect JPN price point found matching JPY {target_jpy} for IAP {iap_id}"
        )

    def _compute_plan(
        self,
        catalog: IapCatalog,
        existing: dict[str, AscIapState],
        target_territories: frozenset[str],
        initial_mismatches: list[str],
    ) -> dict[str, Any]:
        mismatches = list(initial_mismatches)
        actions: list[dict[str, Any]] = []
        for spec in catalog.products:
            cur = existing.get(spec.product_id)
            if cur is None:
                actions.append(
                    {
                        "spec": spec,
                        "create_iap": True,
                        "create_version": False,
                        "create_locs": list(spec.locales),
                        "update_locs": [],
                        "set_availability": True,
                        "set_price": True,
                    }
                )
                continue

            if cur.iap_type != "CONSUMABLE":
                mismatches.append(
                    f"ASC IAP {cur.iap_id} ({spec.product_id}) has type={cur.iap_type!r} (expected 'CONSUMABLE')"
                )
                continue

            create_locs: list[IapLocaleCopy] = []
            update_locs: list[tuple[str, IapLocaleCopy]] = []
            for loc in spec.locales:
                existing_loc = cur.localizations.get(loc.apple_locale)
                if existing_loc is None:
                    create_locs.append(loc)
                else:
                    loc_id, cur_name, cur_desc = existing_loc
                    if cur_name != loc.display_name or cur_desc != loc.description:
                        update_locs.append((loc_id, loc))

            create_version = False
            if create_locs or update_locs:
                if cur.editable_version_id is not None:
                    create_version = False
                elif cur.inspected_version_state in (None, "APPROVED"):
                    create_version = True
                else:
                    mismatches.append(
                        f"ASC IAP {cur.iap_id} ({spec.product_id}) version is locked in state={cur.inspected_version_state!r}"
                    )
                    continue

            avail_matches = (
                cur.available_in_new_territories is True
                and cur.available_territories == target_territories
            )
            price_matches = cur.base_territory == "JPN" and _prices_match_jpy(
                cur.manual_jpy_price, spec.base_price_jpy
            )

            if create_locs or update_locs or not avail_matches or not price_matches:
                actions.append(
                    {
                        "spec": spec,
                        "existing": cur,
                        "create_iap": False,
                        "create_version": create_version,
                        "create_locs": create_locs,
                        "update_locs": update_locs,
                        "set_availability": not avail_matches,
                        "set_price": not price_matches,
                    }
                )

        return {"mismatches": mismatches, "actions": actions}

    def sync(self, catalog: IapCatalog, *, mode: str) -> bool:
        app_id, app_name = self._resolve_app_id()
        target_territories_list = self._target_territories()
        target_territories = frozenset(target_territories_list)
        wanted = {p.product_id for p in catalog.products}
        existing, init_mismatches = self._inspect_existing(app_id, wanted)
        plan = self._compute_plan(catalog, existing, target_territories, init_mismatches)

        self._log(
            f"[app-store] App: {app_name} ({self._bundle_id}, id={app_id}), "
            f"territories={len(target_territories_list)}, products={len(catalog.products)}"
        )
        for spec in catalog.products:
            cur = existing.get(spec.product_id)
            if cur:
                self._log(
                    f"  = {spec.product_id}: id={cur.iap_id} state={cur.state} "
                    f"locs={len(cur.localizations)} price={cur.base_territory}:{cur.manual_jpy_price} "
                    f"terrs={len(cur.available_territories) if cur.available_territories is not None else 'unset'}"
                )
            else:
                self._log(f"  + {spec.product_id}: missing (will create {spec.reference_name!r}, JPY {spec.base_price_jpy})")

        for mismatch in plan["mismatches"]:
            self._log(f"  ! MISMATCH: {mismatch}")

        for act in plan["actions"]:
            spec: IapProductSpec = act["spec"]
            parts: list[str] = []
            if act["create_iap"]:
                parts.append("create IAP")
            if act["create_version"]:
                parts.append("create draft version")
            if act["create_locs"]:
                parts.append(f"create {len(act['create_locs'])} loc(s)")
            if act["update_locs"]:
                parts.append(f"update {len(act['update_locs'])} loc(s)")
            if act["set_availability"]:
                parts.append(f"set availability ({len(target_territories_list)} territories)")
            if act["set_price"]:
                parts.append(f"set JPN price JPY {spec.base_price_jpy}")
            self._log(f"  -> {spec.product_id}: {', '.join(parts)}")

        in_sync = not plan["mismatches"] and not plan["actions"]
        if mode == "verify":
            self._log(f"[app-store] Status: {'in sync' if in_sync else 'out of sync'}")
            return in_sync

        if mode == "dry-run":
            if plan["mismatches"]:
                self._log("[app-store] Status: blocked by mismatches")
                return False
            self._log(
                "[app-store] Status: "
                + ("already in sync" if in_sync else "dry run (pass --mode apply to apply)")
            )
            return True

        if mode != "apply":
            raise StoreSyncError(f"Unsupported ASC IAP mode: {mode!r}")

        if plan["mismatches"]:
            raise StoreSyncError(
                "Refusing to apply App Store Connect IAP changes while mismatches exist:\n  - "
                + "\n  - ".join(plan["mismatches"])
            )
        if in_sync:
            self._log("[app-store] Status: already in sync (no changes made)")
            return True

        for act in plan["actions"]:
            spec = act["spec"]
            create_locs: list[IapLocaleCopy] = list(act["create_locs"])
            update_locs: list[tuple[str, IapLocaleCopy]] = list(act["update_locs"])
            target_ver_id: str | None = None

            if act["create_iap"]:
                created = self._asc._post(
                    "/v2/inAppPurchases",
                    {
                        "data": {
                            "type": "inAppPurchases",
                            "attributes": {
                                "name": spec.reference_name,
                                "productId": spec.product_id,
                                "inAppPurchaseType": "CONSUMABLE",
                                "familySharable": False,
                            },
                            "relationships": {
                                "app": {"data": {"type": "apps", "id": app_id}}
                            },
                        }
                    },
                )
                iap_id = str((created.get("data") or {}).get("id") or "")
                if not iap_id:
                    raise StoreSyncError(f"ASC POST /v2/inAppPurchases returned empty id for {spec.product_id}")
                self._log(f"  [applied] Created IAP {spec.product_id} -> id={iap_id}")
                q_new_iap = urllib.parse.quote(iap_id, safe="")
                new_versions = self._asc._get_all_data(
                    f"/v2/inAppPurchases/{q_new_iap}/versions?limit=50"
                )
                _, _, target_ver_id = _select_iap_version(new_versions)
                if target_ver_id is None:
                    target_ver_id = self._create_iap_version(iap_id)
            else:
                iap_id = act["existing"].iap_id
                if act["create_version"]:
                    target_ver_id = self._create_iap_version(iap_id)
                    self._log(
                        f"  [applied] Created draft IAP version for {spec.product_id} -> id={target_ver_id}"
                    )
                    cloned_locs = self._list_version_localizations(target_ver_id)
                    create_locs = []
                    update_locs = []
                    for loc in spec.locales:
                        existing_loc = cloned_locs.get(loc.apple_locale)
                        if existing_loc is None:
                            create_locs.append(loc)
                        else:
                            loc_id, cur_name, cur_desc = existing_loc
                            if cur_name != loc.display_name or cur_desc != loc.description:
                                update_locs.append((loc_id, loc))
                elif create_locs or update_locs:
                    target_ver_id = act["existing"].editable_version_id

            if (create_locs or update_locs) and target_ver_id is None:
                raise StoreSyncError(
                    f"ASC IAP {iap_id} ({spec.product_id}) has no editable inAppPurchaseVersion"
                )

            for loc in create_locs:
                self._asc._post(
                    "/v2/inAppPurchaseLocalizations",
                    {
                        "data": {
                            "type": "inAppPurchaseLocalizations",
                            "attributes": {
                                "locale": loc.apple_locale,
                                "name": loc.display_name,
                                "description": loc.description,
                            },
                            "relationships": {
                                "version": {
                                    "data": {
                                        "type": "inAppPurchaseVersions",
                                        "id": target_ver_id,
                                    }
                                }
                            },
                        }
                    },
                )
            for loc_id, loc in update_locs:
                q_loc = urllib.parse.quote(loc_id, safe="")
                self._asc._patch(
                    f"/v2/inAppPurchaseLocalizations/{q_loc}",
                    {
                        "data": {
                            "type": "inAppPurchaseLocalizations",
                            "id": loc_id,
                            "attributes": {
                                "name": loc.display_name,
                                "description": loc.description,
                            },
                        }
                    },
                )
            if create_locs or update_locs:
                self._log(
                    f"  [applied] Synced localizations for {spec.product_id} "
                    f"(+{len(create_locs)} / ~{len(update_locs)})"
                )

            if act["set_availability"]:
                self._asc._post(
                    "/v1/inAppPurchaseAvailabilities",
                    {
                        "data": {
                            "type": "inAppPurchaseAvailabilities",
                            "attributes": {"availableInNewTerritories": True},
                            "relationships": {
                                "inAppPurchase": {
                                    "data": {"type": "inAppPurchases", "id": iap_id}
                                },
                                "availableTerritories": {
                                    "data": [
                                        {"type": "territories", "id": code}
                                        for code in target_territories_list
                                    ]
                                },
                            },
                        }
                    },
                )
                self._log(
                    f"  [applied] Set territory availability for {spec.product_id} "
                    f"({len(target_territories_list)} territories)"
                )

            if act["set_price"]:
                pp_id = self._find_jpn_price_point(iap_id, spec.base_price_jpy)
                placeholder_id = "${price1}"
                self._asc._post(
                    "/v1/inAppPurchasePriceSchedules",
                    {
                        "data": {
                            "type": "inAppPurchasePriceSchedules",
                            "relationships": {
                                "inAppPurchase": {
                                    "data": {"type": "inAppPurchases", "id": iap_id}
                                },
                                "baseTerritory": {"data": {"type": "territories", "id": "JPN"}},
                                "manualPrices": {
                                    "data": [
                                        {"type": "inAppPurchasePrices", "id": placeholder_id}
                                    ]
                                },
                            },
                        },
                        "included": [
                            {
                                "type": "inAppPurchasePrices",
                                "id": placeholder_id,
                                "attributes": {"startDate": None},
                                "relationships": {
                                    "inAppPurchasePricePoint": {
                                        "data": {
                                            "type": "inAppPurchasePricePoints",
                                            "id": pp_id,
                                        }
                                    }
                                },
                            }
                        ],
                    },
                )
                self._log(
                    f"  [applied] Set JPN price schedule for {spec.product_id} -> JPY {spec.base_price_jpy}"
                )

        # Read-back verification.
        post_existing, post_mismatches = self._inspect_existing(app_id, wanted)
        post_plan = self._compute_plan(catalog, post_existing, target_territories, post_mismatches)
        if post_plan["mismatches"] or post_plan["actions"]:
            raise StoreSyncError(
                f"App Store Connect read-back verification failed for {self._bundle_id}: "
                f"mismatches={post_plan['mismatches']!r}, remaining_actions={len(post_plan['actions'])}"
            )
        self._log("[app-store] Verified read-back:")
        for spec in catalog.products:
            cur = post_existing[spec.product_id]
            self._log(
                f"  = {spec.product_id}: id={cur.iap_id} state={cur.state} "
                f"locs={len(cur.localizations)} price={cur.base_territory}:{cur.manual_jpy_price} "
                f"terrs={len(cur.available_territories or ())}"
            )
        self._log("[app-store] Status: applied and verified in sync")
        return True


# ---------------------------------------------------------------------------
# Google Play One-Time Product sync
# ---------------------------------------------------------------------------


def _money_units_equal(money: Any, currency: str, units_int: int) -> bool:
    if not isinstance(money, dict):
        return False
    if money.get("currencyCode") != currency:
        return False
    units = str(money.get("units") or "0")
    nanos = int(money.get("nanos") or 0)
    return units == str(units_int) and nanos == 0


class GooglePlayIapSync:
    def __init__(
        self,
        *,
        credentials: GooglePlayCredentials,
        package_name: str,
        pricing_source_package: str | None = None,
        transport: HttpTransport = default_http_transport,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        log: Callable[[str], None] = print,
        api_base_url: str = "https://androidpublisher.googleapis.com",
    ) -> None:
        self._gp = GooglePlaySync(
            credentials=credentials,
            package_name=package_name,
            transport=transport,
            clock=clock,
            sleep=sleep,
            log=log,
            api_base_url=api_base_url,
        )
        self._package_name = self._gp.package_name
        self._pricing_source_package = (
            _validate_android_package(
                pricing_source_package, context="--play-pricing-source-package"
            )
            if pricing_source_package
            else None
        )
        self._log = log

    def _list_one_time_products(self) -> dict[str, dict[str, Any]]:
        products: dict[str, dict[str, Any]] = {}
        page_token: str | None = None
        seen_tokens: set[str] = set()
        for _ in range(MAX_PLAY_PAGES):
            query = "pageSize=50"
            if page_token:
                query += f"&pageToken={urllib.parse.quote(page_token, safe='')}"
            doc = self._gp._json_request(
                "GET",
                f"/androidpublisher/v3/applications/{self._package_name}/oneTimeProducts?{query}",
            )
            if not doc:
                break
            for item in doc.get("oneTimeProducts") or []:
                pid = item.get("productId")
                if isinstance(pid, str) and pid:
                    products[pid] = item
            nxt = doc.get("nextPageToken")
            if isinstance(nxt, str) and nxt:
                if nxt in seen_tokens:
                    raise StoreSyncError("Google Play oneTimeProducts pagination loop detected")
                seen_tokens.add(nxt)
                page_token = nxt
            else:
                break
        else:
            raise StoreSyncError("Google Play oneTimeProducts exceeded pagination limit")
        return products

    def _convert_region_prices(
        self, base_price_jpy: int
    ) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
        payload = {"price": {"currencyCode": "JPY", "units": str(base_price_jpy)}}
        target_pkg = self._package_name
        try:
            doc = self._gp._json_request(
                "POST",
                f"/androidpublisher/v3/applications/{target_pkg}/pricing:convertRegionPrices",
                payload=payload,
            )
        except StoreHttpError as err:
            if (
                err.status == 403
                and self._pricing_source_package
                and self._pricing_source_package != target_pkg
            ):
                self._log(
                    f"  [info] convertRegionPrices returned HTTP 403 on {target_pkg}; "
                    f"using --play-pricing-source-package {self._pricing_source_package}"
                )
                doc = self._gp._json_request(
                    "POST",
                    f"/androidpublisher/v3/applications/{self._pricing_source_package}/pricing:convertRegionPrices",
                    payload=payload,
                )
            else:
                raise
        if not doc:
            raise StoreSyncError(f"Empty convertRegionPrices response for JPY {base_price_jpy}")

        region_version = (doc.get("regionVersion") or {}).get("version")
        if not isinstance(region_version, str) or not region_version.strip():
            raise StoreSyncError("convertRegionPrices response missing regionVersion.version")

        converted = doc.get("convertedRegionPrices")
        if not isinstance(converted, dict) or not converted:
            raise StoreSyncError("convertRegionPrices response missing convertedRegionPrices")

        regional_configs: list[dict[str, Any]] = []
        for region_code in sorted(converted.keys()):
            entry = converted[region_code]
            price_obj = entry.get("price") if isinstance(entry, dict) else None
            if region_code == "JP":
                price_obj = {"currencyCode": "JPY", "units": str(base_price_jpy)}
            if not isinstance(price_obj, dict) or not price_obj.get("currencyCode"):
                raise StoreSyncError(f"Invalid converted price for region {region_code!r}")
            regional_configs.append(
                {
                    "regionCode": region_code,
                    "price": price_obj,
                    "availability": "AVAILABLE",
                }
            )
        if not any(cfg["regionCode"] == "JP" for cfg in regional_configs):
            regional_configs.append(
                {
                    "regionCode": "JP",
                    "price": {"currencyCode": "JPY", "units": str(base_price_jpy)},
                    "availability": "AVAILABLE",
                }
            )
            regional_configs.sort(key=lambda c: c["regionCode"])

        other = doc.get("convertedOtherRegionsPrice")
        if not isinstance(other, dict) or not other.get("usdPrice") or not other.get("eurPrice"):
            raise StoreSyncError("convertRegionPrices response missing convertedOtherRegionsPrice")
        new_regions_config = {
            "usdPrice": other["usdPrice"],
            "eurPrice": other["eurPrice"],
            "availability": "AVAILABLE",
        }
        return region_version.strip(), regional_configs, new_regions_config

    def _desired_listings(self, spec: IapProductSpec) -> list[dict[str, str]]:
        return sorted(
            [
                {
                    "languageCode": loc.play_language_code,
                    "title": loc.display_name,
                    "description": loc.description,
                }
                for loc in spec.locales
            ],
            key=lambda item: item["languageCode"],
        )

    def _inspect_product_diff(
        self, spec: IapProductSpec, existing: dict[str, Any] | None
    ) -> tuple[bool, bool, bool, list[str]]:
        """Returns (needs_listings_patch, needs_po_patch, needs_activate, reasons)."""
        if existing is None:
            return True, True, True, ["missing product"]

        listing_reasons: list[str] = []
        po_reasons: list[str] = []
        desired_by_lang = {item["languageCode"]: item for item in self._desired_listings(spec)}
        cur_by_lang: dict[str, dict[str, str]] = {}
        for item in existing.get("listings") or []:
            if isinstance(item, dict) and isinstance(item.get("languageCode"), str):
                cur_by_lang[item["languageCode"]] = {
                    "languageCode": item["languageCode"],
                    "title": str(item.get("title") or ""),
                    "description": str(item.get("description") or ""),
                }
        for lang, wanted_listing in sorted(desired_by_lang.items()):
            if cur_by_lang.get(lang) != wanted_listing:
                listing_reasons.append(f"listing {lang} differs")

        all_pos = [po for po in (existing.get("purchaseOptions") or []) if isinstance(po, dict)]
        for other_po in all_pos:
            if (
                other_po.get("purchaseOptionId") != PLAY_PURCHASE_OPTION_ID
                and (other_po.get("buyOption") or {}).get("legacyCompatible") is True
            ):
                raise StoreSyncError(
                    f"Google Play product {spec.product_id} already has another legacyCompatible "
                    f"purchase option ({other_po.get('purchaseOptionId')!r}); refusing to overwrite"
                )

        pos = [po for po in all_pos if po.get("purchaseOptionId") == PLAY_PURCHASE_OPTION_ID]
        if len(pos) != 1:
            po_reasons.append(f"missing {PLAY_PURCHASE_OPTION_ID!r} purchase option")
            return bool(listing_reasons), True, True, [*listing_reasons, *po_reasons]

        po = pos[0]
        buy_opt = po.get("buyOption") or {}
        if buy_opt.get("legacyCompatible") is not True:
            po_reasons.append("buyOption.legacyCompatible != true")

        jp_cfgs = [
            cfg
            for cfg in (po.get("regionalPricingAndAvailabilityConfigs") or [])
            if isinstance(cfg, dict) and cfg.get("regionCode") == "JP"
        ]
        if (
            len(jp_cfgs) != 1
            or jp_cfgs[0].get("availability") != "AVAILABLE"
            or not _money_units_equal(jp_cfgs[0].get("price"), "JPY", spec.base_price_jpy)
        ):
            po_reasons.append(f"JP price != JPY {spec.base_price_jpy}")

        tax = po.get("taxAndComplianceSettings") or {}
        if tax.get("withdrawalRightType") != PLAY_WITHDRAWAL_RIGHT:
            po_reasons.append("taxAndComplianceSettings differs")

        new_reg = po.get("newRegionsConfig") or {}
        if new_reg.get("availability") != "AVAILABLE":
            po_reasons.append("newRegionsConfig not AVAILABLE")

        reasons = [*listing_reasons, *po_reasons]
        needs_activate = po.get("state") != "ACTIVE"
        if needs_activate:
            reasons.append(f"purchaseOption state={po.get('state')!r} (expected 'ACTIVE')")
        return bool(listing_reasons), bool(po_reasons), needs_activate, reasons

    def _merged_listings(
        self, spec: IapProductSpec, existing: dict[str, Any] | None
    ) -> list[dict[str, str]]:
        merged: dict[str, dict[str, str]] = {}
        if existing is not None:
            for item in existing.get("listings") or []:
                if isinstance(item, dict) and isinstance(item.get("languageCode"), str):
                    merged[item["languageCode"]] = {
                        "languageCode": item["languageCode"],
                        "title": str(item.get("title") or ""),
                        "description": str(item.get("description") or ""),
                    }
        for item in self._desired_listings(spec):
            merged[item["languageCode"]] = item
        return [merged[lang] for lang in sorted(merged.keys())]

    def _merged_purchase_options(
        self,
        existing: dict[str, Any] | None,
        standard_po: dict[str, Any],
    ) -> list[dict[str, Any]]:
        preserved: list[dict[str, Any]] = []
        if existing is not None:
            for po in existing.get("purchaseOptions") or []:
                if isinstance(po, dict) and po.get("purchaseOptionId") != PLAY_PURCHASE_OPTION_ID:
                    preserved.append(po)
        return [standard_po, *preserved]

    def sync(self, catalog: IapCatalog, *, mode: str) -> bool:
        existing = self._list_one_time_products()
        self._log(
            f"[google-play] Package: {self._package_name}, products={len(catalog.products)}, "
            f"existing_in_store={len(existing)}"
        )

        patch_items: list[tuple[IapProductSpec, bool, bool]] = []
        activate_specs: list[IapProductSpec] = []
        for spec in catalog.products:
            cur = existing.get(spec.product_id)
            needs_listings, needs_po, needs_activate, reasons = self._inspect_product_diff(
                spec, cur
            )
            if not reasons:
                self._log(
                    f"  = {spec.product_id}: ACTIVE, JP=JPY {spec.base_price_jpy}, "
                    f"listings={len(spec.locales)}"
                )
            else:
                self._log(f"  -> {spec.product_id}: {', '.join(reasons)}")
            if needs_listings or needs_po:
                patch_items.append((spec, needs_listings, needs_po))
            if needs_activate:
                activate_specs.append(spec)

        in_sync = not patch_items and not activate_specs
        if mode == "verify":
            self._log(f"[google-play] Status: {'in sync' if in_sync else 'out of sync'}")
            return in_sync

        if mode == "dry-run":
            po_specs = [spec for spec, _, needs_po in patch_items if needs_po]
            if po_specs:
                # Validate regional pricing conversion read-only during dry run.
                seen_prices: set[int] = set()
                for spec in po_specs:
                    if spec.base_price_jpy not in seen_prices:
                        ver, cfgs, _ = self._convert_region_prices(spec.base_price_jpy)
                        self._log(
                            f"  [pricing] JPY {spec.base_price_jpy} -> {len(cfgs)} regions (regionsVersion={ver})"
                        )
                        seen_prices.add(spec.base_price_jpy)
            self._log(
                "[google-play] Status: "
                + ("already in sync" if in_sync else "dry run (pass --mode apply to apply)")
            )
            return True

        if mode != "apply":
            raise StoreSyncError(f"Unsupported Google Play IAP mode: {mode!r}")

        if in_sync:
            self._log("[google-play] Status: already in sync (no changes made)")
            return True

        price_cache: dict[int, tuple[str, list[dict[str, Any]], dict[str, Any]]] = {}
        for spec, needs_listings, needs_po in patch_items:
            cur_product = existing.get(spec.product_id)
            encoded_pid = urllib.parse.quote(spec.product_id, safe="")
            if needs_po:
                if spec.base_price_jpy not in price_cache:
                    price_cache[spec.base_price_jpy] = self._convert_region_prices(
                        spec.base_price_jpy
                    )
                region_version, regional_configs, new_regions_config = price_cache[
                    spec.base_price_jpy
                ]
                standard_po = {
                    "purchaseOptionId": PLAY_PURCHASE_OPTION_ID,
                    "buyOption": {"legacyCompatible": True},
                    "regionalPricingAndAvailabilityConfigs": regional_configs,
                    "newRegionsConfig": new_regions_config,
                    "taxAndComplianceSettings": {
                        "withdrawalRightType": PLAY_WITHDRAWAL_RIGHT
                    },
                }
                body = {
                    "packageName": self._package_name,
                    "productId": spec.product_id,
                    "listings": self._merged_listings(spec, cur_product),
                    "purchaseOptions": self._merged_purchase_options(cur_product, standard_po),
                }
                encoded_ver = urllib.parse.quote(region_version, safe="")
                self._gp._json_request(
                    "PATCH",
                    (
                        f"/androidpublisher/v3/applications/{self._package_name}/onetimeproducts/{encoded_pid}"
                        f"?allowMissing=true&regionsVersion.version={encoded_ver}"
                        f"&updateMask=listings,purchaseOptions&latencyTolerance={PLAY_LATENCY_TOLERANCE}"
                    ),
                    payload=body,
                )
                self._log(
                    f"  [applied] Patched one-time product {spec.product_id} "
                    f"(JPY {spec.base_price_jpy}, {len(regional_configs)} regions)"
                )
            elif needs_listings and cur_product is not None:
                body = {
                    "packageName": self._package_name,
                    "productId": spec.product_id,
                    "listings": self._merged_listings(spec, cur_product),
                }
                query = f"updateMask=listings&latencyTolerance={PLAY_LATENCY_TOLERANCE}"
                cur_ver = (cur_product.get("regionsVersion") or {}).get("version")
                if isinstance(cur_ver, str) and cur_ver.strip():
                    encoded_ver = urllib.parse.quote(cur_ver.strip(), safe="")
                    query += f"&regionsVersion.version={encoded_ver}"
                self._gp._json_request(
                    "PATCH",
                    (
                        f"/androidpublisher/v3/applications/{self._package_name}/onetimeproducts/{encoded_pid}"
                        f"?{query}"
                    ),
                    payload=body,
                )
                self._log(
                    f"  [applied] Updated listings for one-time product {spec.product_id} "
                    f"({len(spec.locales)} locale(s))"
                )

        if activate_specs:
            for start in range(0, len(activate_specs), 100):
                batch = activate_specs[start : start + 100]
                requests = [
                    {
                        "activatePurchaseOptionRequest": {
                            "packageName": self._package_name,
                            "productId": spec.product_id,
                            "purchaseOptionId": PLAY_PURCHASE_OPTION_ID,
                            "latencyTolerance": PLAY_LATENCY_TOLERANCE,
                        }
                    }
                    for spec in batch
                ]
                self._gp._json_request(
                    "POST",
                    f"/androidpublisher/v3/applications/{self._package_name}/oneTimeProducts/-/purchaseOptions:batchUpdateStates",
                    payload={"requests": requests},
                )
            self._log(
                f"  [applied] Activated {PLAY_PURCHASE_OPTION_ID!r} purchase option for "
                f"{len(activate_specs)} product(s)"
            )

        # Read-back verification.
        post_existing = self._list_one_time_products()
        remaining: list[str] = []
        for spec in catalog.products:
            _, _, _, reasons = self._inspect_product_diff(spec, post_existing.get(spec.product_id))
            if reasons:
                remaining.append(f"{spec.product_id}: {', '.join(reasons)}")
        if remaining:
            raise StoreSyncError(
                f"Google Play read-back verification failed for {self._package_name}: "
                + "; ".join(remaining)
            )
        self._log("[google-play] Status: applied and verified in sync")
        return True


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="store-iap-sync",
        description="Check, preview, apply, or verify App Store & Google Play IAPs from store/metadata/common.json",
    )
    parser.add_argument(
        "--repo-root",
        default=".",
        help="Path to the app repository containing store/metadata/common.json (default: .)",
    )
    parser.add_argument(
        "--store",
        choices=("all", "app-store", "google-play"),
        default="all",
        help="Target store(s) (default: all)",
    )
    parser.add_argument(
        "--mode",
        choices=("check", "dry-run", "apply", "verify"),
        default="check",
        help="check (offline), dry-run (read-only API), apply (mutate + verify), or verify (read-only API)",
    )
    parser.add_argument(
        "--secrets-dir",
        default=None,
        help="Directory holding Agents_<KEY_ID>.p8, asc_issuer_id.txt, and Google Play service account JSON (or set STORE_SECRETS_DIR)",
    )
    parser.add_argument("--asc-key", default=None, help="Explicit path to App Store Connect .p8 key")
    parser.add_argument("--asc-key-id", default=None, help="Explicit 10-char App Store Connect Key ID")
    parser.add_argument(
        "--asc-issuer-id",
        default=None,
        help="Explicit App Store Connect Issuer UUID or path to file containing it",
    )
    parser.add_argument(
        "--asc-app-id",
        default=None,
        help="Optional explicit numeric App Store Connect Apple ID (skips GET /v1/apps lookup)",
    )
    parser.add_argument(
        "--play-service-account",
        default=None,
        help="Explicit path to Google Play service account JSON",
    )
    parser.add_argument(
        "--play-pricing-source-package",
        default=None,
        help="Optional fallback Android package for Google Play pricing:convertRegionPrices if target returns 403",
    )
    parser.add_argument(
        "--exclude-territory",
        action="append",
        default=[],
        help="Exclude a 3-letter App Store territory code from IAP availability (repeatable)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        repo_root = Path(args.repo_root).expanduser().resolve()
        catalog = load_iap_catalog(repo_root)
        exclude_territories = _validate_exclude_territories(args.exclude_territory)

        print(
            f"[check] Loaded {len(catalog.products)} consumable IAP(s) from "
            f"{repo_root / 'store/metadata/common.json'} "
            f"(ios={catalog.ios_bundle_id}, android={catalog.android_package}, base={catalog.base_currency})"
        )
        for spec in catalog.products:
            print(
                f"  - {spec.product_id} ({spec.reference_name}, JPY {spec.base_price_jpy}, "
                f"locales={','.join(loc.apple_locale for loc in spec.locales)})"
            )
        if args.mode == "check":
            print("[check] OK")
            return 0

        secrets_env = args.secrets_dir or os.environ.get("STORE_SECRETS_DIR")
        secrets_dir = Path(secrets_env).expanduser() if secrets_env else None

        ok = True
        if args.store in ("all", "app-store"):
            asc_creds = discover_app_store_credentials(
                secrets_dir=secrets_dir,
                explicit_key=args.asc_key,
                explicit_key_id=args.asc_key_id,
                explicit_issuer_id=args.asc_issuer_id,
            )
            asc_sync = AppStoreIapSync(
                credentials=asc_creds,
                ios_bundle_id=catalog.ios_bundle_id,
                asc_app_id=args.asc_app_id,
                exclude_territories=exclude_territories,
            )
            if not asc_sync.sync(catalog, mode=args.mode):
                ok = False

        if args.store in ("all", "google-play"):
            gp_creds = discover_google_play_credentials(
                secrets_dir=secrets_dir,
                explicit_path=args.play_service_account,
            )
            gp_sync = GooglePlayIapSync(
                credentials=gp_creds,
                package_name=catalog.android_package,
                pricing_source_package=args.play_pricing_source_package,
            )
            if not gp_sync.sync(catalog, mode=args.mode):
                ok = False

        return 0 if ok else 1
    except StoreSyncError as err:
        print(f"ERROR: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
