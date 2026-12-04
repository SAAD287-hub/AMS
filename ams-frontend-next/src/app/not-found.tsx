import Link from "next/link";
import { Button } from "@/components/ui/button";
import { RouteStatusPanel } from "@/components/RouteStatusPanel";

export default function NotFound() {
  return (
    <RouteStatusPanel
      title="Page not found"
      message="This page does not exist or has moved."
      actions={<Button asChild size="sm"><Link href="/dashboard">Go to Dashboard</Link></Button>}
    />
  );
}
