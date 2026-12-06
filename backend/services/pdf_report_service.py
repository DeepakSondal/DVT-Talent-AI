"""
DVT Talent AI — Branded Compliance & Candidate Dossier PDF Export Service
Uses pure-Python fpdf2 (zero native GTK/Pango/Cairo dependencies) so PDF generation
works identically across Windows dev, GitHub Actions CI, Render, and Oracle Docker.
"""
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fpdf import FPDF


def _pdf_safe(text: Any, max_len: int = 1200) -> str:
    """Convert arbitrary text to Latin-1 safe string for core Helvetica PDF fonts."""
    raw = str(text if text is not None else "").strip()
    replacements = {
        "\u2014": " - ",
        "\u2013": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2022": "*",
        "\u2026": "...",
        "\u00a0": " ",
    }
    for src, dst in replacements.items():
        raw = raw.replace(src, dst)
    cleaned = raw.encode("latin-1", "replace").decode("latin-1")
    return cleaned[:max_len]


def sanitize_pdf_filename(prefix: str, label: str) -> str:
    """Build a safe Content-Disposition PDF filename."""
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", (label or "report").strip()).strip("_")
    return f"{prefix}_{slug[:48] or 'report'}.pdf"


class _BrandedPDF(FPDF):
    def __init__(self, doc_title: str, subtitle: str) -> None:
        super().__init__()
        self._doc_title = _pdf_safe(doc_title, 120)
        self._subtitle = _pdf_safe(subtitle, 160)
        self.set_auto_page_break(auto=True, margin=16)

    def header(self) -> None:
        self.set_fill_color(15, 23, 42)  # Slate-900 header band
        self.rect(0, 0, 210, 26, "F")
        self.set_xy(14, 6)
        self.set_text_color(255, 255, 255)
        self.set_font("Helvetica", "B", 13)
        self.cell(0, 7, f"DVT Talent AI  |  {self._doc_title}", new_x="LMARGIN", new_y="NEXT")
        self.set_x(14)
        self.set_font("Helvetica", "", 9)
        self.set_text_color(148, 163, 184)
        self.cell(0, 5, self._subtitle, new_x="LMARGIN", new_y="NEXT")
        self.set_y(32)
        self.set_text_color(15, 23, 42)

    def footer(self) -> None:
        self.set_y(-13)
        self.set_font("Helvetica", "I", 8)
        self.set_text_color(100, 116, 139)
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        self.cell(
            0,
            6,
            f"Generated {ts} by DVT Talent AI  |  Confidential Workspace Record  |  Page {self.page_no()}",
            align="C",
        )


