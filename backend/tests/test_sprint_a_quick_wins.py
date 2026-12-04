"""
Sprint A Backend Quick Wins — Unit & Integration Tests
Covers:
1. RapidFuzz employer blacklist matching (typos, legal suffixes, no false positives).
2. RapidFuzz skill canonicalization & fuzzy matching in Career-Ops scoring.
3. RFC 5545 .ics calendar generation & tenant-isolated GET /interviews/ics (B2B + B2C).
4. PyBreaker circuit breaker state transitions (open on 5xx/network, ignore 4xx, fail-fast, reset).
"""
import os
import sys
import types
import uuid
from unittest.mock import AsyncMock, MagicMock

import httpx
import pybreaker
import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from icalendar import Calendar
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from api.routes.auth import get_current_user  # noqa: E402
from api.routes.candidate_portal import match_skills_fuzzy  # noqa: E402
from api.routes.candidates import router as candidates_router  # noqa: E402
from db.models import (  # noqa: E402
    Base,
    Candidate,
    CandidateStatus,
    Job,
    JobCandidate,
    Tenant,
    User,
    UserRole,
    get_db,
)
from services.calendar_service import build_interview_ics, sanitize_ics_filename  # noqa: E402
from services.circuit_breaker import (  # noqa: E402
    ProviderTransientError,
    call_async_with_breaker,
    reset_all_breakers,
)
from services.privacy_service import is_domain_or_company_blocked  # noqa: E402


# ── 1. RapidFuzz Privacy Shield & Skill Matching ──────────────────────────────
def test_rapidfuzz_privacy_shield_catches_typos_and_legal_suffixes():
    assert is_domain_or_company_blocked(["Gogle Inc"], employer_name="Google LLC") is True
    assert is_domain_or_company_blocked(["Microsft Corp"], employer_name="Microsoft Corporation") is True
    assert is_domain_or_company_blocked(["Acme Technologies"], employer_name="Acme Corp") is True
    # Guard against short-word / unrelated false positives
    assert is_domain_or_company_blocked(["Meta"], employer_name="Beta") is False
    assert is_domain_or_company_blocked(["Apple"], employer_name="Maple") is False
    assert is_domain_or_company_blocked(["Stripe Inc"], employer_name="Stryker Inc") is False


def test_rapidfuzz_skill_matching_canonical_and_typo_tolerant():
    matched, gaps = match_skills_fuzzy(
        candidate_skills=["React.js", "Postgres", "Kubernets", "TypeScript", "C"],
        job_skills=["React", "PostgreSQL", "Kubernetes", "TS", "C++", "Rust"],
    )
    assert set(matched) == {"react", "postgresql", "kubernetes", "ts"}
    assert set(gaps) == {"c++", "rust"}


# ── 2. RFC 5545 .ics Calendar Service ─────────────────────────────────────────
def test_build_interview_ics_produces_valid_rfc5545_calendar():
    ics_bytes = build_interview_ics(
        candidate_name="Ada Lovelace",
        candidate_email="ada@example.com",
        scheduled_date="2026-06-15",
        scheduled_time="2:30 PM",
        organizer_email="recruiter@acme.com",
        organizer_name="Acme Recruiting",
        job_title="Staff Backend Engineer",
        company_name="Acme Labs",
        duration_minutes=60,
    )
    cal = Calendar.from_ical(ics_bytes)
    assert str(cal.get("VERSION")) == "2.0"
    assert str(cal.get("METHOD")) == "REQUEST"
    events = [comp for comp in cal.walk() if comp.name == "VEVENT"]
    assert len(events) == 1
    ev = events[0]
    assert "Ada Lovelace" in str(ev.get("SUMMARY"))
    assert "Staff Backend Engineer" in str(ev.get("SUMMARY"))
    assert str(ev.get("STATUS")) == "CONFIRMED"
    assert sanitize_ics_filename("Ada / Lovelace! ") == "interview_Ada_Lovelace.ics"


