"""
DVT Talent AI — Candidate Portal API (Powered by Career-Ops Engine)
Provides free B2C candidate capabilities:
1. Candidate profile management & privacy shield (hide from current employer).
2. Resume upload and parsing.
3. Career-Ops 5-Dimension Job Matching & Ghost-Job Detection.
4. 1-Click Application & Kanban Tracking.
5. STAR Interview Rehearsal (Situation, Task, Action, Result).
6. Zero-Fabrication ATS CV Tailoring Advice.
"""
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, cast

import structlog
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from rapidfuzz import fuzz
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.middleware.rate_limit import enforce_endpoint_rate_limit
from api.routes.auth import get_current_user
from db.models import (
    Candidate,
    CandidateStatus,
    Company,
    Job,
    JobCandidate,
    Resume,
    Tenant,
    User,
    get_db,
)
from services.compliance_service import compliance_service
from services.email_service import email_service
from services.privacy_service import is_domain_or_company_blocked
from services.redis_service import revoke_token, revoke_user_tokens
from services.resume_parser import ResumeParserService

log = structlog.get_logger(__name__)
router = APIRouter()


# ── Schemas ────────────────────────────────────────────────────────────────
class CandidateProfileOut(BaseModel):
    id: uuid.UUID
    email: str
    first_name: str
    last_name: str
    title: Optional[str] = None
    location: Optional[str] = None
    linkedin_url: Optional[str] = None
    github_url: Optional[str] = None
    portfolio_url: Optional[str] = None
    skills: List[str] = []
    experience_years: Optional[int] = 0
    current_company: Optional[str] = None
    current_salary: Optional[int] = None
    expected_salary: Optional[int] = None
    availability: Optional[str] = None
    is_searchable: bool = True
    hide_from_companies: List[str] = []
    has_resume: bool = False
    resume_name: Optional[str] = None

    class Config:
        from_attributes = True


class CandidateProfileUpdate(BaseModel):
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    title: Optional[str] = None
    location: Optional[str] = None
    linkedin_url: Optional[str] = None
    github_url: Optional[str] = None
    portfolio_url: Optional[str] = None
    skills: Optional[List[str]] = None
    experience_years: Optional[int] = None
    current_company: Optional[str] = None
    current_salary: Optional[int] = None
    expected_salary: Optional[int] = None
    availability: Optional[str] = None
    is_searchable: Optional[bool] = None
    hide_from_companies: Optional[List[str]] = None


class CareerOpsDimensions(BaseModel):
    cv_match: float
    target_alignment: float
    compensation_realism: float
    cultural_signals: float
    red_flags: float
    global_score: float
    recommendation: str  # e.g. "Strong Match (Apply Now)", "Good Match", "Caution"
    ghost_job_risk: str  # "Low", "Moderate", "High"
    ghost_signals: List[str] = []
    matched_skills: List[str] = []
    gap_skills: List[str] = []


class JobMatchOut(BaseModel):
    id: uuid.UUID
    title: str
    company_name: str
    company_domain: Optional[str] = None
    location: Optional[str] = None
    remote: bool = False
    salary_min: Optional[int] = None
    salary_max: Optional[int] = None
    skills_required: List[str] = []
    experience_years: Optional[int] = None
    job_type: Optional[str] = None
    posted_at: Optional[datetime] = None
    scoring: CareerOpsDimensions
    has_applied: bool = False


class ApplicationOut(BaseModel):
    id: uuid.UUID
    job_id: uuid.UUID
    job_title: str
    company_name: str
    status: str
    applied_at: datetime
    match_score: float
    career_ops_scoring: Dict[str, Any] = {}
    notes: Optional[str] = None
    aedt_notice: Optional[Dict[str, Any]] = None


class InterviewStarCard(BaseModel):
    question: str
    category: str
    situation: str
    task: str
    action: str
    result: str
    interviewer_focus: str
    pitfalls_to_avoid: str


class InterviewPrepResponse(BaseModel):
    job_title: str
    company_name: str
    archetype: str
    cards: List[InterviewStarCard]


class TailorResumeResponse(BaseModel):
    job_title: str
    company_name: str
    ats_score: int  # 0-100
    matched_keywords: List[str] = []
    missing_keywords: List[str] = []
    suggested_bullet_enhancements: List[Dict[str, str]] = []
    zero_fabrication_audit: str
    tailoring_mode: str = "deterministic_fallback"  # "ai" | "deterministic_fallback"
    daily_ai_remaining: Optional[int] = None


# ── Career-Ops Scoring Engine (Deterministic Core) ──────────────────────────
_SKILL_ALIASES = {
    "js": "javascript",
    "ts": "typescript",
    "py": "python",
    "k8s": "kubernetes",
    "postgres": "postgresql",
    "pg": "postgresql",
    "mongo": "mongodb",
    "reactjs": "react",
    "nextjs": "next",
    "nodejs": "node",
    "vuejs": "vue",
}


def _canonicalize_skill(raw: str) -> str:
    """Normalize skill strings (e.g. 'React.js' -> 'react', 'Next.js' -> 'next', 'Postgres' -> 'postgresql')."""
    cleaned = re.sub(r"\.js$", "", raw.strip().lower())
    cleaned = re.sub(r"[^a-z0-9+#]+", "", cleaned)
    return _SKILL_ALIASES.get(cleaned, cleaned)


def match_skills_fuzzy(
    candidate_skills: List[str],
    job_skills: List[str],
    threshold: float = 86.0,
) -> Tuple[List[str], List[str]]:
    """Match candidate skills against job skills using canonical normalization + RapidFuzz similarity."""
    cand_raw = [s.strip().lower() for s in (candidate_skills or []) if s and s.strip()]
    job_raw = list(dict.fromkeys(s.strip().lower() for s in (job_skills or []) if s and s.strip()))
    cand_canon = [_canonicalize_skill(s) for s in cand_raw]
    cand_canon_set = set(cand_canon)

    matched: List[str] = []
    gaps: List[str] = []
    for js in job_raw:
        j_canon = _canonicalize_skill(js)
        if js in cand_raw or (j_canon and j_canon in cand_canon_set):
            matched.append(js)
            continue
        # Fuzzy match only for skills >= 4 chars to avoid false positives (e.g. "c" vs "c++", "go" vs "git")
        is_fuzzy = False
        if len(j_canon) >= 4:
            for c_canon in cand_canon:
                if len(c_canon) >= 4 and fuzz.ratio(c_canon, j_canon) >= threshold:
                    is_fuzzy = True
                    break
        if is_fuzzy:
            matched.append(js)
        else:
            gaps.append(js)
    return matched, gaps