def build_bias_audit_pdf(
    tenant_name: str,
    report_data: Dict[str, Any],
    job_title: Optional[str] = None,
) -> bytes:
    """Generate a branded NYC Local Law 144 / EEOC 4/5ths Bias Audit Compliance Certificate PDF."""
    scope_label = f"Requisition: {job_title}" if job_title else "All Workspace Cohorts"
    pdf = _BrandedPDF(
        doc_title="NYC LL144 & EEOC 4/5ths Bias Audit Certificate",
        subtitle=f"Workspace: {tenant_name}  |  Scope: {scope_label}",
    )
    pdf.add_page()

    compliant = bool(report_data.get("compliant", True))
    policy_summary = _pdf_safe(report_data.get("policy_summary") or "EEOC 4/5ths Rule Evaluation")
    groups: List[Dict[str, Any]] = list(report_data.get("groups") or [])

    # Compliance status banner
    if compliant:
        pdf.set_fill_color(236, 253, 245)
        pdf.set_text_color(6, 95, 70)
        badge_text = "STATUS: COMPLIANT (Meets EEOC 4/5ths >= 80% Adverse Impact Threshold)"
    else:
        pdf.set_fill_color(254, 242, 242)
        pdf.set_text_color(153, 27, 27)
        badge_text = "STATUS: REVIEW REQUIRED (One or more cohorts below 80% 4/5ths Threshold)"

    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(0, 10, f"  {badge_text}", fill=True, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)
    pdf.set_text_color(15, 23, 42)
    pdf.set_font("Helvetica", "", 10)
    pdf.multi_cell(0, 5.5, f"Summary: {policy_summary}")
    pdf.ln(4)

    # Cohort table
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(0, 7, "Cohort Selection & Adverse Impact Breakdown", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(1)

    pdf.set_fill_color(241, 245, 249)
    pdf.set_font("Helvetica", "B", 9)
    col_widths = [64, 24, 24, 30, 26, 20]
    headers = ["Cohort / Source", "Total", "Selected", "Selection Rate", "Impact Ratio", "Status"]
    for w, h in zip(col_widths, headers, strict=True):
        pdf.cell(w, 7, h, border=1, fill=True)
    pdf.ln()

    pdf.set_font("Helvetica", "", 9)
    if not groups:
        pdf.cell(sum(col_widths), 8, "No candidate cohorts met the minimum sample threshold for this period.", border=1)
        pdf.ln()
    else:
        for grp in groups:
            g_name = _pdf_safe(grp.get("group", "Unknown"), 32)
            total = int(grp.get("total") or 0)
            selected = int(grp.get("selected") or 0)
            sel_rate = f"{float(grp.get('selection_rate') or 0) * 100:.1f}%"
            impact_ratio = f"{float(grp.get('adverse_impact_ratio') or 0) * 100:.1f}%"
            violates = bool(grp.get("violates_four_fifths_rule", False))
            status_lbl = "ALERT" if violates else "PASS"

            row_vals = [g_name, str(total), str(selected), sel_rate, impact_ratio, status_lbl]
            for w, val in zip(col_widths, row_vals, strict=True):
                pdf.cell(w, 7, val, border=1)
            pdf.ln()

    pdf.ln(6)
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(0, 6, "Methodology & Governance Notice", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 9)
    pdf.set_text_color(71, 85, 105)
    pdf.multi_cell(
        0,
        5,
        "Selection rates are calculated strictly within the isolated tenant workspace across active non-erased "
        "candidate records. Under the EEOC Uniform Guidelines 4/5ths Rule (29 CFR 1607.4(D)), a selection rate "
        "below 80% of the highest-selected cohort triggers mandatory human governance review. This internal "
        "audit export supplements - and does not replace - independent third-party NYC Local Law 144 audits.",
    )

    return bytes(pdf.output())


def build_candidate_dossier_pdf(
    tenant_name: str,
    candidate_data: Dict[str, Any],
    notes: Optional[List[str]] = None,
    interviews: Optional[List[Dict[str, str]]] = None,
    job_title: Optional[str] = None,
) -> bytes:
    """Generate a branded Hiring-Manager Candidate Dossier PDF."""
    full_name = _pdf_safe(
        f"{candidate_data.get('first_name', '')} {candidate_data.get('last_name', '')}".strip() or "Candidate",
        80,
    )
    role_subtitle = f"Workspace: {tenant_name}" + (f"  |  Target Role: {job_title}" if job_title else "")
    pdf = _BrandedPDF(doc_title=f"Candidate Dossier - {full_name}", subtitle=role_subtitle)
    pdf.add_page()

    # Candidate headline card
    title = _pdf_safe(candidate_data.get("title") or "Technical Specialist", 100)
    company = _pdf_safe(candidate_data.get("current_company") or "Organization", 80)
    location = _pdf_safe(candidate_data.get("location") or "Remote", 60)
    email = _pdf_safe(candidate_data.get("email") or "Not disclosed", 80)
    score = float(candidate_data.get("score") or 0)
    stage = _pdf_safe(str(candidate_data.get("status") or "sourced").upper(), 30)
    exp_years = candidate_data.get("experience_years")

    pdf.set_font("Helvetica", "B", 15)
    pdf.cell(0, 8, full_name, new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    pdf.set_text_color(71, 85, 105)
    pdf.cell(0, 6, f"{title} at {company}  |  {location}", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)

    # Metadata bar
    pdf.set_fill_color(241, 245, 249)
    pdf.set_text_color(15, 23, 42)
    pdf.set_font("Helvetica", "B", 9)
    exp_str = f"{exp_years} yrs" if exp_years is not None else "N/A"
    pdf.cell(
        0,
        8,
        f"  AI Match Score: {score:.1f}%   |   Stage: {stage}   |   Experience: {exp_str}   |   Email: {email}",
        fill=True,
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.ln(4)

    # AI Fit Summary
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(0, 7, "AI Evaluation & Fit Summary", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    summary = _pdf_safe(
        candidate_data.get("ai_summary") or "No AI evaluation summary recorded for this candidate yet.",
        1400,
    )
    pdf.multi_cell(0, 5.5, summary)
    pdf.ln(4)

    # Verified Skills
    skills = [str(s).strip() for s in (candidate_data.get("skills") or []) if str(s).strip()]
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(0, 7, "Verified Technical Skills", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    pdf.multi_cell(0, 5.5, _pdf_safe(", ".join(skills) if skills else "No structured skills parsed yet.", 800))
    pdf.ln(4)

    # Scheduled Interviews
    if interviews:
        pdf.set_font("Helvetica", "B", 11)
        pdf.cell(0, 7, "Scheduled Interviews", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 10)
        for iv in interviews[:5]:
            dt_str = _pdf_safe(f"{iv.get('scheduled_date', '')} at {iv.get('scheduled_time', '10:00 AM')}", 80)
            pdf.cell(0, 5.5, f"  * {dt_str}", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(3)

    # Recruiter Notes (strictly tenant-scoped)
    if notes:
        pdf.set_font("Helvetica", "B", 11)
        pdf.cell(0, 7, "Recruiter Notes", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 10)
        for note in notes[:10]:
            pdf.multi_cell(0, 5.5, f"  * {_pdf_safe(note, 400)}")
        pdf.ln(3)

    return bytes(pdf.output())
