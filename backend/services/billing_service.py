"""
DVT Talent AI — Credit Metering, Auto-Refund, BYOK Eligibility & Plan Seeding Service
Enforces hybrid subscription + weighted AI credit deductions with atomic row locking,
automatic crash refunds, Growth/Enterprise BYOK 0-credit waivers, and disposable-email guards.
"""
import os
import uuid
from typing import Any, Dict, List, Optional, Sequence, cast

import structlog
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

log = structlog.get_logger(__name__)


class InsufficientCreditsError(Exception):
    """Raised when a tenant does not have enough credits to run an agent."""

    def __init__(self, message: str, available: int = 0, required: int = 1) -> None:
        super().__init__(message)
        self.available = available
        self.required = required


# ── Weighted AI Action Credit Costs ──────────────────────────────────────────
CREDIT_COSTS: Dict[str, int] = {
    "lean_swarm": 5,
    "full_swarm": 15,
    "sourcing": 3,
    "discovery": 3,
    "screening": 2,
    "outreach": 1,
}

BYOK_ELIGIBLE_PLANS = {"growth", "enterprise"}

DISPOSABLE_EMAIL_DOMAINS = frozenset({
    "10minutemail.com",
    "10minutemail.net",
    "dispostable.com",
    "fakeinbox.com",
    "getairmail.com",
    "getnada.com",
    "guerrillamail.com",
    "guerrillamail.net",
    "guerrillamail.org",
    "maildrop.cc",
    "mailinator.com",
    "mailnesia.com",
    "mintemail.com",
    "mohmal.com",
    "mytemp.email",
    "sharklasers.com",
    "temp-mail.io",
    "temp-mail.org",
    "tempmail.com",
    "tempmail.net",
    "throwaway.email",
    "trashmail.com",
    "trashmail.de",
    "yopmail.com",
    "yopmail.fr",
    "yopmail.net",
})

DEFAULT_SUBSCRIPTION_PLANS: List[Dict[str, Any]] = [
    {
        "id": uuid.uuid5(uuid.NAMESPACE_DNS, "dvttalent.com/plans/starter"),
        "name": "Starter",
        "env_product_key": "DODO_PRODUCT_STARTER",
        "fallback_product_id": "prod_starter",
        "credits_per_month": 250,
        "price_usd_cents": 4900,
        "is_one_time": False,
        "features": [
            "250 AI Sourcing & Outreach Credits / mo",
            "AI Candidate Matching & Scoring",
            "Unlimited Resume Uploads & Kanban ATS",
            "Standard Email Outreach Sequences",
            "Single Team Workspace",
        ],
    },
    {
        "id": uuid.uuid5(uuid.NAMESPACE_DNS, "dvttalent.com/plans/growth"),
        "name": "Growth",
        "env_product_key": "DODO_PRODUCT_GROWTH",
        "fallback_product_id": "prod_growth",
        "credits_per_month": 1000,
        "price_usd_cents": 14900,
        "is_one_time": False,
        "features": [
            "1,000 AI Credits / mo (rolls over up to 2x)",
            "BYOK API Keys Unlocked (0-credit runs)",
            "Multi-channel Outreach & Tiptap Templates",
            "Automated Ghost-Job Verification",
            "Team Permissions, Roles & CSV/PDF Exports",
        ],
    },
    {
        "id": uuid.uuid5(uuid.NAMESPACE_DNS, "dvttalent.com/plans/enterprise"),
        "name": "Enterprise",
        "env_product_key": "DODO_PRODUCT_ENTERPRISE",
        "fallback_product_id": "prod_enterprise",
        "credits_per_month": 5000,
        "price_usd_cents": 39900,
        "is_one_time": False,
        "features": [
            "5,000 AI Credits / mo (rolls over up to 2x)",
            "BYOK API Keys Unlocked (0-credit runs)",
            "Custom ATS & Webhook Integrations",
            "NYC LL144 Bias Audit Certificates & SLA",
            "Unlimited Team Seat Licenses",
        ],
    },
    {
        "id": uuid.uuid5(uuid.NAMESPACE_DNS, "dvttalent.com/plans/topup-150"),
        "name": "Credit Top-Up Pack",
        "env_product_key": "DODO_PRODUCT_TOPUP",
        "fallback_product_id": "prod_topup_150",
        "credits_per_month": 150,
        "price_usd_cents": 2900,
        "is_one_time": True,
        "features": [
            "150 One-Time AI Credits",
            "Never Expires & Stacks With Any Plan",
            "Instant Top-Up via Dodo Payments or UPI",
        ],
    },
]


