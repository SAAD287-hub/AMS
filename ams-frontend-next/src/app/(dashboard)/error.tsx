"use client";

import Link from "next/link";
import { Button } from "@/components/ui/button";
import { RouteStatusPanel } from "@/components/RouteStatusPanel";

// Inside the dashboard the sidebar and top bar stay in place, so the user can
// navigate away from the failing page (audit M-18).
export default function DashboardRouteError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <RouteStatusPanel
      fullScreen={false}
      title="Something went wrong"
      message="This page could not be displayed. Try again, or open another section."
      reference={error.digest}
      actions={
        <>
          <Button size="sm" onClick={() => reset()}>Try again</Button>
          <Button asChild variant="outline" size="sm"><Link href="/dashboard">Go to Dashboard</Link></Button>
        </>
      }
    />
  );
}
