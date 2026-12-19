"use client";

import React, { useState, useEffect, useRef, Suspense } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import {
  Search, Briefcase, Building2, MapPin, DollarSign,
  CheckCircle2, AlertTriangle, Shield, ShieldCheck, Check,
  Compass, FileText, ChevronRight, X, ArrowRight,
  Loader2, RefreshCw, Sparkles, Copy, Share2
} from "lucide-react";
import {
  candidatePortalApi,
  type MatchedJob,
  type TailoredResumeAdvice
} from "@/lib/api";
import {
  clearPendingJobId,
  consumePendingResumeFile,
  getPendingJobId,
} from "@/lib/pendingJob";
import { Card } from "@/components/ui/Card";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import { Badge } from "@/components/ui/Badge";
import { toast } from "sonner";

function CandidateJobsContent() {
  const queryClient = useQueryClient();
  const searchParams = useSearchParams();
  const [searchTerm, setSearchTerm] = useState("");
  const [remoteOnly, setRemoteOnly] = useState(false);
  const [minScore, setMinScore] = useState<number>(0);
  const [selectedJobForModal, setSelectedJobForModal] = useState<MatchedJob | null>(null);
  const [pendingJobId] = useState<string | null>(() => getPendingJobId());
  const [dismissedSpotlightId, setDismissedSpotlightId] = useState<string | null>(null);
  const [tailorModalJob, setTailorModalJob] = useState<MatchedJob | null>(null);
  const [tailorAdvice, setTailorAdvice] = useState<TailoredResumeAdvice | null>(null);
  const [loadingTailor, setLoadingTailor] = useState(false);
  const [applyingJobId, setApplyingJobId] = useState<string | null>(null);
  const [appliedCelebrationJob, setAppliedCelebrationJob] = useState<MatchedJob | null>(null);
  const [copiedBulletIdx, setCopiedBulletIdx] = useState<number | null>(null);
  const [copiedShareLink, setCopiedShareLink] = useState(false);
  const handoffSyncedRef = useRef(false);

  // Fetch jobs with resilient error tracking
  const { data: jobs = [], isLoading, isError, refetch } = useQuery({
    queryKey: ["candidate-jobs", searchTerm, remoteOnly, minScore],
    queryFn: () =>
      candidatePortalApi.listJobs({
        search: searchTerm || undefined,
        remote_only: remoteOnly || undefined,
        min_score: minScore > 0 ? minScore : undefined,
      }),
    retry: 2,
  });

  // Auto-sync any resume file carried over from Instant Fit Check on /jobs/[id]
  useEffect(() => {
    if (handoffSyncedRef.current) return;
    handoffSyncedRef.current = true;
    const carriedFile = consumePendingResumeFile();
    if (!carriedFile) return;

    const formData = new FormData();
    formData.append("file", carriedFile);
    candidatePortalApi
      .uploadResume(formData)
      .then(() => {
        toast.success("Resume synced from Instant Fit Check!", {
          description: "Your 5D Fit scores and HonestMatch audits are now live.",
        });
        queryClient.invalidateQueries({ queryKey: ["candidate-jobs"] });
        queryClient.invalidateQueries({ queryKey: ["candidate-profile"] });
      })
      .catch(() => {
        toast.info("Upload your resume in Profile to unlock personalized HonestMatch bullet audits.");
      });
  }, [queryClient]);

  // Derive auto-opened spotlight modal when arriving from /jobs/[id] -> signup/login
  const targetJobId = searchParams.get("job_id") || searchParams.get("jobId") || pendingJobId;
  const autoSpotlightJob =
    !selectedJobForModal && targetJobId && dismissedSpotlightId !== targetJobId
      ? jobs.find((j) => j.id === targetJobId) || null
      : null;
  const activeJobModal = selectedJobForModal || autoSpotlightJob;

  const closeJobModal = (jobId?: string) => {
    clearPendingJobId();
    if (jobId) setDismissedSpotlightId(jobId);
    setSelectedJobForModal(null);
  };

  // Apply mutation
  const applyMutation = useMutation({
    mutationFn: (jobId: string) => candidatePortalApi.applyToJob(jobId),
    onSuccess: (res, jobId) => {
      toast.success("Application Submitted!", {
        description: res.message || "Applied successfully.",
        icon: <CheckCircle2 className="w-4 h-4 text-emerald-600" />,
      });
      queryClient.invalidateQueries({ queryKey: ["candidate-jobs"] });
      queryClient.invalidateQueries({ queryKey: ["candidate-applications"] });
      const appliedMatch =
        jobs.find((j) => j.id === jobId) ||
        (activeJobModal?.id === jobId ? activeJobModal : null) ||
        (tailorModalJob?.id === jobId ? tailorModalJob : null);
      if (activeJobModal && activeJobModal.id === jobId) {
        closeJobModal(jobId);
      }
      if (tailorModalJob && tailorModalJob.id === jobId) {
        setTailorModalJob(null);
        setTailorAdvice(null);
      }
      if (appliedMatch) {
        setAppliedCelebrationJob({ ...appliedMatch, has_applied: true });
        setCopiedShareLink(false);
      }
    },
    onError: (err: any) => {
      toast.error("Application Failed", {
        description: err.response?.data?.detail || "Could not complete application.",
      });
    },
  });

  const handleCopyBullet = async (text: string, idx: number) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedBulletIdx(idx);
      toast.success("Copied HonestMatch bullet to clipboard");
      setTimeout(() => setCopiedBulletIdx((cur) => (cur === idx ? null : cur)), 2000);
    } catch {
      toast.error("Could not copy to clipboard");
    }
  };

  const handleCopyPrivacySafeShare = async (job: MatchedJob) => {
    const origin = typeof window !== "undefined" ? window.location.origin : "https://dvttalent.com";
    const shareUrl = `${origin}/jobs/${encodeURIComponent(job.id)}`;
    const shareText = `Just ran an Instant Fit Check (${job.scoring.global_score}/5.0 match) for ${job.title} at ${job.company_name}. Check your 5D fit free: ${shareUrl}`;
    try {
      await navigator.clipboard.writeText(shareText);
      setCopiedShareLink(true);
      toast.success("Privacy-safe role link copied!", {
        description: "Zero personal resume data included.",
      });
      setTimeout(() => setCopiedShareLink(false), 2500);
    } catch {
      toast.error("Could not copy share link");
    }
  };

  const handleApply = (jobId: string) => {
    setApplyingJobId(jobId);
    applyMutation.mutate(jobId, {
      onSettled: () => setApplyingJobId(null),
    });
  };

  const handleOpenTailor = async (job: MatchedJob) => {
    setTailorModalJob(job);
    setLoadingTailor(true);
    try {
      const advice = await candidatePortalApi.tailorResume(job.id);
      setTailorAdvice(advice);
    } catch (err: any) {
      toast.error("ATS Tailoring Failed", {
        description: err.response?.data?.detail || "Could not analyze resume for this role.",
      });
      setTailorModalJob(null);
    } finally {
      setLoadingTailor(false);
    }
  };

  return (
    <div className="space-y-6">
      {/* Header and Search */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-black tracking-tight text-slate-900 dark:text-white break-words">
            Career-Ops Matched Vacancies
          </h1>
          <p className="text-xs text-slate-500 dark:text-slate-400 font-medium mt-1">
            Requisitions ranked by our 5-dimension engine. Block G automatically flags ghost jobs.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5 w-full md:w-auto">
          <div className="w-full sm:w-64 relative">
            <Search className="w-4 h-4 absolute left-3.5 top-1/2 -translate-y-1/2 text-slate-400" />
            <Input
              placeholder="Search role, skills, or company..."
              value={searchTerm}
              onChange={(e) => setSearchTerm(e.target.value)}
              className="pl-10 bg-white dark:bg-slate-900 border-slate-200 dark:border-slate-800 text-slate-900 dark:text-white placeholder:text-slate-400 text-xs h-10 rounded-xl"
            />
          </div>

          <Button
            type="button"
            variant={remoteOnly ? "primary" : "outline"}
            size="sm"
            aria-pressed={remoteOnly}
            onClick={() => setRemoteOnly((prev) => !prev)}
            className="h-10 px-3.5 rounded-xl text-xs font-semibold whitespace-nowrap"
          >
            Remote Only
          </Button>

          <select
            aria-label="Minimum Fit Score"
            value={minScore}
            onChange={(e) => setMinScore(parseFloat(e.target.value) || 0)}
            className="h-10 rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 px-3 text-xs font-semibold text-slate-800 dark:text-slate-200 outline-none focus:ring-2 focus:ring-indigo-500 cursor-pointer"
          >
            <option value={0}>Any Match Score</option>
            <option value={3.0}>3.0+ / 5.0 Match</option>
            <option value={3.5}>3.5+ / 5.0 Match</option>
            <option value={4.0}>4.0+ / 5.0 Match</option>
          </select>
        </div>
      </div>

      {/* Jobs Grid */}
      {isError ? (
        <div className="p-12 text-center bg-white dark:bg-slate-900 rounded-2xl border border-rose-200 dark:border-rose-900/60 space-y-3">
          <AlertTriangle className="w-10 h-10 text-rose-500 mx-auto" />
          <h3 className="text-base font-bold text-slate-900 dark:text-white break-words">Failed to load vacancies</h3>
          <p className="text-xs text-slate-500 dark:text-slate-400 max-w-sm mx-auto">
            Unable to connect to the job directory. Please check your network and try again.
          </p>
          <Button variant="outline" size="sm" onClick={() => refetch()} className="gap-1.5 text-xs font-semibold">
            <RefreshCw className="w-3.5 h-3.5" />
            Retry
          </Button>
        </div>
      ) : isLoading ? (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {[1, 2, 3, 4].map((i) => (
            <div key={i} className="h-48 bg-white dark:bg-slate-900 rounded-2xl animate-pulse motion-reduce:animate-none border border-slate-200 dark:border-slate-800" />
          ))}
        </div>
      ) : jobs.length === 0 ? (
        <div className="p-16 text-center bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800">
          <Briefcase className="w-12 h-12 text-slate-300 dark:text-slate-600 mx-auto mb-3" />
          <h3 className="text-base font-bold text-slate-800 dark:text-slate-200 break-words">No matching jobs found</h3>
          <p className="text-xs text-slate-500 dark:text-slate-400 mt-1">
            Try adjusting your search query or uploading an updated resume with more skills.
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
          {jobs.map((job) => {
            const score = job.scoring.global_score;
            const ghostRisk = job.scoring.ghost_job_risk;

            return (
              <Card
                key={job.id}
                className="p-6 bg-white dark:bg-slate-900 border-slate-200 dark:border-slate-800 shadow-sm hover:shadow-md transition-colors duration-150 rounded-2xl space-y-4 flex flex-col justify-between"
              >
                <div>
                  <div className="flex items-start justify-between gap-3 min-w-0">
                    <div className="min-w-0 flex-1">
                      <h3
                        onClick={() => setSelectedJobForModal(job)}
                        className="text-base font-bold text-slate-900 dark:text-white hover:text-indigo-600 dark:hover:text-indigo-400 cursor-pointer transition-colors break-words line-clamp-2"
                      >
                        {job.title}
                      </h3>
                      <div className="flex items-center gap-2 mt-1 text-xs text-slate-600 dark:text-slate-400 font-medium truncate">
                        <Building2 className="w-3.5 h-3.5 text-slate-400 flex-shrink-0" />
                        <span className="truncate">{job.company_name}</span>
                        {job.location && (
                          <>
                            <span>&bull;</span>
                            <span className="flex items-center gap-1 truncate">
                              <MapPin className="w-3.5 h-3.5 text-slate-400 flex-shrink-0" />
                              <span className="truncate">{job.location}</span>
                            </span>
                          </>
                        )}
                        {job.remote && (
                          <Badge variant="outline" className="text-[10px] font-bold text-emerald-700 dark:text-emerald-400 bg-emerald-50 dark:bg-emerald-950/50 border-emerald-200 dark:border-emerald-800/60 py-0 flex-shrink-0">
                            Remote
                          </Badge>
                        )}
                      </div>
                    </div>

                    {/* Match Score Display */}
                    <div
                      onClick={() => setSelectedJobForModal(job)}
                      className="cursor-pointer text-center flex-shrink-0"
                    >
                      <div
                        className={`w-12 h-12 rounded-xl flex flex-col items-center justify-center font-black text-sm shadow-sm border ${
                          score >= 4.5
                            ? "bg-emerald-50 dark:bg-emerald-950/60 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-800/60"
                            : score >= 4.0
                            ? "bg-indigo-50 dark:bg-indigo-950/60 text-indigo-700 dark:text-indigo-300 border-indigo-200 dark:border-indigo-800/60"
                            : "bg-amber-50 dark:bg-amber-950/60 text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-800/60"
                        }`}
                      >
                        <span>{score}</span>
                        <span className="text-[9px] font-bold opacity-70">/ 5.0</span>
                      </div>
                    </div>
                  </div>

                  {/* Skills tags */}
                  {job.skills_required && job.skills_required.length > 0 && (
                    <div className="flex flex-wrap gap-1.5 mt-3">
                      {job.skills_required.slice(0, 5).map((sk) => {
                        const isMatched = job.scoring.matched_skills.some(
                          (m) => m.toLowerCase() === sk.toLowerCase()
                        );
                        return (
                          <span
                            key={sk}
                            className={`text-[10px] font-semibold px-2 py-0.5 rounded-md border ${
                              isMatched
                                ? "bg-emerald-50 text-emerald-700 border-emerald-200"
                                : "bg-slate-100 text-slate-600 border-slate-200"
                            }`}
                          >
                            {sk}
                          </span>
                        );
                      })}
                      {job.skills_required.length > 5 && (
                        <span className="text-[10px] text-slate-400 font-medium px-1">
                          +{job.skills_required.length - 5} more
                        </span>
                      )}
                    </div>
                  )}

                  {/* Ghost job & Recommendation */}
                  <div className="flex items-center justify-between text-xs mt-3 pt-3 border-t border-slate-100">
                    <span className="text-[11px] font-medium text-slate-500 truncate max-w-[240px]">
                      {job.scoring.recommendation}
                    </span>
                    {ghostRisk === "Low" ? (
                      <span className="text-[10px] font-bold text-emerald-600 flex items-center gap-1">
                        <Check className="w-3 h-3" /> Live
                      </span>
                    ) : (
                      <span className="text-[10px] font-bold text-amber-600 flex items-center gap-1">
                        <AlertTriangle className="w-3 h-3" /> {ghostRisk} Risk
                      </span>
                    )}
                  </div>
                </div>

                {/* Card Actions */}
                <div className="flex items-center justify-between gap-2 pt-2 border-t border-slate-100">
                  <div className="flex items-center gap-2">
                    <button
                      onClick={() => setSelectedJobForModal(job)}
                      className="text-xs font-bold text-indigo-600 hover:text-indigo-800"
                    >
                      5D Audit
                    </button>
                    <span className="text-slate-300">/</span>
                    <button
                      onClick={() => handleOpenTailor(job)}
                      data-testid={`honestmatch-btn-${job.id}`}
                      className="text-xs font-bold text-emerald-600 hover:text-emerald-800 flex items-center gap-1"
                    >
                      <ShieldCheck className="w-3.5 h-3.5" />
                      HonestMatch
                    </button>
                    <span className="text-slate-300">&bull;</span>
                    <Link
                      href={`/portal/interview-prep?jobId=${job.id}`}
                      className="text-xs font-bold text-purple-600 hover:text-purple-800 flex items-center gap-1"
                    >
                      <Compass className="w-3 h-3" />
                      STAR
                    </Link>
                  </div>

                  {job.has_applied ? (
                    <Badge className="bg-emerald-100 text-emerald-800 border-emerald-200 font-bold text-xs py-1 px-2.5">
                      <Check className="w-3 h-3 mr-1 inline" />
                      Applied
                    </Badge>
                  ) : (
                    <Button
                      size="sm"
                      onClick={() => handleApply(job.id)}
                      disabled={applyingJobId === job.id || applyMutation.isPending}
                      className="bg-indigo-600 hover:bg-indigo-700 text-white font-semibold text-xs px-3.5 h-8 rounded-xl shadow-sm flex items-center gap-1.5"
                    >
                      {applyingJobId === job.id ? (
                        <>
                          <Loader2 className="w-3 h-3 animate-spin" />
                          Applying...
                        </>
                      ) : (
                        "1-Click Apply"
                      )}
                    </Button>
                  )}
                </div>
              </Card>
            );
          })}
        </div>
      )}

      {/* 5-Dimension Audit Modal */}
      {activeJobModal && (
        <div className="fixed inset-0 z-50 bg-slate-900/60 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="bg-card rounded-xl max-w-xl w-full max-h-[90vh] overflow-y-auto p-6 space-y-6 shadow-sm border border-border text-foreground">
            <div className="flex items-start justify-between">
              <div>
                <Badge variant="outline" className="text-indigo-600 dark:text-indigo-400 border-indigo-200 dark:border-indigo-800 bg-indigo-50 dark:bg-indigo-950/50 font-bold text-[10px] mb-1">
                  Career-Ops Full A-H Audit
                </Badge>
                <h2 className="text-xl font-bold text-slate-900 dark:text-white break-words">{activeJobModal.title}</h2>
                <p className="text-xs text-slate-500 dark:text-slate-400 font-medium">{activeJobModal.company_name}</p>
              </div>
              <button
                onClick={() => closeJobModal(activeJobModal.id)}
                className="p-1.5 rounded-lg text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
              >
                <X className="w-5 h-5" />
              </button>
            </div>

            {/* Global Score Summary */}
            <div className="p-4 rounded-2xl bg-slate-50 dark:bg-slate-800/60 border border-slate-200 dark:border-slate-700/60 flex items-center justify-between">
              <div>
                <div className="text-xs text-slate-500 dark:text-slate-400 font-medium">Career-Ops Global Score</div>
                <div className="text-2xl font-black text-slate-900 dark:text-white break-words">
                  {activeJobModal.scoring.global_score} <span className="text-sm font-semibold text-slate-400">/ 5.0</span>
                </div>
                <div className="text-xs font-semibold text-indigo-600 dark:text-indigo-400 mt-0.5">
                  {activeJobModal.scoring.recommendation}
                </div>
              </div>
              <div className="text-right">
                <div className="text-xs text-slate-500 dark:text-slate-400 font-medium">Ghost Job Risk</div>
                <Badge className={`mt-1 font-bold ${
                  activeJobModal.scoring.ghost_job_risk === "Low"
                    ? "bg-emerald-100 dark:bg-emerald-950/80 text-emerald-800 dark:text-emerald-300"
                    : activeJobModal.scoring.ghost_job_risk === "Moderate"
                    ? "bg-amber-100 dark:bg-amber-950/80 text-amber-800 dark:text-amber-300"
                    : "bg-rose-100 dark:bg-rose-950/80 text-rose-800 dark:text-rose-300"
                }`}>
                  {activeJobModal.scoring.ghost_job_risk} Risk
                </Badge>
              </div>
            </div>

            {/* 5 Dimensions Breakdown */}
            <div className="space-y-3">
              <h4 className="text-xs font-bold text-slate-700 dark:text-slate-300 font-semibold break-words">
                Dimensional Breakdown
              </h4>
              <div className="space-y-2 text-xs">
                {[
                  { label: "1. Match con CV (Skills & Experience)", val: activeJobModal.scoring.cv_match },
                  { label: "2. North Star Alignment (Target Archetype)", val: activeJobModal.scoring.target_alignment },
                  { label: "3. Compensation Realism", val: activeJobModal.scoring.compensation_realism },
                  { label: "4. Cultural Signals & Remote", val: activeJobModal.scoring.cultural_signals },
                  { label: "5. Red Flags & Legitimacy", val: activeJobModal.scoring.red_flags },
                ].map((d, i) => (
                  <div key={i} className="flex items-center justify-between p-2.5 rounded-xl bg-slate-50 dark:bg-slate-800/60 border border-slate-100 dark:border-slate-700/60">
                    <span className="font-medium text-slate-700 dark:text-slate-300">{d.label}</span>
                    <span className="font-extrabold text-slate-900 dark:text-white">{d.val} / 5.0</span>
                  </div>
                ))}
              </div>
            </div>

            {/* Skills Matched vs Missing */}
            <div className="space-y-3">
              <h4 className="text-xs font-bold text-slate-700 font-semibold break-words">
                Skills Verification
              </h4>
              <div className="space-y-2">
                <div>
                  <span className="text-[11px] font-semibold text-emerald-700 block mb-1">
                    ✓ Verified In Your Profile:
                  </span>
                  <div className="flex flex-wrap gap-1">
                    {activeJobModal.scoring.matched_skills.map((s) => (
                      <Badge key={s} className="bg-emerald-50 text-emerald-700 border-emerald-200 text-[10px]">
                        {s}
                      </Badge>
                    ))}
                    {activeJobModal.scoring.matched_skills.length === 0 && (
                      <span className="text-xs text-slate-400 italic">None detected</span>
                    )}
                  </div>
                </div>

                <div>
                  <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-amber-700 mb-1">
                    <AlertTriangle className="w-3.5 h-3.5" />
                    Missing / Unstated Skills:
                  </span>
                  <div className="flex flex-wrap gap-1">
                    {activeJobModal.scoring.gap_skills.map((s) => (
                      <Badge key={s} variant="outline" className="text-slate-600 border-slate-200 text-[10px]">
                        {s}
                      </Badge>
                    ))}
                  </div>
                </div>
              </div>
            </div>

            {/* Modal Footer Actions */}
            <div className="flex flex-wrap items-center justify-between gap-2 pt-4 border-t border-slate-200 dark:border-slate-800">
              <div className="flex items-center gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    const target = activeJobModal;
                    closeJobModal(target.id);
                    void handleOpenTailor(target);
                  }}
                  className="text-xs font-semibold text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-800"
                >
                  <ShieldCheck className="w-3.5 h-3.5 mr-1 text-emerald-600" />
                  HonestMatch Audit
                </Button>
                <Link href={`/portal/interview-prep?jobId=${activeJobModal.id}`}>
                  <Button variant="outline" size="sm" className="text-xs font-semibold">
                    <Compass className="w-3.5 h-3.5 mr-1 text-blue-600" />
                    STAR Prep
                  </Button>
                </Link>
              </div>

              {activeJobModal.has_applied ? (
                <Badge className="bg-emerald-100 text-emerald-800 text-xs py-1.5 px-3 font-bold">
                  Applied
                </Badge>
              ) : (
                <Button
                  size="sm"
                  data-testid="spotlight-apply-btn"
                  onClick={() => handleApply(activeJobModal.id)}
                  disabled={applyMutation.isPending}
                  className="bg-indigo-600 hover:bg-indigo-700 text-white font-semibold text-xs px-5"
                >
                  {applyMutation.isPending ? (
                    <>
                      <Loader2 className="w-3.5 h-3.5 animate-spin mr-1.5" />
                      Applying...
                    </>
                  ) : (
                    "1-Click Apply"
                  )}
                </Button>
              )}
            </div>
          </div>
        </div>
      )}

      {/* HonestMatch Zero-Fabrication ATS Tailoring Modal */}
      {tailorModalJob && (
        <div
          data-testid="honestmatch-modal"
          className="fixed inset-0 z-50 bg-slate-900/60 backdrop-blur-sm flex items-center justify-center p-4"
        >
          <div className="bg-card rounded-xl max-w-xl w-full max-h-[90vh] overflow-y-auto p-6 space-y-6 shadow-sm border border-border text-foreground">
            <div className="flex items-start justify-between">
              <div>
                <div className="flex flex-wrap items-center gap-1.5 mb-1">
                  <Badge variant="outline" className="text-emerald-700 dark:text-emerald-400 border-emerald-200 dark:border-emerald-800 bg-emerald-50 dark:bg-emerald-950/50 font-bold text-[10px]">
                    <ShieldCheck className="w-3 h-3 mr-1 inline" />
                    HonestMatch Zero-Fabrication Audit
                  </Badge>
                  {tailorAdvice?.tailoring_mode && (
                    <Badge variant="outline" className="text-[10px] font-semibold">
                      {tailorAdvice.tailoring_mode === "ai" ? "AI Grounded" : "Deterministic Verified"}
                    </Badge>
                  )}
                </div>
                <h2 className="text-xl font-bold text-slate-900 dark:text-white break-words">{tailorModalJob.title}</h2>
                <p className="text-xs text-slate-500 dark:text-slate-400 font-medium">{tailorModalJob.company_name}</p>
              </div>
              <button
                onClick={() => {
                  setTailorModalJob(null);
                  setTailorAdvice(null);
                }}
                className="p-1.5 rounded-lg text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
              >
                <X className="w-5 h-5" />
              </button>
            </div>

            {loadingTailor ? (
              <div className="py-12 text-center space-y-2">
                <div className="w-8 h-8 border-2 border-emerald-600 border-t-transparent rounded-full animate-spin mx-auto" />
                <p className="text-xs font-semibold text-slate-600 dark:text-slate-400">Running HonestMatch audit against your real resume...</p>
              </div>
            ) : tailorAdvice ? (
              <div className="space-y-5">
                {/* Score */}
                <div className="p-4 rounded-2xl bg-emerald-50 dark:bg-emerald-950/60 border border-emerald-200 dark:border-emerald-800/60 flex items-center justify-between gap-4">
                  <div>
                    <div className="text-xs text-emerald-800 dark:text-emerald-300 font-medium">HonestMatch ATS Score</div>
                    <div className="text-3xl font-black text-emerald-900 dark:text-emerald-200 break-words">{tailorAdvice.ats_score}%</div>
                    {typeof tailorAdvice.daily_ai_remaining === "number" && (
                      <div className="text-[10px] text-emerald-700 dark:text-emerald-400 font-medium mt-0.5">
                        {tailorAdvice.daily_ai_remaining} free AI audits left today
                      </div>
                    )}
                  </div>
                  <div className="text-right max-w-xs">
                    <span className="text-[11px] font-semibold text-emerald-800 dark:text-emerald-300">
                      {tailorAdvice.zero_fabrication_audit}
                    </span>
                  </div>
                </div>

                {/* Verified Matched Keywords */}
                {tailorAdvice.matched_keywords && tailorAdvice.matched_keywords.length > 0 && (
                  <div className="space-y-1.5">
                    <h4 className="text-xs font-bold text-emerald-700 dark:text-emerald-300">
                      Verified Skills Found on Your Resume
                    </h4>
                    <div className="flex flex-wrap gap-1.5">
                      {tailorAdvice.matched_keywords.map((kw) => (
                        <span key={kw} className="text-[11px] font-bold px-2.5 py-1 rounded-lg bg-emerald-50 dark:bg-emerald-950/40 text-emerald-800 dark:text-emerald-200 border border-emerald-200 dark:border-emerald-800">
                          {kw}
                        </span>
                      ))}
                    </div>
                  </div>
                )}

                {/* Missing Keywords */}
                {tailorAdvice.missing_keywords.length > 0 && (
                  <div className="space-y-2">
                    <h4 className="text-xs font-bold text-slate-700 dark:text-slate-300 font-semibold break-words">
                      Target ATS Keywords to Weave In (Only If Authentic)
                    </h4>
                    <p className="text-[11px] text-slate-500 dark:text-slate-400">
                      If you genuinely have experience with these skills, surface them clearly in your project bullets:
                    </p>
                    <div className="flex flex-wrap gap-1.5">
                      {tailorAdvice.missing_keywords.map((kw) => (
                        <span key={kw} className="text-[11px] font-bold px-2.5 py-1 rounded-lg bg-amber-50 dark:bg-amber-950/40 text-amber-800 dark:text-amber-200 border border-amber-200 dark:border-amber-800">
                          {kw}
                        </span>
                      ))}
                    </div>
                  </div>
                )}

                {/* Rephrasing Suggestions */}
                <div className="space-y-3">
                  <h4 className="text-xs font-bold text-slate-700 dark:text-slate-300 font-semibold break-words">
                    HonestMatch Grounded Bullet Refinements
                  </h4>
                  {tailorAdvice.suggested_bullet_enhancements.map((enh, i) => (
                    <div key={i} className="p-3.5 rounded-xl bg-slate-50 dark:bg-slate-800/60 border border-slate-200 dark:border-slate-700 space-y-2 text-xs">
                      <div className="text-slate-500 dark:text-slate-400 line-through">
                        &ldquo;{enh.original_pattern}&rdquo;
                      </div>
                      <div className="flex items-start justify-between gap-2 font-semibold text-emerald-800 dark:text-emerald-200 bg-white dark:bg-slate-900 p-2.5 rounded-lg border border-emerald-100 dark:border-emerald-800">
                        <span>&ldquo;{enh.career_ops_enhanced}&rdquo;</span>
                        <button
                          type="button"
                          onClick={() => void handleCopyBullet(enh.career_ops_enhanced, i)}
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-md text-[10px] font-bold bg-emerald-50 dark:bg-emerald-950 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-100 shrink-0"
                        >
                          {copiedBulletIdx === i ? <Check className="w-3 h-3" /> : <Copy className="w-3 h-3" />}
                          {copiedBulletIdx === i ? "Copied" : "Copy"}
                        </button>
                      </div>
                      <div className="text-[10px] text-slate-400 italic">
                        Why: {enh.rationale}
                      </div>
                    </div>
                  ))}
                </div>

                {/* Footer Apply CTA */}
                <div className="flex items-center justify-between pt-3 border-t border-border">
                  <Link href={`/portal/interview-prep?jobId=${tailorModalJob.id}`}>
                    <Button variant="outline" size="sm" className="text-xs font-semibold">
                      <Compass className="w-3.5 h-3.5 mr-1 text-purple-600" />
                      STAR Interview Prep
                    </Button>
                  </Link>
                  {tailorModalJob.has_applied ? (
                    <Badge className="bg-emerald-100 text-emerald-800 text-xs py-1.5 px-3 font-bold">
                      Applied
                    </Badge>
                  ) : (
                    <Button
                      size="sm"
                      onClick={() => handleApply(tailorModalJob.id)}
                      disabled={applyMutation.isPending}
                      className="bg-indigo-600 hover:bg-indigo-700 text-white font-semibold text-xs px-5"
                    >
                      1-Click Apply Now
                    </Button>
                  )}
                </div>
              </div>
            ) : null}
          </div>
        </div>
      )}

      {/* Post-Apply Celebration & Dual Viral Loop Modal */}
      {appliedCelebrationJob && (
        <div
          data-testid="post-apply-celebration-modal"
          className="fixed inset-0 z-50 bg-slate-900/60 backdrop-blur-sm flex items-center justify-center p-4"
        >
          <div className="bg-card rounded-2xl max-w-md w-full p-6 space-y-5 shadow-xl border border-border text-foreground">
            <div className="flex items-start justify-between gap-3">
              <div className="flex items-center gap-3">
                <div className="w-11 h-11 rounded-2xl bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 flex items-center justify-center shrink-0">
                  <CheckCircle2 className="w-6 h-6" />
                </div>
                <div>
                  <h2 className="text-lg font-extrabold text-foreground">Application Sent!</h2>
                  <p className="text-xs text-muted-foreground">
                    {appliedCelebrationJob.title} at {appliedCelebrationJob.company_name}
                  </p>
                </div>
              </div>
              <button
                type="button"
                aria-label="Close celebration modal"
                onClick={() => setAppliedCelebrationJob(null)}
                className="p-1.5 rounded-lg text-muted-foreground hover:bg-muted transition-colors"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="rounded-xl bg-muted/50 border border-border p-4 flex items-center justify-between">
              <div>
                <div className="text-[11px] font-semibold text-muted-foreground">Snapshot 5D Fit Score</div>
                <div className="text-xl font-black text-foreground">
                  {appliedCelebrationJob.scoring.global_score} <span className="text-xs font-semibold text-muted-foreground">/ 5.0</span>
                </div>
              </div>
              <Badge className="bg-emerald-100 dark:bg-emerald-950/60 text-emerald-800 dark:text-emerald-300 border-emerald-200 dark:border-emerald-800 font-bold text-[11px]">
                Tracked in Applications
              </Badge>
            </div>

            <div className="space-y-2.5">
              {/* Loop 1: Retention — STAR Interview Prep */}
              <Link
                href={`/portal/interview-prep?jobId=${encodeURIComponent(appliedCelebrationJob.id)}`}
                data-testid="celebration-star-prep-link"
                className="w-full inline-flex items-center justify-between gap-2 px-4 py-3 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-bold transition-colors"
              >
                <span className="inline-flex items-center gap-2">
                  <Compass className="w-4 h-4" />
                  Launch STAR Interview Prep for This Role
                </span>
                <ArrowRight className="w-4 h-4" />
              </Link>

              {/* Loop 2: Privacy-Safe Viral Share */}
              <div className="grid grid-cols-2 gap-2">
                <button
                  type="button"
                  data-testid="celebration-copy-share-btn"
                  onClick={() => void handleCopyPrivacySafeShare(appliedCelebrationJob)}
                  className="inline-flex items-center justify-center gap-1.5 h-10 px-3 rounded-xl border border-border bg-background hover:bg-muted text-xs font-bold text-foreground transition-colors"
                >
                  {copiedShareLink ? <Check className="w-3.5 h-3.5 text-emerald-500" /> : <Copy className="w-3.5 h-3.5" />}
                  <span>{copiedShareLink ? "Link Copied!" : "Share Role Link"}</span>
                </button>
                <a
                  href={`https://www.linkedin.com/sharing/share-offsite/?url=${encodeURIComponent(
                    `${typeof window !== "undefined" ? window.location.origin : "https://dvttalent.com"}/jobs/${appliedCelebrationJob.id}`
                  )}`}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center justify-center gap-1.5 h-10 px-3 rounded-xl border border-border bg-background hover:bg-muted text-xs font-bold text-foreground transition-colors"
                >
                  <Share2 className="w-3.5 h-3.5 text-sky-600" />
                  <span>Share on LinkedIn</span>
                </a>
              </div>
              <p className="text-[10px] text-muted-foreground text-center">
                Privacy-safe share links only include the public role page — zero personal resume or profile PII.
              </p>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

export default function CandidateJobsPage() {
  return (
    <Suspense
      fallback={
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {[1, 2, 3, 4].map((i) => (
            <div key={i} className="h-48 bg-white dark:bg-slate-900 rounded-2xl animate-pulse motion-reduce:animate-none border border-slate-200 dark:border-slate-800" />
          ))}
        </div>
      }
    >
      <CandidateJobsContent />
    </Suspense>
  );
}