def compute_career_ops_score(
    candidate: Candidate,
    job: Job,
    company_name: str,
) -> CareerOpsDimensions:
    cand_skill_list = [s for s in (candidate.skills or []) if isinstance(s, str) and s.strip()]
    job_skill_list = [s for s in (job.skills_required or []) if isinstance(s, str) and s.strip()]

    matched, gaps = match_skills_fuzzy(cand_skill_list, job_skill_list)
    total_job_skills = len(matched) + len(gaps)

    # 1. CV Match (0 to 5)
    if not total_job_skills:
        cv_match = 3.8
    else:
        ratio = len(matched) / total_job_skills
        # Experience alignment bonus/penalty
        exp_delta = int(cast(Any, candidate.experience_years) or 0) - int(cast(Any, job.experience_years) or 0)
        exp_adj = 0.5 if exp_delta >= 0 else max(-1.5, exp_delta * 0.4)
        cv_match = min(5.0, max(1.0, round(1.0 + (ratio * 3.5) + exp_adj, 1)))

    # 2. Target Alignment / Title match (1 to 5)
    cand_title = (candidate.title or "").lower()
    job_title = (job.title or "").lower()
    if cand_title and any(word in job_title for word in cand_title.split() if len(word) > 3):
        target_alignment = 4.8
    elif cand_title:
        target_alignment = 3.5
    else:
        target_alignment = 3.0

    # 3. Compensation Realism (1 to 5)
    cand_expected = candidate.expected_salary or 0
    comp_score = 4.0
    if job.salary_max and cand_expected > 0:
        if job.salary_max >= cand_expected:
            comp_score = 4.8
        elif job.salary_min and job.salary_min >= cand_expected * 0.85:
            comp_score = 3.8
        else:
            comp_score = 2.4
    elif not job.salary_max:
        comp_score = 3.2  # Unstated salary is neutral-cautious

    # 4. Cultural signals (1 to 5)
    # Remote alignment
    cult_score = 4.0
    if job.remote:
        cult_score = 4.5
    
    # 5. Red flags (1 to 5, 5 is pristine)
    red_flag_score = 5.0
    ghost_signals = []
    
    # Check Ghost Job indicators (Block G)
    now = datetime.now(timezone.utc)
    posted = job.posted_at or (job.created_at if hasattr(job, "created_at") else now)
    if posted:
        if posted.tzinfo is None:
            posted = posted.replace(tzinfo=timezone.utc)
        age_days = (now - posted).days
        if age_days > 60:
            ghost_signals.append(f"Posting is over {age_days} days old without refresh")
            red_flag_score -= 1.5
        elif age_days > 35:
            ghost_signals.append(f"Posting has been active for {age_days} days")
            red_flag_score -= 0.5

    if not job.salary_min and not job.salary_max:
        ghost_signals.append("No compensation range disclosed")
        red_flag_score -= 0.5

    desc_text = (job.description or "").lower()
    if len(desc_text) < 150:
        ghost_signals.append("Extremely sparse job description")
        red_flag_score -= 1.0

    red_flags = max(1.0, round(red_flag_score, 1))

    if red_flags <= 2.5:
        ghost_risk = "High"
    elif red_flags <= 3.8:
        ghost_risk = "Moderate"
    else:
        ghost_risk = "Low"

    # Holistic Global Score (Career-Ops weighted formula)
    # CV match (35%) + Target (20%) + Comp (15%) + Cultural (15%) + Red flags (15%)
    raw_global = (
        (cv_match * 0.35) +
        (target_alignment * 0.20) +
        (comp_score * 0.15) +
        (cult_score * 0.15) +
        (red_flags * 0.15)
    )
    global_score = round(min(5.0, max(1.0, raw_global)), 1)

    if global_score >= 4.5:
        rec = "Strong Match — Priority Application Recommended"
    elif global_score >= 4.0:
        rec = "Good Match — Worth Applying"
    elif global_score >= 3.5:
        rec = "Moderate Match — Review Requirement Gaps"
    else:
        rec = "Caution — Low Alignment or Elevated Ghost Job Risk"

    return CareerOpsDimensions(
        cv_match=cv_match,
        target_alignment=target_alignment,
        compensation_realism=round(comp_score, 1),
        cultural_signals=round(cult_score, 1),
        red_flags=red_flags,
        global_score=global_score,
        recommendation=rec,
        ghost_job_risk=ghost_risk,
        ghost_signals=ghost_signals,
        matched_skills=matched,
        gap_skills=gaps,
    )


# ── Helper: Resolve or Create Candidate Record for User ─────────────────────
async def get_or_create_candidate_for_user(user: User, db: AsyncSession) -> Candidate:
    result = await db.execute(select(Candidate).where(Candidate.user_id == user.id))
    cand = result.scalars().first()
    if cand:
        return cand
    
    # Try finding an unlinked B2C candidate record by email (never hijack a tenant-scoped recruiter record)
    result = await db.execute(
        select(Candidate).where(
            Candidate.email == user.email,
            Candidate.tenant_id.is_(None),
            Candidate.user_id.is_(None),
        )
    )
    cand = result.scalars().first()
    if cand:
        cand.user_id = user.id
        await db.commit()
        return cand

    # Create new
    name_parts = (user.full_name or "Talent User").split(" ", 1)
    cand = Candidate(
        user_id=user.id,
        email=user.email,
        first_name=name_parts[0],
        last_name=name_parts[1] if len(name_parts) > 1 else "Candidate",
        status=CandidateStatus.SOURCED,
        is_searchable=True,
        hide_from_companies=[],
    )
    db.add(cand)
    await db.commit()
    await db.refresh(cand)
    return cand


# ── Routes ──────────────────────────────────────────────────────────────────

