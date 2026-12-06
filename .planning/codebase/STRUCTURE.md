---
last_mapped_commit: 0c89f8e4147a4692596276c2bb3e00eaa24c35f9
last_mapped_at: 2026-12-07
---
# Codebase Structure

**Analysis Date:** 2026-12-07

## Directory Layout

```
dvt-talent-ai/
├── AGENTS.md                     # Canonical agent workspace map, commands & invariants
├── ARCHITECTURE.md               # System architecture topology & auth boundaries
├── README.md                     # Project overview and quickstart instructions
├── backend/                      # FastAPI application, Pydantic-AI agents & database
│   ├── agents/                   # Autonomous AI swarm agents (Pydantic-AI)
│   │   ├── orchestrator.py       # Multi-agent coordination & HITL flow
│   │   ├── pydantic_config.py    # Model routing, guardrails & AgentDeps
│   │   ├── discovery_pydantic.py # Job/lead discovery & requirement extraction
│   │   ├── sourcing_pydantic.py  # Candidate discovery & privacy filters
│   │   ├── screening_pydantic.py # Rubric scoring & qualification match
│   │   ├── critic_pydantic.py    # EEOC compliance & decision audit checks
│   │   ├── outreach_pydantic.py  # Personalized email sequence drafting
│   │   ├── analytics_pydantic.py # Pipeline analytics & insights
│   │   ├── swarm_memory.py       # Redis shared semantic state
│   │   └── tools/                # Agent tool helpers
│   ├── api/                      # REST API routing and middleware
│   │   ├── middleware/           # Tenant scoping, audit logging, rate limiting
│   │   └── routes/               # Modular route controllers (/api/v1/*)
│   ├── db/                       # SQLAlchemy models, async sessions, pgvector store
│   │   ├── models.py             # Relational ORM models (PostgreSQL + pgvector)
│   │   ├── session.py            # Async engine and connection pooling
│   │   └── vector_store.py       # FastEmbed + PostgreSQL pgvector hybrid search
│   ├── integrations/             # External ATS & provider adapters
│   ├── loadtests/                # Load testing scripts
│   ├── migrations/               # Alembic database migration scripts
│   ├── scripts/                  # Seed, migration & maintenance scripts
│   ├── services/                 # Business services (email, billing, PII sanitizer, R2/local storage, PDF reports)
│   ├── tests/                    # Backend Pytest automated test suite
│   ├── workers/                  # Celery background workers and scheduled tasks
│   ├── config.py                 # Centralized Pydantic application settings
│   ├── main.py                   # FastAPI ASGI entry point
│   ├── pytest.ini                # Pytest configuration
│   ├── requirements.txt          # Python dependency specifications
│   └── ruff.toml                 # Python linter and formatter rules
├── frontend/                     # Next.js 16 App Router client (Cloudflare Workers via OpenNext)
│   ├── AGENTS.md                 # Next.js version-specific agent note
│   ├── src/
│   │   ├── app/                  # Route definitions, layouts, and API proxy
│   │   │   ├── api/              # Manual OAuth-safe /api/v1 proxy & webhooks
│   │   │   ├── auth/             # Login, registration, OAuth callback, password reset
│   │   │   ├── dashboard/        # B2B Recruiter workspace routes
│   │   │   ├── invite/           # Team invitation acceptance
│   │   │   ├── portal/           # B2C Candidate Career-Ops portal routes
│   │   │   ├── privacy/          # Privacy policy
│   │   │   ├── terms/            # Terms of service
│   │   │   ├── unsubscribe/      # Email unsubscribe flow
│   │   │   ├── base.css          # Layered base CSS resets (@layer base)
│   │   │   ├── globals.css       # Tailwind v4 entrypoint & theme tokens
│   │   │   ├── layout.tsx        # Root HTML layout and providers
│   │   │   └── page.tsx          # Dual-persona landing page
│   │   ├── components/           # Feature & UI components
│   │   │   ├── candidates/       # Kanban board, dropzone, candidate cards
│   │   │   ├── compliance/       # EEOC & audit ledger visualizations
│   │   │   ├── dashboard/        # Dashboard widgets, metrics & tables
│   │   │   ├── layout/           # App shell, sidebar & navigation
│   │   │   ├── onboarding/       # Guided setup flows
│   │   │   ├── settings/         # Workspace & integration settings
│   │   │   ├── shared/           # Shared editors & reusable widgets
│   │   │   └── ui/               # Radix UI design primitives
│   │   ├── lib/                  # Utilities, API client facade & helpers
│   │   ├── providers/            # React Query, Theme & WebSocket providers
│   │   ├── services/             # Domain HTTP client services
│   │   └── types/                # TypeScript interface declarations
│   ├── tests/                    # Playwright E2E test specs
│   ├── package.json              # Frontend npm dependencies and scripts
│   ├── tailwind.config.js        # Tailwind CSS configuration and theme tokens
│   └── tsconfig.json             # TypeScript compiler options with @/* aliases
├── docs/                         # Living architecture, API, DB & deployment docs
│   └── reports/                  # Archived point-in-time QA, audit, load & pentest reports
├── docker/                       # Docker initialization scripts and Dockerfiles
├── .planning/                    # GSD project maps, graphs & phase plans
├── docker-compose.yml            # Local / staging development cluster
├── docker-compose.prod.yml       # Hardened production stack
└── Caddyfile                     # Production reverse proxy and automated TLS config
```

