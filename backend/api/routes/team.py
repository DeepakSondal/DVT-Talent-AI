import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, cast

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, EmailStr
from sqlalchemy import desc, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from api.middleware.rate_limit import enforce_endpoint_rate_limit, get_real_client_ip
from api.routes.auth import (
    create_access_token,
    create_refresh_token,
    get_current_user,
    hash_password,
    resolve_post_login_redirect,
    set_session_cookies,
)
from config import settings
from db.models import (
    Candidate,
    CreditTransaction,
    CreditTransactionType,
    InvitationStatus,
    Team,
    TeamApiKeys,
    TeamInvitation,
    Tenant,
    User,
    UserRole,
    get_db,
)
from services.email_service import email_service
from services.security_service import decrypt_pii, encrypt_pii

log = structlog.get_logger(__name__)
router = APIRouter(prefix="/team", tags=["team"])


async def require_manager(current_user: User = Depends(get_current_user)) -> User:
    """Authorize manager or administrator role for team operations."""
    if current_user.role not in [UserRole.MANAGER, UserRole.ADMIN]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Manager or administrator privileges required."
        )
    if not current_user.tenant_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User must belong to an active organization."
        )
    return current_user


class InviteRecruiterRequest(BaseModel):
    email: EmailStr
    team_id: Optional[uuid.UUID] = None
    role: Optional[UserRole] = UserRole.RECRUITER


class AcceptInvitationRequest(BaseModel):
    token: str
    password: str
    full_name: str


@router.post("/invite")
async def invite_recruiter(
    request: Request,
    payload: Optional[InviteRecruiterRequest] = None,
    email: Optional[str] = Query(None),
    team_id: Optional[str] = Query(None),
    role: Optional[UserRole] = Query(None),
    db: AsyncSession = Depends(get_db),
    manager: User = Depends(require_manager),
):
    """
    Creates a cryptographically secure, single-use team invitation.
    Derives tenant from caller session. Persists only the SHA-256 token hash.
    Dispatches invitation link via configured email service.
    """
    raw_email = (payload.email if payload else email) or ""
    clean_email = raw_email.strip().lower()
    await enforce_endpoint_rate_limit(
        request,
        scope="invite_tenant",
        identifier=str(manager.tenant_id or manager.id),
        limit=10,
        window_seconds=3600,
        detail="Team invitation rate limit exceeded (max 10 per hour). Please wait before sending more invites.",
    )
    if clean_email and "@" in clean_email:
        await enforce_endpoint_rate_limit(
            request,
            scope="invite_recipient",
            identifier=clean_email,
            limit=3,
            window_seconds=86400,
            detail="This recipient has already been sent the maximum number of invitations for today.",
        )
    if not clean_email or "@" not in clean_email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A valid recipient email address is required."
        )

    target_team_uuid: Optional[uuid.UUID] = None
    if payload and payload.team_id:
        target_team_uuid = payload.team_id
    elif team_id:
        try:
            target_team_uuid = uuid.UUID(team_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid team_id format.") from exc

    target_role = (payload.role if payload else role) or UserRole.RECRUITER

    # Privilege escalation defense:
    # 1. Non-admin managers cannot invite administrators
    if target_role == UserRole.ADMIN and manager.role != UserRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only organization administrators can invite other administrators."
        )
    # 2. Cannot invite candidate accounts via team management
    if target_role == UserRole.CANDIDATE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Candidate accounts cannot be invited through team management."
        )

    tenant_id = manager.tenant_id

    # Validate team scope if specified
    team = None
    if target_team_uuid:
        stmt = select(Team).where(Team.id == target_team_uuid, Team.tenant_id == tenant_id)
        res = await db.execute(stmt)
        team = res.scalar_one_or_none()
        if not team:
            raise HTTPException(status_code=404, detail="Team not found in this organization.")
        if manager.role == UserRole.MANAGER and team.manager_id != manager.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Managers can only invite members to their own teams."
            )

    # Check for active account collision
    existing_user_stmt = select(User).where(User.email == clean_email)
    existing_user = (await db.execute(existing_user_stmt)).scalar_one_or_none()
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A user with this email address already belongs to an organization."
        )

    # Revoke any prior pending invitations for this email in this tenant
    prior_stmt = select(TeamInvitation).where(
        TeamInvitation.tenant_id == tenant_id,
        TeamInvitation.email == clean_email,
        TeamInvitation.status == InvitationStatus.PENDING,
    )
    prior_invites = (await db.execute(prior_stmt)).scalars().all()
    for prior in prior_invites:
        setattr(prior, "status", InvitationStatus.REVOKED)

    # Generate cryptographically secure single-use token; store ONLY the SHA-256 hash
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    expires_at = datetime.now(timezone.utc) + timedelta(hours=48)

    invitation = TeamInvitation(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        team_id=team.id if team else None,
        invited_by_user_id=manager.id,
        email=clean_email,
        role=target_role,
        token_hash=token_hash,
        status=InvitationStatus.PENDING,
        expires_at=expires_at,
        email_sent=False,
        email_error=None,
    )
    db.add(invitation)
    await db.commit()
    await db.refresh(invitation)

    # Look up tenant display name for email
    tenant_res = await db.execute(select(Tenant).where(Tenant.id == tenant_id))
    tenant = tenant_res.scalar_one_or_none()
    tenant_name = str(tenant.name) if tenant else "Your Organization"

    # Dispatch email through established EmailService
    email_delivered = await email_service.send_team_invitation_email(
        to_address=clean_email,
        tenant_name=tenant_name,
        inviter_name=str(manager.full_name) if manager.full_name else "Team Administrator",
        invite_token=raw_token,
        role=target_role.value if hasattr(target_role, "value") else str(target_role),
        tenant_id=cast(Optional[uuid.UUID], tenant_id),
    )

    setattr(invitation, "email_sent", email_delivered)
    if not email_delivered:
        setattr(invitation, "email_error", "SMTP unconfigured or message delivery failed")
    await db.commit()

    log.info(
        "team_invitation_created",
        invitation_id=str(invitation.id),
        tenant_id=str(tenant_id),
        email=clean_email,
        role=target_role.value if hasattr(target_role, "value") else str(target_role),
        email_sent=email_delivered,
    )

    accept_url = f"{settings.frontend_url}/invite/accept?token={raw_token}"

    return {
        "status": "success",
        "message": (
            "Invitation created and dispatched"
            if email_delivered
            else "Invitation created; email service unconfigured or delivery failed"
        ),
        "invitation": {
            "id": str(invitation.id),
            "email": invitation.email,
            "role": invitation.role.value if hasattr(invitation.role, "value") else str(invitation.role),
            "status": invitation.status.value,
            "expires_at": invitation.expires_at.isoformat(),
            "email_sent": invitation.email_sent,
            "email_error": invitation.email_error,
        },
        "recovery_accept_url": accept_url if not email_delivered else None,
    }


