# DVT Talent AI — Locust Pre-Launch Load Testing

Simulates concurrent public visitors, B2B recruiters, and B2C candidates to validate PostgreSQL pool limits, Redis response caching, and SlowAPI rate limits before launch.

## Quick Start

```bash
pip install locust

# Optional: pass real workspace/portal bearer tokens for authenticated paths
export LOADTEST_RECRUITER_TOKEN="<jwt>"
export LOADTEST_CANDIDATE_TOKEN="<jwt>"

# Interactive Web UI at http://localhost:8089
locust -f backend/loadtests/locustfile.py --host=http://127.0.0.1:8000

# Headless 50-user 60-second smoke test
locust -f backend/loadtests/locustfile.py --host=http://127.0.0.1:8000 --headless -u 50 -r 5 -t 60s
```
