"""
DVT Talent AI — Candidates API
Full candidate lifecycle management with AI scoring
"""
import base64
import csv
import io
import os
import re
import uuid as _uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, cast
from uuid import UUID

import structlog
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, EmailStr
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.middleware.rate_limit import enforce_endpoint_rate_limit
from api.routes.auth import User, get_current_user
from db.models import (
    Candidate,
    CandidateStatus,
    Interview,
    InterviewStatus,
    Job,
    JobCandidate,
    Resume,
    Tenant,
    UserRole,
    get_db,
)
from services.calendar_service import build_interview_ics, sanitize_ics_filename
from services.pdf_report_service import build_candidate_dossier_pdf, sanitize_pdf_filename
from services.privacy_service import (
    is_candidate_visible_to_recruiter,
    is_domain_or_company_blocked,
)
from services.resume_parser import ResumeParserService
from services.validation_service import validation_service

log = structlog.get_logger(__name__)
router = APIRouter()


def _sanitize_upload_filename(raw_name: Optional[str]) -> str:
    """Strip directory traversal components and control/quote characters from uploaded filenames."""
    normalized = (raw_name or "").replace("\x00", "").replace("\\", "/").strip()
    base = os.path.basename(normalized).strip()
    cleaned = re.sub(r'[\r\n"<>|:*?]+', "", base).strip().lstrip(".")
    return cleaned or "resume"


class CandidateCreate(BaseModel):
    first_name: str
    last_name: str
    email: EmailStr
    phone: Optional[str] = None
    title: Optional[str] = None
    location: Optional[str] = None
    linkedin_url: Optional[str] = None
    github_url: Optional[str] = None
    skills: Optional[List[str]] = []
    experience_years: Optional[int] = None
    source: Optional[str] = "manual"


class CandidateOut(BaseModel):
    id: UUID
    first_name: str
    last_name: str
    email: str
    phone: Optional[str]
    title: Optional[str]
    location: Optional[str]
    linkedin_url: Optional[str]
    github_url: Optional[str]
    skills: Optional[List[str]]
    experience_years: Optional[int]
    current_company: Optional[str]
    status: CandidateStatus
    source: Optional[str]
    score: float
    ai_summary: Optional[str]
    meta_data: Optional[Dict[str, Any]] = None
    has_verified_email: bool = True
    job_id: Optional[UUID] = None
    job_match_score: Optional[float] = None
    job_stage: Optional[CandidateStatus] = None
    created_at: datetime

    class Config:
        from_attributes = True


class CandidateNoteIn(BaseModel):
    note: str
    job_id: Optional[UUID] = None


class CandidateInterviewIn(BaseModel):
    scheduled_date: str
    scheduled_time: Optional[str] = "10:00 AM"
    job_id: Optional[UUID] = None


class CandidateList(BaseModel):
    items: List[CandidateOut]
    total: int
    page: int
    page_size: int


async def _resolve_recruiter_tenant_info(db: AsyncSession, current_user: User) -> tuple[Optional[str], Optional[str]]:
    """Resolve recruiter's corporate tenant domain and tenant name for privacy evaluation."""
    tenant_domain: Optional[str] = None
    tenant_name: Optional[str] = None
    if getattr(current_user, "tenant_id", None):
        res = await db.execute(select(Tenant).where(Tenant.id == current_user.tenant_id))
        tenant = res.scalar_one_or_none()
        if tenant:
            tenant_domain = cast(Optional[str], tenant.domain)
            tenant_name = cast(Optional[str], tenant.name)
    return tenant_domain, tenant_name


