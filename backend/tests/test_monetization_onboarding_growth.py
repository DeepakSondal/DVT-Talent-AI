"""
Monetization, Onboarding & Growth — Backend Unit & Integration Tests
Covers:
1. Default subscription plan seeding (Starter $49, Growth $149, Enterprise $399, Top-Up $29).
2. Weighted credit calculation (lean=5, full=15), atomic deduction, HTTP 402 on insufficient balance, and crash auto-refund.
3. Growth/Enterprise BYOK eligibility gate (Free/Starter blocked 403; Growth/Enterprise 0-credit BYOK waiver).
4. Monthly renewal 2x credit cap vs uncapped one-time Top-Up Pack stacking.
5. Disposable email domain blocking for recruiter trial signups.
6. Public unauthenticated GET /api/v1/jobs/public/{job_id} (active only, zero private PII).
"""
import os
import sys
import uuid
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from api.routes.billing import WebhookSyncRequest, _process_webhook_sync  # noqa: E402
from api.routes.jobs import router as jobs_router  # noqa: E402
from db.models import (  # noqa: E402
    Base,
    Company,
    Job,
    SubscriptionPlan,
    Tenant,
    get_db,
)
from services import billing_service as bs  # noqa: E402


def test_weighted_swarm_credit_cost_and_disposable_email_filter():
    assert bs.compute_swarm_credit_cost(None) == 5
    assert bs.compute_swarm_credit_cost(["sourcing", "critic"]) == 5
    assert bs.compute_swarm_credit_cost(["discovery", "sourcing", "critic"]) == 9
    assert bs.compute_swarm_credit_cost(["discovery", "sourcing", "critic", "outreach", "screening", "analytics"]) == 15

    assert bs.is_disposable_email("founder@mailinator.com") is True
    assert bs.is_disposable_email("test@sub.yopmail.com") is True
    assert bs.is_disposable_email("recruiter@acme.com") is False
    assert bs.is_disposable_email("recruiter@gmail.com") is False


