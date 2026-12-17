"use client";

import React, { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Zap, Crown, X, ArrowRight, Sparkles } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";

interface InsufficientCreditsPayload {
  message?: string;
  required?: number;
  available?: number;
  upgrade_url?: string;
}

export function UpgradeCreditsModal() {
  const router = useRouter();
  const [payload, setPayload] = useState<InsufficientCreditsPayload | null>(null);

  useEffect(() => {
    const handler = (event: Event) => {
      const custom = event as CustomEvent<InsufficientCreditsPayload>;
      setPayload(custom.detail || { message: "Not enough AI credits remaining for this action." });
    };
    window.addEventListener("dvt:insufficient-credits", handler);
    return () => window.removeEventListener("dvt:insufficient-credits", handler);
  }, []);

  if (!payload) return null;

  const navigateBilling = (query = "") => {
    setPayload(null);
    router.push(`${payload.upgrade_url || "/dashboard/billing"}${query}`);
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Out of Credits"
      data-testid="upgrade-credits-modal"
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/70 backdrop-blur-sm p-4"
      onClick={() => setPayload(null)}
    >
      <Card
        className="w-full max-w-md rounded-2xl border border-border bg-card p-6 shadow-2xl space-y-5"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-amber-500/15 text-amber-500 flex items-center justify-center shrink-0">
              <Zap className="w-5 h-5" />
            </div>
            <div>
              <h2 className="text-base font-bold text-foreground">Out of AI Credits</h2>
              <p className="text-xs text-muted-foreground">
                {payload.required != null && payload.available != null
                  ? `This action requires ${payload.required} credits (${payload.available} available).`
                  : payload.message || "Top up credits or upgrade your workspace plan to continue."}
              </p>
            </div>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            onClick={() => setPayload(null)}
            aria-label="Close upgrade modal"
            className="h-8 w-8 text-muted-foreground"
          >
            <X className="w-4 h-4" />
          </Button>
        </div>

        <div className="rounded-xl border border-primary/20 bg-primary/5 p-4 space-y-2 text-xs">
          <div className="flex items-center gap-2 font-semibold text-foreground">
            <Crown className="w-4 h-4 text-primary" />
            <span>Unlock Growth ($149/mo) + 0-Credit BYOK</span>
          </div>
          <p className="text-muted-foreground leading-relaxed">
            Get 1,000 monthly credits (rolls over up to 2x) plus bring-your-own OpenAI, Anthropic, or Serper keys for unlimited 0-credit AI runs.
          </p>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
          <Button
            type="button"
            variant="outline"
            onClick={() => navigateBilling("?highlight=topup")}
            className="h-10 rounded-xl text-xs font-semibold gap-1.5"
          >
            <Sparkles className="w-3.5 h-3.5 text-amber-500" />
            <span>$29 Top-Up (150 cr)</span>
          </Button>
          <Button
            type="button"
            onClick={() => navigateBilling("")}
            className="h-10 rounded-xl bg-primary hover:bg-primary/90 text-primary-foreground text-xs font-bold gap-1.5"
          >
            <span>Upgrade Plan</span>
            <ArrowRight className="w-3.5 h-3.5" />
          </Button>
        </div>
      </Card>
    </div>
  );
}
