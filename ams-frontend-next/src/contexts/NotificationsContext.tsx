"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { apiFetch, type Page } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import {
  buildVisibleAlertModuleCounts,
  getActiveSeenAlertKeys,
  getSeenAlertKeysAfterViewing,
  getSeenAlertKeysAfterViewingModule,
} from "@/lib/notificationAlertVisibility";

export interface NotificationModuleSummary {
  count: number;
  critical: number;
}

export interface NotificationSummary {
  unread_notifications: number;
  /** Highest notification id the user has; null when the feed is empty. */
  latest_notification_id?: number | null;
  open_alerts: number;
  modules: Record<string, NotificationModuleSummary>;
  alerts?: NotificationAlertRecord[];
}

export interface NotificationAlertRecord {
  key: string;
  module: string;
  severity: "info" | "warning" | "critical" | string;
  title: string;
  message: string;
  href: string;
  count: number;
  meta?: Record<string, unknown>;
}

export interface NotificationFeedItem {
  id: number;
  event_id: number;
  module: string;
  /**
   * Backend-emitted event kind. Kept as a plain string so unknown future
   * values never break parsing. Use `parseNotificationEvent` from
   * `@/lib/notificationEvents` to lift this to a typed enum when you need
   * to dispatch on it (proactive agent, routing, etc.).
   */
  kind: string;
  severity: "info" | "warning" | "critical" | string;
  title: string;
  message: string;
  href: string;
  entity_type: string;
  entity_id: number | null;
  actor_id: number | null;
  actor_name: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
  is_read: boolean;
  read_at: string | null;
  /**
   * Optional, may be omitted by older backends or absent for events that
   * carry no proactive suggestion. The proactive-agent layer reads this to
   * decide what to OFFER; if absent, the event is still shown in the feed
   * but is not auto-surfaced as a proactive card. See `notificationEvents.ts`
   * for the canonical union of values.
   */
  suggested_intent?: string | null;
  /**
   * Optional structured pointer the suggested intent should act on
   * (form id, record id, module, or route). Backend may put this here as a
   * first-class field OR keep it inside `metadata` during transition, so the
   * parser checks both locations.
   */
  intent_target?: {
    form_id?: string;
    record_id?: number | string;
    module?: string;
    route?: string;
  } | null;
}

interface NotificationsContextValue {
  summary: NotificationSummary;
  alerts: NotificationAlertRecord[];
  feed: NotificationFeedItem[];
  isSummaryLoading: boolean;
  isPanelLoading: boolean;
  isPanelRefreshing: boolean;
  /**
   * True once the feed reflects the server (first page loaded, or the server
   * said there is nothing). Until then "new" cannot be told from "old".
   */
  feedReady: boolean;
  refreshSummary: () => Promise<void>;
  loadPanelData: () => Promise<void>;
  /** Pull every unread notification (beyond the first loaded page) into the feed. */
  loadUnread: () => Promise<void>;
  markRead: (notificationId: number) => Promise<void>;
  markUnread: (notificationId: number) => Promise<void>;
  dismissNotification: (notificationId: number) => Promise<void>;
  markAllRead: () => Promise<void>;
  clearFeed: () => Promise<void>;
  getModuleCount: (module: string) => number;
  markModuleAlertsViewed: (module: string) => void;
}

const EMPTY_SUMMARY: NotificationSummary = {
  unread_notifications: 0,
  open_alerts: 0,
  modules: {},
};

