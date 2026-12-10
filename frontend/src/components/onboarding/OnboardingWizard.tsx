"use client";

import React, { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import {
  Building2,
  Rocket,
  ArrowRight,
  ArrowLeft,
  Loader2,
  Briefcase,
  Upload,
  Sparkles,
  CheckCircle2,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { tenantsApi } from "@/lib/api";
import { toast } from "sonner";
import { cn } from "@/lib/utils";

interface OnboardingWizardProps {
  onComplete: () => void;
}

const INDUSTRIES = [
  "Technology & Software",
  "Healthcare & Life Sciences",
  "Banking & Financial Services",
  "Engineering & Manufacturing",
  "Sales, Marketing & Creative",
  "Consulting & Professional Services",
];

/**
 * Action-first 2-step recruiter onboarding wizard:
 * Step 1: Workspace Name & Industry
 * Step 2: Immediate First Action (Create First Requisition or Bulk Import Resumes)
 * Advanced settings (Logo, Gmail OAuth, ATS, BYOK) live cleanly inside /dashboard/settings.
 */
export function OnboardingWizard({ onComplete }: OnboardingWizardProps) {
  const router = useRouter();
  const [step, setStep] = useState<1 | 2>(1);
  const [loading, setLoading] = useState(false);
  const [workspaceName, setWorkspaceName] = useState("");
  const [industry, setIndustry] = useState(INDUSTRIES[0]);

  useEffect(() => {
    tenantsApi
      .getMe()
      .then((data) => {
        if (data?.name) setWorkspaceName(data.name);
        if (data?.industry) setIndustry(data.industry);
      })
      .catch(() => {});
  }, []);

  const markCompleteAndGo = async (destination?: string) => {
    setLoading(true);
    try {
      await tenantsApi.completeOnboarding();
    } catch {
      // Ignore if already marked complete
    } finally {
      setLoading(false);
      onComplete();
      if (destination) {
        router.push(destination);
      }
    }
  };

  const handleStep1Continue = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!workspaceName.trim()) {
      toast.error("Please enter your workspace or company name.");
      return;
    }
    setLoading(true);
    try {
      await tenantsApi.updateMe({
        name: workspaceName.trim(),
        industry,
      });
    } catch {
      // Allow proceeding even if profile update fails transiently
    } finally {
      setLoading(false);
      setStep(2);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Workspace Quick Setup"
      data-testid="onboarding-2step-wizard"
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/75 backdrop-blur-sm p-4"
    >
      <Card className="w-full max-w-xl rounded-2xl border border-border bg-card shadow-2xl overflow-hidden">
        {/* Header & 2-step indicator */}
        <div className="p-6 border-b border-border bg-muted/20 flex items-start justify-between gap-4">
          <div className="space-y-1">
            <div className="inline-flex items-center gap-1.5 text-[11px] font-bold text-primary">
              <Sparkles className="w-3.5 h-3.5" />
              <span>Step {step} of 2 • 50 Free Trial Credits Ready</span>
            </div>
            <h2 className="text-lg font-bold text-foreground">
              {step === 1 ? "Name Your Recruiting Workspace" : "Launch Your First Pipeline"}
            </h2>
            <p className="text-xs text-muted-foreground">
              {step === 1
                ? "Set your organization identity — configure email, ATS, or BYOK anytime in Settings."
                : "Jump straight into hiring: post your first role or bulk-import resumes for free."}
            </p>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            disabled={loading}
            onClick={() => markCompleteAndGo()}
            aria-label="Skip setup"
            className="h-8 w-8 text-muted-foreground shrink-0"
          >
            <X className="w-4 h-4" />
          </Button>
        </div>

        <div className="p-6">
          {step === 1 ? (
            <form onSubmit={handleStep1Continue} className="space-y-5">
              <div className="space-y-1.5">
                <label htmlFor="wizard-workspace-name" className="text-xs font-semibold text-foreground">
                  Company / Agency Name
                </label>
                <div className="relative">
                  <Building2 className="w-4 h-4 text-muted-foreground absolute left-3.5 top-1/2 -translate-y-1/2" />
                  <input
                    id="wizard-workspace-name"
                    type="text"
                    required
                    autoFocus
                    value={workspaceName}
                    onChange={(e) => setWorkspaceName(e.target.value)}
                    placeholder="e.g. Acme Talent Partners"
                    className="w-full h-11 pl-10 pr-4 rounded-xl border border-border bg-muted/40 focus:bg-background focus:border-primary text-sm text-foreground outline-none transition-colors"
                  />
                </div>
              </div>

              <div className="space-y-1.5">
                <label className="text-xs font-semibold text-foreground block">Primary Hiring Focus</label>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  {INDUSTRIES.map((ind) => (
                    <button
                      key={ind}
                      type="button"
                      onClick={() => setIndustry(ind)}
                      className={cn(
                        "px-3 py-2.5 rounded-xl border text-left text-xs font-medium transition-colors flex items-center justify-between",
                        industry === ind
                          ? "border-primary bg-primary/10 text-primary font-semibold"
                          : "border-border bg-card hover:bg-muted/50 text-foreground"
                      )}
                    >
                      <span className="truncate">{ind}</span>
                      {industry === ind && <CheckCircle2 className="w-3.5 h-3.5 shrink-0" />}
                    </button>
                  ))}
                </div>
              </div>

              <div className="flex items-center justify-between pt-3 border-t border-border">
                <button
                  type="button"
                  disabled={loading}
                  onClick={() => markCompleteAndGo()}
                  className="text-xs font-medium text-muted-foreground hover:text-foreground transition-colors"
                >
                  Skip for now
                </button>
                <Button
                  type="submit"
                  disabled={loading}
                  className="h-10 px-5 rounded-xl bg-primary hover:bg-primary/90 text-primary-foreground text-xs font-bold gap-1.5"
                >
                  {loading ? <Loader2 className="w-4 h-4 animate-spin" /> : null}
                  <span>Continue</span>
                  <ArrowRight className="w-3.5 h-3.5" />
                </Button>
              </div>
            </form>
          ) : (
            <div className="space-y-5">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5">
                <button
                  type="button"
                  disabled={loading}
                  data-testid="wizard-action-create-job"
                  onClick={() => markCompleteAndGo("/dashboard/jobs/create")}
                  className="group p-5 rounded-2xl border border-primary/30 bg-primary/5 hover:bg-primary/10 text-left space-y-2.5 transition-colors"
                >
                  <div className="w-10 h-10 rounded-xl bg-primary text-primary-foreground flex items-center justify-center shadow-sm">
                    <Briefcase className="w-5 h-5" />
                  </div>
                  <div className="space-y-1">
                    <p className="text-sm font-bold text-foreground flex items-center gap-1.5">
                      Create First Job
                      <ArrowRight className="w-3.5 h-3.5 text-primary transition-transform group-hover:translate-x-0.5" />
                    </p>
                    <p className="text-xs text-muted-foreground leading-relaxed">
                      Publish a role, get a shareable apply link, and run a 5-credit Lean AI Swarm.
                    </p>
                  </div>
                </button>

                <button
                  type="button"
                  disabled={loading}
                  data-testid="wizard-action-import-resumes"
                  onClick={() => markCompleteAndGo("/dashboard/candidates")}
                  className="group p-5 rounded-2xl border border-border bg-muted/20 hover:border-primary/40 hover:bg-muted/40 text-left space-y-2.5 transition-colors"
                >
                  <div className="w-10 h-10 rounded-xl bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 flex items-center justify-center">
                    <Upload className="w-5 h-5" />
                  </div>
                  <div className="space-y-1">
                    <p className="text-sm font-bold text-foreground flex items-center gap-1.5">
                      Bulk Import Resumes
                      <ArrowRight className="w-3.5 h-3.5 text-emerald-500 transition-transform group-hover:translate-x-0.5" />
                    </p>
                    <p className="text-xs text-muted-foreground leading-relaxed">
                      Drag &amp; drop PDF/DOCX resumes for free (0 credits) into your Kanban pipeline.
                    </p>
                  </div>
                </button>
              </div>

              <div className="flex items-center justify-between pt-3 border-t border-border">
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  disabled={loading}
                  onClick={() => setStep(1)}
                  className="text-xs gap-1"
                >
                  <ArrowLeft className="w-3.5 h-3.5" />
                  <span>Back</span>
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={loading}
                  onClick={() => markCompleteAndGo()}
                  className="h-9 px-4 rounded-xl text-xs font-semibold gap-1.5"
                >
                  <Rocket className="w-3.5 h-3.5 text-primary" />
                  <span>Explore Dashboard</span>
                </Button>
              </div>
            </div>
          )}
        </div>
      </Card>
    </div>
  );
}
