"""
DVT Talent AI — Email Service (OAuth 2.0 Gmail & Microsoft Graph API + Resend HTTPS REST API)
Sends recruiter outreach, verification, and team invitations exclusively over HTTPS
using per-tenant OAuth 2.0 tokens (Google Workspace / Gmail API & Microsoft Graph)
or transactional Resend REST API fallback. Zero SMTP dependency.
"""
import base64
import os
import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any, Dict, Optional, cast

import httpx
import pybreaker
import structlog
from jose import jwt  # pyrefly: ignore[untyped-import]
from sqlalchemy import select

from config import settings
from db.models import AsyncSessionLocal, EmailSent, EmailStatus, Tenant, User
from services.circuit_breaker import (
    ProviderTransientError,
    call_async_with_breaker,
    email_provider_breaker,
)
from services.security_service import decrypt_pii, encrypt_pii

log = structlog.get_logger()


def create_unsubscribe_token(
    tenant_id: Optional[uuid.UUID],
    email: str,
    email_id: Optional[str] = None,
) -> str:
    """Create a tamper-proof signed token for one-click CAN-SPAM / GDPR unsubscribe links."""
    payload = {
        "type": "email_unsubscribe",
        "tenant_id": str(tenant_id) if tenant_id else "",
        "email": (email or "").strip().lower(),
        "email_id": str(email_id or ""),
        "exp": datetime.now(timezone.utc) + timedelta(days=180),
    }
    return str(jwt.encode(payload, settings.secret_key, algorithm=settings.algorithm))


def decode_unsubscribe_token(token: str) -> Dict[str, Any]:
    """Decode and validate a signed unsubscribe token; raises ValueError on invalid/expired tokens."""
    try:
        claims = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
    except Exception as exc:
        raise ValueError("Invalid or expired unsubscribe token") from exc
    if claims.get("type") != "email_unsubscribe" or not claims.get("email"):
        raise ValueError("Invalid unsubscribe token payload")
    return dict(claims)


async def is_email_unsubscribed(tenant_id: uuid.UUID, email: str) -> bool:
    """Check whether a recipient email has opted out of outreach for this tenant workspace."""
    norm = (email or "").strip().lower()
    if not norm:
        return False
    async with AsyncSessionLocal() as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.id == tenant_id))).scalar_one_or_none()
    if not tenant or not isinstance(tenant.settings, dict):
        return False
    unsub = tenant.settings.get("unsubscribed_emails") or []
    return norm in {str(e).strip().lower() for e in unsub if e}


async def record_email_unsubscribe(
    tenant_id: uuid.UUID,
    email: str,
    reason: str = "recipient_unsubscribe",
) -> bool:
    """Persist a tenant-scoped email opt-out inside Tenant.settings without mutating other tenants."""
    norm = (email or "").strip().lower()
    if not norm:
        return False
    async with AsyncSessionLocal() as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.id == tenant_id))).scalar_one_or_none()
        if not tenant:
            return False
        t_settings = dict(tenant.settings) if isinstance(tenant.settings, dict) else {}
        existing = [str(e).strip().lower() for e in (t_settings.get("unsubscribed_emails") or []) if e]
        if norm not in existing:
            existing.append(norm)
            t_settings["unsubscribed_emails"] = existing
        reasons = dict(t_settings.get("unsubscribe_reasons") or {})
        reasons[norm] = {"reason": reason, "at": datetime.now(timezone.utc).isoformat()}
        t_settings["unsubscribe_reasons"] = reasons
        setattr(tenant, "settings", t_settings)
        await session.commit()
    return True


async def _persist_refreshed_oauth_token(
    tenant_id: Optional[uuid.UUID],
    provider: str,
    new_access_token: str,
) -> None:
    """Persist a refreshed OAuth 2.0 access token back to Tenant.settings so subsequent sends avoid redundant 401s."""
    if not tenant_id or not new_access_token:
        return
    try:
        async with AsyncSessionLocal() as session:
            tenant = (await session.execute(select(Tenant).where(Tenant.id == tenant_id))).scalar_one_or_none()
            if not tenant or not isinstance(tenant.settings, dict):
                return
            t_settings = dict(tenant.settings)
            oauth_cfg = dict(t_settings.get("email_oauth") or {})
            if oauth_cfg.get("provider") != provider:
                return
            oauth_cfg["access_token_encrypted"] = encrypt_pii(new_access_token)
            oauth_cfg["refreshed_at"] = datetime.now(timezone.utc).isoformat()
            t_settings["email_oauth"] = oauth_cfg
            setattr(tenant, "settings", t_settings)
            await session.commit()
    except Exception as exc:
        log.warning("oauth_token_persist_failed", tenant_id=str(tenant_id), provider=provider, error=str(exc))


