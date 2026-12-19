"""
Backend unit & integration tests for Instant Fit Check and HonestMatch:
1. Public job endpoints hide unpublished (`is_published=False`) and inactive drafts.
2. Stateless Instant Fit Check (`POST /api/v1/jobs/public/{job_id}/preview-fit`) computes
   5D Fit + Ghost-Job Risk + fuzzy skills in memory with zero DB/disk persistence.
3. Upload security guards reject >2 MB payloads (413), bad PDF headers, executables, and empty requests (400).
4. HonestMatch (`POST /api/v1/candidate-portal/tailor-resume/{job_id}`) extracts real resume bullets
   and programmatically blocks LLM suggestions that fabricate missing skills.
5. HonestMatch 5/day free AI quota gracefully degrades to deterministic fallback on the 6th call (200 OK).
"""
import json
import os
import sys
import uuid
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from api.routes import candidate_portal as cp  # noqa: E402
from api.routes.auth import get_current_user  # noqa: E402
from api.routes.jobs import router as jobs_router  # noqa: E402
from db.models import Base, Candidate, Company, Job, Resume, Tenant, User, UserRole, get_db  # noqa: E402


@pytest_asyncio.fixture
async def viral_db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield session_factory
    await engine.dispose()


def _make_jobs_app(session_factory):
    app = FastAPI()
    app.include_router(jobs_router, prefix="/api/v1/jobs")

    async def _override_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    return app


def _make_portal_app(session_factory, current_user):
    app = FastAPI()
    app.include_router(cp.router, prefix="/api/v1/candidate-portal")

    async def _override_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: current_user
    return app


@pytest.mark.asyncio
async def test_public_job_and_instant_fit_hide_unpublished_and_inactive(viral_db):
    async with viral_db() as session:
        tenant = Tenant(id=uuid.uuid4(), name="Acme AI", domain="acme.test")
        session.add(tenant)
        await session.flush()

        draft_job = Job(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            title="Internal Confidential Role",
            is_active=True,
            is_published=False,
            skills_required=["Python"],
        )
        closed_job = Job(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            title="Closed Role",
            is_active=False,
            is_published=True,
            skills_required=["Python"],
        )
        session.add_all([draft_job, closed_job])
        await session.commit()

    app = _make_jobs_app(viral_db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(f"/api/v1/jobs/public/{draft_job.id}")).status_code == 404
        assert (await client.get(f"/api/v1/jobs/public/{closed_job.id}")).status_code == 404
        assert (
            await client.post(
                f"/api/v1/jobs/public/{draft_job.id}/preview-fit",
                data={"skills": "Python, FastAPI"},
            )
        ).status_code == 404


