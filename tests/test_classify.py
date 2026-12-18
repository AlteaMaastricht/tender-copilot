import pytest

from ingest.classify import RULES, Classifier, classify_by_rule
from llm.client import Gateway
from llm.log import MemoryCallLog
from llm.redact import Redactor
from pipeline.env import StepEnv
from pipeline.prompt_specs import prompt_refs
from tests.fakes import CONTEXT, HAIKU, FakeProvider, reply


def make_env(provider: FakeProvider) -> StepEnv:
    gw = Gateway({"anthropic": provider}, MemoryCallLog(), secrets=(), sleep=lambda _: None)
    return StepEnv(
        gateway=gw,
        model=HAIKU,
        prompts=prompt_refs(),
        context=CONTEXT,
        redactor=Redactor([]),
    )


@pytest.mark.parametrize(
    ("name", "category", "fmt", "expected"),
    [
        ("Document.pdf", "ANK", "pdf", "notice"),  # rule 1
        ("Aankondiging opdracht.pdf", None, "pdf", "notice"),  # rule 2
        ("Publicatie EF14.pdf", None, "pdf", "notice"),  # rule 2 regex
        ("Nota van Inlichtingen 1.pdf", None, "pdf", "qa"),  # rule 3
        ("Vragen en antwoorden ronde 2.pdf", None, "pdf", "qa"),
        ("NvI 2.pdf", None, "pdf", "qa"),
        ("Programma van Eisen.pdf", None, "pdf", "requirements"),  # rule 4
        ("PvE definitief.docx", None, "docx", "requirements"),
        ("Inschrijvingsleidraad.pdf", None, "pdf", "guideline"),  # rule 5
        ("Beschrijvend document.pdf", None, "pdf", "guideline"),
        ("Conceptovereenkomst.pdf", None, "pdf", "contract"),  # rule 6
        ("ARVODI-2018.pdf", None, "pdf", "contract"),
        ("Tarieven.pdf", None, "pdf", "pricing"),  # rule 7
        ("Kostenblad.pdf", None, "pdf", "pricing"),
        ("Inschrijfformulier.xlsx", None, "xlsx", "pricing"),  # rule 7 via format
        ("Eigen verklaring.pdf", None, "pdf", "form"),  # rule 8
        ("Gedragsverklaring Aanbesteden.pdf", None, "pdf", "form"),
        ("Bijlage 4 Overzicht.pdf", None, "pdf", "annex"),  # rule 9
        ("Appendix A.pdf", None, "pdf", "annex"),
    ],
)
def test_each_rule_has_a_positive_name(name, category, fmt, expected):
    assert classify_by_rule(name, category, fmt) == expected


def test_all_nine_rules_are_covered():
    # Rules 5 and 8 each appear twice since DD5 amendment 2 (leidraad and UEA moved earlier).
    assert {r.order for r in RULES} == set(range(1, 10))


@pytest.mark.parametrize(
    ("name", "fmt", "expected"),
    [
        ("Nota van inlichtingen bij het Programma van Eisen", "pdf", "qa"),
        ("Bijlage 1 - Programma van eisen", "pdf", "requirements"),
        ("Bijlage 3 Conceptovereenkomst", "pdf", "contract"),
        ("Bijlage 5 UEA", "pdf", "form"),
        ("Bijlage 7 Prijzenblad.xlsx", "xlsx", "pricing"),
    ],
)
def test_order_cases(name, fmt, expected):
    assert classify_by_rule(name, None, fmt) == expected


@pytest.mark.parametrize(
    "name",
    [
        "NOTA VAN INLICHTINGEN 1.PDF",
        "nota van inlichtingen 1",
        "Nota   van\tInlichtingen  1.pdf",
        "  Nota van inlichtingen 1  ",
        "Nota_van__Inlichtingen_1",
        "Nota_ van inlichtingen 1",
    ],
)
def test_case_spacing_and_extension_variants(name):
    assert classify_by_rule(name, None, "pdf") == "qa"


def test_name_without_extension_matches():
    assert classify_by_rule("Bijlage 7 Prijzenblad", None, "xlsx") == "pricing"
    assert classify_by_rule("Selectieleidraad", None, "pdf") == "guideline"


def test_category_wins_over_name():
    assert classify_by_rule("Leidraad.pdf", "ANK", "pdf") == "notice"


