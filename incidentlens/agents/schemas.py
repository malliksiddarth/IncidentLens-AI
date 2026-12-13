"""Pydantic schemas for agent findings and the final investigation report."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field, field_validator


def Text(n: int):  # noqa: N802 - reads like a type
    """String bounded for generation (``maxLength`` in the JSON schema, enforced by Ollama's grammar) and
    truncated on validation (providers that ignore maxLength never fail validation because of length).

    Bounding strings matters: without it, small local models can fall into repetition loops inside a
    quoted string and burn the whole token budget."""
    return Annotated[str, AfterValidator(lambda v: v[:n]), Field(json_schema_extra={"maxLength": n})]

RootCauseCategory = Literal[
    "database_unavailable",
    "database_connection_pool_exhaustion",
    "database_lock_contention",
    "downstream_dependency_latency",
    "background_worker_failure",
    "configuration_error",
    "application_code_bug",
    "resource_saturation",
    "network_issue",
    "no_incident",
    "unknown",
]

CATEGORY_DESCRIPTIONS: dict[str, str] = {
    "database_unavailable": "the PostgreSQL server is down or refusing connections",
    "database_connection_pool_exhaustion": "the application's DB connection pool is exhausted (pool timeouts) while PostgreSQL itself is reachable",
    "database_lock_contention": "queries are slow or blocked on locks inside the database",
    "downstream_dependency_latency": "an external/downstream dependency (e.g. the payment gateway) is slow, making requests slow",
    "background_worker_failure": "the background order worker crashed or stopped, so the queue backlog grows",
    "configuration_error": "a bad runtime configuration change or deployment causes errors",
    "application_code_bug": "a defect in application code that is not explained by configuration",
    "resource_saturation": "CPU/memory exhaustion on the host",
    "network_issue": "network or DNS connectivity failures between services",
    "no_incident": "the system is healthy; only expected background noise (404/422/402, harmless deployments)",
    "unknown": "the evidence is insufficient to decide",
}

EvidenceSource = Literal["logs", "metrics", "traces", "database", "deployments", "health", "runbook", "incident_history"]


class EvidenceItem(BaseModel):
    source: EvidenceSource
    finding: Text(160) = Field(description="What this evidence shows, one sentence")
    quote: Text(200) = Field(description="Exact text or value copied verbatim from the tool output that supports the finding")


# Field order matters for small local models: JSON is generated in schema order, so the most
# important fields come first and lists are short, keeping outputs well inside the token budget.
class LogAnomaly(BaseModel):
    service: Text(40)
    level: Text(10)
    pattern: Text(160) = Field(description="the message pattern, copied from the tool output")
    count: int
    first_seen: Text(40)


class LogFindings(BaseModel):
    summary: Text(300) = Field(description="2 sentences: what the logs and traces show")
    incident_signals_present: bool = Field(description="true if logs/traces show abnormal errors beyond normal background noise")
    evidence: list[EvidenceItem] = Field(max_length=3)
    suspected_components: list[Text(40)] = Field(max_length=3)
    anomalies: list[LogAnomaly] = Field(max_length=3)


class MetricAnomaly(BaseModel):
    metric: Text(60)
    baseline: Text(60)
    current: Text(60)
    first_anomalous_at: Text(40)


class MetricFindings(BaseModel):
    summary: Text(300) = Field(description="2 sentences: what metrics, health and database status show")
    incident_signals_present: bool = Field(description="true if metrics/health show abnormal behaviour")
    database_status: Text(200) = Field(description="one short sentence on PostgreSQL reachability and connection state")
    service_health: Text(200) = Field(description="one short sentence on shop-api, order-worker and alerts")
    evidence: list[EvidenceItem] = Field(max_length=3)
    suspected_components: list[Text(40)] = Field(max_length=3)
    anomalies: list[MetricAnomaly] = Field(max_length=3)


class RunbookQueryPlan(BaseModel):
    search_queries: list[Text(160)] = Field(min_length=1, max_length=2, description="semantic search queries for the runbook knowledge base")
    components: list[Text(40)] = Field(max_length=3, description="components to filter on, e.g. database, shop-api, order-worker, payment-gateway, configuration")


class AlternativeHypothesis(BaseModel):
    category: RootCauseCategory
    explanation: Text(200)
    why_less_likely: Text(200)


class RemediationStep(BaseModel):
    action: Text(160)
    rationale: Text(200)
    risk: Literal["low", "medium", "high"]
    requires_approval: bool
    runbook_citation: Text(20) = Field(description="runbook id such as RB-001, or 'none'")


class TimelineEvent(BaseModel):
    time: Text(24) = Field(description="relative time such as T-53s")
    event: Text(160)


class InvestigationReport(BaseModel):
    incident_detected: bool
    severity: Literal["SEV1", "SEV2", "SEV3", "none"]
    root_cause_category: RootCauseCategory
    root_cause_summary: Text(500) = Field(description="2-3 sentences naming the most likely root cause and its impact")
    affected_components: list[Text(40)] = Field(max_length=4)
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: list[EvidenceItem] = Field(max_length=5)
    alternative_hypotheses: list[AlternativeHypothesis] = Field(max_length=2)
    remediation_steps: list[RemediationStep] = Field(max_length=3)
    uncertainty: Text(300) = Field(description="what is uncertain or could not be verified")
    timeline: list[TimelineEvent] = Field(max_length=3)

    @field_validator("confidence", mode="before")
    @classmethod
    def _norm_conf(cls, v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return 0.0
        return v / 100.0 if v > 1.0 else max(0.0, v)
