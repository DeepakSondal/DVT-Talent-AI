"""
Sprint B Backend — Hypothesis Property-Based Security Fuzz Suite & PDF/Cache Tests
Covers:
1. Hypothesis fuzzing of Privacy Shield domain/company blocking.
2. Hypothesis fuzzing of resume filename path-traversal sanitization.
3. Hypothesis fuzzing of Cloudflare R2 URI validation.
4. Hypothesis fuzzing of RapidFuzz skill matching partition invariants.
5. Tenant-scoped JSON cache isolation (Redis/in-memory fallback).
6. Branded PDF exports (NYC LL144 Bias Audit Certificate & Candidate Dossier) + cross-tenant 404 isolation.
"""
import os
import sys
import types
import uuid

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from hypothesis import given
from hypothesis import settings as h_settings
from hypothesis import strategies as st
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from api.routes.auth import get_current_user  # noqa: E402
from api.routes.candidate_portal import match_skills_fuzzy  # noqa: E402
from api.routes.candidates import _sanitize_upload_filename  # noqa: E402
from api.routes.candidates import router as candidates_router  # noqa: E402
from api.routes.compliance import router as compliance_router  # noqa: E402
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
from services.pdf_report_service import build_bias_audit_pdf, build_candidate_dossier_pdf  # noqa: E402
from services.privacy_service import is_domain_or_company_blocked  # noqa: E402
from services.r2_storage import parse_r2_uri  # noqa: E402
from services.redis_service import (  # noqa: E402
    clear_in_memory_tenant_cache,
    tenant_cache_delete,
    tenant_cache_get_json,
    tenant_cache_set_json,
)


# ── 1. Hypothesis Property-Based Security Fuzzing ─────────────────────────────
@h_settings(max_examples=75, deadline=None)
@given(
    blacklist=st.lists(st.text(max_size=40), max_size=8),
    emp_domain=st.one_of(st.none(), st.text(max_size=40)),
    emp_name=st.one_of(st.none(), st.text(max_size=40)),
    emp_email=st.one_of(st.none(), st.text(max_size=40)),
)
def test_fuzz_privacy_shield_never_crashes_and_returns_bool(blacklist, emp_domain, emp_name, emp_email):
    res = is_domain_or_company_blocked(
        hide_from_companies=blacklist,
        employer_domain=emp_domain,
        employer_name=emp_name,
        employer_email=emp_email,
    )
    assert isinstance(res, bool)


@h_settings(max_examples=75, deadline=None)
@given(
    domain_label=st.from_regex(r"[a-z]{3,12}", fullmatch=True),
    sub_label=st.from_regex(r"[a-z]{2,8}", fullmatch=True),
)
def test_fuzz_privacy_shield_always_blocks_exact_and_subdomains(domain_label, sub_label):
    root_domain = f"{domain_label}.com"
    assert is_domain_or_company_blocked([root_domain], employer_domain=root_domain) is True
    assert is_domain_or_company_blocked([root_domain], employer_domain=f"{sub_label}.{root_domain}") is True
    assert is_domain_or_company_blocked([root_domain], employer_email=f"recruiter@{sub_label}.{root_domain}") is True


@h_settings(max_examples=100, deadline=None)
@given(raw_name=st.text(max_size=120))
def test_fuzz_sanitize_upload_filename_prevents_traversal_and_control_chars(raw_name):
    cleaned = _sanitize_upload_filename(raw_name)
    assert len(cleaned) > 0
    assert "/" not in cleaned
    assert "\\" not in cleaned
    assert "\x00" not in cleaned
    assert "\r" not in cleaned
    assert "\n" not in cleaned
    assert not cleaned.startswith(".")