class OAuthSenderConfig:
    """Resolved OAuth 2.0 sender configuration for a single send operation."""

    def __init__(
        self,
        provider: str,
        sender_name: str,
        sender_email: str,
        access_token: Optional[str] = None,
        refresh_token: Optional[str] = None,
        tenant_id: Optional[uuid.UUID] = None,
        reply_to_email: Optional[str] = None,
    ):
        self.provider = provider  # "google" | "microsoft" | "resend"
        self.sender_name = sender_name
        self.sender_email = sender_email
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.tenant_id = tenant_id
        self.reply_to_email = reply_to_email or sender_email
        self.last_provider_message_id: Optional[str] = None

    @property
    def from_header(self) -> str:
        return formataddr((self.sender_name, self.sender_email))


async def _get_tenant_reply_to_identity(tenant_id: uuid.UUID) -> tuple[Optional[str], Optional[str]]:
    """Resolve the workspace's recruiter display name and Reply-To email for zero-setup relay fallback."""
    async with AsyncSessionLocal() as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.id == tenant_id))).scalar_one_or_none()
        user = (
            await session.execute(
                select(User).where(User.tenant_id == tenant_id, User.is_active.is_(True)).limit(1)
            )
        ).scalars().first()

    recruiter_email = (tenant.sender_email if tenant and tenant.sender_email else None) or (
        user.email if user else None
    )
    recruiter_name = (
        (tenant.sender_name if tenant and tenant.sender_name else None)
        or (user.full_name if user and user.full_name else None)
        or (tenant.name if tenant else None)
    )
    return cast(Optional[str], recruiter_name), cast(Optional[str], recruiter_email)


async def _get_tenant_oauth_sender(tenant_id: uuid.UUID) -> Optional[OAuthSenderConfig]:
    """Load and decrypt the OAuth 2.0 sender configuration for a given tenant."""
    async with AsyncSessionLocal() as session:
        result = await session.execute(select(Tenant).where(Tenant.id == tenant_id))
        tenant = result.scalar_one_or_none()

    if not tenant or not tenant.sender_email:
        return None

    t_settings = tenant.settings if isinstance(tenant.settings, dict) else {}
    oauth_cfg = t_settings.get("email_oauth") or {}
    provider = oauth_cfg.get("provider")
    if not provider:
        return None

    access_token = None
    refresh_token = None
    if oauth_cfg.get("access_token_encrypted"):
        try:
            access_token = decrypt_pii(oauth_cfg["access_token_encrypted"])
        except Exception:
            access_token = None
    if oauth_cfg.get("refresh_token_encrypted"):
        try:
            refresh_token = decrypt_pii(oauth_cfg["refresh_token_encrypted"])
        except Exception:
            refresh_token = None

    return OAuthSenderConfig(
        provider=provider,
        sender_name=str(tenant.sender_name or tenant.name or tenant.sender_email),
        sender_email=str(tenant.sender_email),
        access_token=access_token,
        refresh_token=refresh_token,
        tenant_id=cast(Optional[uuid.UUID], tenant.id),
        reply_to_email=str(tenant.sender_email),
    )


def _get_system_oauth_sender() -> Optional[OAuthSenderConfig]:
    """Fallback to system-level HTTPS API sender (Resend API or Google Workspace OAuth). Zero SMTP dependency."""
    sender_name = getattr(settings, "sender_name", "") or "DVT Talent AI"
    sender_email = (
        getattr(settings, "sender_email", "")
        or getattr(settings, "gmail_sender_email", "")
        or "outreach@dvt-talent-ai.com"
    )
    resend_key = getattr(settings, "resend_api_key", "") or os.getenv("RESEND_API_KEY", "")
    if resend_key:
        return OAuthSenderConfig(
            provider="resend",
            sender_name=sender_name,
            sender_email=sender_email,
            access_token=resend_key,
        )
    if getattr(settings, "gmail_refresh_token", ""):
        return OAuthSenderConfig(
            provider="google",
            sender_name=sender_name,
            sender_email=sender_email,
            refresh_token=settings.gmail_refresh_token,
        )
    if settings.is_production:
        log.warning("system_email_sender_unconfigured_in_production")
        return None

    # Default to simulated Resend HTTPS driver in development / test environments
    return OAuthSenderConfig(
        provider="resend",
        sender_name=sender_name,
        sender_email=sender_email,
        access_token="simulated_resend_dev",  # noqa: S106
    )


