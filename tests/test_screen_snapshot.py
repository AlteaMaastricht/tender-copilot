"""scripts/screen_snapshot.py on the fixture snapshot. Scripted provider only."""

from __future__ import annotations

import importlib.util
import json
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from llm.providers.base import ProviderError
from tests.evals_stubs import SNAPSHOT, gateway_factory
from tests.fakes import FakeProvider, reply
from tests.test_schemas import screening

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
_spec = importlib.util.spec_from_file_location(
    "screen_snapshot", ROOT / "scripts" / "screen_snapshot.py"
)
ss = importlib.util.module_from_spec(_spec)
sys.modules["screen_snapshot"] = ss
_spec.loader.exec_module(ss)

IDS = [9001, 9002, 9003, 9004]  # manifest order


def answers(*decisions: str):
    return [reply(screening(decision=d)) for d in decisions]


def go(tmp_path, provider, cap="5", *extra):
    out: list[str] = []
    code = ss.main(
        [
            "--max-cost-usd",
            cap,
            "--snapshot",
            str(SNAPSHOT),
            "--out",
            str(tmp_path / "out"),
            *extra,
        ],
        gateway_factory=gateway_factory(ROOT / "prompts", provider),
        out=out.append,
    )
    return code, out, tmp_path / "out" / "screening_pass.json"


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def by_id(report: dict) -> dict:
    return {t["id"]: t for t in report["tenders"]}


def test_the_max_cost_is_required(tmp_path):
    with pytest.raises(SystemExit) as exc:
        ss.main(["--snapshot", str(SNAPSHOT)])
    assert exc.value.code == 2


def test_a_bad_snapshot_is_a_usage_error(tmp_path):
    out: list[str] = []
    code = ss.main(
        ["--max-cost-usd", "1", "--snapshot", str(tmp_path)],
        gateway_factory=gateway_factory(ROOT / "prompts", FakeProvider()),
        out=out.append,
    )
    assert code == 2 and not (tmp_path / "out").exists()


def test_json_and_table_have_every_field_for_every_tender(tmp_path):
    provider = FakeProvider(*answers("shortlist", "reject", "unsure", "reject"))
    code, out, path = go(tmp_path, provider)
    report = load(path)
    assert code == 0 and len(provider.requests) == 4
    assert [t["id"] for t in report["tenders"]] == IDS
    for t in report["tenders"]:
        assert set(t) == {
            "id", "title", "filter", "filter_rules", "screening_decision", "screening_status",
            "key_pages", "all_pages", "key_chars",
        }  # fmt: skip
        assert t["filter"] in ("pass", "fail", "unknown")
        assert t["screening_status"] == "ok" and t["key_pages"] <= t["all_pages"]
        for rule in t["filter_rules"]:
            assert set(rule) == {"rule", "outcome", "reason"}
    assert [t["screening_decision"] for t in report["tenders"]] == [
        "shortlist", "reject", "unsure", "reject"
    ]  # fmt: skip
    assert report["run_id"] and report["stop_reason"] is None
    assert report["cost_by_stage"]["screening"]["calls"] == 4
    assert Decimal(report["cost_committed_usd"]) == Decimal("0.0008")  # 4 x USD 0.0002
    text = "\n".join(out)
    for column in ("filter", "screening", "key_pages", "all_pages", "key_chars"):
        assert column in text
    assert all(str(i) in text for i in IDS)
    assert (
        f"chosen tender: {report['chosen_id']}" in text
        and f"total USD {report['cost_committed_usd']} of 5" in text
    )
    assert report["run_id"] in text


def test_screening_runs_after_a_filter_fail(tmp_path):
    provider = FakeProvider(*answers("shortlist", "shortlist", "shortlist", "shortlist"))
    _, _, path = go(tmp_path, provider)
    report = load(path)
    failed = [t for t in report["tenders"] if t["filter"] == "fail"]
    assert failed, "the fixture snapshot has a tender that fails the hard filter"
    assert all(t["screening_decision"] == "shortlist" for t in failed)
    assert len(provider.requests) == 4
    assert all(t["filter_rules"] for t in failed)