@h_settings(max_examples=75, deadline=None)
@given(
    bucket=st.from_regex(r"[a-z0-9-]{3,16}", fullmatch=True),
    segment=st.from_regex(r"[a-z0-9_.-]{1,16}", fullmatch=True),
)
def test_fuzz_r2_uri_rejects_traversal_and_accepts_safe_keys(bucket, segment):
    # Path traversal and null bytes must always return None
    assert parse_r2_uri(f"r2://{bucket}/../{segment}") is None
    assert parse_r2_uri(f"r2://{bucket}/resumes/../../etc/passwd") is None
    assert parse_r2_uri(f"r2://{bucket}/resumes/{segment}\x00.pdf") is None
    assert parse_r2_uri(f"https://{bucket}/resumes/{segment}") is None

    if segment not in (".", "..") and ".." not in segment:
        parsed = parse_r2_uri(f"r2://{bucket}/resumes/{segment}")
        assert parsed == (bucket, f"resumes/{segment}")


@h_settings(max_examples=75, deadline=None)
@given(
    cand_skills=st.lists(st.text(min_size=1, max_size=24), max_size=10),
    job_skills=st.lists(st.text(min_size=1, max_size=24), max_size=10),
)
def test_fuzz_skill_matching_partitions_job_skills_cleanly(cand_skills, job_skills):
    matched, gaps = match_skills_fuzzy(cand_skills, job_skills)
    expected_unique = list(dict.fromkeys(s.strip().lower() for s in job_skills if s and s.strip()))
    assert set(matched).isdisjoint(set(gaps))
    assert len(matched) + len(gaps) == len(expected_unique)
    assert set(matched) | set(gaps) == set(expected_unique)


# ── 2. Tenant-Scoped JSON Cache Isolation ─────────────────────────────────────
@pytest.mark.asyncio
async def test_tenant_cache_strict_isolation_and_invalidation():
    clear_in_memory_tenant_cache()
    tid_a = str(uuid.uuid4())
    tid_b = str(uuid.uuid4())

    with pytest.raises(ValueError):
        await tenant_cache_set_json("", "adverse_impact", {"x": 1})

    await tenant_cache_set_json(tid_a, "adverse_impact", {"tenant": "A", "compliant": True}, subkey="all", ttl_seconds=60)
    await tenant_cache_set_json(tid_b, "adverse_impact", {"tenant": "B", "compliant": False}, subkey="all", ttl_seconds=60)

    val_a = await tenant_cache_get_json(tid_a, "adverse_impact", "all")
    val_b = await tenant_cache_get_json(tid_b, "adverse_impact", "all")
    assert isinstance(val_a, dict) and val_a["tenant"] == "A"
    assert isinstance(val_b, dict) and val_b["tenant"] == "B"

    await tenant_cache_delete(tid_a, "adverse_impact", "all")
    assert await tenant_cache_get_json(tid_a, "adverse_impact", "all") is None
    val_b_after = await tenant_cache_get_json(tid_b, "adverse_impact", "all")
    assert isinstance(val_b_after, dict) and val_b_after["tenant"] == "B"
    clear_in_memory_tenant_cache()


# ── 3. Pure-Python PDF Generation & Cross-Tenant Endpoint Isolation ───────────
def test_pdf_report_builders_generate_valid_pdf_headers():
    bias_pdf = build_bias_audit_pdf(
        tenant_name="Acme Talent Labs",
        report_data={
            "compliant": True,
            "policy_summary": "All cohorts exceed 80% 4/5ths threshold",
            "groups": [
                {
                    "group": "LinkedIn",
                    "total": 20,
                    "selected": 10,
                    "selection_rate": 0.5,
                    "adverse_impact_ratio": 1.0,
                    "violates_four_fifths_rule": False,
                },
                {
                    "group": "Direct Upload",
                    "total": 20,
                    "selected": 9,
                    "selection_rate": 0.45,
                    "adverse_impact_ratio": 0.9,
                    "violates_four_fifths_rule": False,
                },
            ],
        },
        job_title="Staff Platform Engineer",
    )
    assert bias_pdf.startswith(b"%PDF-")
    assert len(bias_pdf) > 800

    dossier_pdf = build_candidate_dossier_pdf(
        tenant_name="Acme Talent Labs",
        candidate_data={
            "first_name": "Linus",
            "last_name": "Torvalds",
            "email": "linus@example.com",
            "title": "Principal Systems Architect",
            "current_company": "Linux Foundation",
            "location": "Portland, OR",
            "experience_years": 25,
            "score": 97.5,
            "status": "interviewing",
            "ai_summary": "Deep kernel & distributed systems leadership — exceptional match.",
            "skills": ["C", "Linux", "Git", "Distributed Systems"],
        },
        notes=["Strong technical deep-dive on systems scalability."],
        interviews=[{"scheduled_date": "2026-08-12", "scheduled_time": "2:00 PM"}],
        job_title="Principal Kernel Engineer",
    )
    assert dossier_pdf.startswith(b"%PDF-")
    assert len(dossier_pdf) > 800