async def _refresh_google_access_token(refresh_token: str) -> Optional[str]:
    client_id = getattr(settings, "google_client_id", "") or getattr(settings, "gmail_client_id", "")
    client_secret = getattr(settings, "google_client_secret", "") or getattr(settings, "gmail_client_secret", "")
    if not client_id or not client_secret or not refresh_token:
        return None
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
        if resp.status_code == 200:
            return resp.json().get("access_token")
    return None


async def _refresh_microsoft_access_token(refresh_token: str) -> Optional[str]:
    client_id = getattr(settings, "microsoft_client_id", "") or os.getenv("MICROSOFT_CLIENT_ID", "")
    client_secret = getattr(settings, "microsoft_client_secret", "") or os.getenv("MICROSOFT_CLIENT_SECRET", "")
    if not client_id or not client_secret or not refresh_token:
        return None
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(
            "https://login.microsoftonline.com/common/oauth2/v2.0/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
                "scope": "https://graph.microsoft.com/Mail.Send offline_access",
            },
        )
        if resp.status_code == 200:
            return resp.json().get("access_token")
    return None


async def _deliver_oauth_message(
    sender_cfg: OAuthSenderConfig,
    msg: EmailMessage,
    to_address: str,
    subject: str,
    body: str,
) -> bool:
    """Deliver an email via Gmail REST API, Microsoft Graph API, Resend HTTP API, or System Reply-To Relay."""
    token = sender_cfg.access_token

    if sender_cfg.provider == "google":
        if not token and sender_cfg.refresh_token:
            token = await _refresh_google_access_token(sender_cfg.refresh_token)
        if not token:
            log.warning("google_oauth_token_missing", sender=sender_cfg.sender_email)
            return False

        if token.startswith("simulated_"):
            if not settings.is_production:
                log.info("oauth_simulated_delivery", provider="google", to=to_address, sender=sender_cfg.sender_email)
                return True
            log.warning("oauth_simulated_token_blocked_in_production", provider="google", to=to_address)
            return False

        if os.getenv("PYTEST_CURRENT_TEST") and not settings.is_production:
            log.info("oauth_simulated_delivery", provider="google", to=to_address, sender=sender_cfg.sender_email)
            return True

        raw_b64 = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")

        async def _send_google() -> httpx.Response:
            async with httpx.AsyncClient(timeout=15.0) as client:
                try:
                    resp = await client.post(
                        "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                        headers={"Authorization": f"Bearer {token}"},
                        json={"raw": raw_b64},
                    )
                    if resp.status_code == 401 and sender_cfg.refresh_token:
                        new_token = await _refresh_google_access_token(sender_cfg.refresh_token)
                        if new_token:
                            await _persist_refreshed_oauth_token(sender_cfg.tenant_id, "google", new_token)
                            resp = await client.post(
                                "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                                headers={"Authorization": f"Bearer {new_token}"},
                                json={"raw": raw_b64},
                            )
                except httpx.HTTPError as exc:
                    raise ProviderTransientError(f"Gmail network failure: {exc}") from exc
                if resp.status_code >= 500:
                    raise ProviderTransientError(f"Gmail upstream {resp.status_code}")
                return resp

        try:
            resp = await call_async_with_breaker(email_provider_breaker, _send_google)
        except (pybreaker.CircuitBreakerError, ProviderTransientError) as exc:
            log.warning("email_provider_circuit_blocked", provider="google", error=str(exc))
            return False

        if resp.status_code in (200, 202):
            try:
                sender_cfg.last_provider_message_id = resp.json().get("id")
            except Exception as exc:
                log.debug("provider_message_id_parse_skipped", provider=sender_cfg.provider, error=str(exc))
            return True
        return False

    if sender_cfg.provider == "microsoft":
        if not token and sender_cfg.refresh_token:
            token = await _refresh_microsoft_access_token(sender_cfg.refresh_token)
            if token:
                await _persist_refreshed_oauth_token(sender_cfg.tenant_id, "microsoft", token)
        if not token:
            log.warning("microsoft_oauth_token_missing", sender=sender_cfg.sender_email)
            return False

        if token.startswith("simulated_"):
            if not settings.is_production:
                log.info("oauth_simulated_delivery", provider="microsoft", to=to_address, sender=sender_cfg.sender_email)
                return True
            log.warning("oauth_simulated_token_blocked_in_production", provider="microsoft", to=to_address)
            return False

        if os.getenv("PYTEST_CURRENT_TEST") and not settings.is_production:
            log.info("oauth_simulated_delivery", provider="microsoft", to=to_address, sender=sender_cfg.sender_email)
            return True

        payload = {
            "message": {
                "subject": subject,
                "body": {"contentType": "Text", "content": body},
                "toRecipients": [{"emailAddress": {"address": to_address}}],
                "replyTo": [{"emailAddress": {"address": sender_cfg.reply_to_email, "name": sender_cfg.sender_name}}],
            },
            "saveToSentItems": True,
        }
        async def _send_microsoft() -> httpx.Response:
            async with httpx.AsyncClient(timeout=15.0) as client:
                try:
                    resp = await client.post(
                        "https://graph.microsoft.com/v1.0/me/sendMail",
                        headers={"Authorization": f"Bearer {token}"},
                        json=payload,
                    )
                    if resp.status_code == 401 and sender_cfg.refresh_token:
                        new_token = await _refresh_microsoft_access_token(sender_cfg.refresh_token)
                        if new_token:
                            await _persist_refreshed_oauth_token(sender_cfg.tenant_id, "microsoft", new_token)
                            resp = await client.post(
                                "https://graph.microsoft.com/v1.0/me/sendMail",
                                headers={"Authorization": f"Bearer {new_token}"},
                                json=payload,
                            )
                except httpx.HTTPError as exc:
                    raise ProviderTransientError(f"Microsoft Graph network failure: {exc}") from exc
                if resp.status_code >= 500:
                    raise ProviderTransientError(f"Microsoft Graph upstream {resp.status_code}")
                return resp

        try:
            resp = await call_async_with_breaker(email_provider_breaker, _send_microsoft)
        except (pybreaker.CircuitBreakerError, ProviderTransientError) as exc:
            log.warning("email_provider_circuit_blocked", provider="microsoft", error=str(exc))
            return False
        return resp.status_code in (200, 202)

    if sender_cfg.provider == "resend" and token:
        if token.startswith("simulated_"):
            if not settings.is_production:
                log.info("resend_simulated_delivery", to=to_address, sender=sender_cfg.sender_email)
                return True
            log.warning("resend_simulated_token_blocked_in_production", to=to_address, sender=sender_cfg.sender_email)
            return False
        if os.getenv("PYTEST_CURRENT_TEST") and not settings.is_production:
            log.info("resend_simulated_delivery", to=to_address, sender=sender_cfg.sender_email)
            return True
        async def _send_resend() -> httpx.Response:
            async with httpx.AsyncClient(timeout=15.0) as client:
                try:
                    resp = await client.post(
                        "https://api.resend.com/emails",
                        headers={"Authorization": f"Bearer {token}"},
                        json={
                            "from": sender_cfg.from_header,
                            "to": [to_address],
                            "reply_to": sender_cfg.reply_to_email,
                            "subject": subject,
                            "text": body,
                            "headers": {
                                "List-Unsubscribe": msg["List-Unsubscribe"] or "",
                                "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
                            },
                        },
                    )
                except httpx.HTTPError as exc:
                    raise ProviderTransientError(f"Resend network failure: {exc}") from exc
                if resp.status_code >= 500:
                    raise ProviderTransientError(f"Resend upstream {resp.status_code}")
                return resp

        try:
            resp = await call_async_with_breaker(email_provider_breaker, _send_resend)
        except (pybreaker.CircuitBreakerError, ProviderTransientError) as exc:
            log.warning("email_provider_circuit_blocked", provider="resend", error=str(exc))
            return False

        if resp.status_code in (200, 201, 202):
            try:
                sender_cfg.last_provider_message_id = resp.json().get("id")
            except Exception as exc:
                log.debug("provider_message_id_parse_skipped", provider=sender_cfg.provider, error=str(exc))
            return True
        return False

    return False


