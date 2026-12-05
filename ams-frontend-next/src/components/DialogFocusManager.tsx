"use client";

import { useEffect } from "react";
import { installDialogFocusManager } from "@/lib/dialogFocus";

/** Moves, keeps and returns keyboard focus for every modal dialog (audit L-17). */
export function DialogFocusManager() {
  useEffect(() => installDialogFocusManager(document), []);
  return null;
}