# ── 3. PyBreaker Circuit Breaker ──────────────────────────────────────────────
@pytest.mark.asyncio
async def test_pybreaker_opens_on_transient_failures_and_fails_fast():
    reset_all_breakers()
    test_breaker = pybreaker.CircuitBreaker(fail_max=3, reset_timeout=60, name="test_provider")
    call_count = 0

    async def failing_upstream() -> str:
        nonlocal call_count
        call_count += 1
        raise ProviderTransientError("upstream 503")

    # First 2 calls raise ProviderTransientError; 3rd trips breaker (CircuitBreakerError)
    for _ in range(2):
        with pytest.raises(ProviderTransientError):
            await call_async_with_breaker(test_breaker, failing_upstream)

    with pytest.raises(pybreaker.CircuitBreakerError):
        await call_async_with_breaker(test_breaker, failing_upstream)

    assert call_count == 3
    assert test_breaker.current_state == "open"

    # 4th call fails fast without invoking upstream
    with pytest.raises(pybreaker.CircuitBreakerError):
        await call_async_with_breaker(test_breaker, failing_upstream)
    assert call_count == 3

    # Closing breaker restores normal execution
    test_breaker.close()

    async def healthy_upstream() -> str:
        return "ok"

    assert await call_async_with_breaker(test_breaker, healthy_upstream) == "ok"


@pytest.mark.asyncio
async def test_email_circuit_breaker_does_not_trip_on_4xx(monkeypatch):
    from email.message import EmailMessage

    from services import email_service as es
    from services.circuit_breaker import email_provider_breaker

    reset_all_breakers()
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(es.settings, "is_production", True)

    mock_resp = MagicMock()
    mock_resp.status_code = 400
    mock_client = AsyncMock()
    mock_client.post = AsyncMock(return_value=mock_resp)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: mock_client)

    sender = es.OAuthSenderConfig(
        provider="resend",
        sender_name="Recruiter",
        sender_email="recruiter@acme.com",
        access_token="re_live_fake_key_for_test",
    )
    msg = EmailMessage()
    msg["List-Unsubscribe"] = "<https://dvttalent.com/unsubscribe?token=abc>"

    for _ in range(6):
        ok = await es._deliver_oauth_message(sender, msg, "cand@example.com", "Hi", "Body")
        assert ok is False

    # 4xx client errors must NOT trip the circuit breaker
    assert email_provider_breaker.current_state == "closed"
    reset_all_breakers()


@pytest.mark.asyncio
async def test_serper_breaker_opens_on_5xx_and_fails_fast():
    from agents.pydantic_config import AgentDeps
    from agents.sourcing_pydantic import _query_web_signals
    from services.circuit_breaker import serper_breaker

    reset_all_breakers()
    mock_resp = MagicMock()
    mock_resp.status_code = 503
    mock_resp.text = "Service Unavailable"

    mock_http = AsyncMock()
    mock_http.post = AsyncMock(return_value=mock_resp)
    deps = AgentDeps(
        http_client=mock_http,
        tenant_id=str(uuid.uuid4()),
        serper_key="serper-test-key",
    )

    # 5 consecutive 5xx responses trip serper_breaker (fail_max=5)
    for i in range(5):
        out = await _query_web_signals(deps, f"rust engineer query {i}")
        assert "Web Search" in out

    assert serper_breaker.current_state == "open"
    assert mock_http.post.await_count == 5

    # 6th call must short-circuit without calling http_client.post
    out_open = await _query_web_signals(deps, "rust engineer query 6")
    assert "circuit breaker open" in out_open.lower()
    assert mock_http.post.await_count == 5
    reset_all_breakers()


@pytest.mark.asyncio
async def test_llm_breaker_guards_orchestrator_and_ignores_value_error(monkeypatch):
    from agents.orchestrator import AgentOrchestrator
    from services.circuit_breaker import llm_breaker

    reset_all_breakers()
    orch = AgentOrchestrator(tenant_id=str(uuid.uuid4()))

    fake_agent = MagicMock()
    fake_agent.run = AsyncMock(side_effect=ValueError("bad prompt"))
    del fake_agent.run_async  # ensure standard .run path is used

    # ValueError is excluded and must not trip llm_breaker
    for _ in range(6):
        with pytest.raises(ValueError):
            await orch._run_agent_with_retry(fake_agent, "hello", deps=MagicMock(), model=None, max_attempts=1)
    assert llm_breaker.current_state == "closed"

    # Transient provider RuntimeError 5 times opens llm_breaker
    fake_agent.run = AsyncMock(side_effect=RuntimeError("Groq 502 Bad Gateway"))
    for _ in range(4):
        with pytest.raises(RuntimeError):
            await orch._run_agent_with_retry(fake_agent, "hello", deps=MagicMock(), model=None, max_attempts=1)
    with pytest.raises(pybreaker.CircuitBreakerError):
        await orch._run_agent_with_retry(fake_agent, "hello", deps=MagicMock(), model=None, max_attempts=1)

    assert llm_breaker.current_state == "open"
    assert fake_agent.run.await_count == 5

    # Next call fails fast with CircuitBreakerError without calling fake_agent.run again
    with pytest.raises(pybreaker.CircuitBreakerError):
        await orch._run_agent_with_retry(fake_agent, "hello", deps=MagicMock(), model=None, max_attempts=3)
    assert fake_agent.run.await_count == 5
    reset_all_breakers()


