"""
DVT Talent AI — Locust Pre-Launch Load Test Suite
Simulates concurrent B2B recruiters and B2C candidates hitting core API endpoints
to validate connection pool sizing, Redis caching, and rate-limit thresholds.

Usage:
  pip install locust
  locust -f backend/loadtests/locustfile.py --host=https://api.dvttalent.com
"""
import os

from locust import HttpUser, between, task  # pyrefly: ignore[missing-import]

RECRUITER_TOKEN = os.getenv("LOADTEST_RECRUITER_TOKEN", "")
CANDIDATE_TOKEN = os.getenv("LOADTEST_CANDIDATE_TOKEN", "")


class PublicVisitorUser(HttpUser):
    """Unauthenticated traffic hitting health checks and public compliance summary."""

    weight = 2
    wait_time = between(1.0, 3.0)

    @task(3)
    def check_health(self):
        self.client.get("/health", name="GET /health")

    @task(1)
    def public_bias_audit(self):
        self.client.get("/api/v1/compliance/bias-audit-summary", name="GET /compliance/bias-audit-summary")


class RecruiterWorkspaceUser(HttpUser):
    """Authenticated B2B recruiter browsing jobs, candidates, and compliance metrics."""

    weight = 5
    wait_time = between(1.0, 4.0)

    def _headers(self):
        return {"Authorization": f"Bearer {RECRUITER_TOKEN}"} if RECRUITER_TOKEN else {}

    @task(4)
    def list_candidates(self):
        if not RECRUITER_TOKEN:
            self.client.get("/health", name="GET /health (unauth fallback)")
            return
        self.client.get("/api/v1/candidates?page=1", headers=self._headers(), name="GET /candidates")

    @task(3)
    def list_jobs(self):
        if not RECRUITER_TOKEN:
            return
        self.client.get("/api/v1/jobs?page=1", headers=self._headers(), name="GET /jobs")

    @task(2)
    def view_adverse_impact(self):
        if not RECRUITER_TOKEN:
            return
        self.client.get("/api/v1/compliance/adverse-impact", headers=self._headers(), name="GET /compliance/adverse-impact")

    @task(1)
    def view_decision_ledger(self):
        if not RECRUITER_TOKEN:
            return
        self.client.get("/api/v1/compliance/decision-ledger?limit=25", headers=self._headers(), name="GET /compliance/decision-ledger")


class CandidatePortalUser(HttpUser):
    """Authenticated B2C candidate browsing Career-Ops matched jobs and applications."""

    weight = 3
    wait_time = between(1.5, 4.5)

    def _headers(self):
        return {"Authorization": f"Bearer {CANDIDATE_TOKEN}"} if CANDIDATE_TOKEN else {}

    @task(3)
    def browse_matched_jobs(self):
        if not CANDIDATE_TOKEN:
            self.client.get("/health", name="GET /health (portal fallback)")
            return
        self.client.get("/api/v1/candidate-portal/jobs", headers=self._headers(), name="GET /candidate-portal/jobs")

    @task(1)
    def list_my_applications(self):
        if not CANDIDATE_TOKEN:
            return
        self.client.get("/api/v1/candidate-portal/applications", headers=self._headers(), name="GET /candidate-portal/applications")
