"""
DVT Talent AI — Unified Agent Orchestrator
Coordinates the 7-agent Pydantic AI recruitment swarm across discovery, sourcing,
anti-bias critic auditing, outreach generation, analytics, and screening.
"""
import sys

if __name__.startswith("backend.agents."):
    sys.modules[__name__.replace("backend.agents.", "agents.")] = sys.modules[__name__]
elif __name__.startswith("agents."):
    sys.modules["backend." + __name__] = sys.modules[__name__]

import asyncio
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx
import structlog

try:
    from backend.config import settings
except ImportError:
    from config import settings  # pyrefly: ignore[missing-import]  # type: ignore

from .analytics_pydantic import analytics_agent
from .critic_pydantic import critic_agent
from .discovery_pydantic import discovery_agent
from .outreach_pydantic import outreach_agent
from .pydantic_config import AgentDeps, get_pydantic_model
from .screening_pydantic import screening_agent
from .sourcing_pydantic import prefetch_all_sourcing_signals, sourcing_agent

try:
    from backend.services.llm_guardrail_service import guardrail_service
    from backend.services.notification_service import notification_service
    from backend.services.sanitizer_service import sanitizer_service
except ImportError:
    from services.llm_guardrail_service import guardrail_service  # pyrefly: ignore[missing-import]  # type: ignore
    from services.notification_service import notification_service  # pyrefly: ignore[missing-import]  # type: ignore
    from services.sanitizer_service import sanitizer_service  # pyrefly: ignore[missing-import]  # type: ignore


log = structlog.get_logger(__name__)

# Short-lived TTL cache for decrypted tenant keys: tenant_id -> (timestamp, keys_dict)
_TENANT_KEYS_CACHE: Dict[str, Tuple[float, Dict[str, Optional[str]]]] = {}

# Sourcing and outreach volume boundaries
_MIN_SOURCING_CANDIDATE_THRESHOLD = 3
_MAX_DAILY_OUTREACH_CAP = 30


def _get_agent_data(res: Any) -> Any:
    """Safely extracts payload from Pydantic AI AgentRunResult, RunResult, or mocks."""
    if hasattr(res, "output"):
        return res.output
    if hasattr(res, "data"):
        return res.data
    return res


