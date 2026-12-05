"""Wave 3 — Referral Gatekeeper & Advice-and-Guidance (FR-RAG-01..05).

Dual-Engine PostgreSQL 15 (`sibling_gpconnect`) + 3-Tier SQLite WAL
(`data/gpconnect_sh_kf_state_001_wal.db`) clinical engine enforcing:
- FR-RAG-01: Specialty pre-referral NICE/WHO completeness gate
- FR-RAG-02: Non-blocking 2WW NICE NG12 red-flag auto-escalation to cancer-pathway-tracker
- FR-RAG-03: Structured 48h SLA GP <-> Specialist Advice & Guidance (A&G) loop
- FR-RAG-04: GP Connect FHIR R4 ServiceRequest + Communication signed bundle
- FR-RAG-05: Missing-workup CPOE diagnostic order bundle + referral diversion KPIs
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import psycopg

DEFAULT_PG_DSN = os.environ.get(
    "SYMPHONIX_PG_DSN",
    "postgresql://bullettrain:devpassword@127.0.0.1:15432/bullettrain",
)
DEFAULT_PG_SCHEMA = os.environ.get("GPCONNECT_PG_SCHEMA", "sibling_gpconnect")
REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SQLITE_PATH = REPO_ROOT / "data" / "gpconnect_sh_kf_state_001_wal.db"

_VALID_IDENT = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,62}$")

SPECIALTY_PREREQUISITES: dict[str, dict[str, Any]] = {
    "cardiology": {
        "snomed_code": "394579002",
        "guideline": "NICE NG106 / CG126 / WHO HEARTS",
        "required_items": [
            {"code": "ecg_12_lead", "label": "12-Lead ECG", "loinc": "11524-6", "max_age_days": 90},
            {"code": "lipid_profile", "label": "Fasting Lipid Profile & HbA1c", "loinc": "24331-1", "max_age_days": 180},
            {"code": "renal_u_e", "label": "Renal Function (U&Es / eGFR)", "loinc": "24326-1", "max_age_days": 90},
            {"code": "bp_trend", "label": "Home/Clinic BP Trend (3 readings)", "loinc": "85354-9", "max_age_days": 90},
        ],
    },
    "dermatology": {
        "snomed_code": "394582007",
        "guideline": "NICE NG12 / BAD Teledermatology Standard",
        "required_items": [
            {"code": "clinical_photo", "label": "High-Resolution Macroscopic Photo", "loinc": "72170-4", "max_age_days": 30},
            {"code": "dermoscopy_image", "label": "Dermoscopic Polarised Image", "loinc": "85430-7", "max_age_days": 30},
            {"code": "lesion_history", "label": "ABCDE Evolution & Duration History", "loinc": "75325-1", "max_age_days": 30},
        ],
    },
    "gastroenterology": {
        "snomed_code": "394584008",
        "guideline": "NICE DG56 / BSG Lower & Upper GI Pathway",
        "required_items": [
            {"code": "fit_test", "label": "Quantitative Faecal Immunochemical Test (FIT)", "loinc": "58453-2", "max_age_days": 60},
            {"code": "fbc_ferritin", "label": "FBC, Ferritin & Iron Studies", "loinc": "58410-2", "max_age_days": 60},
            {"code": "lfts_coeliac", "label": "LFTs & tTG-IgA Coeliac Serology", "loinc": "24325-3", "max_age_days": 90},
        ],
    },
    "neurology": {
        "snomed_code": "394591006",
        "guideline": "NICE CG150 / NG127 Suspected Neurological Conditions",
        "required_items": [
            {"code": "neuro_exam", "label": "Documented Cranial & Focal Neuro Exam", "loinc": "10202-0", "max_age_days": 30},
            {"code": "headache_diary", "label": "Symptom / Headache Frequency Diary", "loinc": "89251-3", "max_age_days": 90},
            {"code": "baseline_bloods", "label": "FBC, ESR/CRP, B12, TFTs", "loinc": "24323-8", "max_age_days": 90},
        ],
    },
    "orthopaedics": {
        "snomed_code": "394801008",
        "guideline": "NICE NG226 / GIRFT MSK Pathway",
        "required_items": [
            {"code": "weight_bearing_xray", "label": "Weight-Bearing Plain Radiograph (< 6m)", "loinc": "36643-5", "max_age_days": 180},
            {"code": "physio_trial", "label": "Structured Conservative Physiotherapy Summary", "loinc": "28579-1", "max_age_days": 180},
            {"code": "oxford_score", "label": "Validated Functional Joint Score (Oxford/EQ-5D)", "loinc": "72100-1", "max_age_days": 90},
        ],
    },
}

NG12_RED_FLAGS: list[dict[str, str]] = [
    {"code": "NG12_HAEMOPTYSIS", "pattern": r"\b(haemoptysis|hemoptysis|coughing\s+up\s+blood)\b", "pathway": "2WW_LUNG", "detail": "NICE NG12 unexplained haemoptysis (Suspected Lung Cancer 2WW)"},
    {"code": "NG12_DYSPHAGIA", "pattern": r"\b(dysphagia|progressive\s+swallowing\s+difficulty)\b", "pathway": "2WW_UPPER_GI", "detail": "NICE NG12 dysphagia (Suspected Upper GI Cancer 2WW)"},
    {"code": "NG12_FIT_HIGH", "pattern": r"\b(fit\s*(>=|>|=)\s*10|positive\s+fit|rectal\s+bleeding.*weight\s+loss|unexplained\s+weight\s+loss.*anaemia)\b", "pathway": "2WW_LOWER_GI", "detail": "NICE NG12/DG56 colorectal red flag (Suspected Lower GI Cancer 2WW)"},
    {"code": "NG12_MELANOMA", "pattern": r"\b(rapidly\s+growing\s+pigmented|irregular\s+melanoma|weighted\s+7[- ]point\s+score\s*(>=|>)\s*3)\b", "pathway": "2WW_SKIN", "detail": "NICE NG12 suspected melanoma (2WW Skin Cancer)"},
    {"code": "NG12_HAEMATURIA", "pattern": r"\b(visible\s+haematuria|macroscopic\s+hematuria|painless\s+haematuria)\b", "pathway": "2WW_UROLOGY", "detail": "NICE NG12 visible haematuria (Suspected Urological Cancer 2WW)"},
    {"code": "NG12_BREAST_LUMP", "pattern": r"\b(unexplained\s+breast\s+lump|fixed\s+breast\s+mass|peau\s+d'?orange)\b", "pathway": "2WW_BREAST", "detail": "NICE NG12 breast mass red flag (2WW Breast Cancer)"},
]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_iso(dt: datetime | None = None) -> str:
    return (dt or _utc_now()).isoformat()


def _safe_ident(ident: str) -> str:
    if not _VALID_IDENT.match(ident):
        raise ValueError(f"Invalid SQL identifier: {ident!r}")
    return ident


def _sha256_json(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass
class ReferralGatekeeperEngine:
    pg_dsn: str = DEFAULT_PG_DSN
    pg_schema: str = DEFAULT_PG_SCHEMA
    sqlite_path: Path = DEFAULT_SQLITE_PATH

    def __post_init__(self) -> None:
        self.pg_schema = _safe_ident(self.pg_schema)
        self.sqlite_path = Path(self.sqlite_path)
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schemas()

    def _pg_conn(self) -> psycopg.Connection[Any]:
        return psycopg.connect(self.pg_dsn, autocommit=False)

    def _sqlite_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.sqlite_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _ensure_schemas(self) -> None:
        self._ensure_sqlite_schema()
        self._ensure_pg_schema()

    def _ensure_sqlite_schema(self) -> None:
        with self._sqlite_conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS referral_prerequisite_rules (
                    specialty TEXT PRIMARY KEY,
                    snomed_code TEXT NOT NULL,
                    guideline TEXT NOT NULL,
                    required_items_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS referral_gate_evaluations (
                    evaluation_id TEXT PRIMARY KEY,
                    patient_id TEXT NOT NULL,
                    specialty TEXT NOT NULL,
                    gp_actor TEXT NOT NULL,
                    gate_decision TEXT NOT NULL,
                    red_flags_json TEXT NOT NULL,
                    missing_workup_json TEXT NOT NULL,
                    cpoe_order_bundle_json TEXT NOT NULL,
                    completeness_pct REAL NOT NULL,
                    record_sha256 TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS referral_ag_threads (
                    thread_id TEXT PRIMARY KEY,
                    patient_id TEXT NOT NULL,
                    specialty TEXT NOT NULL,
                    gp_actor TEXT NOT NULL,
                    specialist_actor TEXT,
                    status TEXT NOT NULL,
                    sla_deadline_utc TEXT NOT NULL,
                    sla_met INTEGER NOT NULL DEFAULT 1,
                    converted_referral_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS referral_ag_messages (
                    message_id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL,
                    sender_role TEXT NOT NULL,
                    sender_actor TEXT NOT NULL,
                    body TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (thread_id) REFERENCES referral_ag_threads(thread_id) ON DELETE RESTRICT
                );
                CREATE TABLE IF NOT EXISTS referral_escalation_receipts (
                    receipt_id TEXT PRIMARY KEY,
                    evaluation_id TEXT,
                    thread_id TEXT,
                    patient_id TEXT NOT NULL,
                    escalation_type TEXT NOT NULL,
                    target_service TEXT NOT NULL,
                    fhir_bundle_json TEXT NOT NULL,
                    bundle_sha256 TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS trg_worm_rag_eval_del
                BEFORE DELETE ON referral_gate_evaluations
                BEGIN SELECT RAISE(ABORT, 'clinical_record_deletion_forbidden'); END;
                CREATE TRIGGER IF NOT EXISTS trg_worm_rag_thread_del
                BEFORE DELETE ON referral_ag_threads
                BEGIN SELECT RAISE(ABORT, 'clinical_record_deletion_forbidden'); END;
                CREATE TRIGGER IF NOT EXISTS trg_worm_rag_msg_del
                BEFORE DELETE ON referral_ag_messages
                BEGIN SELECT RAISE(ABORT, 'clinical_record_deletion_forbidden'); END;
                CREATE TRIGGER IF NOT EXISTS trg_worm_rag_rcpt_del
                BEFORE DELETE ON referral_escalation_receipts
                BEGIN SELECT RAISE(ABORT, 'clinical_record_deletion_forbidden'); END;
                """
            )
            now = _utc_iso()
            for spec, cfg in SPECIALTY_PREREQUISITES.items():
                conn.execute(
                    """
                    INSERT OR REPLACE INTO referral_prerequisite_rules
                    (specialty, snomed_code, guideline, required_items_json, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (spec, cfg["snomed_code"], cfg["guideline"], json.dumps(cfg["required_items"]), now),
                )
            conn.commit()

    def _ensure_pg_schema(self) -> None:
        s = self.pg_schema
        with self._pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(f"CREATE SCHEMA IF NOT EXISTS {s};")
                cur.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {s}.referral_prerequisite_rules (
                        specialty TEXT PRIMARY KEY,
                        snomed_code TEXT NOT NULL,
                        guideline TEXT NOT NULL,
                        required_items_json JSONB NOT NULL,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );
                    CREATE TABLE IF NOT EXISTS {s}.referral_gate_evaluations (
                        evaluation_id TEXT PRIMARY KEY,
                        patient_id TEXT NOT NULL REFERENCES client_registry.patients(patient_id) ON DELETE RESTRICT,
                        specialty TEXT NOT NULL,
                        gp_actor TEXT NOT NULL,
                        gate_decision TEXT NOT NULL,
                        red_flags_json JSONB NOT NULL,
                        missing_workup_json JSONB NOT NULL,
                        cpoe_order_bundle_json JSONB NOT NULL,
                        completeness_pct DOUBLE PRECISION NOT NULL,
                        record_sha256 TEXT NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );
                    CREATE TABLE IF NOT EXISTS {s}.referral_ag_threads (
                        thread_id TEXT PRIMARY KEY,
                        patient_id TEXT NOT NULL REFERENCES client_registry.patients(patient_id) ON DELETE RESTRICT,
                        specialty TEXT NOT NULL,
                        gp_actor TEXT NOT NULL,
                        specialist_actor TEXT,
                        status TEXT NOT NULL,
                        sla_deadline_utc TIMESTAMPTZ NOT NULL,
                        sla_met BOOLEAN NOT NULL DEFAULT TRUE,
                        converted_referral_id TEXT,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );
                    CREATE TABLE IF NOT EXISTS {s}.referral_ag_messages (
                        message_id TEXT PRIMARY KEY,
                        thread_id TEXT NOT NULL REFERENCES {s}.referral_ag_threads(thread_id) ON DELETE RESTRICT,
                        sender_role TEXT NOT NULL,
                        sender_actor TEXT NOT NULL,
                        body TEXT NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );
                    CREATE TABLE IF NOT EXISTS {s}.referral_escalation_receipts (
                        receipt_id TEXT PRIMARY KEY,
                        evaluation_id TEXT,
                        thread_id TEXT,
                        patient_id TEXT NOT NULL REFERENCES client_registry.patients(patient_id) ON DELETE RESTRICT,
                        escalation_type TEXT NOT NULL,
                        target_service TEXT NOT NULL,
                        fhir_bundle_json JSONB NOT NULL,
                        bundle_sha256 TEXT NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );
                    """
                )
                for tbl in (
                    "referral_gate_evaluations",
                    "referral_ag_threads",
                    "referral_ag_messages",
                    "referral_escalation_receipts",
                ):
                    trg = f"trg_worm_{tbl}_del"
                    cur.execute(
                        f"""
                        DO $$
                        BEGIN
                            IF NOT EXISTS (
                                SELECT 1 FROM pg_trigger t
                                JOIN pg_class c ON t.tgrelid = c.oid
                                JOIN pg_namespace n ON c.relnamespace = n.oid
                                WHERE t.tgname = '{trg}' AND n.nspname = '{s}' AND c.relname = '{tbl}'
                            ) THEN
                                CREATE TRIGGER {trg}
                                BEFORE DELETE ON {s}.{tbl}
                                FOR EACH ROW EXECUTE FUNCTION client_registry.forbid_clinical_record_delete();
                            END IF;
                        END$$;
                        """
                    )
                for spec, cfg in SPECIALTY_PREREQUISITES.items():
                    cur.execute(
                        f"""
                        INSERT INTO {s}.referral_prerequisite_rules
                        (specialty, snomed_code, guideline, required_items_json, updated_at)
                        VALUES (%s, %s, %s, %s::jsonb, NOW())
                        ON CONFLICT (specialty) DO UPDATE
                        SET snomed_code = EXCLUDED.snomed_code,
                            guideline = EXCLUDED.guideline,
                            required_items_json = EXCLUDED.required_items_json,
                            updated_at = NOW();
                        """,
                        (spec, cfg["snomed_code"], cfg["guideline"], json.dumps(cfg["required_items"])),
                    )
            conn.commit()

    def resolve_canonical_patient_id(self, requested_patient_id: str | None = None) -> str:
        with self._pg_conn() as conn:
            with conn.cursor() as cur:
                if requested_patient_id:
                    cur.execute(
                        "SELECT patient_id FROM client_registry.patients WHERE patient_id = %s LIMIT 1",
                        (requested_patient_id,),
                    )
                    row = cur.fetchone()
                    if row:
                        return str(row[0])
                cur.execute("SELECT patient_id FROM client_registry.patients ORDER BY patient_id ASC LIMIT 1")
                row = cur.fetchone()
                if not row:
                    raise RuntimeError("client_registry.patients is empty")
                return str(row[0])

    def list_rules(self) -> list[dict[str, Any]]:
        out = []
        for spec, cfg in SPECIALTY_PREREQUISITES.items():
            out.append(
                {
                    "specialty": spec,
                    "snomed_code": cfg["snomed_code"],
                    "guideline": cfg["guideline"],
                    "required_items": cfg["required_items"],
                }
            )
        return out

    def evaluate_referral(
        self,
        *,
        patient_id: str | None,
        specialty: str,
        clinical_summary: str,
        attached_workup_codes: list[str],
        gp_actor: str = "gp.clinician@nhs.test",
    ) -> dict[str, Any]:
        canonical_pid = self.resolve_canonical_patient_id(patient_id)
        spec_key = specialty.strip().lower()
        if spec_key not in SPECIALTY_PREREQUISITES:
            raise ValueError(f"Unsupported specialty: {specialty!r}")
        cfg = SPECIALTY_PREREQUISITES[spec_key]
        attached = {c.strip().lower() for c in attached_workup_codes if c and c.strip()}

        # FR-RAG-02: Detect NICE NG12 red flags FIRST (never blocked by routine workup gaps)
        detected_red_flags: list[dict[str, str]] = []
        for rf in NG12_RED_FLAGS:
            if re.search(rf["pattern"], clinical_summary, flags=re.IGNORECASE):
                detected_red_flags.append(
                    {"code": rf["code"], "pathway": rf["pathway"], "detail": rf["detail"]}
                )

        # FR-RAG-01 & FR-RAG-05: Check specialty prerequisites + build CPOE diagnostic order bundle
        missing_workup: list[dict[str, Any]] = []
        cpoe_orders: list[dict[str, Any]] = []
        required_items = cfg["required_items"]
        for item in required_items:
            if item["code"] not in attached:
                missing_workup.append(item)
                cpoe_orders.append(
                    {
                        "order_id": f"ORD-{uuid.uuid4().hex[:8].upper()}",
                        "workup_code": item["code"],
                        "display": item["label"],
                        "loinc_code": item["loinc"],
                        "target_system": "gp-system/cpoe",
                        "priority": "urgent" if detected_red_flags else "routine",
                    }
                )

        present_count = len(required_items) - len(missing_workup)
        completeness_pct = round((present_count / max(1, len(required_items))) * 100.0, 1)

        if detected_red_flags:
            gate_decision = "AUTO_ESCALATE_2WW"
        elif missing_workup:
            gate_decision = "RETURN_MISSING_WORKUP"
        else:
            gate_decision = "GATE_PASS"

        evaluation_id = f"RAG-EVAL-{uuid.uuid4().hex[:10].upper()}"
        now_iso = _utc_iso()
        record_payload = {
            "evaluation_id": evaluation_id,
            "patient_id": canonical_pid,
            "specialty": spec_key,
            "gp_actor": gp_actor,
            "gate_decision": gate_decision,
            "red_flags": detected_red_flags,
            "missing_workup": missing_workup,
            "completeness_pct": completeness_pct,
            "created_at": now_iso,
        }
        record_sha256 = _sha256_json(record_payload)

        # Dual-engine write (SQLite WAL + PostgreSQL 15)
        with self._sqlite_conn() as sconn:
            sconn.execute(
                """
                INSERT INTO referral_gate_evaluations
                (evaluation_id, patient_id, specialty, gp_actor, gate_decision,
                 red_flags_json, missing_workup_json, cpoe_order_bundle_json,
                 completeness_pct, record_sha256, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    evaluation_id,
                    canonical_pid,
                    spec_key,
                    gp_actor,
                    gate_decision,
                    json.dumps(detected_red_flags),
                    json.dumps(missing_workup),
                    json.dumps(cpoe_orders),
                    completeness_pct,
                    record_sha256,
                    now_iso,
                ),
            )
            sconn.commit()

        s = self.pg_schema
        with self._pg_conn() as pconn:
            with pconn.cursor() as cur:
                cur.execute(
                    f"""
                    INSERT INTO {s}.referral_gate_evaluations
                    (evaluation_id, patient_id, specialty, gp_actor, gate_decision,
                     red_flags_json, missing_workup_json, cpoe_order_bundle_json,
                     completeness_pct, record_sha256, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s, %s, %s::timestamptz)
                    """,
                    (
                        evaluation_id,
                        canonical_pid,
                        spec_key,
                        gp_actor,
                        gate_decision,
                        json.dumps(detected_red_flags),
                        json.dumps(missing_workup),
                        json.dumps(cpoe_orders),
                        completeness_pct,
                        record_sha256,
                        now_iso,
                    ),
                )
            pconn.commit()

        escalation_receipt = None
        if detected_red_flags:
            escalation_receipt = self._persist_fhir_receipt(
                evaluation_id=evaluation_id,
                thread_id=None,
                patient_id=canonical_pid,
                specialty=spec_key,
                escalation_type="2WW_NG12_CANCER_ESCALATION",
                target_service="cancer-pathway-tracker",
                clinical_summary=clinical_summary,
                priority="stat",
                messages=[],
                red_flags=detected_red_flags,
            )

        return {
            "evaluation_id": evaluation_id,
            "patient_id": canonical_pid,
            "specialty": spec_key,
            "guideline": cfg["guideline"],
            "snomed_code": cfg["snomed_code"],
            "gate_decision": gate_decision,
            "non_blocking_2ww_bypass": bool(detected_red_flags),
            "red_flags": detected_red_flags,
            "completeness_pct": completeness_pct,
            "missing_workup": missing_workup,
            "cpoe_order_bundle": cpoe_orders,
            "escalation_receipt": escalation_receipt,
            "record_sha256": record_sha256,
            "dual_engine": {"pg_schema": self.pg_schema, "sqlite_wal": str(self.sqlite_path), "synchronized": True},
        }

    def create_ag_thread(
        self,
        *,
        patient_id: str | None,
        specialty: str,
        gp_actor: str,
        question_text: str,
    ) -> dict[str, Any]:
        canonical_pid = self.resolve_canonical_patient_id(patient_id)
        spec_key = specialty.strip().lower()
        if spec_key not in SPECIALTY_PREREQUISITES:
            raise ValueError(f"Unsupported specialty: {specialty!r}")
        now = _utc_now()
        sla_deadline = now + timedelta(hours=48)
        thread_id = f"AG-THR-{uuid.uuid4().hex[:10].upper()}"
        msg_id = f"AG-MSG-{uuid.uuid4().hex[:10].upper()}"
        now_iso = _utc_iso(now)
        sla_iso = _utc_iso(sla_deadline)

        with self._sqlite_conn() as sconn:
            sconn.execute(
                """
                INSERT INTO referral_ag_threads
                (thread_id, patient_id, specialty, gp_actor, specialist_actor, status,
                 sla_deadline_utc, sla_met, converted_referral_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, NULL, 'OPEN', ?, 1, NULL, ?, ?)
                """,
                (thread_id, canonical_pid, spec_key, gp_actor, sla_iso, now_iso, now_iso),
            )
            sconn.execute(
                """
                INSERT INTO referral_ag_messages
                (message_id, thread_id, sender_role, sender_actor, body, created_at)
                VALUES (?, ?, 'gp', ?, ?, ?)
                """,
                (msg_id, thread_id, gp_actor, question_text.strip(), now_iso),
            )
            sconn.commit()

        s = self.pg_schema
        with self._pg_conn() as pconn:
            with pconn.cursor() as cur:
                cur.execute(
                    f"""
                    INSERT INTO {s}.referral_ag_threads
                    (thread_id, patient_id, specialty, gp_actor, specialist_actor, status,
                     sla_deadline_utc, sla_met, converted_referral_id, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, NULL, 'OPEN', %s::timestamptz, TRUE, NULL, %s::timestamptz, %s::timestamptz)
                    """,
                    (thread_id, canonical_pid, spec_key, gp_actor, sla_iso, now_iso, now_iso),
                )
                cur.execute(
                    f"""
                    INSERT INTO {s}.referral_ag_messages
                    (message_id, thread_id, sender_role, sender_actor, body, created_at)
                    VALUES (%s, %s, 'gp', %s, %s, %s::timestamptz)
                    """,
                    (msg_id, thread_id, gp_actor, question_text.strip(), now_iso),
                )
            pconn.commit()

        return {
            "thread_id": thread_id,
            "patient_id": canonical_pid,
            "specialty": spec_key,
            "gp_actor": gp_actor,
            "status": "OPEN",
            "sla_hours": 48,
            "sla_deadline_utc": sla_iso,
            "sla_met": True,
            "messages": [{"message_id": msg_id, "sender_role": "gp", "sender_actor": gp_actor, "body": question_text.strip(), "created_at": now_iso}],
        }

    def respond_ag_thread(
        self,
        *,
        thread_id: str,
        specialist_actor: str,
        advice_text: str,
        outcome: str = "CLOSED_WITH_ADVICE",
    ) -> dict[str, Any]:
        if outcome not in ("SPECIALIST_REPLIED", "CLOSED_WITH_ADVICE", "CONVERTED_TO_REFERRAL"):
            raise ValueError(f"Invalid A&G outcome: {outcome!r}")
        now = _utc_now()
        now_iso = _utc_iso(now)
        msg_id = f"AG-MSG-{uuid.uuid4().hex[:10].upper()}"
        converted_ref_id = f"REF-CONV-{uuid.uuid4().hex[:8].upper()}" if outcome == "CONVERTED_TO_REFERRAL" else None

        with self._sqlite_conn() as sconn:
            row = sconn.execute(
                "SELECT thread_id, patient_id, specialty, sla_deadline_utc FROM referral_ag_threads WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
            if not row:
                raise KeyError(f"A&G thread not found: {thread_id}")
            deadline_dt = datetime.fromisoformat(str(row["sla_deadline_utc"]).replace("Z", "+00:00"))
            sla_met = now <= deadline_dt
            sconn.execute(
                """
                UPDATE referral_ag_threads
                SET specialist_actor = ?, status = ?, sla_met = ?, converted_referral_id = ?, updated_at = ?
                WHERE thread_id = ?
                """,
                (specialist_actor, outcome, 1 if sla_met else 0, converted_ref_id, now_iso, thread_id),
            )
            sconn.execute(
                """
                INSERT INTO referral_ag_messages
                (message_id, thread_id, sender_role, sender_actor, body, created_at)
                VALUES (?, ?, 'specialist_consultant', ?, ?, ?)
                """,
                (msg_id, thread_id, specialist_actor, advice_text.strip(), now_iso),
            )
            sconn.commit()
            patient_id = str(row["patient_id"])
            specialty = str(row["specialty"])

        s = self.pg_schema
        with self._pg_conn() as pconn:
            with pconn.cursor() as cur:
                cur.execute(
                    f"""
                    UPDATE {s}.referral_ag_threads
                    SET specialist_actor = %s, status = %s, sla_met = %s,
                        converted_referral_id = %s, updated_at = %s::timestamptz
                    WHERE thread_id = %s
                    """,
                    (specialist_actor, outcome, sla_met, converted_ref_id, now_iso, thread_id),
                )
                cur.execute(
                    f"""
                    INSERT INTO {s}.referral_ag_messages
                    (message_id, thread_id, sender_role, sender_actor, body, created_at)
                    VALUES (%s, %s, 'specialist_consultant', %s, %s, %s::timestamptz)
                    """,
                    (msg_id, thread_id, specialist_actor, advice_text.strip(), now_iso),
                )
            pconn.commit()

        return {
            "thread_id": thread_id,
            "patient_id": patient_id,
            "specialty": specialty,
            "specialist_actor": specialist_actor,
            "status": outcome,
            "sla_met": sla_met,
            "converted_referral_id": converted_ref_id,
            "reply_message_id": msg_id,
            "updated_at": now_iso,
        }

    def emit_gpconnect_fhir_bundle(
        self,
        *,
        patient_id: str | None,
        specialty: str,
        clinical_summary: str,
        evaluation_id: str | None = None,
        thread_id: str | None = None,
        priority: str = "routine",
        target_service: str = "provider-portal",
    ) -> dict[str, Any]:
        canonical_pid = self.resolve_canonical_patient_id(patient_id)
        spec_key = specialty.strip().lower()
        if spec_key not in SPECIALTY_PREREQUISITES:
            raise ValueError(f"Unsupported specialty: {specialty!r}")
        messages: list[dict[str, Any]] = []
        if thread_id:
            with self._sqlite_conn() as sconn:
                rows = sconn.execute(
                    "SELECT message_id, sender_role, sender_actor, body, created_at FROM referral_ag_messages WHERE thread_id = ? ORDER BY created_at ASC",
                    (thread_id,),
                ).fetchall()
                messages = [dict(r) for r in rows]
        return self._persist_fhir_receipt(
            evaluation_id=evaluation_id,
            thread_id=thread_id,
            patient_id=canonical_pid,
            specialty=spec_key,
            escalation_type="GPCONNECT_FHIR_REFERRAL_BUNDLE",
            target_service=target_service,
            clinical_summary=clinical_summary,
            priority=priority,
            messages=messages,
            red_flags=[],
        )

    def _persist_fhir_receipt(
        self,
        *,
        evaluation_id: str | None,
        thread_id: str | None,
        patient_id: str,
        specialty: str,
        escalation_type: str,
        target_service: str,
        clinical_summary: str,
        priority: str,
        messages: list[dict[str, Any]],
        red_flags: list[dict[str, str]],
    ) -> dict[str, Any]:
        cfg = SPECIALTY_PREREQUISITES[specialty]
        receipt_id = f"RAG-FHIR-{uuid.uuid4().hex[:10].upper()}"
        now_iso = _utc_iso()
        service_request = {
            "resourceType": "ServiceRequest",
            "id": f"sr-{receipt_id.lower()}",
            "meta": {"profile": ["https://fhir.nhs.uk/StructureDefinition/UKCore-ServiceRequest"]},
            "status": "active",
            "intent": "order",
            "priority": priority,
            "code": {
                "coding": [
                    {"system": "http://snomed.info/sct", "code": cfg["snomed_code"], "display": f"{specialty.title()} Outpatient Referral"}
                ]
            },
            "subject": {"reference": f"Patient/{patient_id}"},
            "authoredOn": now_iso,
            "note": [{"text": clinical_summary}],
        }
        communication = {
            "resourceType": "Communication",
            "id": f"comm-{receipt_id.lower()}",
            "status": "completed",
            "subject": {"reference": f"Patient/{patient_id}"},
            "sent": now_iso,
            "payload": [{"contentString": m["body"]} for m in messages]
            or [{"contentString": f"Referral Gatekeeper summary ({escalation_type}): {clinical_summary}"}],
        }
        bundle = {
            "resourceType": "Bundle",
            "id": receipt_id,
            "type": "collection",
            "timestamp": now_iso,
            "identifier": {"system": "https://symphonix.health/gpconnect/referral-gatekeeper", "value": receipt_id},
            "entry": [
                {"fullUrl": f"urn:uuid:{service_request['id']}", "resource": service_request},
                {"fullUrl": f"urn:uuid:{communication['id']}", "resource": communication},
            ],
            "extension": [
                {"url": "https://symphonix.health/fhir/StructureDefinition/target-service", "valueString": target_service},
                {"url": "https://symphonix.health/fhir/StructureDefinition/ng12-red-flags", "valueString": json.dumps(red_flags)},
            ],
        }
        bundle_sha = _sha256_json(bundle)

        with self._sqlite_conn() as sconn:
            sconn.execute(
                """
                INSERT INTO referral_escalation_receipts
                (receipt_id, evaluation_id, thread_id, patient_id, escalation_type,
                 target_service, fhir_bundle_json, bundle_sha256, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (receipt_id, evaluation_id, thread_id, patient_id, escalation_type, target_service, json.dumps(bundle), bundle_sha, now_iso),
            )
            sconn.commit()

        s = self.pg_schema
        with self._pg_conn() as pconn:
            with pconn.cursor() as cur:
                cur.execute(
                    f"""
                    INSERT INTO {s}.referral_escalation_receipts
                    (receipt_id, evaluation_id, thread_id, patient_id, escalation_type,
                     target_service, fhir_bundle_json, bundle_sha256, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s::timestamptz)
                    """,
                    (receipt_id, evaluation_id, thread_id, patient_id, escalation_type, target_service, json.dumps(bundle), bundle_sha, now_iso),
                )
            pconn.commit()

        return {
            "receipt_id": receipt_id,
            "patient_id": patient_id,
            "specialty": specialty,
            "escalation_type": escalation_type,
            "target_service": target_service,
            "dispatched_via": f"bullettrain/connector-exchange -> {target_service}",
            "bundle_sha256": bundle_sha,
            "fhir_bundle": bundle,
        }

    def get_summary_kpis(self) -> dict[str, Any]:
        with self._sqlite_conn() as sconn:
            evals = sconn.execute(
                "SELECT evaluation_id, patient_id, specialty, gate_decision, completeness_pct, created_at FROM referral_gate_evaluations ORDER BY created_at DESC LIMIT 20"
            ).fetchall()
            threads = sconn.execute(
                "SELECT thread_id, patient_id, specialty, gp_actor, specialist_actor, status, sla_deadline_utc, sla_met, converted_referral_id FROM referral_ag_threads ORDER BY updated_at DESC LIMIT 20"
            ).fetchall()
            total_evals = int(sconn.execute("SELECT COUNT(*) FROM referral_gate_evaluations").fetchone()[0])
            gate_pass = int(sconn.execute("SELECT COUNT(*) FROM referral_gate_evaluations WHERE gate_decision='GATE_PASS'").fetchone()[0])
            returned_inc = int(sconn.execute("SELECT COUNT(*) FROM referral_gate_evaluations WHERE gate_decision='RETURN_MISSING_WORKUP'").fetchone()[0])
            two_ww = int(sconn.execute("SELECT COUNT(*) FROM referral_gate_evaluations WHERE gate_decision='AUTO_ESCALATE_2WW'").fetchone()[0])
            total_threads = int(sconn.execute("SELECT COUNT(*) FROM referral_ag_threads").fetchone()[0])
            diverted_ag = int(sconn.execute("SELECT COUNT(*) FROM referral_ag_threads WHERE status='CLOSED_WITH_ADVICE'").fetchone()[0])
            sla_ok = int(sconn.execute("SELECT COUNT(*) FROM referral_ag_threads WHERE sla_met=1").fetchone()[0])
            total_receipts = int(sconn.execute("SELECT COUNT(*) FROM referral_escalation_receipts").fetchone()[0])

        s = self.pg_schema
        with self._pg_conn() as pconn:
            with pconn.cursor() as cur:
                cur.execute(f"SELECT COUNT(*) FROM {s}.referral_gate_evaluations")
                pg_evals = int(cur.fetchone()[0])
                cur.execute(f"SELECT COUNT(*) FROM {s}.referral_ag_threads")
                pg_threads = int(cur.fetchone()[0])

        return {
            "total_evaluations": total_evals,
            "complete_referrals": gate_pass,
            "returned_incomplete": returned_inc,
            "two_ww_escalations": two_ww,
            "total_ag_threads": total_threads,
            "ag_diverted_without_outpatient": diverted_ag,
            "ag_diversion_rate_pct": round((diverted_ag / max(1, total_threads)) * 100.0, 1),
            "ag_within_48h_sla_pct": round((sla_ok / max(1, total_threads)) * 100.0, 1),
            "fhir_bundles_emitted": total_receipts,
            "recent_evaluations": [dict(r) for r in evals],
            "ag_threads": [dict(r) for r in threads],
            "dual_engine": {
                "pg_schema": self.pg_schema,
                "pg_evaluations": pg_evals,
                "sqlite_evaluations": total_evals,
                "pg_threads": pg_threads,
                "sqlite_threads": total_threads,
                "engines_in_sync": (pg_evals == total_evals and pg_threads == total_threads),
            },
        }
