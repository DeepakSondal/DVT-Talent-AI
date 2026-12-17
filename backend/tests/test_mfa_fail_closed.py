"""
Unit tests verifying TOTP 2FA fail-closed security invariants for Superadmin & standard accounts:
1. Enrolled Superadmin (mfa_enabled=True) never leaks secret/otpauth_uri on login.
2. Enrolled Superadmin with corrupt/mismatched mfa_secret_encrypted fails closed (401)
   instead of auto-resetting mfa_enabled=False and handing out a new secret.
3. Un-enrolled Superadmin (mfa_enabled=False) reuses pending secret across login retries
   so an authenticator app entry stays valid until verify-setup succeeds.
"""
import os
import sys
import uuid

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from api.routes.auth import build_mfa_gate_if_required  # noqa: E402
from db.models import Base, Tenant, User, UserRole  # noqa: E402
from services.mfa_service import encrypt_mfa_secret, generate_totp_secret  # noqa: E402


@pytest_asyncio.fixture
async def mfa_db_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        tenant = Tenant(id=uuid.uuid4(), name="MFA Security Test Tenant", domain="mfatest.local")
        session.add(tenant)
        await session.commit()
        yield session, tenant
    await engine.dispose()


@pytest.mark.asyncio
async def test_enrolled_superadmin_never_leaks_totp_secret(mfa_db_session):
    session, tenant = mfa_db_session
    secret = generate_totp_secret()
    admin = User(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        email="enrolled-admin@mfatest.local",
        full_name="Enrolled Admin",
        hashed_password="x",
        role=UserRole.ADMIN,
        is_superadmin=True,
        is_active=True,
        mfa_enabled=True,
        mfa_secret_encrypted=encrypt_mfa_secret(secret),
    )
    session.add(admin)
    await session.commit()

    gate = await build_mfa_gate_if_required(admin, session, include_secret=True)
    assert gate is not None
    assert gate["mfa_required"] is True
    assert gate["mfa_setup_required"] is False
    assert "secret" not in gate
    assert "otpauth_uri" not in gate


@pytest.mark.asyncio
async def test_enrolled_superadmin_with_corrupt_secret_fails_closed_without_reset(mfa_db_session):
    session, tenant = mfa_db_session
    corrupt_ciphertext = "gAAAAAB_invalid_mismatched_key_ciphertext"
    admin = User(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        email="corrupt-admin@mfatest.local",
        full_name="Corrupt Secret Admin",
        hashed_password="x",
        role=UserRole.ADMIN,
        is_superadmin=True,
        is_active=True,
        mfa_enabled=True,
        mfa_secret_encrypted=corrupt_ciphertext,
    )
    session.add(admin)
    await session.commit()

    with pytest.raises(HTTPException) as exc_info:
        await build_mfa_gate_if_required(admin, session, include_secret=True)

    assert exc_info.value.status_code == 401
    await session.refresh(admin)
    # Must NOT have downgraded mfa_enabled or overwritten the encrypted secret
    assert admin.mfa_enabled is True
    assert admin.mfa_secret_encrypted == corrupt_ciphertext


@pytest.mark.asyncio
async def test_unenrolled_superadmin_reuses_pending_secret_across_retries(mfa_db_session):
    session, tenant = mfa_db_session
    admin = User(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        email="first-login-admin@mfatest.local",
        full_name="First Login Admin",
        hashed_password="x",
        role=UserRole.ADMIN,
        is_superadmin=True,
        is_active=True,
        mfa_enabled=False,
        mfa_secret_encrypted=None,
    )
    session.add(admin)
    await session.commit()

    gate_1 = await build_mfa_gate_if_required(admin, session, include_secret=True)
    assert gate_1 is not None
    assert gate_1["mfa_setup_required"] is True
    first_secret = gate_1["secret"]
    assert first_secret

    # Retrying login before verify-setup must reuse the same pending secret instead of rotating it
    gate_2 = await build_mfa_gate_if_required(admin, session, include_secret=True)
    assert gate_2 is not None
    assert gate_2["mfa_setup_required"] is True
    assert gate_2["secret"] == first_secret