@router.get("", response_model=CandidateList)
async def list_candidates(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: Optional[str] = None,
    status: Optional[str] = None,
    min_score: Optional[float] = None,
    skill: Optional[str] = None,
    source: Optional[str] = None,
    job_id: Optional[UUID] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role not in (UserRole.RECRUITER, UserRole.ADMIN, UserRole.MANAGER):
        raise HTTPException(
            status_code=403,
            detail="Recruiter or administrative permissions required to access candidate management."
        )

    if job_id is not None:
        job_row = (
            await db.execute(
                select(Job.id).where(Job.id == job_id, Job.tenant_id == current_user.tenant_id)
            )
        ).scalar_one_or_none()
        if job_row is None:
            return CandidateList(items=[], total=0, page=page, page_size=page_size)

    tenant_domain, tenant_name = await _resolve_recruiter_tenant_info(db, current_user)

    # Base filter conditions (when job_id is given, also include B2C portal applicants linked to this tenant's job)
    base_filters: List[Any] = [
        Candidate.pii_erased.isnot(True),
    ]
    if job_id is not None:
        base_filters.append(
            (Candidate.tenant_id == current_user.tenant_id) | (Candidate.tenant_id.is_(None))
        )
    else:
        base_filters.append(Candidate.tenant_id == current_user.tenant_id)
        base_filters.append(Candidate.is_searchable.isnot(False))

    if search:
        await enforce_endpoint_rate_limit(
            request,
            scope="candidate_search_user",
            identifier=str(current_user.id),
            limit=30,
            window_seconds=60,
            detail="Candidate search rate limit exceeded. Please wait a minute.",
        )
        safe_search = search.strip()[:100]
        search_filter = (
            Candidate.first_name.ilike(f"%{safe_search}%") |
            Candidate.last_name.ilike(f"%{safe_search}%") |
            Candidate.email.ilike(f"%{safe_search}%") |
            Candidate.title.ilike(f"%{safe_search}%")
        )
        base_filters.append(search_filter)

    if status:
        base_filters.append(Candidate.status == status)

    if min_score is not None:
        base_filters.append(Candidate.score >= min_score)

    if source:
        base_filters.append(Candidate.source == source)

    # Privacy Shield: evaluate employer blacklist only when recruiter has corporate domain or name
    effective_filters = list(base_filters)
    if tenant_domain or tenant_name:
        blacklist_stmt = select(Candidate.id, Candidate.hide_from_companies).where(
            *base_filters,
            Candidate.hide_from_companies.isnot(None)
        ).limit(500)
        blacklist_rows = (await db.execute(blacklist_stmt)).all()
        blocked_ids = [
            row[0] for row in blacklist_rows
            if not is_candidate_visible_to_recruiter(
                candidate=type("CandidateStub", (), {"is_searchable": True, "hide_from_companies": row[1]})(),
                recruiter_tenant_domain=tenant_domain,
                recruiter_tenant_name=tenant_name,
                recruiter_email=cast(Optional[str], current_user.email),
            )
        ]
        if blocked_ids:
            effective_filters.append(Candidate.id.not_in(blocked_ids))

    # Compute total count and fetch requested page slice
    start_idx = (page - 1) * page_size
    if job_id is not None:
        jc_filters = [
            *effective_filters,
            JobCandidate.job_id == job_id,
            (JobCandidate.tenant_id == current_user.tenant_id) | (JobCandidate.tenant_id.is_(None)),
            (Candidate.is_searchable.isnot(False)) | (JobCandidate.applied_by_candidate.is_(True)),
        ]
        count_query = (
            select(func.count(Candidate.id))
            .join(JobCandidate, JobCandidate.candidate_id == Candidate.id)
            .where(*jc_filters)
        )
        total = (await db.execute(count_query)).scalar() or 0
        rows = (
            await db.execute(
                select(Candidate, JobCandidate)
                .join(JobCandidate, JobCandidate.candidate_id == Candidate.id)
                .where(*jc_filters)
                .order_by(desc(func.coalesce(JobCandidate.match_score, Candidate.score)))
                .offset(start_idx)
                .limit(page_size)
            )
        ).all()
        serialized_items: List[CandidateOut] = []
        for cand_obj, jc_obj in rows:
            dto = CandidateOut.model_validate(cand_obj)
            dto.has_verified_email = not validation_service.is_placeholder_email(cand_obj.email)
            dto.job_id = job_id
            dto.job_match_score = jc_obj.match_score if jc_obj.match_score is not None else cand_obj.score
            dto.job_stage = jc_obj.status or cand_obj.status
            if dto.job_stage is not None:
                dto.status = dto.job_stage
            if dto.job_match_score is not None:
                dto.score = float(dto.job_match_score)
            if cand_obj.tenant_id is None:
                # Isolate B2C metadata so one employer's notes/meta never leak across tenants
                dto.meta_data = _extract_job_candidate_notes_meta(jc_obj)
            serialized_items.append(dto)
        return CandidateList(items=serialized_items, total=total, page=page, page_size=page_size)

    count_query = select(func.count(Candidate.id)).where(*effective_filters)
    total = (await db.execute(count_query)).scalar() or 0

    query = (
        select(Candidate)
        .where(*effective_filters)
        .order_by(desc(Candidate.score))
        .offset(start_idx)
        .limit(page_size)
    )
    paged_items = (await db.execute(query)).scalars().all()
    serialized_all: List[CandidateOut] = []
    for cand_obj in paged_items:
        dto = CandidateOut.model_validate(cand_obj)
        dto.has_verified_email = not validation_service.is_placeholder_email(cand_obj.email)
        serialized_all.append(dto)

    return CandidateList(items=serialized_all, total=total, page=page, page_size=page_size)


def _require_recruiter_workspace_access(current_user: User) -> None:
    """Enforce that the caller is an authorized recruiter/manager/admin associated with a tenant workspace."""
    if current_user.role not in (UserRole.RECRUITER, UserRole.ADMIN, UserRole.MANAGER) or not current_user.tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Recruiter or administrative workspace permissions required."
        )


def _sanitize_csv_cell(value: object) -> str:
    """Prevent CSV formula injection (DDE/Excel formula execution) when exporting untrusted strings."""
    if value is None:
        return ""
    text = str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{text}"
    return text


