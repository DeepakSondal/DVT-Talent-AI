"""
DVT Talent AI — Jobs API  (FIXED [H-01]: was 7-line stub)
"""
import io
import zipfile
from datetime import datetime
from typing import List, Optional
from uuid import UUID

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from pydantic import BaseModel
from sqlalchemy import and_, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.middleware.rate_limit import enforce_endpoint_rate_limit, get_real_client_ip
from api.routes.auth import User, get_current_user
from api.routes.candidate_portal import CareerOpsDimensions, compute_career_ops_score
from db.models import Candidate, Company, Job, Tenant, UserRole, get_db
from services.resume_parser import ResumeParserService

router = APIRouter()


def _require_jobs_access(current_user: User, write: bool = False) -> None:
    if not current_user.tenant_id or current_user.role == UserRole.CANDIDATE:
        raise HTTPException(status_code=403, detail="Workspace permissions required to access job requisitions.")
    if write and current_user.role not in (UserRole.RECRUITER, UserRole.ADMIN, UserRole.MANAGER):
        raise HTTPException(status_code=403, detail="Recruiter, manager, or admin permissions required to modify jobs.")

class JobCreate(BaseModel):
    company_id: Optional[UUID] = None
    title: str
    description: Optional[str] = None
    requirements: Optional[str] = None
    location: Optional[str] = None
    remote: bool = False
    salary_min: Optional[int] = None
    salary_max: Optional[int] = None
    skills_required: Optional[List[str]] = []
    experience_years: Optional[int] = None
    job_type: Optional[str] = "full-time"
    source_url: Optional[str] = None

class JobOut(BaseModel):
    id: UUID
    company_id: Optional[UUID]
    title: str
    description: Optional[str]
    location: Optional[str]
    remote: bool
    salary_min: Optional[int]
    salary_max: Optional[int]
    skills_required: Optional[List[str]]
    experience_years: Optional[int]
    job_type: Optional[str]
    source_url: Optional[str]
    is_active: bool
    created_at: datetime

    class Config:
        from_attributes = True

