"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { X, Bell, AlertTriangle, ShieldAlert } from "lucide-react";
import { useAuth } from "@/contexts/AuthContext";
import { useNotifications } from "@/contexts/NotificationsContext";
import { notificationBus, useNotificationBusIngest } from "@/lib/notificationBus";
import type { TypedNotificationEvent } from "@/lib/notificationEvents";
import { useNotificationPreferences } from "@/lib/notificationPreferences";
import { claimAnnouncement, desktopPermission, showDesktopNotification } from "@/lib/desktopNotifications";
import { playNotificationSound, primeNotificationAudio } from "@/lib/notificationSound";

// Toast lifetime. Long enough to read a one-liner, short enough to feel
// non-intrusive. Hovering pauses it; × closes it at once.
const TOAST_LIFETIME_MS = 6_000;
// Maximum toasts visible at once. Bursts beyond this drop the oldest first
// so the stack stays bounded and the newest event is always the most
// prominent.
const MAX_STACKED_TOASTS = 3;
const TITLE_COUNT_PREFIX = /^\(\d+\+?\)\s/;

interface VisibleToast {
  /** Stable id from the originating notification, used for dedup + react keys. */
  id: number;
  title: string;
  message: string;
  severity: string;
  href: string;
}

function severityIcon(severity: string) {
  if (severity === "critical") return ShieldAlert;
  if (severity === "warning") return AlertTriangle;
  return Bell;
}

// A tab the user is not looking at waits this long before claiming an
// announcement, so a focused sibling tab (which claims at once) wins it.
const BACKGROUND_CLAIM_DELAY_MS = 800;

function isVisible() {
  return typeof document !== "undefined" && document.visibilityState === "visible";
}

function hasFocus() {
  return typeof document === "undefined" || typeof document.hasFocus !== "function" || document.hasFocus();
}

/**
 * Announces new notifications the way a desktop app does:
 *
 *  - App in front: an in-app toast plus a chime.
 *  - App not in front (other tab, other window, minimised): an
 *    operating-system notification plus a chime, if the user allowed them;
 *    if the page is still on screen and no banner is possible, the toast.
 *  - Never for events the current user caused themselves.
 *  - Once per notification across all open tabs of the same user; the
 *    focused tab claims first, background tabs wait briefly.
 *  - Nothing at all while notifications are switched off in profile settings;
 *    sound and desktop banners each have their own switch.
 *
 * New arrivals come from NotificationsContext, which keeps the feed in sync in
 * the background, through the NotificationBus (dedup + burst coalescing).
 */