const NotificationsContext = createContext<NotificationsContextValue | null>(null);
const SUMMARY_POLL_MS = 15_000;
const POLL_BACKOFF_MAX_MS = 120_000;
const POLL_BACKOFF_FACTOR = 2;
const SEEN_ALERT_KEYS_STORAGE_KEY_PREFIX = "ams.sidebar.seen-alert-keys.v1";
const BROADCAST_CHANNEL_PREFIX = "ams.notifications.v1";
// First page of the feed loaded in the background, so new arrivals can be
// recognised (and announced) without the user opening the panel.
const INITIAL_FEED_PAGE_SIZE = 50;
const PANEL_FEED_PAGE_SIZE = 200;
// Ids are handed out at insert but become visible at commit, so a lower id
// can appear after a higher one. Re-reading a window below the newest id we
// hold catches those late commits; duplicates are merged away by id.
const SINCE_OVERLAP = 100;
// A hidden tab still polls (so desktop alerts and the chime can fire), but
// more slowly; browsers throttle hidden timers anyway.
const HIDDEN_POLL_MS = 45_000;

// Messages broadcast between same-origin tabs so a mutation in one tab is
// reflected in siblings without a server round-trip. The channel name is
// per-user (see useEffect below) so logout/login cannot leak data.
type NotificationsBroadcast =
  | { type: "mark_read"; notificationId: number }
  | { type: "mark_unread"; notificationId: number }
  | { type: "dismiss"; notificationId: number }
  | { type: "mark_all_read" }
  | { type: "clear_feed" }
  | { type: "panel_data"; alerts: NotificationAlertRecord[]; feed: NotificationFeedItem[]; summary: NotificationSummary }
  | { type: "summary"; summary: NotificationSummary };

function normalizeList<T>(data: Page<T> | T[]) {
  return Array.isArray(data) ? data : data.results;
}

function maxId(items: NotificationFeedItem[], floor: number) {
  return items.reduce((acc, item) => (item.id > acc ? item.id : acc), floor);
}

/** New arrivals first; an id already present keeps the fresher copy. */
function mergeFeed(prev: NotificationFeedItem[], incoming: NotificationFeedItem[]) {
  if (incoming.length === 0) return prev;
  const byId = new Map<number, NotificationFeedItem>();
  for (const item of prev) byId.set(item.id, item);
  for (const item of incoming) byId.set(item.id, item);
  return Array.from(byId.values()).sort((a, b) => b.id - a.id);
}

/**
 * Replace the feed with a full snapshot, but keep anything newer than the
 * snapshot: an item synced while the snapshot request was in flight must not
 * be dropped (the id watermark has already moved past it).
 */
function applySnapshot(prev: NotificationFeedItem[], snapshot: NotificationFeedItem[]) {
  const top = maxId(snapshot, -1);
  return mergeFeed(prev.filter(item => item.id > top), snapshot);
}

function setReadFlag(items: NotificationFeedItem[], id: number, isRead: boolean) {
  return items.map(item => item.id === id
    ? { ...item, is_read: isRead, read_at: isRead ? item.read_at ?? new Date().toISOString() : null }
    : item);
}

function buildSummaryFromAlerts(alerts: NotificationAlertRecord[], unreadNotifications: number): NotificationSummary {
  const modules = alerts.reduce<Record<string, NotificationModuleSummary>>((acc, alert) => {
    const moduleName = alert.module || "general";
    const current = acc[moduleName] ?? { count: 0, critical: 0 };
    acc[moduleName] = {
      count: current.count + 1,
      critical: current.critical + (alert.severity === "critical" ? 1 : 0),
    };
    return acc;
  }, {});

  return {
    unread_notifications: Math.max(0, unreadNotifications),
    open_alerts: alerts.length,
    modules,
  };
}

function readStoredSeenAlertKeys(storageKey: string) {
  if (typeof window === "undefined") return new Set<string>();

  try {
    const rawValue = window.localStorage.getItem(storageKey);
    const parsedValue = rawValue ? JSON.parse(rawValue) : [];
    return new Set(Array.isArray(parsedValue) ? parsedValue.filter((key): key is string => typeof key === "string") : []);
  } catch {
    return new Set<string>();
  }
}

function storeSeenAlertKeys(storageKey: string, seenAlertKeys: ReadonlySet<string>) {
  if (typeof window === "undefined") return;
  window.localStorage.setItem(storageKey, JSON.stringify([...seenAlertKeys]));
}