def test_notice_name_rule_without_category():
    assert classify_by_rule("Aankondiging van de opdracht", None, "pdf") == "notice"
    assert classify_by_rule("Rooster EF 24.pdf", None, "pdf") == "notice"
    assert classify_by_rule("Beef 2024.pdf", None, "pdf") is None


def test_xlsx_format_needed_for_inschrijf_rule():
    assert classify_by_rule("Inschrijf sheet", None, "xlsx") == "pricing"
    assert classify_by_rule("Inschrijf sheet", None, "pdf") is None


@pytest.mark.parametrize("name", ["Zorgplan.pdf", "Overzicht", "Rapport 2024.docx", ""])
def test_no_match_gives_none(name):
    assert classify_by_rule(name, None, "pdf") is None


@pytest.mark.parametrize(
    ("name", "fmt", "expected"),
    [
        ("TN588373 - EFE3 Aankondiging van een opdracht", "pdf", "notice"),
        ("EFE2 Vooraankondiging", "pdf", "notice"),
        ("Publicatie EF16.pdf", "pdf", "notice"),
        ("Bijlage F Concept Overeenkomst GIBIT 2025 nav NvI 1", "pdf", "contract"),
        ("Bijlage C - Prijsformulier NVI 13-5-2026", "pdf", "pricing"),
        ("Nota van inlichtingen 2026-07-20-1", "pdf", "qa"),
        ("Aanbestedingsdocument", "pdf", "guideline"),
        ("Selectiedocument.pdf", "pdf", "guideline"),
        ("Vraagspecificatie", "pdf", "requirements"),
        ("20260316_NvI_DIL_Communicatiemanager", "pdf", "qa"),
        ("Bijlage_7_Prijzenblad.xlsx", "xlsx", "pricing"),
    ],
)
def test_dd5_amendment(name, fmt, expected):
    assert classify_by_rule(name, None, fmt) == expected


@pytest.mark.parametrize(
    "name",
    [
        "Bijlage 3 - Uniform Europees Aanbestedingsdocument UEA.pdf",
        "uea_596894_20260618143529.pdf",
    ],
)
def test_uea_is_a_form_before_the_guideline_rule(name):
    assert classify_by_rule(name, None, "pdf") == "form"


def test_uea_must_be_a_whole_word():
    assert classify_by_rule("Dueau rapport.pdf", None, "pdf") is None


def test_leidraad_is_checked_before_the_contract_rule():
    assert classify_by_rule("Aanbestedingsleidraad raamovereenkomst", None, "pdf") == "guideline"
    assert classify_by_rule("Concept raamovereenkomst", None, "pdf") == "contract"


def test_uea_does_not_override_qa_or_contract():
    assert classify_by_rule("Nota van inlichtingen UEA", None, "pdf") == "qa"
    assert classify_by_rule("Overeenkomst UEA", None, "pdf") == "contract"


# ---------------------------------------------------------------------------
# Classifier tests
# ---------------------------------------------------------------------------

DOC_CLASSIFY_OUTPUT = {"doc_type": "guideline", "reason": "The file describes the procedure."}


def test_classifier_rule_match_no_call():
    """When a rule matches, no gateway call is made."""
    provider = FakeProvider()
    env = make_env(provider)
    classifier = Classifier()
    doc_type, source = classifier.classify("Leidraad.pdf", None, "pdf", "Some text", env)
    assert doc_type == "guideline"
    assert source == "rule"
    assert len(provider.requests) == 0


def test_classifier_fallback_calls_gateway():
    """No rule match with text and env → one gateway call with stage doc_classify."""
    provider = FakeProvider(reply(DOC_CLASSIFY_OUTPUT))
    env = make_env(provider)
    classifier = Classifier()
    doc_type, source = classifier.classify(
        "Zorgplan.pdf", None, "pdf", "Dit is een zorgplan voor de opdracht.", env
    )
    assert doc_type == "guideline"
    assert source == "model"
    assert len(provider.requests) == 1
    # Check the stage is doc_classify (logged in call log)
    log = env.gateway._log  # type: ignore[attr-defined]
    assert log.records[0].stage == "doc_classify"


