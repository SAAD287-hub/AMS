import { useMemo, useState } from "react";

/**
 * Runs one submission at a time (audit M-19). A second call while the first
 * is still running is ignored, so a double click or a repeated Enter cannot
 * send the same create request twice. The check uses a plain variable rather
 * than React state, because a fast second click arrives before the re-render
 * that would disable the button.
 */
export function createSubmitGuard(onBusyChange: (busy: boolean) => void) {
  let inFlight = false;
  return async function run(task: () => Promise<void>): Promise<boolean> {
    if (inFlight) return false;
    inFlight = true;
    onBusyChange(true);
    try {
      await task();
      return true;
    } finally {
      inFlight = false;
      onBusyChange(false);
    }
  };
}

/** `busy` disables the submit buttons; `run` wraps each submit handler's work. */
export function useSubmitGuard() {
  const [busy, setBusy] = useState(false);
  const run = useMemo(() => createSubmitGuard(setBusy), []);
  return { busy, run };
}
