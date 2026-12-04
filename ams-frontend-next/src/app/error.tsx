"use client";

import Link from "next/link";
import { Button } from "@/components/ui/button";
import { RouteStatusPanel } from "@/components/RouteStatusPanel";

// The error's message is not shown: it can carry internal details. The
// digest lets an administrator find the matching server log entry.
export default function RouteError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <RouteStatusPanel
      title="Something went wrong"
      message="This page could not be displayed. Try again, or go back to the dashboard."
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
