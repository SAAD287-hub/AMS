/**
 * Focus handling for every modal dialog (audit L-17).
 *
 * Only the audit drawer moved focus into itself, kept Tab inside and gave
 * focus back on close. The other modals left focus on the page behind them,
 * so keyboard and screen-reader users tabbed through hidden controls. All of
 * them already mark themselves `role="dialog" aria-modal="true"`, so one
 * document-level manager covers them without changing each component:
 *
 * - when a modal appears and focus is not already inside it (autoFocus), the
 *   first control (or `[data-autofocus]`) is focused;
 * - Tab and Shift+Tab wrap inside the top-most modal;
 * - when the modal goes away and focus was lost with it, focus returns to the
 *   element that had it before the modal opened.
 */
const DIALOG_SELECTOR = '[role="dialog"][aria-modal="true"]';
const FOCUSABLE = [
  "a[href]",
  "button:not([disabled])",
  "input:not([disabled]):not([type=\"hidden\"])",
  "select:not([disabled])",
  "textarea:not([disabled])",
  "summary",
  "[tabindex]:not([tabindex=\"-1\"])",
].join(", ");
// Pop-up lists (selects, menus) may sit outside the dialog in a portal; Tab
// there is theirs to handle.
const POPUP_SELECTOR = '[role="listbox"], [role="menu"], [data-dialog-focus-ignore]';

function isHidden(element: HTMLElement): boolean {
  if (element.closest("[hidden], [aria-hidden=\"true\"]")) return true;
  const view = element.ownerDocument.defaultView;
  const style = view?.getComputedStyle(element);
  return style?.display === "none" || style?.visibility === "hidden";
}

function focusableIn(dialog: HTMLElement): HTMLElement[] {
  return Array.from(dialog.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(element => !isHidden(element));
}

export function installDialogFocusManager(doc: Document = document): () => void {
  const returnFocusTo = new Map<HTMLElement, HTMLElement | null>();

  const openDialogs = () =>
    Array.from(doc.querySelectorAll<HTMLElement>(DIALOG_SELECTOR)).filter(dialog => !isHidden(dialog));

  const sync = () => {
    const open = openDialogs();
    const openSet = new Set(open);

    for (const dialog of open) {
      if (returnFocusTo.has(dialog)) continue;
      const active = doc.activeElement instanceof HTMLElement ? doc.activeElement : null;
      returnFocusTo.set(dialog, active && active !== doc.body && !dialog.contains(active) ? active : null);
      if (active && dialog.contains(active)) continue;
      const target = dialog.querySelector<HTMLElement>("[data-autofocus]") ?? focusableIn(dialog)[0] ?? dialog;
      if (target === dialog && !dialog.hasAttribute("tabindex")) dialog.setAttribute("tabindex", "-1");
      target.focus();
    }

    for (const [dialog, previous] of Array.from(returnFocusTo)) {
      if (openSet.has(dialog) && dialog.isConnected) continue;
      returnFocusTo.delete(dialog);
      const active = doc.activeElement;
      const focusLost = !active || active === doc.body || !active.isConnected;
      if (focusLost && previous?.isConnected) previous.focus();
    }
  };

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key !== "Tab" || event.defaultPrevented) return;
    const open = openDialogs();
    const dialog = open[open.length - 1];
    if (!dialog) return;
    const active = doc.activeElement;
    if (active instanceof HTMLElement && !dialog.contains(active) && active.closest(POPUP_SELECTOR)) return;
    const items = focusableIn(dialog);
    if (items.length === 0) {
      event.preventDefault();
      dialog.focus();
      return;
    }
    const first = items[0];
    const last = items[items.length - 1];
    const outside = !(active instanceof Node) || !dialog.contains(active);
    if (event.shiftKey && (active === first || outside)) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && (active === last || outside)) {
      event.preventDefault();
      first.focus();
    }
  };

  const observer = new MutationObserver(sync);
  observer.observe(doc.body, {
    childList: true,
    subtree: true,
    attributes: true,
    attributeFilter: ["role", "aria-modal", "hidden", "style", "class"],
  });
  doc.addEventListener("keydown", onKeyDown);
  sync();

  return () => {
    observer.disconnect();
    doc.removeEventListener("keydown", onKeyDown);
    returnFocusTo.clear();
  };
}
