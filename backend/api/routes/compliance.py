"""
DVT Talent AI — Compliance & AI Governance API Routes
Exposes policy pack status, public bias audit summary, AEDT 10-business-day advance notice,
adverse impact reports (EEOC 4/5ths Rule), and immutable AI Decision Ledger entries.
"""
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, cast
from uuid import UUID

import structlog
from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.routes.auth import get_current_user
from db.models import (
    AIDecisionLedger,
    Candidate,
    CandidateStatus,
    Job,
    JobCandidate,
    Tenant,
    User,
    get_db,
)
from services.compliance_service import compliance_service
from services.email_service import email_service
from services.pdf_report_service import build_bias_audit_pdf, sanitize_pdf_filename
from services.redis_service import tenant_cache_get_json, tenant_cache_set_json

log = structlog.get_logger(__name__)
router = APIRouter(prefix="/compliance", tags=["Compliance & AI Governance"])


class OverridePayload(BaseModel):
    reviewer_override: Optional[str] = None
    notes: Optional[str] = None
    draft_subject: Optional[str] = None
    draft_body: Optional[str] = None


class AEDTNoticePayload(BaseModel):
    job_title: Optional[str] = None
    required_business_days: int = Field(default=10, ge=10, le=90)


def _require_compliance_access(current_user: User, write: bool = False) -> uuid.UUID:
    role_val = current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role)
    if not current_user.tenant_id or role_val == "candidate":
        raise HTTPException(status_code=403, detail="Workspace permissions required to access compliance governance.")
    if write and role_val not in ("admin", "recruiter", "manager"):
        raise HTTPException(status_code=403, detail="Recruiter, manager, or admin permissions required to override AI decisions.")
    return cast(uuid.UUID, current_user.tenant_id)


@router.get("/bias-audit-summary")
async def get_public_bias_audit_summary():
    """
    Publicly reachable NYC Local Law 144 AEDT Bias Audit Summary (unauthenticated).
    Returns audit metadata within the prior 12 months, selection rate methodology,
    LL 144 scope disclaimer, and external auditor policy note without tenant/candidate PII.
    """
    return compliance_service.get_public_bias_audit_summary()


@router.get("/policy-packs")
async def get_policy_packs(current_user: User = Depends(get_current_user)):
    """Retrieve current compliance policy pack statuses."""
    _require_compliance_access(current_user, write=False)
    return compliance_service.get_policy_packs_status()


async def _fetch_adverse_impact_cohort(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    job_id: Optional[UUID],
) -> list[dict]:
    """Query candidate evaluation cohorts scoped to tenant and optional job requisition."""
    selected_statuses = [
        CandidateStatus.SCREENED,
        CandidateStatus.CONTACTED,
        CandidateStatus.INTERVIEWING,
        CandidateStatus.OFFERED,
        CandidateStatus.PLACED,
    ]
    if job_id is not None:
        selected_expr = (
            JobCandidate.status.in_(selected_statuses)
            | (
                (JobCandidate.status != CandidateStatus.REJECTED)
                & (Candidate.status != CandidateStatus.REJECTED)
                & ((JobCandidate.match_score >= 80) | (Candidate.score >= 80))
            )
        )
        rows = (
            await db.execute(
                select(
                    func.coalesce(Candidate.source, "Direct / Upload"),
                    func.count(JobCandidate.id),
                    func.count(JobCandidate.id).filter(selected_expr),
                )
                .join(Candidate, JobCandidate.candidate_id == Candidate.id)
                .outerjoin(Job, JobCandidate.job_id == Job.id)
                .where(
                    JobCandidate.job_id == job_id,
                    (JobCandidate.tenant_id == tenant_id) | (Job.tenant_id == tenant_id),
                    (Job.id.is_(None)) | (Job.tenant_id == tenant_id),
                    Candidate.pii_erased.isnot(True),
                )
                .group_by(func.coalesce(Candidate.source, "Direct / Upload"))
            )
        ).all()
    else:
        rows = (
            await db.execute(
                select(
                    Candidate.source,
                    func.count(Candidate.id),
                    func.count(Candidate.id).filter(
                        Candidate.status.in_(selected_statuses)
                        | ((Candidate.status != CandidateStatus.REJECTED) & (Candidate.score >= 80))
                    ),
                )
                .where(
                    Candidate.tenant_id == tenant_id,
                    Candidate.pii_erased.isnot(True),
                )
                .group_by(Candidate.source)
            )
        ).all()

    return [
        {"group": str(src or "Direct / Upload"), "total": int(total), "selected": int(selected)}
        for src, total, selected in rows
        if total and total > 0
    ]


