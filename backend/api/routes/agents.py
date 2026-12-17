"""
DVT Talent AI — Agents API
Manual triggers for each autonomous agent
"""
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from api.middleware.rate_limit import enforce_endpoint_rate_limit, is_load_test_bypass_allowed
from api.routes.auth import User, get_current_user
from db.models import (
    AgentTask,
    AgentTaskStatus,
    Candidate,
    CandidateStatus,
    Job,
    JobCandidate,
    UserRole,
    get_db,
)
from services.llm_guardrail_service import guardrail_service
from services.sanitizer_service import sanitizer_service
from services.validation_service import validation_service

router = APIRouter()
_BACKGROUND_SWARM_TASKS: set[Any] = set()


def _sanitize_input(value: Any) -> Any:
    """Recursively sanitizes user-supplied free-text values against prompt injection."""
    if isinstance(value, str):
        cleaned, _ = sanitizer_service.sanitize(value)
        return cleaned
    if isinstance(value, list):
        return [_sanitize_input(item) for item in value]
    if isinstance(value, dict):
        return {k: _sanitize_input(v) for k, v in value.items()}
    return value


async def _enforce_agent_rate_limit(request: Request, current_user: User) -> uuid.UUID:
    tenant_uuid = _require_agent_access(current_user)
    await enforce_endpoint_rate_limit(
        request,
        scope="agent_trigger_tenant",
        identifier=str(tenant_uuid),
        limit=10,
        window_seconds=60,
        detail="AI agent execution rate limit exceeded (max 10 runs per minute per workspace).",
    )
    if not is_load_test_bypass_allowed(request):
        allowed, reason = await guardrail_service.check_rate_limit(tenant_id=str(tenant_uuid), provider="groq")
        if not allowed:
            raise HTTPException(status_code=429, detail=reason or "LLM provider rate limit exceeded.")
    return tenant_uuid


def _require_agent_access(current_user: User) -> uuid.UUID:
    """Enforce workspace recruiter/manager/admin role and valid tenant scope."""
    if current_user.role not in (UserRole.RECRUITER, UserRole.ADMIN, UserRole.MANAGER) or not current_user.tenant_id:
        raise HTTPException(status_code=403, detail="Workspace recruiter or administrative permissions required.")
    return current_user.tenant_id


class SwarmTriggerSchema(BaseModel):
    industry: str
    location: str
    sectors: Optional[List[str]] = None


class AgentTrigger(BaseModel):
    agent: str
    params: Dict[str, Any]


class PipelineTrigger(BaseModel):
    industry: str = "technology"
    location: str = "United States"
    job_id: Optional[uuid.UUID] = None
    send_emails: bool = False
    mock_mode: bool = False
    sources: Optional[List[str]] = None
    require_uploaded_resume: bool = False
    enable_screening: bool = False
    enabled_stages: Optional[List[str]] = ["sourcing", "critic"]


async def _resolve_tenant_job_id(
    db: AsyncSession,
    tenant_uuid: uuid.UUID,
    raw_job_id: Any,
) -> Optional[str]:
    """Resolves a job_id strictly scoped to tenant_uuid, returning None if absent or unauthorized."""
    if not raw_job_id:
        return None
    try:
        job_uuid = uuid.UUID(str(raw_job_id))
    except (ValueError, TypeError):
        return None
    from sqlalchemy import select
    job_row = (
        await db.execute(select(Job.id).where(Job.id == job_uuid, Job.tenant_id == tenant_uuid))
    ).scalar_one_or_none()
    return str(job_row) if job_row else None


class FastSourcingRequest(BaseModel):
    query: str
    location: Optional[str] = "Remote"
    limit: int = 5
    sources: Optional[List[str]] = None
    require_uploaded_resume: bool = False


VALID_AGENTS = [
    "discovery",
    "sourcing",
    "outreach",
    "analytics",
    "screening",
]


