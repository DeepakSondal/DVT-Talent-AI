# DVT Talent AI — Agent Workspace Map (Layer 0 / Layer 1)

Dual-sided AI recruitment & candidate career-ops platform (`dvttalent.com`):
- **B2B Recruiter Workspace (`/dashboard`)**: 7-agent Pydantic-AI sourcing/screening/outreach swarm, HITL Copilot approvals, EEOC/NYC LL144 audit ledger, ATS sync, Dodo Payments billing.
- **B2C Candidate Portal (`/portal`)**: Career-Ops 5D fit scoring, ghost-job detection, zero-fabrication resume audit, STAR flashcards, employer privacy shielding (`hide_from_companies`).

## Stack
- **Backend (`backend/`):** FastAPI (Python 3.11+), Async SQLAlchemy 2.0, Alembic (`backend/migrations/`), PostgreSQL 16 + `pgvector` + FastEmbed (`BAAI/bge-small-en-v1.5`), Redis 7, Celery, Pydantic-AI (`backend/agents/*_pydantic.py`).
- **Frontend (`frontend/`):** Next.js 16 App Router (React 19, TypeScript), Tailwind CSS v4, Radix UI, Framer Motion, TanStack Query, deployed to Cloudflare Workers via `@opennextjs/cloudflare` (3 MiB gzipped Worker budget).

## Where Things Live (Routing)
| Area | Path | Notes |
| :--- | :--- | :--- |
| Backend entry & config | `backend/main.py`, `backend/config.py` | FastAPI app & Pydantic settings |
| REST API & middleware | `backend/api/routes/`, `backend/api/middleware/` | `/api/v1/*` controllers, tenant scoping, auth |
| AI agent swarm | `backend/agents/` | `orchestrator.py`, `*_pydantic.py`, `swarm_memory.py` |
| DB models & migrations | `backend/db/models.py`, `backend/migrations/` | Never skip `downgrade()` |
| Domain services & workers | `backend/services/`, `backend/workers/` | PII sanitizer, R2/local storage, Celery tasks |
| Frontend pages & proxy | `frontend/src/app/` | `page.tsx`, `dashboard/`, `portal/`, `api/v1/[...path]/route.ts` |
| Frontend UI & services | `frontend/src/components/`, `frontend/src/services/` | Also see `frontend/AGENTS.md` (Next.js version note) |
| Active guardrails (Layer 3) | `.agents/rules/`, `.agents/skills/` | Always follow multi-tenant, GDPR, DB, security, and edge rules |
| Living docs (Layer 3) | `ARCHITECTURE.md`, `docs/*.md`, `.planning/codebase/` | Current architecture, API, DB, deployment |
| Archived reports (Layer 4) | `docs/reports/` | Point-in-time QA, audit, load, and pentest snapshots — do not treat as live spec |

## Exact Verification Commands (Mirror CI)
```bash
# Backend lint & tests (run pytest from backend/)
ruff check backend
cd backend && pytest tests -v

# Backend Alembic migration check (requires Postgres + pgvector)
cd backend && alembic upgrade head && pytest tests/test_alembic_schema_consistency.py -v

# Frontend lint, type-check & production build
npm --prefix frontend run lint
npm --prefix frontend run type-check
NEXT_PUBLIC_API_URL=http://localhost:8000/api/v1 NEXT_PUBLIC_WS_URL=ws://localhost:8000/api/v1/ws npm --prefix frontend run build

# Frontend Playwright E2E
npm --prefix frontend run test -- tests/landing.spec.ts --reporter=list

# Cloudflare Worker bundle check (must stay < 3 MiB gzipped)
cd frontend && npx wrangler deploy --dry-run
```

## Critical Invariants (Summary — full rules in `.agents/rules/`)
1. **Multi-tenant isolation:** Every tenant-owned DB query, pgvector filter, Redis key, and Celery payload must scope by `tenant_id`. Never mutate shared B2C `Candidate` rows (`tenant_id IS NULL`) from recruiter routes—write tenant state to `JobCandidate` or tenant-owned `Interview`.
2. **GDPR Article 17 erasure:** Purge all 4 tiers (DB, local disk + Cloudflare R2, `pgvector`, Redis caches/queues).
3. **Cloudflare Workers edge:** Load heavy client-only libs (`react-pdf`/`pdfjs-dist`, `Tiptap`, `Recharts`, `react-turnstile`, `xyflow`) via `next/dynamic(..., { ssr: false })`. Never re-add `/api/v1/:path*` to `frontend/next.config.js` `rewrites()`.
4. **Git & CI:** `main` is branch-protected (PR + 6 required checks). Never hardcode secrets; never run destructive DB migrations or file deletions without explicit approval.
