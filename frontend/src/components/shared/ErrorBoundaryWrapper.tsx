"use client";

import React from "react";
import { ErrorBoundary, type FallbackProps } from "react-error-boundary";
import { AlertTriangle, RotateCcw } from "lucide-react";
import { Button } from "@/components/ui/Button";

interface ErrorBoundaryWrapperProps {
  children: React.ReactNode;
  sectionName?: string;
}

function SectionErrorFallback({
  error,
  resetErrorBoundary,
  sectionName,
}: FallbackProps & { sectionName?: string }) {
  const message =
    error instanceof Error && error.message
      ? error.message
      : "An unexpected rendering error occurred.";

  return (
    <div
      role="alert"
      data-testid="section-error-boundary"
      className="my-6 mx-auto max-w-lg rounded-2xl border border-destructive/30 bg-card p-6 text-center shadow-sm space-y-4"
    >
      <div className="mx-auto flex h-11 w-11 items-center justify-center rounded-xl bg-destructive/10 text-destructive">
        <AlertTriangle className="h-5 w-5" />
      </div>
      <div className="space-y-1">
        <h2 className="text-base font-bold text-foreground">
          {sectionName ? `${sectionName} encountered an error` : "Something went wrong"}
        </h2>
        <p className="text-xs text-muted-foreground break-words">{message}</p>
      </div>
      <Button
        type="button"
        size="sm"
        variant="outline"
        onClick={resetErrorBoundary}
        className="h-9 gap-1.5 rounded-xl text-xs font-semibold"
      >
        <RotateCcw className="h-3.5 w-3.5" />
        <span>Try Again</span>
      </Button>
    </div>
  );
}

export function ErrorBoundaryWrapper({ children, sectionName }: ErrorBoundaryWrapperProps) {
  return (
    <ErrorBoundary
      fallbackRender={(props) => <SectionErrorFallback {...props} sectionName={sectionName} />}
    >
      {children}
    </ErrorBoundary>
  );
}
