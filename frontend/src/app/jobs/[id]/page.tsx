import React from "react";
import type { Metadata } from "next";
import Link from "next/link";
import {
  Briefcase,
  MapPin,
  Globe,
  DollarSign,
  Clock,
  Sparkles,
  ShieldCheck,
  ArrowRight,
  Building2,
} from "lucide-react";
import { InstantFitCheckWidget } from "@/components/jobs/InstantFitCheckWidget";

interface PublicJobData {
  id: string;
  title: string;
  company_name: string;
  description?: string | null;
  requirements?: string | null;
  location?: string | null;
  remote: boolean;
  salary_min?: number | null;
  salary_max?: number | null;
  skills_required: string[];
  experience_years?: number | null;
  job_type?: string | null;
  created_at: string;
}

async function fetchPublicJob(jobId: string): Promise<PublicJobData | null> {
  const backendBase = (
    process.env.BACKEND_API_URL ||
    process.env.NEXT_PUBLIC_API_URL?.replace(/\/api\/v1\/?$/, "") ||
    "http://127.0.0.1:8000"
  ).replace(/\/$/, "");

  try {
    const res = await fetch(`${backendBase}/api/v1/jobs/public/${encodeURIComponent(jobId)}`, {
      next: { revalidate: 60 },
    });
    if (!res.ok) return null;
    return (await res.json()) as PublicJobData;
  } catch {
    return null;
  }
}

function formatSalary(min?: number | null, max?: number | null): string | null {
  if (min && max) return `$${Math.round(min / 1000)}k – $${Math.round(max / 1000)}k`;
  if (max) return `Up to $${Math.round(max / 1000)}k`;
  if (min) return `From $${Math.round(min / 1000)}k`;
  return null;
}

export async function generateMetadata({
  params,
}: {
  params: Promise<{ id: string }>;
}): Promise<Metadata> {
  const { id } = await params;
  const job = await fetchPublicJob(id);
  if (!job) {
    return {
      title: "Role Not Found | DVT Talent AI",
      description: "Explore open engineering and technical roles on DVT Talent AI.",
    };
  }
  const salaryText = formatSalary(job.salary_min, job.salary_max);
  const metaParts = [
    job.company_name,
    job.remote ? "Remote" : job.location || "",
    salaryText || "",
    job.skills_required.slice(0, 4).join(", "),
  ].filter(Boolean);

  return {
    title: `${job.title} at ${job.company_name} | DVT Talent AI`,
    description: metaParts.join(" • "),
    openGraph: {
      title: `${job.title} — ${job.company_name}`,
      description: metaParts.join(" • "),
      type: "website",
    },
    twitter: {
      card: "summary_large_image",
      title: `${job.title} — ${job.company_name}`,
      description: metaParts.join(" • "),
    },
  };
}