def row(id, filter, decision, key_pages, key_chars=0):
    return {
        "id": id, "filter": filter, "screening_decision": decision,
        "key_pages": key_pages, "key_chars": key_chars,
    }  # fmt: skip


def test_choose_takes_the_fewest_key_pages_among_eligible():
    rows = [
        row(1, "fail", "shortlist", 1),  # filter fail: out
        row(2, "pass", "reject", 1),  # rejected: out
        row(3, "pass", None, 1),  # not screened: out
        row(4, "unknown", "unsure", 5),
        row(5, "pass", "shortlist", 7),
    ]
    assert ss.choose(rows)["id"] == 4


def test_choose_breaks_ties_on_key_chars_then_id():
    rows = [
        row(8, "pass", "shortlist", 3, 900),
        row(7, "pass", "unsure", 3, 500),
        row(6, "pass", "shortlist", 3, 500),
    ]
    assert ss.choose(rows)["id"] == 6
    assert ss.choose(rows[:2])["id"] == 7


def test_choose_is_none_when_nobody_qualifies(tmp_path):
    assert ss.choose([row(1, "fail", "shortlist", 1), row(2, "pass", "reject", 1)]) is None
    provider = FakeProvider(*answers("reject", "reject", "reject", "reject"))
    _, out, path = go(tmp_path, provider)
    assert load(path)["chosen_id"] is None and "chosen tender: none" in out


def test_the_chosen_tender_is_in_the_report(tmp_path):
    provider = FakeProvider(*answers("shortlist", "shortlist", "shortlist", "shortlist"))
    _, _, path = go(tmp_path, provider)
    report = load(path)
    eligible = [t for t in report["tenders"] if t["filter"] in ("pass", "unknown")]
    expected = min(eligible, key=lambda t: (t["key_pages"], t["key_chars"], t["id"]))
    assert report["chosen_id"] == expected["id"]


def test_a_per_tender_error_is_recorded_and_the_run_goes_on(tmp_path):
    provider = FakeProvider(
        reply(screening(decision="shortlist")),
        ProviderError("boom", status_code=400),
        *answers("unsure", "reject"),
    )
    code, _, path = go(tmp_path, provider)
    rows = by_id(load(path))
    assert code == 1
    assert rows[9002]["screening_status"] == "error:ProviderError"
    assert rows[9002]["screening_decision"] is None
    assert [rows[i]["screening_decision"] for i in (9001, 9003, 9004)] == [
        "shortlist", "unsure", "reject"
    ]  # fmt: skip


def test_the_cap_trip_writes_partial_results_and_exits_3(tmp_path):
    provider = FakeProvider(*answers("shortlist", "shortlist", "shortlist", "shortlist"))
    code, out, path = go(tmp_path, provider, cap="0.0003")
    report = load(path)
    assert code == 3 and report["stop_reason"] == "cost_cap"
    statuses = [t["screening_status"] for t in report["tenders"]]
    assert statuses[0] == "cost_cap" and set(statuses[1:]) == {"not_run"}
    assert provider.requests == []  # refused before any send
    assert all(t["key_pages"] >= 0 for t in report["tenders"])
    assert "chosen tender: none" in out


def test_results_before_a_cap_trip_are_kept(tmp_path, monkeypatch):
    # Worst case per call fixed at USD 0.01; one call logs USD 0.0002. A cap of 0.0101 admits
    # the first call (0.01) but not the second (0.0002 + 0.01).
    monkeypatch.setattr("evals.budget.worst_case_cost", lambda *a, **k: Decimal("0.01"))
    provider = FakeProvider(*answers("shortlist", "shortlist", "shortlist", "shortlist"))
    code, _, path = go(tmp_path, provider, cap="0.0101")
    rows = by_id(load(path))
    assert code == 3 and len(provider.requests) == 1
    assert rows[9001]["screening_decision"] == "shortlist"
    assert rows[9001]["screening_status"] == "ok"
    assert rows[9002]["screening_status"] == "cost_cap"
    assert rows[9003]["screening_status"] == rows[9004]["screening_status"] == "not_run"