@router.get("")
async def list_jobs(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    company_id: Optional[UUID] = None,
    search: Optional[str] = None,
    remote: Optional[bool] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_jobs_access(current_user, write=False)
    query = select(Job).where(and_(Job.tenant_id == current_user.tenant_id, Job.is_active.is_(True)))
    count_q = select(func.count(Job.id)).where(and_(Job.tenant_id == current_user.tenant_id, Job.is_active.is_(True)))
    if company_id:
        query = query.where(Job.company_id == company_id)
        count_q = count_q.where(Job.company_id == company_id)
    if search:
        query = query.where(Job.title.ilike(f"%{search}%"))
        count_q = count_q.where(Job.title.ilike(f"%{search}%"))
    if remote is not None:
        query = query.where(Job.remote == remote)
        count_q = count_q.where(Job.remote == remote)
    total = (await db.execute(count_q)).scalar() or 0
    query = query.order_by(desc(Job.created_at)).offset((page - 1) * page_size).limit(page_size)
    items = (await db.execute(query)).scalars().all()
    return {"items": [JobOut.model_validate(i) for i in items], "total": total, "page": page, "page_size": page_size}

@router.post("", status_code=201)
async def create_job(
    data: JobCreate,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_jobs_access(current_user, write=True)
    if data.company_id:
        comp_res = await db.execute(
            select(Company).where(Company.id == data.company_id, Company.tenant_id == current_user.tenant_id)
        )
        if not comp_res.scalar_one_or_none():
            raise HTTPException(status_code=404, detail="Company not found in your workspace")

    job = Job(**data.model_dump(exclude_none=True), tenant_id=current_user.tenant_id)
    db.add(job)
    await db.commit()
    await db.refresh(job)
    # Trigger candidate sourcing in background
    if data.skills_required:
        background_tasks.add_task(
            _source_candidates_bg,
            str(job.id),
            data.skills_required,
            data.location,
            str(current_user.tenant_id),
        )
    return JobOut.model_validate(job)

class PublicJobOut(BaseModel):
    id: UUID
    title: str
    company_name: str
    description: Optional[str] = None
    requirements: Optional[str] = None
    location: Optional[str] = None
    remote: bool = False
    salary_min: Optional[int] = None
    salary_max: Optional[int] = None
    skills_required: List[str] = []
    experience_years: Optional[int] = None
    job_type: Optional[str] = "full-time"
    created_at: datetime


class PublicFitPreviewOut(BaseModel):
    job_id: UUID
    job_title: str
    company_name: str
    parsed_skills: List[str] = []
    experience_years: int = 0
    scoring: CareerOpsDimensions
    stateless_notice: str = "Instant Fit Check ran in memory. Your resume was not stored."


_PREVIEW_MAX_BYTES = 2 * 1024 * 1024  # 2 MB cap for unauthenticated preview
_PREVIEW_ALLOWED_EXTS = {".pdf", ".docx", ".txt", ".rtf"}
_PREVIEW_MAX_ZIP_UNCOMPRESSED = 15 * 1024 * 1024  # 15 MB zip-bomb cap


def _validate_preview_upload(filename: str, content_bytes: bytes) -> str:
    """Validate extension, magic bytes, and zip-bomb bounds for stateless Instant Fit Check."""
    clean_name = (filename or "").strip()
    ext = ("." + clean_name.rsplit(".", 1)[-1].lower()) if "." in clean_name else ""
    if ext not in _PREVIEW_ALLOWED_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file format '{ext or 'unknown'}'. Upload a PDF, DOCX, TXT, or RTF file.",
        )
    if not content_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if content_bytes.startswith((b"MZ", b"\x7fELF", b"#!")):
        raise HTTPException(status_code=400, detail="Executable files are not permitted.")
    if ext == ".pdf" and not content_bytes.lstrip()[:5].startswith(b"%PDF-"):
        raise HTTPException(status_code=400, detail="Invalid PDF file header.")
    if ext == ".docx":
        if not content_bytes.startswith(b"PK\x03\x04"):
            raise HTTPException(status_code=400, detail="Invalid DOCX archive header.")
        try:
            with zipfile.ZipFile(io.BytesIO(content_bytes)) as zf:
                infos = zf.infolist()
                if len(infos) > 500:
                    raise HTTPException(status_code=400, detail="DOCX archive contains too many entries.")
                total_uncompressed = sum(max(0, info.file_size) for info in infos)
                if total_uncompressed > _PREVIEW_MAX_ZIP_UNCOMPRESSED:
                    raise HTTPException(status_code=400, detail="DOCX archive exceeds safe extraction size.")
        except zipfile.BadZipFile as exc:
            raise HTTPException(status_code=400, detail="Corrupted DOCX file.") from exc
    if ext in {".txt", ".rtf"} and b"\x00" in content_bytes[:4096]:
        raise HTTPException(status_code=400, detail="Binary content is not allowed in text files.")
    return clean_name


@router.get("/public/{job_id}", response_model=PublicJobOut)
async def get_public_job(job_id: UUID, db: AsyncSession = Depends(get_db)):
    """Unauthenticated public job view for shareable apply links (/jobs/[id]). Exposes zero private tenant PII."""
    row = (
        await db.execute(
            select(Job, Company.name, Tenant.name)
            .outerjoin(Company, Job.company_id == Company.id)
            .outerjoin(Tenant, Job.tenant_id == Tenant.id)
            .where(Job.id == job_id, Job.is_active.is_(True), Job.is_published.is_(True))
        )
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="Job posting not found or no longer active")

    job, company_name, tenant_name = row[0], row[1], row[2]
    return PublicJobOut(
        id=job.id,
        title=job.title,
        company_name=str(company_name or tenant_name or "Hiring Organization"),
        description=job.description,
        requirements=job.requirements,
        location=job.location,
        remote=bool(job.remote),
        salary_min=job.salary_min,
        salary_max=job.salary_max,
        skills_required=list(job.skills_required or []),
        experience_years=job.experience_years,
        job_type=job.job_type or "full-time",
        created_at=job.created_at,
    )


@router.post("/public/{job_id}/preview-fit", response_model=PublicFitPreviewOut)
async def preview_public_job_fit(
    job_id: UUID,
    request: Request,
    file: Optional[UploadFile] = File(None),
    resume_text: Optional[str] = Form(None),
    skills: Optional[str] = Form(None),
    title: Optional[str] = Form(None),
    experience_years: Optional[int] = Form(None),
    db: AsyncSession = Depends(get_db),
):
    """
    Stateless Instant Fit Check for unauthenticated candidates on /jobs/[id].
    Parses PDF/DOCX/text strictly in memory (zero disk/R2/DB writes, $0 LLM cost)
    and returns the deterministic 5-Dimension Career-Ops score + Ghost-Job Risk.
    """
    await enforce_endpoint_rate_limit(
        request,
        scope="public_instant_fit_preview",
        identifier=get_real_client_ip(request),
        limit=10,
        window_seconds=60,
        detail="Instant Fit Check rate limit exceeded. Please wait a minute.",
    )

    row = (
        await db.execute(
            select(Job, Company.name, Tenant.name)
            .outerjoin(Company, Job.company_id == Company.id)
            .outerjoin(Tenant, Job.tenant_id == Tenant.id)
            .where(Job.id == job_id, Job.is_active.is_(True), Job.is_published.is_(True))
        )
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="Job posting not found or no longer active")

    job, company_name_val, tenant_name_val = row[0], row[1], row[2]
    company_name = str(company_name_val or tenant_name_val or "Hiring Organization")

    extracted_skills: List[str] = []
    inferred_years = 0
    inferred_title = (title or "").strip()

    if file is not None and (file.filename or "").strip():
        content_bytes = await file.read(_PREVIEW_MAX_BYTES + 1)
        if len(content_bytes) > _PREVIEW_MAX_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Resume preview file exceeds the 2 MB limit.",
            )
        safe_name = _validate_preview_upload(file.filename or "", content_bytes)
        raw_file_text = ResumeParserService.extract_text(content_bytes, safe_name)
        parsed = ResumeParserService.parse_structured_resume(raw_file_text, safe_name)
        extracted_skills.extend(parsed.get("skills") or [])
        inferred_years = max(inferred_years, int(parsed.get("experience_years") or 0))
        if not inferred_title and parsed.get("current_title"):
            inferred_title = str(parsed["current_title"])

    clean_resume_text = (resume_text or "").strip()[:25000]
    if clean_resume_text:
        parsed_text = ResumeParserService.parse_structured_resume(clean_resume_text, "pasted_resume.txt")
        extracted_skills.extend(parsed_text.get("skills") or [])
        inferred_years = max(inferred_years, int(parsed_text.get("experience_years") or 0))
        if not inferred_title and parsed_text.get("current_title"):
            inferred_title = str(parsed_text["current_title"])

    if skills:
        manual_skills = [s.strip() for s in skills.replace("\n", ",").split(",") if s.strip()][:40]
        extracted_skills.extend(manual_skills)

    if experience_years is not None and experience_years >= 0:
        inferred_years = min(50, int(experience_years))

    deduped_skills = list(dict.fromkeys(s.strip() for s in extracted_skills if isinstance(s, str) and s.strip()))
    if not deduped_skills and not clean_resume_text and (file is None or not (file.filename or "").strip()):
        raise HTTPException(
            status_code=400,
            detail="Upload a resume file or enter your skills/resume text to run Instant Fit Check.",
        )

    pseudo_candidate = Candidate(
        email="preview@instant-fit.local",
        first_name="Instant",
        last_name="Preview",
        skills=deduped_skills,
        experience_years=inferred_years,
        title=inferred_title or None,
        expected_salary=0,
    )
    scoring = compute_career_ops_score(pseudo_candidate, job, company_name)

    return PublicFitPreviewOut(
        job_id=job.id,
        job_title=str(job.title),
        company_name=company_name,
        parsed_skills=deduped_skills[:30],
        experience_years=inferred_years,
        scoring=scoring,
    )


@router.get("/{job_id}")
async def get_job(job_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    _require_jobs_access(current_user, write=False)
    result = await db.execute(select(Job).where(Job.id == job_id, Job.tenant_id == current_user.tenant_id))
    job = result.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return JobOut.model_validate(job)

@router.patch("/{job_id}/deactivate", status_code=200)
async def deactivate_job(job_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    _require_jobs_access(current_user, write=True)
    result = await db.execute(select(Job).where(Job.id == job_id, Job.tenant_id == current_user.tenant_id))
    job = result.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    setattr(job, "is_active", False)
    await db.commit()
    return {"message": "Job deactivated"}

async def _source_candidates_bg(job_id: str, skills: list, location: Optional[str], tenant_id: str):
    if not tenant_id or tenant_id.strip().lower() == "default":
        raise ValueError("A valid UUID tenant_id is required")
    UUID(tenant_id)
    try:
        from workers.tasks import safe_dispatch_task, source_candidates_for_job
        safe_dispatch_task(source_candidates_for_job, job_id, skills, location, tenant_id)
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"Could not enqueue source_candidates_for_job task: {e}")