def is_disposable_email(email: Optional[str]) -> bool:
    """Return True if the email belongs to a known disposable/throwaway domain."""
    if not email or "@" not in email:
        return False
    domain = email.strip().lower().rsplit("@", 1)[-1]
    if domain in DISPOSABLE_EMAIL_DOMAINS:
        return True
    return any(domain.endswith("." + d) for d in DISPOSABLE_EMAIL_DOMAINS)


def compute_swarm_credit_cost(enabled_stages: Optional[Sequence[str]] = None) -> int:
    """Compute weighted credit cost based on selected swarm stages."""
    if not enabled_stages:
        return CREDIT_COSTS["lean_swarm"]
    unique_stages = {str(s).strip().lower() for s in enabled_stages if str(s).strip()}
    if not unique_stages or unique_stages <= {"sourcing", "critic"}:
        return CREDIT_COSTS["lean_swarm"]
    if len(unique_stages) >= 5:
        return CREDIT_COSTS["full_swarm"]
    return min(CREDIT_COSTS["full_swarm"], max(CREDIT_COSTS["sourcing"], len(unique_stages) * 3))


async def seed_default_subscription_plans(db: Optional[AsyncSession] = None) -> int:
    """Idempotently ensure Starter, Growth, Enterprise, and Credit Top-Up Pack exist in subscription_plans."""
    from db.models import AsyncSessionLocal, SubscriptionPlan

    async def _seed(session: AsyncSession) -> int:
        created = 0
        for spec in DEFAULT_SUBSCRIPTION_PLANS:
            existing = (
                await session.execute(
                    select(SubscriptionPlan).where(
                        (SubscriptionPlan.id == spec["id"]) | (SubscriptionPlan.name == spec["name"])
                    )
                )
            ).scalar_one_or_none()
            prod_id = os.getenv(spec["env_product_key"], "").strip() or spec["fallback_product_id"]
            if existing is None:
                session.add(
                    SubscriptionPlan(
                        id=spec["id"],
                        name=spec["name"],
                        stripe_price_id=prod_id,
                        credits_per_month=spec["credits_per_month"],
                        price_usd_cents=spec["price_usd_cents"],
                        is_one_time=spec["is_one_time"],
                        is_active=True,
                        features=spec["features"],
                    )
                )
                created += 1
            elif os.getenv(spec["env_product_key"], "").strip() and existing.stripe_price_id != prod_id:
                setattr(existing, "stripe_price_id", prod_id)
        await session.commit()
        return created

    if db is not None:
        return await _seed(db)
    async with AsyncSessionLocal() as session:
        return await _seed(session)


async def resolve_tenant_plan_name(tenant: Any, db: AsyncSession) -> str:
    """Resolve the canonical display plan name consistently across /tenants/me and /billing/credits."""
    from db.models import SubscriptionPlan

    if getattr(tenant, "subscription_plan_id", None):
        plan = await db.get(SubscriptionPlan, tenant.subscription_plan_id)
        if plan and getattr(plan, "name", None):
            return str(plan.name)
    legacy_plan = str(getattr(tenant, "subscription_plan", "") or "").strip().lower()
    if legacy_plan in BYOK_ELIGIBLE_PLANS:
        return "Enterprise" if legacy_plan == "enterprise" else "Growth"
    return "Free"


async def is_tenant_byok_eligible(tenant_id: str, db: Optional[AsyncSession] = None) -> bool:
    """Return True if the tenant is on Growth or Enterprise (or an active BYOK-eligible tier)."""
    from db.models import AsyncSessionLocal, SubscriptionPlan, Tenant

    try:
        t_uuid = uuid.UUID(str(tenant_id))
    except (ValueError, TypeError):
        return False

    async def _check(session: AsyncSession) -> bool:
        tenant = await session.get(Tenant, t_uuid)
        if not tenant:
            return False
        if tenant.subscription_plan_id:
            plan = await session.get(SubscriptionPlan, tenant.subscription_plan_id)
            if plan and str(plan.name or "").strip().lower() in BYOK_ELIGIBLE_PLANS:
                return True
        legacy_plan = str(getattr(tenant, "subscription_plan", "") or "").strip().lower()
        return legacy_plan in BYOK_ELIGIBLE_PLANS

    if db is not None:
        return await _check(db)
    async with AsyncSessionLocal() as session:
        return await _check(session)


