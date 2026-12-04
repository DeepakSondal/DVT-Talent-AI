"use client";

import React, { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Command } from "cmdk";
import {
  Search,
  LayoutDashboard,
  Target,
  Users,
  Briefcase,
  Bot,
  ShieldCheck,
  CreditCard,
  Mail,
  Settings,
  Compass,
  Zap,
  Plus,
  X,
  ArrowRight,
  CheckCircle2,
} from "lucide-react";
import { authApi } from "@/lib/api";

export interface CommandItem {
  id: string;
  title: string;
  category: "Navigation" | "Quick Action" | "Portal";
  icon: React.ElementType;
  href?: string;
  action?: () => void;
  keywords?: string[];
  superadminOnly?: boolean;
}

export interface CommandPaletteProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

const COMMANDS: CommandItem[] = [
  { id: "dash", title: "Overview Dashboard", category: "Navigation", icon: LayoutDashboard, href: "/dashboard", keywords: ["home", "kpi", "stats"] },
  { id: "sourcing", title: "Talent Sourcing Lab", category: "Navigation", icon: Target, href: "/dashboard/sourcing", keywords: ["search", "boolean", "skills"] },
  { id: "candidates", title: "Candidate Directory", category: "Navigation", icon: Users, href: "/dashboard/candidates", keywords: ["profiles", "resumes", "cv", "pipeline"] },
  { id: "jobs", title: "Job Requisitions", category: "Navigation", icon: Briefcase, href: "/dashboard/jobs", keywords: ["openings", "roles", "vacancies"] },
  { id: "create-job", title: "Create New Requisition", category: "Quick Action", icon: Plus, href: "/dashboard/jobs/create", keywords: ["post", "new", "role"] },
  { id: "swarm", title: "AI Automation Swarms", category: "Navigation", icon: Bot, href: "/dashboard/swarm", keywords: ["agents", "autonomous", "workers", "lean"] },
  { id: "approvals", title: "Recruiter Approvals", category: "Navigation", icon: CheckCircle2, href: "/dashboard/approvals", keywords: ["hitl", "queue", "approve", "review"] },
  { id: "compliance", title: "AI Governance & NYC LL144", category: "Navigation", icon: ShieldCheck, href: "/dashboard/compliance", keywords: ["audit", "bias", "disparity", "aedt"] },
  { id: "billing", title: "Billing & Credits", category: "Navigation", icon: CreditCard, href: "/dashboard/billing", keywords: ["plans", "capacity", "tokens", "dodo"] },
  { id: "outreach", title: "Outreach Campaigns", category: "Navigation", icon: Mail, href: "/dashboard/outreach", keywords: ["email", "sequence", "templates"] },
  { id: "monitoring", title: "System Telemetry & Health", category: "Navigation", icon: Zap, href: "/dashboard/monitoring", keywords: ["logs", "telemetry", "status"], superadminOnly: true },
  { id: "settings", title: "Platform Settings & Integrations", category: "Navigation", icon: Settings, href: "/dashboard/settings", keywords: ["keys", "ats", "greenhouse", "ceipal"] },
  { id: "portal", title: "Candidate Experience Portal", category: "Portal", icon: Compass, href: "/portal", keywords: ["applicant", "jobs", "apply"] },
  { id: "interview-prep", title: "STAR Interview Prep", category: "Portal", icon: Compass, href: "/portal/interview-prep", keywords: ["behavioral", "practice", "questions"] },
];

const CATEGORIES: Array<CommandItem["category"]> = ["Navigation", "Quick Action", "Portal"];

export function CommandPalette({ open, onOpenChange }: CommandPaletteProps) {
  // Always listen for global Cmd+K / Ctrl+K regardless of open state
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        onOpenChange(!open);
      } else if (e.key === "Escape" && open) {
        e.preventDefault();
        onOpenChange(false);
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [open, onOpenChange]);

  if (!open) return null;
  return <CommandPaletteModal onOpenChange={onOpenChange} />;
}

