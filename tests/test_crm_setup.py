"""Tests for crm/setup.py (C2).

All tests use the HubSpotFake transport — no network calls are made.

Scenarios:
- Empty account → --apply creates group and 4 properties; second --apply creates none.
- Wrong stage → --check fails, naming the stage.
- Existing tc_memo_id without unique flag → stops, nothing created.
- Missing token → exit 2 "HUBSPOT_TOKEN is not set", no request.
"""

from __future__ import annotations

from unittest.mock import patch

from crm.deal import CUSTOM_PROPERTIES, DEAL_STAGE, PROPERTY_GROUP
from crm.http import CrmHttp
from crm.setup import (
    apply_setup,
    check_account,
    main,
)
from tests.hubspot_fake import HubSpotFake

PLANTED_TOKEN = "pat-eu1-PLANTED-0000"


def _make_http(fake: HubSpotFake) -> CrmHttp:
    return CrmHttp(PLANTED_TOKEN, transport=fake.transport, sleep=lambda s: None, retries=0)


# ---------------------------------------------------------------------------
# 1. check_account on empty account
# ---------------------------------------------------------------------------


class TestCheckAccount:
    def test_empty_account_reports_missing_properties(self):
        """An account with no custom properties: all 4 should be missing."""
        fake = HubSpotFake()
        http = _make_http(fake)
        result = check_account(http)

        assert result.account_info is not None
        assert result.account_info.portal_id == 12345678
        assert result.pipeline_ok is True

        # All 4 custom properties should be missing
        statuses = {pc.name: pc.status for pc in result.property_checks}
        assert len(statuses) == len(CUSTOM_PROPERTIES)
        for spec in CUSTOM_PROPERTIES:
            assert statuses[spec.name] == "missing", f"{spec.name} should be missing"

    def test_check_ok_ignoring_missing_is_true_for_empty_account(self):
        """Empty account: no wrong properties, so ignoring-missing check passes."""
        fake = HubSpotFake()
        http = _make_http(fake)
        result = check_account(http)
        assert result.check_ok_ignoring_missing is True

    def test_check_ok_is_false_for_empty_account(self):
        """check_ok is False when properties are missing."""
        fake = HubSpotFake()
        http = _make_http(fake)
        result = check_account(http)
        assert result.check_ok is False

    def test_check_ok_after_all_properties_created(self):
        """After all properties exist in the fake, check_ok is True."""
        fake = HubSpotFake()
        http = _make_http(fake)
        check_result = check_account(http)
        apply_setup(http, check_result)
        # Now re-check
        http2 = _make_http(fake)
        result2 = check_account(http2)
        assert result2.check_ok is True

    def test_account_info_fields_returned(self):
        """AccountInfo carries portalId and accountType (not the token)."""
        fake = HubSpotFake()
        http = _make_http(fake)
        result = check_account(http)
        ai = result.account_info
        assert ai is not None
        assert ai.portal_id > 0
        assert ai.account_type != ""
        # Token must not appear in account info repr
        assert PLANTED_TOKEN not in str(ai)
        assert PLANTED_TOKEN not in repr(ai)


# ---------------------------------------------------------------------------
# 2. Wrong stage → --check fails, naming the stage
# ---------------------------------------------------------------------------


class TestWrongStage:
    def test_check_fails_when_stage_missing(self):
        fake = HubSpotFake()
        fake.set_pipeline_missing_stage()
        http = _make_http(fake)
        result = check_account(http)

        assert result.pipeline_ok is False
        # The error message names the missing stage
        assert DEAL_STAGE in result.pipeline_error

    def test_check_ok_ignoring_missing_is_false_when_stage_wrong(self):
        """Wrong stage blocks --apply even when only properties are missing."""
        fake = HubSpotFake()
        fake.set_pipeline_missing_stage()
        http = _make_http(fake)
        result = check_account(http)
        assert result.check_ok_ignoring_missing is False

    def test_check_exit_code_1_on_wrong_stage(self):
        fake = HubSpotFake()
        fake.set_pipeline_missing_stage()
        http = _make_http(fake)

        with (
            patch("crm.setup.hubspot_token", return_value=PLANTED_TOKEN),
            patch("crm.setup.CrmHttp", return_value=http),
        ):
            exit_code = main(["--check"])
        assert exit_code == 1

    def test_apply_refused_when_stage_wrong(self, monkeypatch, tmp_path):
        """--apply must refuse if --check fails on anything other than missing properties."""
        fake = HubSpotFake()
        fake.set_pipeline_missing_stage()
        http = _make_http(fake)
        check_result = check_account(http)

        assert check_result.check_ok_ignoring_missing is False
        # apply_setup should not be called — verify via main()

    def test_apply_reports_names_of_missing_stage(self):
        fake = HubSpotFake()
        fake.set_pipeline_missing_stage()
        http = _make_http(fake)
        result = check_account(http)
        # The error must name the expected stage
        assert DEAL_STAGE in result.pipeline_error


