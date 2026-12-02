"use client";

/**
 * Operating-system notifications (the Windows/macOS banner) for when the app
 * is open but not in front. Also the cross-tab "who announces this?" claim,
 * so a user with three tabs open hears one chime and sees one banner.
 */

export type DesktopPermission = NotificationPermission | "unsupported";

export function desktopNotificationsSupported() {
  return typeof window !== "undefined" && typeof window.Notification === "function";
}

export function desktopPermission(): DesktopPermission {
  if (!desktopNotificationsSupported()) return "unsupported";
  return window.Notification.permission;
}

/** Must be called from a user gesture (click), or browsers ignore it. */
export async function requestDesktopPermission(): Promise<DesktopPermission> {
  if (!desktopNotificationsSupported()) return "unsupported";
  try {
    return await window.Notification.requestPermission();
  } catch {
    return window.Notification.permission;
  }
}

export function showDesktopNotification({
  id,
  title,
  body,
  onClick,
}: {
  id: number;
  title: string;
  body?: string;
  onClick?: () => void;
}) {
  if (desktopPermission() !== "granted") return null;
  try {
    const notification = new window.Notification(title, {
      body: body || undefined,
      // Same tag replaces rather than stacks if it is somehow shown twice.
      tag: `ams-notification-${id}`,
      icon: "/ned_seal.webp",
      silent: true, // we play our own chime
    });
    notification.onclick = () => {
      window.focus();
      notification.close();
      onClick?.();
    };
    return notification;
  } catch {
    return null;
  }
}

const ANNOUNCED_KEEP = 100;

/**
 * Claim the right to announce notification `id` across tabs of the same
 * user. The first tab to record the id wins; the others see it and stay
 * quiet. Without localStorage every tab announces (better than none).
 */
export function claimAnnouncement(userId: number | string | null | undefined, id: number): boolean {
  if (typeof window === "undefined") return true;
  const key = `ams.notify.announced.${userId ?? "anonymous"}`;
  try {
    const raw: unknown = JSON.parse(window.localStorage.getItem(key) ?? "[]");
    const announced = Array.isArray(raw) ? raw.filter((value): value is number => typeof value === "number") : [];
    if (announced.includes(id)) return false;
    announced.push(id);
    window.localStorage.setItem(key, JSON.stringify(announced.slice(-ANNOUNCED_KEEP)));
    return true;
  } catch {
    return true;
  }
}