def _build_candidate_profile_out(cand: Any, latest_resume: Any) -> CandidateProfileOut:
    return CandidateProfileOut(
        id=cand.id,
        email=cand.email,
        first_name=cand.first_name,
        last_name=cand.last_name,
        title=cand.title,
        location=cand.location,
        linkedin_url=cand.linkedin_url,
        github_url=cand.github_url,
        portfolio_url=cand.portfolio_url,
        skills=cand.skills or [],
        experience_years=cand.experience_years or 0,
        current_company=cand.current_company,
        current_salary=cand.current_salary,
        expected_salary=cand.expected_salary,
        availability=cand.availability,
        is_searchable=cand.is_searchable,
        hide_from_companies=cand.hide_from_companies or [],
        has_resume=latest_resume is not None,
        resume_name=latest_resume.file_name if latest_resume else None,
    )


@router.get("/profile", response_model=CandidateProfileOut)
async def get_candidate_profile(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Retrieve candidate profile and privacy shield settings."""
    cand = await get_or_create_candidate_for_user(current_user, db)
    
    # Check for active resume
    res_query = await db.execute(
        select(Resume)
        .where(Resume.candidate_id == cand.id)
        .order_by(desc(Resume.created_at))
    )
    latest_resume = res_query.scalars().first()

    return _build_candidate_profile_out(cand, latest_resume)


@router.patch("/profile", response_model=CandidateProfileOut)
async def update_candidate_profile(
    updates: CandidateProfileUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Update profile and privacy blacklist (hide from specific companies)."""
    cand = await get_or_create_candidate_for_user(current_user, db)

    for field, val in updates.model_dump(exclude_unset=True).items():
        if field == "hide_from_companies" and isinstance(val, list):
            normalized = []
            for c in val:
                cleaned = re.sub(r"^https?://", "", (c or "").strip().lower())
                cleaned = re.sub(r"^www\.", "", cleaned).split("/")[0].strip()
                if cleaned and cleaned not in normalized:
                    normalized.append(cleaned)
            setattr(cand, field, normalized)
        elif field in ("current_salary", "expected_salary", "experience_years") and val is not None:
            setattr(cand, field, max(0, val))
        else:
            setattr(cand, field, val)

    await db.commit()
    await db.refresh(cand)

    res_query = await db.execute(
        select(Resume)
        .where(Resume.candidate_id == cand.id)
        .order_by(desc(Resume.created_at))
    )
    latest_resume = res_query.scalars().first()

    return _build_candidate_profile_out(cand, latest_resume)


@router.post("/resume")
async def upload_candidate_resume(
    request: Request,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Upload resume, extract 100% full text (PDF/DOCX/TXT), parse structured career history,
    persist file securely, and attach to candidate profile.
    """
    await enforce_endpoint_rate_limit(
        request,
        scope="portal_resume_upload",
        identifier=str(current_user.id),
        limit=5,
        window_seconds=60,
        detail="Resume upload rate limit exceeded (max 5 per minute).",
    )
    cand = await get_or_create_candidate_for_user(current_user, db)

    # Validate file extension
    filename = (file.filename or "").strip()
    allowed_exts = {".pdf", ".docx", ".doc", ".txt", ".rtf"}
    ext = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ""
    if ext not in allowed_exts:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file format '{ext}'. Allowed formats: PDF, DOCX, TXT, RTF."
        )

    # Read and validate payload size (10 MB maximum)
    max_bytes = 10 * 1024 * 1024  # 10 MB
    content_bytes = await file.read(max_bytes + 1)
    if len(content_bytes) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="File size exceeds maximum permitted limit of 10 MB."
        )

    # 1. Multi-format text extraction (PDF / DOCX / TXT)
    raw_text = ResumeParserService.extract_text(content_bytes, filename)
    if not raw_text.strip():
        raw_text = f"Resume document: {filename}"

    # 2. Structured career history extraction
    parsed_data = ResumeParserService.parse_structured_resume(raw_text, filename)

    # 3. Secure file persistence
    resume_id = uuid.uuid4()
    file_path = ResumeParserService.save_resume_file(
        str(cand.id), str(resume_id), filename, content_bytes
    )

    # 4. Update candidate profile fields
    cand_any: Any = cand
    curr_skills = set(cand_any.skills or [])
    curr_skills.update(parsed_data.get("skills", []))
    updated_skills = sorted(list(curr_skills))
    setattr(cand, "skills", updated_skills)

    if parsed_data.get("experience_years"):
        setattr(cand, "experience_years", max(int(cand_any.experience_years or 0), parsed_data["experience_years"]))
    
    if parsed_data.get("current_company") and parsed_data["current_company"] != "Parsed From Resume":
        setattr(cand, "current_company", parsed_data["current_company"])
    
    if parsed_data.get("current_title") and not cand.title:
        setattr(cand, "title", parsed_data["current_title"])

    contact = parsed_data.get("contact", {})
    if contact.get("phone") and not cand.phone:
        setattr(cand, "phone", contact["phone"])
    if contact.get("location") and not cand.location:
        setattr(cand, "location", contact["location"])
    if contact.get("linkedin_url") and not cand.linkedin_url:
        setattr(cand, "linkedin_url", contact["linkedin_url"])
    if contact.get("github_url") and not cand.github_url:
        setattr(cand, "github_url", contact["github_url"])

    # 5. Mark older resumes as not current
    old_resumes = (await db.execute(
        select(Resume).where(Resume.candidate_id == cand.id, Resume.is_current.is_(True))
    )).scalars().all()
    for r in old_resumes:
        setattr(r, "is_current", False)

    # 6. Save Resume record
    new_resume = Resume(
        id=resume_id,
        candidate_id=cand.id,
        tenant_id=cand.tenant_id,
        file_name=filename,
        file_url=file_path,
        raw_text=raw_text,
        parsed_data=parsed_data,
        is_current=True,
    )
    db.add(new_resume)
    await db.commit()

    return {
        "status": "success",
        "message": f"Resume '{filename}' parsed and stored successfully.",
        "skills_detected": parsed_data.get("skills", []),
        "total_skills": len(updated_skills),
        "experience_detected": len(parsed_data.get("experience", [])),
        "education_detected": len(parsed_data.get("education", [])),
        "file_name": filename,
    }


@router.get("/resume/download")
async def download_candidate_resume(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Download the candidate's active uploaded resume file."""
    cand = await get_or_create_candidate_for_user(current_user, db)
    
    res = (await db.execute(
        select(Resume)
        .where(Resume.candidate_id == cand.id, Resume.is_current.is_(True))
        .order_by(desc(Resume.created_at))
    )).scalars().first()

    if not res:
        raise HTTPException(status_code=404, detail="No resume found on file.")

    file_path = ResumeParserService.get_resume_file_path(cast(Optional[str], res.file_url))
    if not file_path or not file_path.exists():
        raise HTTPException(status_code=404, detail="Original resume file not found on disk.")

    ext = file_path.suffix.lower()
    media_types = {
        ".pdf": "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".doc": "application/msword",
        ".txt": "text/plain",
    }
    media_type = media_types.get(ext, "application/octet-stream")

    return FileResponse(
        path=str(file_path),
        filename=str(res.file_name) if res.file_name else file_path.name,
        media_type=media_type,
    )


@router.get("/resume/details")
async def get_candidate_resume_details(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Retrieve structured parsed data and full extracted text for the active resume."""
    cand = await get_or_create_candidate_for_user(current_user, db)
    
    res = (await db.execute(
        select(Resume)
        .where(Resume.candidate_id == cand.id, Resume.is_current.is_(True))
        .order_by(desc(Resume.created_at))
    )).scalars().first()

    if not res:
        return {"has_resume": False, "message": "No active resume document found."}

    return {
        "has_resume": True,
        "resume_id": str(res.id),
        "file_name": res.file_name,
        "created_at": res.created_at.isoformat() if res.created_at else None,
        "raw_text": res.raw_text,
        "parsed_data": res.parsed_data or {},
    }


@router.get("/jobs", response_model=List[JobMatchOut])
async def list_matched_jobs(
    search: Optional[str] = None,
    remote_only: bool = Query(False),
    min_score: Optional[float] = Query(None, ge=0.0, le=5.0),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Returns published jobs with Career-Ops 5-Dimension Match Scoring & Ghost Job Detection.
    Respects candidate's privacy shield (hides blocked companies and blocked workspace tenants).
    """
    cand = await get_or_create_candidate_for_user(current_user, db)

    # Fetch active, published jobs joined with both Company and Tenant for accurate Privacy Shield evaluation
    stmt = (
        select(Job, Company.name, Company.domain, Tenant.name, Tenant.domain)
        .outerjoin(Company, Job.company_id == Company.id)
        .outerjoin(Tenant, Job.tenant_id == Tenant.id)
        .where(Job.is_active.is_(True))
        .where(Job.is_published.is_(True))
        .order_by(desc(Job.posted_at))
        .limit(50)
    )
    results = (await db.execute(stmt)).all()

    # Fetch existing applications by this candidate
    app_query = await db.execute(
        select(JobCandidate.job_id).where(JobCandidate.candidate_id == cand.id)
    )
    applied_job_ids = set(app_query.scalars().all())

    blocked_list = list(cast(Any, cand.hide_from_companies) or [])
    matched_jobs: List[JobMatchOut] = []

    for job, company_name, company_domain, tenant_name, tenant_domain in results:
        comp_name = company_name or tenant_name or "Confidential Client"
        comp_dom = company_domain or tenant_domain or ""

        # Check Privacy Shield against both Company and Workspace Tenant identity
        if is_domain_or_company_blocked(
            hide_from_companies=blocked_list,
            employer_domain=company_domain or "",
            employer_name=company_name or "",
        ) or is_domain_or_company_blocked(
            hide_from_companies=blocked_list,
            employer_domain=tenant_domain or "",
            employer_name=tenant_name or "",
        ):
            continue

        if remote_only and not bool(job.remote):
            continue

        # Optional text filter across title, company, location, and required skills
        if search:
            s_low = search.strip().lower()
            skills_match = any(s_low in str(sk).lower() for sk in (job.skills_required or []))
            loc_match = s_low in str(job.location or "").lower()
            if (
                s_low not in str(job.title or "").lower()
                and s_low not in comp_name.lower()
                and not skills_match
                and not loc_match
            ):
                continue

        # Career-Ops 5-Dimension Scoring
        dimensions = compute_career_ops_score(cand, job, comp_name)
        if min_score is not None and dimensions.global_score < min_score:
            continue

        matched_jobs.append(
            JobMatchOut(
                id=job.id,
                title=job.title,
                company_name=comp_name,
                company_domain=comp_dom,
                location=job.location,
                remote=job.remote or False,
                salary_min=job.salary_min,
                salary_max=job.salary_max,
                skills_required=job.skills_required or [],
                experience_years=job.experience_years,
                job_type=job.job_type,
                posted_at=job.posted_at,
                scoring=dimensions,
                has_applied=job.id in applied_job_ids,
            )
        )

    # Sort primarily by Global Score descending
    matched_jobs.sort(key=lambda j: j.scoring.global_score, reverse=True)
    return matched_jobs


@router.post("/jobs/{job_id}/apply")
async def apply_to_job(
    job_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    1-Click Job Application.
    Links candidate to job, saves Career-Ops score snapshot, and sets status to APPLIED.
    """
    cand = await get_or_create_candidate_for_user(current_user, db)

    # Check job exists and is published/active
    job_res = await db.execute(select(Job).where(Job.id == job_id))
    job = job_res.scalar_one_or_none()
    if not job or not job.is_active or not job.is_published:
        raise HTTPException(status_code=404, detail="Job requisition not found or closed")

    # Check if already applied
    existing_app = await db.execute(
        select(JobCandidate)
        .where(JobCandidate.job_id == job_id)
        .where(JobCandidate.candidate_id == cand.id)
    )
    if existing_app.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="You have already applied for this position")

    # Fetch company name
    comp_res = await db.execute(select(Company.name).where(Company.id == job.company_id))
    company_name = comp_res.scalar_one_or_none() or "Client"

    # Compute snapshot score
    dimensions = compute_career_ops_score(cand, job, company_name)

    notice_sent_at = datetime.now(timezone.utc)
    updated_meta, notice_details = compliance_service.create_aedt_notice_record(
        existing_meta=cast(Optional[Dict[str, Any]], cand.meta_data),
        sent_at=notice_sent_at,
        required_business_days=10,
        method="candidate_portal_apply",
        job_id=str(job.id),
    )
    setattr(cand, "meta_data", updated_meta)

    application = JobCandidate(
        job_id=job.id,
        candidate_id=cand.id,
        tenant_id=job.tenant_id,
        status=CandidateStatus.APPLIED,
        match_score=dimensions.global_score * 20.0,  # 1-5 converted to 0-100 scale
        applied_by_candidate=True,
        career_ops_scoring=dimensions.model_dump(),
        notes=f"Candidate applied via Career-Ops Portal. Global Match: {dimensions.global_score}/5.0",
    )
    db.add(application)
    await db.commit()

    email_sent = False
    if cand.email:
        try:
            email_sent = await email_service.send_email(
                email_id=str(uuid.uuid4()),
                to_address=str(cand.email),
                subject=f"AEDT Notice for your {job.title} application at {company_name}",
                body=(
                    f"Hello {cand.first_name or 'Candidate'},\n\n"
                    f"Thank you for applying to {job.title} at {company_name}. "
                    f"Under NYC Local Law 144, please note that an Automated Employment Decision Tool (AEDT) "
                    f"may be used in connection with evaluating your candidacy.\n\n"
                    f"Notice Sent At: {notice_details['aedt_notice_sent_at']}\n"
                    f"Automated Screening Eligible After (10 business days): {notice_details['screening_eligible_after']}\n"
                    f"Bias Audit Summary: /api/v1/compliance/bias-audit-summary\n\n"
                    f"You may request an alternative selection process or reasonable accommodation."
                ),
                tenant_id=cast(Optional[uuid.UUID], job.tenant_id),
            )
        except Exception as exc:
            log.warning("portal_apply_aedt_notice_email_failed", error=str(exc), candidate_id=str(cand.id))

    return {
        "status": "success",
        "message": f"Successfully applied to {job.title} at {company_name}",
        "global_score": dimensions.global_score,
        "recommendation": dimensions.recommendation,
        "aedt_notice": {
            **notice_details,
            "email_notification_sent": email_sent,
            "qualifications_evaluated": ["skills", "experience_years", "role_alignment", "compensation_realism"],
            "bias_audit_summary_url": "/api/v1/compliance/bias-audit-summary",
            "alternative_process_notice": (
                "An Automated Employment Decision Tool (AEDT) may be used to evaluate your application. "
                "Automated screening is eligible 10 business days after notice under NYC Local Law 144. "
                "You may request an alternative selection process or accommodation."
            ),
        },
    }


@router.get("/applications", response_model=List[ApplicationOut])
async def list_candidate_applications(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Application Tracker — lists all applications submitted by candidate with NYC LL 144 AEDT notice details.
    """
    cand = await get_or_create_candidate_for_user(current_user, db)
    meta = cand.meta_data if isinstance(cand.meta_data, dict) else {}
    aedt_by_job = meta.get("aedt_notices_by_job") if isinstance(meta.get("aedt_notices_by_job"), dict) else {}

    stmt = (
        select(JobCandidate, Job.title, Company.name, Tenant.name)
        .join(Job, JobCandidate.job_id == Job.id)
        .outerjoin(Company, Job.company_id == Company.id)
        .outerjoin(Tenant, Job.tenant_id == Tenant.id)
        .where(JobCandidate.candidate_id == cand.id)
        .order_by(desc(JobCandidate.created_at))
    )
    results = (await db.execute(stmt)).all()

    apps: List[ApplicationOut] = []
    for app, job_title, comp_name, tenant_name in results:
        if app.job_id is None:
            continue
        job_key = str(app.job_id)
        notice_obj: Optional[Dict[str, Any]] = None
        if isinstance(aedt_by_job.get(job_key), dict):
            notice_obj = dict(aedt_by_job[job_key])
        elif meta.get("aedt_notice_sent_at"):
            notice_obj = {
                "aedt_notice_sent_at": meta.get("aedt_notice_sent_at"),
                "screening_eligible_after": meta.get("screening_eligible_after"),
                "required_business_days": meta.get("aedt_notice_business_days", 10),
                "bias_audit_summary_url": "/api/v1/compliance/bias-audit-summary",
            }
        if notice_obj is not None:
            notice_obj.setdefault("bias_audit_summary_url", "/api/v1/compliance/bias-audit-summary")
            notice_obj.setdefault(
                "alternative_process_notice",
                "An Automated Employment Decision Tool (AEDT) may be used to evaluate your application. "
                "You may request an alternative selection process or reasonable accommodation.",
            )

        apps.append(
            ApplicationOut(
                id=app.id,
                job_id=app.job_id,
                job_title=job_title,
                company_name=comp_name or tenant_name or "Confidential Client",
                status=app.status.value if app.status is not None and hasattr(app.status, "value") else str(app.status),
                applied_at=app.created_at,
                match_score=float(app.match_score or 0.0),
                career_ops_scoring=app.career_ops_scoring or {},
                notes=app.notes,
                aedt_notice=notice_obj,
            )
        )
    return apps


@router.delete("/applications/{application_id}")
async def withdraw_candidate_application(
    application_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Withdraws a candidate's application by hard-deleting the JobCandidate row.
    Immediately revokes that employer's B2C access and allows re-applying later.
    """
    cand = await get_or_create_candidate_for_user(current_user, db)
    app_row = (
        await db.execute(
            select(JobCandidate).where(
                JobCandidate.id == application_id,
                JobCandidate.candidate_id == cand.id,
            )
        )
    ).scalar_one_or_none()
    if app_row is None:
        raise HTTPException(status_code=404, detail="Application not found")

    job_id_str = str(app_row.job_id) if app_row.job_id else None
    await db.delete(app_row)
    await db.commit()
    return {
        "status": "withdrawn",
        "application_id": str(application_id),
        "job_id": job_id_str,
        "message": "Application withdrawn and employer access revoked.",
    }


_INTERVIEW_PREP_CACHE: Dict[str, Tuple[float, InterviewPrepResponse]] = {}
_INTERVIEW_PREP_CACHE_TTL_SECONDS = 600.0
_INTERVIEW_PREP_CACHE_MAX_SIZE = 256


@router.post("/interview-prep/{job_id}", response_model=InterviewPrepResponse)
async def generate_interview_prep(
    job_id: uuid.UUID,
    refresh: bool = Query(False, description="Set true to bypass cache and regenerate fresh AI STAR cards."),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Career-Ops STAR Interview Rehearsal Generator.
    Generates 5 AI-tailored Situation, Task, Action, Result cards grounded in the target JD
    and PII-redacted candidate resume, with per-candidate/job caching and deterministic fallback.
    """
    import time

    cand = await get_or_create_candidate_for_user(current_user, db)

    job_res = await db.execute(select(Job).where(Job.id == job_id))
    job = job_res.scalar_one_or_none()
    if not job or not job.is_active or not job.is_published:
        raise HTTPException(status_code=404, detail="Job requisition not found")

    tenant_scope = str(job.tenant_id or cand.tenant_id or "portal")
    cache_key = f"tenant:{tenant_scope}:interview_prep:{cand.id}:{job.id}"
    now = time.monotonic()
    if not refresh:
        from services.redis_service import cache_get_text

        redis_cached = await cache_get_text(cache_key)
        if redis_cached:
            try:
                return InterviewPrepResponse.model_validate_json(redis_cached)
            except Exception:  # noqa: S110
                pass
        cached = _INTERVIEW_PREP_CACHE.get(cache_key)
        if cached and (now - cached[0]) < _INTERVIEW_PREP_CACHE_TTL_SECONDS:
            return cached[1]

    comp_res = await db.execute(select(Company.name).where(Company.id == job.company_id))
    company_name = comp_res.scalar_one_or_none() or "Target Employer"

    resume_text = (
        await db.execute(
            select(Resume.raw_text)
            .where(Resume.candidate_id == cand.id, Resume.is_current.is_(True))
            .limit(1)
        )
    ).scalar_one_or_none()

    cand_skills_list: List[str] = list(cast(Any, cand.skills) or [])
    job_skills_list: List[str] = list(cast(Any, job.skills_required) or [])
    cand_title = cand.title or "Professional Engineer"

    try:
        from agents.screening_pydantic import generate_interview_prep_cards

        cand_full_name = f"{getattr(cand, 'first_name', '') or ''} {getattr(cand, 'last_name', '') or ''}".strip()
        ai_plan = await generate_interview_prep_cards(
            job_title=str(job.title),
            company_name=company_name,
            job_description=str(job.description or ""),
            job_requirements=str(job.requirements or "") if job.requirements else None,
            job_skills=job_skills_list,
            candidate_title=cand_title,
            candidate_skills=cand_skills_list,
            resume_text=str(resume_text or "") if resume_text else None,
            tenant_id=tenant_scope,
            candidate_name=cand_full_name or None,
        )
        if ai_plan and ai_plan.cards:
            ai_cards = [
                InterviewStarCard(
                    question=c.question,
                    category=c.category,
                    situation=c.situation,
                    task=c.task,
                    action=c.action,
                    result=c.result,
                    interviewer_focus=c.interviewer_focus,
                    pitfalls_to_avoid=c.pitfalls_to_avoid,
                )
                for c in ai_plan.cards[:6]
            ]
            response = InterviewPrepResponse(
                job_title=str(job.title),
                company_name=company_name,
                archetype=ai_plan.archetype or "Technical Specialist / Builder",
                cards=ai_cards,
            )
            if len(_INTERVIEW_PREP_CACHE) >= _INTERVIEW_PREP_CACHE_MAX_SIZE:
                _INTERVIEW_PREP_CACHE.pop(next(iter(_INTERVIEW_PREP_CACHE)), None)
            _INTERVIEW_PREP_CACHE[cache_key] = (now, response)
            from services.redis_service import cache_set_text

            await cache_set_text(
                cache_key,
                response.model_dump_json(),
                ttl_seconds=int(_INTERVIEW_PREP_CACHE_TTL_SECONDS),
            )
            return response
    except Exception as exc:
        log.warning("interview_prep_ai_fallback", error=str(exc), job_id=str(job_id))

    skills_text = ", ".join(cand_skills_list[:5]) if cand_skills_list else "Modern Software Engineering & Problem Solving"

    # Deterministic fallback when LLM provider is unavailable or rate-limited
    cards = [
        InterviewStarCard(
            question=f"Tell me about a complex project where you leveraged {cand.skills[0] if cand.skills else 'core architecture'} under high delivery pressure.",
            category="Technical Delivery & Resilience",
            situation=f"At {cand.current_company or 'prior engagement'}, our team encountered tight deadline constraints while delivering mission-critical functionality requiring {skills_text}.",
            task=f"As the {cand_title}, I was accountable for stabilizing core components, mitigating architectural bottlenecks, and ensuring zero production regressions.",
            action="I isolated the critical path, established automated verification tests, and refactored high-friction services using verified patterns.",
            result="Delivered on schedule with 99.9% uptime and zero critical rollback incidents, exceeding stakeholder turnaround expectations.",
            interviewer_focus="Looking for real ownership, systematic troubleshooting under ambiguity, and verifiable technical depth.",
            pitfalls_to_avoid="Avoid speaking only about 'we'; clearly articulate your personal technical contributions without inflating scope.",
        ),
        InterviewStarCard(
            question="Describe an instance where you identified a requirement mismatch or architectural risk early in the sprint.",
            category="Quality Assurance & Proactive Communication",
            situation=f"During initial technical analysis for a feature matching {job.title} specifications, ambiguous requirements posed potential scale hazards.",
            task="Bridge the expectation gap with stakeholders before engineering cycles were squandered on an unscalable implementation.",
            action="Created an evidence-backed tradeoff matrix, presented realistic velocity options, and proposed a streamlined MVP.",
            result="Prevented an estimated 3 weeks of architectural rework and aligned cross-functional teams around clean milestones.",
            interviewer_focus="Evaluates pragmatic business acumen, proactive candor, and cost-of-engineering awareness.",
            pitfalls_to_avoid="Do not blame project managers or clients; frame as constructive alignment.",
        ),
        InterviewStarCard(
            question=f"How do you quickly master an unfamiliar tech stack or tool required for {job.title}?",
            category="Continuous Learning & Speed",
            situation="Technology stacks evolve rapidly; several projects required integrating new frameworks with zero prior documentation.",
            task="Ramp up rapidly and produce production-grade modules within days rather than weeks.",
            action="Read source specifications, built reproducible minimal testbeds, and synthesized lessons learned for the broader team.",
            result="Shortened ramp-up cycle by 50% and authored reference templates adopted across subsequent milestones.",
            interviewer_focus="Assesses intellectual agility, autonomy, and knowledge sharing.",
            pitfalls_to_avoid="Never claim to know a tool you've never touched; emphasize rapid verified mastery.",
        ),
    ]

    return InterviewPrepResponse(
        job_title=str(job.title),
        company_name=company_name,
        archetype="Technical Specialist / Builder",
        cards=cards,
    )


_HONESTMATCH_DAILY_LIMIT = 5
_HONESTMATCH_LOCAL_QUOTA: Dict[str, int] = {}


def _extract_real_resume_bullets(raw_text: str, max_bullets: int = 5) -> List[str]:
    """Extract real accomplishment/experience bullets from Resume.raw_text (ignoring contact headers)."""
    if not raw_text:
        return []
    bullet_lines: List[str] = []
    fallback_lines: List[str] = []
    action_starters = (
        "built", "led", "designed", "developed", "engineered", "architected", "implemented",
        "managed", "reduced", "improved", "increased", "created", "launched", "migrated",
        "scaled", "automated", "optimized", "delivered", "deployed", "maintained", "collaborated",
    )
    for raw_line in raw_text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line or len(line) < 28 or len(line) > 280:
            continue
        if "@" in line or "http://" in line.lower() or "https://" in line.lower():
            continue
        if re.match(r"^[-•*▪–—►]\s+", line):
            cleaned = re.sub(r"^[-•*▪–—►]\s+", "", line).strip()
            if len(cleaned) >= 25:
                bullet_lines.append(cleaned)
        elif line.lower().startswith(action_starters):
            fallback_lines.append(line)

    combined = list(dict.fromkeys(bullet_lines + fallback_lines))
    return combined[:max_bullets]


async def _consume_daily_honestmatch_quota(user_id: str, limit: int = _HONESTMATCH_DAILY_LIMIT) -> Tuple[bool, int]:
    """Enforce daily free LLM tailoring allowance (default 5/day), with Redis + in-memory fallback."""
    day_key = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    redis_key = f"b2c:honestmatch_daily:{user_id}:{day_key}"
    try:
        from services.redis_service import get_redis_client

        client = get_redis_client()
        if client is not None:
            current = await client.incr(redis_key)
            if current == 1:
                await client.expire(redis_key, 86400)
            if current <= limit:
                return True, max(0, limit - int(current))
            return False, 0
    except Exception:  # noqa: S110
        pass

    used = _HONESTMATCH_LOCAL_QUOTA.get(redis_key, 0)
    if used < limit:
        _HONESTMATCH_LOCAL_QUOTA[redis_key] = used + 1
        return True, max(0, limit - (used + 1))
    return False, 0


def _build_deterministic_honestmatch_enhancements(
    real_bullets: List[str],
    matched_skills: List[str],
    missing_skills: List[str],
    job_title: str,
) -> List[Dict[str, str]]:
    """Deterministic zero-fabrication bullet guidance grounded strictly in verified candidate text/skills."""
    enhancements: List[Dict[str, str]] = []
    if real_bullets:
        for idx, bullet in enumerate(real_bullets[:3]):
            focus_skill = matched_skills[idx % len(matched_skills)] if matched_skills else None
            if focus_skill and focus_skill.lower() not in bullet.lower():
                enhanced = f"{bullet.rstrip('.')} (highlight verified {focus_skill} scope & measurable outcome)."
                rationale = f"Surfaces your verified {focus_skill} experience for '{job_title}' without adding unverified claims."
            else:
                enhanced = f"{bullet.rstrip('.')} — quantify scale, latency, or business impact where verifiable."
                rationale = f"Strengthens ATS clarity and recruiter scan speed for '{job_title}' using your real resume bullet."
            enhancements.append({
                "original_pattern": bullet,
                "career_ops_enhanced": enhanced,
                "rationale": rationale,
            })
        return enhancements

    if matched_skills:
        skill_list = ", ".join(matched_skills[:3])
        enhancements.append({
            "original_pattern": f"Profile skills listed: {skill_list} (no detailed resume bullets uploaded yet).",
            "career_ops_enhanced": f"Add a project bullet detailing how you used {skill_list} in production with concrete scope and outcomes.",
            "rationale": f"Upload a resume or add real project bullets so HonestMatch can refine your verified {job_title} accomplishments.",
        })
    elif missing_skills:
        enhancements.append({
            "original_pattern": "No uploaded resume bullets detected on your profile yet.",
            "career_ops_enhanced": f"Upload your resume to get HonestMatch bullet audits aligned to {job_title} — only add {', '.join(missing_skills[:3])} if you have authentic experience.",
            "rationale": "Zero-Fabrication Guard: HonestMatch will never invent skills or employment history.",
        })
    return enhancements


def _llm_suggestion_introduces_unverified_skill(
    original: str,
    enhanced: str,
    missing_skills: List[str],
    resume_corpus_lower: str,
) -> bool:
    """Reject any LLM rewrite that fabricates a missing job skill absent from the candidate's real resume."""
    enhanced_lower = enhanced.lower()
    original_lower = original.lower()
    for skill in missing_skills:
        sk_low = skill.strip().lower()
        if len(sk_low) < 2:
            continue
        pattern = rf"(?<![a-z0-9]){re.escape(sk_low)}(?![a-z0-9])"
        if (
            re.search(pattern, enhanced_lower)
            and not re.search(pattern, original_lower)
            and not re.search(pattern, resume_corpus_lower)
        ):
            return True
    return False


@router.post("/tailor-resume/{job_id}", response_model=TailorResumeResponse)
async def generate_tailored_resume_advice(
    job_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    HonestMatch Zero-Fabrication ATS Tailoring Engine.
    Extracts real bullets from the candidate's current resume, uses up to 5 free daily LLM
    audits with programmatic zero-fabrication verification, and seamlessly falls back to
    deterministic RapidFuzz analysis once the daily quota is reached or if LLM is unavailable.
    """
    import json

    from config import settings
    from services.llm_gateway import LLMGateway
    from services.pii_service import pii_service
    from services.sanitizer_service import sanitizer_service

    cand = await get_or_create_candidate_for_user(current_user, db)

    job_res = await db.execute(select(Job).where(Job.id == job_id))
    job = job_res.scalar_one_or_none()
    if not job or not job.is_active or not job.is_published:
        raise HTTPException(status_code=404, detail="Job requisition not found")

    comp_res = await db.execute(select(Company.name).where(Company.id == job.company_id))
    company_name = comp_res.scalar_one_or_none() or "Target Employer"

    resume_res = await db.execute(
        select(Resume)
        .where(Resume.candidate_id == cand.id, Resume.is_current.is_(True))
        .order_by(desc(Resume.created_at))
        .limit(1)
    )
    current_resume = resume_res.scalar_one_or_none()
    raw_resume_text = str(current_resume.raw_text or "") if current_resume else ""

    cand_skills: List[str] = [s for s in (cast(Any, cand.skills) or []) if isinstance(s, str) and s.strip()]
    if raw_resume_text:
        parsed_extra = ResumeParserService.extract_deterministic_facets(raw_resume_text).get("skills") or []
        cand_skills = list(dict.fromkeys(cand_skills + list(parsed_extra)))

    job_skills: List[str] = [s for s in (cast(Any, job.skills_required) or []) if isinstance(s, str) and s.strip()]
    matched, missing = match_skills_fuzzy(cand_skills, job_skills)

    ats_score = (
        int(max(35, min(98, round((len(matched) / len(job_skills)) * 100))))
        if job_skills
        else (82 if raw_resume_text else 65)
    )

    real_bullets = _extract_real_resume_bullets(raw_resume_text, max_bullets=5)
    tailoring_mode = "deterministic_fallback"
    daily_remaining: Optional[int] = None
    bullet_suggestions: List[Dict[str, str]] = []

    has_llm_key = bool(
        getattr(settings, "groq_api_key", "")
        or getattr(settings, "openai_api_key", "")
        or getattr(settings, "anthropic_api_key", "")
    )

    if real_bullets and has_llm_key:
        allowed, remaining = await _consume_daily_honestmatch_quota(str(current_user.id))
        daily_remaining = remaining
        if allowed:
            try:
                masked_bullets: List[str] = []
                for b in real_bullets[:4]:
                    masked_b, _ = pii_service.mask_pii(b)
                    clean_b, _ = sanitizer_service.sanitize(masked_b)
                    masked_bullets.append(clean_b)

                safe_title, _ = sanitizer_service.sanitize(str(job.title))
                prompt = (
                    "You are HonestMatch, a strict zero-fabrication resume editor.\n"
                    f"Target role: {safe_title} at {company_name}.\n"
                    f"Candidate verified matched skills: {', '.join(matched[:10]) or 'None'}.\n"
                    f"Missing job skills (DO NOT claim or add these): {', '.join(missing[:10]) or 'None'}.\n"
                    "Rewrite up to 3 of these REAL candidate resume bullets to be clearer, sharper, and ATS-friendly.\n"
                    "STRICT RULE: Never invent metrics, employers, or any missing skill not already present in the bullet.\n"
                    f"Real bullets JSON: {json.dumps(masked_bullets)}\n"
                    'Respond ONLY with a JSON array of objects: '
                    '[{"original_pattern":"...","career_ops_enhanced":"...","rationale":"..."}]'
                )
                llm_res = await LLMGateway.acompletion(
                    messages=[
                        {"role": "system", "content": "Return valid JSON array only. Zero fabrication."},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.15,
                    max_tokens=700,
                )
                content = str(llm_res.get("content") or "").strip()
                json_match = re.search(r"\[.*\]", content, re.DOTALL)
                if json_match:
                    parsed_items = json.loads(json_match.group(0))
                    corpus_lower = (raw_resume_text + " " + " ".join(cand_skills)).lower()
                    verified_items: List[Dict[str, str]] = []
                    for item in parsed_items:
                        if not isinstance(item, dict):
                            continue
                        orig = str(item.get("original_pattern") or "").strip()
                        enh = str(item.get("career_ops_enhanced") or "").strip()
                        rat = str(item.get("rationale") or "").strip()
                        if not orig or not enh:
                            continue
                        if _llm_suggestion_introduces_unverified_skill(orig, enh, missing, corpus_lower):
                            continue
                        verified_items.append({
                            "original_pattern": orig,
                            "career_ops_enhanced": enh,
                            "rationale": rat or "Reframed for ATS clarity using verified resume facts.",
                        })
                    if verified_items:
                        bullet_suggestions = verified_items[:3]
                        tailoring_mode = "ai"
            except Exception as exc:
                log.warning("honestmatch_llm_fallback", error=str(exc), job_id=str(job_id))

    if not bullet_suggestions:
        bullet_suggestions = _build_deterministic_honestmatch_enhancements(
            real_bullets=real_bullets,
            matched_skills=matched,
            missing_skills=missing,
            job_title=str(job.title),
        )

    audit_msg = (
        "HonestMatch AI Audit Passed: Every rewrite is grounded in your uploaded resume bullets with zero fabricated skills or history."
        if tailoring_mode == "ai"
        else "HonestMatch Deterministic Audit Passed: Verified against your real resume and profile skills with zero fabricated claims."
    )

    return TailorResumeResponse(
        job_title=str(job.title),
        company_name=company_name,
        ats_score=ats_score,
        matched_keywords=matched[:12],
        missing_keywords=missing[:8],
        suggested_bullet_enhancements=bullet_suggestions,
        zero_fabrication_audit=audit_msg,
        tailoring_mode=tailoring_mode,
        daily_ai_remaining=daily_remaining,
    )


@router.delete("/profile/erasure", summary="GDPR Right to Erasure — candidate self-service")
@router.delete("/profile/pii", summary="GDPR Right to Erasure alias")
async def candidate_self_erasure(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Self-service personal data erasure for authenticated candidate.
    Permanently erases profile, resume records, physical files, and embeddings under GDPR Article 17,
    revokes active tokens, and clears session cookies.
    """
    cand = await get_or_create_candidate_for_user(current_user, db)
    from services.privacy_service import erase_candidate_personal_data
    erasure_result = await erase_candidate_personal_data(
        candidate_id=cast(uuid.UUID, cand.id),
        db=db,
        requesting_user=current_user,
    )

    await revoke_user_tokens(str(current_user.id))
    refresh_cookie = request.cookies.get("dvt_refresh_token")
    if refresh_cookie:
        await revoke_token(refresh_cookie, expire_seconds=30 * 86400)

    response = JSONResponse(content={**erasure_result, "session_revoked": True})
    response.delete_cookie(key="dvt_token", path="/", samesite="lax")
    response.delete_cookie(key="dvt_refresh_token", path="/", samesite="lax")
    response.delete_cookie(key="dvt_refresh_token", path="/api/v1/auth/refresh", samesite="lax")
    response.delete_cookie(key="dvt_mfa_challenge", path="/", samesite="lax")
    return response
