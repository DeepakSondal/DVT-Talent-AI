"""
DVT Talent AI — RFC 5545 Calendar Invite (.ics) Service
Generates standards-compliant iCalendar invites for scheduled candidate interviews.
"""
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from dateutil import parser as dateutil_parser
from icalendar import Calendar, Event, vCalAddress, vText


def _parse_interview_start(scheduled_date: str, scheduled_time: str = "10:00 AM") -> datetime:
    """Parse flexible date/time strings into a timezone-aware UTC datetime."""
    combined = f"{(scheduled_date or '').strip()} {(scheduled_time or '10:00 AM').strip()}".strip()
    try:
        dt = dateutil_parser.parse(combined, fuzzy=True)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt
    except Exception:
        tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
        return tomorrow.replace(hour=10, minute=0, second=0, microsecond=0)


def build_interview_ics(
    candidate_name: str,
    candidate_email: str,
    scheduled_date: str,
    scheduled_time: str = "10:00 AM",
    organizer_email: str = "recruiting@dvttalent.com",
    organizer_name: str = "DVT Talent AI Recruiting",
    job_title: Optional[str] = None,
    company_name: Optional[str] = None,
    duration_minutes: int = 45,
    event_uid: Optional[str] = None,
) -> bytes:
    """Return RFC 5545 .ics bytes for a scheduled candidate interview."""
    cal = Calendar()
    cal.add("prodid", "-//DVT Talent AI//Interview Scheduler//EN")
    cal.add("version", "2.0")
    cal.add("calscale", "GREGORIAN")
    cal.add("method", "REQUEST")

    start_dt = _parse_interview_start(scheduled_date, scheduled_time)
    end_dt = start_dt + timedelta(minutes=max(15, duration_minutes))

    role_part = f" — {job_title}" if job_title else ""
    org_part = f" ({company_name})" if company_name else ""
    summary = f"Interview: {candidate_name}{role_part}{org_part}"

    event = Event()
    event.add("uid", event_uid or f"interview-{uuid.uuid4()}@dvttalent.com")
    event.add("dtstamp", datetime.now(timezone.utc))
    event.add("dtstart", start_dt)
    event.add("dtend", end_dt)
    event.add("summary", summary)
    event.add(
        "description",
        f"Scheduled interview with {candidate_name} ({candidate_email}).\n"
        f"Role: {job_title or 'Open Position'}\n"
        f"Scheduled via DVT Talent AI.",
    )
    event.add("status", "CONFIRMED")

    organizer = vCalAddress(f"MAILTO:{organizer_email}")
    organizer.params["cn"] = vText(organizer_name)
    event.add("organizer", organizer)

    if candidate_email and "@" in candidate_email:
        attendee = vCalAddress(f"MAILTO:{candidate_email}")
        attendee.params["cn"] = vText(candidate_name)
        attendee.params["ROLE"] = vText("REQ-PARTICIPANT")
        attendee.params["RSVP"] = vText("TRUE")
        event.add("attendee", attendee, encode=False)

    cal.add_component(event)
    return bytes(cal.to_ical())


def sanitize_ics_filename(candidate_name: str) -> str:
    """Build a safe Content-Disposition filename for an .ics download."""
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", (candidate_name or "candidate").strip()).strip("_")
    return f"interview_{slug[:48] or 'candidate'}.ics"
