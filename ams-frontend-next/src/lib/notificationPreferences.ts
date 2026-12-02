"use client";

import { useCallback, useEffect, useState } from "react";

/**
 * Per-user notification preferences, kept in localStorage under the key the
 * profile settings modal has always used, so existing choices carry over.
 */
export type NotificationPreferences = {
  /** Master switch: badge, panel, toasts, sound and desktop alerts. */
  notificationsEnabled: boolean;
  /** Play a chime when a new notification arrives. */
  soundEnabled: boolean;
  /** Show an operating-system notification while the app is in the background. */
  desktopEnabled: boolean;
};

export const DEFAULT_NOTIFICATION_PREFERENCES: NotificationPreferences = {
  notificationsEnabled: true,
  soundEnabled: true,
  desktopEnabled: true,
};

const STORAGE_PREFIX = "ams.profile-settings.v1";
const CHANGE_EVENT = "ams:notification-preferences";

export function notificationPreferencesKey(userId: number | string | null | undefined) {
  return `${STORAGE_PREFIX}.${userId ?? "anonymous"}`;
}

export function readNotificationPreferences(storageKey: string): NotificationPreferences {
  if (typeof window === "undefined") return DEFAULT_NOTIFICATION_PREFERENCES;
  try {
    const raw = window.localStorage.getItem(storageKey);
    if (!raw) return DEFAULT_NOTIFICATION_PREFERENCES;
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return DEFAULT_NOTIFICATION_PREFERENCES;
    const value = parsed as Partial<Record<keyof NotificationPreferences, unknown>>;
    return {
      notificationsEnabled: typeof value.notificationsEnabled === "boolean" ? value.notificationsEnabled : DEFAULT_NOTIFICATION_PREFERENCES.notificationsEnabled,
      soundEnabled: typeof value.soundEnabled === "boolean" ? value.soundEnabled : DEFAULT_NOTIFICATION_PREFERENCES.soundEnabled,
      desktopEnabled: typeof value.desktopEnabled === "boolean" ? value.desktopEnabled : DEFAULT_NOTIFICATION_PREFERENCES.desktopEnabled,
    };
  } catch {
    return DEFAULT_NOTIFICATION_PREFERENCES;
  }
}

export function writeNotificationPreferences(storageKey: string, preferences: NotificationPreferences) {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(storageKey, JSON.stringify(preferences));
  } catch {
    // Storage full or blocked: the choice still applies for this page view.
  }
  window.dispatchEvent(new CustomEvent(CHANGE_EVENT, { detail: { storageKey } }));
}

/**
 * Live preferences for the signed-in user. Updates when they change in this
 * tab (profile settings) or in another tab (storage event).
 */
export function useNotificationPreferences(userId: number | string | null | undefined) {
  const storageKey = notificationPreferencesKey(userId);
  const [preferences, setPreferences] = useState<NotificationPreferences>(() => readNotificationPreferences(storageKey));

  useEffect(() => {
    setPreferences(readNotificationPreferences(storageKey));
    const reload = () => setPreferences(readNotificationPreferences(storageKey));
    const onStorage = (event: StorageEvent) => {
      if (event.key === storageKey) reload();
    };
    const onChange = (event: Event) => {
      if ((event as CustomEvent<{ storageKey?: string }>).detail?.storageKey === storageKey) reload();
    };
    window.addEventListener("storage", onStorage);
    window.addEventListener(CHANGE_EVENT, onChange);
    return () => {
      window.removeEventListener("storage", onStorage);
      window.removeEventListener(CHANGE_EVENT, onChange);
    };
  }, [storageKey]);

  const save = useCallback((next: NotificationPreferences) => {
    setPreferences(next);
    writeNotificationPreferences(storageKey, next);
  }, [storageKey]);

  return { preferences, save, storageKey };
}
