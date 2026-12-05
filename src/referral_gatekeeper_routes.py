"""FastAPI Routes & SFDS v2.4 Interactive UI for Wave 3 Referral Gatekeeper (FR-RAG-01..05)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

try:
    from .referral_gatekeeper_engine import ReferralGatekeeperEngine
except ImportError:
    from referral_gatekeeper_engine import ReferralGatekeeperEngine

_ENGINE: ReferralGatekeeperEngine | None = None


def get_referral_engine() -> ReferralGatekeeperEngine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = ReferralGatekeeperEngine()
    return _ENGINE


def set_referral_engine(engine: ReferralGatekeeperEngine | None) -> None:
    global _ENGINE
    _ENGINE = engine


class ReferralEvaluateRequest(BaseModel):
    patient_id: str | None = None
    specialty: str = Field(..., min_length=2)
    clinical_summary: str = Field(..., min_length=5)
    attached_workup_codes: list[str] = Field(default_factory=list)
    gp_actor: str = "gp.clinician@nhs.test"


class AgCreateRequest(BaseModel):
    patient_id: str | None = None
    specialty: str = Field(..., min_length=2)
    gp_actor: str = "gp.clinician@nhs.test"
    question_text: str = Field(..., min_length=5)


class AgRespondRequest(BaseModel):
    specialist_actor: str = "consultant.specialist@nhs.test"
    advice_text: str = Field(..., min_length=5)
    outcome: str = "CLOSED_WITH_ADVICE"


class FhirBundleRequest(BaseModel):
    patient_id: str | None = None
    specialty: str = Field(..., min_length=2)
    clinical_summary: str = Field(..., min_length=5)
    evaluation_id: str | None = None
    thread_id: str | None = None
    priority: str = "routine"
    target_service: str = "provider-portal"


router = APIRouter(tags=["referral-gatekeeper"])


@router.get("/api/v1/referral-gatekeeper/rules")
def list_referral_rules() -> dict[str, Any]:
    eng = get_referral_engine()
    return {"rules": eng.list_rules(), "pg_schema": eng.pg_schema}


@router.post("/api/v1/referral-gatekeeper/evaluate")
def evaluate_referral(body: ReferralEvaluateRequest) -> dict[str, Any]:
    eng = get_referral_engine()
    try:
        return eng.evaluate_referral(
            patient_id=body.patient_id,
            specialty=body.specialty,
            clinical_summary=body.clinical_summary,
            attached_workup_codes=body.attached_workup_codes,
            gp_actor=body.gp_actor,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/v1/referral-gatekeeper/ag-threads")
def create_ag_thread(body: AgCreateRequest) -> dict[str, Any]:
    eng = get_referral_engine()
    try:
        return eng.create_ag_thread(
            patient_id=body.patient_id,
            specialty=body.specialty,
            gp_actor=body.gp_actor,
            question_text=body.question_text,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/v1/referral-gatekeeper/ag-threads/{thread_id}/respond")
def respond_ag_thread(thread_id: str, body: AgRespondRequest) -> dict[str, Any]:
    eng = get_referral_engine()
    try:
        return eng.respond_ag_thread(
            thread_id=thread_id,
            specialist_actor=body.specialist_actor,
            advice_text=body.advice_text,
            outcome=body.outcome,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/v1/referral-gatekeeper/fhir-bundle")
def emit_fhir_bundle(body: FhirBundleRequest) -> dict[str, Any]:
    eng = get_referral_engine()
    try:
        return eng.emit_gpconnect_fhir_bundle(
            patient_id=body.patient_id,
            specialty=body.specialty,
            clinical_summary=body.clinical_summary,
            evaluation_id=body.evaluation_id,
            thread_id=body.thread_id,
            priority=body.priority,
            target_service=body.target_service,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/v1/referral-gatekeeper/kpis")
def referral_kpis() -> dict[str, Any]:
    return get_referral_engine().get_summary_kpis()


REFERRAL_GATEKEEPER_HTML = """<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>GP Connect · Referral Gatekeeper &amp; A&amp;G (FR-RAG-01..05) | Symphonix Health</title>
<style>
  :root, html[data-theme="dark"] {
    --bg: #080a2e; --card: #121445; --well: #0c0e38; --hdr: linear-gradient(90deg, #000 0%, #0b1952 65%, #1e40af 100%);
    --text: #f5f6fa; --muted: #c4c7d6; --border: #6366f1; --input-border: #818cf8; --accent: #4f46e5; --accent-fg: #ffffff;
    --btn-sec-bg: #1f2163; --btn-sec-fg: #f5f6fa; --badge-bg: #1e3a8a; --badge-fg: #ffffff; --input-bg: #0c0e38;
  }
  html[data-theme="light"] {
    --bg: #f1f5f9; --card: #ffffff; --well: #f8fafc; --hdr: linear-gradient(90deg, #0f172a 0%, #1e3a8a 100%);
    --text: #0f172a; --muted: #334155; --border: #64748b; --input-border: #475569; --accent: #1d4ed8; --accent-fg: #ffffff;
    --btn-sec-bg: #e2e8f0; --btn-sec-fg: #0f172a; --badge-bg: #1e3a8a; --badge-fg: #ffffff; --input-bg: #ffffff;
  }
  html[data-theme="high-contrast"] {
    --bg: #000000; --card: #000000; --well: #000000; --hdr: #000000;
    --text: #ffffff; --muted: #ffffff; --border: #ffffff; --input-border: #ffffff; --accent: #ffd43b; --accent-fg: #000000;
    --btn-sec-bg: #000000; --btn-sec-fg: #ffffff; --badge-bg: #ffd43b; --badge-fg: #000000; --input-bg: #000000;
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; width: 100%; height: 100vh; overflow: hidden; background: var(--bg); color: var(--text); font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; }
  .shell { display: flex; flex-direction: column; width: 100%; max-width: none; height: 100vh; overflow: hidden; }
  header.rag-hdr { display: flex; justify-content: space-between; align-items: center; padding: 8px 16px; background-color: #0f172a; background-image: var(--hdr); color: #ffffff; border-bottom: 1px solid var(--border); flex-shrink: 0; }
  header.rag-hdr h1 { margin: 0; font-size: 1.08rem; color: #ffffff; }
  .hdr-actions { display: flex; align-items: center; gap: 8px; }
  .theme-group { display: flex; align-items: center; gap: 6px; }
  .theme-btn { border: 1px solid #93c5fd; background: #0f172a; color: #ffffff; padding: 5px 10px; border-radius: 6px; cursor: pointer; font-size: 0.8rem; height: 32px; display: inline-flex; align-items: center; }
  .theme-btn.is-active { background: #fde047; color: #0f172a; border-color: #fde047; font-weight: 700; }
  nav.rag-nav { display: flex; align-items: center; justify-content: space-between; padding: 8px 16px; background: var(--card); border-bottom: 1px solid var(--border); flex-shrink: 0; }
  [role="tablist"] { display: flex; gap: 8px; flex-wrap: nowrap; align-items: center; }
  [role="tab"] { border: 1px solid var(--border); background: var(--btn-sec-bg); color: var(--btn-sec-fg); padding: 7px 14px; border-radius: 6px; cursor: pointer; font-weight: 600; font-size: 0.85rem; white-space: nowrap; min-height: 36px; }
  [role="tab"][aria-selected="true"] { background: var(--accent); color: var(--accent-fg); border-color: var(--accent); }
  main.rag-main { flex: 1 1 0%; min-height: 0; width: 100%; max-width: none; padding: 12px 16px; display: flex; flex-direction: column; overflow: hidden; }
  [role="tabpanel"] { display: grid; grid-template-columns: 1fr 1.25fr; gap: 14px; flex: 1 1 0%; min-height: 0; overflow: hidden; }
  [role="tabpanel"][hidden] { display: none !important; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 12px; display: flex; flex-direction: column; gap: 10px; min-height: 0; overflow: hidden; }
  .panel-body { display: flex; flex-direction: column; gap: 10px; flex: 1 1 0%; min-height: 0; padding: 8px; overflow: hidden; }
  .panel-foot { border-top: 1px solid var(--border); padding: 8px; font-size: 0.8rem; color: var(--muted); flex-shrink: 0; }
  .row-between { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
  .btn { border: 1px solid var(--border); border-radius: 6px; padding: 7px 12px; cursor: pointer; font-weight: 600; font-size: 0.84rem; min-height: 36px; }
  .btn-primary { background: var(--accent); color: var(--accent-fg); border-color: var(--accent); }
  .btn-sec { background: var(--btn-sec-bg); color: var(--btn-sec-fg); }
  .badge { display: inline-flex; align-items: center; height: 32px; padding: 0 10px; border-radius: 999px; background: var(--badge-bg); color: var(--badge-fg); font-size: 0.78rem; font-weight: 700; }
  label.fld { display: flex; flex-direction: column; gap: 4px; font-size: 0.82rem; font-weight: 600; color: var(--text); }
  input, select, textarea { background: var(--input-bg); color: var(--text); border: 1.5px solid var(--input-border); border-radius: 6px; padding: 7px 9px; font-size: 0.85rem; width: 100%; }
  .grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
  .grid-4 { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; }
  .kpi-box { background: var(--well); border: 1px solid var(--border); border-radius: 8px; padding: 10px; }
  .kpi-box small { display: block; color: var(--muted); font-size: 0.76rem; }
  .kpi-box strong { font-size: 1.15rem; color: var(--text); }
  .tbl-wrap { flex: 1 1 0%; min-height: 0; overflow-y: auto; }
  table { width: 100%; border-collapse: collapse; font-size: 0.83rem; }
  th, td { text-align: left; padding: 7px 8px; border-bottom: 1px solid var(--border); }
  th { background: var(--well); font-weight: 700; }
  footer.sxs-footer { display: flex; justify-content: space-between; align-items: center; padding: 6px 16px; background: var(--card); border-top: 1px solid var(--border); font-size: 0.78rem; color: var(--muted); flex-shrink: 0; }
</style>
</head>
<body>
<div class="shell">
  <header class="rag-hdr">
    <h1>GP Connect · Referral Gatekeeper &amp; Advice-and-Guidance (FR-RAG-01..05)</h1>
    <div class="hdr-actions">
      <span class="badge" data-testid="rag-dual-engine-badge">PG15 sibling_gpconnect + SQLite WAL</span>
      <div class="theme-group" role="group" aria-label="Theme mode">
        <button type="button" class="theme-btn" data-testid="theme-option-light" onclick="setTheme('light')">Light</button>
        <button type="button" class="theme-btn is-active" data-testid="theme-option-dark" onclick="setTheme('dark')">Dark</button>
        <button type="button" class="theme-btn" data-testid="theme-option-high-contrast" onclick="setTheme('high-contrast')">High Contrast</button>
      </div>
    </div>
  </header>

  <nav class="rag-nav" aria-label="Referral Gatekeeper Views">
    <div role="tablist" aria-label="Referral Gatekeeper Tabs" data-testid="rag-tablist">
      <button type="button" role="tab" aria-selected="true" data-testid="rag-tab-gate_eval" onclick="switchTab('gate_eval')">Pre-Referral Gate &amp; 2WW NG12</button>
      <button type="button" role="tab" aria-selected="false" data-testid="rag-tab-ag_loop" onclick="switchTab('ag_loop')">48h SLA Advice &amp; Guidance</button>
      <button type="button" role="tab" aria-selected="false" data-testid="rag-tab-fhir_bundle" onclick="switchTab('fhir_bundle')">GP Connect FHIR R4 Bundle</button>
      <button type="button" role="tab" aria-selected="false" data-testid="rag-tab-kpis_rules" onclick="switchTab('kpis_rules')">NICE/WHO Rules &amp; KPIs</button>
    </div>
    <span style="font-size:0.82rem;color:var(--muted);">Persona: GP / Care Coordinator · BulletTrain + Cancer Pathway Tracker Seam</span>
  </nav>

  <main class="rag-main">
    <div role="tabpanel" id="panel-gate_eval" data-testid="rag-panel-gate_eval">
      <section class="card">
        <div class="panel-body">
          <div class="row-between">
            <strong>Referral Completeness &amp; Red-Flag Evaluation (FR-RAG-01 / 02)</strong>
            <div style="display:flex;gap:6px;">
              <button type="button" class="btn btn-sec" data-testid="rag-preset-incomplete" onclick="loadPreset('incomplete')">Incomplete Block</button>
              <button type="button" class="btn btn-sec" data-testid="rag-preset-2ww" onclick="loadPreset('2ww')">2WW NG12 Escalate</button>
              <button type="button" class="btn btn-sec" data-testid="rag-preset-complete" onclick="loadPreset('complete')">Complete Pass</button>
            </div>
          </div>
          <div class="grid-2">
            <label class="fld"><span>Target Specialty</span>
              <select id="rag-specialty" data-testid="rag-select-specialty">
                <option value="cardiology">Cardiology (NICE NG106)</option>
                <option value="dermatology">Dermatology (BAD Telederm)</option>
                <option value="gastroenterology">Gastroenterology (NICE DG56)</option>
                <option value="neurology">Neurology (NICE CG150)</option>
                <option value="orthopaedics">Orthopaedics (NICE NG226)</option>
              </select>
            </label>
            <label class="fld"><span>Attached Workup Codes (comma-separated)</span>
              <input id="rag-workup" data-testid="rag-input-workup" value="ecg_12_lead" />
            </label>
          </div>
          <label class="fld"><span>Referral Clinical Summary &amp; Symptoms</span>
            <textarea id="rag-summary" data-testid="rag-input-summary" rows="4">62yo with exertional chest tightness and elevated LDL. Requesting routine cardiology outpatient assessment.</textarea>
          </label>
          <button type="button" class="btn btn-primary" data-testid="rag-run-eval-btn" onclick="runEval()">Evaluate Pre-Referral Gate &amp; NG12 Red Flags</button>
        </div>
        <div class="panel-foot">Non-blocking safety invariant: NICE NG12 suspected cancer red flags ALWAYS auto-escalate (2WW) and are never blocked for missing routine tests.</div>
      </section>

      <section class="card" data-testid="rag-eval-result">
        <div class="panel-body">
          <div class="row-between">
            <strong>Referral Gatekeeper Verdict &amp; CPOE Order Bundle (FR-RAG-05)</strong>
            <span class="badge" id="rag-decision-badge" data-testid="rag-decision-badge">AWAITING EVALUATION</span>
          </div>
          <div class="grid-4">
            <div class="kpi-box"><small>Completeness</small><strong id="rag-kpi-comp">—</strong></div>
            <div class="kpi-box"><small>2WW NG12 Bypass</small><strong id="rag-kpi-2ww">—</strong></div>
            <div class="kpi-box"><small>Missing Orders</small><strong id="rag-kpi-miss">—</strong></div>
            <div class="kpi-box"><small>Dual Engine</small><strong id="rag-kpi-sync">PG15+WAL</strong></div>
          </div>
          <div class="tbl-wrap">
            <table>
              <thead><tr><th>Code / Order</th><th>Item / Red Flag</th><th>LOINC / Pathway</th><th>Action</th></tr></thead>
              <tbody id="rag-result-tbody">
                <tr><td colspan="4">Select a preset and click Evaluate Pre-Referral Gate to run live PostgreSQL 15 + SQLite WAL checks.</td></tr>
              </tbody>
            </table>
          </div>
        </div>
        <div class="panel-foot" id="rag-eval-foot">SHA-256 Receipt: Pending · Target Seams: gp-system, cancer-pathway-tracker, provider-portal</div>
      </section>
    </div>

    <div role="tabpanel" id="panel-ag_loop" data-testid="rag-panel-ag_loop" hidden>
      <section class="card">
        <div class="panel-body">
          <strong>Start Structured 48h SLA Advice &amp; Guidance Thread (FR-RAG-03)</strong>
          <div class="grid-2">
            <label class="fld"><span>Specialty</span>
              <select id="ag-specialty" data-testid="ag-select-specialty">
                <option value="cardiology">Cardiology</option>
                <option value="dermatology">Dermatology</option>
                <option value="gastroenterology">Gastroenterology</option>
              </select>
            </label>
            <label class="fld"><span>GP Actor</span>
              <input id="ag-gp" value="gp.patel@nhs.test" />
            </label>
          </div>
          <label class="fld"><span>Clinical A&amp;G Question for Consultant</span>
            <textarea id="ag-question" data-testid="ag-input-question" rows="3">Borderline QTc 472ms on baseline ECG before starting macrolide. Can we manage in primary care with alternative antibiotic?</textarea>
          </label>
          <button type="button" class="btn btn-primary" data-testid="ag-create-btn" onclick="createAg()">Open 48h SLA A&amp;G Thread</button>
          <div class="row-between" style="margin-top:6px;">
            <strong>Specialist Consultant Reply</strong>
            <span class="badge" id="ag-active-thread">No thread selected</span>
          </div>
          <label class="fld"><span>Consultant Advice Response</span>
            <input id="ag-reply" data-testid="ag-input-reply" value="Avoid macrolide; switch to doxycycline, repeat ECG in 2 weeks. No outpatient clinic needed." />
          </label>
          <div style="display:flex;gap:8px;">
            <button type="button" class="btn btn-primary" data-testid="ag-close-advice-btn" onclick="replyAg('CLOSED_WITH_ADVICE')">Close with Primary Care Advice (Divert)</button>
            <button type="button" class="btn btn-sec" data-testid="ag-convert-ref-btn" onclick="replyAg('CONVERTED_TO_REFERRAL')">Convert to Outpatient Referral</button>
          </div>
        </div>
        <div class="panel-foot">Every A&amp;G thread enforces a 48-hour specialist response SLA and persists immutably to PostgreSQL 15 + SQLite WAL.</div>
      </section>

      <section class="card">
        <div class="panel-body">
          <div class="row-between">
            <strong>Active &amp; Completed Advice &amp; Guidance Threads</strong>
            <button type="button" class="btn btn-sec" onclick="refreshKpis()">Refresh Threads</button>
          </div>
          <div class="tbl-wrap">
            <table>
              <thead><tr><th>Thread ID</th><th>Specialty</th><th>Status</th><th>48h SLA</th><th>Converted Ref</th></tr></thead>
              <tbody id="ag-threads-tbody">
                <tr><td colspan="5">Open an A&amp;G thread to populate the live dual-engine ledger.</td></tr>
              </tbody>
            </table>
          </div>
        </div>
        <div class="panel-foot">Diverted A&amp;G episodes reduce unnecessary outpatient waiting-list backlog while preserving full consultant auditability.</div>
      </section>
    </div>

    <div role="tabpanel" id="panel-fhir_bundle" data-testid="rag-panel-fhir_bundle" hidden>
      <section class="card">
        <div class="panel-body">
          <strong>Emit GP Connect FHIR R4 ServiceRequest + Communication Bundle (FR-RAG-04)</strong>
          <p style="margin:0;font-size:0.84rem;color:var(--muted);">Constructs a signed UKCore FHIR R4 Bundle containing ServiceRequest (SNOMED CT specialty code) and Communication (A&amp;G transcript), dispatched via BulletTrain to Provider Portal, Clinical Pathways, and Scheduling Gateway.</p>
          <div class="grid-2">
            <label class="fld"><span>Target Seam</span>
              <select id="fhir-target" data-testid="fhir-select-target">
                <option value="provider-portal">provider-portal</option>
                <option value="clinical-pathways">clinical-pathways</option>
                <option value="overseas-referral-management">overseas-referral-management</option>
                <option value="scheduling-gateway">scheduling-gateway</option>
              </select>
            </label>
            <label class="fld"><span>Priority</span>
              <select id="fhir-priority" data-testid="fhir-select-priority">
                <option value="routine">routine</option>
                <option value="urgent">urgent</option>
                <option value="stat">stat (2WW)</option>
              </select>
            </label>
          </div>
          <button type="button" class="btn btn-primary" data-testid="fhir-emit-btn" onclick="emitFhir()">Emit Signed GP Connect FHIR R4 Bundle</button>
        </div>
        <div class="panel-foot">WORM Trigger: <code>client_registry.forbid_clinical_record_delete()</code> active on <code>referral_escalation_receipts</code>.</div>
      </section>

      <section class="card">
        <div class="panel-body">
          <div class="row-between">
            <strong>FHIR R4 Bundle Receipt &amp; SHA-256 Digest</strong>
            <span class="badge" id="fhir-receipt-badge" data-testid="fhir-receipt-badge">READY</span>
          </div>
          <div class="tbl-wrap">
            <table>
              <tbody>
                <tr><td><strong>Receipt ID</strong></td><td id="fhir-id" data-testid="fhir-id">—</td></tr>
                <tr><td><strong>Dispatch Route</strong></td><td id="fhir-route">—</td></tr>
                <tr><td><strong>SHA-256 Digest</strong></td><td id="fhir-sha">—</td></tr>
                <tr><td><strong>Resources</strong></td><td id="fhir-res">ServiceRequest + Communication (UKCore FHIR R4)</td></tr>
              </tbody>
            </table>
          </div>
        </div>
        <div class="panel-foot">Cryptographically signed for BulletTrain Connector Exchange &amp; IG audit verification.</div>
      </section>
    </div>

    <div role="tabpanel" id="panel-kpis_rules" data-testid="rag-panel-kpis_rules" hidden>
      <section class="card">
        <div class="panel-body">
          <strong>Configured NICE / WHO Pre-Referral Specialty Rules</strong>
          <div class="tbl-wrap">
            <table>
              <thead><tr><th>Specialty</th><th>SNOMED</th><th>Guideline</th><th>Required Workup Items</th></tr></thead>
              <tbody id="rules-tbody"></tbody>
            </table>
          </div>
        </div>
        <div class="panel-foot">Rules synchronized identically into PostgreSQL 15 <code>sibling_gpconnect.referral_prerequisite_rules</code> and SQLite WAL.</div>
      </section>

      <section class="card">
        <div class="panel-body">
          <div class="row-between">
            <strong>Live Referral Gatekeeper &amp; Diversion KPIs</strong>
            <button type="button" class="btn btn-sec" data-testid="rag-refresh-kpi-btn" onclick="refreshKpis()">Refresh KPIs</button>
          </div>
          <div class="grid-2">
            <div class="kpi-box"><small>Total Evaluations</small><strong id="kpi-total-evals" data-testid="kpi-total-evals">0</strong></div>
            <div class="kpi-box"><small>2WW NG12 Auto-Escalations</small><strong id="kpi-2ww">0</strong></div>
            <div class="kpi-box"><small>A&amp;G Diversion Rate</small><strong id="kpi-diversion">0%</strong></div>
            <div class="kpi-box"><small>48h SLA Compliance</small><strong id="kpi-sla">100%</strong></div>
          </div>
          <table>
            <tbody>
              <tr><td>Complete Referrals Passed</td><td id="kpi-pass"><strong>0</strong></td></tr>
              <tr><td>Incomplete Referrals Returned w/ CPOE Orders</td><td id="kpi-ret"><strong>0</strong></td></tr>
              <tr><td>FHIR R4 Bundles Emitted</td><td id="kpi-fhir"><strong>0</strong></td></tr>
              <tr><td>Dual-Engine Sync (PG15 == SQLite WAL)</td><td id="kpi-sync"><strong>CHECKING</strong></td></tr>
            </tbody>
          </table>
        </div>
        <div class="panel-foot">Symphonix-Health · Wave 3 Referral Gatekeeper · DCB0129 / DCB0160 Assured</div>
      </section>
    </div>
  </main>

  <footer class="sxs-footer">
    <span>Symphonix Health · GP Connect Referral Gatekeeper · NICE NG12 / UKCore FHIR R4 / SNOMED CT / LOINC</span>
    <span>Dual-Engine PostgreSQL 15 (sibling_gpconnect) + 3-Tier SQLite WAL</span>
  </footer>
</div>

<script>
let currentThreadId = null;
let lastEvalId = null;

function setTheme(t) {
  document.documentElement.setAttribute('data-theme', t);
  document.querySelectorAll('.theme-btn').forEach(b => b.classList.remove('is-active'));
  const el = document.querySelector(`[data-testid="theme-option-${t}"]`);
  if (el) el.classList.add('is-active');
}

function switchTab(id) {
  ['gate_eval', 'ag_loop', 'fhir_bundle', 'kpis_rules'].forEach(t => {
    const btn = document.querySelector(`[data-testid="rag-tab-${t}"]`);
    const pnl = document.getElementById(`panel-${t}`);
    const active = t === id;
    if (btn) btn.setAttribute('aria-selected', active ? 'true' : 'false');
    if (pnl) pnl.hidden = !active;
  });
  if (id === 'ag_loop' || id === 'kpis_rules') refreshKpis();
}

function loadPreset(kind) {
  if (kind === 'incomplete') {
    document.getElementById('rag-specialty').value = 'cardiology';
    document.getElementById('rag-workup').value = 'ecg_12_lead';
    document.getElementById('rag-summary').value = '62yo with exertional chest tightness. Routine cardiology referral without lipids, renal U&Es, or BP trend.';
  } else if (kind === '2ww') {
    document.getElementById('rag-specialty').value = 'gastroenterology';
    document.getElementById('rag-workup').value = '';
    document.getElementById('rag-summary').value = '68yo presenting with progressive dysphagia and unexplained weight loss; routine bloods pending.';
  } else {
    document.getElementById('rag-specialty').value = 'dermatology';
    document.getElementById('rag-workup').value = 'clinical_photo, dermoscopy_image, lesion_history';
    document.getElementById('rag-summary').value = 'Benign seborrhoeic keratosis vs atypical naevus with full macro photo, polarised dermoscopy, and ABCDE history attached.';
  }
}

async function runEval() {
  const specialty = document.getElementById('rag-specialty').value;
  const workup = document.getElementById('rag-workup').value.split(',').map(s => s.trim()).filter(Boolean);
  const summary = document.getElementById('rag-summary').value;
  const res = await fetch('/api/v1/referral-gatekeeper/evaluate', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ specialty, clinical_summary: summary, attached_workup_codes: workup })
  });
  const d = await res.json();
  lastEvalId = d.evaluation_id;
  document.getElementById('rag-decision-badge').textContent = d.gate_decision;
  document.getElementById('rag-kpi-comp').textContent = `${d.completeness_pct}%`;
  document.getElementById('rag-kpi-2ww').textContent = d.non_blocking_2ww_bypass ? 'ESCALATED' : 'NO';
  document.getElementById('rag-kpi-miss').textContent = String((d.cpoe_order_bundle || []).length);
  document.getElementById('rag-eval-foot').textContent = `SHA-256: ${d.record_sha256.slice(0, 24)}... · Evaluation ${d.evaluation_id}`;
  const rows = [];
  (d.red_flags || []).forEach(rf => {
    rows.push(`<tr><td><strong>${rf.code}</strong></td><td>${rf.detail}</td><td>${rf.pathway}</td><td>2WW Auto-Escalated</td></tr>`);
  });
  (d.cpoe_order_bundle || []).forEach(ord => {
    rows.push(`<tr><td>${ord.order_id}</td><td>${ord.display}</td><td>LOINC ${ord.loinc_code}</td><td>Order via ${ord.target_system}</td></tr>`);
  });
  if (!rows.length) {
    rows.push('<tr><td>PASS</td><td>All specialty prerequisites verified</td><td>SNOMED ' + d.snomed_code + '</td><td>Cleared for booking</td></tr>');
  }
  document.getElementById('rag-result-tbody').innerHTML = rows.join('');
}

async function createAg() {
  const specialty = document.getElementById('ag-specialty').value;
  const gp_actor = document.getElementById('ag-gp').value;
  const question_text = document.getElementById('ag-question').value;
  const res = await fetch('/api/v1/referral-gatekeeper/ag-threads', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ specialty, gp_actor, question_text })
  });
  const d = await res.json();
  currentThreadId = d.thread_id;
  document.getElementById('ag-active-thread').textContent = d.thread_id;
  await refreshKpis();
}