@pytest_asyncio.fixture
async def billing_db(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    import db.models as db_models
    monkeypatch.setattr(db_models, "AsyncSessionLocal", session_factory)

    yield session_factory
    await engine.dispose()


@pytest.mark.asyncio
async def test_plan_seeding_renewal_2x_cap_and_uncapped_topup(billing_db):
    async with billing_db() as session:
        created = await bs.seed_default_subscription_plans(session)
        assert created == 4
        # Idempotent re-seed creates 0 duplicates
        assert await bs.seed_default_subscription_plans(session) == 0

        starter_id = bs.DEFAULT_SUBSCRIPTION_PLANS[0]["id"]
        topup_id = bs.DEFAULT_SUBSCRIPTION_PLANS[3]["id"]

        tenant = Tenant(id=uuid.uuid4(), name="Acme Hiring", domain="acme.test", credits_balance=400)
        session.add(tenant)
        await session.commit()

        # Recurring Starter renewal (250/mo) caps balance at 2x = 500 (adds 100, not 250)
        res_renew = await _process_webhook_sync(
            WebhookSyncRequest(
                event_type="subscription.active",
                payment_id="pay_renew_1",
                metadata={"tenant_id": str(tenant.id), "plan_id": str(starter_id)},
            ),
            session,
        )
        assert res_renew["credits_balance"] == 500
        assert res_renew["credits_granted"] == 100

        # One-time Top-Up Pack (150 cr) stacks ABOVE the 2x cap without expiring
        res_topup = await _process_webhook_sync(
            WebhookSyncRequest(
                event_type="payment.succeeded",
                payment_id="pay_topup_1",
                metadata={"tenant_id": str(tenant.id), "plan_id": str(topup_id)},
            ),
            session,
        )
        assert res_topup["credits_balance"] == 650
        assert res_topup["credits_granted"] == 150


@pytest.mark.asyncio
async def test_charge_402_refund_and_byok_waiver(billing_db, monkeypatch):
    async with billing_db() as session:
        await bs.seed_default_subscription_plans(session)
        growth_plan = await session.get(SubscriptionPlan, bs.DEFAULT_SUBSCRIPTION_PLANS[1]["id"])
        assert growth_plan is not None

        starter_tenant = Tenant(id=uuid.uuid4(), name="Free Trial Co", domain="trial.test", credits_balance=4)
        growth_tenant = Tenant(
            id=uuid.uuid4(),
            name="Growth Co",
            domain="growth.test",
            credits_balance=20,
            subscription_plan_id=growth_plan.id,
        )
        session.add_all([starter_tenant, growth_tenant])
        await session.commit()

        assert await bs.is_tenant_byok_eligible(str(starter_tenant.id), session) is False
        assert await bs.is_tenant_byok_eligible(str(growth_tenant.id), session) is True

    # 1. Free/Starter tenant with 4 credits trying to run 5-credit Lean Swarm gets HTTP 402
    with pytest.raises(HTTPException) as exc_info:
        await bs.charge_ai_credits_or_402(str(starter_tenant.id), amount=5, description="Lean Swarm")
    assert exc_info.value.status_code == 402
    detail = exc_info.value.detail
    assert isinstance(detail, dict)
    assert detail["required"] == 5
    assert detail["available"] == 4

    # 2. Charging 2 credits succeeds, and refund restores balance back to 4
    charged = await bs.charge_ai_credits_or_402(str(starter_tenant.id), amount=2, description="Screening")
    assert charged == 2
    assert await bs.refund_credits(str(starter_tenant.id), amount=2, description="Auto-refund") is True
    async with billing_db() as session:
        refreshed = await session.get(Tenant, starter_tenant.id)
        assert refreshed is not None and refreshed.credits_balance == 4

    # 3. Growth tenant with active BYOK key pays 0 credits
    import agents.pydantic_config as pc
    monkeypatch.setattr(
        pc,
        "resolve_tenant_api_keys",
        AsyncMock(return_value={"openai_key": "sk-tenant-byok", "anthropic_key": None, "serper_key": None}),
    )
    waived = await bs.charge_ai_credits_or_402(str(growth_tenant.id), amount=15, description="Full Swarm")
    assert waived == 0
    async with billing_db() as session:
        refreshed_g = await session.get(Tenant, growth_tenant.id)
        assert refreshed_g is not None and refreshed_g.credits_balance == 20


@pytest.mark.asyncio
async def test_public_job_endpoint_exposes_active_job_without_auth_and_hides_inactive(billing_db):
    async with billing_db() as session:
        tenant = Tenant(id=uuid.uuid4(), name="Nebula Robotics", domain="nebula.test", sender_email="secret-hr@nebula.test")
        session.add(tenant)
        await session.flush()

        comp = Company(id=uuid.uuid4(), tenant_id=tenant.id, name="Nebula Labs")
        session.add(comp)
        await session.flush()

        active_job = Job(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            company_id=comp.id,
            title="Staff Robotics Engineer",
            location="Remote",
            remote=True,
            salary_min=190000,
            salary_max=240000,
            skills_required=["Rust", "ROS2", "C++"],
            is_active=True,
        )
        inactive_job = Job(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            title="Closed Role",
            is_active=False,
        )
        session.add_all([active_job, inactive_job])
        await session.commit()

    app = FastAPI()
    app.include_router(jobs_router, prefix="/api/v1/jobs")

    async def _override_db():
        async with billing_db() as s:
            yield s

    app.dependency_overrides[get_db] = _override_db

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res_ok = await client.get(f"/api/v1/jobs/public/{active_job.id}")
        assert res_ok.status_code == 200
        body = res_ok.json()
        assert body["title"] == "Staff Robotics Engineer"
        assert body["company_name"] == "Nebula Labs"
        assert "secret-hr@nebula.test" not in res_ok.text
        assert "tenant_id" not in body

        res_closed = await client.get(f"/api/v1/jobs/public/{inactive_job.id}")
        assert res_closed.status_code == 404


@pytest.mark.asyncio
async def test_tenants_me_and_billing_credits_plan_name_parity(billing_db):
    from types import SimpleNamespace

    from api.routes.auth import get_current_user
    from api.routes.billing import router as billing_router
    from api.routes.tenants import router as tenants_router

    async with billing_db() as session:
        await bs.seed_default_subscription_plans(session)
        growth_id = bs.DEFAULT_SUBSCRIPTION_PLANS[1]["id"]
        free_t = Tenant(id=uuid.uuid4(), name="Free Co", domain="free.test", subscription_plan="starter", credits_balance=50)
        legacy_ent_t = Tenant(id=uuid.uuid4(), name="Ent Co", domain="ent.test", subscription_plan="enterprise", credits_balance=100)
        linked_growth_t = Tenant(id=uuid.uuid4(), name="Growth Co", domain="g.test", subscription_plan_id=growth_id, credits_balance=1000)
        session.add_all([free_t, legacy_ent_t, linked_growth_t])
        await session.commit()

    async def _check_pair(tid: uuid.UUID, expected_plan: str):
        app = FastAPI()
        app.include_router(tenants_router, prefix="/api/v1/tenants")
        app.include_router(billing_router, prefix="/api/v1/billing")

        async def _override_db():
            async with billing_db() as s:
                yield s

        app.dependency_overrides[get_db] = _override_db
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
            id=uuid.uuid4(), tenant_id=tid, role="admin", is_superadmin=False
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            t_res = await client.get("/api/v1/tenants/me")
            b_res = await client.get("/api/v1/billing/credits")
            assert t_res.status_code == 200 and b_res.status_code == 200
            assert t_res.json()["plan"] == expected_plan
            assert b_res.json()["plan"] == expected_plan

    await _check_pair(free_t.id, "Free")
    await _check_pair(legacy_ent_t.id, "Enterprise")
    await _check_pair(linked_growth_t.id, "Growth")
