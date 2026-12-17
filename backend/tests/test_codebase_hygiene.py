"""
Codebase hygiene regression tests:
1. Canonical backend package root (no dual `backend.*` imports or `sys.modules["backend.*"]` shims).
2. Single SQLAlchemy `Base` and `config.settings` instances without duplicated module namespaces.
3. Zero SQLAlchemy `SAWarning` (no circular FK teardown warnings) during create_all / drop_all.
"""
import re
import sys
import warnings
from pathlib import Path

import pytest
from sqlalchemy.exc import SAWarning
from sqlalchemy.ext.asyncio import create_async_engine

BACKEND_ROOT = Path(__file__).resolve().parent.parent


def test_no_dual_backend_prefix_imports_or_sys_modules_shims():
    """All backend modules must import via canonical top-level roots (config, db, services, agents, api)."""
    import_re = re.compile(r"^\s*(?:from|import)\s+backend\b", re.MULTILINE)
    shim_re = re.compile(r'sys\.modules\[["\']backend\.')
    offenders: list[str] = []

    for py_file in BACKEND_ROOT.rglob("*.py"):
        if any(part in {"venv", ".venv", "__pycache__", "migrations"} for part in py_file.parts):
            continue
        if py_file.name == "test_codebase_hygiene.py":
            continue
        text = py_file.read_text(encoding="utf-8", errors="ignore")
        if import_re.search(text) or shim_re.search(text):
            offenders.append(str(py_file.relative_to(BACKEND_ROOT)))

    assert offenders == [], f"Found dual `backend.*` imports/shims in: {offenders}"


def test_canonical_module_singletons_not_duplicated():
    """Importing config, db.models, and agents must not populate duplicate `backend.*` sys.modules entries."""
    import agents.orchestrator  # noqa: F401
    import config  # noqa: F401
    import db.models  # noqa: F401
    import services.billing_service  # noqa: F401

    duplicate_keys = [
        k for k in sys.modules
        if k in {"backend.config", "backend.db", "backend.db.models", "backend.agents", "backend.services"}
    ]
    assert duplicate_keys == [], f"Duplicate module entries found in sys.modules: {duplicate_keys}"


@pytest.mark.asyncio
async def test_sqlalchemy_metadata_create_and_drop_emits_no_circular_fk_warnings():
    """Verify Team.manager_id / User.team_id use_alter FKs prevent SAWarning on drop_all."""
    from db.models import Base

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", SAWarning)
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
                await conn.run_sync(Base.metadata.drop_all)
        circular_warnings = [str(w.message) for w in caught if "sort tables" in str(w.message).lower()]
        assert circular_warnings == [], f"Unexpected circular FK SAWarnings: {circular_warnings}"
    finally:
        await engine.dispose()
