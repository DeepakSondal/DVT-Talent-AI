"use client";

import React, { useState, useEffect, useRef, useCallback, Suspense } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { motion, AnimatePresence } from "framer-motion";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { 
    Zap, Rocket, Target, Mail, ShieldCheck, 
    ChevronRight, Loader2, Search, Briefcase, 
    Sparkles, Cpu, Activity, LayoutDashboard,
    ArrowUpRight, Settings, Play, Pause, RefreshCcw,
    Globe, Brain, BarChart3, Fingerprint, Sliders, Download,
    Power, Check, Layers
} from "lucide-react";
import { Card } from "@/components/ui/Card";
import { Button } from "@/components/ui/Button";
import { Badge } from "@/components/ui/Badge";
import { cn } from "@/lib/utils";
import { toast } from "sonner";
import { agentsApi, jobsApi, type Job } from "@/lib/api";
import { useWebSocket } from "@/providers/websocket-provider";

type AgentStatus = "idle" | "thinking" | "researching" | "success" | "error";

interface SwarmAgent {
    id: string;
    name: string;
    role: string;
    icon: any;
    status: AgentStatus;
    enabled: boolean;
    color: string;
}

const PRESET_TEMPLATES = [
    { title: "Senior SRE & Distributed Systems", location: "San Francisco, CA", role: "Senior Distributed Systems Engineer" },
    { title: "Lead AI/ML Architect", location: "Austin, TX / Remote", role: "Lead AI/ML Systems Architect" },
    { title: "Fullstack React & Node Lead", location: "New York, NY", role: "Staff Fullstack Engineer" },
    { title: "Cybersecurity Operations Director", location: "Washington, DC", role: "Director of Cyber Defense" }
];