function CommandPaletteModal({ onOpenChange }: { onOpenChange: (open: boolean) => void }) {
  const [query, setQuery] = useState("");
  const [isSuperadmin, setIsSuperadmin] = useState(false);
  const router = useRouter();

  useEffect(() => {
    authApi
      .me()
      .then((u) => setIsSuperadmin(Boolean(u?.is_superadmin)))
      .catch(() => setIsSuperadmin(false));
  }, []);

  const visibleCommands = COMMANDS.filter((cmd) => !cmd.superadminOnly || isSuperadmin);

  const executeCommand = (cmd: CommandItem) => {
    onOpenChange(false);
    if (cmd.action) {
      cmd.action();
    } else if (cmd.href) {
      router.push(cmd.href);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Command Palette"
      data-testid="cmdk-palette-dialog"
      className="fixed inset-0 z-50 flex items-start justify-center pt-20 sm:pt-28 p-4 bg-slate-950/70 backdrop-blur-sm animate-in fade-in duration-150"
      onClick={() => onOpenChange(false)}
    >
      <div
        className="w-full max-w-xl bg-card border border-border rounded-2xl shadow-2xl overflow-hidden flex flex-col text-foreground animate-in zoom-in-95 duration-150"
        onClick={(e) => e.stopPropagation()}
      >
        <Command label="Command Palette" className="flex flex-col w-full">
          {/* Search Input Bar */}
          <div className="flex items-center gap-3 px-4 py-3.5 border-b border-border bg-muted/20">
            <Search className="w-5 h-5 text-muted-foreground shrink-0" />
            <Command.Input
              autoFocus
              value={query}
              onValueChange={setQuery}
              placeholder="Type a command or search routes..."
              aria-label="Search routes and actions"
              className="flex-1 bg-transparent text-sm text-foreground placeholder:text-muted-foreground outline-none font-medium"
            />
            {query ? (
              <button
                type="button"
                onClick={() => setQuery("")}
                className="text-muted-foreground hover:text-foreground p-1 rounded-md"
                aria-label="Clear search query"
              >
                <X className="w-4 h-4" />
              </button>
            ) : (
              <kbd className="hidden sm:inline-block px-1.5 py-0.5 text-[10px] font-mono text-muted-foreground bg-muted border border-border rounded">
                ESC
              </kbd>
            )}
          </div>

          {/* Results List */}
          <Command.List className="max-h-80 overflow-y-auto p-2 space-y-2">
            <Command.Empty className="p-8 text-center text-xs text-muted-foreground">
              No matching commands found for &ldquo;{query}&rdquo;
            </Command.Empty>

            {CATEGORIES.map((category) => {
              const items = visibleCommands.filter((c) => c.category === category);
              if (items.length === 0) return null;
              return (
                <Command.Group
                  key={category}
                  heading={category}
                  className="[&_[cmdk-group-heading]]:px-3 [&_[cmdk-group-heading]]:py-1.5 [&_[cmdk-group-heading]]:text-[10px] [&_[cmdk-group-heading]]:font-bold [&_[cmdk-group-heading]]:uppercase [&_[cmdk-group-heading]]:tracking-wider [&_[cmdk-group-heading]]:text-muted-foreground/75"
                >
                  {items.map((cmd) => {
                    const Icon = cmd.icon;
                    return (
                      <Command.Item
                        key={cmd.id}
                        value={`${cmd.title} ${cmd.category} ${(cmd.keywords || []).join(" ")}`}
                        onSelect={() => executeCommand(cmd)}
                        className="group flex items-center justify-between px-3.5 py-2.5 rounded-xl cursor-pointer text-xs text-foreground transition-colors duration-100 data-[selected=true]:bg-primary data-[selected=true]:text-primary-foreground data-[selected=true]:font-semibold"
                      >
                        <div className="flex items-center gap-3">
                          <div className="w-7 h-7 rounded-lg flex items-center justify-center shrink-0 bg-muted text-muted-foreground group-data-[selected=true]:bg-white/20 group-data-[selected=true]:text-white">
                            <Icon className="w-4 h-4" />
                          </div>
                          <span>{cmd.title}</span>
                        </div>
                        <div className="flex items-center gap-2">
                          <span className="text-[10px] font-medium px-2 py-0.5 rounded-md bg-muted text-muted-foreground group-data-[selected=true]:bg-white/20 group-data-[selected=true]:text-white">
                            {cmd.category}
                          </span>
                          <ArrowRight className="w-3.5 h-3.5 opacity-0 group-data-[selected=true]:opacity-100 transition-opacity" />
                        </div>
                      </Command.Item>
                    );
                  })}
                </Command.Group>
              );
            })}
          </Command.List>

          {/* Footer Shortcut Hints */}
          <div className="px-4 py-2 border-t border-border bg-muted/40 flex items-center justify-between text-[11px] text-muted-foreground">
            <div className="flex items-center gap-3">
              <span>
                <kbd className="font-mono bg-background border border-border px-1 rounded mr-1">↑↓</kbd>
                Navigate
              </span>
              <span>
                <kbd className="font-mono bg-background border border-border px-1 rounded mr-1">↵</kbd>
                Open
              </span>
            </div>
            <span>
              <kbd className="font-mono bg-background border border-border px-1 rounded mr-1">⌘K</kbd>
              Toggle
            </span>
          </div>
        </Command>
      </div>
    </div>
  );
}
