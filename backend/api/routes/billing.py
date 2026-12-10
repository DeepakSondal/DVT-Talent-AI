"""
DVT Talent AI — Dodo Payments Billing API
Handles subscription plans, Dodo Payments Checkout, Customer Portal, and Webhook Sync.
Replaces Stripe with Dodo Payments.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, cast
from urllib.parse import quote, urlparse

import httpx
import structlog
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.middleware.rate_limit import enforce_endpoint_rate_limit, get_real_client_ip
from api.routes.auth import get_current_user, require_superadmin
from config import settings
from db.models import (
    CreditTransaction,
    CreditTransactionType,
    SubscriptionPlan,
    Tenant,
    User,
    get_db,
)
from services.billing_service import seed_default_subscription_plans

log = structlog.get_logger(__name__)
router = APIRouter()


def _resolve_safe_return_url(raw_url: Optional[str], default_path: str) -> str:
    """Ensure checkout/portal return URLs stay within the configured frontend origin to prevent open redirects."""
    default_url = f"{settings.frontend_url.rstrip('/')}{default_path}"
    if not raw_url:
        return default_url
    cleaned = raw_url.strip()
    if cleaned.startswith("/") and not cleaned.startswith("//"):
        return f"{settings.frontend_url.rstrip('/')}{cleaned}"
    parsed = urlparse(cleaned)
    frontend_parsed = urlparse(settings.frontend_url)
    if parsed.scheme in ("http", "https") and parsed.netloc and parsed.netloc == frontend_parsed.netloc:
        return cleaned
    raise HTTPException(status_code=400, detail="Invalid return URL: must match application frontend origin")

def _get_dodo_api_key() -> str:
    return (getattr(settings, "dodo_payments_api_key", "") or os.getenv("DODO_PAYMENTS_API_KEY", "")).strip()


def _get_dodo_base_url() -> str:
    env = (getattr(settings, "dodo_payments_environment", "") or os.getenv("DODO_PAYMENTS_ENVIRONMENT", "test")).strip().lower()
    return "https://api.dodopayments.com" if env == "live" else "https://test.dodopayments.com"


def _get_merchant_upi_config() -> Dict[str, Any]:
    upi_id = (getattr(settings, "merchant_upi_id", "") or os.getenv("MERCHANT_UPI_ID", "")).strip()
    upi_number = (getattr(settings, "merchant_upi_number", "") or os.getenv("MERCHANT_UPI_NUMBER", "")).strip()
    payee_name = (getattr(settings, "merchant_upi_payee_name", "") or os.getenv("MERCHANT_UPI_PAYEE_NAME", "DVT Talent AI")).strip() or "DVT Talent AI"
    rate = int(getattr(settings, "usd_to_inr_rate", 86) or 86)
    return {
        "upi_id": upi_id,
        "upi_number": upi_number,
        "payee_name": payee_name,
        "usd_to_inr_rate": rate,
    }


def _build_upi_checkout_details(plan: SubscriptionPlan, session_id: str) -> Optional[Dict[str, Any]]:
    cfg = _get_merchant_upi_config()
    if not cfg["upi_id"] and not cfg["upi_number"]:
        return None
    price_cents = int(getattr(plan, "price_usd_cents", 0) or 0)
    credits_per_month = int(getattr(plan, "credits_per_month", 0) or 0)
    amount_usd = round(price_cents / 100.0, 2)
    amount_inr = max(1, int(round(amount_usd * cfg["usd_to_inr_rate"])))
    pa = cfg["upi_id"] or f"{cfg['upi_number']}@upi"
    note = f"DVT {plan.name} ({credits_per_month} credits)"
    query = (
        f"pa={quote(pa, safe='@._-')}"
        f"&pn={quote(cfg['payee_name'])}"
        f"&am={amount_inr:.2f}"
        f"&cu=INR"
        f"&tn={quote(note)}"
        f"&tr={quote(session_id)}"
    )
    return {
        "upi_id": cfg["upi_id"],
        "upi_number": cfg["upi_number"],
        "payee_name": cfg["payee_name"],
        "plan_id": str(plan.id),
        "plan_name": plan.name,
        "credits": credits_per_month,
        "amount_usd": amount_usd,
        "amount_inr": amount_inr,
        "upi_uri": f"upi://pay?{query}",
        "gpay_uri": f"tez://upi/pay?{query}",
        "reference_id": session_id,
    }


SUPPORTED_PAYMENT_METHOD_TYPES = ("google_pay", "apple_pay", "credit", "debit", "upi_intent")
DEFAULT_PAYMENT_METHOD_TYPES = ["google_pay", "apple_pay", "credit", "debit", "upi_intent"]


# ── Schemas ──────────────────────────────────────────────────────────────────
class CheckoutRequest(BaseModel):
    plan_id: str
    success_url: Optional[str] = None
    cancel_url: Optional[str] = None
    payment_method: Optional[str] = None
    allowed_payment_method_types: Optional[List[str]] = None


class UpiConfirmRequest(BaseModel):
    plan_id: str
    utr_number: str
    session_id: Optional[str] = None


def _resolve_allowed_payment_methods(req: CheckoutRequest) -> List[str]:
    if req.allowed_payment_method_types is not None:
        if not req.allowed_payment_method_types:
            raise HTTPException(status_code=400, detail="allowed_payment_method_types cannot be empty")
        resolved: List[str] = []
        for raw_m in req.allowed_payment_method_types:
            m = (raw_m or "").strip().lower()
            if m not in SUPPORTED_PAYMENT_METHOD_TYPES:
                raise HTTPException(status_code=400, detail=f"Unsupported payment method type: {raw_m}")
            if m not in resolved:
                resolved.append(m)
        return resolved

    if req.payment_method:
        pm = req.payment_method.strip().lower()
        if pm not in SUPPORTED_PAYMENT_METHOD_TYPES:
            raise HTTPException(status_code=400, detail=f"Unsupported payment_method: {req.payment_method}")
        if pm == "google_pay":
            return ["google_pay", "credit", "debit"]
        if pm in ("credit", "debit"):
            return ["credit", "debit"]
        return [pm, "credit", "debit"]

    return list(DEFAULT_PAYMENT_METHOD_TYPES)


class PortalRequest(BaseModel):
    return_url: Optional[str] = None


class WebhookSyncRequest(BaseModel):
    provider: str = "dodopayments"
    event_type: str
    payment_id: Optional[str] = None
    subscription_id: Optional[str] = None
    customer_id: Optional[str] = None
    customer_email: Optional[str] = None
    amount: Optional[int] = 0
    currency: Optional[str] = "USD"
    metadata: Optional[Dict[str, Any]] = None


class SubscriptionPlanOut(BaseModel):
    id: str
    name: str
    product_id: Optional[str] = None
    credits: int
    credits_per_month: int
    features: Any = None
    is_one_time: bool = False
    price_usd: float
    price_usd_cents: int


# ── Plan listing ─────────────────────────────────────────────────────────────
@router.get("/plans", response_model=List[SubscriptionPlanOut], summary="List all available subscription plans")
async def list_plans(db: AsyncSession = Depends(get_db)):
    """Returns all active subscription plans with their credit allocations."""
    result = await db.execute(select(SubscriptionPlan).where(SubscriptionPlan.is_active.is_(True)))
    plans = result.scalars().all()
    if not plans:
        await seed_default_subscription_plans(db)
        result = await db.execute(select(SubscriptionPlan).where(SubscriptionPlan.is_active.is_(True)))
        plans = result.scalars().all()
    return [
        {
            "id": str(p.id),
            "name": p.name,
            "product_id": p.stripe_price_id,  # Product/Price ID in payment processor
            "credits": p.credits_per_month,
            "credits_per_month": p.credits_per_month,
            "features": p.features,
            "is_one_time": p.is_one_time,
            "price_usd": (p.price_usd_cents or 0) / 100,
            "price_usd_cents": p.price_usd_cents or 0,
        }
        for p in plans
    ]


# ── Dodo Payments Checkout ──────────────────────────────────────────────────
@router.post("/create-checkout", summary="Create a Dodo Payments Checkout session")
async def create_checkout(
    req: CheckoutRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Creates and returns a Dodo Payments Checkout session URL for the given plan."""
    await enforce_endpoint_rate_limit(
        request,
        scope="billing_checkout_user",
        identifier=str(current_user.id),
        limit=10,
        window_seconds=60,
        detail="Too many checkout session requests. Please wait a minute.",
    )
    tenant: Optional[Tenant] = await db.get(Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    # Get plan (support UUID or fallback slug/stripe_price_id)
    plan: Optional[SubscriptionPlan] = None
    try:
        plan_uuid = uuid.UUID(req.plan_id)
        plan_result = await db.execute(
            select(SubscriptionPlan).where(SubscriptionPlan.id == plan_uuid, SubscriptionPlan.is_active.is_(True))
        )
        plan = plan_result.scalar_one_or_none()
    except (ValueError, TypeError):
        slug_name = req.plan_id.removeprefix("plan_").replace("_", " ").strip()
        plan_result = await db.execute(
            select(SubscriptionPlan).where(
                SubscriptionPlan.is_active.is_(True),
                (SubscriptionPlan.stripe_price_id == req.plan_id) | (SubscriptionPlan.name.ilike(slug_name)),
            )
        )
        plan = plan_result.scalar_one_or_none()
    if not plan:
        raise HTTPException(status_code=404, detail="Plan not found")

    success_url = _resolve_safe_return_url(req.success_url, "/dashboard/billing?success=1")
    if req.cancel_url:
        _resolve_safe_return_url(req.cancel_url, "/dashboard/billing")
    allowed_methods = _resolve_allowed_payment_methods(req)
    preferred_method = (req.payment_method or allowed_methods[0]).strip().lower()
    
    # If Dodo API key is configured, create real checkout session via Dodo Payments API
    dodo_api_key = _get_dodo_api_key()
    dodo_base_url = _get_dodo_base_url()
    if dodo_api_key:
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                resp = await client.post(
                    f"{dodo_base_url}/checkouts",
                    headers={
                        "Authorization": f"Bearer {dodo_api_key}",
                        "Content-Type": "application/json"
                    },
                    json={
                        "product_cart": [{"product_id": plan.stripe_price_id or str(plan.id), "quantity": 1}],
                        "allowed_payment_method_types": allowed_methods,
                        "customer": {
                            "email": current_user.email,
                            "name": tenant.name
                        },
                        "return_url": success_url,
                        "metadata": {
                            "tenant_id": str(tenant.id),
                            "plan_id": str(plan.id),
                            "type": "one_time" if plan.is_one_time else "subscription",
                            "preferred_payment_method": preferred_method,
                        }
                    }
                )
                if resp.status_code in (200, 201):
                    data = resp.json()
                    checkout_url = data.get("checkout_url") or data.get("payment_link")
                    sess_id = data.get("session_id", str(uuid.uuid4()))
                    upi_details = _build_upi_checkout_details(plan, sess_id)
                    return {
                        "checkout_url": checkout_url,
                        "session_id": sess_id,
                        "allowed_payment_method_types": allowed_methods,
                        **({"upi_details": upi_details} if upi_details else {}),
                    }
                else:
                    log.error("dodo_checkout_api_error", status_code=resp.status_code, body=resp.text)
                    if settings.is_production:
                        raise HTTPException(status_code=502, detail="Payment provider checkout creation failed")
        except HTTPException:
            raise
        except Exception as e:
            log.error("dodo_checkout_exception", error=str(e))
            if settings.is_production:
                raise HTTPException(status_code=502, detail="Payment provider checkout creation failed") from e

    session_id = f"dodo_sess_{uuid.uuid4().hex[:12]}"
    upi_details = _build_upi_checkout_details(plan, session_id)
    if settings.is_production and not upi_details:
        raise HTTPException(status_code=503, detail="Payment provider is not configured")

    # Direct UPI / Google Pay fallback or Dev Simulation mode when Dodo API key is not yet configured
    simulated_url = f"{settings.frontend_url}/dashboard/billing?session_id=sim_dodo_{uuid.uuid4().hex[:12]}&payment_method={preferred_method}&success=1"
    log.info("dodo_checkout_simulated", tenant_id=str(tenant.id), plan=plan.name, allowed_methods=allowed_methods, has_upi=bool(upi_details))
    return {
        "checkout_url": simulated_url,
        "session_id": session_id,
        "provider": "upi_direct" if upi_details else "dodopayments",
        "allowed_payment_method_types": allowed_methods,
        **({"upi_details": upi_details} if upi_details else {}),
        "note": "Direct UPI / Google Pay checkout initialized." if upi_details else "Dodo Payments test session generated.",
    }


async def _verify_utr_with_payment_provider(utr_clean: str, session_id: Optional[str] = None) -> bool:
    """Query Dodo Payments API to verify whether a UPI UTR / session_id is settled."""
    dodo_api_key = _get_dodo_api_key()
    if not dodo_api_key:
        return False
    lookup_id = (session_id or utr_clean).strip()
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(
                f"{_get_dodo_base_url()}/payments/{quote(lookup_id, safe='')}",
                headers={"Authorization": f"Bearer {dodo_api_key}"},
            )
            if resp.status_code == 200:
                data = resp.json()
                status_val = str(data.get("status") or "").lower()
                provider_utr = str(data.get("utr") or data.get("upi_transaction_id") or data.get("reference_id") or "").strip()
                if status_val in ("succeeded", "paid", "completed", "active"):
                    if not provider_utr or provider_utr == utr_clean:
                        return True
    except Exception as exc:
        log.warning("upi_provider_verification_failed", error=str(exc), utr=utr_clean)
    return False


@router.post("/upi-confirm", summary="Confirm a direct Google Pay / UPI payment by 12-digit UTR")
async def confirm_upi_payment(
    req: UpiConfirmRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Verifies a 12-digit UPI UTR reference number via provider API or queues it for admin verification in production."""
    await enforce_endpoint_rate_limit(
        request,
        scope="billing_upi_confirm_user",
        identifier=str(current_user.id),
        limit=10,
        window_seconds=60,
        detail="Too many UPI confirmation attempts. Please wait a minute.",
    )
    utr_clean = re.sub(r"\s+", "", req.utr_number or "")
    if not re.fullmatch(r"\d{12}", utr_clean):
        raise HTTPException(status_code=400, detail="Invalid UTR / UPI Reference ID: must be an exact 12-digit number.")

    tenant: Optional[Tenant] = await db.get(Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    plan: Optional[SubscriptionPlan] = None
    try:
        plan_uuid = uuid.UUID(req.plan_id)
        plan_result = await db.execute(
            select(SubscriptionPlan).where(SubscriptionPlan.id == plan_uuid, SubscriptionPlan.is_active.is_(True))
        )
        plan = plan_result.scalar_one_or_none()
    except (ValueError, TypeError):
        slug_name = req.plan_id.removeprefix("plan_").replace("_", " ").strip()
        plan_result = await db.execute(
            select(SubscriptionPlan).where(
                SubscriptionPlan.is_active.is_(True),
                (SubscriptionPlan.stripe_price_id == req.plan_id) | (SubscriptionPlan.name.ilike(slug_name)),
            )
        )
        plan = plan_result.scalar_one_or_none()
    if not plan:
        raise HTTPException(status_code=404, detail="Plan not found")

    dedup_tag = f"[upi_utr:{utr_clean}]"
    existing_tx = await db.execute(
        select(CreditTransaction).where(CreditTransaction.description.contains(dedup_tag))
    )
    if existing_tx.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail="This UPI UTR reference number has already been submitted or claimed.")

    provider_verified = await _verify_utr_with_payment_provider(utr_clean, req.session_id)
    if not provider_verified and settings.is_production:
        pending_tx = CreditTransaction(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            amount=0,
            type=CreditTransactionType.CREDIT,
            description=f"PENDING_VERIFICATION Google Pay / UPI ({plan.name}) [plan_id:{plan.id}] {dedup_tag}",
        )
        db.add(pending_tx)
        await db.commit()
        log.info("upi_payment_queued_for_verification", tenant_id=str(tenant.id), plan=plan.name, utr=utr_clean)
        return {
            "status": "pending_verification",
            "plan": plan.name,
            "credits_added": 0,
            "credits_balance": tenant.credits_balance or 0,
            "utr_number": utr_clean,
            "message": "UTR recorded for merchant bank verification. Credits will activate upon verification.",
        }

    credits_to_add = int(cast(Any, plan.credits_per_month) or 0)
    setattr(tenant, "credits_balance", int(cast(Any, tenant.credits_balance) or 0) + credits_to_add)
    if not plan.is_one_time:
        setattr(tenant, "subscription_plan_id", plan.id)
        setattr(tenant, "credits_last_reset_at", datetime.now(timezone.utc))

    tx = CreditTransaction(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        amount=credits_to_add,
        type=CreditTransactionType.CREDIT,
        description=f"Google Pay / UPI Payment ({plan.name}) {dedup_tag}",
    )
    db.add(tx)
    await db.commit()
    log.info("upi_payment_confirmed", tenant_id=str(tenant.id), plan=plan.name, utr=utr_clean, credits=credits_to_add)
    return {
        "status": "confirmed",
        "plan": plan.name,
        "credits_added": credits_to_add,
        "credits_balance": tenant.credits_balance,
        "utr_number": utr_clean,
    }


@router.post("/upi-approve", summary="Platform Superadmin approval of a pending direct UPI UTR payment")
async def approve_upi_payment(
    req: UpiConfirmRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_superadmin),
):
    """Allows the single platform superadmin to approve a pending 12-digit UPI UTR after verifying bank receipt."""

    utr_clean = re.sub(r"\s+", "", req.utr_number or "")
    if not re.fullmatch(r"\d{12}", utr_clean):
        raise HTTPException(status_code=400, detail="Invalid UTR / UPI Reference ID: must be an exact 12-digit number.")

    dedup_tag = f"[upi_utr:{utr_clean}]"
    tx_res = await db.execute(
        select(CreditTransaction).where(CreditTransaction.description.contains(dedup_tag))
    )
    tx = tx_res.scalar_one_or_none()
    if not tx:
        raise HTTPException(status_code=404, detail="Pending UPI transaction not found for this UTR.")
    if not (tx.description or "").startswith("PENDING_VERIFICATION"):
        raise HTTPException(status_code=409, detail="This UPI UTR has already been approved.")

    plan_res = await db.execute(
        select(SubscriptionPlan).where(SubscriptionPlan.id == uuid.UUID(req.plan_id), SubscriptionPlan.is_active.is_(True))
    )
    plan = plan_res.scalar_one_or_none()
    if not plan:
        raise HTTPException(status_code=404, detail="Plan not found")

    tenant = await db.get(Tenant, tx.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    credits_to_add = int(cast(Any, plan.credits_per_month) or 0)
    setattr(tenant, "credits_balance", int(cast(Any, tenant.credits_balance) or 0) + credits_to_add)
    if not plan.is_one_time:
        setattr(tenant, "subscription_plan_id", plan.id)
        setattr(tenant, "credits_last_reset_at", datetime.now(timezone.utc))

    setattr(tx, "amount", credits_to_add)
    setattr(tx, "description", f"Google Pay / UPI Payment Approved ({plan.name}) {dedup_tag}")
    await db.commit()
    return {
        "status": "confirmed",
        "plan": plan.name,
        "credits_added": credits_to_add,
        "credits_balance": tenant.credits_balance,
        "utr_number": utr_clean,
    }


# ── Customer Portal ──────────────────────────────────────────────────────────
@router.post("/portal", summary="Create a Dodo Payments Customer Portal session")
async def create_portal(
    req: PortalRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Returns a Dodo Payments Customer Portal URL for managing subscriptions."""
    tenant: Optional[Tenant] = await db.get(Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    dodo_api_key = _get_dodo_api_key()
    dodo_base_url = _get_dodo_base_url()
    portal_url = f"{dodo_base_url}/portal" if dodo_api_key else f"{settings.frontend_url}/dashboard/billing"
    return {"portal_url": portal_url, "provider": "dodopayments"}


# ── Webhook Processing Helper ────────────────────────────────────────────────
async def _process_webhook_sync(req: WebhookSyncRequest, db: AsyncSession) -> Dict[str, Any]:
    log.info("dodo_sync_received", event_type=req.event_type, email=req.customer_email, meta=req.metadata)

    tenant: Optional[Tenant] = None

    # Resolve tenant by metadata first
    tenant_id_str = req.metadata.get("tenant_id") if req.metadata else None
    if tenant_id_str:
        try:
            tenant = await db.get(Tenant, uuid.UUID(str(tenant_id_str)))
        except (ValueError, TypeError) as exc:
            log.warning("dodo_sync_invalid_tenant_id", tenant_id=str(tenant_id_str), error=str(exc))

    # Fallback to customer email lookup
    if not tenant and req.customer_email:
        u_res = await db.execute(select(User).where(User.email == req.customer_email))
        user = u_res.scalar_one_or_none()
        if user and user.tenant_id:
            tenant = await db.get(Tenant, user.tenant_id)

    if not tenant:
        log.warning("dodo_sync_tenant_not_found", email=req.customer_email)
        return {"status": "ignored", "reason": "Tenant not identified"}

    # Idempotency check: skip already processed payment or subscription IDs scoped to tenant
    dedup_key = req.payment_id or req.subscription_id
    if dedup_key:
        existing_tx = await db.execute(
            select(CreditTransaction).where(
                CreditTransaction.tenant_id == tenant.id,
                CreditTransaction.description.contains(f"[{dedup_key}]"),
            )
        )
        if existing_tx.scalar_one_or_none():
            log.info("dodo_sync_duplicate_skipped", payment_id=dedup_key)
            return {"status": "duplicate_skipped", "payment_id": dedup_key}

    plan_id_str = req.metadata.get("plan_id") if req.metadata else None
    plan: Optional[SubscriptionPlan] = None
    if plan_id_str:
        try:
            p_res = await db.execute(select(SubscriptionPlan).where(SubscriptionPlan.id == uuid.UUID(str(plan_id_str))))
            plan = p_res.scalar_one_or_none()
        except (ValueError, TypeError) as exc:
            log.warning("dodo_sync_invalid_plan_id", plan_id=str(plan_id_str), error=str(exc))

    # Default to 500 credits if no specific plan was attached to metadata
    credits_to_grant = int(cast(Any, plan.credits_per_month) or 0) if plan else 500
    plan_name = plan.name if plan else "Dodo Subscription"

    if req.event_type in ("payment.succeeded", "subscription.active"):
        current_bal = int(cast(Any, tenant.credits_balance) or 0)
        is_one_time_topup = bool(plan and plan.is_one_time)
        if plan and not is_one_time_topup and credits_to_grant > 0:
            # Recurring monthly renewal: add credits capped at 2x monthly plan allowance
            new_balance = min(current_bal + credits_to_grant, 2 * credits_to_grant)
            actual_added = max(0, new_balance - current_bal)
        else:
            # One-time Top-Up Packs stack uncapped and never expire
            new_balance = current_bal + credits_to_grant
            actual_added = credits_to_grant

        setattr(tenant, "credits_balance", new_balance)
        if not is_one_time_topup:
            setattr(tenant, "credits_last_reset_at", datetime.now(timezone.utc))
            if plan:
                setattr(tenant, "subscription_plan_id", plan.id)

        tx = CreditTransaction(
            tenant_id=tenant.id,
            amount=actual_added,
            type=CreditTransactionType.CREDIT,
            description=f"Dodo Payments: {plan_name} (+{actual_added} credits) [{dedup_key or 'direct'}]",
        )
        db.add(tx)
        await db.commit()
        log.info("dodo_credits_granted", tenant_id=str(tenant.id), amount=actual_added, new_balance=new_balance)
        return {"status": "processed", "tenant_id": str(tenant.id), "credits_granted": actual_added, "credits_balance": new_balance}

    return {"status": "processed", "tenant_id": str(tenant.id), "credits_granted": credits_to_grant}


# ── Internal Synchronizer Endpoint (Called by Next.js Backend Handler) ────────
@router.post("/webhook-sync", summary="Internal Dodo webhook event synchronizer")
async def sync_dodo_webhook(
    req: WebhookSyncRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """
    Called by Next.js Dodo webhook handler.
    Requires X-Internal-Secret authentication header.
    """
    secret_header = request.headers.get("X-Internal-Secret") or request.headers.get("x-internal-secret")
    configured_internal = os.getenv("INTERNAL_SERVICE_SECRET") or getattr(settings, "internal_service_secret", "")
    expected_secret = configured_internal or ("" if settings.is_production else settings.secret_key)
    if not expected_secret or not secret_header or not secrets.compare_digest(secret_header, expected_secret):
        raise HTTPException(status_code=403, detail="Unauthorized webhook synchronizer call")
    return await _process_webhook_sync(req, db)


_REPLAYED_WEBHOOK_IDS: Dict[str, float] = {}


async def _record_and_check_webhook_replay(webhook_id: str, now_ts: float) -> bool:
    """Returns True if webhook_id was already seen within the replay window."""
    try:
        from services.redis_service import get_redis_client
        r = get_redis_client()
        if r is not None:
            added = await r.set(f"dodo_webhook_seen:{webhook_id}", "1", nx=True, ex=600)
            return not bool(added)
    except Exception as exc:
        log.debug("webhook_replay_redis_fallback", error=str(exc))

    expired = [k for k, exp in _REPLAYED_WEBHOOK_IDS.items() if exp <= now_ts]
    for k in expired:
        _REPLAYED_WEBHOOK_IDS.pop(k, None)
    if webhook_id in _REPLAYED_WEBHOOK_IDS:
        return True
    _REPLAYED_WEBHOOK_IDS[webhook_id] = now_ts + 600.0
    return False


# ── Direct Dodo Webhook Receiver ──────────────────────────────────────────────
def _verify_dodo_webhook_signature(
    raw_body: bytes,
    secret: str,
    webhook_signature: Optional[str],
    webhook_id: str = "",
    webhook_timestamp: str = "",
) -> bool:
    """Verify Standard Webhooks (whsec_ base64 + v1,<base64>) signatures."""
    if not secret or not webhook_signature or not webhook_id or not webhook_timestamp:
        return False
    import base64

    raw_secret = secret.removeprefix("whsec_")
    try:
        secret_bytes = base64.b64decode(raw_secret)
    except Exception:
        secret_bytes = secret.encode("utf-8")

    sig_candidates = [
        s.split(",", 1)[-1].replace("v1=", "").strip()
        for s in webhook_signature.split()
        if s.strip()
    ] or [webhook_signature.split(",")[-1].replace("v1=", "").strip()]

    signed_content = f"{webhook_id}.{webhook_timestamp}.".encode("utf-8") + raw_body
    for key_bytes in (secret_bytes, secret.encode("utf-8")):
        expected_b64 = base64.b64encode(hmac.new(key_bytes, signed_content, hashlib.sha256).digest()).decode("utf-8")
        if any(hmac.compare_digest(expected_b64, cand) for cand in sig_candidates):
            return True
    return False


@router.post("/webhook", include_in_schema=False, summary="Direct Dodo Payments webhook receiver")
async def dodo_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Direct webhook endpoint for Dodo Payments (Standard Webhook payload)."""
    import time

    client_ip = get_real_client_ip(request)
    await enforce_endpoint_rate_limit(
        request,
        scope="billing_webhook_ip",
        identifier=client_ip,
        limit=60,
        window_seconds=60,
        detail="Webhook rate limit exceeded.",
    )

    dodo_webhook_key = getattr(settings, "dodo_payments_webhook_key", "") or os.getenv("DODO_PAYMENTS_WEBHOOK_KEY", "")
    if not dodo_webhook_key:
        raise HTTPException(status_code=503, detail="Webhook verification key is not configured")

    sig_header = request.headers.get("webhook-signature")
    webhook_id = (request.headers.get("webhook-id") or "").strip()
    webhook_timestamp = (request.headers.get("webhook-timestamp") or "").strip()
    if not sig_header or not webhook_id or not webhook_timestamp:
        raise HTTPException(status_code=400, detail="Missing required webhook signature headers")

    try:
        ts_int = int(webhook_timestamp)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid webhook-timestamp header") from exc

    now_ts = time.time()
    if abs(now_ts - ts_int) > 300:
        raise HTTPException(status_code=400, detail="Webhook timestamp outside 300s tolerance window")

    raw_body = await request.body()
    if not _verify_dodo_webhook_signature(
        raw_body=raw_body,
        secret=dodo_webhook_key,
        webhook_signature=sig_header,
        webhook_id=webhook_id,
        webhook_timestamp=webhook_timestamp,
    ):
        raise HTTPException(status_code=400, detail="Invalid webhook signature")

    if await _record_and_check_webhook_replay(webhook_id, now_ts):
        raise HTTPException(status_code=400, detail="Replayed webhook-id rejected")

    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc

    event_type = payload.get("type", "")
    data = payload.get("data", {})
    customer = data.get("customer", {})

    sync_req = WebhookSyncRequest(
        provider="dodopayments",
        event_type=event_type,
        payment_id=data.get("payment_id"),
        subscription_id=data.get("subscription_id"),
        customer_id=customer.get("customer_id"),
        customer_email=customer.get("email"),
        amount=data.get("total_amount", 0),
        currency=data.get("currency", "USD"),
        metadata=data.get("metadata", {})
    )
    return await _process_webhook_sync(sync_req, db)


# ── Credits status ────────────────────────────────────────────────────────────
@router.get("/credits", summary="Get current tenant credit balance and history")
async def get_credits(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Returns the tenant's current credit balance and recent transaction history."""
    tenant: Optional[Tenant] = await db.get(Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    # Get plan name if subscribed
    plan_name = "Free"
    if tenant.subscription_plan_id:
        plan = await db.get(SubscriptionPlan, tenant.subscription_plan_id)
        if plan:
            plan_name = plan.name

    # Recent transactions
    tx_result = await db.execute(
        select(CreditTransaction)
        .where(CreditTransaction.tenant_id == tenant.id)
        .order_by(CreditTransaction.created_at.desc())
        .limit(20)
    )
    transactions = tx_result.scalars().all()

    return {
        "credits_balance": tenant.credits_balance or 0,
        "credits_last_reset_at": tenant.credits_last_reset_at,
        "plan": plan_name,
        "customer_id": tenant.stripe_customer_id,
        "payment_provider": "dodopayments",
        "transactions": [
            {
                "id": str(t.id),
                "amount": t.amount,
                "type": t.type.value,
                "description": t.description,
                "created_at": t.created_at,
            }
            for t in transactions
        ],
    }