@router.post("/trigger")
async def trigger_agent(
    trigger: AgentTrigger,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Manually trigger an AI agent"""
    tenant_uuid = await _enforce_agent_rate_limit(request, current_user)
    if trigger.agent not in VALID_AGENTS:
        raise HTTPException(status_code=400, detail=f"Unknown agent. Valid: {VALID_AGENTS}")

    safe_params = _sanitize_input(trigger.params or {})
    from workers.tasks import run_agent_task, safe_dispatch_task
    dispatched = safe_dispatch_task(run_agent_task, trigger.agent, safe_params, tenant_id=str(tenant_uuid))
    task_id = dispatched.id if dispatched else f"local-{uuid.uuid4().hex[:12]}"

    # Log to DB
    agent_task = AgentTask(
        tenant_id=tenant_uuid,
        agent_name=trigger.agent,
        task_type="manual_trigger",
        status=AgentTaskStatus.PENDING,
        input_data=safe_params,
        celery_task_id=task_id,
        user_id=current_user.id,
    )
    db.add(agent_task)
    await db.commit()

    return {
        "message": f"Agent '{trigger.agent}' triggered",
        "celery_task_id": task_id,
        "agent_task_id": str(agent_task.id),
    }


@router.post("/trigger-dag")
@router.get("/trigger-dag")
async def trigger_dag(
    request: Request,
    background_tasks: BackgroundTasks,
    industry: str = "AI",
    location: str = "SF",
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    tenant_uuid = await _enforce_agent_rate_limit(request, current_user)
    safe_industry = _sanitize_input(industry)
    safe_location = _sanitize_input(location)
    from agents.orchestrator import AgentOrchestrator
    orchestrator = AgentOrchestrator(tenant_id=str(tenant_uuid))
    if background_tasks:
        background_tasks.add_task(orchestrator.run_full_swarm, industry=safe_industry, location=safe_location)
    return {"status": "initiated", "industry": safe_industry, "location": safe_location}


@router.post("/swarm/run")
async def run_swarm_pipeline(
    config: PipelineTrigger,
    request: Request,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    tenant_uuid = await _enforce_agent_rate_limit(request, current_user)
    safe_industry = _sanitize_input(config.industry)
    safe_location = _sanitize_input(config.location)
    print(f"🚀 [SWARM TRACE] Received initiation request for industry: {safe_industry}")
    """Trigger the unified swarm pipeline via native background tasks (No Celery required)"""
    from agents.orchestrator import AgentOrchestrator
    from db.models import AsyncSessionLocal

    safe_job_id = await _resolve_tenant_job_id(db, tenant_uuid, config.job_id)
    safe_input_data = config.model_dump(mode="json")
    safe_input_data["industry"] = safe_industry
    safe_input_data["location"] = safe_location
    safe_input_data["job_id"] = safe_job_id

    from services.billing_service import (
        charge_ai_credits_or_402,
        compute_swarm_credit_cost,
        refund_credits,
    )

    credits_charged = 0
    if not config.mock_mode:
        swarm_cost = compute_swarm_credit_cost(config.enabled_stages)
        credits_charged = await charge_ai_credits_or_402(
            str(tenant_uuid),
            amount=swarm_cost,
            description=f"AI Swarm Run ({len(config.enabled_stages or []) or 2} stages)",
        )

    agent_task = AgentTask(
        tenant_id=tenant_uuid,
        agent_name="swarm",
        task_type="full_pipeline",
        status=AgentTaskStatus.RUNNING,
        input_data=safe_input_data,
        started_at=datetime.now(timezone.utc),
        user_id=current_user.id,
    )
    db.add(agent_task)
    await db.commit()
    await db.refresh(agent_task)
    task_id = agent_task.id

    async def _run_and_persist():
        orchestrator = AgentOrchestrator(tenant_id=str(tenant_uuid), job_id=safe_job_id)
        try:
            res = await orchestrator.run_full_swarm(
                industry=safe_industry,
                location=safe_location,
                enable_screening=config.enable_screening,
                mock_mode=config.mock_mode,
                sources=config.sources,
                require_uploaded_resume=config.require_uploaded_resume,
                enabled_stages=config.enabled_stages,
                task_id=str(task_id),
            )
        except Exception as run_exc:
            res = {"error": str(run_exc)}

        if res.get("error") and credits_charged > 0:
            await refund_credits(
                str(tenant_uuid),
                amount=credits_charged,
                description=f"Auto-refund: Swarm task {task_id} failed",
            )

        async with AsyncSessionLocal() as session:
            t_row = await session.get(AgentTask, task_id)
            if t_row:
                setattr(t_row, "output_data", res)
                setattr(t_row, "completed_at", datetime.now(timezone.utc))
                if res.get("error"):
                    setattr(t_row, "status", AgentTaskStatus.FAILED)
                    setattr(t_row, "error_message", str(res["error"]))
                else:
                    setattr(t_row, "status", AgentTaskStatus.COMPLETED)
                await session.commit()

    from workers.tasks import (
        is_celery_broker_available,
        run_full_autonomous_pipeline,
        safe_dispatch_task,
    )

    if is_celery_broker_available():
        dispatched = safe_dispatch_task(
            run_full_autonomous_pipeline,
            industry=safe_industry,
            location=safe_location,
            send_emails=config.send_emails,
            mock_mode=config.mock_mode,
            tenant_id=str(tenant_uuid),
            enable_screening=config.enable_screening,
            enabled_stages=config.enabled_stages,
            sources=config.sources,
            require_uploaded_resume=config.require_uploaded_resume,
            task_id=str(task_id),
            job_id=safe_job_id,
        )
        if dispatched:
            agent_task.celery_task_id = dispatched.id
            await db.commit()
            return {
                "message": "Unified swarm protocol queued via Celery",
                "status": "active",
                "task_id": str(task_id),
                "celery_task_id": dispatched.id,
                "mock": config.mock_mode,
            }

    background_tasks.add_task(_run_and_persist)

    return {
        "message": "Unified swarm protocol initiated",
        "status": "active",
        "task_id": str(task_id),
        "mock": config.mock_mode,
    }


@router.post("/swarm/{task_id}/resume")
async def resume_swarm_pipeline(
    task_id: uuid.UUID,
    request: Request,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Resume a failed or interrupted swarm AgentTask from its last saved checkpoint."""
    tenant_uuid = await _enforce_agent_rate_limit(request, current_user)
    task = await db.get(AgentTask, task_id)
    if not task or task.tenant_id != tenant_uuid:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.status in (AgentTaskStatus.COMPLETED, AgentTaskStatus.RUNNING):
        raise HTTPException(
            status_code=400,
            detail=f"Cannot resume task in status '{getattr(task.status, 'value', str(task.status))}'.",
        )

    input_data = task.input_data if isinstance(task.input_data, dict) else {}
    output_data = task.output_data if isinstance(task.output_data, dict) else {}
    saved_stages = output_data.get("stages") if isinstance(output_data.get("stages"), dict) else {}

    safe_industry = _sanitize_input(str(input_data.get("industry") or "technology"))
    safe_location = _sanitize_input(str(input_data.get("location") or "United States"))
    mock_mode = bool(input_data.get("mock_mode", False))
    sources = input_data.get("sources")
    require_uploaded_resume = bool(input_data.get("require_uploaded_resume", False))
    enable_screening = bool(input_data.get("enable_screening", False))
    enabled_stages = input_data.get("enabled_stages")

    setattr(task, "status", AgentTaskStatus.RUNNING)
    setattr(task, "error_message", None)
    setattr(task, "completed_at", None)
    setattr(task, "retries", int(task.retries or 0) + 1)
    await db.commit()

    from agents.orchestrator import AgentOrchestrator
    from db.models import AsyncSessionLocal
    from workers.tasks import (
        is_celery_broker_available,
        run_full_autonomous_pipeline,
        safe_dispatch_task,
    )

    resumed_job_id = await _resolve_tenant_job_id(db, tenant_uuid, input_data.get("job_id"))
    if is_celery_broker_available():
        dispatched = safe_dispatch_task(
            run_full_autonomous_pipeline,
            industry=safe_industry,
            location=safe_location,
            send_emails=bool(input_data.get("send_emails", False)),
            mock_mode=mock_mode,
            tenant_id=str(tenant_uuid),
            enable_screening=enable_screening,
            enabled_stages=enabled_stages,
            sources=sources,
            require_uploaded_resume=require_uploaded_resume,
            task_id=str(task_id),
            resume_from_stages=saved_stages,
            job_id=resumed_job_id,
        )
        if dispatched:
            task.celery_task_id = dispatched.id
            await db.commit()
            return {
                "message": "Swarm pipeline resumed via Celery",
                "status": "active",
                "task_id": str(task_id),
                "resumed_from_checkpoint": task.current_checkpoint,
            }

    async def _resume_and_persist():
        orchestrator = AgentOrchestrator(tenant_id=str(tenant_uuid), job_id=resumed_job_id)
        res = await orchestrator.run_full_swarm(
            industry=safe_industry,
            location=safe_location,
            enable_screening=enable_screening,
            mock_mode=mock_mode,
            sources=sources,
            require_uploaded_resume=require_uploaded_resume,
            enabled_stages=enabled_stages,
            task_id=str(task_id),
            resume_from_stages=saved_stages,
        )
        async with AsyncSessionLocal() as session:
            t_row = await session.get(AgentTask, task_id)
            if t_row:
                setattr(t_row, "output_data", res)
                setattr(t_row, "completed_at", datetime.now(timezone.utc))
                if res.get("error"):
                    setattr(t_row, "status", AgentTaskStatus.FAILED)
                    setattr(t_row, "error_message", str(res["error"]))
                else:
                    setattr(t_row, "status", AgentTaskStatus.COMPLETED)
                await session.commit()

    background_tasks.add_task(_resume_and_persist)
    return {
        "message": "Swarm pipeline resumed from checkpoint",
        "status": "active",
        "task_id": str(task_id),
        "resumed_from_checkpoint": task.current_checkpoint,
    }


@router.post("/sourcing/fast")
async def fast_sourcing(
    req: FastSourcingRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
):
    """Sub-second hybrid vector + multi-keyword candidate sourcing scoped strictly to caller's tenant."""
    tenant_uuid = _require_agent_access(current_user)
    safe_query = _sanitize_input(req.query)
    safe_location = _sanitize_input(req.location or "")
    from agents.sourcing_pydantic import fast_hybrid_candidate_search, prefetch_all_sourcing_signals

    keywords = f"{safe_query} {safe_location}".strip()
    candidates = await fast_hybrid_candidate_search(
        tenant_id=str(tenant_uuid),
        keywords=keywords,
        limit=min(max(1, req.limit), 25),
    )
    board_signals: Optional[str] = None
    if req.sources and any(s in {"monster", "dice", "web"} for s in req.sources):
        from services.billing_service import CREDIT_COSTS, charge_ai_credits_or_402, refund_credits

        charged_sourcing = await charge_ai_credits_or_402(
            str(tenant_uuid),
            amount=CREDIT_COSTS["sourcing"],
            description="External Sourcing Lab Search",
            require_serper="web" in (req.sources or []),
        )
        import httpx

        from agents.pydantic_config import build_tenant_agent_deps

        try:
            async with httpx.AsyncClient() as client:
                deps = await build_tenant_agent_deps(client, str(tenant_uuid))
                board_signals = await prefetch_all_sourcing_signals(
                    deps,
                    keywords,
                    sources=req.sources,
                    require_uploaded_resume=req.require_uploaded_resume,
                )
        except Exception:
            if charged_sourcing > 0:
                await refund_credits(str(tenant_uuid), charged_sourcing, "Auto-refund: External sourcing failed")
            raise

    return {
        "status": "completed",
        "candidates": candidates,
        "count": len(candidates),
        "sources": req.sources or ["internal"],
        "board_signals": board_signals,
    }


@router.post("/swarm/phase")
async def run_swarm_phase(
    phase: str,
    request: Request,
    mode: str = "copilot",
    params: Optional[Dict[str, Any]] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Trigger a specific phase of the swarm (discovery, sourcing, outreach)"""
    tenant_uuid = await _enforce_agent_rate_limit(request, current_user)
    if phase not in ["discovery", "sourcing", "outreach"]:
        raise HTTPException(status_code=400, detail="Invalid phase")

    from services.billing_service import CREDIT_COSTS, charge_ai_credits_or_402

    phase_cost = CREDIT_COSTS.get(phase, 3)
    await charge_ai_credits_or_402(
        str(tenant_uuid),
        amount=phase_cost,
        description=f"AI Swarm Phase: {phase}",
    )

    safe_params = _sanitize_input(params or {})
    safe_job_id = await _resolve_tenant_job_id(db, tenant_uuid, safe_params.get("job_id"))
    if safe_job_id:
        safe_params["job_id"] = safe_job_id
    else:
        safe_params.pop("job_id", None)

    from agents.orchestrator import AgentOrchestrator
    orchestrator = AgentOrchestrator(tenant_id=str(tenant_uuid), job_id=safe_job_id)
    
    import asyncio
    task = asyncio.create_task(orchestrator.run_swarm_phase(phase, mode=mode, **safe_params))
    _BACKGROUND_SWARM_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_SWARM_TASKS.discard)

    fast_candidates: List[Dict[str, Any]] = []
    if phase == "sourcing":
        from sqlalchemy import select

        from agents.sourcing_pydantic import fast_hybrid_candidate_search
        query_str = safe_params.get("job_description") or safe_params.get("approved_jd") or ""
        fast_candidates = await fast_hybrid_candidate_search(str(tenant_uuid), query_str, limit=5)
        for fc in fast_candidates:
            fc["has_verified_email"] = not validation_service.is_placeholder_email(str(fc.get("email") or ""))
        if safe_job_id and fast_candidates:
            job_uuid_obj = uuid.UUID(safe_job_id)
            for fc in fast_candidates:
                raw_cid = fc.get("id")
                try:
                    cand_uuid = uuid.UUID(str(raw_cid))
                except (ValueError, TypeError):
                    continue
                cand_exists = (
                    await db.execute(
                        select(Candidate.id).where(Candidate.id == cand_uuid, Candidate.tenant_id == tenant_uuid)
                    )
                ).scalar_one_or_none()
                if not cand_exists:
                    continue
                existing_jc = (
                    await db.execute(
                        select(JobCandidate).where(
                            JobCandidate.job_id == job_uuid_obj,
                            JobCandidate.candidate_id == cand_uuid,
                        )
                    )
                ).scalar_one_or_none()
                score_num = float(fc.get("score") or fc.get("match_score") or 85.0)
                if existing_jc is None:
                    db.add(
                        JobCandidate(
                            tenant_id=tenant_uuid,
                            job_id=job_uuid_obj,
                            candidate_id=cand_uuid,
                            match_score=score_num,
                            status=CandidateStatus.SOURCED,
                            ai_reasoning=str(fc.get("ai_summary") or fc.get("reasoning") or f"Matched for {query_str[:120]}"),
                        )
                    )
            await db.commit()
    
    return {
        "status": "initiated",
        "phase": phase,
        "mode": mode,
        "candidates": fast_candidates,
        "message": f"Swarm {phase} sequence started in {mode} mode."
    }


@router.get("/tasks")
async def list_agent_tasks(
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List recent agent task executions scoped strictly to the caller's tenant"""
    tenant_uuid = _require_agent_access(current_user)
    from sqlalchemy import desc, select
    result = await db.execute(
        select(AgentTask)
        .where(AgentTask.tenant_id == tenant_uuid)
        .order_by(desc(AgentTask.created_at))
        .limit(min(max(1, limit), 100))
    )
    tasks = result.scalars().all()
    return {
        "tasks": [
            {
                "id": str(t.id),
                "agent_name": t.agent_name,
                "task_type": t.task_type,
                "status": getattr(t.status, "value", str(t.status)),
                "started_at": t.started_at,
                "completed_at": t.completed_at,
                "error": t.error_message,
                "created_at": t.created_at,
            }
            for t in tasks
        ]
    }


@router.get("/status/{task_id}")
async def get_task_status(
    task_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get the status of a specific agent task scoped strictly to the caller's tenant"""
    tenant_uuid = _require_agent_access(current_user)
    task = await db.get(AgentTask, task_id)
    if not task or task.tenant_id != tenant_uuid:
        raise HTTPException(status_code=404, detail="Task not found")

    return {
        "id": str(task.id),
        "agent_name": task.agent_name,
        "task_type": task.task_type,
        "status": getattr(task.status, "value", str(task.status)),
        "pipeline_mode": task.pipeline_mode,
        "current_checkpoint": task.current_checkpoint,
        "started_at": task.started_at,
        "completed_at": task.completed_at,
        "error": task.error_message,
        "output_data": task.output_data,
        "created_at": task.created_at,
    }


class ScreeningGenerateRequest(BaseModel):
    job_description: str
    role_title: Optional[str] = None
    job_id: Optional[str] = None

@router.post("/screening/generate", summary="Generate structured interview screening guide with answers from a JD")
async def generate_screening_questions(
    req: ScreeningGenerateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    tenant_uuid = await _enforce_agent_rate_limit(request, current_user)
    safe_jd = _sanitize_input(req.job_description)
    safe_role_title = _sanitize_input(req.role_title) if req.role_title is not None else None
    skills_required: Optional[List[str]] = None
    safe_requirements: Optional[str] = None

    if req.job_id:
        try:
            job_uuid = uuid.UUID(req.job_id)
        except ValueError:
            job_uuid = None
        if job_uuid is not None:
            from sqlalchemy import select

            from db.models import Job

            job_res = await db.execute(
                select(Job).where(Job.id == job_uuid, Job.tenant_id == tenant_uuid)
            )
            job = job_res.scalar_one_or_none()
            if job is not None:
                if not safe_role_title and job.title:
                    safe_role_title = _sanitize_input(str(job.title))
                if not safe_jd.strip() and job.description:
                    safe_jd = _sanitize_input(str(job.description))
                if job.skills_required:
                    skills_required = [str(s) for s in job.skills_required if str(s).strip()]
                if job.requirements:
                    safe_requirements = _sanitize_input(str(job.requirements))

    if not safe_jd or not safe_jd.strip():
        raise HTTPException(status_code=400, detail="Job description cannot be empty.")

    from services.billing_service import CREDIT_COSTS, charge_ai_credits_or_402, refund_credits

    charged_screening = await charge_ai_credits_or_402(
        str(tenant_uuid),
        amount=CREDIT_COSTS["screening"],
        description="AI Screening Guide Generation",
    )

    import httpx

    from agents.pydantic_config import AgentDeps
    from agents.screening_pydantic import generate_screening_guide

    try:
        async with httpx.AsyncClient() as client:
            deps = AgentDeps(http_client=client, tenant_id=str(tenant_uuid))
            plan = await generate_screening_guide(
                job_description=safe_jd,
                role_title=safe_role_title,
                tenant_id=str(tenant_uuid),
                deps=deps,
                skills_required=skills_required,
                requirements=safe_requirements,
            )
            return plan.model_dump()
    except Exception:
        if charged_screening > 0:
            await refund_credits(
                str(tenant_uuid),
                amount=charged_screening,
                description="Auto-refund: Screening guide generation failed",
            )
        raise