@pytest.mark.asyncio
async def test_instant_fit_check_stateless_preview_and_zero_persistence(viral_db):
    async with viral_db() as session:
        tenant = Tenant(id=uuid.uuid4(), name="Orbit Systems", domain="orbit.test")
        session.add(tenant)
        await session.flush()
        company = Company(id=uuid.uuid4(), tenant_id=tenant.id, name="Orbit Robotics")
        session.add(company)
        await session.flush()
        job = Job(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            company_id=company.id,
            title="Senior Backend Engineer",
            description="Build distributed Python FastAPI services backed by PostgreSQL and Docker in production." * 4,
            location="Remote",
            remote=True,
            salary_min=150000,
            salary_max=190000,
            skills_required=["Python", "FastAPI", "PostgreSQL", "Kubernetes"],
            experience_years=4,
            is_active=True,
            is_published=True,
        )
        session.add(job)
        await session.commit()

    app = _make_jobs_app(viral_db)
    resume_txt = (
        b"Senior Backend Engineer with 6 years of experience.\n"
        b"- Built high-throughput Python and FastAPI microservices on Postgres.\n"
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/api/v1/jobs/public/{job.id}/preview-fit",
            files={"file": ("candidate_cv.txt", resume_txt, "text/plain")},
            data={"skills": "Postgres"},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["job_title"] == "Senior Backend Engineer"
    assert body["company_name"] == "Orbit Robotics"
    assert "not stored" in body["stateless_notice"].lower()
    scoring = body["scoring"]
    assert 1.0 <= scoring["global_score"] <= 5.0
    assert scoring["ghost_job_risk"] == "Low"
    matched_lower = {s.lower() for s in scoring["matched_skills"]}
    gap_lower = {s.lower() for s in scoring["gap_skills"]}
    assert "python" in matched_lower
    assert "postgresql" in matched_lower
    assert "kubernetes" in gap_lower

    # Confirm strictly stateless: 0 candidates and 0 resumes created
    async with viral_db() as session:
        cand_count = (await session.execute(select(func.count(Candidate.id)))).scalar()
        res_count = (await session.execute(select(func.count(Resume.id)))).scalar()
        assert cand_count == 0
        assert res_count == 0


@pytest.mark.asyncio
async def test_instant_fit_check_upload_security_guards(viral_db):
    async with viral_db() as session:
        tenant = Tenant(id=uuid.uuid4(), name="Guard Co", domain="guard.test")
        session.add(tenant)
        await session.flush()
        job = Job(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            title="Platform Engineer",
            skills_required=["Python"],
            is_active=True,
            is_published=True,
        )
        session.add(job)
        await session.commit()

    app = _make_jobs_app(viral_db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Empty payload -> 400
        r_empty = await client.post(f"/api/v1/jobs/public/{job.id}/preview-fit")
        assert r_empty.status_code == 400

        # 2. Fake PDF without %PDF- magic header -> 400
        r_bad_pdf = await client.post(
            f"/api/v1/jobs/public/{job.id}/preview-fit",
            files={"file": ("fake.pdf", b"not-a-pdf-header", "application/pdf")},
        )
        assert r_bad_pdf.status_code == 400

        # 3. Executable binary masquerading as .txt -> 400
        r_exe = await client.post(
            f"/api/v1/jobs/public/{job.id}/preview-fit",
            files={"file": ("malware.txt", b"MZ\x90\x00executable", "text/plain")},
        )
        assert r_exe.status_code == 400

        # 4. File > 2 MB -> 413
        oversized = b"%PDF-1.4\n" + (b"A" * (2 * 1024 * 1024 + 32))
        r_big = await client.post(
            f"/api/v1/jobs/public/{job.id}/preview-fit",
            files={"file": ("huge.pdf", oversized, "application/pdf")},
        )
        assert r_big.status_code == 413


@pytest.mark.asyncio
async def test_honestmatch_real_bullets_zero_fabrication_and_5_per_day_fallback(viral_db, monkeypatch):
    cp._HONESTMATCH_LOCAL_QUOTA.clear()
    async with viral_db() as session:
        tenant = Tenant(id=uuid.uuid4(), name="Hiring Co", domain="hiring.test")
        user = User(
            id=uuid.uuid4(),
            email="ada@candidate.test",
            full_name="Ada Lovelace",
            role=UserRole.CANDIDATE,
            is_active=True,
        )
        session.add_all([tenant, user])
        await session.flush()

        cand = Candidate(
            id=uuid.uuid4(),
            user_id=user.id,
            email=user.email,
            first_name="Ada",
            last_name="Lovelace",
            skills=["Python", "FastAPI", "PostgreSQL"],
        )
        job = Job(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            title="Senior Python Engineer",
            skills_required=["Python", "FastAPI", "PostgreSQL", "Kubernetes"],
            is_active=True,
            is_published=True,
        )
        session.add_all([cand, job])
        await session.flush()

        resume = Resume(
            id=uuid.uuid4(),
            candidate_id=cand.id,
            file_name="ada_resume.pdf",
            raw_text=(
                "Ada Lovelace\nada@candidate.test\n"
                "- Built async FastAPI billing APIs serving 50k requests per day with PostgreSQL.\n"
                "- Reduced SQL p95 latency by 40% via composite indexes and connection pooling.\n"
            ),
            is_current=True,
        )
        session.add(resume)
        await session.commit()

    # Mock LLM returning 1 fabricated bullet (sneaks in Kubernetes!) and 1 honest bullet
    llm_payload = json.dumps([
        {
            "original_pattern": "Built async FastAPI billing APIs serving 50k requests per day with PostgreSQL.",
            "career_ops_enhanced": "Deployed FastAPI billing APIs on Kubernetes clusters serving 50k req/day.",
            "rationale": "Should be REJECTED because Kubernetes is a missing unverified skill.",
        },
        {
            "original_pattern": "Reduced SQL p95 latency by 40% via composite indexes and connection pooling.",
            "career_ops_enhanced": "Cut PostgreSQL p95 query latency by 40% using targeted composite indexes and pool tuning.",
            "rationale": "Grounded strictly in verified resume facts.",
        },
    ])

    app = _make_portal_app(viral_db, user)
    import config as cfg_mod

    monkeypatch.setattr(cfg_mod.settings, "groq_api_key", "gsk-test-key", raising=False)

    with (
        patch("services.redis_service.get_redis_client", return_value=None),
        patch("services.llm_gateway.LLMGateway.acompletion", new=AsyncMock(return_value={"content": llm_payload})),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Calls 1..5 use AI mode and filter out fabricated Kubernetes claim
            for idx in range(5):
                resp = await client.post(f"/api/v1/candidate-portal/tailor-resume/{job.id}")
                assert resp.status_code == 200
                data = resp.json()
                assert data["tailoring_mode"] == "ai"
                assert data["daily_ai_remaining"] == 4 - idx
                assert "kubernetes" in {s.lower() for s in data["missing_keywords"]}
                assert "python" in {s.lower() for s in data["matched_keywords"]}
                assert len(data["suggested_bullet_enhancements"]) == 1
                assert "Kubernetes" not in data["suggested_bullet_enhancements"][0]["career_ops_enhanced"]
                assert "40%" in data["suggested_bullet_enhancements"][0]["career_ops_enhanced"]

            # Call 6 exceeds 5/day limit -> gracefully degrades to deterministic_fallback (200 OK)
            resp6 = await client.post(f"/api/v1/candidate-portal/tailor-resume/{job.id}")
            assert resp6.status_code == 200
            data6 = resp6.json()
            assert data6["tailoring_mode"] == "deterministic_fallback"
            assert data6["daily_ai_remaining"] == 0
            assert any("FastAPI billing APIs" in b["original_pattern"] for b in data6["suggested_bullet_enhancements"])