export default async function PublicJobPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  const job = await fetchPublicJob(id);

  if (!job) {
    return (
      <main className="min-h-screen bg-background flex items-center justify-center p-6">
        <div className="max-w-md w-full rounded-2xl border border-border bg-card p-8 text-center space-y-4 shadow-sm">
          <Briefcase className="w-10 h-10 text-muted-foreground mx-auto" />
          <h1 className="text-xl font-bold text-foreground">Position No Longer Open</h1>
          <p className="text-xs text-muted-foreground leading-relaxed">
            This role may have been filled or paused. Join the free Candidate Career-Ops Portal to match with other live openings.
          </p>
          <Link
            href="/auth/register?portal=candidate"
            className="inline-flex items-center justify-center gap-1.5 h-10 px-5 rounded-xl bg-primary text-primary-foreground text-xs font-bold hover:bg-primary/90 transition-colors"
          >
            <span>Explore Open Roles Free</span>
            <ArrowRight className="w-3.5 h-3.5" />
          </Link>
        </div>
      </main>
    );
  }

  const salaryText = formatSalary(job.salary_min, job.salary_max);
  const applyHref = `/auth/register?portal=candidate&job_id=${encodeURIComponent(job.id)}`;
  const loginHref = `/auth/login?portal=candidate&from=${encodeURIComponent(`/portal/jobs?job_id=${job.id}`)}`;

  return (
    <main className="min-h-screen bg-background text-foreground font-sans">
      <header className="border-b border-border bg-card/80 backdrop-blur-sm">
        <div className="max-w-4xl mx-auto px-6 h-16 flex items-center justify-between">
          <Link href="/" className="font-bold text-base tracking-tight text-foreground">
            DVT Talent AI
          </Link>
          <div className="flex items-center gap-3">
            <Link
              href={loginHref}
              className="text-xs font-semibold text-muted-foreground hover:text-foreground transition-colors"
            >
              Sign In
            </Link>
            <Link
              href={applyHref}
              className="inline-flex items-center gap-1.5 h-9 px-4 rounded-xl bg-primary text-primary-foreground text-xs font-bold hover:bg-primary/90 transition-colors"
            >
              <Sparkles className="w-3.5 h-3.5" />
              <span>Instant Fit Check &amp; Apply</span>
            </Link>
          </div>
        </div>
      </header>

      <div className="max-w-4xl mx-auto px-6 py-10 space-y-8">
        {/* Hero Role Header */}
        <section className="rounded-2xl border border-border bg-card p-6 sm:p-8 shadow-sm space-y-5">
          <div className="flex flex-wrap items-center gap-2 text-xs font-semibold text-primary">
            <Building2 className="w-4 h-4" />
            <span>{job.company_name}</span>
            {job.remote && (
              <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border border-emerald-500/20 text-[11px]">
                <Globe className="w-3 h-3" /> Remote Eligible
              </span>
            )}
          </div>

          <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-foreground break-words">
            {job.title}
          </h1>

          <div className="flex flex-wrap items-center gap-4 text-xs text-muted-foreground">
            {job.location && (
              <span className="inline-flex items-center gap-1.5">
                <MapPin className="w-3.5 h-3.5" />
                {job.location}
              </span>
            )}
            {salaryText && (
              <span className="inline-flex items-center gap-1.5 font-semibold text-foreground">
                <DollarSign className="w-3.5 h-3.5 text-emerald-500" />
                {salaryText}
              </span>
            )}
            {job.experience_years != null && (
              <span className="inline-flex items-center gap-1.5">
                <Clock className="w-3.5 h-3.5" />
                {job.experience_years}+ yrs experience
              </span>
            )}
            {job.job_type && (
              <span className="capitalize px-2 py-0.5 rounded-md bg-muted text-foreground font-medium">
                {job.job_type}
              </span>
            )}
          </div>

          {job.skills_required.length > 0 && (
            <div className="flex flex-wrap gap-1.5 pt-1">
              {job.skills_required.map((skill) => (
                <span
                  key={skill}
                  className="px-2.5 py-1 rounded-lg bg-muted/70 border border-border text-xs font-medium text-foreground"
                >
                  {skill}
                </span>
              ))}
            </div>
          )}

          <div className="flex flex-wrap items-center gap-3 pt-2">
            <Link
              href={applyHref}
              data-testid="public-job-apply-cta"
              className="inline-flex items-center justify-center gap-2 h-11 px-6 rounded-xl bg-primary text-primary-foreground text-xs font-bold shadow-md shadow-primary/20 hover:bg-primary/90 transition-colors"
            >
              <Sparkles className="w-4 h-4" />
              <span>Instant Fit Check &amp; Apply Free</span>
              <ArrowRight className="w-4 h-4" />
            </Link>
            <span className="inline-flex items-center gap-1.5 text-[11px] text-muted-foreground">
              <ShieldCheck className="w-4 h-4 text-emerald-500" />
              100% free for candidates • HonestMatch Zero-Fabrication &amp; Privacy Shield
            </span>
          </div>
        </section>

        {/* Interactive Pre-Signup Instant Fit Check Widget */}
        <InstantFitCheckWidget
          jobId={job.id}
          jobTitle={job.title}
          companyName={job.company_name}
        />

        {/* Description & Requirements */}
        <section className="rounded-2xl border border-border bg-card p-6 sm:p-8 shadow-sm space-y-6">
          <div className="space-y-2">
            <h2 className="text-base font-bold text-foreground">Role Overview</h2>
            <p className="text-sm text-muted-foreground whitespace-pre-line leading-relaxed">
              {job.description || "Join the team to work on high-impact engineering challenges."}
            </p>
          </div>

          {job.requirements && (
            <div className="space-y-2 pt-4 border-t border-border">
              <h2 className="text-base font-bold text-foreground">Requirements &amp; Qualifications</h2>
              <p className="text-sm text-muted-foreground whitespace-pre-line leading-relaxed">
                {job.requirements}
              </p>
            </div>
          )}
        </section>
      </div>
    </main>
  );
}