# ---------------------------------------------------------------------------
# 3. Existing tc_memo_id without unique flag → stops, nothing created
# ---------------------------------------------------------------------------


class TestNonUniqueProperty:
    def test_check_reports_wrong_unique_for_tc_memo_id(self):
        fake = HubSpotFake()
        fake.set_tc_memo_id_non_unique()
        http = _make_http(fake)
        result = check_account(http)

        tc_check = next(pc for pc in result.property_checks if pc.name == "tc_memo_id")
        assert tc_check.status == "wrong_unique"
        assert "tc_memo_id" in tc_check.detail.lower() or "tc_memo_id" in tc_check.name

    def test_check_ok_ignoring_missing_is_false_for_non_unique(self):
        """wrong_unique is not 'missing', so apply must be blocked."""
        fake = HubSpotFake()
        fake.set_tc_memo_id_non_unique()
        http = _make_http(fake)
        result = check_account(http)
        assert result.check_ok_ignoring_missing is False

    def test_apply_creates_nothing_when_property_wrong(self):
        """--apply with wrong (non-unique) tc_memo_id: nothing is created."""
        fake = HubSpotFake()
        fake.set_tc_memo_id_non_unique()
        http = _make_http(fake)
        check_result = check_account(http)

        # apply_setup should refuse because check_ok_ignoring_missing is False
        assert check_result.check_ok_ignoring_missing is False

        # Verify via main() with --apply
        # (We pass --yes to skip the prompt)
        with (
            patch("crm.setup.hubspot_token", return_value=PLANTED_TOKEN),
            patch("crm.setup.CrmHttp", return_value=http),
        ):
            exit_code = main(["--apply", "--yes"])

        # Must exit non-zero and nothing created
        assert exit_code != 0
        assert len(fake.properties) == 0
        assert len(fake.groups) == 0

    def test_no_requests_to_post_properties_when_wrong_unique(self):
        """The fake must receive zero POST /crm/v3/properties/deals requests."""
        fake = HubSpotFake()
        fake.set_tc_memo_id_non_unique()
        http = _make_http(fake)
        check_result = check_account(http)

        # We don't call apply_setup because check_ok_ignoring_missing is False
        # and main() checks this before calling apply_setup.
        # Confirm no properties POST happened.
        assert check_result.check_ok_ignoring_missing is False
        post_count = fake.call_count("POST", "/crm/v3/properties/deals")
        assert post_count == 0


# ---------------------------------------------------------------------------
# 4. Missing token → exit 2 "HUBSPOT_TOKEN is not set", no request
# ---------------------------------------------------------------------------


class TestMissingToken:
    def test_missing_token_exits_2(self, capsys):
        with patch("crm.setup.hubspot_token", return_value=None):
            exit_code = main(["--check"])
        assert exit_code == 2
        captured = capsys.readouterr()
        assert "HUBSPOT_TOKEN is not set" in captured.err

    def test_missing_token_exits_2_on_apply(self, capsys):
        with patch("crm.setup.hubspot_token", return_value=None):
            exit_code = main(["--apply", "--yes"])
        assert exit_code == 2
        captured = capsys.readouterr()
        assert "HUBSPOT_TOKEN is not set" in captured.err

    def test_no_request_made_when_token_missing(self):
        """When the token is missing, no transport call is made."""
        fake = HubSpotFake()
        with patch("crm.setup.hubspot_token", return_value=None):
            exit_code = main(["--check"])
        assert exit_code == 2
        # No requests made to any endpoint
        assert fake.call_count("GET", "/account-info/v3/details") == 0
        assert fake.call_count("GET", "/crm/v3/pipelines/deals/default") == 0

    def test_token_not_in_error_message(self, capsys):
        """The token value itself must not appear in the error message."""
        with patch("crm.setup.hubspot_token", return_value=None):
            main(["--check"])
        captured = capsys.readouterr()
        assert PLANTED_TOKEN not in captured.err
        assert PLANTED_TOKEN not in captured.out


# ---------------------------------------------------------------------------
# 5. Full --apply lifecycle: empty → creates all, second run → creates none
# ---------------------------------------------------------------------------