class EmailService:
    async def send_email(
        self,
        email_id: str,
        to_address: str,
        subject: str,
        body: str,
        tenant_id: Optional[uuid.UUID] = None,
    ) -> bool:
        """
        Send an outreach email via:
        1. Tenant's connected One-Click OAuth 2.0 mailbox (Google Workspace / Microsoft 365), or
        2. Zero-Setup Reply-To Relay fallback (sends via system relay with From: '<Recruiter> via DVT Talent AI'
           and Reply-To set to the recruiter's actual work email so replies land in their inbox).
        """
        if tenant_id and await is_email_unsubscribed(tenant_id, to_address):
            log.info(
                "email_suppressed_unsubscribed",
                email_id=email_id,
                tenant_id=str(tenant_id),
                to=to_address,
            )
            return False

        sender_cfg: Optional[OAuthSenderConfig] = None
        if tenant_id:
            sender_cfg = await _get_tenant_oauth_sender(tenant_id)
            if sender_cfg:
                log.info(
                    "using_tenant_oauth_sender",
                    tenant_id=str(tenant_id),
                    provider=sender_cfg.provider,
                    sender=sender_cfg.sender_email,
                )

        if not sender_cfg:
            sender_cfg = _get_system_oauth_sender()
            if sender_cfg:
                if tenant_id:
                    rec_name, rec_email = await _get_tenant_reply_to_identity(tenant_id)
                    if rec_name:
                        sender_cfg.sender_name = f"{rec_name} via DVT Talent AI"
                    if rec_email:
                        sender_cfg.reply_to_email = rec_email
                log.info(
                    "using_zero_setup_reply_to_relay",
                    email_id=email_id,
                    provider=sender_cfg.provider,
                    reply_to=sender_cfg.reply_to_email,
                )

        if not sender_cfg:
            log.warning(
                "no_oauth_sender_configured",
                email_id=email_id,
                detail="Connect Google or Microsoft 365 in Settings → Email Sender",
            )
            return False

        msg = EmailMessage()
        msg.set_content(body)
        msg["Subject"] = subject
        msg["From"] = sender_cfg.from_header
        msg["Reply-To"] = sender_cfg.reply_to_email
        msg["To"] = to_address
        msg["Message-ID"] = f"<{email_id}@dvt-talent-ai.com>"
        msg["In-Reply-To"] = msg["Message-ID"]
        msg["References"] = msg["Message-ID"]
        unsub_token = create_unsubscribe_token(tenant_id, to_address, email_id=email_id)
        msg["List-Unsubscribe"] = f"<{settings.frontend_url}/unsubscribe?token={unsub_token}>"
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"

        try:
            ok = await _deliver_oauth_message(sender_cfg, msg, to_address, subject, body)
            if not ok:
                return False

            try:
                email_uuid = uuid.UUID(email_id)
            except ValueError:
                email_uuid = None

            if email_uuid:
                async with AsyncSessionLocal() as session:
                    result = await session.execute(select(EmailSent).where(EmailSent.id == email_uuid))
                    email_obj = result.scalar_one_or_none()
                    if email_obj:
                        setattr(email_obj, "status", EmailStatus.SENT)
                        setattr(email_obj, "sent_at", datetime.now(timezone.utc))
                        setattr(
                            email_obj,
                            "gmail_message_id",
                            sender_cfg.last_provider_message_id or msg["Message-ID"],
                        )
                        await session.commit()

            log.info(
                "email_sent",
                email_id=email_id,
                to=to_address,
                from_addr=sender_cfg.sender_email,
                provider=sender_cfg.provider,
            )
            return True
        except Exception as e:
            log.error("email_send_failed", error=str(e), email_id=email_id)
            return False

    async def send_verification_email(
        self, to_address: str, sender_name: str, token: str
    ) -> bool:
        """Send an email verification link via system OAuth sender."""
        verify_url = f"{settings.app_base_url}/api/v1/email-sender/verify?token={token}"
        subject = "Verify your outreach email address — DVT Talent AI"
        body = (
            f"Hi {sender_name},\n\n"
            f"Click the link below to verify this email address as your DVT Talent AI outreach sender:\n\n"
            f"{verify_url}\n\n"
            f"This link expires in 24 hours.\n\n"
            f"— DVT Talent AI"
        )
        sys_cfg = _get_system_oauth_sender()
        if not sys_cfg:
            log.warning("no_system_oauth_for_verification")
            return False

        msg = EmailMessage()
        msg.set_content(body)
        msg["Subject"] = subject
        msg["From"] = sys_cfg.from_header
        msg["To"] = to_address

        try:
            return await _deliver_oauth_message(sys_cfg, msg, to_address, subject, body)
        except Exception as e:
            log.error("verification_email_failed", error=str(e))
            return False

    async def send_team_invitation_email(
        self,
        to_address: str,
        tenant_name: str,
        inviter_name: str,
        invite_token: str,
        role: str,
        tenant_id: Optional[uuid.UUID] = None,
    ) -> bool:
        """
        Send a single-use team invitation link using tenant OAuth 2.0 mailbox or system fallback.
        """
        accept_url = f"{settings.app_base_url}/invite/accept?token={invite_token}"
        subject = f"Invitation to join {tenant_name} on DVT Talent AI"
        body = (
            f"Hello,\n\n"
            f"{inviter_name} has invited you to join {tenant_name} on DVT Talent AI as a {role}.\n\n"
            f"Click the link below to accept the invitation and set up your password:\n\n"
            f"{accept_url}\n\n"
            f"This link is single-use and will expire in 48 hours.\n\n"
            f"If you were not expecting this invitation, you can safely ignore this email.\n\n"
            f"— DVT Talent AI Team"
        )
        sender_cfg: Optional[OAuthSenderConfig] = None
        if tenant_id:
            sender_cfg = await _get_tenant_oauth_sender(tenant_id)
        if not sender_cfg:
            sender_cfg = _get_system_oauth_sender()
        if not sender_cfg:
            log.warning(
                "no_oauth_configured_for_invitation",
                to=to_address,
                tenant_id=str(tenant_id) if tenant_id else None,
            )
            return False

        msg = EmailMessage()
        msg.set_content(body)
        msg["Subject"] = subject
        msg["From"] = sender_cfg.from_header
        msg["Reply-To"] = sender_cfg.reply_to_email
        msg["To"] = to_address

        try:
            ok = await _deliver_oauth_message(sender_cfg, msg, to_address, subject, body)
            if ok:
                log.info(
                    "team_invitation_email_sent",
                    to=to_address,
                    tenant_id=str(tenant_id) if tenant_id else None,
                )
            return ok
        except Exception as e:
            log.error("team_invitation_email_failed", to=to_address, error=str(e))
            return False

    async def send_campaign(self, campaign_id: str) -> Dict[str, int]:
        """Send all pending draft emails for a given campaign."""
        from db.models import EmailCampaign

        cid = uuid.UUID(campaign_id)
        sent, failed = 0, 0
        async with AsyncSessionLocal() as session:
            res = await session.execute(
                select(EmailSent).where(
                    EmailSent.campaign_id == cid,
                    EmailSent.status == EmailStatus.DRAFT,
                )
            )
            emails = res.scalars().all()
            for em in emails:
                ok = await self.send_email(
                    str(em.id),
                    str(em.to_email),
                    str(em.subject),
                    str(em.body),
                    tenant_id=cast(Optional[uuid.UUID], em.tenant_id),
                )
                if ok:
                    sent += 1
                else:
                    failed += 1
            if sent > 0:
                camp = await session.get(EmailCampaign, cid)
                if camp:
                    setattr(camp, "total_sent", int(cast(Any, camp.total_sent) or 0) + sent)
                    await session.commit()
        return {"sent": sent, "failed": failed}

    async def process_incoming_webhook(self, payload: Dict[str, Any]) -> bool:
        """Track email replies via webhook."""
        if not isinstance(payload, dict):
            return False

        raw_headers = payload.get("Headers")
        if isinstance(raw_headers, dict):
            headers = raw_headers
        elif isinstance(raw_headers, list):
            headers = {
                h.get("Name"): h.get("Value")
                for h in raw_headers
                if isinstance(h, dict) and isinstance(h.get("Name"), str)
            }
        else:
            headers = {}

        raw_in_reply_to = headers.get("In-Reply-To")
        if raw_in_reply_to is None:
            raw_in_reply_to = next(
                (v for k, v in headers.items() if isinstance(k, str) and k.lower() == "in-reply-to"),
                None,
            )

        in_reply_to = raw_in_reply_to.strip() if isinstance(raw_in_reply_to, str) else ""
        if (
            not in_reply_to
            or len(in_reply_to) > 512
            or any(c in in_reply_to for c in ("\r", "\n", "\x00"))
        ):
            log.warning("unmatched_reply", msg="No valid In-Reply-To header found")
            return False

        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(EmailSent).where(EmailSent.gmail_message_id == in_reply_to)
            )
            email_obj = result.scalar_one_or_none()
            if email_obj and email_obj.status != EmailStatus.REPLIED:
                setattr(email_obj, "status", EmailStatus.REPLIED)
                setattr(email_obj, "replied_at", datetime.now(timezone.utc))
                await session.commit()
                log.info("email_reply_tracked", email_id=email_obj.id)
                return True

        return False


email_service = EmailService()
