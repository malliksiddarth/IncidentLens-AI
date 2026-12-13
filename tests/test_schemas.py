import pytest
from pydantic import ValidationError

from incidentlens.agents.schemas import CATEGORY_DESCRIPTIONS, InvestigationReport, LogFindings


def _report(**over):
    base = dict(
        incident_detected=True,
        severity="SEV2",
        root_cause_category="database_connection_pool_exhaustion",
        root_cause_summary="Pool exhausted.",
        affected_components=["shop-api"],
        confidence=0.8,
        evidence=[{"source": "logs", "finding": "pool timeouts", "quote": "QueuePool limit of size 5 overflow 5 reached"}],
        alternative_hypotheses=[],
        remediation_steps=[{"action": "restart", "rationale": "frees connections", "risk": "low", "requires_approval": True, "runbook_citation": "RB-002"}],
        uncertainty="none",
        timeline=[],
    )
    base.update(over)
    return base


def test_report_valid():
    r = InvestigationReport.model_validate(_report())
    assert r.root_cause_category == "database_connection_pool_exhaustion"


def test_confidence_percent_is_normalised():
    assert InvestigationReport.model_validate(_report(confidence=85)).confidence == pytest.approx(0.85)
    assert InvestigationReport.model_validate(_report(confidence="high")).confidence == 0.0


def test_unknown_category_rejected():
    with pytest.raises(ValidationError):
        InvestigationReport.model_validate(_report(root_cause_category="cosmic_rays"))


def test_list_limits_enforced():
    ev = [{"source": "logs", "finding": "x", "quote": "y"}] * 6
    with pytest.raises(ValidationError):
        InvestigationReport.model_validate(_report(evidence=ev))


def test_every_category_described():
    cats = InvestigationReport.model_fields["root_cause_category"].annotation.__args__
    assert set(cats) == set(CATEGORY_DESCRIPTIONS)


def test_findings_field_order_puts_evidence_before_anomalies():
    # small models generate JSON in schema order; evidence must not be the first casualty of truncation
    keys = list(LogFindings.model_fields)
    assert keys.index("evidence") < keys.index("anomalies")


def test_strings_are_bounded_in_schema_and_truncated_on_validation():
    from incidentlens.agents.llm import inline_schema

    schema = inline_schema(InvestigationReport.model_json_schema())
    assert schema["properties"]["root_cause_summary"]["maxLength"] == 500
    assert schema["properties"]["evidence"]["items"]["properties"]["quote"]["maxLength"] == 200
    r = InvestigationReport.model_validate(_report(root_cause_summary="x" * 2000))  # providers ignoring maxLength still validate
    assert len(r.root_cause_summary) == 500