# ── 4. Tenant-Isolated Interview ICS Endpoint (B2B + B2C) ─────────────────────
@pytest_asyncio.fixture
async def ics_test_ctx():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with session_factory() as db:
        tenant_a = Tenant(id=uuid.uuid4(), name="Tenant Alpha", domain="alpha.test")
        tenant_b = Tenant(id=uuid.uuid4(), name="Tenant Beta", domain="beta.test")
        db.add_all([tenant_a, tenant_b])

        recruiter_a = User(
            id=uuid.uuid4(),
            tenant_id=tenant_a.id,
            email="recruiter@alpha.test",
            full_name="Alice Recruiter",
            hashed_password="x",
            role=UserRole.RECRUITER,
            is_active=True,
        )
        recruiter_b = User(
            id=uuid.uuid4(),
            tenant_id=tenant_b.id,
            email="recruiter@beta.test",
            full_name="Bob Recruiter",
            hashed_password="x",
            role=UserRole.RECRUITER,
            is_active=True,
        )
        db.add_all([recruiter_a, recruiter_b])

        job_a = Job(
            id=uuid.uuid4(),
            tenant_id=tenant_a.id,
            title="Principal AI Engineer",
            is_active=True,
        )
        db.add(job_a)

        b2c_cand = Candidate(
            id=uuid.uuid4(),
            tenant_id=None,
            first_name="Grace",
            last_name="Hopper",
            email="grace@portal.test",
            status=CandidateStatus.APPLIED,
        )
        db.add(b2c_cand)
        db.add(
            JobCandidate(
                id=uuid.uuid4(),
                tenant_id=tenant_a.id,
                job_id=job_a.id,
                candidate_id=b2c_cand.id,
                status=CandidateStatus.APPLIED,
                applied_by_candidate=True,
            )
        )
        await db.commit()

        state = types.SimpleNamespace(
            current_user=recruiter_a,
            recruiter_a=recruiter_a,
            recruiter_b=recruiter_b,
            b2c_cand=b2c_cand,
            job_a=job_a,
        )

    app = FastAPI()
    app.include_router(candidates_router, prefix="/api/v1/candidates")

    async def _override_db():
        async with session_factory() as s:
            yield s

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: state.current_user

    yield app, state
    await engine.dispose()


@pytest.mark.asyncio
async def test_b2c_interview_ics_download_and_cross_tenant_isolation(ics_test_ctx):
    app, state = ics_test_ctx
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Tenant A schedules interview for B2C applicant
        sched = await client.post(
            f"/api/v1/candidates/{state.b2c_cand.id}/interviews",
            json={
                "scheduled_date": "2026-07-01",
                "scheduled_time": "11:00 AM",
                "job_id": str(state.job_a.id),
            },
        )
        assert sched.status_code == 200
        body = sched.json()
        assert body["ics_download_url"].startswith(f"/api/v1/candidates/{state.b2c_cand.id}/interviews/ics")

        # 2. Tenant A downloads RFC 5545 .ics invite
        ics_res = await client.get(body["ics_download_url"])
        assert ics_res.status_code == 200
        assert "text/calendar" in ics_res.headers["content-type"]
        assert b"BEGIN:VCALENDAR" in ics_res.content
        assert b"Grace Hopper" in ics_res.content
        assert b"Principal AI Engineer" in ics_res.content

        # 3. Tenant B cannot access Tenant A's B2C interview .ics (strict 404 isolation)
        state.current_user = state.recruiter_b
        unauth_res = await client.get(f"/api/v1/candidates/{state.b2c_cand.id}/interviews/ics")
        assert unauth_res.status_code == 404