@router.get("/invitations")
async def list_team_invitations(
    db: AsyncSession = Depends(get_db),
    manager: User = Depends(require_manager),
):
    """
    Lists pending and historical team invitations for caller's organization.
    Tokens and token hashes are never exposed.
    """
    stmt = (
        select(TeamInvitation)
        .where(TeamInvitation.tenant_id == manager.tenant_id)
        .order_by(desc(TeamInvitation.created_at))
    )
    result = await db.execute(stmt)
    invitations = result.scalars().all()
    return {
        "invitations": [
            {
                "id": str(inv.id),
                "email": inv.email,
                "role": inv.role.value if hasattr(inv.role, "value") else str(inv.role),
                "status": inv.status.value,
                "expires_at": inv.expires_at.isoformat(),
                "accepted_at": inv.accepted_at.isoformat() if inv.accepted_at else None,
                "email_sent": inv.email_sent,
                "created_at": inv.created_at.isoformat() if inv.created_at else None,
            }
            for inv in invitations
        ]
    }


@router.delete("/invitations/{invitation_id}")
async def revoke_team_invitation(
    invitation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    manager: User = Depends(require_manager),
):
    """Revokes an outstanding pending team invitation."""
    stmt = select(TeamInvitation).where(
        TeamInvitation.id == invitation_id,
        TeamInvitation.tenant_id == manager.tenant_id,
    )
    invitation = (await db.execute(stmt)).scalar_one_or_none()
    if not invitation:
        raise HTTPException(status_code=404, detail="Invitation not found.")

    if invitation.status != InvitationStatus.PENDING:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot revoke invitation with status '{invitation.status.value}'."
        )

    setattr(invitation, "status", InvitationStatus.REVOKED)
    await db.commit()
    return {"message": "Invitation revoked successfully", "id": str(invitation_id)}


