"""In-memory HubSpot fake transport for tests (C2).

Implements the Transport signature from crm/http.py:
    (urllib.request.Request, float, int) -> tuple[int, Mapping[str, str], bytes]

Covers these HubSpot endpoints:
- GET  /account-info/v3/details
- GET  /crm/v3/pipelines/deals/default
- GET  /crm/v3/properties/deals/<name>
- POST /crm/v3/properties/deals/groups
- POST /crm/v3/properties/deals
- POST /crm/v3/objects/deals
- GET  /crm/v3/objects/deals/{v}?idProperty=tc_memo_id

Faults injectable per call:
- timeout_after_commit  → deal stored, then transport raises CrmHttpError
- timeout_before_commit → transport raises before storing the deal
- rate_limit_429        → returns 429 with Retry-After header
- server_error_500      → returns 500
- validation_error_400  → returns 400 VALIDATION_ERROR

Loads canned bodies from tests/fixtures/hubspot/*.json.
Counts requests per method+path prefix.

Reused by C4 tests.
"""

from __future__ import annotations

import copy
import json
import re
import urllib.request
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path

from crm.http import CrmHttpError

_FIXTURES_DIR = Path(__file__).parent / "fixtures" / "hubspot"


def _load_fixture(name: str) -> dict:
    path = _FIXTURES_DIR / name
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Fault types
# ---------------------------------------------------------------------------

TIMEOUT_AFTER_COMMIT = "timeout_after_commit"
TIMEOUT_BEFORE_COMMIT = "timeout_before_commit"
RATE_LIMIT_429 = "rate_limit_429"
SERVER_ERROR_500 = "server_error_500"
VALIDATION_ERROR_400 = "validation_error_400"


# ---------------------------------------------------------------------------
# HubSpotFake
# ---------------------------------------------------------------------------