async def tenant_has_active_byok(tenant_id: str, require_serper: bool = False) -> bool:
    """Return True when a Growth/Enterprise tenant has configured its own BYOK LLM/Serper key."""
    if not await is_tenant_byok_eligible(tenant_id):
        return False
    try:
        from agents.pydantic_config import resolve_tenant_api_keys

        keys = await resolve_tenant_api_keys(tenant_id)
    except Exception as exc:
        log.debug("byok_key_lookup_skipped", tenant_id=tenant_id, error=str(exc))
        return False

    if require_serper:
        return bool(keys.get("serper_key"))
    return bool(keys.get("openai_key") or keys.get("anthropic_key"))


async def deduct_credits(
    tenant_id: str,
    amount: int = 1,
    description: str = "Agent task",
) -> bool:
    """
    Atomically deducts `amount` credits from the tenant's balance with row locking.
    Logs the debit in CreditTransaction.
    Raises InsufficientCreditsError if balance is insufficient.
    """
    if amount <= 0:
        return True
    try:
        from db.models import AsyncSessionLocal, CreditTransaction, CreditTransactionType, Tenant

        async with AsyncSessionLocal() as session:
            t_uuid = uuid.UUID(tenant_id)
            result = await session.execute(
                select(Tenant).where(Tenant.id == t_uuid).with_for_update()
            )
            tenant: Optional[Tenant] = result.scalar_one_or_none()

            if not tenant:
                log.warning("credit_deduction_tenant_not_found", tenant_id=tenant_id)
                return False

            current_balance = int(cast(Any, tenant.credits_balance) or 0)
            if current_balance < amount:
                log.warning(
                    "insufficient_credits",
                    tenant_id=tenant_id,
                    balance=current_balance,
                    required=amount,
                )
                raise InsufficientCreditsError(
                    f"Insufficient credits: {current_balance} available, {amount} required.",
                    available=current_balance,
                    required=amount,
                )

            setattr(tenant, "credits_balance", current_balance - amount)
            tx = CreditTransaction(
                tenant_id=tenant.id,
                amount=-amount,
                type=CreditTransactionType.DEBIT,
                description=description,
            )
            session.add(tx)
            await session.commit()

            log.info(
                "credits_deducted",
                tenant_id=tenant_id,
                amount=amount,
                new_balance=tenant.credits_balance,
                description=description,
            )
            return True

    except InsufficientCreditsError:
        raise
    except Exception as e:
        log.error("credit_deduction_db_error", error=str(e), tenant_id=tenant_id)
        return False


async def refund_credits(
    tenant_id: str,
    amount: int,
    description: str = "Auto-refund: AI provider failure",
) -> bool:
    """Atomically refunds previously deducted credits when an AI run fails before producing output."""
    if amount <= 0:
        return True
    try:
        from db.models import AsyncSessionLocal, CreditTransaction, CreditTransactionType, Tenant

        async with AsyncSessionLocal() as session:
            t_uuid = uuid.UUID(tenant_id)
            result = await session.execute(
                select(Tenant).where(Tenant.id == t_uuid).with_for_update()
            )
            tenant: Optional[Tenant] = result.scalar_one_or_none()
            if not tenant:
                return False

            current_balance = int(cast(Any, tenant.credits_balance) or 0)
            setattr(tenant, "credits_balance", current_balance + amount)
            tx = CreditTransaction(
                tenant_id=tenant.id,
                amount=amount,
                type=CreditTransactionType.CREDIT,
                description=description,
            )
            session.add(tx)
            await session.commit()
            log.info("credits_refunded", tenant_id=tenant_id, amount=amount, new_balance=tenant.credits_balance)
            return True
    except Exception as exc:
        log.error("credit_refund_db_error", error=str(exc), tenant_id=tenant_id)
        return False


async def charge_ai_credits_or_402(
    tenant_id: str,
    amount: int,
    description: str,
    require_serper: bool = False,
) -> int:
    """
    Charge weighted AI credits unless the tenant is Growth/Enterprise with active BYOK keys.
    Returns the exact number of credits actually deducted (0 if BYOK-waived).
    Raises HTTP 402 Payment Required with structured payload when balance is insufficient.
    """
    if amount <= 0:
        return 0
    if await tenant_has_active_byok(tenant_id, require_serper=require_serper):
        log.info("credits_waived_byok", tenant_id=tenant_id, waived_amount=amount, description=description)
        return 0

    try:
        deducted = await deduct_credits(tenant_id, amount=amount, description=description)
        return amount if deducted else 0
    except InsufficientCreditsError as exc:
        raise HTTPException(
            status_code=402,
            detail={
                "code": "insufficient_credits",
                "message": str(exc),
                "required": exc.required,
                "available": exc.available,
                "upgrade_url": "/dashboard/billing",
            },
        ) from exc
