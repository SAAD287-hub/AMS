"use client";

/**
 * In-memory notification event bus.
 *
 * The NotificationsContext is the source of truth for the raw feed. The bus
 * sits on top: it watches the feed for newly-arrived items, lifts them
 * through the typed parser, applies debouncing + per-entity coalescing +
 * id-level dedup, and pushes one clean event per "burst" to its subscribers.
 *
 * This is the layer the ProactiveAgentDispatcher consumes, and it never reads
 * the raw feed directly. Splitting the bus from the dispatcher keeps the
 * "what to emit" logic separate from the "should we fire" logic, so each
 * can be tested independently.
 *
 * No backend transport here, and the bus is transport-agnostic. Today the feed
 * is polled (15s tick). Tomorrow when SSE/WebSocket lands, only the
 * NotificationsContext changes; the bus and everything above stays the same.
 */

import { useEffect, useMemo, useRef } from "react";
import {
  parseNotificationEvent,
  type TypedNotificationEvent,
} from "@/lib/notificationEvents";
import type { NotificationFeedItem } from "@/contexts/NotificationsContext";

/** Time window after the latest event in a burst before the bus flushes. */
const DEBOUNCE_MS = 1500;
/** Window in which events targeting the same entity are coalesced into one. */
const COALESCE_WINDOW_MS = 60_000;

type BusListener = (event: TypedNotificationEvent) => void;

interface EmitRecord {
  emittedAt: number;
  eventId: number;
}

/**
 * A single bus instance is sufficient for the whole app. We keep it module-
 * private so consumers go through `useNotificationBus()` and cannot mutate
 * internal state from outside.
 */
class NotificationBus {
  private listeners = new Set<BusListener>();
  // Highest seen feed id so we can ignore re-renders that include historical
  // items. Anything <= this id has already been processed (or skipped on
  // purpose during the initial backfill).
  private highestSeenId: number | null = null;
  // Pending events keyed by entity coordinate. A new event for the same
  // entity REPLACES the pending one (latest wins). When the debounce timer
  // fires we flush whatever is pending.
  private pending = new Map<string, TypedNotificationEvent>();
  // Recent emits, used to coalesce bursts: if the same entity emitted in
  // the last COALESCE_WINDOW_MS we skip the duplicate. Stored as a Map for
  // O(1) get; pruned lazily when checked.
  private recentEmits = new Map<string, EmitRecord>();
  // Ids we've already processed (emitted OR intentionally suppressed). Keeps
  // the bus idempotent if React renders the same item twice.
  private processedIds = new Set<number>();
  private flushTimer: ReturnType<typeof setTimeout> | null = null;

  subscribe(listener: BusListener): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  /**
   * Initialise the bus from the first observed feed. This MUST be called
   * before processing any deltas, since the initial snapshot is treated as
   * "already known" and is never re-emitted as a proactive event. Otherwise
   * every page refresh would replay the entire feed.
   */
  primeFromInitialFeed(feed: NotificationFeedItem[]) {
    if (this.highestSeenId !== null) return;
    let highest = -1;
    for (const item of feed) {
      if (item.id > highest) highest = item.id;
      this.processedIds.add(item.id);
    }
    this.highestSeenId = highest;
  }

  /**
   * Start over from `feed` as the known history: a new session (or another
   * user signing in in the same tab) must not inherit the previous one's
   * watermark, or its older-but-unseen items would be announced as new.
   * Listeners stay attached.
   */
  reprime(feed: NotificationFeedItem[]) {
    if (this.flushTimer) clearTimeout(this.flushTimer);
    this.flushTimer = null;
    this.pending.clear();
    this.recentEmits.clear();
    this.processedIds.clear();
    this.highestSeenId = null;
    this.primeFromInitialFeed(feed);
  }

  /**
   * Feed the bus a fresh snapshot. Anything at or below the watermark taken
   * when the bus was primed is history and ignored; anything newer that has
   * not been seen yet is new, even if a higher id arrived first (ids are
   * assigned at insert but appear at commit, so they can arrive out of
   * order). New items get parsed, deduped by id, then queued through the
   * per-entity debouncer.
   */
  ingest(feed: NotificationFeedItem[]) {
    if (this.highestSeenId === null) {
      this.primeFromInitialFeed(feed);
      return;
    }
    for (const item of feed) {
      if (item.id <= this.highestSeenId) continue;
      if (this.processedIds.has(item.id)) continue;
      this.processedIds.add(item.id);

      const event = parseNotificationEvent(item);
      this.queue(event);
    }
  }