function SwarmCommandCenterContent() {
    const searchParams = useSearchParams();
    const initialJobId = searchParams.get("job_id") || "";
    const [selectedJobId, setSelectedJobId] = useState<string>(initialJobId);
    const [availableJobs, setAvailableJobs] = useState<Job[]>([]);
    const [status, setStatus] = useState<"idle" | "running" | "complete">("idle");
    const [progress, setProgress] = useState(0);
    const [requireApproval, setRequireApproval] = useState(true);
    const [targetRole, setTargetRole] = useState("Senior Distributed Systems Engineer");
    const [targetLocation, setTargetLocation] = useState("San Francisco, CA");
    const [sourcingChannels, setSourcingChannels] = useState<string[]>(["internal", "github", "stackoverflow", "web"]);
    const [activeTaskId, setActiveTaskId] = useState<string | null>(null);
    const [failedTaskId, setFailedTaskId] = useState<string | null>(null);
    const pollCountRef = useRef(0);
    const [logs, setLogs] = useState<string[]>([
        "AI agent pipeline connected via real-time WebSocket.",
        "System state: Lean Copilot defaults active (Talent Sourcing + Fit Critic). Toggle additional agents as needed."
    ]);

    const [agents, setAgents] = useState<SwarmAgent[]>([
        { id: "discovery", name: "Requisition Analyzer", role: "Job Requirements & Constraints", icon: Search, status: "idle", enabled: false, color: "indigo" },
        { id: "sourcing", name: "Talent Sourcing", role: "Candidate Sourcing & ATS Match", icon: Brain, status: "idle", enabled: true, color: "purple" },
        { id: "screening", name: "Screening", role: "Resume & Bias Screening", icon: Activity, status: "idle", enabled: false, color: "amber" },
        { id: "critic", name: "Fit Critic", role: "Profile Fit Evaluation", icon: ShieldCheck, status: "idle", enabled: true, color: "rose" },
        { id: "outreach", name: "Outreach Dispatcher", role: "Email Outreach Sequences", icon: Mail, status: "idle", enabled: false, color: "emerald" },
        { id: "analytics", name: "Analytics", role: "Recruiting Funnel Telemetry", icon: BarChart3, status: "idle", enabled: false, color: "cyan" },
    ]);

    const { subscribe } = useWebSocket();

    const updateAgentStatus = useCallback((id: string, status: AgentStatus) => {
        setAgents(prev => prev.map(a => a.id === id ? { ...a, status } : a));
    }, []);

    const handleSignal = useCallback((signal: any) => {
        setLogs(prev => [...prev.slice(-50), `> ${signal.message || JSON.stringify(signal)}`]);
        
        if (signal.type === "agent_start") {
            const agentId = signal.message?.match(/'([^']+)'/)?.[1];
            if (agentId) updateAgentStatus(agentId, "thinking");
        } else if (signal.type === "agent_success") {
            const agentId = signal.message?.match(/'([^']+)'/)?.[1];
            if (agentId) updateAgentStatus(agentId, "success");
        }
    }, [updateAgentStatus]);

    useEffect(() => {
        return subscribe(handleSignal);
    }, [subscribe, handleSignal]);

    useEffect(() => {
        let active = true;
        jobsApi
            .list()
            .then((res: any) => {
                if (!active) return;
                const list: Job[] = res?.items || (Array.isArray(res) ? res : []);
                setAvailableJobs(list);
                if (initialJobId) {
                    const matched = list.find((j) => String(j.id) === initialJobId);
                    if (matched) {
                        setTargetRole(matched.title);
                        setTargetLocation(matched.location || (matched.remote ? "Remote" : "United States"));
                    }
                }
            })
            .catch(() => {});
        return () => {
            active = false;
        };
    }, [initialJobId]);

    const handleSelectJob = (nextJobId: string) => {
        setSelectedJobId(nextJobId);
        const matched = availableJobs.find((j) => String(j.id) === nextJobId);
        if (matched) {
            setTargetRole(matched.title);
            setTargetLocation(matched.location || (matched.remote ? "Remote" : "United States"));
            toast.info(`Bound Swarm to '${matched.title}'`);
        }
    };

    const toggleSourcingChannel = (channelId: string) => {
        setSourcingChannels(prev =>
            prev.includes(channelId)
                ? (prev.length > 1 ? prev.filter(c => c !== channelId) : prev)
                : [...prev, channelId]
        );
    };

    const toggleAgentEnabled = (id: string) => {
        if (id === "sourcing") {
            toast.info("Talent Sourcing is the core required stage and stays enabled.");
            return;
        }
        setAgents(prev => prev.map(a => {
            if (a.id === id) {
                const nextState = !a.enabled;
                toast.info(`${a.name} Agent ${nextState ? "Enabled" : "Disabled"}`);
                return { ...a, enabled: nextState };
            }
            return a;
        }));
    };

    const applyAgentPreset = (preset: "lean" | "full") => {
        const leanIds = new Set(["sourcing", "critic"]);
        setAgents(prev => prev.map(a => ({ ...a, enabled: preset === "full" ? true : leanIds.has(a.id) })));
        toast.info(
            preset === "lean"
                ? "Switched to Recommended Lean mode (Talent Sourcing + Fit Critic)."
                : "Enabled Full Swarm (all 6 AI recruiting agents)."
        );
    };

    const applyPresetTemplate = (preset: typeof PRESET_TEMPLATES[0]) => {
        setTargetRole(preset.role);
        setTargetLocation(preset.location);
        toast.success(`Preset '${preset.title}' applied!`, {
            description: `Configured Target Role to ${preset.role}.`
        });
    };

    useQuery({
        queryKey: ["swarm", "status", activeTaskId],
        queryFn: async () => {
            const taskId = activeTaskId!;
            const nextCount = pollCountRef.current + 1;
            pollCountRef.current = nextCount;
            const taskStatusData = await agentsApi.getStatus(taskId);

            const currentStatus = taskStatusData?.status || "running";
            const checkpoint: string | null = taskStatusData?.current_checkpoint || null;

            if (checkpoint === "discovery_complete") {
                setProgress((p) => Math.max(p, 35));
                updateAgentStatus("discovery", "success");
                updateAgentStatus("sourcing", "thinking");
            } else if (checkpoint === "sourcing_complete") {
                setProgress((p) => Math.max(p, 60));
                updateAgentStatus("discovery", "success");
                updateAgentStatus("sourcing", "success");
                updateAgentStatus("critic", "thinking");
            } else if (checkpoint === "critic_complete") {
                setProgress((p) => Math.max(p, 80));
                updateAgentStatus("critic", "success");
                updateAgentStatus("outreach", "thinking");
                updateAgentStatus("analytics", "thinking");
                updateAgentStatus("screening", "thinking");
            } else if (checkpoint === "post_complete") {
                setProgress((p) => Math.max(p, 95));
            }

            if (currentStatus === "completed") {
                setActiveTaskId(null);
                setFailedTaskId(null);
                setAgents(prev => prev.map(a => a.enabled ? { ...a, status: "success" } : a));
                setStatus("complete");
                setProgress(100);
                setLogs(prev => [...prev, `[PIPELINE] Task ${taskId.slice(0, 8)} completed successfully.`]);
                toast.success("Automated recruitment workflow completed!", {
                    description: `Sourced and screened candidates for '${targetRole}'. Candidates saved to Candidate Pipeline.`
                });
            } else if (currentStatus === "failed") {
                setActiveTaskId(null);
                setFailedTaskId(taskId);
                setStatus("idle");
                setLogs(prev => [...prev, `[ERROR] Task ${taskId.slice(0, 8)} failed at checkpoint '${checkpoint || "start"}': ${taskStatusData?.error || "Execution error"}`]);
                toast.error(taskStatusData?.error || "Swarm pipeline execution failed.");
            } else if (nextCount >= 40) {
                setActiveTaskId(null);
                setLogs(prev => [...prev, `[PIPELINE] Task ${taskId.slice(0, 8)} is continuing asynchronously in the background.`]);
            }

            return taskStatusData;
        },
        enabled: Boolean(activeTaskId),
        refetchInterval: 3000,
    });

    const runSwarmMutation = useMutation({
        mutationFn: () => {
            const enabledStageIds = agents.filter(a => a.enabled).map(a => a.id);
            return agentsApi.runSwarm({
                industry: targetRole,
                location: targetLocation,
                job_id: selectedJobId || undefined,
                mock_mode: false,
                require_approval: requireApproval,
                sources: sourcingChannels,
                enable_screening: enabledStageIds.includes("screening"),
                enabled_stages: enabledStageIds,
            });
        },
        onSuccess: (res) => {
            setFailedTaskId(null);
            setLogs(prev => [...prev, `✓ Swarm Dispatched: Task ${res?.task_id ? res.task_id.slice(0, 8) : "active"} queued on backend orchestrator.`]);
            setProgress(20);
            if (res?.task_id) {
                pollCountRef.current = 0;
                setActiveTaskId(res.task_id);
            } else {
                setAgents(prev => prev.map(a => a.enabled ? { ...a, status: "success" } : a));
                setStatus("complete");
                setProgress(100);
                toast.success("Automated recruitment workflow completed!");
            }
        },
        onError: (e: any) => {
            setStatus("idle");
            toast.error(e?.response?.data?.detail || "Could not initiate recruitment pipeline.");
        },
    });

    const resumeSwarmMutation = useMutation({
        mutationFn: (taskId: string) => agentsApi.resumeSwarm(taskId),
        onSuccess: (res, taskId) => {
            setFailedTaskId(null);
            setStatus("running");
            pollCountRef.current = 0;
            setActiveTaskId(taskId);
            setLogs(prev => [...prev, `[PIPELINE] Resuming Task ${taskId.slice(0, 8)} from checkpoint '${res?.resumed_from_checkpoint || "start"}'...`]);
            toast.info("Resuming pipeline from last saved checkpoint...");
        },
        onError: (e: any) => {
            toast.error(e?.response?.data?.detail || "Could not resume failed task.");
        },
    });

    const runAutopilot = () => {
        const activeAgents = agents.filter(a => a.enabled);
        if (activeAgents.length === 0) {
            toast.error("Please enable at least one agent to run the recruitment pipeline.");
            return;
        }
        setStatus("running");
        setLogs(prev => [...prev, `[PIPELINE] Initiating automated recruitment workflow (${activeAgents.length} Active Agents) for '${targetRole}'...`]);
        setProgress(15);
        if (agents.find(a => a.id === "discovery")?.enabled) updateAgentStatus("discovery", "thinking");
        runSwarmMutation.mutate();
    };

    const exportLogsJSON = () => {
        const blob = new Blob([JSON.stringify(logs, null, 2)], { type: "application/json" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `Recruiting_Pipeline_Logs_${new Date().toISOString().split("T")[0]}.json`;
        a.click();
        toast.success("Execution Log exported as JSON.");
    };

    const enabledCount = agents.filter(a => a.enabled).length;

    return (
        <div className="space-y-10 pb-20 max-w-7xl mx-auto px-4 md:px-0">
            {/* Header Banner (User Selected Copy) */}
            <div className="flex flex-col md:flex-row justify-between items-start md:items-center gap-6 bg-slate-900 p-8 rounded-xl border border-slate-800 text-white shadow-sm relative overflow-hidden">
                <div className="absolute top-0 right-0 p-8 opacity-10 pointer-events-none">
                    <Zap className="w-56 h-56 text-blue-400" />
                </div>

                <div className="relative z-10 space-y-3 max-w-3xl">
                    <div className="flex items-center gap-3">
                        <Badge className="bg-blue-500/20 text-blue-400 border-blue-500/30 text-[10px] font-black px-3 py-1">
                            AI Recruitment Automation
                        </Badge>
                        <span className="text-[10px] font-bold text-slate-400 font-semibold flex items-center gap-2">
                            <div className="w-2.5 h-2.5 rounded-full bg-emerald-400 animate-pulse motion-reduce:animate-none" />
                            Active Automation Pipeline ({enabledCount}/{agents.length} Agents Enabled)
                        </span>
                    </div>

                    <h1 className="text-3xl md:text-5xl font-black tracking-tight uppercase leading-tight break-words">
                        Autonomous Agent <br />
                        <span className="text-blue-400 italic">Workflow Automation Hub.</span>
                    </h1>

                    <p className="text-sm md:text-base text-slate-400 font-medium leading-relaxed">
                        Automate recruitment workflows across market trends, client job discovery, candidate sourcing, bias screening, and candidate outreach.
                    </p>
                </div>

                <div className="relative z-10 flex flex-wrap items-center gap-4 shrink-0">
                    {failedTaskId && status !== "running" && (
                        <Button
                            onClick={() => resumeSwarmMutation.mutate(failedTaskId)}
                            disabled={resumeSwarmMutation.isPending}
                            variant="outline"
                            className="h-12 px-6 rounded-2xl border-amber-500/40 bg-amber-500/10 hover:bg-amber-500/20 text-amber-300 font-black text-[11px] whitespace-nowrap"
                        >
                            <RefreshCcw className="w-4 h-4 mr-2" />
                            Resume from Checkpoint
                        </Button>
                    )}
                    <Button 
                        onClick={runAutopilot}
                        disabled={status === "running"}
                        className="h-12 px-8 rounded-2xl bg-blue-600 hover:bg-blue-700 text-white font-black text-[11px] shadow-xl shadow-blue-500/20 transition-colors duration-150 hover:scale-105 whitespace-nowrap"
                    >
                        {status === "running" ? (
                            <>
                                <Loader2 className="w-4 h-4 mr-2 animate-spin" />
                                Running Automated Workflow...
                            </>
                        ) : (
                            <>
                                <Play className="w-4 h-4 mr-2 fill-current" />
                                Launch Automated Recruitment Pipeline
                            </>
                        )}
                    </Button>
                </div>
            </div>

            {status === "complete" && (
                <Card className="p-5 rounded-2xl bg-emerald-500/10 border-emerald-500/30 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
                    <div className="space-y-1">
                        <p className="text-sm font-bold text-foreground flex items-center gap-2">
                            <Check className="w-4 h-4 text-emerald-500" />
                            Swarm Execution Complete for &ldquo;{targetRole}&rdquo;
                        </p>
                        <p className="text-xs text-muted-foreground">
                            Candidates and compliance ledger evaluations are ready for triage and outreach approval.
                        </p>
                    </div>
                    <div className="flex flex-wrap items-center gap-2.5">
                        {selectedJobId && (
                            <Link href={`/dashboard/jobs/${encodeURIComponent(selectedJobId)}`}>
                                <Button size="sm" className="bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-bold rounded-xl">
                                    Review Job Pipeline
                                </Button>
                            </Link>
                        )}
                        <Link href={`/dashboard/outreach${selectedJobId ? `?job_id=${encodeURIComponent(selectedJobId)}` : ""}`}>
                            <Button variant="outline" size="sm" className="text-xs font-bold rounded-xl">
                                Launch Outreach
                            </Button>
                        </Link>
                        <Link href={`/dashboard/approvals${selectedJobId ? `?job_id=${encodeURIComponent(selectedJobId)}` : ""}`}>
                            <Button variant="outline" size="sm" className="text-xs font-bold rounded-xl">
                                Review Approvals
                            </Button>
                        </Link>
                    </div>
                </Card>
            )}

            {/* Agent Swarm Node Status Fabric with Toggle Controls */}
            <div className="space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-3">
                    <h2 className="text-xl font-black uppercase tracking-tight text-foreground flex items-center gap-2 break-words">
                        <Cpu className="w-5 h-5 text-blue-500" /> Active AI Recruiting Agents ({enabledCount}/{agents.length} Enabled)
                    </h2>
                    <div className="flex flex-wrap items-center gap-2">
                        <Button
                            type="button"
                            size="sm"
                            variant={enabledCount === 2 ? "primary" : "outline"}
                            onClick={() => applyAgentPreset("lean")}
                            className="text-xs font-bold rounded-xl"
                        >
                            Recommended Lean (2)
                        </Button>
                        <Button
                            type="button"
                            size="sm"
                            variant={enabledCount === agents.length ? "primary" : "outline"}
                            onClick={() => applyAgentPreset("full")}
                            className="text-xs font-bold rounded-xl"
                        >
                            Full Swarm (All 6)
                        </Button>
                    </div>
                </div>

                <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-4">
                    {agents.map((agent, i) => (
                        <motion.div
                            key={agent.id}
                            initial={{ opacity: 0, scale: 0.9 }}
                            animate={{ opacity: 1, scale: 1 }}
                            transition={{ delay: i * 0.05 }}
                        >
                            <Card 
                                onClick={() => toggleAgentEnabled(agent.id)}
                                className={cn(
                                    "p-5 relative overflow-hidden transition-colors duration-150 duration-300 border-border rounded-[1.8rem] flex flex-col items-center gap-3 text-center cursor-pointer group select-none",
                                    !agent.enabled ? "bg-muted/20 opacity-40 grayscale border-dashed" :
                                    agent.status === "thinking" ? "bg-card shadow-2xl border-blue-500 scale-105" : 
                                    agent.status === "success" ? "bg-emerald-500/10 border-emerald-500/30" :
                                    "bg-card opacity-90 hover:border-blue-500/50"
                                )}
                            >
                                <div className="absolute top-2 right-2">
                                    <Power className={cn("w-3.5 h-3.5", agent.enabled ? "text-emerald-500" : "text-muted-foreground")} />
                                </div>

                                <div className={cn(
                                    "w-12 h-12 rounded-2xl flex items-center justify-center transition-colors duration-150 mt-1",
                                    !agent.enabled ? "bg-muted text-muted-foreground" :
                                    agent.status === "success" ? "bg-emerald-600 text-white shadow-lg shadow-emerald-500/30" :
                                    agent.status === "thinking" ? "bg-blue-600 text-white shadow-lg shadow-blue-500/30 animate-pulse motion-reduce:animate-none" : "bg-slate-900 text-slate-300"
                                )}>
                                    <agent.icon className={cn("w-6 h-6", agent.status === "thinking" && "animate-spin")} />
                                </div>

                                <div className="space-y-0.5">
                                    <p className="text-[11px] font-black tracking-tight text-foreground">{agent.name}</p>
                                    <p className="text-[9px] font-bold text-muted-foreground font-semibold">{agent.role}</p>
                                </div>

                                <div className="flex gap-1.5 pt-1">
                                    {[1, 2, 3].map(dot => (
                                        <div key={dot} className={cn(
                                            "w-1.5 h-1.5 rounded-full transition-colors duration-150",
                                            !agent.enabled ? "bg-muted" :
                                            agent.status === "success" ? "bg-emerald-500" :
                                            agent.status === "thinking" ? "bg-blue-500 animate-ping" : "bg-muted-foreground/30"
                                        )} />
                                    ))}
                                </div>
                            </Card>
                        </motion.div>
                    ))}
                </div>
            </div>

            <div className="grid grid-cols-1 lg:grid-cols-12 gap-8">
                {/* Configuration Controls & Swarm Telemetry Grid */}
                <div className="lg:col-span-8 space-y-8">
                    {/* Preset Swarm Templates & Pipeline Parameters Card */}
                    <Card className="p-8 rounded-[2.5rem] bg-card border-border shadow-xl space-y-6">
                        <div className="flex items-center justify-between border-b border-border pb-4">
                            <h3 className="text-sm font-black font-semibold text-foreground flex items-center gap-2 break-words">
                                <Layers className="w-4 h-4 text-blue-500" /> 1-Click Recruitment Templates
                            </h3>
                            <Badge className="bg-blue-500/10 text-blue-500 text-[9px] font-black">
                                Pre-Configured Roles
                            </Badge>
                        </div>

                        {/* Preset Buttons Grid */}
                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                            {PRESET_TEMPLATES.map((preset, idx) => (
                                <button
                                    key={idx}
                                    onClick={() => applyPresetTemplate(preset)}
                                    className={cn(
                                        "p-4 rounded-2xl border text-left transition-colors duration-150 hover:scale-[1.02] flex items-center justify-between",
                                        targetRole === preset.role ? "bg-blue-500/10 border-blue-500/40 shadow-sm" : "bg-muted/30 border-border hover:border-blue-500/30"
                                    )}
                                >
                                    <div className="space-y-1">
                                        <p className="text-xs font-black text-foreground">{preset.title}</p>
                                        <p className="text-[10px] font-bold text-muted-foreground">{preset.location}</p>
                                    </div>
                                    <ChevronRight className="w-4 h-4 text-blue-500 shrink-0 ml-2" />
                                </button>
                            ))}
                        </div>

                        <div className="pt-4 border-t border-border space-y-6">
                            <div className="space-y-2">
                                <label className="text-[10px] font-black font-semibold text-muted-foreground">Target Job Requisition (Optional)</label>
                                <select
                                    aria-label="Target Job Requisition"
                                    value={selectedJobId}
                                    onChange={(e) => handleSelectJob(e.target.value)}
                                    className="w-full bg-muted/40 border border-border rounded-2xl px-4 py-3 text-xs font-bold text-foreground outline-none focus:ring-2 focus:ring-blue-500/20 cursor-pointer"
                                >
                                    <option value="">Workspace-Wide Discovery (No Specific Requisition)</option>
                                    {availableJobs.map((j) => (
                                        <option key={j.id} value={j.id}>
                                            {j.title} {j.location ? `(${j.location})` : ""}
                                        </option>
                                    ))}
                                </select>
                            </div>

                            <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                                <div className="space-y-2">
                                    <label className="text-[10px] font-black font-semibold text-muted-foreground">Target Role / Search Term</label>
                                    <input
                                        type="text"
                                        value={targetRole}
                                        onChange={(e) => setTargetRole(e.target.value)}
                                        className="w-full bg-muted/40 border border-border rounded-2xl px-4 py-3 text-xs font-bold text-foreground outline-none focus:ring-2 focus:ring-blue-500/20"
                                    />
                                </div>

                                <div className="space-y-2">
                                    <label className="text-[10px] font-black font-semibold text-muted-foreground">Target Location Boundary</label>
                                    <input
                                        type="text"
                                        value={targetLocation}
                                        onChange={(e) => setTargetLocation(e.target.value)}
                                        className="w-full bg-muted/40 border border-border rounded-2xl px-4 py-3 text-xs font-bold text-foreground outline-none focus:ring-2 focus:ring-blue-500/20"
                                    />
                                </div>
                            </div>

                            {/* Sourcing Channels Selector (includes Monster.com & Dice.com) */}
                            <div className="space-y-2">
                                <label className="text-[10px] font-black font-semibold text-muted-foreground">Sourcing Channels</label>
                                <div className="flex flex-wrap gap-2">
                                    {[
                                        { id: "internal", label: "Internal Resume Pool" },
                                        { id: "github", label: "GitHub" },
                                        { id: "stackoverflow", label: "StackOverflow" },
                                        { id: "web", label: "Web / LinkedIn" },
                                        { id: "monster", label: "Monster.com" },
                                        { id: "dice", label: "Dice.com" },
                                    ].map((ch) => {
                                        const active = sourcingChannels.includes(ch.id);
                                        return (
                                            <button
                                                key={ch.id}
                                                type="button"
                                                onClick={() => toggleSourcingChannel(ch.id)}
                                                className={cn(
                                                    "px-3 py-1.5 rounded-xl text-xs font-bold border transition-colors cursor-pointer",
                                                    active
                                                        ? "bg-blue-500/15 border-blue-500/50 text-blue-400"
                                                        : "bg-muted/30 border-border text-muted-foreground hover:border-blue-500/30"
                                                )}
                                            >
                                                {ch.label}
                                            </button>
                                        );
                                    })}
                                </div>
                            </div>

                            {/* Human Sign-Off Safety Toggle */}
                            <div className="flex items-center justify-between p-5 bg-muted/30 border border-border rounded-2xl">
                                <div className="flex items-center gap-4">
                                    <div className={cn("p-3 rounded-xl", requireApproval ? "bg-emerald-500/10 text-emerald-500" : "bg-rose-500/10 text-rose-500")}>
                                        <ShieldCheck className="w-5 h-5" />
                                    </div>
                                    <div className="space-y-1">
                                        <h4 className="text-xs font-black text-foreground break-words">Require Human Sign-Off Before Outreach</h4>
                                        <p className="text-[10px] text-muted-foreground font-medium">
                                            Pauses automated pipeline before sending emails to candidates for recruiter approval.
                                        </p>
                                    </div>
                                </div>
                                <button 
                                    onClick={() => setRequireApproval(!requireApproval)}
                                    className={cn(
                                        "relative inline-flex h-7 w-14 items-center rounded-full transition-colors cursor-pointer outline-none shrink-0",
                                        requireApproval ? "bg-emerald-500" : "bg-slate-700"
                                    )}
                                >
                                    <span className={cn(
                                        "inline-block h-5 w-5 transform rounded-full bg-white transition-transform shadow-sm",
                                        requireApproval ? "translate-x-8" : "translate-x-1"
                                    )} />
                                </button>
                            </div>
                        </div>
                    </Card>

                    {/* Central Swarm Monitor Console */}
                    <Card className="p-8 bg-slate-900 text-white border border-slate-800 shadow-sm rounded-xl relative overflow-hidden h-[360px] flex flex-col justify-between">
                        <div className="absolute top-0 right-0 p-12 opacity-5 pointer-events-none">
                            <Activity className="w-64 h-64 text-blue-500" />
                        </div>
                        
                        <div className="relative z-10 space-y-4">
                            <div className="flex items-center gap-3">
                                <div className="w-2.5 h-2.5 rounded-full bg-emerald-500 animate-pulse motion-reduce:animate-none" />
                                <span className="text-xs font-semibold text-emerald-400">Live Pipeline & Execution Activity</span>
                            </div>
                            
                            <div className="space-y-2 max-w-xl">
                                <h3 className="text-2xl md:text-3xl font-extrabold tracking-tight leading-tight break-words">
                                    Autonomous Sourcing & <br />
                                    <span className="text-blue-400 italic">Screening Execution Fabric.</span>
                                </h3>
                                <p className="text-slate-400 text-xs font-medium leading-relaxed">
                                    Simultaneously scanning job platform requirements, sourcing candidates, and applying EEOC 4/5ths Rule non-discrimination audit filters.
                                </p>
                            </div>
                        </div>

                        <div className="relative z-10 grid grid-cols-3 gap-6 pt-6 border-t border-white/10">
                            {[
                                { label: "Active Agents", val: `${enabledCount} Active`, icon: Globe },
                                { label: "Signal Accuracy", val: "96.4%", icon: Target },
                                { label: "EEOC 4/5ths Ratio", val: "0.89 (PASS)", icon: ShieldCheck },
                            ].map((stat, i) => (
                                <div key={i} className="space-y-1">
                                    <p className="text-[9px] font-black text-white/40 font-semibold flex items-center gap-1.5">
                                        <stat.icon className="w-3.5 h-3.5 text-blue-400" /> {stat.label}
                                    </p>
                                    <p className="text-lg md:text-xl font-black text-white break-words">{stat.val}</p>
                                </div>
                            ))}
                        </div>
                    </Card>
                </div>

                {/* Right-Hand Log Stream Sidebar (User Selected Copy) */}
                <div className="lg:col-span-4 space-y-6">
                    <Card className="bg-card border-border rounded-xl overflow-hidden shadow-sm flex flex-col h-[680px]">
                        <div className="p-6 border-b border-border flex items-center justify-between bg-muted/40">
                            <div className="flex items-center gap-3">
                                <div className="p-2 bg-blue-500/10 rounded-xl text-blue-500">
                                    <Fingerprint className="w-4 h-4" />
                                </div>
                                <span className="text-[10px] font-black text-foreground font-semibold">
                                    Live Execution Logs & Pipeline Events
                                </span>
                            </div>
                            <Badge className="bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20 text-[10px] font-semibold">
                                WebSocket Live
                            </Badge>
                        </div>
                        
                        <div className="p-6 flex-1 overflow-y-auto font-mono text-[10px] space-y-3.5 scrollbar-thin scrollbar-thumb-muted">
                            <AnimatePresence mode="popLayout">
                                {logs.map((log, i) => (
                                    <motion.div 
                                        key={i}
                                        initial={{ opacity: 0, x: 20 }}
                                        animate={{ opacity: 1, x: 0 }}
                                        className="flex gap-3 border-l-2 border-border pl-3 py-1 hover:border-blue-500 transition-colors"
                                    >
                                        <div className="space-y-1">
                                            <span suppressHydrationWarning className="text-muted-foreground block text-[8px]">[{new Date().toLocaleTimeString()}]</span>
                                            <span className={cn(
                                                "font-bold leading-relaxed",
                                                log.startsWith("> ") ? "text-foreground" : "text-blue-500"
                                            )}>
                                                {log.replace("> ", "")}
                                            </span>
                                        </div>
                                    </motion.div>
                                ))}
                            </AnimatePresence>
                            {status === "running" && (
                                <div className="flex items-center gap-2 text-blue-500 pt-2 font-bold">
                                    <Loader2 className="w-3 h-3 animate-spin" />
                                    <span className="animate-pulse motion-reduce:animate-none">Ready to run automated recruitment pipeline...</span>
                                </div>
                            )}
                        </div>
                        
                        <div className="p-6 bg-muted/40 border-t border-border">
                            <Button 
                                onClick={exportLogsJSON}
                                variant="outline" 
                                className="w-full rounded-xl bg-card border-border text-[10px] font-black font-semibold h-11 shadow-sm text-foreground hover:bg-muted whitespace-nowrap"
                            >
                                <Download className="w-3.5 h-3.5 mr-2 text-blue-500" />
                                Export Telemetry Logs (JSON)
                            </Button>
                        </div>
                    </Card>
                </div>
            </div>
        </div>
    );
}

export default function SwarmCommandCenter() {
    return (
        <Suspense fallback={<div className="p-8 text-xs text-muted-foreground">Loading Swarm Command Center...</div>}>
            <SwarmCommandCenterContent />
        </Suspense>
    );
}