@router.post("", response_model=CandidateOut, status_code=201)
async def create_candidate(
    data: CandidateCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_recruiter_workspace_access(current_user)

    # Check duplicate within this workspace tenant
    existing = (await db.execute(
        select(Candidate).where(
            Candidate.tenant_id == current_user.tenant_id,
            Candidate.email == data.email
        )
    )).scalars().first()
    if existing:
        raise HTTPException(status_code=409, detail="Candidate with this email already exists in your workspace")

    candidate = Candidate(**data.model_dump())
    candidate.tenant_id = current_user.tenant_id
    db.add(candidate)
    await db.commit()
    await db.refresh(candidate)
    return candidate


@router.get("/export", response_class=StreamingResponse)
async def export_candidates(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Export the candidate shortlist as a professional CSV for stakeholders."""
    _require_recruiter_workspace_access(current_user)

    tenant_domain, tenant_name = await _resolve_recruiter_tenant_info(db, current_user)

    result = await db.execute(
        select(Candidate).where(
            Candidate.tenant_id == current_user.tenant_id,
            Candidate.is_searchable.isnot(False),
            Candidate.pii_erased.isnot(True),
        ).order_by(desc(Candidate.score))
    )
    candidates = result.scalars().all()

    # Enforce candidate privacy shield: exclude candidates who are in stealth mode or have blacklisted this employer
    visible_candidates = [
        c for c in candidates
        if is_candidate_visible_to_recruiter(
            candidate=c,
            recruiter_tenant_domain=tenant_domain,
            recruiter_tenant_name=tenant_name,
            recruiter_email=cast(Optional[str], current_user.email),
        )
    ]
    
    output = io.StringIO()
    writer = csv.writer(output)
    
    # Headers
    writer.writerow([
        "Full Name", "Title", "Current Company", "Score", 
        "Location", "Email", "LinkedIn", "AI Strengths", 
        "AI Weaknesses", "Synthesis Verdict", "Sourced Date"
    ])
    
    for c in visible_candidates:
        strengths = ", ".join(c.scoring_reasoning.get("strengths", [])) if c.scoring_reasoning else ""
        weaknesses = ", ".join(c.scoring_reasoning.get("weaknesses", [])) if c.scoring_reasoning else ""
        alignment = c.scoring_reasoning.get("alignment", "") if c.scoring_reasoning else ""
        
        writer.writerow([
            _sanitize_csv_cell(f"{c.first_name} {c.last_name}"),
            _sanitize_csv_cell(c.title or "N/A"),
            _sanitize_csv_cell(c.current_company or "N/A"),
            _sanitize_csv_cell(f"{c.score}%"),
            _sanitize_csv_cell(c.location or "N/A"),
            _sanitize_csv_cell(c.email),
            _sanitize_csv_cell(c.linkedin_url or "N/A"),
            _sanitize_csv_cell(strengths),
            _sanitize_csv_cell(weaknesses),
            _sanitize_csv_cell(alignment),
            c.created_at.strftime("%Y-%m-%d") if c.created_at else ""
        ])
    
    output.seek(0)
    filename = f"Talent_Synthesis_{datetime.now().strftime('%Y%m%d')}.csv"
    
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


def _extract_job_candidate_notes_meta(jc_obj: Optional[JobCandidate]) -> Dict[str, Any]:
    """Parses tenant-isolated recruiter notes stored on a JobCandidate row without exposing shared B2C metadata."""
    if not jc_obj or not jc_obj.notes:
        return {"notes": []}
    lines = [ln.strip() for ln in str(jc_obj.notes).splitlines() if ln.strip()]
    return {"notes": lines}


async def _load_tenant_scheduled_interviews(
    db: AsyncSession,
    candidate_id: UUID,
    tenant_id: UUID,
    job_id: Optional[UUID] = None,
) -> List[Dict[str, str]]:
    """Loads scheduled interviews for a candidate strictly scoped to the caller's tenant via Job.tenant_id."""
    stmt = (
        select(Interview)
        .join(Job, Interview.job_id == Job.id)
        .where(
            Interview.candidate_id == candidate_id,
            Job.tenant_id == tenant_id,
        )
        .order_by(desc(Interview.created_at))
    )
    if job_id is not None:
        stmt = stmt.where(Interview.job_id == job_id)
    rows = (await db.execute(stmt)).scalars().all()
    entries: List[Dict[str, str]] = []
    for iv in rows:
        fb = cast(Dict[str, Any], iv.feedback or {})
        s_date = str(fb.get("scheduled_date") or "").strip()
        s_time = str(fb.get("scheduled_time") or "10:00 AM").strip()
        if s_date:
            entries.append({"scheduled_date": s_date, "scheduled_time": s_time})
    return entries


async def _resolve_accessible_candidate(
    db: AsyncSession,
    candidate_id: UUID,
    current_user: User,
    job_id: Optional[UUID] = None,
    enforce_privacy: bool = True,
) -> tuple[Candidate, Optional[JobCandidate], bool]:
    """
    Resolves a candidate strictly within the recruiter's tenant boundary:
    - Tenant-owned Candidate (Candidate.tenant_id == current_user.tenant_id), OR
    - B2C Candidate (Candidate.tenant_id IS NULL) explicitly linked via JobCandidate.tenant_id == current_user.tenant_id.
    Returns (candidate, matching_job_candidate, is_b2c).
    """
    own_res = await db.execute(
        select(Candidate).where(
            Candidate.id == candidate_id,
            Candidate.tenant_id == current_user.tenant_id,
            Candidate.pii_erased.isnot(True),
        )
    )
    own_cand = own_res.scalar_one_or_none()
    if own_cand is not None:
        jc_obj: Optional[JobCandidate] = None
        if job_id is not None:
            jc_obj = (
                await db.execute(
                    select(JobCandidate).where(
                        JobCandidate.candidate_id == candidate_id,
                        JobCandidate.job_id == job_id,
                        JobCandidate.tenant_id == current_user.tenant_id,
                    )
                )
            ).scalar_one_or_none()
        if enforce_privacy:
            tenant_domain, tenant_name = await _resolve_recruiter_tenant_info(db, current_user)
            if not is_candidate_visible_to_recruiter(
                candidate=own_cand,
                recruiter_tenant_domain=tenant_domain,
                recruiter_tenant_name=tenant_name,
                recruiter_email=cast(Optional[str], current_user.email),
            ):
                raise HTTPException(status_code=404, detail="Candidate not found")
        return own_cand, jc_obj, False

    # Check B2C applicant linked strictly to one of this tenant's jobs
    jc_stmt = (
        select(Candidate, JobCandidate)
        .join(JobCandidate, JobCandidate.candidate_id == Candidate.id)
        .where(
            Candidate.id == candidate_id,
            Candidate.tenant_id.is_(None),
            Candidate.pii_erased.isnot(True),
            JobCandidate.tenant_id == current_user.tenant_id,
        )
        .order_by(desc(JobCandidate.created_at))
    )
    if job_id is not None:
        jc_stmt = jc_stmt.where(JobCandidate.job_id == job_id)
    b2c_row = (await db.execute(jc_stmt)).first()
    if not b2c_row:
        raise HTTPException(status_code=404, detail="Candidate not found")

    b2c_cand, b2c_jc = b2c_row[0], b2c_row[1]
    if enforce_privacy:
        tenant_domain, tenant_name = await _resolve_recruiter_tenant_info(db, current_user)
        if is_domain_or_company_blocked(
            hide_from_companies=list(cast(Any, b2c_cand.hide_from_companies) or []),
            employer_domain=tenant_domain,
            employer_name=tenant_name,
        ):
            raise HTTPException(status_code=404, detail="Candidate not found")
        if not b2c_jc.applied_by_candidate and not is_candidate_visible_to_recruiter(
            candidate=b2c_cand,
            recruiter_tenant_domain=tenant_domain,
            recruiter_tenant_name=tenant_name,
            recruiter_email=cast(Optional[str], current_user.email),
        ):
            raise HTTPException(status_code=404, detail="Candidate not found")

    return b2c_cand, b2c_jc, True


@router.get("/{candidate_id}", response_model=CandidateOut)
async def get_candidate(
    candidate_id: UUID,
    job_id: Optional[UUID] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_recruiter_workspace_access(current_user)
    candidate, jc_obj, is_b2c = await _resolve_accessible_candidate(
        db, candidate_id, current_user, job_id=job_id, enforce_privacy=True
    )
    dto = CandidateOut.model_validate(candidate)
    dto.has_verified_email = not validation_service.is_placeholder_email(candidate.email)
    if jc_obj is not None:
        dto.job_id = jc_obj.job_id
        dto.job_match_score = jc_obj.match_score if jc_obj.match_score is not None else candidate.score
        dto.job_stage = jc_obj.status or candidate.status
        if is_b2c:
            if dto.job_stage is not None:
                dto.status = dto.job_stage
            if dto.job_match_score is not None:
                dto.score = float(dto.job_match_score)
            b2c_meta = _extract_job_candidate_notes_meta(jc_obj)
            if current_user.tenant_id is not None:
                b2c_meta["scheduled_interviews"] = await _load_tenant_scheduled_interviews(
                    db, candidate.id, current_user.tenant_id, job_id=jc_obj.job_id
                )
            dto.meta_data = b2c_meta
    return dto


@router.patch("/{candidate_id}/status")
async def update_candidate_status(
    candidate_id: UUID,
    status: CandidateStatus,
    job_id: Optional[UUID] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_recruiter_workspace_access(current_user)
    candidate, jc_obj, is_b2c = await _resolve_accessible_candidate(
        db, candidate_id, current_user, job_id=job_id, enforce_privacy=False
    )

    if is_b2c and jc_obj is not None:
        # Never mutate shared B2C Candidate.status across employers; isolate strictly to tenant JobCandidate
        setattr(jc_obj, "status", status)
    else:
        setattr(candidate, "status", status)
        if jc_obj is not None:
            setattr(jc_obj, "status", status)
    await db.commit()
    return {"status": "updated", "new_status": status.value, "scoped_to_job_id": str(jc_obj.job_id) if jc_obj else None}


@router.post("/{candidate_id}/notes")
async def add_candidate_note(
    candidate_id: UUID,
    payload: CandidateNoteIn,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Persist a recruiter note strictly within the caller's tenant boundary."""
    _require_recruiter_workspace_access(current_user)
    clean_note = (payload.note or "").strip()
    if not clean_note:
        raise HTTPException(status_code=400, detail="Note cannot be empty")

    candidate, jc_obj, is_b2c = await _resolve_accessible_candidate(
        db, candidate_id, current_user, job_id=payload.job_id, enforce_privacy=False
    )

    if is_b2c and jc_obj is not None:
        existing_notes = _extract_job_candidate_notes_meta(jc_obj)["notes"]
        updated_notes = [clean_note, *existing_notes]
        setattr(jc_obj, "notes", "\n".join(updated_notes))
        await db.commit()
        return {"notes": updated_notes}

    meta = dict(cast(Any, candidate.meta_data) or {})
    notes = list(meta.get("notes") or [])
    notes.insert(0, clean_note)
    meta["notes"] = notes
    setattr(candidate, "meta_data", meta)
    await db.commit()
    return {"notes": notes}


@router.post("/{candidate_id}/interviews")
async def schedule_candidate_interview(
    candidate_id: UUID,
    payload: CandidateInterviewIn,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Persist an interview schedule entry and move candidate to INTERVIEWING within tenant isolation."""
    _require_recruiter_workspace_access(current_user)
    clean_date = (payload.scheduled_date or "").strip()
    if not clean_date:
        raise HTTPException(status_code=400, detail="scheduled_date is required")
    clean_time = (payload.scheduled_time or "10:00 AM").strip()

    candidate, jc_obj, is_b2c = await _resolve_accessible_candidate(
        db, candidate_id, current_user, job_id=payload.job_id, enforce_privacy=False
    )

    if is_b2c and jc_obj is not None:
        # Isolate B2C interview scheduling strictly to tenant-owned Job via Interview table + JobCandidate.status
        interview_row = Interview(
            candidate_id=candidate.id,
            job_id=jc_obj.job_id,
            interviewer_email=current_user.email,
            status=InterviewStatus.SCHEDULED,
            feedback={"scheduled_date": clean_date, "scheduled_time": clean_time},
        )
        db.add(interview_row)
        setattr(jc_obj, "status", CandidateStatus.INTERVIEWING)
        await db.commit()
        interviews = (
            await _load_tenant_scheduled_interviews(
                db, candidate.id, current_user.tenant_id, job_id=jc_obj.job_id
            )
            if current_user.tenant_id is not None
            else [{"scheduled_date": clean_date, "scheduled_time": clean_time}]
        )
        return {
            "scheduled_interviews": interviews,
            "status": CandidateStatus.INTERVIEWING.value,
            "scoped_to_job_id": str(jc_obj.job_id),
            "ics_download_url": f"/api/v1/candidates/{candidate.id}/interviews/ics?job_id={jc_obj.job_id}",
        }

    meta = dict(cast(Any, candidate.meta_data) or {})
    interviews = list(meta.get("scheduled_interviews") or [])
    interviews.insert(
        0,
        {
            "scheduled_date": clean_date,
            "scheduled_time": clean_time,
        },
    )
    meta["scheduled_interviews"] = interviews
    setattr(candidate, "meta_data", meta)
    setattr(candidate, "status", CandidateStatus.INTERVIEWING)
    if jc_obj is not None:
        setattr(jc_obj, "status", CandidateStatus.INTERVIEWING)
    await db.commit()
    ics_url = f"/api/v1/candidates/{candidate.id}/interviews/ics"
    if jc_obj is not None:
        ics_url += f"?job_id={jc_obj.job_id}"
    return {
        "scheduled_interviews": interviews,
        "status": CandidateStatus.INTERVIEWING.value,
        "ics_download_url": ics_url,
    }


@router.get("/{candidate_id}/interviews/ics")
async def download_candidate_interview_ics(
    candidate_id: UUID,
    job_id: Optional[UUID] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Download an RFC 5545 .ics calendar invite for the candidate's latest scheduled interview."""
    _require_recruiter_workspace_access(current_user)
    candidate, jc_obj, is_b2c = await _resolve_accessible_candidate(
        db, candidate_id, current_user, job_id=job_id, enforce_privacy=True
    )

    latest_date: Optional[str] = None
    latest_time: str = "10:00 AM"
    resolved_job_id: Optional[UUID] = jc_obj.job_id if jc_obj is not None else job_id

    if is_b2c:
        if current_user.tenant_id is not None:
            interviews = await _load_tenant_scheduled_interviews(
                db, candidate.id, current_user.tenant_id, job_id=resolved_job_id
            )
            if interviews:
                latest_date = interviews[0].get("scheduled_date")
                latest_time = interviews[0].get("scheduled_time") or "10:00 AM"
    else:
        meta = dict(cast(Any, candidate.meta_data) or {})
        interviews = list(meta.get("scheduled_interviews") or [])
        if interviews:
            latest_date = interviews[0].get("scheduled_date")
            latest_time = interviews[0].get("scheduled_time") or "10:00 AM"

    if not latest_date:
        raise HTTPException(status_code=404, detail="No scheduled interview found for this candidate")

    job_title: Optional[str] = None
    if resolved_job_id is not None and current_user.tenant_id is not None:
        job_row = (
            await db.execute(
                select(Job).where(Job.id == resolved_job_id, Job.tenant_id == current_user.tenant_id)
            )
        ).scalar_one_or_none()
        if job_row:
            job_title = str(job_row.title)

    _, tenant_name = await _resolve_recruiter_tenant_info(db, current_user)
    cand_name = f"{candidate.first_name} {candidate.last_name}".strip() or "Candidate"
    ics_bytes = build_interview_ics(
        candidate_name=cand_name,
        candidate_email=str(candidate.email or ""),
        scheduled_date=latest_date,
        scheduled_time=latest_time,
        organizer_email=str(current_user.email or "recruiting@dvttalent.com"),
        organizer_name=str(getattr(current_user, "full_name", None) or tenant_name or "DVT Talent AI"),
        job_title=job_title,
        company_name=tenant_name,
    )
    filename = sanitize_ics_filename(cand_name)
    return Response(
        content=ics_bytes,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/{candidate_id}/dossier/pdf")
async def download_candidate_dossier_pdf(
    candidate_id: UUID,
    job_id: Optional[UUID] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Download a branded Hiring-Manager Candidate Dossier PDF strictly within tenant isolation."""
    _require_recruiter_workspace_access(current_user)
    candidate, jc_obj, is_b2c = await _resolve_accessible_candidate(
        db, candidate_id, current_user, job_id=job_id, enforce_privacy=True
    )

    resolved_job_id: Optional[UUID] = jc_obj.job_id if jc_obj is not None else job_id
    job_title: Optional[str] = None
    if resolved_job_id is not None and current_user.tenant_id is not None:
        job_row = (
            await db.execute(
                select(Job).where(Job.id == resolved_job_id, Job.tenant_id == current_user.tenant_id)
            )
        ).scalar_one_or_none()
        if job_row:
            job_title = str(job_row.title)

    notes: List[str] = []
    interviews: List[Dict[str, str]] = []
    if is_b2c and jc_obj is not None:
        notes = _extract_job_candidate_notes_meta(jc_obj).get("notes", [])
        if current_user.tenant_id is not None:
            interviews = await _load_tenant_scheduled_interviews(
                db, candidate.id, current_user.tenant_id, job_id=jc_obj.job_id
            )
        effective_score = jc_obj.match_score if jc_obj.match_score is not None else candidate.score
        raw_stage = jc_obj.status or candidate.status
        effective_stage = raw_stage.value if raw_stage is not None and hasattr(raw_stage, "value") else str(raw_stage or "sourced")
    else:
        meta = dict(cast(Any, candidate.meta_data) or {})
        notes = [str(n) for n in (meta.get("notes") or []) if n]
        interviews = list(meta.get("scheduled_interviews") or [])
        effective_score = candidate.score
        effective_stage = candidate.status.value if hasattr(candidate.status, "value") else str(candidate.status)

    _, tenant_name = await _resolve_recruiter_tenant_info(db, current_user)
    cand_name = f"{candidate.first_name} {candidate.last_name}".strip() or "Candidate"
    pdf_bytes = build_candidate_dossier_pdf(
        tenant_name=tenant_name or "Workspace",
        candidate_data={
            "first_name": candidate.first_name,
            "last_name": candidate.last_name,
            "email": candidate.email,
            "title": candidate.title,
            "current_company": candidate.current_company,
            "location": candidate.location,
            "experience_years": candidate.experience_years,
            "score": effective_score,
            "status": effective_stage,
            "ai_summary": candidate.ai_summary,
            "skills": list(cast(Any, candidate.skills) or []),
        },
        notes=notes,
        interviews=interviews,
        job_title=job_title,
    )
    filename = sanitize_pdf_filename("candidate_dossier", cand_name)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/{candidate_id}/resume")
async def upload_resume(
    candidate_id: UUID,
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Upload resume for an existing candidate, extract 100% full text (PDF/DOCX/TXT),
    parse structured career history (work experience, education, skills), persist the file,
    and update candidate profile fields.
    """
    _require_recruiter_workspace_access(current_user)
    await enforce_endpoint_rate_limit(
        request,
        scope="resume_upload_user",
        identifier=str(current_user.id),
        limit=10,
        window_seconds=60,
        detail="Resume upload rate limit exceeded (max 10 per minute).",
    )

    filename = _sanitize_upload_filename(file.filename)
    allowed_exts = {".pdf", ".docx", ".doc", ".txt", ".rtf"}
    ext = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ""
    if ext not in allowed_exts:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file format '{ext}'. Allowed formats: PDF, DOCX, TXT, RTF."
        )

    max_bytes = 10 * 1024 * 1024  # 10 MB
    content = await file.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="File size exceeds maximum permitted limit of 10 MB."
        )

    candidate, _, is_b2c = await _resolve_accessible_candidate(
        db, candidate_id, current_user, enforce_privacy=False
    )
    if is_b2c:
        raise HTTPException(
            status_code=403,
            detail="Portal-managed candidate resumes can only be updated by the candidate.",
        )

    # 1. Multi-format text extraction (PDF / DOCX / TXT)
    raw_text = ResumeParserService.extract_text(content, filename)
    if not raw_text.strip():
        raw_text = f"Resume document: {filename}"

    # 2. Structured career history extraction
    parsed_data = ResumeParserService.parse_structured_resume(raw_text, filename)

    # 3. Secure file persistence
    resume_id = _uuid.uuid4()
    file_path = ResumeParserService.save_resume_file(
        str(candidate.id), str(resume_id), filename, content
    )

    # 4. Update candidate profile fields
    cand_any: Any = candidate
    curr_skills = set(cand_any.skills or [])
    curr_skills.update(parsed_data.get("skills", []))
    setattr(candidate, "skills", sorted(list(curr_skills)))

    if parsed_data.get("experience_years"):
        setattr(candidate, "experience_years", max(int(cand_any.experience_years or 0), parsed_data["experience_years"]))
    
    if parsed_data.get("current_company") and parsed_data["current_company"] != "Parsed From Resume":
        setattr(candidate, "current_company", parsed_data["current_company"])
    
    if parsed_data.get("current_title") and not candidate.title:
        setattr(candidate, "title", parsed_data["current_title"])

    contact = parsed_data.get("contact", {})
    if contact.get("phone") and not candidate.phone:
        setattr(candidate, "phone", contact["phone"])
    if contact.get("location") and not candidate.location:
        setattr(candidate, "location", contact["location"])
    if contact.get("linkedin_url") and not candidate.linkedin_url:
        setattr(candidate, "linkedin_url", contact["linkedin_url"])
    if contact.get("github_url") and not candidate.github_url:
        setattr(candidate, "github_url", contact["github_url"])

    # 5. Mark older resumes as not current
    old_resumes = (await db.execute(
        select(Resume).where(Resume.candidate_id == candidate_id, Resume.is_current.is_(True))
    )).scalars().all()
    for r in old_resumes:
        setattr(r, "is_current", False)

    # 6. Compute vector embedding & index into VectorStore for instant hybrid sourcing
    from db.vector_store import vector_store
    resume_embedding = vector_store.embed_text(raw_text)

    resume = Resume(
        id=resume_id,
        candidate_id=candidate_id,
        tenant_id=current_user.tenant_id,
        file_name=filename,
        file_url=file_path,
        raw_text=raw_text,
        parsed_data=parsed_data,
        embedding=resume_embedding,
        is_current=True,
    )
    db.add(resume)
    await db.commit()
    await db.refresh(resume)

    vector_store.upsert_resume(
        tenant_id=str(current_user.tenant_id),
        resume_id=str(resume_id),
        text=raw_text,
        metadata={
            "candidate_id": str(candidate_id),
            "name": f"{candidate.first_name} {candidate.last_name}".strip(),
            "title": candidate.title or "",
            "skills": ", ".join(list(cast(Any, candidate.skills) or [])),
            "location": candidate.location or "Remote",
            "email": candidate.email or "",
            "company": candidate.current_company or "",
            "experience_years": str(candidate.experience_years or 3),
        },
    )

    # Background: dispatch task if broker is available
    background_tasks.add_task(
        analyze_resume_background,
        str(resume.id),
        content,
        filename,
    )

    return {
        "message": f"Resume '{filename}' uploaded and parsed successfully.",
        "resume_id": str(resume.id),
        "skills_detected": parsed_data.get("skills", []),
        "experience_detected": len(parsed_data.get("experience", [])),
        "education_detected": len(parsed_data.get("education", [])),
        "raw_text_length": len(raw_text),
    }


@router.get("/{candidate_id}/resume/download")
async def download_candidate_resume(
    candidate_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Download candidate's original resume document in PDF or Word format."""
    _require_recruiter_workspace_access(current_user)
    candidate, _, _ = await _resolve_accessible_candidate(
        db, candidate_id, current_user, enforce_privacy=True
    )

    res = (await db.execute(
        select(Resume)
        .where(Resume.candidate_id == candidate.id, Resume.is_current.is_(True))
        .order_by(desc(Resume.created_at))
    )).scalars().first()

    if not res:
        raise HTTPException(status_code=404, detail="No resume on file for this candidate.")

    raw_file_url = cast(Optional[str], res.file_url)
    safe_download_name = _sanitize_upload_filename(str(res.file_name) if res.file_name else "resume.pdf")
    ext = ("." + safe_download_name.rsplit(".", 1)[-1].lower()) if "." in safe_download_name else ".pdf"
    media_types = {
        ".pdf": "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".doc": "application/msword",
        ".txt": "text/plain",
    }
    media_type = media_types.get(ext, "application/octet-stream")

    if raw_file_url and raw_file_url.startswith("r2://"):
        content_bytes = ResumeParserService.read_resume_bytes(raw_file_url)
        if content_bytes is None:
            raise HTTPException(status_code=404, detail="Original resume object not found in R2 storage.")
        return StreamingResponse(
            io.BytesIO(content_bytes),
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{safe_download_name}"'},
        )

    file_path = ResumeParserService.get_resume_file_path(raw_file_url)
    if not file_path or not file_path.exists():
        raise HTTPException(status_code=404, detail="Original resume file not found on disk.")

    return FileResponse(
        path=str(file_path),
        filename=_sanitize_upload_filename(str(res.file_name) if res.file_name else file_path.name),
        media_type=media_types.get(file_path.suffix.lower(), media_type),
    )


@router.get("/{candidate_id}/resume/details")
async def get_candidate_resume_details(
    candidate_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Retrieve full extracted text and structured parsed data (experience, education, skills)."""
    _require_recruiter_workspace_access(current_user)
    candidate, _, _ = await _resolve_accessible_candidate(
        db, candidate_id, current_user, enforce_privacy=True
    )

    res = (await db.execute(
        select(Resume)
        .where(Resume.candidate_id == candidate.id, Resume.is_current.is_(True))
        .order_by(desc(Resume.created_at))
    )).scalars().first()

    if not res:
        return {
            "has_resume": False,
            "message": "No active resume document found for candidate.",
            "skills": candidate.skills or [],
            "experience": [],
            "education": [],
            "raw_text": "",
        }

    return {
        "has_resume": True,
        "resume_id": str(res.id),
        "file_name": res.file_name,
        "created_at": res.created_at.isoformat() if res.created_at else None,
        "raw_text": res.raw_text or "",
        "parsed_data": res.parsed_data or {},
        "skills": res.parsed_data.get("skills", candidate.skills or []) if res.parsed_data else (candidate.skills or []),
        "experience": res.parsed_data.get("experience", []) if res.parsed_data else [],
        "education": res.parsed_data.get("education", []) if res.parsed_data else [],
        "summary": res.parsed_data.get("summary", "") if res.parsed_data else "",
    }


@router.post("/upload")
async def intake_candidate_resume(
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Intake endpoint for recruiters: upload a resume directly from the talent directory.
    Extracts 100% full text, structures candidate profile, creates Candidate + Resume records,
    and returns the fully populated candidate.
    """
    _require_recruiter_workspace_access(current_user)
    await enforce_endpoint_rate_limit(
        request,
        scope="resume_upload_user",
        identifier=str(current_user.id),
        limit=10,
        window_seconds=60,
        detail="Resume upload rate limit exceeded (max 10 per minute).",
    )

    filename = _sanitize_upload_filename(file.filename)
    allowed_exts = {".pdf", ".docx", ".doc", ".txt", ".rtf"}
    ext = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ""
    if ext not in allowed_exts:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file format '{ext}'. Allowed formats: PDF, DOCX, TXT, RTF."
        )

    max_bytes = 10 * 1024 * 1024
    content = await file.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="File size exceeds maximum permitted limit of 10 MB."
        )

    # 1. Multi-format text extraction
    raw_text = ResumeParserService.extract_text(content, filename)
    if not raw_text.strip():
        raw_text = f"Resume document: {filename}"

    # 2. Structured parsing
    parsed_data = ResumeParserService.parse_structured_resume(raw_text, filename)

    # 3. Derive contact & name
    contact = parsed_data.get("contact", {})
    email = contact.get("email")
    phone = contact.get("phone")
    first_name = contact.get("first_name")
    last_name = contact.get("last_name")

    if not first_name or not last_name:
        base_name = filename.rsplit(".", 1)[0].replace("-", " ").replace("_", " ")
        raw_parts = [p for p in base_name.split() if p]
        clean_parts = [p for p in raw_parts if p.lower() not in {"cv", "resume", "curriculum", "vitae", "pdf", "docx"}]
        parts = clean_parts if clean_parts else raw_parts
        first_name = first_name or (parts[0].capitalize() if parts else "Imported")
        last_name = last_name or (" ".join(parts[1:]).title() if len(parts) > 1 else "Candidate")

    candidate = None
    if email:
        res = await db.execute(
            select(Candidate).where(
                Candidate.email == email,
                Candidate.tenant_id == current_user.tenant_id,
            )
        )
        candidate = res.scalars().first()

    cand_id = candidate.id if candidate else _uuid.uuid4()
    if not candidate:
        candidate_email = email or f"{first_name.lower().replace(' ', '')}.{last_name.lower().replace(' ', '')}_{str(cand_id)[:6]}@talent-import.io"
        candidate = Candidate(
            id=cand_id,
            tenant_id=current_user.tenant_id,
            first_name=first_name,
            last_name=last_name,
            email=candidate_email,
            phone=phone,
            title=parsed_data.get("current_title") or "Software Specialist",
            current_company=parsed_data.get("current_company") if parsed_data.get("current_company") != "Parsed From Resume" else None,
            location=contact.get("location") or "Remote",
            skills=parsed_data.get("skills", []),
            experience_years=parsed_data.get("experience_years") or 3,
            status=CandidateStatus.SOURCED,
            source="Resume Upload",
            ai_summary=parsed_data.get("summary") or f"Direct resume intake from '{filename}'. Extracted {len(parsed_data.get('skills', []))} skills.",
            linkedin_url=contact.get("linkedin_url"),
            github_url=contact.get("github_url"),
            score=88,
        )
        db.add(candidate)
    else:
        # Update existing candidate
        cand_any: Any = candidate
        curr_skills = set(cand_any.skills or [])
        curr_skills.update(parsed_data.get("skills", []))
        setattr(candidate, "skills", sorted(list(curr_skills)))
        if parsed_data.get("experience_years"):
            setattr(candidate, "experience_years", max(int(cand_any.experience_years or 0), parsed_data["experience_years"]))
        if parsed_data.get("current_title") and not candidate.title:
            setattr(candidate, "title", parsed_data["current_title"])

    resume_id = _uuid.uuid4()
    file_path = ResumeParserService.save_resume_file(
        str(cand_id), str(resume_id), filename, content
    )

    # Deactivate existing resumes
    old_res = (await db.execute(
        select(Resume).where(Resume.candidate_id == cand_id, Resume.is_current.is_(True))
    )).scalars().all()
    for r in old_res:
        setattr(r, "is_current", False)

    from db.vector_store import vector_store
    resume_embedding = vector_store.embed_text(raw_text)

    resume = Resume(
        id=resume_id,
        candidate_id=cand_id,
        tenant_id=current_user.tenant_id,
        file_name=filename,
        file_url=file_path,
        raw_text=raw_text,
        parsed_data=parsed_data,
        embedding=resume_embedding,
        is_current=True,
    )
    db.add(resume)
    await db.commit()
    await db.refresh(candidate)

    vector_store.upsert_resume(
        tenant_id=str(current_user.tenant_id),
        resume_id=str(resume_id),
        text=raw_text,
        metadata={
            "candidate_id": str(cand_id),
            "name": f"{candidate.first_name} {candidate.last_name}".strip(),
            "title": candidate.title or "",
            "skills": ", ".join(list(cast(Any, candidate.skills) or [])),
            "location": candidate.location or "Remote",
            "email": candidate.email or "",
            "company": candidate.current_company or "",
            "experience_years": str(candidate.experience_years or 3),
        },
    )

    # Background task
    background_tasks.add_task(
        analyze_resume_background,
        str(resume.id),
        content,
        filename,
    )

    return {
        "status": "success",
        "candidate": {
            "id": str(candidate.id),
            "first_name": candidate.first_name,
            "last_name": candidate.last_name,
            "email": candidate.email,
            "phone": candidate.phone,
            "title": candidate.title,
            "company": candidate.current_company,
            "location": candidate.location,
            "skills": candidate.skills or [],
            "experience_years": candidate.experience_years,
            "status": candidate.status.value if hasattr(candidate.status, "value") else str(candidate.status),
            "source": candidate.source,
            "score": candidate.score,
            "ai_summary": candidate.ai_summary,
            "created_at": candidate.created_at.isoformat() if candidate.created_at else None,
            "resume_file_name": filename,
        },
        "parsed_data": parsed_data,
        "message": f"Resume '{filename}' imported successfully with {len(parsed_data.get('skills', []))} skills.",
    }


@router.post("/{candidate_id}/score")
async def score_candidate(
    candidate_id: UUID,
    background_tasks: BackgroundTasks,
    job_id: Optional[UUID] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Trigger AI scoring for a candidate within the caller's tenant boundary."""
    _require_recruiter_workspace_access(current_user)

    candidate, jc_obj, is_b2c = await _resolve_accessible_candidate(
        db, candidate_id, current_user, job_id=job_id, enforce_privacy=False
    )
    if is_b2c and jc_obj is not None:
        from api.routes.candidate_portal import compute_career_ops_score

        job_obj = (
            await db.execute(
                select(Job).where(Job.id == jc_obj.job_id, Job.tenant_id == current_user.tenant_id)
            )
        ).scalar_one_or_none()
        if not job_obj:
            raise HTTPException(status_code=404, detail="Job not found")
        _, tenant_name = await _resolve_recruiter_tenant_info(db, current_user)
        dims = compute_career_ops_score(candidate, job_obj, tenant_name or "Hiring Organization")
        existing_scoring = dict(cast(Any, jc_obj.career_ops_scoring) or {})
        updated_scoring = dims.model_dump()
        for aedt_key in (
            "aedt_notice_sent_at",
            "aedt_tool_name",
            "aedt_dimensions_evaluated",
            "aedt_alternative_process",
        ):
            if aedt_key in existing_scoring:
                updated_scoring[aedt_key] = existing_scoring[aedt_key]
        match_score = round(dims.global_score * 20.0, 1)
        setattr(jc_obj, "match_score", match_score)
        setattr(jc_obj, "career_ops_scoring", updated_scoring)
        await db.commit()
        return {
            "message": "Scoring completed",
            "candidate_id": str(candidate_id),
            "score": match_score,
            "scoped_to_job_id": str(jc_obj.job_id),
        }

    background_tasks.add_task(score_candidate_background, str(candidate_id), str(job_id) if job_id else None)
    return {"message": "Scoring started", "candidate_id": str(candidate_id)}


async def analyze_resume_background(resume_id: str, content: bytes, filename: str):
    try:
        from workers.tasks import analyze_resume_task, safe_dispatch_task
        safe_dispatch_task(analyze_resume_task, resume_id, base64.b64encode(content).decode(), filename)
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"Could not enqueue analyze_resume_task: {e}")


async def score_candidate_background(candidate_id: str, job_id: Optional[str]):
    try:
        from workers.tasks import safe_dispatch_task, score_candidate_task
        safe_dispatch_task(score_candidate_task, candidate_id, job_id)
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"Could not enqueue score_candidate_task: {e}")



# ── GDPR Right-to-Erasure ─────────────────────────────────────────────────────

@router.delete(
    "/{candidate_id}/pii",
    summary="GDPR Right to Erasure — erase all personal data for a candidate",
    status_code=200,
)
@router.delete(
    "/{candidate_id}/erasure",
    summary="GDPR Right to Erasure alias",
    status_code=200,
)
async def erase_candidate_pii(
    candidate_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Permanently erases all Personally Identifiable Information (PII), resume database records,
    physical resume files on disk, and vector embeddings for a candidate in compliance with
    GDPR Article 17.
    """
    from services.privacy_service import erase_candidate_personal_data
    return await erase_candidate_personal_data(
        candidate_id=candidate_id,
        db=db,
        requesting_user=current_user,
    )

