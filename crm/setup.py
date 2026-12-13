"""Account setup for the HubSpot CRM integration (C2).

Usage:
    python -m crm.setup --check            # read-only check
    python -m crm.setup --apply            # create missing property group and properties
    python -m crm.setup --apply --yes      # skip confirmation prompt

--check exit codes:
    0  all good
    1  something is wrong (wrong stage, mismatched property definition)
    2  HUBSPOT_TOKEN is not set

--apply exit codes:
    0  applied successfully (or nothing to do)
    1  --check failed on something other than missing properties
    2  HUBSPOT_TOKEN is not set
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from typing import Any

from crm.deal import (
    CUSTOM_PROPERTIES,
    DEAL_STAGE,
    MEMO_ID_PROPERTY,
    PIPELINE,
    PROPERTY_GROUP,
    PropertySpec,
)
from crm.http import CrmHttp, CrmHttpError, hubspot_token

# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class AccountInfo:
    portal_id: int
    account_type: str
    data_hosting_location: str | None


@dataclass
class PropertyCheckResult:
    name: str
    status: str  # "ok" | "missing" | "wrong_type" | "wrong_unique"
    detail: str = ""


@dataclass
class SetupResult:
    account_info: AccountInfo | None = None
    pipeline_ok: bool = False
    pipeline_error: str = ""
    property_checks: list[PropertyCheckResult] = field(default_factory=list)
    # Applied during --apply
    group_created: bool = False
    properties_created: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def check_ok(self) -> bool:
        """True when --check passes (all properties present and correct, pipeline ok)."""
        if not self.pipeline_ok:
            return False
        return all(pc.status == "ok" for pc in self.property_checks)

    @property
    def check_ok_ignoring_missing(self) -> bool:
        """True when --check passes ignoring only missing properties.

        Used by --apply: refuses to run if there are wrong (not just missing)
        properties or a pipeline problem.
        """
        if not self.pipeline_ok:
            return False
        return all(pc.status in ("ok", "missing") for pc in self.property_checks)


# ---------------------------------------------------------------------------
# check_account
# ---------------------------------------------------------------------------


def check_account(http: CrmHttp) -> SetupResult:
    """Read-only check: account info, pipeline and custom properties.

    Returns a SetupResult populated with what was found.
    Never raises; errors are recorded in result.errors.
    """
    result = SetupResult()

    # 1. Account info
    try:
        resp = http.get("/account-info/v3/details")
        if resp.status == 200 and isinstance(resp.body, dict):
            body = resp.body
            result.account_info = AccountInfo(
                portal_id=body.get("portalId", 0),
                account_type=body.get("accountType", "UNKNOWN"),
                data_hosting_location=body.get("dataHostingLocation"),
            )
        else:
            result.errors.append(f"GET /account-info/v3/details returned {resp.status}")
    except CrmHttpError as exc:
        result.errors.append(f"GET /account-info/v3/details failed: {exc}")

    # 2. Pipeline check
    try:
        resp = http.get(f"/crm/v3/pipelines/deals/{PIPELINE}")
        if resp.status == 200 and isinstance(resp.body, dict):
            stages = resp.body.get("stages", [])
            stage_ids = {s["id"] for s in stages}
            if DEAL_STAGE in stage_ids:
                result.pipeline_ok = True
            else:
                result.pipeline_ok = False
                result.pipeline_error = (
                    f"Stage '{DEAL_STAGE}' not found in pipeline '{PIPELINE}'. "
                    f"Found: {sorted(stage_ids)}"
                )
        else:
            result.pipeline_ok = False
            result.pipeline_error = f"GET /crm/v3/pipelines/deals/{PIPELINE} returned {resp.status}"
    except CrmHttpError as exc:
        result.pipeline_ok = False
        result.pipeline_error = f"GET /crm/v3/pipelines/deals/{PIPELINE} failed: {exc}"

    # 3. Custom property checks
    for spec in CUSTOM_PROPERTIES:
        pc = _check_property(http, spec)
        result.property_checks.append(pc)

    return result


def _check_property(http: CrmHttp, spec: PropertySpec) -> PropertyCheckResult:
    """Check a single custom property against its spec."""
    try:
        resp = http.get(f"/crm/v3/properties/deals/{spec.name}")
    except CrmHttpError as exc:
        return PropertyCheckResult(name=spec.name, status="missing", detail=str(exc))

    if resp.status == 404:
        return PropertyCheckResult(name=spec.name, status="missing")

    if resp.status != 200:
        return PropertyCheckResult(
            name=spec.name,
            status="missing",
            detail=f"unexpected status {resp.status}",
        )

    if not isinstance(resp.body, dict):
        return PropertyCheckResult(name=spec.name, status="missing", detail="no body")

    prop = resp.body

    # Check unique flag for tc_memo_id
    if spec.name == MEMO_ID_PROPERTY:
        has_unique = prop.get("hasUniqueValue", False)
        if not has_unique:
            return PropertyCheckResult(
                name=spec.name,
                status="wrong_unique",
                detail=f"Property '{spec.name}' exists but hasUniqueValue is False",
            )

    # Check field type
    expected_field_type = spec.field_type
    # Map spec field_type to what HubSpot might return
    # "enumeration" in spec maps to "select" in fieldType or "enumeration" in type
    if expected_field_type == "enumeration":
        ok_field_types = {"select", "enumeration"}
    elif expected_field_type == "number":
        ok_field_types = {"number"}
    else:
        ok_field_types = {expected_field_type}

    actual_type = prop.get("type", "")
    actual_field_type = prop.get("fieldType", "")
    if actual_field_type not in ok_field_types and actual_type not in ok_field_types:
        return PropertyCheckResult(
            name=spec.name,
            status="wrong_type",
            detail=(
                f"Property '{spec.name}' has fieldType='{actual_field_type}' type='{actual_type}', "
                f"expected one of {ok_field_types}"
            ),
        )

    return PropertyCheckResult(name=spec.name, status="ok")


# ---------------------------------------------------------------------------
# apply_setup
# ---------------------------------------------------------------------------


def apply_setup(http: CrmHttp, check_result: SetupResult) -> SetupResult:
    """Create the property group and any missing custom properties.

    Precondition: check_result.check_ok_ignoring_missing must be True.
    Never modifies or deletes existing properties.
    """
    result = SetupResult(
        account_info=check_result.account_info,
        pipeline_ok=check_result.pipeline_ok,
        pipeline_error=check_result.pipeline_error,
        property_checks=list(check_result.property_checks),
    )

    # 1. Create the property group (always attempted; idempotent via 409 handling)
    missing_names = {pc.name for pc in check_result.property_checks if pc.status == "missing"}
    has_missing = bool(missing_names)

    if has_missing:
        try:
            resp = http.post(
                "/crm/v3/properties/deals/groups",
                {
                    "name": PROPERTY_GROUP,
                    "label": "Tender Copilot",
                    "displayOrder": -1,
                },
            )
            if resp.status in (200, 201):
                result.group_created = True
            elif resp.status == 409:
                # Already exists — that's fine
                pass
            else:
                result.errors.append(f"POST /crm/v3/properties/deals/groups returned {resp.status}")
                return result
        except CrmHttpError as exc:
            result.errors.append(f"POST /crm/v3/properties/deals/groups failed: {exc}")
            return result

    # 2. Create missing properties
    for spec in CUSTOM_PROPERTIES:
        if spec.name not in missing_names:
            continue
        try:
            body = _property_create_body(spec)
            resp = http.post("/crm/v3/properties/deals", body)
            if resp.status in (200, 201):
                result.properties_created.append(spec.name)
            elif resp.status == 409:
                # Already exists — idempotent
                pass
            else:
                result.errors.append(
                    f"POST /crm/v3/properties/deals returned {resp.status} for {spec.name!r}"
                )
        except CrmHttpError as exc:
            result.errors.append(f"POST /crm/v3/properties/deals failed for {spec.name!r}: {exc}")

    return result


def _property_create_body(spec: PropertySpec) -> dict[str, Any]:
    """Build the POST body for creating a HubSpot property."""
    body: dict[str, Any] = {
        "name": spec.name,
        "label": spec.label,
        "type": _spec_field_type_to_type(spec.field_type),
        "fieldType": _spec_field_type_to_field_type(spec.field_type),
        "groupName": spec.group_name,
    }
    if spec.has_unique_value:
        body["hasUniqueValue"] = True
    if spec.options:
        body["options"] = list(spec.options)
    return body


def _spec_field_type_to_type(field_type: str) -> str:
    """Map PropertySpec.field_type to the HubSpot 'type' field."""
    return {
        "text": "string",
        "number": "number",
        "enumeration": "enumeration",
        "date_time": "datetime",
    }.get(field_type, "string")


def _spec_field_type_to_field_type(field_type: str) -> str:
    """Map PropertySpec.field_type to the HubSpot 'fieldType' field."""
    return {
        "text": "text",
        "number": "number",
        "enumeration": "select",
        "date_time": "date_time",
    }.get(field_type, "text")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _print_check_result(result: SetupResult) -> None:
    if result.account_info:
        ai = result.account_info
        print(f"portalId:       {ai.portal_id}")
        print(f"accountType:    {ai.account_type}")
        if ai.data_hosting_location:
            print(f"dataHosting:    {ai.data_hosting_location}")

    if result.pipeline_ok:
        print(f"pipeline:       {PIPELINE} ✓  (stage '{DEAL_STAGE}' present)")
    else:
        print(f"pipeline:       FAIL — {result.pipeline_error}")

    for pc in result.property_checks:
        if pc.status == "ok":
            print(f"property:       {pc.name} ✓")
        elif pc.status == "missing":
            print(f"property:       {pc.name} — MISSING")
        else:
            print(f"property:       {pc.name} — {pc.status.upper()}: {pc.detail}")

    for err in result.errors:
        print(f"error:          {err}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m crm.setup",
        description="Check or apply HubSpot account setup for Tender Copilot.",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--check", action="store_true", help="Read-only check (exit 1 on any problem)."
    )
    group.add_argument(
        "--apply", action="store_true", help="Create missing property group and properties."
    )
    parser.add_argument("--yes", action="store_true", help="Skip confirmation prompt for --apply.")
    args = parser.parse_args(argv)

    # Token check — always first, no request
    token = hubspot_token()
    if not token:
        print("HUBSPOT_TOKEN is not set", file=sys.stderr)
        return 2

    http = CrmHttp(token)

    if args.check:
        result = check_account(http)
        _print_check_result(result)
        if result.check_ok:
            return 0
        return 1

    # --apply
    check_result = check_account(http)
    _print_check_result(check_result)

    if not check_result.check_ok_ignoring_missing:
        print(
            "\n--apply refused: --check found problems other than missing properties.",
            file=sys.stderr,
        )
        return 1

    if check_result.check_ok:
        print("\nAll properties already present; nothing to do.")
        return 0

    if not args.yes:
        missing = [pc.name for pc in check_result.property_checks if pc.status == "missing"]
        print(f"\nWill create property group '{PROPERTY_GROUP}' and properties: {missing}")
        try:
            answer = input("Proceed? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer != "y":
            print("Aborted.")
            return 1

    apply_result = apply_setup(http, check_result)

    if apply_result.group_created:
        print(f"Created property group: {PROPERTY_GROUP}")
    for name in apply_result.properties_created:
        print(f"Created property: {name}")
    if not apply_result.properties_created and not apply_result.group_created:
        print("Nothing created.")
    for err in apply_result.errors:
        print(f"Error: {err}", file=sys.stderr)

    return 0 if not apply_result.errors else 1


if __name__ == "__main__":
    sys.exit(main())