def test_classifier_fallback_contact_redacted():
    """The planted contact name must not appear in what is sent to the gateway."""
    from agent.fakes import PLANTED_CONTACT

    contact_name = PLANTED_CONTACT["contact_name"]
    first_page = f"Contact: {contact_name}. Dit document beschrijft de technische vereisten."

    redactor = Redactor([contact_name])
    provider = FakeProvider(reply({"doc_type": "requirements", "reason": "Requirements document."}))
    gw = Gateway({"anthropic": provider}, MemoryCallLog(), secrets=(), sleep=lambda _: None)
    env = StepEnv(
        gateway=gw,
        model=HAIKU,
        prompts=prompt_refs(),
        context=CONTEXT,
        redactor=redactor,
    )
    classifier = Classifier()
    doc_type, source = classifier.classify("Specificaties.pdf", None, "pdf", first_page, env)
    assert doc_type == "requirements"
    assert source == "model"
    assert contact_name not in provider.sent_text()


def test_classifier_fallback_invalid_output_twice_gives_default():
    """Two invalid outputs → SchemaValidationError → ('other', 'default')."""
    # 'notice' is not in ModelDocType, so this will fail schema validation
    bad_reply = reply({"doc_type": "notice", "reason": "Invalid type."})
    provider = FakeProvider(bad_reply, bad_reply)
    env = make_env(provider)
    classifier = Classifier()
    doc_type, source = classifier.classify(
        "Zorgplan.pdf", None, "pdf", "Some first page text.", env
    )
    assert doc_type == "other"
    assert source == "default"


def test_classifier_no_text_no_call():
    """No first page text → ('other', 'default') without any gateway call."""
    provider = FakeProvider()
    env = make_env(provider)
    classifier = Classifier()
    doc_type, source = classifier.classify("Zorgplan.pdf", None, "pdf", None, env)
    assert doc_type == "other"
    assert source == "default"
    assert len(provider.requests) == 0


def test_classifier_no_env_no_call():
    """env=None → ('other', 'default') without any call."""
    classifier = Classifier()
    doc_type, source = classifier.classify("Zorgplan.pdf", None, "pdf", "Some page text.", None)
    assert doc_type == "other"
    assert source == "default"


def test_classifier_model_share_report(capsys):
    """On 40 synthetic names, print how many reach the model (no rule match)."""
    names = [
        # Rule matches (should be classified by rule)
        "Leidraad aanbesteding.pdf",
        "Nota van Inlichtingen 1.pdf",
        "Programma van Eisen.pdf",
        "Conceptovereenkomst.pdf",
        "Tarieven.pdf",
        "Eigen verklaring.pdf",
        "Bijlage 1.pdf",
        "Aankondiging opdracht.pdf",
        "Inschrijvingsleidraad.pdf",
        "Selectieleidraad.pdf",
        "Vragen en antwoorden.pdf",
        "Nota van inlichtingen 2.pdf",
        "PvE definitief.docx",
        "Bijlage 1 - Programma van eisen.pdf",
        "NvI 3.pdf",
        "Tarieven 2026.pdf",
        "Prijs opgave.pdf",
        "Formulier inschrijving.pdf",
        "Bijlage 4 referentie.pdf",
        "Serviceovereenkomst SLA.pdf",  # "overeenkomst" → rule 6
        # No rule match (should reach the model)
        "Zorgplan.pdf",
        "Jaarverslag.pdf",
        "Overzicht.pdf",
        "Rapport analyse.docx",
        "Achtergrond informatieblad.pdf",
        "Marktconsultatie uitkomsten.pdf",
        "Gebruikershandleiding.pdf",
        "Technisch ontwerp v3.pdf",
        "Projectplan.pdf",
        "Specificatie omgevingsbeleid.pdf",
        "Reglement.pdf",
        "Handleiding inschrijfsysteem.pdf",
        "Informatiebijeenkomst slides.pptx",
        "Datamodel overzicht.pdf",
        "Functioneel ontwerp.pdf",
        "Systeemdocumentatie.pdf",
        "Kwaliteitsplan.pdf",
        "Communicatieplan.pdf",
        "Testplan.pdf",
        "Document ANK.pdf",  # name alone gives no rule match; category "ANK" tested separately
    ]
    assert len(names) == 40
    no_rule = sum(1 for n in names if classify_by_rule(n, None, "pdf") is None)
    print(f"Model reach: {no_rule}/{len(names)} ({100 * no_rule // len(names)}%)")
    captured = capsys.readouterr()
    assert "Model reach:" in captured.out
