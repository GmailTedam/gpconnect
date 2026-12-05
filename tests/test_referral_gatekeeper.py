"""Wave 3 — Referral Gatekeeper & Advice-and-Guidance 14-Column Test Suite (FR-RAG-01..05).

Executes 5/5 canonical CAID 14-column scenarios against BOTH live PostgreSQL 15
(isolated `sibling_sbx_rag_<rand>` schema with `DROP SCHEMA ... CASCADE` teardown)
AND SQLite WAL (`tmp_path`), plus `BEFORE DELETE` WORM negative controls on both engines.
"""

from __future__ import annotations

import sqlite3
import sys
import uuid
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.app import app
from src.referral_gatekeeper_engine import DEFAULT_PG_DSN, ReferralGatekeeperEngine
from src.referral_gatekeeper_routes import set_referral_engine


@pytest.fixture()
def isolated_rag_client(tmp_path: Path):
    sbx_schema = f"sibling_sbx_rag_{uuid.uuid4().hex[:8]}"
    sqlite_file = tmp_path / "gpconnect_rag_wal.db"
    engine = ReferralGatekeeperEngine(
        pg_dsn=DEFAULT_PG_DSN,
        pg_schema=sbx_schema,
        sqlite_path=sqlite_file,
    )
    set_referral_engine(engine)
    client = TestClient(app)
    try:
        yield client, engine
    finally:
        set_referral_engine(None)
        with psycopg.connect(DEFAULT_PG_DSN, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(f"DROP SCHEMA IF EXISTS {sbx_schema} CASCADE;")


@pytest.mark.parametrize(
    "req_id",
    ["FR-RAG-01", "FR-RAG-02", "FR-RAG-03", "FR-RAG-04", "FR-RAG-05"],
)
def test_wave3_referral_gatekeeper_14col_scenarios(isolated_rag_client, req_id: str) -> None:
    client, engine = isolated_rag_client

    if req_id == "FR-RAG-01":
        # Incomplete cardiology referral blocked with exact missing prerequisites
        res = client.post(
            "/api/v1/referral-gatekeeper/evaluate",
            json={
                "specialty": "cardiology",
                "clinical_summary": "Routine exertional angina workup without lipids or renal bloods.",
                "attached_workup_codes": ["ecg_12_lead"],
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["gate_decision"] == "RETURN_MISSING_WORKUP"
        assert body["completeness_pct"] == 25.0
        missing_codes = {m["code"] for m in body["missing_workup"]}
        assert {"lipid_profile", "renal_u_e", "bp_trend"} == missing_codes

        # Complete dermatology referral passes cleanly
        res_pass = client.post(
            "/api/v1/referral-gatekeeper/evaluate",
            json={
                "specialty": "dermatology",
                "clinical_summary": "Atypical naevus with full imaging attached.",
                "attached_workup_codes": ["clinical_photo", "dermoscopy_image", "lesion_history"],
            },
        )
        assert res_pass.status_code == 200
        assert res_pass.json()["gate_decision"] == "GATE_PASS"
        assert res_pass.json()["completeness_pct"] == 100.0

        # Negative WORM control on BOTH PostgreSQL 15 and SQLite WAL
        with psycopg.connect(DEFAULT_PG_DSN, autocommit=False) as conn:
            with conn.cursor() as cur:
                with pytest.raises((psycopg.errors.InsufficientPrivilege, psycopg.errors.RaiseException)):
                    cur.execute(
                        f"DELETE FROM {engine.pg_schema}.referral_gate_evaluations WHERE evaluation_id = %s",
                        (body["evaluation_id"],),
                    )
                conn.rollback()
        with sqlite3.connect(str(engine.sqlite_path)) as sconn:
            with pytest.raises(sqlite3.IntegrityError):
                sconn.execute(
                    "DELETE FROM referral_gate_evaluations WHERE evaluation_id = ?",
                    (body["evaluation_id"],),
                )

    elif req_id == "FR-RAG-02":
        # NICE NG12 red flag MUST NEVER BE BLOCKED even when 0 workup items are attached
        res = client.post(
            "/api/v1/referral-gatekeeper/evaluate",
            json={
                "specialty": "gastroenterology",
                "clinical_summary": "68yo with progressive dysphagia and weight loss; no bloods yet.",
                "attached_workup_codes": [],
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["gate_decision"] == "AUTO_ESCALATE_2WW"
        assert body["non_blocking_2ww_bypass"] is True
        assert any(rf["code"] == "NG12_DYSPHAGIA" for rf in body["red_flags"])
        assert body["escalation_receipt"]["target_service"] == "cancer-pathway-tracker"
        assert body["escalation_receipt"]["fhir_bundle"]["entry"][0]["resource"]["priority"] == "stat"

    elif req_id == "FR-RAG-03":
        # Structured 48h SLA Advice & Guidance loop (open -> consultant advice -> divert)
        created = client.post(
            "/api/v1/referral-gatekeeper/ag-threads",
            json={
                "specialty": "cardiology",
                "gp_actor": "gp.patel@nhs.test",
                "question_text": "Borderline QTc 472ms prior to macrolide; primary care safe alternative?",
            },
        )
        assert created.status_code == 200
        thread = created.json()
        assert thread["status"] == "OPEN"
        assert thread["sla_hours"] == 48

        replied = client.post(
            f"/api/v1/referral-gatekeeper/ag-threads/{thread['thread_id']}/respond",
            json={
                "specialist_actor": "consultant.cardio@nhs.test",
                "advice_text": "Use doxycycline and repeat ECG in 14 days; outpatient clinic not needed.",
                "outcome": "CLOSED_WITH_ADVICE",
            },
        )
        assert replied.status_code == 200
        rbody = replied.json()
        assert rbody["status"] == "CLOSED_WITH_ADVICE"
        assert rbody["sla_met"] is True

    elif req_id == "FR-RAG-04":
        # Signed GP Connect FHIR R4 ServiceRequest + Communication bundle
        res = client.post(
            "/api/v1/referral-gatekeeper/fhir-bundle",
            json={
                "specialty": "neurology",
                "clinical_summary": "Refractory migraine despite topiramate and propranolol; neuro exam normal.",
                "priority": "urgent",
                "target_service": "provider-portal",
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert len(body["bundle_sha256"]) == 64
        rtypes = [e["resource"]["resourceType"] for e in body["fhir_bundle"]["entry"]]
        assert rtypes == ["ServiceRequest", "Communication"]
        assert body["fhir_bundle"]["entry"][0]["resource"]["code"]["coding"][0]["code"] == "394591006"

    elif req_id == "FR-RAG-05":
        # CPOE diagnostic order bundle + live KPIs + UI render check
        ev = client.post(
            "/api/v1/referral-gatekeeper/evaluate",
            json={
                "specialty": "orthopaedics",
                "clinical_summary": "Chronic knee osteoarthritis requesting arthroplasty review.",
                "attached_workup_codes": ["physio_trial"],
            },
        ).json()
        assert len(ev["cpoe_order_bundle"]) == 2
        assert all(o["target_system"] == "gp-system/cpoe" for o in ev["cpoe_order_bundle"])

        kpi = client.get("/api/v1/referral-gatekeeper/kpis").json()
        assert kpi["total_evaluations"] == 1
        assert kpi["returned_incomplete"] == 1
        assert kpi["dual_engine"]["engines_in_sync"] is True

        ui = client.get("/referral-gatekeeper-ui")
        assert ui.status_code == 200
        assert "data-testid=\"rag-tablist\"" in ui.text