@router.get("/invite/validate")
@router.get("/invitations/validate")
async def validate_team_invitation(
    request: Request,
    token: str = Query(..., description="Raw single-use invitation token"),
    db: AsyncSession = Depends(get_db),
):
    """
    Validates a team invitation token before acceptance.
    Returns invitation metadata (email, role, tenant name, expires_at) if valid and pending.
    Returns 400 or 404 with descriptive details if expired, revoked, already accepted, or invalid.
    """
    await enforce_endpoint_rate_limit(
        request,
        scope="invite_validate_ip",
        identifier=get_real_client_ip(request),
        limit=15,
        window_seconds=60,
        detail="Too many invitation validation attempts. Please wait a minute.",
    )
    raw_token = token.strip()
    if not raw_token:
        raise HTTPException(status_code=400, detail="Invitation token is required.")

    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    stmt = select(TeamInvitation).where(TeamInvitation.token_hash == token_hash)
    invitation = (await db.execute(stmt)).scalar_one_or_none()
    if not invitation:
        raise HTTPException(status_code=404, detail="Invalid or unrecognized invitation token.")

    if invitation.status == InvitationStatus.ACCEPTED:
        raise HTTPException(
            status_code=400,
            detail="This invitation has already been accepted and used."
        )

    if invitation.status == InvitationStatus.REVOKED:
        raise HTTPException(
            status_code=400,
            detail="This invitation has been revoked by your team administrator."
        )

    if invitation.status == InvitationStatus.EXPIRED:
        raise HTTPException(
            status_code=400,
            detail="This invitation has expired. Please contact your team administrator for a new invite."
        )

    now = datetime.now(timezone.utc)
    expires_at = cast(datetime, invitation.expires_at)
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    if expires_at < now:
        setattr(invitation, "status", InvitationStatus.EXPIRED)
        await db.commit()
        raise HTTPException(
            status_code=400,
            detail="This invitation has expired. Please contact your team administrator for a new invite."
        )

    tenant_name = "Your Organization"
    if invitation.tenant_id:
        tenant_res = await db.execute(select(Tenant.name).where(Tenant.id == invitation.tenant_id))
        tenant_name = tenant_res.scalar_one_or_none() or tenant_name

    return {
        "valid": True,
        "email": invitation.email,
        "role": invitation.role.value if hasattr(invitation.role, "value") else str(invitation.role),
        "tenant_name": tenant_name,
        "expires_at": invitation.expires_at.isoformat(),
    }