@router.get("/adverse-impact")
@router.post("/adverse-impact/report")
async def get_adverse_impact_report(
    job_id: Optional[UUID] = Query(None),
    min_sample_size: int = Query(5, ge=1, le=1000),
    payload: Optional[dict] = Body(None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    Returns calculated Adverse Impact ratios (EEOC 4/5ths Rule) across candidate evaluation cohorts.
    Optionally filters cohorts to a specific job requisition via JobCandidate.job_id == job_id.
    """
    tenant_id = _require_compliance_access(current_user, write=False)

    effective_job_id = job_id
    if effective_job_id is None and payload and payload.get("job_id"):
        try:
            effective_job_id = UUID(str(payload["job_id"]))
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail="Invalid job_id") from exc

    effective_min_sample = min_sample_size
    if payload and payload.get("min_sample_size") is not None:
        try:
            effective_min_sample = max(1, int(payload["min_sample_size"]))
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail="Invalid min_sample_size") from exc

    if payload and "pool_a_applied" in payload and "pool_b_applied" in payload:
        cohort: List[Dict[str, Any]] = [
            {"group": "Pool A", "total": int(payload.get("pool_a_applied") or 0), "selected": int(payload.get("pool_a_hired") or 0)},
            {"group": "Pool B", "total": int(payload.get("pool_b_applied") or 0), "selected": int(payload.get("pool_b_hired") or 0)},
        ]
        return compliance_service.calculate_adverse_impact(
            [c for c in cohort if c["total"] > 0],
            min_sample_size=effective_min_sample,
            job_id=effective_job_id,
        )

    cache_subkey = f"{effective_job_id or 'all'}_{effective_min_sample}"
    cached_report = await tenant_cache_get_json(str(tenant_id), "adverse_impact", cache_subkey)
    if cached_report is not None:
        return cached_report

    cohort = await _fetch_adverse_impact_cohort(db, tenant_id, effective_job_id)
    report = compliance_service.calculate_adverse_impact(
        cohort,
        min_sample_size=effective_min_sample,
        job_id=effective_job_id,
    )
    await tenant_cache_set_json(str(tenant_id), "adverse_impact", report, subkey=cache_subkey, ttl_seconds=60)
    return report


@router.get("/adverse-impact/pdf")
async def download_adverse_impact_pdf(
    job_id: Optional[UUID] = Query(None),
    min_sample_size: int = Query(5, ge=1, le=1000),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Export a branded NYC Local Law 144 / EEOC 4/5ths Bias Audit Compliance Certificate PDF."""
    tenant_id = _require_compliance_access(current_user, write=False)
    cohort = await _fetch_adverse_impact_cohort(db, tenant_id, job_id)
    report = compliance_service.calculate_adverse_impact(
        cohort,
        min_sample_size=min_sample_size,
        job_id=job_id,
    )

    tenant_row = (await db.execute(select(Tenant).where(Tenant.id == tenant_id))).scalar_one_or_none()
    tenant_name = str(tenant_row.name) if tenant_row and tenant_row.name else "Workspace"

    job_title: Optional[str] = None
    if job_id is not None:
        job_row = (
            await db.execute(select(Job).where(Job.id == job_id, Job.tenant_id == tenant_id))
        ).scalar_one_or_none()
        if job_row:
            job_title = str(job_row.title)

    pdf_bytes = build_bias_audit_pdf(tenant_name=tenant_name, report_data=report, job_title=job_title)
    filename = sanitize_pdf_filename("bias_audit_certificate", job_title or tenant_name)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


async def _resolve_tenant_candidate(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    candidate_id: str,
) -> Candidate:
    """Resolve an active non-erased candidate owned by or portal-applied to tenant_id."""
    try:
        cand_uuid = uuid.UUID(candidate_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid candidate ID") from exc

    cand_res = await db.execute(
        select(Candidate).where(
            Candidate.id == cand_uuid,
            Candidate.tenant_id == tenant_id,
            Candidate.pii_erased.isnot(True),
        )
    )
    candidate = cand_res.scalar_one_or_none()
    if not candidate:
        portal_cand_res = await db.execute(
            select(Candidate)
            .join(JobCandidate, JobCandidate.candidate_id == Candidate.id)
            .where(
                Candidate.id == cand_uuid,
                Candidate.tenant_id.is_(None),
                Candidate.pii_erased.isnot(True),
                JobCandidate.tenant_id == tenant_id,
            )
            .limit(1)
        )
        candidate = portal_cand_res.scalar_one_or_none()

    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found")
    return candidate


@router.post("/aedt-notice/{candidate_id}")
async def send_aedt_advance_notice(
    candidate_id: str,
    payload: Optional[AEDTNoticePayload] = Body(None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Send NYC LL 144 AEDT advance notice (>= 10 business days) via email_service
    and record aedt_notice_sent_at & screening_eligible_after in Candidate.meta_data.
    """
    tenant_id = _require_compliance_access(current_user, write=True)
    candidate = await _resolve_tenant_candidate(db, tenant_id, candidate_id)

    required_days = payload.required_business_days if payload else 10
    sent_at = datetime.now(timezone.utc)
    updated_meta, notice_details = compliance_service.create_aedt_notice_record(
        existing_meta=cast(Optional[Dict[str, Any]], candidate.meta_data),
        sent_at=sent_at,
        required_business_days=required_days,
        method="email",
        sent_by_user_id=str(current_user.id),
    )

    subject, body, bias_audit_summary_url = compliance_service.build_aedt_notice_email_content(
        candidate_name=cast(Optional[str], candidate.first_name),
        job_title=payload.job_title if payload else None,
        notice_details=notice_details,
        required_business_days=required_days,
    )

    email_sent = False
    if candidate.email:
        try:
            email_sent = await email_service.send_email(
                email_id=str(uuid.uuid4()),
                to_address=str(candidate.email),
                subject=subject,
                body=body,
                tenant_id=tenant_id,
            )
        except Exception as exc:
            log.warning("aedt_notice_email_failed", error=str(exc), candidate_id=str(candidate.id))
            email_sent = False

    updated_meta["aedt_notice_delivery_status"] = "sent" if email_sent else "failed"
    setattr(candidate, "meta_data", updated_meta)
    await db.commit()

    return {
        "status": "SUCCESS",
        "candidate_id": str(candidate.id),
        "email": candidate.email,
        "notification_sent": email_sent,
        "aedt_notice_sent_at": notice_details["aedt_notice_sent_at"],
        "screening_eligible_after": notice_details["screening_eligible_after"],
        "required_business_days": required_days,
        "bias_audit_summary_url": bias_audit_summary_url,
        "aedt_notice": compliance_service.check_screening_notice_eligibility(
            candidate,
            now=sent_at,
            required_business_days=required_days,
        ),
    }


@router.get("/aedt-eligibility/{candidate_id}")
async def check_candidate_aedt_eligibility(
    candidate_id: str,
    job_id: Optional[UUID] = Query(None),
    enforce: bool = Query(False),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Verify whether a candidate satisfies NYC LL 144 10-business-day AEDT advance notice."""
    tenant_id = _require_compliance_access(current_user, write=False)
    candidate = await _resolve_tenant_candidate(db, tenant_id, candidate_id)

    job_location: Optional[str] = None
    if job_id is not None:
        job_res = await db.execute(
            select(Job.location).where(Job.id == job_id, Job.tenant_id == tenant_id)
        )
        job_row = job_res.first()
        if not job_row:
            raise HTTPException(status_code=404, detail="Job not found")
        job_location = job_row[0]

    try:
        eligibility = compliance_service.check_screening_notice_eligibility(
            candidate,
            enforce=enforce,
            job_location=job_location,
        )
    except ValueError as exc:
        raise HTTPException(status_code=412, detail=str(exc)) from exc

    return {
        "candidate_id": str(candidate.id),
        "job_id": str(job_id) if job_id else None,
        **eligibility,
    }


@router.get("/decision-ledger")
@router.get("/ledgers")
async def get_decision_ledger(
    limit: int = Query(20, ge=1, le=100),
    job_id: Optional[UUID] = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Retrieve immutable AI Decision Ledger entries for this tenant."""
    tenant_id = _require_compliance_access(current_user, write=False)
    from db.models import EmailSent
    from services.validation_service import validation_service

    filters: List[Any] = [AIDecisionLedger.tenant_id == tenant_id]
    if job_id is not None:
        filters.append(AIDecisionLedger.job_id == job_id)

    stmt = (
        select(AIDecisionLedger)
        .where(*filters)
        .order_by(desc(AIDecisionLedger.created_at))
        .limit(limit)
    )
    res = await db.execute(stmt)
    records = res.scalars().all()

    cand_ids = {r.candidate_id for r in records if r.candidate_id}
    job_ids = {r.job_id for r in records if r.job_id}
    email_ids: set[UUID] = set()
    for r in records:
        if isinstance(r.evidence_signals, dict) and r.evidence_signals.get("email_sent_id"):
            try:
                email_ids.add(UUID(str(r.evidence_signals["email_sent_id"])))
            except (ValueError, TypeError):
                pass

    cand_map: Dict[UUID, Candidate] = {}
    if cand_ids:
        c_rows = (
            await db.execute(
                select(Candidate).where(Candidate.id.in_(cand_ids), Candidate.tenant_id == tenant_id)
            )
        ).scalars().all()
        cand_map = {c.id: c for c in c_rows}
        missing_cids = cand_ids - set(cand_map.keys())
        if missing_cids:
            b2c_rows = (
                await db.execute(
                    select(Candidate)
                    .join(JobCandidate, JobCandidate.candidate_id == Candidate.id)
                    .where(
                        Candidate.id.in_(missing_cids),
                        Candidate.tenant_id.is_(None),
                        JobCandidate.tenant_id == tenant_id,
                    )
                )
            ).scalars().all()
            for c in b2c_rows:
                cand_map[c.id] = c

    job_map: Dict[UUID, Job] = {}
    if job_ids:
        j_rows = (
            await db.execute(
                select(Job).where(Job.id.in_(job_ids), Job.tenant_id == tenant_id)
            )
        ).scalars().all()
        job_map = {j.id: j for j in j_rows}

    email_map: Dict[UUID, EmailSent] = {}
    if email_ids:
        e_rows = (
            await db.execute(
                select(EmailSent).where(EmailSent.id.in_(email_ids), EmailSent.tenant_id == tenant_id)
            )
        ).scalars().all()
        email_map = {e.id: e for e in e_rows}

    output: List[Dict[str, Any]] = []
    for r in records:
        raw_signals = r.evidence_signals if isinstance(r.evidence_signals, dict) else {}
        cand_obj = cand_map.get(r.candidate_id) if r.candidate_id else None
        job_obj = job_map.get(r.job_id) if r.job_id else None
        email_obj = None
        if raw_signals.get("email_sent_id"):
            try:
                email_obj = email_map.get(UUID(str(raw_signals["email_sent_id"])))
            except (ValueError, TypeError):
                email_obj = None

        is_erased = bool(raw_signals.get("pii_erased")) or bool(cand_obj and cand_obj.pii_erased)
        resolved_name: Optional[str] = None
        resolved_email: Optional[str] = None
        resolved_cand_title: Optional[str] = None
        if not is_erased:
            if cand_obj:
                resolved_name = f"{cand_obj.first_name or ''} {cand_obj.last_name or ''}".strip() or None
                resolved_email = cand_obj.email
                resolved_cand_title = cand_obj.title
            else:
                resolved_name = raw_signals.get("candidate_name")
                resolved_email = raw_signals.get("candidate_email")
            if email_obj and email_obj.to_email and not resolved_email:
                resolved_email = email_obj.to_email

        has_verified_email = bool(
            resolved_email and not validation_service.is_placeholder_email(str(resolved_email))
        )
        resolved_job_title = (job_obj.title if job_obj else raw_signals.get("role_title")) or None

        output.append(
            {
                "id": str(r.id),
                "job_id": str(r.job_id) if r.job_id else None,
                "job_title": resolved_job_title,
                "candidate_id": str(r.candidate_id) if r.candidate_id else None,
                "candidate_name": resolved_name,
                "candidate_email": resolved_email if has_verified_email else None,
                "candidate_title": resolved_cand_title,
                "has_verified_email": has_verified_email,
                "pii_erased": is_erased,
                "decision_type": r.decision_type,
                "action_type": r.decision_type,
                "model_provider": r.model_provider,
                "model_name": r.model_name,
                "qualification_score": r.qualification_score,
                "confidence_score": round(float(cast(Any, r.qualification_score)) / 100.0, 2) if r.qualification_score is not None else None,
                "confidence_level": r.confidence_level,
                "draft_subject": (email_obj.subject if email_obj and not is_erased else raw_signals.get("subject")) or None,
                "draft_body": (email_obj.body if email_obj and not is_erased else None),
                "email_dispatch_status": (
                    getattr(email_obj.status, "value", str(email_obj.status)) if email_obj else None
                ),
                "evidence_signals": {
                    k: v for k, v in raw_signals.items()
                    if k not in ("candidate_name", "candidate_email")
                },
                "evidence_hash": r.input_data_hash,
                "reasoning_summary": r.reasoning_summary,
                "reasoning": r.reasoning_summary,
                "human_action": r.human_action,
                "reviewer_override": "PENDING" if r.human_action == "PENDING_REVIEW" else r.human_action,
                "is_override": r.is_override,
                "sanitized": (
                    bool(raw_signals.get("pii_erased"))
                    or not any(k in raw_signals for k in ("candidate_name", "candidate_email"))
                ),
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
        )
    return output


@router.post("/decision-ledger/{ledger_id}/override")
@router.post("/ledgers/{ledger_id}/override")
async def record_human_override(
    ledger_id: str,
    human_action: Optional[str] = Query(None, pattern="^(APPROVED|REJECTED)$"),
    override_reason: Optional[str] = Query(None),
    payload: Optional[OverridePayload] = Body(None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Records a Human-in-the-Loop decision override in the AI Decision Ledger and syncs candidate status."""
    tenant_id = _require_compliance_access(current_user, write=True)
    resolved_action = human_action or (payload.reviewer_override if payload else None)
    if resolved_action not in ("APPROVED", "REJECTED"):
        raise HTTPException(status_code=400, detail="human_action must be APPROVED or REJECTED")
    resolved_reason = override_reason or (payload.notes if payload else None)

    try:
        ledger_uuid = uuid.UUID(ledger_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid decision ledger ID") from exc

    stmt = select(AIDecisionLedger).where(
        AIDecisionLedger.id == ledger_uuid,
        AIDecisionLedger.tenant_id == tenant_id
    )
    res = await db.execute(stmt)
    entry = res.scalar_one_or_none()
    
    if not entry:
        raise HTTPException(status_code=404, detail="Decision ledger record not found")

    setattr(entry, "human_action", resolved_action)
    setattr(entry, "is_override", True)
    setattr(entry, "override_reason", resolved_reason)
    setattr(entry, "reviewer_user_id", current_user.id)

    target_status = CandidateStatus.REJECTED if resolved_action == "REJECTED" else CandidateStatus.SCREENED
    updated_candidate_status = None
    updated_job_candidate_status = None
    aedt_notice_eligibility = None
    outreach_dispatch_status = None

    cand = None
    is_b2c_candidate = False
    if entry.candidate_id:
        cand_res = await db.execute(
            select(Candidate).where(
                Candidate.id == entry.candidate_id,
                Candidate.tenant_id == tenant_id,
            )
        )
        cand = cand_res.scalar_one_or_none()
        if cand is None:
            b2c_res = await db.execute(
                select(Candidate)
                .join(JobCandidate, JobCandidate.candidate_id == Candidate.id)
                .where(
                    Candidate.id == entry.candidate_id,
                    Candidate.tenant_id.is_(None),
                    JobCandidate.tenant_id == tenant_id,
                )
                .limit(1)
            )
            cand = b2c_res.scalar_one_or_none()
            if cand is not None:
                is_b2c_candidate = True

    if entry.decision_type == "outreach_approval":
        from datetime import datetime, timezone

        from sqlalchemy import func

        from db.models import EmailSent, EmailStatus
        from services.email_service import EmailService, is_email_unsubscribed
        from services.validation_service import validation_service

        signals = entry.evidence_signals if isinstance(entry.evidence_signals, dict) else {}
        raw_email_id = signals.get("email_sent_id")
        email_row = None
        if raw_email_id:
            try:
                email_uuid = uuid.UUID(str(raw_email_id))
                email_row = (
                    await db.execute(
                        select(EmailSent).where(
                            EmailSent.id == email_uuid,
                            EmailSent.tenant_id == tenant_id,
                        )
                    )
                ).scalar_one_or_none()
            except (ValueError, TypeError):
                email_row = None

        if resolved_action == "APPROVED":
            recipient_email = (email_row.to_email if email_row is not None else signals.get("candidate_email")) or ""
            is_erased = bool(cand is not None and getattr(cand, "pii_erased", False))
            if not is_erased and recipient_email:
                erased_match = (
                    await db.execute(
                        select(Candidate.id).where(
                            func.lower(Candidate.email) == str(recipient_email).strip().lower(),
                            Candidate.pii_erased.is_(True),
                            (Candidate.tenant_id == tenant_id) | (Candidate.tenant_id.is_(None)),
                        ).limit(1)
                    )
                ).scalar_one_or_none()
                is_erased = erased_match is not None

            if is_erased:
                setattr(entry, "human_action", "REJECTED")
                setattr(entry, "override_reason", "Blocked at approval: candidate data erased under GDPR.")
                if email_row is not None:
                    setattr(email_row, "status", EmailStatus.FAILED)
                await db.commit()
                raise HTTPException(
                    status_code=400,
                    detail="Outreach blocked: candidate data has been erased under GDPR.",
                )

            email_check = validation_service.validate_email(str(recipient_email))
            if not email_check.get("valid") or validation_service.is_placeholder_email(str(recipient_email)):
                reason = email_check.get("reason") or "Synthetic or placeholder email domain"
                setattr(entry, "human_action", "REJECTED")
                setattr(entry, "override_reason", f"Blocked at approval: {reason}")
                if email_row is not None:
                    setattr(email_row, "status", EmailStatus.FAILED)
                await db.commit()
                raise HTTPException(
                    status_code=400,
                    detail=f"Outreach blocked: recipient email is invalid, disposable, or a placeholder ({reason}).",
                )

            if await is_email_unsubscribed(tenant_id, str(recipient_email)):
                setattr(entry, "human_action", "REJECTED")
                setattr(entry, "override_reason", "Blocked at approval: recipient unsubscribed from workspace outreach.")
                if email_row is not None:
                    setattr(email_row, "status", EmailStatus.FAILED)
                await db.commit()
                raise HTTPException(
                    status_code=400,
                    detail="Outreach blocked: recipient has unsubscribed from outreach for this workspace.",
                )

            if email_row is not None:
                if email_row.status == EmailStatus.SENT:
                    outreach_dispatch_status = "already_sent"
                elif email_row.status == EmailStatus.SCHEDULED:
                    raise HTTPException(
                        status_code=409,
                        detail="Outreach dispatch is already in progress for this draft.",
                    )
                else:
                    if payload and payload.draft_subject is not None and payload.draft_subject.strip():
                        setattr(email_row, "subject", payload.draft_subject.strip())
                    if payload and payload.draft_body is not None and payload.draft_body.strip():
                        setattr(email_row, "body", payload.draft_body.strip())

                    # Claim draft before provider delivery so concurrent retries cannot double-send
                    setattr(email_row, "status", EmailStatus.SCHEDULED)
                    await db.commit()
                    sent_ok = await EmailService().send_email(
                        email_id=str(email_row.id),
                        to_address=str(email_row.to_email),
                        subject=str(email_row.subject or ""),
                        body=str(email_row.body or ""),
                        tenant_id=tenant_id,
                    )
                    if sent_ok:
                        setattr(email_row, "status", EmailStatus.SENT)
                        setattr(email_row, "sent_at", datetime.now(timezone.utc))
                        outreach_dispatch_status = "sent"
                        target_status = CandidateStatus.CONTACTED
                    else:
                        setattr(email_row, "status", EmailStatus.FAILED)
                        # Keep entry retryable in Approvals instead of locking as APPROVED when delivery fails
                        setattr(entry, "human_action", "PENDING_REVIEW")
                        outreach_dispatch_status = "failed"
        else:
            if email_row is not None and email_row.status == EmailStatus.DRAFT:
                setattr(email_row, "status", EmailStatus.FAILED)
            outreach_dispatch_status = "cancelled"

    should_update_candidate_status = (
        entry.decision_type != "outreach_approval" or outreach_dispatch_status == "sent"
    )

    if cand:
        if resolved_action == "APPROVED":
            aedt_notice_eligibility = compliance_service.check_screening_notice_eligibility(
                cand,
                enforce=False,
            )
        if should_update_candidate_status and not is_b2c_candidate:
            setattr(cand, "status", target_status)
            updated_candidate_status = target_status.value

    if should_update_candidate_status and entry.candidate_id and entry.job_id:
        jc_res = await db.execute(
            select(JobCandidate)
            .outerjoin(Job, JobCandidate.job_id == Job.id)
            .where(
                JobCandidate.job_id == entry.job_id,
                JobCandidate.candidate_id == entry.candidate_id,
                (JobCandidate.tenant_id == tenant_id) | (Job.tenant_id == tenant_id),
            )
        )
        jc = jc_res.scalar_one_or_none()
        if jc:
            setattr(jc, "status", target_status)
            updated_job_candidate_status = target_status.value

    await db.commit()

    if resolved_action == "REJECTED" and resolved_reason:
        try:
            from agents.swarm_memory import add_negative_vector
            await add_negative_vector(
                "recruiter_override",
                resolved_reason,
                tenant_id=str(tenant_id),
            )
        except Exception as exc:
            log.warning("swarm_memory_override_sync_failed", error=str(exc), ledger_id=ledger_id)

    effective_human_action = str(entry.human_action or resolved_action)
    return {
        "status": "SUCCESS",
        "message": (
            "Outreach delivery failed; draft remains pending for retry."
            if outreach_dispatch_status == "failed"
            else f"Human decision recorded as {effective_human_action}"
        ),
        "human_action": effective_human_action,
        "candidate_status": updated_candidate_status,
        "job_candidate_status": updated_job_candidate_status,
        "aedt_notice_eligibility": aedt_notice_eligibility,
        "outreach_dispatch_status": outreach_dispatch_status,
    }
