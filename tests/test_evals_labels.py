"""Tests for the label loaders (evals/labels.py). The loaders only ever read."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pydantic
import pytest

from evals.labels import (
    EdgeCaseLabel,
    ExcludedKnockout,
    ExtractionLabel,
    KnockoutLabel,
    LabelError,
    RetrievalLabel,
    ScreeningLabel,
    load_all,
    load_jsonl,
)
from tests.evals_stubs import DATASETS, copy_datasets, drop_labels, run, write_sidecar

# The example rows of docs/EVALS.md section 5, one per format.
DOC_EXAMPLES = [
    (
        ScreeningLabel,
        '{"publication_id": 412551, "label": "relevant", "stratum": "shortlist", '
        '"note": "data platform for a province"}',
    ),
    (
        RetrievalLabel,
        '{"question_id": "RQ-01", "publication_id": 412551, "question": "Wat zijn de '
        'gunningscriteria en hun wegingen?", "language": "nl", "answers": [{"doc_key": '
        '"a3f9c2d41b07", "pages": [14, 15]}]}',
    ),
    (
        ExtractionLabel,
        '{"publication_id": 412551, "skip_fields": ["estimated_value"], "overrides": '
        '{"lot_count": 2}, "note": "notice value is the framework maximum"}',
    ),
    (
        KnockoutLabel,
        '{"publication_id": 412551, "label_id": "412551-KO-03", "doc_key": "a3f9c2d41b07", '
        '"page": 22, "category": "financial", "kind": "suitability", "text": "Minimum annual '
        'turnover of EUR 1,000,000 in each of the last three years.", "threshold": '
        '"EUR 1,000,000 per year", "expected_status": "met"}',
    ),
    (
        EdgeCaseLabel,
        '{"case_id": "EC-02", "type": "passed_deadline", "publication_id": 409819, "as_of": '
        '"2026-04-01", "expect": {"filter_passed": false, "filter_failed_rule": "deadline", '
        '"memo_created": false, "max_model_calls": 0}}',
    ),
]


def write(folder: Path, name: str, *rows: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text("".join(row + "\n" for row in rows), encoding="utf-8")
    write_sidecar(folder, name)
    return folder


def screening(folder: Path):
    return load_jsonl(folder, "screening.jsonl", ScreeningLabel, lambda r: r.publication_id)


def test_each_of_the_five_formats_loads():
    labels = load_all(DATASETS)
    assert [len(file.rows) for file in labels.files()[:5]] == [4, 4, 3, 6, 3]
    assert labels.knockout.rows[0].expected_status == "met"
    assert labels.extraction.rows[2].overrides.lot_count == 1
    assert labels.edge_cases.rows[0].as_of.isoformat() == "2026-06-01"
    assert labels.memo_grades.missing and labels.rubric is None  # the memo slot is empty


@pytest.mark.parametrize(("model", "line"), DOC_EXAMPLES, ids=lambda v: getattr(v, "__name__", ""))
def test_the_example_rows_in_the_format_doc_are_valid(model, line):
    row = model.model_validate(json.loads(line))
    assert row.publication_id in (412551, 409819)
    # And the document really shows this row.
    doc = (Path(__file__).resolve().parents[1] / "docs" / "EVALS.md").read_text(encoding="utf-8")
    assert line in doc


@pytest.mark.parametrize(
    ("row", "problem"),
    [
        ('{"publication_id": 9001, "label": "relevant", "colour": "red"}', "colour"),
        ('{"publication_id": 9001, "label": "maybe"}', "label"),
        ('{"publication_id": "abc", "label": "relevant"}', "publication_id"),
        ('{"label": "relevant"}', "publication_id"),
        ("{not json", "not valid JSON"),
    ],
)
def test_a_bad_row_is_rejected_with_the_file_name_and_line_number(tmp_path, row, problem):
    folder = write(
        tmp_path, "screening.jsonl", '{"publication_id": 9002, "label": "relevant"}', row
    )
    with pytest.raises(LabelError) as error:
        screening(folder)
    assert "screening.jsonl line 2" in str(error.value)
    assert problem in str(error.value)


def test_a_duplicate_identifier_is_rejected(tmp_path):
    line = '{"publication_id": 9001, "label": "relevant"}'
    with pytest.raises(LabelError, match="screening.jsonl line 3: duplicate identifier"):
        screening(write(tmp_path, "screening.jsonl", line, "", line))  # blank lines are skipped


@pytest.mark.parametrize(
    "row",
    [
        '{"publication_id": 9001, "label_id": "9002-KO-01", "doc_key": "a90010000001", "page": 1, '
        '"category": "financial", "kind": "suitability", "text": "Turnover."}',  # other tender
        '{"publication_id": 9001, "label_id": "9001-KO-01", "doc_key": "Leidraad.pdf", "page": 1, '
        '"category": "financial", "kind": "suitability", "text": "Turnover."}',  # not a doc key
        '{"publication_id": 9001, "label_id": "9001-KO-01", "doc_key": "a90010000001", "page": 0, '
        '"category": "financial", "kind": "suitability", "text": "Turnover."}',  # page 0
        '{"publication_id": 9001, "label_id": "9001-KO-01", "doc_key": "a90010000001", "page": 1, '
        '"category": "money", "kind": "suitability", "text": "Turnover."}',  # unknown category
        '{"publication_id": 9001, "label_id": "9001-KO-01", "doc_key": "a90010000001", "page": 1, '
        '"category": "financial", "kind": "suitability", "text": "T.", "expected_status": '
        '"action_required"}',  # a model can never produce it
    ],
)
def test_knockout_rows_are_checked(tmp_path, row):
    with pytest.raises(LabelError, match="knockout.jsonl line 1"):
        load_all(write(tmp_path, "knockout.jsonl", row))


def test_extraction_overrides_and_skip_fields_are_checked(tmp_path):
    bad_skip = '{"publication_id": 9001, "skip_fields": ["colour"]}'
    with pytest.raises(LabelError, match="extraction.jsonl line 1: skip_fields"):
        load_all(write(tmp_path / "a", "extraction.jsonl", bad_skip))
    bad_override = '{"publication_id": 9001, "overrides": {"award_types": ["price"]}}'
    with pytest.raises(LabelError, match="extraction.jsonl line 1: overrides"):
        load_all(write(tmp_path / "b", "extraction.jsonl", bad_override))


def test_an_unknown_expect_key_loads_and_is_left_to_the_scoring(tmp_path):
    row = '{"case_id": "EC-01", "type": "cancelled", "publication_id": 9001, "expect": {"mood": 1}}'
    labels = load_all(write(tmp_path, "edge_cases.jsonl", row))
    assert labels.edge_cases.rows[0].expect == {"mood": 1}
    empty = '{"case_id": "EC-01", "type": "cancelled", "publication_id": 9001, "expect": {}}'
    with pytest.raises(LabelError, match="expect"):
        load_all(write(tmp_path / "b", "edge_cases.jsonl", empty))


def test_a_missing_file_is_no_labels_not_an_error(tmp_path):
    labels = load_all(tmp_path)  # an empty folder
    assert all(file.missing and file.rows == () for file in labels.files())
    assert labels.summary()["screening.jsonl"] is None


def test_a_run_reports_no_labels_and_continues_with_the_other_suites(tmp_path):
    datasets = copy_datasets(tmp_path)
    drop_labels(datasets, "retrieval")
    drop_labels(datasets, "knockout")
    ran = run(tmp_path, datasets_dir=datasets)
    assert ran.code == 0
    assert ran.suite("retrieval") == {"status": "no_labels"}
    assert ran.suite("knockout") == {"status": "no_labels"}
    assert ran.suite("memo") == {"status": "no_labels"}  # the memo eval uses the knock-out tenders
    assert ran.suite("screening")["status"] == "ok"
    assert ran.suite("extraction")["status"] == "ok"
    assert ran.last["labels"]["retrieval.jsonl"] is None
    assert ran.last["overall"]["value"] is None


def test_the_label_hash_is_the_sha256_of_the_file_and_changes_with_it(tmp_path):
    line = '{"publication_id": 9001, "label": "relevant"}'
    folder = write(tmp_path, "screening.jsonl", line)
    first = screening(folder)
    assert first.sha256 == hashlib.sha256((folder / "screening.jsonl").read_bytes()).hexdigest()
    assert first.summary()["sha256"] == first.sha256 and first.summary()["rows"] == 1
    write(tmp_path, "screening.jsonl", line.replace("relevant", "not_relevant"))
    assert screening(folder).sha256 != first.sha256


def test_the_run_records_the_hash_of_every_label_file(tmp_path):
    recorded = run(tmp_path, suites=("screening",)).last["labels"]
    for name in ("screening", "retrieval", "extraction", "knockout", "edge_cases"):
        expected = hashlib.sha256((DATASETS / f"{name}.jsonl").read_bytes()).hexdigest()
        assert recorded[f"{name}.jsonl"]["sha256"] == expected
    assert recorded["memo_rubric.json"] is None


@pytest.mark.parametrize(
    "note",
    ["mail jan@gemeente-voorbeeld.example", "bel 06-12345678", "tel. +31 20 123 4567"],
)
def test_a_row_with_an_email_address_or_phone_number_is_rejected(tmp_path, note):
    row = json.dumps({"publication_id": 9001, "label": "relevant", "note": note})
    with pytest.raises(LabelError) as error:
        screening(write(tmp_path, "screening.jsonl", row))
    assert "screening.jsonl line 1" in str(error.value)
    assert note.split()[-1] not in str(error.value)  # the message never repeats the value


def test_amounts_dates_and_identifiers_are_not_mistaken_for_phone_numbers(tmp_path):
    row = json.dumps(
        {
            "publication_id": 9001,
            "label_id": "9001-KO-01",
            "doc_key": "0612345678ab",
            "page": 1,
            "category": "financial",
            "kind": "suitability",
            "text": "Turnover of EUR 1,000,000 per year since 01-01-2024.",
            "threshold": "EUR 1,000,000",
        }  # fmt: skip
    )
    assert len(load_all(write(tmp_path, "knockout.jsonl", row)).knockout.rows) == 1


def _listing(folder: Path) -> dict[str, str]:
    return {
        path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def test_a_full_run_leaves_the_datasets_folder_byte_identical(tmp_path):
    datasets = copy_datasets(tmp_path, rubric=True)
    before = _listing(datasets)
    assert run(tmp_path, datasets_dir=datasets, judge_model="claude-haiku-5-5").code == 0
    assert _listing(datasets) == before


def test_nothing_in_evals_opens_a_file_for_writing_under_the_datasets_folder():
    source = (Path(__file__).resolve().parents[1] / "evals" / "labels.py").read_text()
    for writer in ("write_text", "write_bytes", ".open(", "unlink", "mkdir", "os.replace"):
        assert writer not in source, f"evals/labels.py uses {writer}"


# --- the sidecar (APD3) ---

ROW = '{"publication_id": 9001, "label": "relevant"}'


def sidecar(folder: Path, name: str = "screening.meta.json") -> dict:
    return json.loads((folder / name).read_text(encoding="utf-8"))


def put_sidecar(folder: Path, meta: dict, name: str = "screening.meta.json") -> None:
    (folder / name).write_text(json.dumps(meta), encoding="utf-8")


def spot(folder: Path, **changes) -> dict:
    digest = hashlib.sha256((folder / "screening.jsonl").read_bytes()).hexdigest()
    check = {
        "checked_by": "decider", "date": "2026-11-30", "labels_sha256": digest, "seed": 1,
        "sample": ["9001"], "checked": 1, "agreed": 1, "agreement_rate": 1.0,
    }  # fmt: skip
    return check | changes


def with_check(folder: Path, **changes) -> None:
    put_sidecar(folder, sidecar(folder) | {"spot_check": spot(folder, **changes)})


def test_the_fixture_sidecars_give_source_and_spot_check_status():
    labels = load_all(DATASETS)
    assert labels.knockout.meta.source == "silver-opus"
    assert labels.knockout.spot_check_status == "current"
    assert labels.screening.spot_check_status == "none"
    assert labels.retrieval.meta.source == "gold-arthur"
    summary = labels.knockout.summary()
    assert summary["spot_check"] == {
        "status": "current", "agreement_rate": 1.0, "checked": 3, "missed": 0,
    }  # fmt: skip
    assert summary["rows"] == 6 and len(summary["meta_sha256"]) == 64
    assert labels.screening.summary()["spot_check"]["agreement_rate"] is None
    assert labels.stale_warnings() == []


def test_a_label_file_without_a_sidecar_is_a_label_error(tmp_path):
    (tmp_path / "screening.jsonl").write_text(ROW + "\n")
    with pytest.raises(LabelError, match="screening.jsonl: no sidecar screening.meta.json"):
        load_all(tmp_path)


def test_a_sidecar_without_its_label_file_is_a_label_error(tmp_path):
    write_sidecar(tmp_path, "screening.jsonl")
    with pytest.raises(LabelError, match="screening.meta.json: sidecar without"):
        load_all(tmp_path)


def test_an_unknown_sidecar_field_is_rejected_at_every_level(tmp_path):
    folder = write(tmp_path, "screening.jsonl", ROW)
    put_sidecar(folder, sidecar(folder) | {"colour": "red"})
    with pytest.raises(LabelError, match="screening.meta.json: colour"):
        load_all(folder)
    with_check(folder, extra=1)
    with pytest.raises(LabelError, match=r"screening.meta.json: spot_check\.extra"):
        load_all(folder)
    with_check(folder, completeness={"pages": [], "missed": 0, "more": 1})
    with pytest.raises(LabelError, match=r"screening.meta.json: spot_check\.completeness"):
        load_all(folder)


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"source": "silver-sonnet"}, "source"),
        ({"labeler": ""}, "labeler"),
        ({"created": "yesterday"}, "created"),
    ],
)
def test_an_invalid_sidecar_header_is_rejected(tmp_path, change, problem):
    folder = write(tmp_path, "screening.jsonl", ROW)
    put_sidecar(folder, sidecar(folder) | change)
    with pytest.raises(LabelError, match=f"screening.meta.json: {problem}"):
        load_all(folder)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"agreement_rate": 0.5}, "agreement_rate does not match"),
        ({"checked": 2}, "checked must equal"),  # sample has one id
        ({"sample": ["9001", "9001"], "checked": 2, "agreed": 2}, "must be unique"),
        ({"checked": 0, "sample": [], "agreed": 0, "agreement_rate": 0.0}, "checked"),
        ({"agreed": 2, "agreement_rate": 2.0}, "agreed must not exceed"),
        ({"agreed": -1, "agreement_rate": -1.0}, "agreed.*greater than or equal to 0"),
        ({"completeness": {"pages": [], "missed": -1}}, "missed"),
        ({"checked_by": "jan@gemeente-voorbeeld.example"}, "checked_by holds"),
    ],
)
def test_an_inconsistent_spot_check_is_rejected(tmp_path, change, message):
    folder = write(tmp_path, "screening.jsonl", ROW)
    with_check(folder, **change)
    with pytest.raises(LabelError, match=f"screening.meta.json: spot_check.*{message}"):
        load_all(folder)


def test_a_rate_within_half_a_percent_is_accepted(tmp_path):
    folder = write(tmp_path, "screening.jsonl", ROW)
    with_check(folder, agreement_rate=0.996)
    assert load_all(folder).screening.spot_check_status == "current"


def test_a_current_sample_id_that_is_not_a_row_is_rejected(tmp_path):
    folder = write(tmp_path, "screening.jsonl", ROW)
    with_check(folder, sample=["9999"])
    with pytest.raises(LabelError, match="screening.meta.json: .*9999"):
        load_all(folder)


def test_an_edited_label_file_makes_the_spot_check_stale_and_the_run_continues(tmp_path):
    datasets = copy_datasets(tmp_path)
    path = datasets / "knockout.jsonl"
    path.write_text(path.read_text().replace("A minimum average", "A minimum mean", 1))
    labels = load_all(datasets)
    assert labels.knockout.spot_check_status == "stale"
    assert labels.knockout.summary()["spot_check"]["status"] == "stale"
    assert len(labels.stale_warnings()) == 1 and "knockout.jsonl" in labels.stale_warnings()[0]
    ran = run(tmp_path, datasets_dir=datasets)
    assert ran.code == 0
    assert ran.last["labels"]["knockout.jsonl"]["spot_check"]["status"] == "stale"
    warnings = [x for x in ran.out if x.startswith("warning:")]
    assert len(warnings) == 1 and "knockout.jsonl" in warnings[0]


def test_a_labeler_with_contact_data_is_rejected(tmp_path):
    folder = write(tmp_path, "screening.jsonl", ROW)
    put_sidecar(folder, sidecar(folder) | {"labeler": "jan@gemeente-voorbeeld.example"})
    with pytest.raises(LabelError, match="screening.meta.json: .*labeler holds") as error:
        load_all(folder)
    assert "gemeente" not in str(error.value)


def test_a_stale_sample_id_is_not_checked(tmp_path):
    folder = write(tmp_path, "screening.jsonl", ROW)
    with_check(folder, sample=["9999"], labels_sha256="0" * 64)
    assert load_all(folder).screening.spot_check_status == "stale"


def test_a_null_spot_check_gives_none(tmp_path):
    labels = load_all(write(tmp_path, "screening.jsonl", ROW))
    assert labels.screening.spot_check_status == "none"


def test_writing_a_spot_check_changes_the_sidecar_hash_but_not_the_label_hash(tmp_path):
    folder = write(tmp_path, "screening.jsonl", ROW)
    before = load_all(folder).screening
    with_check(folder)
    after = load_all(folder).screening
    assert after.sha256 == before.sha256
    assert after.meta_sha256 != before.meta_sha256
    assert after.spot_check_status == "current"


def test_an_email_address_in_the_sidecar_note_is_rejected_without_repeating_it(tmp_path):
    folder = write(tmp_path, "screening.jsonl", ROW)
    put_sidecar(folder, sidecar(folder) | {"note": "ask jan@gemeente-voorbeeld.example"})
    with pytest.raises(LabelError, match="screening.meta.json: .*note holds") as error:
        load_all(folder)
    assert "gemeente" not in str(error.value)


def test_the_run_describes_each_label_file_and_warns_about_a_stale_one(tmp_path):
    datasets = copy_datasets(tmp_path)
    path = datasets / "knockout.jsonl"
    path.write_text(path.read_text().replace("A minimum average", "A minimum mean", 1))
    out: list[str] = []
    from evals.run import run_evals
    from tests.evals_stubs import make_config, make_prompts

    config = make_config(tmp_path, dry_run=True, max_cost_usd=None, datasets_dir=datasets)
    run_evals(config, prompts_dir=make_prompts(tmp_path), out=out.append)
    assert any(
        x.startswith("labels knockout.jsonl: 6 rows, silver-opus, spot-check stale") for x in out
    )
    assert any(
        x.startswith("labels screening.jsonl: 4 rows, silver-opus, spot-check none") for x in out
    )
    assert sum(x.startswith("warning:") for x in out) == 1


# --- excluded field (AP7) -------------------------------------------------------


def test_label_meta_with_excluded_field_loads_without_error(tmp_path):
    folder = write(tmp_path, "screening.jsonl", ROW)
    put_sidecar(
        folder,
        sidecar(folder) | {"excluded": [{"label_id": "9001-KO-01", "reason": "kb_fitted"}]},
    )
    labels = load_all(folder)
    assert labels.screening.meta is not None
    assert labels.screening.meta.excluded is not None
    assert len(labels.screening.meta.excluded) == 1
    entry = labels.screening.meta.excluded[0]
    assert entry.label_id == "9001-KO-01"
    assert entry.reason == "kb_fitted"


def test_excluded_knockout_with_unknown_field_raises_validation_error():
    with pytest.raises(pydantic.ValidationError):
        ExcludedKnockout(label_id="9001-KO-01", reason="kb_fitted", colour="red")


def test_label_meta_with_unknown_field_raises_label_error(tmp_path):
    folder = write(tmp_path, "screening.jsonl", ROW)
    put_sidecar(folder, sidecar(folder) | {"colour": "red"})
    with pytest.raises(LabelError, match="screening.meta.json: colour"):
        load_all(folder)


def test_label_meta_excluded_null_is_accepted(tmp_path):
    folder = write(tmp_path, "screening.jsonl", ROW)
    put_sidecar(folder, sidecar(folder) | {"excluded": None})
    labels = load_all(folder)
    assert labels.screening.meta is not None
    assert labels.screening.meta.excluded is None


def test_excluded_knockout_in_sidecar_unknown_field_raises_label_error(tmp_path):
    folder = write(tmp_path, "screening.jsonl", ROW)
    put_sidecar(
        folder,
        sidecar(folder)
        | {"excluded": [{"label_id": "9001-KO-01", "reason": "kb_fitted", "extra": 1}]},
    )
    with pytest.raises(LabelError, match="screening.meta.json"):
        load_all(folder)