## Directory Purposes

**`backend/agents/`:**
- Purpose: Hosts autonomous AI agents implemented with Pydantic-AI (`*_pydantic.py`).
- Key files: `orchestrator.py`, `pydantic_config.py`, `discovery_pydantic.py`, `sourcing_pydantic.py`, `screening_pydantic.py`, `critic_pydantic.py`, `outreach_pydantic.py`, `analytics_pydantic.py`, `swarm_memory.py`.

**`backend/api/routes/`:**
- Purpose: HTTP REST API endpoint controllers grouped by domain (`/api/v1/*`).
- Key files: `candidate_portal.py`, `candidates.py`, `compliance.py`, `jobs.py`, `auth.py`, `billing.py`.

**`backend/db/` & `backend/migrations/`:**
- Purpose: Async SQLAlchemy ORM models (`models.py`), connection pooling (`session.py`), FastEmbed + PostgreSQL `pgvector` hybrid search (`vector_store.py`), and Alembic migrations (`backend/migrations/`).

**`backend/workers/`:**
- Purpose: Distributed asynchronous task processing via Celery (`celery_app.py`, `tasks.py`).

**`frontend/src/app/dashboard/`:**
- Purpose: B2B Recruiter and hiring manager SaaS workspace (jobs, candidates, approvals, compliance, outreach, screening, sourcing, swarm, monitoring, billing, team, settings).

**`frontend/src/app/portal/`:**
- Purpose: B2C Candidate Career-Ops portal (verified jobs, 5D fit scoring, applications, interview prep, profile).

**`docs/reports/`:**
- Purpose: Historical point-in-time audit, E2E QA, load test, production readiness, and penetration test snapshots. Kept separate from living architecture docs.

## Naming Conventions

- **Backend:** `snake_case.py` (`candidate_portal.py`, `screening_pydantic.py`)
- **Frontend routes:** `kebab-case/page.tsx` (`interview-prep/page.tsx`)
- **Frontend components:** `PascalCase.tsx` (`CandidateKanbanBoard.tsx`, `BulkResumeDropzone.tsx`)
- **Frontend services:** `kebab-case.service.ts` (`candidate-portal.service.ts`, `candidates.service.ts`)
- **TypeScript types:** `camelCase.ts` (`types/auth.ts`, `types/candidates.ts`)

## Where to Add New Code

- **New Recruiter Feature:** `backend/api/routes/{feature}.py`, `backend/services/{feature}_service.py`, `frontend/src/app/dashboard/{feature}/page.tsx`, `frontend/src/services/{feature}.service.ts`, `backend/tests/test_{feature}.py`.
- **New Candidate Portal Feature:** `backend/api/routes/candidate_portal.py`, `frontend/src/app/portal/{feature}/page.tsx`, `backend/tests/test_candidate_portal.py`.
- **Database Schema Changes:** Update `backend/db/models.py` and generate a reversible Alembic revision in `backend/migrations/versions/` with a tested `downgrade()`.

---

*Structure analysis: 2026-12-07*
