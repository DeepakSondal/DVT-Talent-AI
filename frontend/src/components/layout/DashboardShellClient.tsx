"use client";

import React, { Suspense, useEffect, useState } from "react";
import { SidebarLayout } from "@/components/layout/sidebar-layout";
import { OnboardingWizard } from "@/components/onboarding/OnboardingWizard";
import { UpgradeCreditsModal } from "@/components/billing/UpgradeCreditsModal";
import { ErrorBoundaryWrapper } from "@/components/shared/ErrorBoundaryWrapper";
import { tenantsApi } from "@/lib/api";

interface DashboardShellClientProps {
  initialOnboarded: boolean | null;
  children: React.ReactNode;
}

export function DashboardShellClient({
  initialOnboarded,
  children,
}: DashboardShellClientProps) {
  const [showWizard, setShowWizard] = useState(initialOnboarded === false);

  useEffect(() => {
    if (initialOnboarded !== null) return;
    tenantsApi
      .getMe()
      .then((tenant) => {
        if (!tenant.onboarded) {
          setShowWizard(true);
        }
      })
      .catch(() => {
        // SidebarLayout handles unauthenticated redirects
      });
  }, [initialOnboarded]);

  return (
    <>
      <SidebarLayout>
        <ErrorBoundaryWrapper sectionName="Dashboard">
          {/* nuqs / useSearchParams require a Suspense boundary for Next.js 15 */}
          <Suspense>{children}</Suspense>
        </ErrorBoundaryWrapper>
      </SidebarLayout>

      {showWizard && (
        <OnboardingWizard onComplete={() => setShowWizard(false)} />
      )}
      <UpgradeCreditsModal />
    </>
  );
}