@router.post("/invite/accept")
@router.post("/invitations/accept")
async def accept_team_invitation(
    request: Request,
    payload: AcceptInvitationRequest,
    db: AsyncSession = Depends(get_db),
):
    """
    Accepts a single-use team invitation.
    Verifies token hash, expiration, and single-use status.
    Creates user account with chosen password, never a placeholder.
    """
    await enforce_endpoint_rate_limit(
        request,
        scope="invite_accept_ip",
        identifier=get_real_client_ip(request),
        limit=10,
        window_seconds=60,
        detail="Too many invitation acceptance attempts. Please wait a minute.",
    )
    raw_token = payload.token.strip()
    if not raw_token:
        raise HTTPException(status_code=400, detail="Invitation token is required.")

    # Match token hash
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    stmt = select(TeamInvitation).where(TeamInvitation.token_hash == token_hash)
    invitation = (await db.execute(stmt)).scalar_one_or_none()
    if not invitation:
        raise HTTPException(status_code=404, detail="Invalid or unrecognized invitation token.")

    if invitation.status != InvitationStatus.PENDING:
        raise HTTPException(
            status_code=400,
            detail=f"This invitation is no longer active (current status: {invitation.status.value})."
        )

    now = datetime.now(timezone.utc)
    expires_at = cast(datetime, invitation.expires_at)
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    if expires_at < now:
        # Conditionally mark expired if still pending
        await db.execute(
            update(TeamInvitation)
            .where(
                TeamInvitation.id == invitation.id,
                TeamInvitation.status == InvitationStatus.PENDING,
            )
            .values(status=InvitationStatus.EXPIRED)
            .execution_options(synchronize_session=False)
        )
        await db.commit()
        raise HTTPException(
            status_code=400,
            detail="This invitation has expired. Please request a new invite from your administrator."
        )

    clean_pwd = payload.password.strip()
    if len(clean_pwd) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters long.")

    clean_name = payload.full_name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Full name is required.")

    # Check existing user collision
    user_stmt = select(User).where(User.email == invitation.email)
    existing_user = (await db.execute(user_stmt)).scalar_one_or_none()
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A user with this email address already exists."
        )

    # Hash chosen password using legitimate bcrypt auth flow
    hashed_pwd = await hash_password(clean_pwd)

    new_user_id = uuid.uuid4()
    new_user = User(
        id=new_user_id,
        tenant_id=invitation.tenant_id,
        team_id=invitation.team_id,
        manager_id=invitation.invited_by_user_id,
        email=invitation.email,
        full_name=clean_name,
        role=invitation.role,  # Role strictly bound to invitation, preventing privilege escalation
        is_superadmin=False,
        hashed_password=hashed_pwd,
        is_active=True,
        is_verified=True,
    )

    # Insert user in transaction first so foreign key accepted_by_user_id is valid
    try:
        db.add(new_user)
        await db.flush()
    except Exception as exc:
        await db.rollback()
        log.error("team_invitation_user_creation_failed", error=str(exc))
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Could not create user account. A user with this email may have registered simultaneously."
        ) from exc

    # Database-level atomic conditional update:
    # Guarantees that ONLY ONE concurrent request can transition the invitation from PENDING to ACCEPTED
    consume_stmt = (
        update(TeamInvitation)
        .where(
            TeamInvitation.id == invitation.id,
            TeamInvitation.token_hash == token_hash,
            TeamInvitation.status == InvitationStatus.PENDING,
            TeamInvitation.expires_at >= now,
        )
        .values(
            status=InvitationStatus.ACCEPTED,
            accepted_at=now,
            accepted_by_user_id=new_user.id,
        )
        .execution_options(synchronize_session=False)
    )
    consume_res = await db.execute(consume_stmt)
    if getattr(consume_res, "rowcount", 0) == 0:
        await db.rollback()
        raise HTTPException(
            status_code=400,
            detail="This invitation is no longer active, expired, or was already accepted by another session."
        )

    # 🎁 Team Collaboration Incentive: Grant +15 bonus credits to tenant
    if invitation.tenant_id:
        tenant_obj = await db.get(Tenant, invitation.tenant_id)
        if tenant_obj:
            setattr(tenant_obj, "credits_balance", int(cast(Any, tenant_obj.credits_balance) or 0) + 15)
            team_bonus_tx = CreditTransaction(
                tenant_id=invitation.tenant_id,
                amount=15,
                type=CreditTransactionType.CREDIT,
                description=f"Team Collaboration Incentive (+15 Credits) for onboarding {new_user.full_name}",
            )
            db.add(team_bonus_tx)

    try:
        await db.commit()
    except Exception as exc:
        await db.rollback()
        log.error("team_invitation_commit_failed", error=str(exc))
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Could not finalize invitation acceptance."
        ) from exc

    await db.refresh(new_user)

    log.info(
        "team_invitation_accepted",
        invitation_id=str(invitation.id),
        user_id=str(new_user.id),
        tenant_id=str(invitation.tenant_id),
        role=new_user.role.value if hasattr(new_user.role, "value") else str(new_user.role),
    )

    token_data = {
        "sub": str(new_user.id),
        "email": new_user.email,
        "role": new_user.role.value if hasattr(new_user.role, "value") else str(new_user.role),
        "tenant_id": str(new_user.tenant_id),
        "is_superadmin": False,
    }
    access_token = create_access_token(token_data)
    refresh_token = create_refresh_token(token_data)

    content = {
        "status": "success",
        "message": "Invitation accepted and account created successfully",
        "user": {
            "id": str(new_user.id),
            "email": new_user.email,
            "full_name": new_user.full_name,
            "role": new_user.role.value if hasattr(new_user.role, "value") else str(new_user.role),
            "tenant_id": str(new_user.tenant_id),
            "is_superadmin": False,
        },
        "access_token": access_token,
        "token_type": "bearer",
        "redirect_to": resolve_post_login_redirect(new_user),
    }
    response = JSONResponse(content=content)
    set_session_cookies(response, access_token, refresh_token)
    return response

@router.get("/members")
async def list_team_members(db: AsyncSession = Depends(get_db), manager: User = Depends(require_manager)):
    """Lists team members under the manager."""
    stmt = select(User).where(User.manager_id == manager.id, User.tenant_id == manager.tenant_id)
    result = await db.execute(stmt)
    members = result.scalars().all()
    return {
        "members": [
            {
                "id": m.id,
                "email": m.email,
                "role": m.role,
                "monthly_credit_limit": m.monthly_credit_limit,
            }
            for m in members
        ]
    }