@pytest_asyncio.fixture
async def sprint_b_api_ctx():
    clear_in_memory_tenant_cache()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with session_factory() as db:
        tenant_a = Tenant(id=uuid.uuid4(), name="Alpha Recruiting", domain="alpha.test")
        tenant_b = Tenant(id=uuid.uuid4(), name="Beta Staffing", domain="beta.test")
        db.add_all([tenant_a, tenant_b])

        user_a = User(
            id=uuid.uuid4(),
            tenant_id=tenant_a.id,
            email="alice@alpha.test",
            full_name="Alice Recruiter",
            hashed_password="x",
            role=UserRole.RECRUITER,
            is_active=True,
        )
        user_b = User(
            id=uuid.uuid4(),
            tenant_id=tenant_b.id,
            email="bob@beta.test",
            full_name="Bob Recruiter",
            hashed_password="x",
            role=UserRole.RECRUITER,
            is_active=True,
        )
        db.add_all([user_a, user_b])

        job_a = Job(id=uuid.uuid4(), tenant_id=tenant_a.id, title="Staff AI Engineer", is_active=True)
        db.add(job_a)

        b2c_cand = Candidate(
            id=uuid.uuid4(),
            tenant_id=None,
            first_name="Katherine",
            last_name="Johnson",
            email="katherine@portal.test",
            title="Orbital Systems Engineer",
            skills=["Python", "Astrodynamics"],
            score=95.0,
            status=CandidateStatus.APPLIED,
        )
        db.add(b2c_cand)
        db.add(
            JobCandidate(
                id=uuid.uuid4(),
                tenant_id=tenant_a.id,
                job_id=job_a.id,
                candidate_id=b2c_cand.id,
                status=CandidateStatus.SCREENED,
                match_score=96.0,
                notes="Tenant Alpha private note",
                applied_by_candidate=True,
            )
        )
        await db.commit()
        state = types.SimpleNamespace(
            current_user=user_a,
            user_a=user_a,
            user_b=user_b,
            b2c_cand=b2c_cand,
            job_a=job_a,
        )

    app = FastAPI()
    app.include_router(candidates_router, prefix="/api/v1/candidates")
    app.include_router(compliance_router, prefix="/api/v1")

    async def _override_db():
        async with session_factory() as s:
            yield s

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: state.current_user

    yield app, state
    clear_in_memory_tenant_cache()
    await engine.dispose()


@pytest.mark.asyncio
async def test_pdf_endpoints_enforce_tenant_isolation(sprint_b_api_ctx):
    app, state = sprint_b_api_ctx
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Tenant A downloads Bias Audit PDF
        bias_res = await client.get("/api/v1/compliance/adverse-impact/pdf")
        assert bias_res.status_code == 200
        assert bias_res.headers["content-type"] == "application/pdf"
        assert bias_res.content.startswith(b"%PDF-")

        # 2. Tenant A downloads Hiring-Manager Dossier PDF for B2C applicant
        dossier_res = await client.get(f"/api/v1/candidates/{state.b2c_cand.id}/dossier/pdf")
        assert dossier_res.status_code == 200
        assert dossier_res.headers["content-type"] == "application/pdf"
        assert dossier_res.content.startswith(b"%PDF-")

        # 3. Tenant B is strictly blocked (404) from Tenant A's B2C applicant dossier
        state.current_user = state.user_b
        blocked_res = await client.get(f"/api/v1/candidates/{state.b2c_cand.id}/dossier/pdf")
        assert blocked_res.status_code == 404