async function replyAg(outcome) {
  if (!currentThreadId) return;
  const advice_text = document.getElementById('ag-reply').value;
  await fetch(`/api/v1/referral-gatekeeper/ag-threads/${currentThreadId}/respond`, {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ advice_text, outcome })
  });
  await refreshKpis();
}

async function emitFhir() {
  const specialty = document.getElementById('rag-specialty').value;
  const clinical_summary = document.getElementById('rag-summary').value;
  const target_service = document.getElementById('fhir-target').value;
  const priority = document.getElementById('fhir-priority').value;
  const res = await fetch('/api/v1/referral-gatekeeper/fhir-bundle', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ specialty, clinical_summary, evaluation_id: lastEvalId, thread_id: currentThreadId, priority, target_service })
  });
  const d = await res.json();
  document.getElementById('fhir-receipt-badge').textContent = 'SIGNED & DISPATCHED';
  document.getElementById('fhir-id').textContent = d.receipt_id;
  document.getElementById('fhir-route').textContent = d.dispatched_via;
  document.getElementById('fhir-sha').textContent = d.bundle_sha256.slice(0, 32) + '...';
}

async function refreshKpis() {
  const [kRes, rRes] = await Promise.all([
    fetch('/api/v1/referral-gatekeeper/kpis'),
    fetch('/api/v1/referral-gatekeeper/rules')
  ]);
  const k = await kRes.json();
  const r = await rRes.json();
  document.getElementById('kpi-total-evals').textContent = String(k.total_evaluations);
  document.getElementById('kpi-2ww').textContent = String(k.two_ww_escalations);
  document.getElementById('kpi-diversion').textContent = `${k.ag_diversion_rate_pct}%`;
  document.getElementById('kpi-sla').textContent = `${k.ag_within_48h_sla_pct}%`;
  document.getElementById('kpi-pass').innerHTML = `<strong>${k.complete_referrals}</strong>`;
  document.getElementById('kpi-ret').innerHTML = `<strong>${k.returned_incomplete}</strong>`;
  document.getElementById('kpi-fhir').innerHTML = `<strong>${k.fhir_bundles_emitted}</strong>`;
  document.getElementById('kpi-sync').innerHTML = `<strong>${k.dual_engine.engines_in_sync ? 'YES (PG15 == WAL)' : 'DRIFT'}</strong>`;
  document.getElementById('ag-threads-tbody').innerHTML = (k.ag_threads || []).map(t =>
    `<tr><td>${t.thread_id}</td><td>${t.specialty}</td><td>${t.status}</td><td>${t.sla_met ? 'PASS (<=48h)' : 'BREACH'}</td><td>${t.converted_referral_id || '—'}</td></tr>`
  ).join('') || '<tr><td colspan="5">No A&amp;G threads recorded yet.</td></tr>';
  document.getElementById('rules-tbody').innerHTML = (r.rules || []).map(rule =>
    `<tr><td><strong>${rule.specialty}</strong></td><td>${rule.snomed_code}</td><td>${rule.guideline}</td><td>${rule.required_items.map(i => i.label).join(', ')}</td></tr>`
  ).join('');
}

refreshKpis();
</script>
</body>
</html>
"""


@router.get("/referral-gatekeeper-ui", response_class=HTMLResponse)
def referral_gatekeeper_ui() -> HTMLResponse:
    return HTMLResponse(content=REFERRAL_GATEKEEPER_HTML)