@router.get("/analytics")
async def get_team_analytics(db: AsyncSession = Depends(get_db), manager: User = Depends(require_manager)):
    """Aggregate KPIs across the team."""
    subq = select(User.id).where(User.manager_id == manager.id, User.tenant_id == manager.tenant_id)
    stmt = select(func.count(Candidate.id)).where(
        Candidate.tenant_id == manager.tenant_id,
        Candidate.pii_erased.isnot(True),
        Candidate.recruiter_id.in_(subq),
    )
    res = await db.execute(stmt)
    total_sourced = res.scalar() or 0

    active_res = await db.execute(
        select(func.count(User.id)).where(
            User.tenant_id == manager.tenant_id,
            User.is_active.is_(True),
        )
    )
    active_recruiters = active_res.scalar() or 0

    debit_res = await db.execute(
        select(func.coalesce(func.sum(func.abs(CreditTransaction.amount)), 0)).where(
            CreditTransaction.tenant_id == manager.tenant_id,
            CreditTransaction.type == CreditTransactionType.DEBIT,
        )
    )
    credit_usage_total = int(debit_res.scalar() or 0)

    return {
        "total_sourced_candidates": total_sourced,
        "active_recruiters": active_recruiters,
        "credit_usage_total": credit_usage_total,
    }

@router.patch("/members/{user_id}/quota")
async def set_user_quota(user_id: str, limit: int, db: AsyncSession = Depends(get_db), manager: User = Depends(require_manager)):
    """Set monthly credit limit for a recruiter within the manager's tenant."""
    if limit < 0:
        raise HTTPException(status_code=400, detail="Quota limit must be non-negative")
    try:
        target_uuid = uuid.UUID(user_id)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail="Invalid user_id format") from exc

    target_user = (
        await db.execute(
            select(User).where(User.id == target_uuid, User.tenant_id == manager.tenant_id)
        )
    ).scalar_one_or_none()
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found in this organization")

    setattr(target_user, "monthly_credit_limit", limit)
    await db.commit()
    return {"message": f"Quota for {user_id} set to {limit} credits.", "monthly_credit_limit": limit}

@router.get("/candidates")
async def get_team_candidates(recruiter_id: Optional[str] = None, db: AsyncSession = Depends(get_db), manager: User = Depends(require_manager)):
    """Gets all candidates across the team, scoped strictly to the tenant and excluding GDPR-erased records."""
    subq = select(User.id).where(User.manager_id == manager.id, User.tenant_id == manager.tenant_id)
    stmt = select(Candidate).where(
        Candidate.tenant_id == manager.tenant_id,
        Candidate.pii_erased.isnot(True),
        Candidate.recruiter_id.in_(subq),
    )
    if recruiter_id:
        try:
            r_uuid = uuid.UUID(recruiter_id)
            stmt = stmt.where(Candidate.recruiter_id == r_uuid)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail="Invalid recruiter_id format") from exc
    result = await db.execute(stmt)
    cands = result.scalars().all()
    return {"candidates": [{"id": c.id, "name": f"{c.first_name} {c.last_name}"} for c in cands]}

# ── Team API Keys Configuration (BYOK Encrypted at Rest) ─────────────────────

class TeamApiKeysConfig(BaseModel):
    openai_key: Optional[str] = None
    serper_key: Optional[str] = None
    anthropic_key: Optional[str] = None
    monster_api_key: Optional[str] = None
    dice_api_key: Optional[str] = None

class TeamApiKeysOut(BaseModel):
    openai_key_hint: Optional[str] = None
    serper_key_hint: Optional[str] = None
    anthropic_key_hint: Optional[str] = None
    monster_api_key_hint: Optional[str] = None
    dice_api_key_hint: Optional[str] = None
    configured: bool
    byok_eligible: bool = False

def _mask_api_key(encrypted: Any) -> Optional[str]:
    if not encrypted:
        return None
    try:
        plain = decrypt_pii(str(encrypted))
        if len(plain) > 8:
            return f"{plain[:4]}{'•' * (len(plain) - 8)}{plain[-4:]}"
        return "••••"
    except Exception:
        return "••••"