export function NotificationsProvider({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  const seenAlertKeysStorageKey = `${SEEN_ALERT_KEYS_STORAGE_KEY_PREFIX}.${user?.id ?? "anonymous"}`;
  const broadcastChannelName = `${BROADCAST_CHANNEL_PREFIX}.${user?.id ?? "anonymous"}`;
  const [summary, setSummary] = useState<NotificationSummary>(EMPTY_SUMMARY);
  const [alerts, setAlerts] = useState<NotificationAlertRecord[]>([]);
  const [feed, setFeed] = useState<NotificationFeedItem[]>([]);
  const [seenAlertKeys, setSeenAlertKeys] = useState<Set<string>>(() => readStoredSeenAlertKeys(seenAlertKeysStorageKey));
  const [hasLoadedAlerts, setHasLoadedAlerts] = useState(false);
  const [isSummaryLoading, setIsSummaryLoading] = useState(true);
  const [isPanelLoading, setIsPanelLoading] = useState(false);
  const [isPanelRefreshing, setIsPanelRefreshing] = useState(false);
  const [feedReady, setFeedReady] = useState(false);
  const feedReadyRef = useRef(false);
  const feedRef = useRef<NotificationFeedItem[]>([]);
  const summaryRef = useRef<NotificationSummary>(EMPTY_SUMMARY);
  const feedSyncRef = useRef<Promise<void> | null>(null);
  const hasLoadedPanelDataRef = useRef(false);
  const viewedModulesRef = useRef(new Set<string>());
  // Latest read/unread/remove request per item, so a slow response to an
  // earlier click cannot undo a later one.
  const itemOpRef = useRef(new Map<number, number>());
  const opCounterRef = useRef(0);

  // AbortControllers for in-flight polls. A new poll aborts the previous one
  // so slow networks cannot create a fan-in of stale responses overwriting
  // newer state.
  const summaryAbortRef = useRef<AbortController | null>(null);
  const alertsAbortRef = useRef<AbortController | null>(null);
  const feedAbortRef = useRef<AbortController | null>(null);

  // Monotonic generation counter for summary writes. Each fetch captures the
  // generation in flight; only the write whose generation === current can
  // commit. Prevents races between refreshSummary (interval) and
  // loadPanelData (panel open), so the older response cannot clobber the
  // fresher one even when they finish out of order.
  const summaryGenerationRef = useRef(0);

  // Exponential backoff state. Consecutive failures double the poll interval
  // up to POLL_BACKOFF_MAX_MS. A single successful fetch resets it. This
  // protects the backend when it is degraded and prevents the client from
  // hammering it.
  const consecutiveFailuresRef = useRef(0);

  // Highest notification id held locally. The summary poll reports the
  // server's latest id; only when it is higher do we fetch ?since=<this>.
  const knownMaxIdRef = useRef(-1);

  // BroadcastChannel for same-origin sibling tabs. A mutation in tab A
  // (markRead, clearFeed, etc.) is reflected in tab B without a server
  // round-trip. The channel is per-user (see broadcastChannelName) so a
  // logout/login in one tab cannot leak the previous user's events.
  const broadcastRef = useRef<BroadcastChannel | null>(null);

  useEffect(() => {
    setSeenAlertKeys(readStoredSeenAlertKeys(seenAlertKeysStorageKey));
  }, [seenAlertKeysStorageKey]);

  useEffect(() => { feedRef.current = feed; }, [feed]);
  useEffect(() => { summaryRef.current = summary; }, [summary]);

  // A different user in the same tab starts from a clean slate; nothing of
  // the previous user's feed may leak or be treated as "already seen".
  const userId = user?.id ?? null;
  const userIdRef = useRef(userId);
  useEffect(() => {
    if (userIdRef.current === userId) return;
    userIdRef.current = userId;
    feedReadyRef.current = false;
    knownMaxIdRef.current = -1;
    feedSyncRef.current = null;
    hasLoadedPanelDataRef.current = false;
    itemOpRef.current.clear();
    setFeed([]);
    setFeedReady(false);
    setSummary(EMPTY_SUMMARY);
    setAlerts([]);
  }, [userId]);

  const markFeedReady = useCallback(() => {
    if (feedReadyRef.current) return;
    feedReadyRef.current = true;
    setFeedReady(true);
  }, []);

  /**
   * Bring the feed up to the server's latest id. First call loads the first
   * page; later calls fetch only what is newer than what we hold. Calls made
   * while one is in flight share it.
   */
  const syncFeed = useCallback((latestId: number | null | undefined, unreadGrew = false): Promise<void> => {
    if (feedSyncRef.current) return feedSyncRef.current;
    const hasNothing = latestId === null || latestId === undefined;
    if (!feedReadyRef.current && hasNothing) {
      markFeedReady();
      return Promise.resolve();
    }
    const behind = !hasNothing && latestId > knownMaxIdRef.current;
    // unreadGrew without a higher latest id = a late-committed lower id.
    if (feedReadyRef.current && !behind && !unreadGrew) {
      return Promise.resolve();
    }
    const initial = !feedReadyRef.current;
    const since = Math.max(-1, knownMaxIdRef.current - SINCE_OVERLAP);
    const path = initial
      ? `/api/notifications/feed/?page_size=${INITIAL_FEED_PAGE_SIZE}`
      : `/api/notifications/feed/?page_size=${PANEL_FEED_PAGE_SIZE}&since=${encodeURIComponent(since)}`;
    const forUser = userIdRef.current;
    const run = (async () => {
      try {
        const data = await apiFetch<Page<NotificationFeedItem> | NotificationFeedItem[]>(path);
        if (forUser !== userIdRef.current) return;
        const incoming = normalizeList(data);
        knownMaxIdRef.current = maxId(incoming, knownMaxIdRef.current);
        // Decided now, not when the request started: if a fuller snapshot
        // (panel / another tab) landed meanwhile, merge into it instead of
        // replacing it with this smaller first page.
        const replace = !feedReadyRef.current;
        setFeed(prev => (replace ? mergeFeed([], incoming) : mergeFeed(prev, incoming)));
        markFeedReady();
      } catch {
        // Next poll retries; the badge count is still right from the summary.
      } finally {
        feedSyncRef.current = null;
      }
    })();
    feedSyncRef.current = run;
    return run;
  }, [markFeedReady]);

  const applyAlerts = useCallback((nextAlerts: NotificationAlertRecord[], markViewed: boolean) => {
    setAlerts(nextAlerts);
    setHasLoadedAlerts(true);
    setSeenAlertKeys(prev => {
      const activeSeenAlertKeys = getActiveSeenAlertKeys(prev, nextAlerts);
      let nextSeenAlertKeys = markViewed
        ? getSeenAlertKeysAfterViewing(activeSeenAlertKeys, nextAlerts)
        : activeSeenAlertKeys;
      viewedModulesRef.current.forEach(module => {
        nextSeenAlertKeys = getSeenAlertKeysAfterViewingModule(nextSeenAlertKeys, nextAlerts, module);
      });
      storeSeenAlertKeys(seenAlertKeysStorageKey, nextSeenAlertKeys);
      return nextSeenAlertKeys;
    });
  }, [seenAlertKeysStorageKey]);

  const refreshSummary = useCallback(async () => {
    // Abort any in-flight summary fetch so we never race two parallel polls.
    summaryAbortRef.current?.abort();
    const controller = new AbortController();
    summaryAbortRef.current = controller;
    const generation = ++summaryGenerationRef.current;

    try {
      const data = await apiFetch<NotificationSummary>(
        "/api/notifications/summary/",
        { signal: controller.signal },
      );
      // Freshness guard: a slower in-flight response from earlier must not
      // overwrite a faster newer response. Same logic for the backoff reset.
      if (generation !== summaryGenerationRef.current) return;
      const normalized: NotificationSummary = {
        unread_notifications: data.unread_notifications ?? 0,
        latest_notification_id: data.latest_notification_id ?? null,
        open_alerts: data.open_alerts ?? 0,
        modules: data.modules ?? {},
      };
      const previousUnread = summaryRef.current.unread_notifications ?? 0;
      summaryRef.current = normalized;
      setSummary(normalized);
      if (Array.isArray(data.alerts)) applyAlerts(data.alerts, false);
      consecutiveFailuresRef.current = 0;
      broadcastRef.current?.postMessage({ type: "summary", summary: normalized } satisfies NotificationsBroadcast);
      void syncFeed(normalized.latest_notification_id, normalized.unread_notifications > previousUnread);
    } catch (err) {
      if ((err as { name?: string } | null)?.name === "AbortError") return;
      // Track failures for exponential backoff. The interval reads
      // consecutiveFailuresRef when scheduling the next tick.
      consecutiveFailuresRef.current = Math.min(consecutiveFailuresRef.current + 1, 8);
    } finally {
      if (generation === summaryGenerationRef.current) {
        setIsSummaryLoading(false);
      }
    }
  }, [applyAlerts, syncFeed]);

  const loadPanelData = useCallback(async () => {
    const isInitialLoad = !hasLoadedPanelDataRef.current;

    if (isInitialLoad) {
      setIsPanelLoading(true);
    } else {
      setIsPanelRefreshing(true);
    }

    // Abort any in-flight panel fetches so the latest panel-open wins.
    alertsAbortRef.current?.abort();
    feedAbortRef.current?.abort();
    const alertsController = new AbortController();
    const feedController = new AbortController();
    alertsAbortRef.current = alertsController;
    feedAbortRef.current = feedController;

    // Bump the summary generation too, because we write summary here from
    // alerts. An older refreshSummary response must not clobber this write.
    const generation = ++summaryGenerationRef.current;

    try {
      const [alertsData, feedData] = await Promise.all([
        apiFetch<NotificationAlertRecord[]>(
          "/api/notifications/alerts/",
          { signal: alertsController.signal },
        ),
        // Full page, not ?since=: this also refreshes read state and drops
        // items removed in another session.
        apiFetch<Page<NotificationFeedItem> | NotificationFeedItem[]>(
          `/api/notifications/feed/?page_size=${PANEL_FEED_PAGE_SIZE}`,
          { signal: feedController.signal },
        ),
      ]);
      const nextAlerts = alertsData ?? [];
      applyAlerts(nextAlerts, true);

      const incoming = mergeFeed([], normalizeList(feedData));
      setFeed(prev => applySnapshot(prev, incoming));
      knownMaxIdRef.current = maxId(incoming, knownMaxIdRef.current);
      markFeedReady();

      // Only write summary if this is still the freshest generation.
      if (generation === summaryGenerationRef.current) {
        const nextSummary = buildSummaryFromAlerts(nextAlerts, /* placeholder */ 0);
        setSummary(prev => ({
          ...nextSummary,
          unread_notifications: prev.unread_notifications ?? 0,
          latest_notification_id: prev.latest_notification_id ?? null,
        }));
        setIsSummaryLoading(false);
      }
      hasLoadedPanelDataRef.current = true;
      consecutiveFailuresRef.current = 0;

      // Broadcast to sibling tabs so they update without a separate fetch.
      const broadcastSummary = {
        ...buildSummaryFromAlerts(nextAlerts, summaryRef.current.unread_notifications ?? 0),
        latest_notification_id: summaryRef.current.latest_notification_id ?? null,
      };
      broadcastRef.current?.postMessage({
        type: "panel_data",
        alerts: nextAlerts,
        feed: incoming,
        summary: broadcastSummary,
      } satisfies NotificationsBroadcast);
    } catch (err) {
      if ((err as { name?: string } | null)?.name === "AbortError") return;
      consecutiveFailuresRef.current = Math.min(consecutiveFailuresRef.current + 1, 8);
    } finally {
      if (isInitialLoad) {
        setIsPanelLoading(false);
      } else {
        setIsPanelRefreshing(false);
      }
    }
  }, [applyAlerts, markFeedReady]);

  useEffect(() => {
    // Cross-tab broadcast: only same-origin tabs, channel scoped per user so
    // logout/login swaps the channel and old data cannot cross. Reads must
    // be defensive, since a malformed payload (e.g., from a future schema)
    // should never throw and crash the listener.
    const channel = typeof BroadcastChannel !== "undefined"
      ? new BroadcastChannel(broadcastChannelName)
      : null;
    broadcastRef.current = channel;
    void refreshSummary();

    if (channel) {
      channel.onmessage = (event) => {
        const msg = event.data as NotificationsBroadcast | null;
        if (!msg || typeof msg !== "object") return;
        switch (msg.type) {
          case "summary": {
            const previousUnread = summaryRef.current.unread_notifications ?? 0;
            summaryRef.current = msg.summary;
            setSummary(msg.summary);
            // A sibling saw something new: pull it here too, so this tab's
            // feed (and a hidden tab's announcement) does not wait for its
            // own poll.
            void syncFeed(msg.summary.latest_notification_id, (msg.summary.unread_notifications ?? 0) > previousUnread);
            break;
          }
          case "panel_data":
            applyAlerts(msg.alerts, false);
            setFeed(prev => applySnapshot(prev, msg.feed));
            knownMaxIdRef.current = maxId(msg.feed, knownMaxIdRef.current);
            markFeedReady();
            setSummary(msg.summary);
            break;
          // Counts come from the sender's summary refresh (broadcast as
          // "summary"); here only the row state is mirrored.
          case "mark_read":
            setFeed(prev => setReadFlag(prev, msg.notificationId, true));
            break;
          case "mark_unread":
            setFeed(prev => setReadFlag(prev, msg.notificationId, false));
            break;
          case "dismiss":
            setFeed(prev => prev.filter(item => item.id !== msg.notificationId));
            break;
          case "mark_all_read":
            setFeed(prev => prev.map(item => item.is_read
              ? item
              : { ...item, is_read: true, read_at: new Date().toISOString() }));
            setSummary(prev => ({ ...prev, unread_notifications: 0 }));
            break;
          case "clear_feed":
            setFeed([]);
            setSummary(prev => ({ ...prev, unread_notifications: 0 }));
            break;
        }
      };
    }

    // Self-scheduling timeout (not setInterval) so the next tick can use a
    // longer delay when the previous tick failed. Exponential backoff:
    // 15s → 30s → 60s → 120s (clamp), reset on success via the failure
    // counter in refreshSummary / loadPanelData.
    let timeoutId: number | null = null;
    let lastPollAt = Date.now();
    const scheduleNext = () => {
      const failures = consecutiveFailuresRef.current;
      const delay = failures === 0
        ? SUMMARY_POLL_MS
        : Math.min(SUMMARY_POLL_MS * POLL_BACKOFF_FACTOR ** failures, POLL_BACKOFF_MAX_MS);
      timeoutId = window.setTimeout(tick, delay);
    };
    const tick = () => {
      // Hidden tabs keep polling (desktop alerts depend on it), just slower.
      const interval = document.visibilityState === "visible" ? 0 : HIDDEN_POLL_MS;
      if (Date.now() - lastPollAt >= interval) {
        lastPollAt = Date.now();
        void refreshSummary();
      }
      scheduleNext();
    };
    scheduleNext();

    const handleFocus = () => {
      void refreshSummary();
    };
    const handleVisibilityChange = () => {
      if (document.visibilityState === "visible") {
        void refreshSummary();
      }
    };

    window.addEventListener("focus", handleFocus);
    document.addEventListener("visibilitychange", handleVisibilityChange);
    return () => {
      if (timeoutId !== null) window.clearTimeout(timeoutId);
      window.removeEventListener("focus", handleFocus);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      summaryAbortRef.current?.abort();
      alertsAbortRef.current?.abort();
      feedAbortRef.current?.abort();
      summaryAbortRef.current = null;
      alertsAbortRef.current = null;
      feedAbortRef.current = null;
      if (channel) {
        channel.onmessage = null;
        channel.close();
      }
      broadcastRef.current = null;
    };
  }, [applyAlerts, broadcastChannelName, markFeedReady, refreshSummary, syncFeed]);

  /** Optimistically move the unread count by `delta`; the next summary corrects any drift. */
  const nudgeUnread = useCallback((delta: number) => {
    if (delta === 0) return;
    setSummary(prev => ({
      ...prev,
      unread_notifications: Math.max(0, (prev.unread_notifications ?? 0) + delta),
    }));
  }, []);

  const beginItemOp = useCallback((notificationId: number) => {
    const op = ++opCounterRef.current;
    itemOpRef.current.set(notificationId, op);
    return () => itemOpRef.current.get(notificationId) === op;
  }, []);

  const loadUnread = useCallback(async () => {
    if ((summaryRef.current.unread_notifications ?? 0) === 0) return;
    const forUser = userIdRef.current;
    try {
      const data = await apiFetch<Page<NotificationFeedItem> | NotificationFeedItem[]>(
        `/api/notifications/feed/?unread=1&page_size=${PANEL_FEED_PAGE_SIZE}`,
      );
      if (forUser !== userIdRef.current) return;
      const incoming = normalizeList(data);
      knownMaxIdRef.current = maxId(incoming, knownMaxIdRef.current);
      setFeed(prev => mergeFeed(prev, incoming));
    } catch {
      // The Unread list just stays as loaded; the count is still right.
    }
  }, []);

  const markRead = useCallback(async (notificationId: number) => {
    const current = feedRef.current.find(item => item.id === notificationId);
    if (current?.is_read) return;
    const isLatest = beginItemOp(notificationId);
    setFeed(prev => setReadFlag(prev, notificationId, true));
    // Only count it down if we know it was unread; an item we do not hold
    // is settled by the summary refresh below.
    if (current) nudgeUnread(-1);
    broadcastRef.current?.postMessage({ type: "mark_read", notificationId } satisfies NotificationsBroadcast);

    try {
      const updated = await apiFetch<NotificationFeedItem>(`/api/notifications/feed/${notificationId}/read/`, {
        method: "POST",
        body: "{}",
      });
      if (isLatest()) setFeed(prev => prev.map(item => item.id === updated.id ? updated : item));
      await refreshSummary();
    } catch {
      await loadPanelData();
      await refreshSummary();
    }
  }, [beginItemOp, loadPanelData, nudgeUnread, refreshSummary]);

  const markUnread = useCallback(async (notificationId: number) => {
    const current = feedRef.current.find(item => item.id === notificationId);
    if (current && !current.is_read) return;
    const isLatest = beginItemOp(notificationId);
    setFeed(prev => setReadFlag(prev, notificationId, false));
    if (current) nudgeUnread(1);
    broadcastRef.current?.postMessage({ type: "mark_unread", notificationId } satisfies NotificationsBroadcast);

    try {
      const updated = await apiFetch<NotificationFeedItem>(`/api/notifications/feed/${notificationId}/unread/`, {
        method: "POST",
        body: "{}",
      });
      if (isLatest()) setFeed(prev => prev.map(item => item.id === updated.id ? updated : item));
      await refreshSummary();
    } catch {
      await loadPanelData();
      await refreshSummary();
    }
  }, [beginItemOp, loadPanelData, nudgeUnread, refreshSummary]);

  const dismissNotification = useCallback(async (notificationId: number) => {
    const current = feedRef.current.find(item => item.id === notificationId);
    beginItemOp(notificationId);
    setFeed(prev => prev.filter(item => item.id !== notificationId));
    if (current && !current.is_read) nudgeUnread(-1);
    broadcastRef.current?.postMessage({ type: "dismiss", notificationId } satisfies NotificationsBroadcast);

    try {
      await apiFetch<void>(`/api/notifications/feed/${notificationId}/`, { method: "DELETE" });
      await refreshSummary();
    } catch {
      await loadPanelData();
      await refreshSummary();
    }
  }, [beginItemOp, loadPanelData, nudgeUnread, refreshSummary]);

  const markAllRead = useCallback(async () => {
    setFeed(prev => prev.map(item => item.is_read ? item : { ...item, is_read: true, read_at: new Date().toISOString() }));
    setSummary(prev => ({ ...prev, unread_notifications: 0 }));
    broadcastRef.current?.postMessage({ type: "mark_all_read" } satisfies NotificationsBroadcast);

    try {
      await apiFetch<{ updated: number }>("/api/notifications/feed/read-all/", {
        method: "POST",
        body: "{}",
      });
      await refreshSummary();
    } catch {
      await loadPanelData();
      await refreshSummary();
    }
  }, [loadPanelData, refreshSummary]);

  const clearFeed = useCallback(async () => {
    const previousFeed = feed;
    const previousSummary = summary;
    setFeed([]);
    setSummary(prev => ({ ...prev, unread_notifications: 0 }));
    broadcastRef.current?.postMessage({ type: "clear_feed" } satisfies NotificationsBroadcast);

    try {
      await apiFetch<{ deleted: number }>("/api/notifications/feed/clear/", {
        method: "POST",
        body: "{}",
      });
      await refreshSummary();
    } catch {
      setFeed(previousFeed);
      setSummary(previousSummary);
      // Rolled back locally, so also let siblings know so they re-sync.
      await loadPanelData();
      await refreshSummary();
    }
  }, [feed, loadPanelData, refreshSummary, summary]);

  const visibleAlertModuleCounts = useMemo(
    () => hasLoadedAlerts ? buildVisibleAlertModuleCounts(alerts, seenAlertKeys) : {},
    [alerts, hasLoadedAlerts, seenAlertKeys],
  );

  const getModuleCount = useCallback((module: string) => (
    hasLoadedAlerts ? visibleAlertModuleCounts[module]?.count ?? 0 : summary.modules?.[module]?.count ?? 0
  ), [hasLoadedAlerts, summary.modules, visibleAlertModuleCounts]);

  const markModuleAlertsViewed = useCallback((module: string) => {
    viewedModulesRef.current.add(module);
    setSeenAlertKeys(prev => {
      if (!hasLoadedAlerts) return prev;
      const activeSeenAlertKeys = getActiveSeenAlertKeys(prev, alerts);
      const nextSeenAlertKeys = getSeenAlertKeysAfterViewingModule(activeSeenAlertKeys, alerts, module);
      storeSeenAlertKeys(seenAlertKeysStorageKey, nextSeenAlertKeys);
      return nextSeenAlertKeys;
    });
  }, [alerts, hasLoadedAlerts, seenAlertKeysStorageKey]);

  const value = useMemo<NotificationsContextValue>(() => ({
    summary,
    alerts,
    feed,
    isSummaryLoading,
    isPanelLoading,
    isPanelRefreshing,
    feedReady,
    refreshSummary,
    loadPanelData,
    loadUnread,
    markRead,
    markUnread,
    dismissNotification,
    markAllRead,
    clearFeed,
    getModuleCount,
    markModuleAlertsViewed,
  }), [summary, alerts, feed, isSummaryLoading, isPanelLoading, isPanelRefreshing, feedReady, refreshSummary, loadPanelData, loadUnread, markRead, markUnread, dismissNotification, markAllRead, clearFeed, getModuleCount, markModuleAlertsViewed]);

  return <NotificationsContext.Provider value={value}>{children}</NotificationsContext.Provider>;
}

export function useNotifications() {
  const context = useContext(NotificationsContext);
  if (!context) throw new Error("useNotifications must be used inside <NotificationsProvider>");
  return context;
}