  /**
   * Internal: enqueue a typed event for the per-entity debouncer. If another
   * event targeting the same entity is already pending, the newer event
   * replaces it (latest wins). After every queue() call we (re)start the
   * flush timer so the burst is emitted as one batch when the dust settles.
   */
  private queue(event: TypedNotificationEvent) {
    const key = this.entityKey(event);
    this.pending.set(key, event);
    if (this.flushTimer) clearTimeout(this.flushTimer);
    this.flushTimer = setTimeout(() => this.flush(), DEBOUNCE_MS);
  }

  /** Coalescing key: same entity within a window collapses to one emit. */
  private entityKey(event: TypedNotificationEvent): string {
    const target = event.intentTarget;
    const formId = target?.form_id ?? "";
    const recordId = target?.record_id ?? "";
    const entityType = event.raw.entity_type ?? "";
    const entityId = event.raw.entity_id ?? "";
    // Fall back to the raw event id so events with no entity coordinate
    // still get a unique key and don't accidentally collapse together.
    return `${event.kind}|${entityType}|${entityId}|${formId}|${recordId}` || `id:${event.raw.id}`;
  }

  private flush() {
    this.flushTimer = null;
    const now = Date.now();
    this.pruneRecent(now);
    const events = Array.from(this.pending.values());
    this.pending.clear();
    for (const event of events) {
      const key = this.entityKey(event);
      const recent = this.recentEmits.get(key);
      if (recent && now - recent.emittedAt < COALESCE_WINDOW_MS) {
        // Skip, since we already emitted for this entity recently. The newest
        // event still updates the recency timestamp so a long-running
        // burst doesn't sneak through after the window expires by accident.
        this.recentEmits.set(key, { emittedAt: recent.emittedAt, eventId: event.raw.id });
        continue;
      }
      this.recentEmits.set(key, { emittedAt: now, eventId: event.raw.id });
      for (const listener of this.listeners) {
        try {
          listener(event);
        } catch {
          // A throwing listener must not break the bus for other listeners.
          // (Wrapping in try/catch keeps the bus resilient to consumer bugs.)
        }
      }
    }
  }

  /** Drop recency records older than the coalesce window so the map doesn't grow without bound. */
  private pruneRecent(now: number) {
    for (const [key, record] of this.recentEmits) {
      if (now - record.emittedAt >= COALESCE_WINDOW_MS) {
        this.recentEmits.delete(key);
      }
    }
  }

  /** Test/teardown helper. Not used in production code. */
  reset() {
    if (this.flushTimer) clearTimeout(this.flushTimer);
    this.flushTimer = null;
    this.pending.clear();
    this.recentEmits.clear();
    this.processedIds.clear();
    this.highestSeenId = null;
    this.listeners.clear();
  }
}

export const notificationBus = new NotificationBus();

/**
 * React glue. Mount this once near the root (alongside NotificationsProvider)
 * to keep the bus in sync with the live feed. Consumers subscribe via
 * `notificationBus.subscribe(listener)` directly, and the hook only handles
 * priming and incremental ingestion.
 */
export function useNotificationBusIngest(
  feed: NotificationFeedItem[],
  ready = true,
  /** Re-prime when this changes (pass the signed-in user's id). */
  sessionKey: unknown = null,
) {
  const primedForRef = useRef<{ key: unknown } | null>(null);

  useEffect(() => {
    // Prime from the first feed that actually reflects the server. Priming
    // from the empty pre-load state would make every historical item look
    // new the moment the real feed arrives.
    if (!ready) return;
    if (primedForRef.current === null || primedForRef.current.key !== sessionKey) {
      notificationBus.reprime(feed);
      primedForRef.current = { key: sessionKey };
      return;
    }
    notificationBus.ingest(feed);
  }, [feed, ready, sessionKey]);
}

/**
 * Convenience hook for consumers that want a stable subscribe handle. Returns
 * the bus singleton so the caller can attach/detach listeners themselves.
 */
export function useNotificationBus() {
  return useMemo(() => notificationBus, []);
}