export function NotificationToastHost() {
  const router = useRouter();
  const { user } = useAuth();
  const { feed, feedReady, markRead, summary } = useNotifications();
  const { preferences } = useNotificationPreferences(user?.id);
  useNotificationBusIngest(feed, feedReady, user?.id ?? null);

  const [toasts, setToasts] = useState<VisibleToast[]>([]);
  const timersRef = useRef(new Map<number, ReturnType<typeof setTimeout>>());
  const userIdRef = useRef<number | null>(null);
  const preferencesRef = useRef(preferences);
  useEffect(() => {
    userIdRef.current = typeof user?.id === "number" ? user.id : null;
  }, [user?.id]);
  useEffect(() => {
    preferencesRef.current = preferences;
  }, [preferences]);

  useEffect(() => {
    primeNotificationAudio();
  }, []);

  const clearTimer = useCallback((id: number) => {
    const timer = timersRef.current.get(id);
    if (timer) clearTimeout(timer);
    timersRef.current.delete(id);
  }, []);

  const dismiss = useCallback((id: number) => {
    clearTimer(id);
    setToasts(prev => prev.filter(toast => toast.id !== id));
  }, [clearTimer]);

  const startTimer = useCallback((id: number) => {
    clearTimer(id);
    timersRef.current.set(id, setTimeout(() => dismiss(id), TOAST_LIFETIME_MS));
  }, [clearTimer, dismiss]);

  const openNotification = useCallback((id: number, href: string) => {
    void markRead(id);
    if (href) router.push(href);
  }, [markRead, router]);

  const showToast = useCallback((toast: VisibleToast) => {
    setToasts(prev => {
      if (prev.some(existing => existing.id === toast.id)) return prev;
      const stacked = [...prev, toast];
      while (stacked.length > MAX_STACKED_TOASTS) {
        const removed = stacked.shift();
        if (removed) clearTimer(removed.id);
      }
      return stacked;
    });
    startTimer(toast.id);
  }, [clearTimer, startTimer]);

  const announce = useCallback((event: TypedNotificationEvent) => {
    const prefs = preferencesRef.current;
    if (!prefs.notificationsEnabled) return;
    const { id, title, message, severity, href } = event.raw;
    const visible = isVisible();
    const focused = visible && hasFocus();
    const bannerPossible = prefs.desktopEnabled && desktopPermission() === "granted";
    // Nothing this tab could show or play: leave it to a tab that can.
    if (!visible && !bannerPossible && !prefs.soundEnabled) return;
    if (!claimAnnouncement(userIdRef.current, id)) return;

    if (prefs.soundEnabled) playNotificationSound(severity);

    if (focused) {
      showToast({ id, title, message, severity, href });
      return;
    }
    // Not in front: an OS banner if allowed, else the in-app toast when the
    // page is at least on screen (second monitor, side-by-side window).
    const banner = bannerPossible
      ? showDesktopNotification({ id, title, body: message, onClick: () => openNotification(id, href) })
      : null;
    if (!banner && visible) showToast({ id, title, message, severity, href });
  }, [openNotification, showToast]);

  const present = useCallback((event: TypedNotificationEvent) => {
    if (!preferencesRef.current.notificationsEnabled) return;
    const { actor_id: actorId, is_read: isRead } = event.raw;
    const currentUserId = userIdRef.current;
    if (currentUserId !== null && actorId !== null && actorId === currentUserId) return;
    // Already read elsewhere (another device) before it reached us.
    if (isRead) return;

    if (isVisible() && hasFocus()) {
      announce(event);
    } else {
      setTimeout(() => announce(event), BACKGROUND_CLAIM_DELAY_MS);
    }
  }, [announce]);

  useEffect(() => notificationBus.subscribe(present), [present]);

  // Clear all timers on unmount so stale callbacks don't fire after the
  // component is gone (HMR, layout change, etc.).
  useEffect(() => {
    const timers = timersRef.current;
    return () => {
      for (const timer of timers.values()) clearTimeout(timer);
      timers.clear();
    };
  }, []);

  // "(3) NEDUET AMS" in the browser tab, like desktop mail and chat apps.
  const unreadForTitle = preferences.notificationsEnabled ? summary.unread_notifications ?? 0 : 0;
  useEffect(() => {
    if (typeof document === "undefined") return;
    const apply = () => {
      const base = document.title.replace(TITLE_COUNT_PREFIX, "");
      const next = unreadForTitle > 0 ? `(${unreadForTitle > 99 ? "99+" : unreadForTitle}) ${base}` : base;
      if (document.title !== next) document.title = next;
    };
    apply();
    // Route changes rewrite <title>; put the count back when they do.
    const observer = new MutationObserver(apply);
    observer.observe(document.head, { subtree: true, childList: true, characterData: true });
    return () => {
      observer.disconnect();
      document.title = document.title.replace(TITLE_COUNT_PREFIX, "");
    };
  }, [unreadForTitle]);

  // Muting in profile settings also clears anything on screen.
  useEffect(() => {
    if (preferences.notificationsEnabled) return;
    for (const timer of timersRef.current.values()) clearTimeout(timer);
    timersRef.current.clear();
    setToasts([]);
  }, [preferences.notificationsEnabled]);

  if (toasts.length === 0) return null;

  return (
    <div className="ams-toast-host" role="region" aria-label="New notifications" aria-live="polite">
      {toasts.map(toast => {
        const Icon = severityIcon(toast.severity);
        return (
          <div
            key={toast.id}
            className={`ams-toast ams-toast--${toast.severity}`}
            onMouseEnter={() => clearTimer(toast.id)}
            onMouseLeave={() => startTimer(toast.id)}
            onFocus={() => clearTimer(toast.id)}
            onBlur={() => startTimer(toast.id)}
          >
            <button
              type="button"
              className="ams-toast-body"
              onClick={() => {
                dismiss(toast.id);
                openNotification(toast.id, toast.href);
              }}
            >
              <span className={`ams-toast-icon ams-toast-icon--${toast.severity}`} aria-hidden="true">
                <Icon size={14} strokeWidth={2.1} />
              </span>
              <span className="ams-toast-text">
                <span className="ams-toast-title">{toast.title}</span>
                {toast.message ? <span className="ams-toast-message">{toast.message}</span> : null}
              </span>
            </button>
            <button
              type="button"
              className="ams-toast-close"
              aria-label="Dismiss notification"
              onClick={() => dismiss(toast.id)}
            >
              <X size={13} strokeWidth={2.2} />
            </button>
          </div>
        );
      })}
    </div>
  );
}