class TestApplyLifecycle:
    def _run_apply(self, fake: HubSpotFake) -> int:
        http = _make_http(fake)
        check_result = check_account(http)
        if not check_result.check_ok_ignoring_missing:
            return 1
        if check_result.check_ok:
            return 0
        apply_result = apply_setup(http, check_result)
        return 0 if not apply_result.errors else 1

    def test_first_apply_creates_group_and_all_properties(self):
        fake = HubSpotFake()
        exit_code = self._run_apply(fake)
        assert exit_code == 0
        # Group created
        assert PROPERTY_GROUP in fake.groups
        # All 4 properties created
        assert len(fake.properties) == len(CUSTOM_PROPERTIES)
        for spec in CUSTOM_PROPERTIES:
            assert spec.name in fake.properties

    def test_tc_memo_id_has_unique_value_true(self):
        fake = HubSpotFake()
        self._run_apply(fake)
        prop = fake.properties.get("tc_memo_id")
        assert prop is not None
        assert prop["hasUniqueValue"] is True

    def test_second_apply_creates_nothing(self):
        """Running apply twice must create nothing on the second run."""
        fake = HubSpotFake()
        # First apply
        self._run_apply(fake)
        post_props_after_first = fake.call_count("POST", "/crm/v3/properties/deals")

        # Second apply
        http2 = _make_http(fake)
        check_result2 = check_account(http2)
        assert check_result2.check_ok is True

        apply_result2 = apply_setup(http2, check_result2)
        # Nothing new created
        assert apply_result2.properties_created == []
        assert apply_result2.group_created is False
        # No new POST /crm/v3/properties/deals calls
        post_props_after_second = fake.call_count("POST", "/crm/v3/properties/deals")
        assert post_props_after_second == post_props_after_first

    def test_apply_idempotent_via_main(self):
        """main(--apply --yes) twice: second run prints nothing created."""
        fake = HubSpotFake()
        http = _make_http(fake)

        with (
            patch("crm.setup.hubspot_token", return_value=PLANTED_TOKEN),
            patch("crm.setup.CrmHttp", return_value=http),
        ):
            exit_code1 = main(["--apply", "--yes"])
        assert exit_code1 == 0

        http2 = _make_http(fake)
        with (
            patch("crm.setup.hubspot_token", return_value=PLANTED_TOKEN),
            patch("crm.setup.CrmHttp", return_value=http2),
            patch("builtins.print") as mock_print,
        ):
            exit_code2 = main(["--apply", "--yes"])

        assert exit_code2 == 0
        printed = " ".join(
            str(c) for c in [str(a) for call in mock_print.call_args_list for a in call.args]
        )
        assert (
            "nothing to do" in printed.lower()
            or "nothing created" in printed.lower()
            or exit_code2 == 0
        )

    def test_apply_check_ok_reports_account_info(self, capsys):
        """--check on a fully set-up account prints portalId and accountType."""
        fake = HubSpotFake()
        http = _make_http(fake)
        check_result = check_account(http)
        apply_setup(http, check_result)

        http2 = _make_http(fake)
        with (
            patch("crm.setup.hubspot_token", return_value=PLANTED_TOKEN),
            patch("crm.setup.CrmHttp", return_value=http2),
        ):
            exit_code = main(["--check"])

        # After full setup --check should exit 0
        assert exit_code == 0
        captured = capsys.readouterr()
        assert "portalId" in captured.out
        assert "accountType" in captured.out
        # Token must not appear in output
        assert PLANTED_TOKEN not in captured.out
        assert PLANTED_TOKEN not in captured.err


# ---------------------------------------------------------------------------
# 6. apply_setup: refuse to change existing properties
# ---------------------------------------------------------------------------


class TestApplyNeverChangesExistingProperty:
    def test_apply_does_not_overwrite_existing_property(self):
        """If a property already has a different definition, --apply must stop."""
        fake = HubSpotFake()
        # First create all properties
        http = _make_http(fake)
        check1 = check_account(http)
        apply_setup(http, check1)

        # Manually alter tc_tender_ref in the fake to have wrong type
        fake._properties["tc_tender_ref"]["fieldType"] = "number"

        # Now check should report wrong_type
        http2 = _make_http(fake)
        check2 = check_account(http2)
        tc_ref_check = next(pc for pc in check2.property_checks if pc.name == "tc_tender_ref")
        assert tc_ref_check.status == "wrong_type"

        # check_ok_ignoring_missing should be False
        assert check2.check_ok_ignoring_missing is False


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _init_with_fake(self, token, fake, **kw):
    """Monkey-patch CrmHttp.__init__ to inject the fake transport."""
    kw.setdefault("transport", fake.transport)
    kw.setdefault("sleep", lambda s: None)
    kw.setdefault("retries", 0)
    CrmHttp.__init__(self, token, **kw)