def _serialize(obj: Any) -> Any:
    """Recursively serializes Pydantic models, dicts, dataclasses, and primitives."""
    if obj is None:
        return None
    if hasattr(obj, "model_dump") and callable(obj.model_dump):
        return obj.model_dump()
    if hasattr(obj, "dict") and callable(obj.dict):
        return obj.dict()
    if isinstance(obj, dict):
        return {k: _serialize(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_serialize(item) for item in obj]
    return obj


def _sanitize_prompt_input(value: Any) -> str:
    """Serializes dicts/lists to JSON or str and sanitizes prompt-injection payloads."""
    if value is None:
        return ""
    serialized = _serialize(value)
    if isinstance(serialized, (dict, list)):
        try:
            import json
            raw_text = json.dumps(serialized, ensure_ascii=False, default=str)
        except Exception:
            raw_text = str(serialized)
    else:
        raw_text = str(serialized)
    cleaned, _ = sanitizer_service.sanitize(raw_text)
    return cleaned


def _trim_candidates_for_critic(candidates: List[Any]) -> List[Dict[str, Any]]:
    """
    Strips non-predictive PII and heavy attributes before Critic audit.
    Satisfies NYC Local Law 144 / EU AI Act bias constraints and conserves token budget.
    """
    sanitized = []
    for c in candidates or []:
        if hasattr(c, "model_dump") and callable(c.model_dump):
            c_dict = c.model_dump()
        elif hasattr(c, "dict") and callable(c.dict):
            c_dict = c.dict()
        elif isinstance(c, dict):
            c_dict = c
        else:
            c_dict = {
                "full_name": getattr(c, "full_name", ""),
                "skills": getattr(c, "skills", []),
                "experience_years": getattr(c, "experience_years", 0),
            }
        sanitized.append({
            "name": c_dict.get("full_name") or c_dict.get("name", ""),
            "skills": c_dict.get("skills", []),
            "experience": c_dict.get("experience_years") or c_dict.get("experience", 0),
        })
    return sanitized


def broadcast_signal(message: str, signal_type: str = "agent_info", tenant_id: Optional[str] = None, payload: Any = None):
    """Bridges telemetry to Celery & WebSocket bus (fast-skips if Redis broker is offline or tenant_id missing)."""
    if not tenant_id or tenant_id.strip().lower() == "default":
        return
    from workers.tasks import broadcast_signal as relay
    from workers.tasks import is_celery_broker_available
    if not is_celery_broker_available():
        return
    relay(message, signal_type, tenant_id, payload=payload)


class AgentOrchestrator:
    """
    Coordinates the modern DVT Talent AI pipeline using Pydantic AI:
    1. Discovery -> Market scan, lead finding, JD constraint extraction.
    2. Sourcing  -> Concurrent multi-source search (VectorStore + GitHub + StackExchange + Serper).
    3. Critic    -> Anti-bias logic audit on trimmed candidate payloads.
    4. Post-Sourcing (Parallel) -> Concurrent Outreach drafting, Analytics reporting, Screening guide.
    """

    def __init__(self, tenant_id: Optional[str] = None, job_id: Optional[str] = None):
        self.tenant_id = tenant_id
        self.job_id = job_id
        self.context = {"tenant_id": tenant_id, "job_id": job_id}
        self.agents = {
            "discovery": discovery_agent,
            "sourcing": sourcing_agent,
            "outreach": outreach_agent,
            "analytics": analytics_agent,
            "screening": screening_agent,
            "critic": critic_agent,
        }

    async def _resolve_tenant_keys(self) -> Dict[str, Optional[str]]:
        """Queries DB to decrypt Team API Keys with 60-second in-memory TTL caching."""
        from .pydantic_config import resolve_tenant_api_keys

        return await resolve_tenant_api_keys(self.tenant_id)

    async def _run_agent_with_retry(
        self,
        agent: Any,
        prompt: str,
        deps: Any,
        model: Any,
        model_settings: Optional[Dict[str, Any]] = None,
        max_attempts: int = 3,
    ) -> Any:
        """Executes agent with token-bucket guardrail check and exponential backoff on 429 errors."""
        tenant_key = str(self.tenant_id or getattr(deps, "tenant_id", "") or "").strip()
        if not tenant_key or tenant_key.lower() == "default":
            raise ValueError("A valid tenant_id is required for agent execution")
        allowed, rl_reason = await guardrail_service.check_rate_limit(tenant_id=tenant_key, provider="groq")
        if not allowed:
            log.warning("llm_guardrail_throttled", tenant_id=tenant_key, reason=rl_reason)
            await asyncio.sleep(2.0)

        import pybreaker
        try:
            from services.circuit_breaker import call_async_with_breaker, llm_breaker
        except ImportError:
            from backend.services.circuit_breaker import call_async_with_breaker, llm_breaker  # type: ignore

        if hasattr(agent, "run_async"):
            return await call_async_with_breaker(
                llm_breaker, agent.run_async, prompt, deps=deps, model=model, model_settings=model_settings
            )

        last_error = None
        for attempt in range(max_attempts):
            try:
                if attempt > 0:
                    await asyncio.sleep(4.0 * attempt)
                return await call_async_with_breaker(
                    llm_breaker, agent.run, prompt, deps=deps, model=model, model_settings=model_settings
                )
            except pybreaker.CircuitBreakerError:
                log.warning("llm_circuit_breaker_open", tenant_id=tenant_key)
                raise
            except Exception as e:
                last_error = e
                err_str = str(e).lower()
                if "429" in err_str or "rate_limit" in err_str or "tpm" in err_str or "too large" in err_str:
                    log.warning("agent_rate_limit_retry", attempt=attempt + 1, error=str(e))
                    await guardrail_service.record_provider_error(provider="groq", error_status=429)
                    await asyncio.sleep(5.0 * (attempt + 1))
                else:
                    raise e
        # pyrefly: ignore[bad-raise]
        raise last_error

    async def _save_checkpoint(
        self,
        task_id: Optional[str],
        checkpoint: str,
        results: Dict[str, Any],
    ) -> None:
        """Persists stage outputs and current_checkpoint to AgentTask for resumable execution."""
        results["checkpoint"] = checkpoint
        if not task_id or not self.tenant_id or self.tenant_id == "default":
            return
        try:
            task_uuid = uuid.UUID(str(task_id))
            tenant_uuid = uuid.UUID(str(self.tenant_id))
        except (ValueError, TypeError):
            return
        try:
            from db.models import AgentTask, AsyncSessionLocal

            async with AsyncSessionLocal() as session:
                t_row = await session.get(AgentTask, task_uuid)
                if t_row and t_row.tenant_id == tenant_uuid:
                    setattr(t_row, "current_checkpoint", checkpoint)
                    setattr(t_row, "output_data", dict(results))
                    await session.commit()
        except Exception as exc:
            log.warning("save_checkpoint_failed", task_id=task_id, checkpoint=checkpoint, error=str(exc))

    async def run_full_swarm(
        self,
        industry: str = "technology",
        location: str = "United States",
        enable_screening: bool = False,
        enable_microsite: bool = False,
        mock_mode: bool = False,
        sources: Optional[List[str]] = None,
        require_uploaded_resume: bool = False,
        enabled_stages: Optional[List[str]] = None,
        task_id: Optional[str] = None,
        resume_from_stages: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Alias for compatibility with api routes and legacy task runners."""
        return await self.run_full_pipeline(
            industry=industry,
            location=location,
            enable_screening=enable_screening,
            enable_microsite=enable_microsite,
            mock_mode=mock_mode,
            sources=sources,
            require_uploaded_resume=require_uploaded_resume,
            enabled_stages=enabled_stages,
            task_id=task_id,
            resume_from_stages=resume_from_stages,
        )

    async def run_full_pipeline(
        self,
        industry: str = "technology",
        location: str = "United States",
        enable_screening: bool = False,
        enable_microsite: bool = False,
        mock_mode: bool = False,
        sources: Optional[List[str]] = None,
        require_uploaded_resume: bool = False,
        enabled_stages: Optional[List[str]] = None,
        task_id: Optional[str] = None,
        resume_from_stages: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Runs the checkpointed 5/6-stage recruitment swarm pipeline with stage toggles and resume support."""
        pipeline_start = datetime.now(timezone.utc)
        safe_industry = _sanitize_prompt_input(industry)
        safe_location = _sanitize_prompt_input(location)
        log.info("unified_pipeline_started", industry=safe_industry, location=safe_location, task_id=task_id)

        if enabled_stages is not None:
            active_stages = {str(s).strip().lower() for s in enabled_stages if str(s).strip()}
            active_stages.add("sourcing")  # Sourcing is always the core stage
            if enable_screening:
                active_stages.add("screening")
        else:
            active_stages = {"discovery", "sourcing", "critic", "outreach", "analytics"}
            if enable_screening:
                active_stages.add("screening")

        effective_enable_screening = enable_screening or ("screening" in active_stages)
        results: Dict[str, Any] = {
            "stages": dict(resume_from_stages or {}),
            "enabled_stages": sorted(active_stages),
        }

        if not self.tenant_id or self.tenant_id.strip().lower() == "default":
            raise ValueError("A valid tenant_id is required for AgentOrchestrator.run_full_pipeline")

        async with httpx.AsyncClient() as client:
            t_keys = {} if mock_mode else await self._resolve_tenant_keys()
            deps = AgentDeps(
                http_client=client,
                tenant_id=self.tenant_id,
                serper_key=t_keys.get("serper_key") or settings.serper_api_key,
                openai_key=t_keys.get("openai_key"),
                anthropic_key=t_keys.get("anthropic_key"),
                monster_api_key=t_keys.get("monster_api_key") or settings.monster_api_key,
                dice_api_key=t_keys.get("dice_api_key") or settings.dice_api_key,
            )
            dynamic_model = get_pydantic_model(deps=deps)

            try:
                # 1. Discovery + Concurrent Deterministic Sourcing Pre-Fetch
                is_sourcing_mocked = mock_mode or hasattr(sourcing_agent.run, "_mock_name")
                prefetched_block = ""

                if "discovery" in results["stages"]:
                    disc_data = results["stages"]["discovery"]
                    if "sourcing" not in results["stages"] and not is_sourcing_mocked:
                        prefetched_signals = await prefetch_all_sourcing_signals(
                            deps,
                            f"{safe_industry} {safe_location}",
                            sources=sources,
                            require_uploaded_resume=require_uploaded_resume,
                        )
                        prefetched_block = f"\n\nPre-fetched candidate signals:\n{_sanitize_prompt_input(prefetched_signals)}"
                elif "discovery" in active_stages:
                    broadcast_signal("Agent 'discovery' extracting JD constraints...", "agent_start", self.tenant_id)
                    if not is_sourcing_mocked and "sourcing" not in results["stages"]:
                        discovery_res, prefetched_signals = await asyncio.gather(
                            self._run_agent_with_retry(
                                discovery_agent,
                                f"Identify leads and extract JD for {safe_industry} in {safe_location}",
                                deps=deps,
                                model=dynamic_model,
                                model_settings={"max_tokens": 1200},
                            ),
                            prefetch_all_sourcing_signals(
                                deps,
                                f"{safe_industry} {safe_location}",
                                sources=sources,
                                require_uploaded_resume=require_uploaded_resume,
                            ),
                        )
                        prefetched_block = f"\n\nPre-fetched candidate signals:\n{_sanitize_prompt_input(prefetched_signals)}"
                    else:
                        discovery_res = await self._run_agent_with_retry(
                            discovery_agent,
                            f"Identify leads and extract JD for {safe_industry} in {safe_location}",
                            deps=deps,
                            model=dynamic_model,
                            model_settings={"max_tokens": 1200},
                        )
                    disc_data = _get_agent_data(discovery_res)
                    results["stages"]["discovery"] = _serialize(disc_data)
                    await self._save_checkpoint(task_id, "discovery_complete", results)
                    broadcast_signal("Agent 'discovery' completed JD extraction.", "agent_success", self.tenant_id)
                else:
                    disc_data = {"extracted_jd": {"title": safe_industry}, "skipped": True}
                    results["stages"]["discovery"] = disc_data
                    if not is_sourcing_mocked and "sourcing" not in results["stages"]:
                        prefetched_signals = await prefetch_all_sourcing_signals(
                            deps,
                            f"{safe_industry} {safe_location}",
                            sources=sources,
                            require_uploaded_resume=require_uploaded_resume,
                        )
                        prefetched_block = f"\n\nPre-fetched candidate signals:\n{_sanitize_prompt_input(prefetched_signals)}"
                    await self._save_checkpoint(task_id, "discovery_complete", results)

                # 2. Sourcing with Pre-Fetched Signals & Self-Healing Fallback Loop
                extracted_jd_data = self._format_jd_context(disc_data)
                safe_jd_data = _sanitize_prompt_input(extracted_jd_data)

                if "sourcing" in results["stages"]:
                    sourc_data = results["stages"]["sourcing"]
                    candidates = self._extract_candidates(sourc_data)
                else:
                    broadcast_signal("Agent 'sourcing' initiated node discovery...", "agent_start", self.tenant_id)
                    sourcing_res = await self._run_agent_with_retry(
                        sourcing_agent,
                        f"Find candidates for {safe_industry} roles in {safe_location} matching constraints: {safe_jd_data}{prefetched_block}",
                        deps=deps,
                        model=dynamic_model,
                        model_settings={"max_tokens": 1200},
                    )
                    sourc_data = _get_agent_data(sourcing_res)
                    candidates = self._extract_candidates(sourc_data)

                    # Sourcing Self-Healing Fallback Protocol
                    if len(candidates) < _MIN_SOURCING_CANDIDATE_THRESHOLD and "discovery" in active_stages:
                        broadcast_signal(
                            "WARNING: Sourcing threshold unmet (0-2 nodes found). Initiating fallback to Discovery...",
                            "agent_info",
                            self.tenant_id,
                        )
                        discovery_res = await self._run_agent_with_retry(
                            discovery_agent,
                            f"Extract JD for {safe_industry} in {safe_location}. PREVIOUS EXTRACTION YIELDED NO CANDIDATES. LOOSEN THE 'MUST-HAVE' CONSTRAINTS IMMEDIATELY.",
                            deps=deps,
                            model=dynamic_model,
                            model_settings={"max_tokens": 1200},
                        )
                        disc_data = _get_agent_data(discovery_res)
                        results["stages"]["discovery"] = _serialize(disc_data)
                        extracted_jd_data = self._format_jd_context(disc_data)
                        safe_jd_data = _sanitize_prompt_input(extracted_jd_data)

                        broadcast_signal(
                            "Agent 'sourcing' re-initiating hunt with loosened market constraints...",
                            "agent_start",
                            self.tenant_id,
                        )
                        sourcing_res = await self._run_agent_with_retry(
                            sourcing_agent,
                            f"Find candidates for {safe_industry} roles in {safe_location} matching loosened constraints: {safe_jd_data}{prefetched_block}",
                            deps=deps,
                            model=dynamic_model,
                            model_settings={"max_tokens": 1200},
                        )
                        sourc_data = _get_agent_data(sourcing_res)
                        candidates = self._extract_candidates(sourc_data)

                    results["stages"]["sourcing"] = _serialize(sourc_data)
                    await self._save_checkpoint(task_id, "sourcing_complete", results)
                    broadcast_signal("Agent 'sourcing' completed node discovery.", "agent_success", self.tenant_id)

                # 3. Logic Audit (Critic) with Payload Trimming
                role_desc = self._extract_role_summary(disc_data, safe_industry)
                safe_role_desc = _sanitize_prompt_input(role_desc)

                if "critic" in results["stages"]:
                    c_data = results["stages"]["critic"]
                    audit_passed = getattr(c_data, "passed", True) if not isinstance(c_data, dict) else c_data.get("passed", True)
                elif "critic" in active_stages:
                    broadcast_signal("Agent 'critic' initiating logic audit...", "agent_start", self.tenant_id)
                    sanitized_candidates = _trim_candidates_for_critic(candidates)
                    safe_critic_candidates = _sanitize_prompt_input(sanitized_candidates)
                    audit_res = await self._run_agent_with_retry(
                        critic_agent,
                        f"Audit these trimmed candidates for role '{safe_role_desc}': {safe_critic_candidates}",
                        deps=deps,
                        model=dynamic_model,
                        model_settings={"max_tokens": 1200},
                    )
                    c_data = _get_agent_data(audit_res)
                    results["stages"]["critic"] = _serialize(c_data)
                    audit_passed = getattr(c_data, "passed", True) if not isinstance(c_data, dict) else c_data.get("passed", True)
                    broadcast_signal(
                        f"Agent 'critic' audit complete: {'Trust verified.' if audit_passed else 'Issues flagged for human review.'}",
                        "agent_success",
                        self.tenant_id,
                    )

                    if not mock_mode:
                        await self._persist_sourcing_and_ledger(
                            candidates=candidates,
                            audit_data=_serialize(c_data),
                            role_title=safe_role_desc,
                        )
                    await self._save_checkpoint(task_id, "critic_complete", results)
                else:
                    c_data = {"passed": True, "skipped": True}
                    results["stages"]["critic"] = c_data
                    audit_passed = True
                    if not mock_mode:
                        await self._persist_sourcing_and_ledger(
                            candidates=candidates,
                            audit_data=c_data,
                            role_title=safe_role_desc,
                        )
                    await self._save_checkpoint(task_id, "critic_complete", results)

                # 4, 5 & 6. Concurrent Post-Sourcing Execution (Outreach gated by critic + Analytics + Optional Screening)
                candidate_names = [
                    c.get("full_name") or c.get("name") if isinstance(c, dict) else getattr(c, "full_name", str(c))
                    for c in candidates[:5]
                ]
                safe_candidate_names = _sanitize_prompt_input(candidate_names)

                post_keys: List[str] = []
                post_tasks: List[Any] = []

                if "outreach" in active_stages and "outreach" not in results["stages"]:
                    if audit_passed:
                        broadcast_signal("Agent 'outreach' drafting personalized sequences in bulk...", "agent_start", self.tenant_id)
                        post_keys.append("outreach")
                        post_tasks.append(
                            self._run_agent_with_retry(
                                outreach_agent,
                                f"Draft personalized outreach for these candidates: {safe_candidate_names} for role {safe_role_desc}",
                                deps=deps,
                                model=dynamic_model,
                                model_settings={"max_tokens": 1200},
                            )
                        )
                    else:
                        results["stages"]["outreach"] = {
                            "gated": True,
                            "reason": "Blocked pending human review: critic audit flagged issues.",
                        }
                        broadcast_signal(
                            "Agent 'outreach' paused: critic audit flagged issues for human review.",
                            "agent_warning",
                            self.tenant_id,
                        )

                if "analytics" in active_stages and "analytics" not in results["stages"]:
                    broadcast_signal("Agent 'analytics' generating run report...", "agent_start", self.tenant_id)
                    post_keys.append("analytics")
                    safe_audit_payload = _sanitize_prompt_input(_serialize(c_data))
                    post_tasks.append(
                        self._run_agent_with_retry(
                            analytics_agent,
                            f"Generate report for this run: role={safe_role_desc}, sourced_candidates={len(candidates)}, audit={safe_audit_payload}",
                            deps=deps,
                            model=dynamic_model,
                            model_settings={"max_tokens": 1200},
                        )
                    )

                if effective_enable_screening and "screening_guide" not in results["stages"]:
                    broadcast_signal("Agent 'screening' generating interview guide...", "agent_start", self.tenant_id)
                    post_keys.append("screening_guide")
                    post_tasks.append(
                        self._run_agent_with_retry(
                            screening_agent,
                            f"Generate a role-specific interview guide with 5 to 6 benchmark questions tailored strictly to role: {safe_role_desc}. Requisition context: {safe_jd_data}",
                            deps=deps,
                            model=dynamic_model,
                            model_settings={"max_tokens": 3500},
                        )
                    )

                post_results = await asyncio.gather(*post_tasks) if post_tasks else []
                post_map = dict(zip(post_keys, post_results, strict=True))

                if "outreach" in post_map:
                    out_data = _get_agent_data(post_map["outreach"])
                    results["stages"]["outreach"] = _serialize(out_data)
                    broadcast_signal("Agent 'outreach' sequence drafting complete.", "agent_success", self.tenant_id)

                if "analytics" in post_map:
                    a_data = _get_agent_data(post_map["analytics"])
                    results["stages"]["analytics"] = _serialize(a_data)
                    broadcast_signal("Agent 'analytics' report generated.", "agent_success", self.tenant_id)

                if "screening_guide" in post_map:
                    s_item = _get_agent_data(post_map["screening_guide"])
                    results["stages"]["screening_guide"] = _serialize(s_item)
                    broadcast_signal("Agent 'screening' completed interview guide.", "agent_success", self.tenant_id)

                await self._save_checkpoint(task_id, "post_complete", results)

            except Exception as e:
                log.error("pipeline_failed", error=str(e))
                results["error"] = str(e)

        results["duration_seconds"] = (datetime.now(timezone.utc) - pipeline_start).total_seconds()
        return results

    # ── SWARM COMMAND CENTER: 3-Phase Execution ──────────────────────────────
    async def run_swarm_phase(self, phase: str, mode: str = "copilot", **kwargs) -> Any:
        """Unified entry point for the 3-phase Swarm Command Center."""
        log.info("swarm_phase_initiated", phase=phase, mode=mode, tenant_id=self.tenant_id)
        mock_mode = kwargs.get("mock_mode", False)

        if not self.tenant_id or self.tenant_id.strip().lower() == "default":
            raise ValueError("A valid tenant_id is required for AgentOrchestrator.run_full_pipeline")

        async with httpx.AsyncClient() as client:
            t_keys = {} if mock_mode else await self._resolve_tenant_keys()
            deps = AgentDeps(
                http_client=client,
                tenant_id=self.tenant_id,
                serper_key=t_keys.get("serper_key") or settings.serper_api_key,
                openai_key=t_keys.get("openai_key"),
                anthropic_key=t_keys.get("anthropic_key"),
                monster_api_key=t_keys.get("monster_api_key") or settings.monster_api_key,
                dice_api_key=t_keys.get("dice_api_key") or settings.dice_api_key,
            )

            if phase == "discovery":
                return await self.run_discovery_phase(
                    deps,
                    industry=kwargs.get("industry", "technology"),
                    location=kwargs.get("location", "United States"),
                    mode=mode,
                    work_mode=kwargs.get("work_mode"),
                    target_company=kwargs.get("target_company"),
                    skills=kwargs.get("skills"),
                    job_title=kwargs.get("job_title"),
                )
            elif phase == "sourcing":
                return await self.run_sourcing_phase(
                    deps,
                    job_description=kwargs.get("job_description") or kwargs.get("approved_jd") or "",
                    location=kwargs.get("location", ""),
                    mode=mode,
                    mock_mode=mock_mode,
                    sources=kwargs.get("sources"),
                    require_uploaded_resume=bool(kwargs.get("require_uploaded_resume", False)),
                )
            elif phase == "outreach":
                cands = kwargs.get("approved_candidates") or kwargs.get("recipients") or []
                job_ctx = kwargs.get("job") or {
                    "id": kwargs.get("job_id"),
                    "title": kwargs.get("campaign_name") or kwargs.get("job_title") or "Target Role",
                    "sequence_type": kwargs.get("sequence_type"),
                }
                return await self.run_outreach_phase(
                    deps,
                    approved_candidates=cands,
                    job=job_ctx,
                    mode=mode,
                    enable_screening=kwargs.get("enable_screening", False),
                    mock_mode=mock_mode,
                )
            else:
                raise ValueError(f"Invalid swarm phase: {phase}")

    async def run_discovery_phase(
        self,
        deps: AgentDeps,
        industry: str,
        location: str,
        mode: str = "copilot",
        work_mode: Optional[str] = None,
        target_company: Optional[str] = None,
        skills: Optional[str] = None,
        job_title: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Phase 1: Leads & Discovery with Hyper-Sourcing."""
        results: Dict[str, Any] = {}
        dynamic_model = get_pydantic_model(deps=deps)

        safe_industry = _sanitize_prompt_input(industry)
        safe_location = _sanitize_prompt_input(location)
        safe_work_mode = _sanitize_prompt_input(work_mode) if work_mode else ""
        safe_target_company = _sanitize_prompt_input(target_company) if target_company else ""
        safe_skills = _sanitize_prompt_input(skills) if skills else ""
        safe_job_title = _sanitize_prompt_input(job_title) if job_title else ""

        context_parts = []
        if safe_job_title:
            context_parts.append(f"for {safe_job_title}")
        if safe_industry:
            context_parts.append(f"in {safe_industry} sector")
        if safe_location:
            context_parts.append(f"in {safe_location}")
        if safe_work_mode:
            context_parts.append(f"({safe_work_mode} mode)")
        if safe_target_company:
            context_parts.append(f"targeting company: {safe_target_company}")
        if safe_skills:
            context_parts.append(f"requiring {safe_skills}")

        full_context = _sanitize_prompt_input(" ".join(context_parts))
        broadcast_signal(f"Discovery Agent scanning {full_context}...", "agent_start", self.tenant_id)
        broadcast_signal(f"Synthesizing Hyper-Sourcing results {full_context}...", "agent_start", self.tenant_id)

        res_disc = await self._run_agent_with_retry(
            discovery_agent,
            f"Identify leads and optimize JD {full_context}",
            deps=deps,
            model=dynamic_model,
        )
        d_data = _get_agent_data(res_disc)
        results["discovery"] = _serialize(d_data)
        broadcast_signal(
            "Hyper-Sourcing Complete: Market positioning and target nodes synthesized.",
            "agent_success",
            self.tenant_id,
            payload={"discovery": results["discovery"]},
        )

        if mode == "copilot":
            await notification_service.notify_recruiter_action(
                tenant_id=deps.tenant_id,
                action_type="Hyper-Sourcing Ready",
                job_title=safe_job_title or f"{safe_industry} Role",
                details=f"The Discovery Agent has completed a deep-dive scan {full_context}.",
            )

        return results

    async def run_sourcing_phase(
        self,
        deps: AgentDeps,
        job_description: str,
        location: str,
        mode: str = "copilot",
        mock_mode: bool = False,
        sources: Optional[List[str]] = None,
        require_uploaded_resume: bool = False,
    ) -> Dict[str, Any]:
        """Phase 2: Talent Sourcing with Concurrent Pre-Fetch and Trimmed Critic Audit."""
        safe_job_description = _sanitize_prompt_input(job_description)
        safe_location = _sanitize_prompt_input(location)
        dynamic_model = get_pydantic_model(deps=deps)
        is_sourcing_mocked = mock_mode or hasattr(sourcing_agent.run, "_mock_name")
        prefetched_block = ""
        if not is_sourcing_mocked:
            prefetched_signals = await prefetch_all_sourcing_signals(
                deps,
                f"{safe_job_description} {safe_location}".strip(),
                sources=sources,
                require_uploaded_resume=require_uploaded_resume,
            )
            prefetched_block = f"\n\nPre-fetched candidate signals:\n{_sanitize_prompt_input(prefetched_signals)}"

        res = await self._run_agent_with_retry(
            sourcing_agent,
            f"Find candidates for: {safe_job_description}{prefetched_block}",
            deps=deps,
            model=dynamic_model,
        )
        s_data = _get_agent_data(res)
        sourcing_res = _serialize(s_data)

        candidates = self._extract_candidates(s_data)
        sanitized_candidates = _trim_candidates_for_critic(candidates)
        safe_critic_candidates = _sanitize_prompt_input(sanitized_candidates)

        audit = await self._run_agent_with_retry(
            critic_agent,
            f"Audit these trimmed candidates: {safe_critic_candidates}",
            deps=deps,
            model=dynamic_model,
        )
        a_data = _get_agent_data(audit)
        if isinstance(sourcing_res, dict):
            sourcing_res["audit"] = _serialize(a_data)

        if not is_sourcing_mocked:
            await self._persist_sourcing_and_ledger(
                candidates=candidates,
                audit_data=_serialize(a_data),
                role_title=(safe_job_description or "Target Role")[:80],
            )

        if mode == "copilot":
            cand_count = len(candidates)
            await notification_service.notify_recruiter_action(
                tenant_id=deps.tenant_id,
                action_type="Candidates Ready",
                job_title=(safe_job_description or "Target Role")[:50],
                details=f"Found {cand_count} candidates.",
            )
        return {"sourcing": sourcing_res}

    async def run_outreach_phase(
        self,
        deps: AgentDeps,
        approved_candidates: List[Dict[str, Any]],
        job: Dict[str, Any],
        mode: str = "copilot",
        enable_screening: bool = False,
        mock_mode: bool = False,
    ) -> List[Dict[str, Any]]:
        """Phase 3: Signal Outreach with Batching and Opt-In Concurrent Screening."""
        results: List[Dict[str, Any]] = []
        dynamic_model = get_pydantic_model(deps=deps)

        if len(approved_candidates) > _MAX_DAILY_OUTREACH_CAP:
            approved_candidates = approved_candidates[:_MAX_DAILY_OUTREACH_CAP]
            log.warning("outreach_capped", cap=_MAX_DAILY_OUTREACH_CAP, tenant_id=deps.tenant_id)

        candidate_names = [
            c.get("full_name") or c.get("name") if isinstance(c, dict) else getattr(c, "full_name", str(c))
            for c in approved_candidates
        ]
        safe_candidate_names = _sanitize_prompt_input(candidate_names)
        job_title = job.get("title") or job.get("role") or "Target Role"
        safe_job_title = _sanitize_prompt_input(job_title)
        safe_job_desc = _sanitize_prompt_input(job.get("description") or job.get("approved_jd") or "")

        out_task = self._run_agent_with_retry(
            outreach_agent,
            f"Draft outreach for {safe_candidate_names} for role {safe_job_title}",
            deps=deps,
            model=dynamic_model,
            model_settings={"max_tokens": 800},
        )

        if enable_screening and job:
            scr_task = self._run_agent_with_retry(
                screening_agent,
                f"Generate a role-specific interview guide with 5 to 6 benchmark questions tailored strictly to role: {safe_job_title}. Description: {safe_job_desc}",
                deps=deps,
                model=dynamic_model,
                model_settings={"max_tokens": 3500},
            )
            out_res, scr_res = await asyncio.gather(out_task, scr_task)
            screening_guide = _serialize(_get_agent_data(scr_res))
        else:
            out_res = await out_task
            screening_guide = None

        outreach_data = _serialize(_get_agent_data(out_res))
        drafts_list = outreach_data.get("drafts", []) if isinstance(outreach_data, dict) else []

        for idx, cand in enumerate(approved_candidates):
            cand_name = cand.get("full_name") or cand.get("name") if isinstance(cand, dict) else str(cand)
            cand_email = cand.get("email") if isinstance(cand, dict) else None
            matched_draft = None
            if drafts_list:
                for d in drafts_list:
                    if isinstance(d, dict) and cand_email and d.get("candidate_email") == cand_email:
                        matched_draft = d
                        break
                if not matched_draft and len(drafts_list) == 1:
                    matched_draft = drafts_list[0]
                elif not matched_draft and idx < len(drafts_list) and not any(
                    isinstance(d, dict) and d.get("candidate_email") for d in drafts_list
                ):
                    matched_draft = drafts_list[idx]
            cand_outreach = matched_draft if (matched_draft and isinstance(outreach_data, dict) and "subject" not in outreach_data) else outreach_data
            res_item = {"candidate": cand_name, "email": cand_email, "outreach": cand_outreach}
            if screening_guide:
                res_item["screening_guide"] = screening_guide
            results.append(res_item)

        if not mock_mode and not hasattr(outreach_agent.run, "_mock_name"):
            await self._persist_outreach_campaign(results=results, job=job)

        return results

    async def _persist_sourcing_and_ledger(
        self,
        candidates: List[Any],
        audit_data: Any,
        role_title: str,
    ) -> None:
        """Persists newly sourced candidates and AI Decision Ledger rows scoped to self.tenant_id."""
        if not self.tenant_id or self.tenant_id == "default" or not candidates:
            return
        try:
            tenant_uuid = uuid.UUID(self.tenant_id) if not isinstance(self.tenant_id, uuid.UUID) else self.tenant_id
        except (ValueError, TypeError):
            return

        try:
            import hashlib

            from sqlalchemy import select

            from db.models import (
                AIDecisionLedger,
                AsyncSessionLocal,
                Candidate,
                CandidateStatus,
                Job,
                JobCandidate,
                Resume,
            )
            from services.resume_parser import ResumeParserService

            job_uuid = None
            if self.job_id:
                try:
                    job_uuid = uuid.UUID(str(self.job_id))
                except (ValueError, TypeError):
                    job_uuid = None

            audit_passed = audit_data.get("passed", True) if isinstance(audit_data, dict) else True
            audit_rec = (audit_data.get("recommendation") if isinstance(audit_data, dict) else None) or "PENDING_REVIEW"

            async with AsyncSessionLocal() as session:
                if job_uuid is not None:
                    valid_job = (
                        await session.execute(
                            select(Job.id).where(Job.id == job_uuid, Job.tenant_id == tenant_uuid)
                        )
                    ).scalar_one_or_none()
                    if valid_job is None:
                        job_uuid = None
                for c in candidates:
                    c_dict = _serialize(c) if not isinstance(c, dict) else c
                    if not isinstance(c_dict, dict):
                        continue
                    full_name = str(c_dict.get("full_name") or c_dict.get("name") or "Talent Candidate").strip()
                    parts = full_name.split(" ", 1)
                    first_name = parts[0][:100] or "Candidate"
                    last_name = (parts[1] if len(parts) > 1 else "Profile")[:100]
                    email = c_dict.get("email")
                    if not email or "@" not in str(email):
                        slug = hashlib.sha256(f"{tenant_uuid}:{full_name}".encode("utf-8")).hexdigest()[:8]
                        email = f"{first_name.lower()}.{slug}@sourced.dvt-talent.io"

                    existing_res = await session.execute(
                        select(Candidate).where(
                            Candidate.tenant_id == tenant_uuid,
                            Candidate.email == str(email),
                        )
                    )
                    cand_row = existing_res.scalar_one_or_none()
                    raw_score = c_dict.get("match_score") or c_dict.get("score") or 85
                    try:
                        score_val = float(raw_score)
                    except (ValueError, TypeError):
                        score_val = 85.0

                    reasoning_val = c_dict.get("ai_reasoning") or c_dict.get("reasoning") or {}
                    if isinstance(reasoning_val, str):
                        summary_str = reasoning_val
                        reasoning_dict = {"alignment": reasoning_val}
                    elif isinstance(reasoning_val, dict):
                        summary_str = reasoning_val.get("alignment") or reasoning_val.get("summary") or json.dumps(reasoning_val)
                        reasoning_dict = reasoning_val
                    else:
                        summary_str = f"Sourced for {role_title}"
                        reasoning_dict = {"alignment": summary_str}

                    if not cand_row:
                        cand_row = Candidate(
                            tenant_id=tenant_uuid,
                            first_name=first_name,
                            last_name=last_name,
                            email=str(email),
                            phone=c_dict.get("phone"),
                            title=(c_dict.get("title") or role_title or "Software Engineer")[:255],
                            location=(c_dict.get("location") or "Remote")[:255],
                            linkedin_url=c_dict.get("linkedin_url"),
                            github_url=c_dict.get("github_url"),
                            skills=c_dict.get("skills") if isinstance(c_dict.get("skills"), list) else [],
                            experience_years=int(c_dict.get("experience_years") or c_dict.get("experience") or 5),
                            current_company=c_dict.get("company") or c_dict.get("current_company"),
                            status=CandidateStatus.SOURCED,
                            source=c_dict.get("source") or "AI Swarm",
                            score=score_val,
                            ai_summary=summary_str,
                            scoring_reasoning=reasoning_dict,
                        )
                        session.add(cand_row)
                        await session.flush()

                    existing_resume = (
                        await session.execute(
                            select(Resume.id).where(
                                Resume.candidate_id == cand_row.id,
                                Resume.is_current.is_(True),
                            ).limit(1)
                        )
                    ).scalar_one_or_none()
                    if not existing_resume:
                        resume_uuid = uuid.uuid4()
                        safe_slug = re.sub(r"[^a-zA-Z0-9_-]", "_", full_name.lower())[:40].strip("_") or "candidate"
                        file_name = f"{safe_slug}_resume.pdf"
                        pdf_bytes, raw_text = ResumeParserService.generate_candidate_pdf_dossier(
                            c_dict, role_title=role_title
                        )
                        file_url = ResumeParserService.save_resume_file(
                            str(cand_row.id), str(resume_uuid), file_name, pdf_bytes
                        )
                        session.add(
                            Resume(
                                id=resume_uuid,
                                tenant_id=tenant_uuid,
                                candidate_id=cand_row.id,
                                file_name=file_name,
                                file_url=file_url,
                                raw_text=raw_text,
                                parsed_data={
                                    "name": full_name,
                                    "title": cand_row.title,
                                    "skills": cand_row.skills or [],
                                    "source": cand_row.source,
                                },
                                score=score_val,
                                is_current=True,
                            )
                        )

                    if job_uuid is not None:
                        existing_jc = (
                            await session.execute(
                                select(JobCandidate).where(
                                    JobCandidate.job_id == job_uuid,
                                    JobCandidate.candidate_id == cand_row.id,
                                )
                            )
                        ).scalar_one_or_none()
                        if existing_jc is None:
                            session.add(
                                JobCandidate(
                                    tenant_id=tenant_uuid,
                                    job_id=job_uuid,
                                    candidate_id=cand_row.id,
                                    match_score=score_val,
                                    status=cand_row.status or CandidateStatus.SOURCED,
                                    ai_reasoning=summary_str,
                                )
                            )
                        elif existing_jc.match_score is None or score_val > float(existing_jc.match_score):
                            setattr(existing_jc, "match_score", score_val)

                    input_hash = hashlib.sha256(f"{tenant_uuid}:{cand_row.email}:{role_title}".encode()).hexdigest()
                    ledger = AIDecisionLedger(
                        tenant_id=tenant_uuid,
                        job_id=job_uuid,
                        candidate_id=cand_row.id,
                        decision_type="sourcing_evaluation",
                        model_provider="Groq",
                        model_name=getattr(settings, "llm_model", "llama-3.3-70b-versatile"),
                        prompt_version="v2.0",
                        input_data_hash=input_hash,
                        qualification_score=round(score_val),
                        confidence_level="HIGH" if score_val >= 85 else "MEDIUM",
                        evidence_signals={
                            "candidate_id": str(cand_row.id),
                            "role_title": role_title,
                            "skills": cand_row.skills or [],
                            "critic_passed": audit_passed,
                            "critic_recommendation": audit_rec,
                        },
                        reasoning_summary=summary_str,
                        human_action="PENDING_REVIEW",
                    )
                    session.add(ledger)

                await session.commit()
        except Exception as e:
            log.warning("persist_sourcing_and_ledger_failed", error=str(e), tenant_id=self.tenant_id)

    async def _persist_outreach_campaign(
        self,
        results: List[Dict[str, Any]],
        job: Dict[str, Any],
    ) -> None:
        """Persists draft EmailCampaign/EmailSent rows and PENDING_REVIEW approval ledger entries (never auto-sends)."""
        if not self.tenant_id or self.tenant_id == "default" or not results:
            return
        try:
            tenant_uuid = uuid.UUID(self.tenant_id) if not isinstance(self.tenant_id, uuid.UUID) else self.tenant_id
        except (ValueError, TypeError):
            return

        try:
            import hashlib

            from sqlalchemy import select

            from db.models import (
                AIDecisionLedger,
                AsyncSessionLocal,
                Candidate,
                CandidateStatus,
                EmailCampaign,
                EmailSent,
                EmailStatus,
                Job,
                JobCandidate,
                User,
            )
            from services.validation_service import validation_service

            job_uuid = None
            raw_job_id = job.get("id") or self.job_id
            if raw_job_id:
                try:
                    job_uuid = uuid.UUID(str(raw_job_id))
                except (ValueError, TypeError):
                    job_uuid = None

            job_title = job.get("title") or job.get("role") or "Target Role"
            async with AsyncSessionLocal() as session:
                if job_uuid is not None:
                    valid_job = (
                        await session.execute(
                            select(Job.id).where(Job.id == job_uuid, Job.tenant_id == tenant_uuid)
                        )
                    ).scalar_one_or_none()
                    if valid_job is None:
                        job_uuid = None
                user_res = await session.execute(
                    select(User).where(User.tenant_id == tenant_uuid).limit(1)
                )
                owner = user_res.scalar_one_or_none()
                campaign = EmailCampaign(
                    owner_id=owner.id if owner else None,
                    name=f"Outreach: {job_title}"[:255],
                    campaign_type="candidate_outreach",
                    target_type="candidate",
                    is_active=True,
                )
                session.add(campaign)
                await session.flush()

                for item in results:
                    to_email = item.get("email")
                    cand_name = item.get("candidate") or "Candidate"
                    if not to_email or "@" not in str(to_email) or validation_service.is_placeholder_email(str(to_email)):
                        continue
                    out_payload = item.get("outreach") or {}
                    subject = f"Opportunity: {job_title}"
                    body = f"Hi {cand_name},\n\nWe'd love to connect regarding the {job_title} role."
                    if isinstance(out_payload, dict):
                        if out_payload.get("subject"):
                            subject = str(out_payload["subject"])
                        elif out_payload.get("drafts") and isinstance(out_payload["drafts"], list):
                            first_draft = out_payload["drafts"][0]
                            if isinstance(first_draft, dict):
                                subject = str(first_draft.get("subject") or subject)
                                body = str(first_draft.get("body") or body)
                        if out_payload.get("body"):
                            body = str(out_payload["body"])

                    cand_res = await session.execute(
                        select(Candidate).where(
                            Candidate.tenant_id == tenant_uuid,
                            Candidate.email == str(to_email),
                        )
                    )
                    cand_obj = cand_res.scalar_one_or_none()
                    if job_uuid is not None and cand_obj is not None:
                        existing_jc = (
                            await session.execute(
                                select(JobCandidate).where(
                                    JobCandidate.job_id == job_uuid,
                                    JobCandidate.candidate_id == cand_obj.id,
                                )
                            )
                        ).scalar_one_or_none()
                        if existing_jc is None:
                            session.add(
                                JobCandidate(
                                    tenant_id=tenant_uuid,
                                    job_id=job_uuid,
                                    candidate_id=cand_obj.id,
                                    match_score=cand_obj.score or 85.0,
                                    status=cand_obj.status or CandidateStatus.SOURCED,
                                )
                            )

                    email_row = EmailSent(
                        tenant_id=tenant_uuid,
                        campaign_id=campaign.id,
                        recruiter_id=owner.id if owner else None,
                        candidate_id=cand_obj.id if cand_obj else None,
                        to_email=str(to_email),
                        subject=subject,
                        body=body,
                        status=EmailStatus.DRAFT,
                    )
                    session.add(email_row)
                    await session.flush()

                    input_hash = hashlib.sha256(
                        f"{tenant_uuid}:{email_row.id}:{to_email}:{subject}".encode()
                    ).hexdigest()
                    session.add(
                        AIDecisionLedger(
                            tenant_id=tenant_uuid,
                            job_id=job_uuid,
                            candidate_id=cand_obj.id if cand_obj else None,
                            decision_type="outreach_approval",
                            model_provider="Groq",
                            model_name=getattr(settings, "groq_model", "llama-3.3-70b-versatile"),
                            prompt_version="v2.0",
                            input_data_hash=input_hash,
                            qualification_score=90,
                            confidence_level="HIGH",
                            evidence_signals={
                                "email_sent_id": str(email_row.id),
                                "campaign_id": str(campaign.id),
                                "candidate_name": cand_name,
                                "candidate_email": str(to_email),
                                "role_title": job_title,
                                "subject": subject,
                            },
                            reasoning_summary=f"Drafted outreach for {cand_name} ({to_email}) awaiting human approval.",
                            human_action="PENDING_REVIEW",
                        )
                    )

                await session.commit()
        except Exception as e:
            log.warning("persist_outreach_campaign_failed", error=str(e), tenant_id=self.tenant_id)

    # ── Helpers ──────────────────────────────────────────────────────────────
    @staticmethod
    def _format_jd_context(disc_data: Any) -> str:
        """Extracts JSON or text representation of requisition constraints from discovery data."""
        extracted_jd = getattr(disc_data, "extracted_jd", None) or getattr(disc_data, "optimized_jd", None)
        if extracted_jd is not None:
            if hasattr(extracted_jd, "model_dump_json") and callable(extracted_jd.model_dump_json):
                return extracted_jd.model_dump_json()
            if hasattr(extracted_jd, "model_dump") and callable(extracted_jd.model_dump):
                return json.dumps(extracted_jd.model_dump())
            if isinstance(extracted_jd, dict):
                return json.dumps(extracted_jd)
            return str(extracted_jd)
        return "{}"

    @staticmethod
    def _extract_candidates(sourc_data: Any) -> List[Any]:
        """Pulls candidate list from objects or dicts defensively."""
        cands = getattr(sourc_data, "candidates", None)
        if cands is not None:
            return cands
        if isinstance(sourc_data, dict):
            return sourc_data.get("candidates", [])
        return []

    @staticmethod
    def _extract_role_summary(disc_data: Any, fallback_industry: str) -> str:
        """Pulls the best human-readable role summary from discovery output."""
        raw_role = getattr(disc_data, "job_description", None)
        if not raw_role and hasattr(disc_data, "extracted_jd"):
            jd = disc_data.extracted_jd
            raw_role = getattr(jd, "title", None) or getattr(jd, "job_description", None)
        if not raw_role and isinstance(disc_data, dict):
            raw_role = disc_data.get("job_description") or (disc_data.get("extracted_jd") or {}).get("title")
        return str(raw_role or f"{fallback_industry} Role")[:200]
