import { afterEach, describe, expect, it, vi } from "vitest";
import { claimAnnouncement, desktopPermission, showDesktopNotification } from "./desktopNotifications";

afterEach(() => {
  localStorage.clear();
  vi.unstubAllGlobals();
});

describe("claimAnnouncement", () => {
  it("lets exactly one caller announce a given notification", () => {
    expect(claimAnnouncement(7, 41)).toBe(true);
    expect(claimAnnouncement(7, 41)).toBe(false);
  });

  it("does not block older ids that arrive after newer ones", () => {
    expect(claimAnnouncement(7, 50)).toBe(true);
    expect(claimAnnouncement(7, 49)).toBe(true);
  });

  it("is scoped per user", () => {
    expect(claimAnnouncement(7, 10)).toBe(true);
    expect(claimAnnouncement(8, 10)).toBe(true);
  });

  it("keeps the record bounded", () => {
    for (let id = 0; id < 150; id += 1) claimAnnouncement(1, id);
    const stored = JSON.parse(localStorage.getItem("ams.notify.announced.1") ?? "[]");
    expect(stored).toHaveLength(100);
    expect(claimAnnouncement(1, 149)).toBe(false);
  });

  it("recovers from a corrupted record", () => {
    localStorage.setItem("ams.notify.announced.1", "{not json");
    expect(claimAnnouncement(1, 5)).toBe(true);
  });
});

describe("desktop notifications", () => {
  it("reports unsupported when the API is missing", () => {
    vi.stubGlobal("Notification", undefined);
    expect(desktopPermission()).toBe("unsupported");
    expect(showDesktopNotification({ id: 1, title: "x" })).toBeNull();
  });

  it("only shows once permission is granted", () => {
    const created: unknown[] = [];
    class FakeNotification {
      static permission: NotificationPermission = "default";
      onclick: (() => void) | null = null;
      constructor(public title: string, public options: NotificationOptions) { created.push(this); }
      close() {}
    }
    vi.stubGlobal("Notification", FakeNotification);

    expect(desktopPermission()).toBe("default");
    expect(showDesktopNotification({ id: 1, title: "Nope" })).toBeNull();

    FakeNotification.permission = "granted";
    const shown = showDesktopNotification({ id: 2, title: "Transfer received", body: "3 items" }) as unknown as FakeNotification;
    expect(created).toHaveLength(1);
    expect(shown.title).toBe("Transfer received");
    expect(shown.options.tag).toBe("ams-notification-2");
    expect(shown.options.silent).toBe(true);
  });
});