async def _resolve_manager_or_tenant_team(db: AsyncSession, manager: User) -> Team:
    stmt = select(Team).where(Team.manager_id == manager.id, Team.tenant_id == manager.tenant_id)
    team = (await db.execute(stmt)).scalar_one_or_none()
    if not team and getattr(manager.role, "value", str(manager.role)) == "admin" and manager.tenant_id:
        fallback_stmt = select(Team).where(Team.tenant_id == manager.tenant_id).limit(1)
        team = (await db.execute(fallback_stmt)).scalar_one_or_none()
        if not team:
            team = Team(
                name="Default Workspace Team",
                tenant_id=manager.tenant_id,
                manager_id=manager.id,
            )
            db.add(team)
            await db.flush()
    if not team:
        raise HTTPException(status_code=404, detail="No team found for this manager")
    return team


@router.get("/keys", response_model=TeamApiKeysOut)
async def get_team_api_keys(
    db: AsyncSession = Depends(get_db),
    manager: User = Depends(require_manager)
):
    """Fetch masked team API keys."""
    team = await _resolve_manager_or_tenant_team(db, manager)
        
    stmt_keys = select(TeamApiKeys).where(TeamApiKeys.team_id == team.id)
    res_keys = await db.execute(stmt_keys)
    keys = res_keys.scalar_one_or_none()
    
    configured = bool(
        keys and (
            keys.openai_key
            or keys.serper_key
            or keys.anthropic_key
            or keys.monster_api_key
            or keys.dice_api_key
        )
    )
    from services.billing_service import is_tenant_byok_eligible

    byok_eligible = await is_tenant_byok_eligible(str(team.tenant_id), db=db)
    return TeamApiKeysOut(
        openai_key_hint=_mask_api_key(keys.openai_key) if keys else None,
        serper_key_hint=_mask_api_key(keys.serper_key) if keys else None,
        anthropic_key_hint=_mask_api_key(keys.anthropic_key) if keys else None,
        monster_api_key_hint=_mask_api_key(keys.monster_api_key) if keys else None,
        dice_api_key_hint=_mask_api_key(keys.dice_api_key) if keys else None,
        configured=configured,
        byok_eligible=byok_eligible,
    )

@router.post("/keys")
@router.patch("/keys")
async def save_team_api_keys(
    payload: TeamApiKeysConfig,
    db: AsyncSession = Depends(get_db),
    manager: User = Depends(require_manager)
):
    """Save encrypted team API keys (Growth & Enterprise plans only)."""
    team = await _resolve_manager_or_tenant_team(db, manager)

    has_non_empty_key = any(
        bool(val and val.strip())
        for val in (
            payload.openai_key,
            payload.serper_key,
            payload.anthropic_key,
            payload.monster_api_key,
            payload.dice_api_key,
        )
    )
    if has_non_empty_key:
        from services.billing_service import is_tenant_byok_eligible

        if not await is_tenant_byok_eligible(str(team.tenant_id), db=db):
            raise HTTPException(
                status_code=403,
                detail="BYOK API keys require a Growth or Enterprise plan. Upgrade in Billing to unlock 0-credit BYOK runs.",
            )
        
    stmt_keys = select(TeamApiKeys).where(TeamApiKeys.team_id == team.id)
    res_keys = await db.execute(stmt_keys)
    keys = res_keys.scalar_one_or_none()
    
    if not keys:
        keys = TeamApiKeys(team_id=team.id)
        db.add(keys)
        
    if payload.openai_key is not None:
        setattr(keys, "openai_key", encrypt_pii(payload.openai_key) if payload.openai_key.strip() else None)
    if payload.serper_key is not None:
        setattr(keys, "serper_key", encrypt_pii(payload.serper_key) if payload.serper_key.strip() else None)
    if payload.anthropic_key is not None:
        setattr(keys, "anthropic_key", encrypt_pii(payload.anthropic_key) if payload.anthropic_key.strip() else None)
    if payload.monster_api_key is not None:
        setattr(keys, "monster_api_key", encrypt_pii(payload.monster_api_key) if payload.monster_api_key.strip() else None)
    if payload.dice_api_key is not None:
        setattr(keys, "dice_api_key", encrypt_pii(payload.dice_api_key) if payload.dice_api_key.strip() else None)
        
    await db.commit()

    from agents.pydantic_config import invalidate_tenant_keys_cache_async
    await invalidate_tenant_keys_cache_async(str(team.tenant_id))

    return {"status": "saved", "message": "Team API keys saved and encrypted successfully"}

