import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { notificationBus } from "./notificationBus";
import type { NotificationFeedItem } from "@/contexts/NotificationsContext";

function item(id: number): NotificationFeedItem {
  return {
    id, event_id: id, module: "inventory", kind: `k${id}`, severity: "info", title: `N${id}`, message: "",
    href: "", entity_type: "", entity_id: id, actor_id: null, actor_name: null, metadata: {},
    created_at: "2026-12-01T10:00:00Z", is_read: false, read_at: null,
  };
}

const seen: number[] = [];
beforeEach(() => {
  vi.useFakeTimers();
  notificationBus.reset();
  seen.length = 0;
  notificationBus.subscribe(event => seen.push(event.raw.id));
});
afterEach(() => { notificationBus.reset(); vi.useRealTimers(); });

async function flush() {
  await vi.advanceTimersByTimeAsync(2_000);
}

it("never announces the history it was primed with", async () => {
  notificationBus.reprime([item(5), item(4)]);
  notificationBus.ingest([item(5), item(4)]);
  await flush();
  expect(seen).toEqual([]);
});

it("announces new arrivals, including a lower id that commits late", async () => {
  notificationBus.reprime([item(10)]);
  notificationBus.ingest([item(12), item(10)]);
  await flush();
  notificationBus.ingest([item(12), item(11), item(10)]);
  await flush();
  expect(seen.sort()).toEqual([11, 12]);
});

it("a new session re-primes instead of inheriting the old watermark", async () => {
  notificationBus.reprime([item(500)]);
  // another user's history, lower and higher ids alike, is not "new"
  notificationBus.reprime([item(600), item(450)]);
  notificationBus.ingest([item(600), item(450)]);
  await flush();
  expect(seen).toEqual([]);
  notificationBus.ingest([item(601), item(600), item(450)]);
  await flush();
  expect(seen).toEqual([601]);
});