class HubSpotFake:
    """An in-memory HubSpot account behind the Transport signature.

    Usage::

        fake = HubSpotFake()
        client = CrmHttp("any-token", transport=fake.transport)

    Fault injection::

        fake.inject_fault("POST /crm/v3/objects/deals", TIMEOUT_BEFORE_COMMIT)
        # next POST /crm/v3/objects/deals raises CrmHttpError before storing the deal

    Request counts::

        count = fake.call_count("POST", "/crm/v3/objects/deals")
    """

    def __init__(self) -> None:
        # Properties indexed by name
        self._properties: dict[str, dict] = {}
        # Property groups indexed by name
        self._groups: dict[str, dict] = {}
        # Deals indexed by HubSpot-assigned id (str)
        self._deals: dict[str, dict] = {}
        # Unique property index: tc_memo_id value → deal id
        self._memo_id_index: dict[str, str] = {}
        # Next deal id counter
        self._next_deal_id: int = 1001
        # Faults: key is "METHOD /path/prefix" → fault type (consumed once)
        self._faults: list[tuple[str, str]] = []
        # Request counts: key is "METHOD /path/prefix"
        self._counts: dict[str, int] = defaultdict(int)
        # Whether the pipeline has the required stage
        self._pipeline_has_stage = True
        # Whether tc_memo_id already exists but without unique flag
        self._tc_memo_id_non_unique = False

    # ------------------------------------------------------------------
    # Configuration helpers
    # ------------------------------------------------------------------

    def set_pipeline_missing_stage(self) -> None:
        """Make the pipeline return without the required qualifiedtobuy stage."""
        self._pipeline_has_stage = False

    def set_tc_memo_id_non_unique(self) -> None:
        """Make tc_memo_id already exist but without hasUniqueValue=true."""
        self._tc_memo_id_non_unique = True

    def inject_fault(self, method_path: str, fault: str) -> None:
        """Inject a fault for the next request matching 'METHOD /path/prefix'.

        The fault is consumed by the first matching request.
        """
        self._faults.append((method_path, fault))

    def call_count(self, method: str, path: str) -> int:
        """Return the number of requests matching method + path prefix."""
        return self._counts[f"{method} {path}"]

    # ------------------------------------------------------------------
    # Transport
    # ------------------------------------------------------------------

    def transport(
        self,
        req: urllib.request.Request,
        timeout: float,
        max_bytes: int,
    ) -> tuple[int, Mapping[str, str], bytes]:
        """Dispatch the request to the appropriate fake handler."""
        method = req.get_method()
        # Extract path and query string from full URL
        url = req.full_url
        # Strip the base URL
        path_and_query = url.removeprefix("https://api.hubapi.com")
        if "?" in path_and_query:
            path, query = path_and_query.split("?", 1)
        else:
            path, query = path_and_query, ""

        params = _parse_query(query)
        body_bytes = req.data or b""
        body = json.loads(body_bytes) if body_bytes else {}

        # Count this request
        self._counts[f"{method} {path}"] += 1

        # Check for injected fault
        fault = self._pop_fault(method, path)
        if fault == TIMEOUT_BEFORE_COMMIT:
            raise CrmHttpError("network error: TimeoutError (before commit)")
        if fault == RATE_LIMIT_429:
            fixture = _load_fixture("error_429_rate_limit.json")
            return 429, {"retry-after": "2", "content-type": "application/json"}, _encode(fixture)
        if fault == SERVER_ERROR_500:
            fixture = _load_fixture("error_500.json")
            return 500, {"content-type": "application/json"}, _encode(fixture)
        if fault == VALIDATION_ERROR_400:
            fixture = _load_fixture("error_400_validation.json")
            return 400, {"content-type": "application/json"}, _encode(fixture)

        # Route the request
        status, headers, body_out = self._dispatch(method, path, params, body, fault)
        return status, headers, body_out

    def _pop_fault(self, method: str, path: str) -> str | None:
        """Pop the first fault that matches method+path, or None."""
        key = f"{method} {path}"
        for i, (fault_key, fault_type) in enumerate(self._faults):
            if key.startswith(fault_key) or fault_key == key:
                self._faults.pop(i)
                return fault_type
        return None

    def _dispatch(
        self,
        method: str,
        path: str,
        params: dict[str, str],
        body: dict,
        fault: str | None,
    ) -> tuple[int, Mapping[str, str], bytes]:
        json_hdr = {"content-type": "application/json"}

        # GET /account-info/v3/details
        if method == "GET" and path == "/account-info/v3/details":
            data = _load_fixture("account_info.json")
            return 200, json_hdr, _encode(data)

        # GET /crm/v3/pipelines/deals/default
        if method == "GET" and path == "/crm/v3/pipelines/deals/default":
            data = _load_fixture("pipeline_default.json")
            if not self._pipeline_has_stage:
                # Remove qualifiedtobuy stage
                data = copy.deepcopy(data)
                data["stages"] = [s for s in data["stages"] if s["id"] != "qualifiedtobuy"]
            return 200, json_hdr, _encode(data)

        # GET /crm/v3/properties/deals/<name>
        m = re.fullmatch(r"/crm/v3/properties/deals/([^/]+)", path)
        if method == "GET" and m:
            prop_name = m.group(1)
            return self._get_property(prop_name)

        # POST /crm/v3/properties/deals/groups
        if method == "POST" and path == "/crm/v3/properties/deals/groups":
            return self._create_group(body)

        # POST /crm/v3/properties/deals
        if method == "POST" and path == "/crm/v3/properties/deals":
            return self._create_property(body)

        # POST /crm/v3/objects/deals
        if method == "POST" and path == "/crm/v3/objects/deals":
            return self._create_deal(body, fault)

        # GET /crm/v3/objects/deals/<value>?idProperty=tc_memo_id
        m2 = re.fullmatch(r"/crm/v3/objects/deals/([^/]+)", path)
        if method == "GET" and m2:
            return self._get_deal(m2.group(1), params)

        # Unknown endpoint
        return 404, json_hdr, _encode({"status": "error", "message": f"Not found: {method} {path}"})

    # ------------------------------------------------------------------
    # Property group
    # ------------------------------------------------------------------

    def _create_group(self, body: dict) -> tuple[int, Mapping[str, str], bytes]:
        json_hdr = {"content-type": "application/json"}
        name = body.get("name", "")
        if name in self._groups:
            # Already exists — HubSpot returns 409 for duplicate group names
            return (
                409,
                json_hdr,
                _encode({"status": "error", "message": f"Group '{name}' already exists."}),
            )
        group = {
            "name": name,
            "label": body.get("label", name),
            "displayOrder": body.get("displayOrder", -1),
            "hubspotDefined": False,
            "archived": False,
        }
        self._groups[name] = group
        return 200, json_hdr, _encode(group)

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    def _get_property(self, name: str) -> tuple[int, Mapping[str, str], bytes]:
        json_hdr = {"content-type": "application/json"}
        # Special case: tc_memo_id exists but non-unique (for the bad-config test)
        if name == "tc_memo_id" and self._tc_memo_id_non_unique:
            fixture = _load_fixture("property_tc_memo_id.json")
            fixture = copy.deepcopy(fixture)
            fixture["hasUniqueValue"] = False
            return 200, json_hdr, _encode(fixture)

        if name in self._properties:
            return 200, json_hdr, _encode(self._properties[name])

        # Try to load a fixture for well-known properties
        fixture_map = {
            "tc_memo_id": "property_tc_memo_id.json",
            "tc_tender_ref": "property_tc_tender_ref.json",
            "tc_recommendation": "property_tc_recommendation.json",
            "tc_fit_score": "property_tc_fit_score.json",
        }
        if name in fixture_map:
            # Not in self._properties means it hasn't been created yet → 404
            pass

        return (
            404,
            json_hdr,
            _encode(
                {
                    "status": "error",
                    "message": f"Property {name!r} not found.",
                    "category": "OBJECT_NOT_FOUND",
                }
            ),
        )

    def _create_property(self, body: dict) -> tuple[int, Mapping[str, str], bytes]:
        json_hdr = {"content-type": "application/json"}
        name = body.get("name", "")
        if name in self._properties:
            return (
                409,
                json_hdr,
                _encode({"status": "error", "message": f"Property '{name}' already exists."}),
            )

        prop = {
            "name": name,
            "label": body.get("label", name),
            "type": _field_type_to_type(body.get("fieldType", "text")),
            "fieldType": body.get("fieldType", "text"),
            "groupName": body.get("groupName", ""),
            "hasUniqueValue": body.get("hasUniqueValue", False),
            "hidden": False,
            "formField": False,
            "options": body.get("options", []),
            "archived": False,
        }
        self._properties[name] = prop
        return 200, json_hdr, _encode(prop)

    # ------------------------------------------------------------------
    # Deals
    # ------------------------------------------------------------------

    def _create_deal(self, body: dict, fault: str | None) -> tuple[int, Mapping[str, str], bytes]:
        json_hdr = {"content-type": "application/json"}
        properties = body.get("properties", {})
        memo_id = properties.get("tc_memo_id")

        # Check for duplicate tc_memo_id
        if memo_id and memo_id in self._memo_id_index:
            fixture = _load_fixture("error_409_duplicate.json")
            return 409, json_hdr, _encode(fixture)

        deal_id = str(self._next_deal_id)
        self._next_deal_id += 1

        deal = {
            "id": deal_id,
            "properties": dict(properties),
            "createdAt": "2026-12-13T10:00:00.000Z",
            "updatedAt": "2026-12-13T10:00:00.000Z",
            "archived": False,
        }

        if fault == TIMEOUT_AFTER_COMMIT:
            # Store the deal first, then raise
            self._deals[deal_id] = deal
            if memo_id:
                self._memo_id_index[memo_id] = deal_id
            raise CrmHttpError("network error: TimeoutError (after commit)")

        self._deals[deal_id] = deal
        if memo_id:
            self._memo_id_index[memo_id] = deal_id

        return 201, json_hdr, _encode(deal)

    def _get_deal(self, value: str, params: dict[str, str]) -> tuple[int, Mapping[str, str], bytes]:
        json_hdr = {"content-type": "application/json"}
        id_property = params.get("idProperty")

        if id_property == "tc_memo_id":
            deal_id = self._memo_id_index.get(value)
            if deal_id is None:
                return (
                    404,
                    json_hdr,
                    _encode(
                        {
                            "status": "error",
                            "message": f"Deal not found by tc_memo_id={value!r}",
                            "category": "OBJECT_NOT_FOUND",
                        }
                    ),
                )
            deal = self._deals[deal_id]
            return 200, json_hdr, _encode(deal)

        # Lookup by HubSpot id
        if value in self._deals:
            return 200, json_hdr, _encode(self._deals[value])

        return (
            404,
            json_hdr,
            _encode(
                {
                    "status": "error",
                    "message": f"Deal {value!r} not found.",
                    "category": "OBJECT_NOT_FOUND",
                }
            ),
        )

    # ------------------------------------------------------------------
    # Inspection helpers
    # ------------------------------------------------------------------

    @property
    def deals(self) -> dict[str, dict]:
        """Snapshot of stored deals, keyed by HubSpot deal id."""
        return dict(self._deals)

    @property
    def properties(self) -> dict[str, dict]:
        """Snapshot of stored custom properties."""
        return dict(self._properties)

    @property
    def groups(self) -> dict[str, dict]:
        """Snapshot of stored property groups."""
        return dict(self._groups)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _encode(obj: dict) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode()


def _parse_query(query: str) -> dict[str, str]:
    if not query:
        return {}
    result: dict[str, str] = {}
    for part in query.split("&"):
        if "=" in part:
            k, _, v = part.partition("=")
            result[k] = v
    return result


def _field_type_to_type(field_type: str) -> str:
    """Map HubSpot fieldType to its type string."""
    return {
        "text": "string",
        "textarea": "string",
        "select": "enumeration",
        "number": "number",
        "date": "date",
        "date_time": "datetime",
        "booleancheckbox": "bool",
    }.get(field_type, "string")
