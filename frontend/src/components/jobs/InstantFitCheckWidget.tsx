"use client";

import React, { useRef, useState } from "react";
import Link from "next/link";
import {
  Sparkles,
  Upload,
  FileText,
  ShieldCheck,
  AlertTriangle,
  CheckCircle2,
  ArrowRight,
  Loader2,
  X,
} from "lucide-react";
import { savePendingJobId, savePendingResumeFile } from "@/lib/pendingJob";

interface FitScoring {
  cv_match: number;
  target_alignment: number;
  compensation_realism: number;
  cultural_signals: number;
  red_flags: number;
  global_score: number;
  recommendation: string;
  ghost_job_risk: "Low" | "Moderate" | "High" | string;
  ghost_signals: string[];
  matched_skills: string[];
  gap_skills: string[];
}

interface PreviewFitResponse {
  job_id: string;
  job_title: string;
  company_name: string;
  parsed_skills: string[];
  experience_years: number;
  scoring: FitScoring;
  stateless_notice: string;
}

interface InstantFitCheckWidgetProps {
  jobId: string;
  jobTitle: string;
  companyName: string;
}

const MAX_PREVIEW_BYTES = 2 * 1024 * 1024; // 2 MB

export function InstantFitCheckWidget({
  jobId,
  jobTitle,
  companyName,
}: InstantFitCheckWidgetProps) {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [skillsInput, setSkillsInput] = useState("");
  const [isDragging, setIsDragging] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<PreviewFitResponse | null>(null);

  const apiBase = (process.env.NEXT_PUBLIC_API_URL || "/api/v1").replace(/\/$/, "");
  const applyHref = `/auth/register?portal=candidate&job_id=${encodeURIComponent(jobId)}`;
  const loginHref = `/auth/login?portal=candidate&from=${encodeURIComponent(`/portal/jobs?job_id=${jobId}`)}`;

  const runPreview = async (fileToSend: File | null, skillsText: string) => {
    setError(null);
    if (!fileToSend && !skillsText.trim()) {
      setError("Drop a resume (PDF, DOCX, TXT) or paste your key skills to run Instant Fit Check.");
      return;
    }
    if (fileToSend && fileToSend.size > MAX_PREVIEW_BYTES) {
      setError("Resume preview file must be 2 MB or smaller.");
      return;
    }

    setIsLoading(true);
    try {
      savePendingJobId(jobId);
      if (fileToSend) {
        await savePendingResumeFile(fileToSend);
      }

      const form = new FormData();
      if (fileToSend) {
        form.append("file", fileToSend);
      }
      if (skillsText.trim()) {
        form.append("skills", skillsText.trim());
      }

      const res = await fetch(`${apiBase}/jobs/public/${encodeURIComponent(jobId)}/preview-fit`, {
        method: "POST",
        body: form,
      });

      if (!res.ok) {
        let detail = "Could not compute Instant Fit Check right now.";
        try {
          const payload = await res.json();
          if (typeof payload?.detail === "string") detail = payload.detail;
        } catch {
          // Ignore parse error
        }
        setError(detail);
        return;
      }

      const data = (await res.json()) as PreviewFitResponse;
      setResult(data);
    } catch {
      setError("Network error running Instant Fit Check. Please try again.");
    } finally {
      setIsLoading(false);
    }
  };

  const handleFilePick = (file: File | null) => {
    if (!file) return;
    setSelectedFile(file);
    void runPreview(file, skillsInput);
  };

  const handleDrop = (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setIsDragging(false);
    const dropped = e.dataTransfer.files?.[0] || null;
    if (dropped) {
      handleFilePick(dropped);
    }
  };

  const handleHandoffClick = () => {
    savePendingJobId(jobId);
    if (selectedFile) {
      void savePendingResumeFile(selectedFile);
    }
  };

  return (
    <section
      data-testid="instant-fit-check-widget"
      className="rounded-2xl border border-primary/25 bg-gradient-to-br from-primary/5 via-card to-emerald-500/5 p-6 sm:p-8 shadow-sm space-y-5"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <div className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-primary/10 text-primary text-[11px] font-bold">
            <Sparkles className="w-3.5 h-3.5" />
            <span>Instant Fit Check • No Login Required</span>
          </div>
          <h2 className="text-lg sm:text-xl font-bold text-foreground">
            See Your 5D Fit Score for {jobTitle}
          </h2>
          <p className="text-xs text-muted-foreground">
            Drop your resume or paste your top skills to check skill alignment and ghost-job risk in seconds. Runs in memory — never stored until you sign up.
          </p>
        </div>
      </div>

      {/* Interactive Drop Zone */}
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setIsDragging(true);
        }}
        onDragLeave={() => setIsDragging(false)}
        onDrop={handleDrop}
        className={`rounded-xl border-2 border-dashed p-5 transition-colors ${
          isDragging
            ? "border-primary bg-primary/10"
            : "border-border bg-card/80 hover:border-primary/50"
        }`}
      >
        <input
          ref={fileInputRef}
          type="file"
          accept=".pdf,.docx,.txt,.rtf"
          data-testid="instant-fit-file-input"
          className="hidden"
          onChange={(e) => handleFilePick(e.target.files?.[0] || null)}
        />

        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-primary/10 text-primary flex items-center justify-center shrink-0">
              {selectedFile ? <FileText className="w-5 h-5" /> : <Upload className="w-5 h-5" />}
            </div>
            <div className="min-w-0">
              {selectedFile ? (
                <div className="flex items-center gap-2">
                  <span className="text-xs font-bold text-foreground truncate">{selectedFile.name}</span>
                  <button
                    type="button"
                    aria-label="Remove selected file"
                    onClick={() => {
                      setSelectedFile(null);
                      if (fileInputRef.current) fileInputRef.current.value = "";
                    }}
                    className="text-muted-foreground hover:text-foreground"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
              ) : (
                <p className="text-xs font-semibold text-foreground">
                  Drag &amp; drop your resume (PDF, DOCX, or TXT up to 2 MB)
                </p>
              )}
              <p className="text-[11px] text-muted-foreground">
                We&apos;ll carry your file into free signup so you never have to upload twice.
              </p>
            </div>
          </div>

          <button
            type="button"
            onClick={() => fileInputRef.current?.click()}
            disabled={isLoading}
            className="inline-flex items-center justify-center gap-1.5 h-9 px-4 rounded-xl border border-border bg-background hover:bg-muted text-xs font-bold text-foreground shrink-0 transition-colors"
          >
            <Upload className="w-3.5 h-3.5" />
            <span>{selectedFile ? "Change File" : "Choose Resume"}</span>
          </button>
        </div>

        {/* Quick Skills Input Alternative */}
        <div className="mt-4 pt-4 border-t border-border/70 flex flex-col sm:flex-row gap-2.5">
          <input
            type="text"
            value={skillsInput}
            onChange={(e) => setSkillsInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                void runPreview(selectedFile, skillsInput);
              }
            }}
            data-testid="instant-fit-skills-input"
            placeholder="Or paste your skills (e.g. Python, FastAPI, PostgreSQL, Kubernetes)..."
            className="flex-1 h-10 px-3.5 rounded-xl border border-border bg-background text-xs text-foreground placeholder:text-muted-foreground focus:outline-none focus:ring-2 focus:ring-primary/40"
          />
          <button
            type="button"
            data-testid="instant-fit-run-btn"
            disabled={isLoading}
            onClick={() => void runPreview(selectedFile, skillsInput)}
            className="inline-flex items-center justify-center gap-1.5 h-10 px-5 rounded-xl bg-primary text-primary-foreground text-xs font-bold hover:bg-primary/90 disabled:opacity-60 transition-colors shrink-0"
          >
            {isLoading ? (
              <>
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
                <span>Scoring...</span>
              </>
            ) : (
              <>
                <Sparkles className="w-3.5 h-3.5" />
                <span>Run Instant Fit Check</span>
              </>
            )}
          </button>
        </div>
      </div>

      {error && (
        <div
          role="alert"
          className="rounded-xl border border-rose-200 dark:border-rose-900/60 bg-rose-50 dark:bg-rose-950/30 px-4 py-3 text-xs font-medium text-rose-700 dark:text-rose-300 flex items-center gap-2"
        >
          <AlertTriangle className="w-4 h-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {/* Live 5D Score Card Result */}
      {result && (
        <div
          data-testid="instant-fit-result"
          className="rounded-xl border border-border bg-card p-5 space-y-4 shadow-sm"
        >
          <div className="flex flex-wrap items-center justify-between gap-4">
            <div className="flex items-center gap-3.5">
              <div
                className={`w-16 h-16 rounded-2xl flex flex-col items-center justify-center font-black border ${
                  result.scoring.global_score >= 4.2
                    ? "bg-emerald-50 dark:bg-emerald-950/50 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-800"
                    : result.scoring.global_score >= 3.5
                    ? "bg-indigo-50 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300 border-indigo-200 dark:border-indigo-800"
                    : "bg-amber-50 dark:bg-amber-950/50 text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-800"
                }`}
              >
                <span className="text-xl leading-none">{result.scoring.global_score}</span>
                <span className="text-[10px] font-bold opacity-75">/ 5.0</span>
              </div>
              <div>
                <div className="text-xs font-bold text-foreground">
                  {result.scoring.recommendation}
                </div>
                <div className="text-[11px] text-muted-foreground mt-0.5">
                  CV Match {result.scoring.cv_match}/5 &bull; Role Fit {result.scoring.target_alignment}/5 &bull; Legitimacy {result.scoring.red_flags}/5
                </div>
              </div>
            </div>

            <div className="flex items-center gap-1.5">
              <span
                className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-[11px] font-bold border ${
                  result.scoring.ghost_job_risk === "Low"
                    ? "bg-emerald-50 dark:bg-emerald-950/50 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-800"
                    : "bg-amber-50 dark:bg-amber-950/50 text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-800"
                }`}
              >
                {result.scoring.ghost_job_risk === "Low" ? (
                  <CheckCircle2 className="w-3.5 h-3.5" />
                ) : (
                  <AlertTriangle className="w-3.5 h-3.5" />
                )}
                Ghost-Job Risk: {result.scoring.ghost_job_risk}
              </span>
            </div>
          </div>

          {/* Matched & Gap Skills */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1">
            <div className="rounded-lg bg-emerald-50/50 dark:bg-emerald-950/20 border border-emerald-200/60 dark:border-emerald-900/50 p-3 space-y-1.5">
              <div className="text-[11px] font-bold text-emerald-700 dark:text-emerald-300">
                Verified Matching Skills ({result.scoring.matched_skills.length})
              </div>
              <div className="flex flex-wrap gap-1">
                {result.scoring.matched_skills.length > 0 ? (
                  result.scoring.matched_skills.map((s) => (
                    <span
                      key={s}
                      className="px-2 py-0.5 rounded-md bg-emerald-100 dark:bg-emerald-900/50 text-emerald-800 dark:text-emerald-200 text-[10px] font-semibold"
                    >
                      {s}
                    </span>
                  ))
                ) : (
                  <span className="text-[11px] text-muted-foreground italic">No direct matches detected yet</span>
                )}
              </div>
            </div>

            <div className="rounded-lg bg-amber-50/50 dark:bg-amber-950/20 border border-amber-200/60 dark:border-amber-900/50 p-3 space-y-1.5">
              <div className="text-[11px] font-bold text-amber-700 dark:text-amber-300">
                Skill Gaps to Address Honestly ({result.scoring.gap_skills.length})
              </div>
              <div className="flex flex-wrap gap-1">
                {result.scoring.gap_skills.length > 0 ? (
                  result.scoring.gap_skills.map((s) => (
                    <span
                      key={s}
                      className="px-2 py-0.5 rounded-md bg-amber-100 dark:bg-amber-900/50 text-amber-800 dark:text-amber-200 text-[10px] font-semibold"
                    >
                      {s}
                    </span>
                  ))
                ) : (
                  <span className="text-[11px] text-emerald-700 dark:text-emerald-300 font-medium">
                    All listed skills covered!
                  </span>
                )}
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 pt-3 border-t border-border">
            <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
              <ShieldCheck className="w-4 h-4 text-emerald-500 shrink-0" />
              <span>{result.stateless_notice}</span>
            </div>

            <div className="flex flex-wrap items-center gap-2.5">
              <Link
                href={loginHref}
                onClick={handleHandoffClick}
                className="text-xs font-semibold text-muted-foreground hover:text-foreground transition-colors"
              >
                Already have an account?
              </Link>
              <Link
                href={applyHref}
                onClick={handleHandoffClick}
                data-testid="instant-fit-unlock-cta"
                className="inline-flex items-center gap-1.5 h-10 px-5 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-bold shadow-sm transition-colors"
              >
                <span>Unlock HonestMatch &amp; 1-Click Apply to {companyName}</span>
                <ArrowRight className="w-3.5 h-3.5" />
              </Link>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
