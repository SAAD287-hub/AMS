import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { NotificationsProvider, useNotifications, type NotificationFeedItem } from './NotificationsContext';
import { apiFetch } from '@/lib/api';

vi.mock('@/contexts/AuthContext', () => ({ useAuth: () => ({ user: { id: 87 } }) }));
vi.mock('@/lib/api', () => ({ apiFetch: vi.fn() }));

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('BroadcastChannel', undefined);
  localStorage.clear();
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
});
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); vi.resetAllMocks(); });

function item(id: number, overrides: Partial<NotificationFeedItem> = {}): NotificationFeedItem {
  return {
    id, event_id: id, module: 'inventory', kind: 'test', severity: 'info', title: `N${id}`, message: '',
    href: '', entity_type: '', entity_id: null, actor_id: null, actor_name: null, metadata: {},
    created_at: '2026-12-01T10:00:00Z', is_read: false, read_at: null, ...overrides,
  };
}

type Ctx = ReturnType<typeof useNotifications>;

async function mount() {
  const host = document.createElement('div');
  const root = createRoot(host);
  const ref: { current: Ctx | null } = { current: null };
  function Probe() {
    const ctx = useNotifications();
    ref.current = ctx;
    return <span>{ctx.summary.unread_notifications}|{ctx.feedReady ? 'ready' : 'loading'}|{ctx.feed.map(i => `${i.id}${i.is_read ? 'r' : 'u'}`).join(',')}</span>;
  }
  await act(async () => root.render(<NotificationsProvider><Probe /></NotificationsProvider>));
  return { host, root, ctx: () => ref.current as Ctx };
}

/** Route mocked calls by path so request order does not matter. */
function serve(routes: Record<string, (path: string, init?: RequestInit) => unknown>) {
  vi.mocked(apiFetch).mockImplementation(async (path: string, init?: RequestInit) => {
    const key = Object.keys(routes).find(prefix => path.startsWith(prefix));
    if (!key) throw new Error(`unexpected ${path}`);
    return routes[key](path, init) as never;
  });
}

it('polls one request per cycle while nothing new arrives', async () => {
  vi.mocked(apiFetch).mockResolvedValue({
    unread_notifications: 2, open_alerts: 1, modules: { inventory: { count: 1, critical: 0 } },
    alerts: [{ key: 'alert-1', module: 'inventory', severity: 'warning', title: 'Low stock', message: '', href: '/items', count: 1 }],
  });
  const { host, root } = await mount();
  try {
    expect(host.textContent).toBe('2|ready|');
    expect(apiFetch).toHaveBeenCalledTimes(1);
    await act(async () => vi.advanceTimersByTimeAsync(15_000));
    expect(apiFetch).toHaveBeenCalledTimes(2);
    for (const [path] of vi.mocked(apiFetch).mock.calls) expect(path).toBe('/api/notifications/summary/');
  } finally { await act(async () => root.unmount()); }
});

it('loads the feed in the background and then fetches only new arrivals', async () => {
  let latest = 5;
  const feedPaths: string[] = [];
  serve({
    '/api/notifications/summary/': () => ({ unread_notifications: latest === 5 ? 1 : 2, latest_notification_id: latest, open_alerts: 0, modules: {}, alerts: [] }),
    '/api/notifications/feed/': path => {
      feedPaths.push(path);
      return path.includes('since=') ? [item(7)] : [item(5), item(4, { is_read: true })];
    },
  });
  const { host, root } = await mount();
  try {
    expect(host.textContent).toBe('1|ready|5u,4r');
    expect(feedPaths).toEqual(['/api/notifications/feed/?page_size=50']);

    // nothing newer: no feed request
    await act(async () => vi.advanceTimersByTimeAsync(15_000));
    expect(feedPaths).toHaveLength(1);

    latest = 7;
    await act(async () => vi.advanceTimersByTimeAsync(15_000));
    // re-reads a window below the newest id held, to catch late commits
    expect(feedPaths[1]).toBe('/api/notifications/feed/?page_size=200&since=-1');
    expect(host.textContent).toBe('2|ready|7u,5u,4r');
  } finally { await act(async () => root.unmount()); }
});

it('refetches when the unread count grows without a higher latest id (late commit)', async () => {
  let unread = 1;
  const feedPaths: string[] = [];
  serve({
    '/api/notifications/summary/': () => ({ unread_notifications: unread, latest_notification_id: 300, open_alerts: 0, modules: {}, alerts: [] }),
    '/api/notifications/feed/': path => {
      feedPaths.push(path);
      return path.includes('since=') ? [item(299)] : [item(300)];
    },
  });
  const { host, root } = await mount();
  try {
    expect(host.textContent).toBe('1|ready|300u');
    unread = 2; // id 299 committed after 300
    await act(async () => vi.advanceTimersByTimeAsync(15_000));
    expect(feedPaths[1]).toBe('/api/notifications/feed/?page_size=200&since=200');
    expect(host.textContent).toBe('2|ready|300u,299u');
  } finally { await act(async () => root.unmount()); }
});

it('a slow first page never truncates a fuller panel snapshot that landed first', async () => {
  let releaseFirstPage: (rows: NotificationFeedItem[]) => void = () => {};
  const bigPage = Array.from({ length: 120 }, (_, i) => item(200 - i));
  serve({
    '/api/notifications/summary/': () => ({ unread_notifications: 0, latest_notification_id: 200, open_alerts: 0, modules: {}, alerts: [] }),
    '/api/notifications/alerts/': () => [],
    '/api/notifications/feed/?page_size=50': () => new Promise(resolve => { releaseFirstPage = resolve as typeof releaseFirstPage; }),
    '/api/notifications/feed/?page_size=200': () => bigPage,
  });
  const { host, root, ctx } = await mount();
  try {
    await act(async () => { await ctx().loadPanelData(); });
    expect(ctx().feed).toHaveLength(120);
    await act(async () => { releaseFirstPage(bigPage.slice(0, 50)); });
    expect(ctx().feed).toHaveLength(120);
    expect(host.textContent?.startsWith('0|ready|200u')).toBe(true);
  } finally { await act(async () => root.unmount()); }
});

it('keeps an item synced while an older full snapshot was in flight', async () => {
  let latest = 100;
  let releaseSnapshot: (rows: NotificationFeedItem[]) => void = () => {};
  serve({
    '/api/notifications/summary/': () => ({ unread_notifications: 0, latest_notification_id: latest, open_alerts: 0, modules: {}, alerts: [] }),
    '/api/notifications/alerts/': () => [],
    '/api/notifications/feed/?page_size=50': () => [item(100)],
    '/api/notifications/feed/?page_size=200&since': () => [item(101)],
    '/api/notifications/feed/?page_size=200': () => new Promise(resolve => { releaseSnapshot = resolve as typeof releaseSnapshot; }),
  });
  const { root, ctx } = await mount();
  try {
    let snapshotDone: Promise<void> = Promise.resolve();
    await act(async () => { snapshotDone = ctx().loadPanelData(); });
    latest = 101;
    await act(async () => vi.advanceTimersByTimeAsync(15_000));
    expect(ctx().feed.map(i => i.id)).toEqual([101, 100]);
    await act(async () => { releaseSnapshot([item(100)]); await snapshotDone; });
    expect(ctx().feed.map(i => i.id)).toEqual([101, 100]);
  } finally { await act(async () => root.unmount()); }
});

it('loads every unread item on demand', async () => {
  serve({
    '/api/notifications/summary/': () => ({ unread_notifications: 2, latest_notification_id: 500, open_alerts: 0, modules: {}, alerts: [] }),
    '/api/notifications/feed/?unread=1': () => [item(500), item(3)],
    '/api/notifications/feed/': () => [item(500)],
  });
  const { host, root, ctx } = await mount();
  try {
    await act(async () => { await ctx().loadUnread(); });
    expect(host.textContent).toBe('2|ready|500u,3u');
  } finally { await act(async () => root.unmount()); }
});

it('keeps polling while the tab is hidden, at a slower pace', async () => {
  vi.mocked(apiFetch).mockResolvedValue({ unread_notifications: 0, open_alerts: 0, modules: {}, alerts: [] });
  const { root } = await mount();
  try {
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
    await act(async () => vi.advanceTimersByTimeAsync(30_000));
    expect(apiFetch).toHaveBeenCalledTimes(1);
    await act(async () => vi.advanceTimersByTimeAsync(15_000));
    expect(apiFetch).toHaveBeenCalledTimes(2);
  } finally { await act(async () => root.unmount()); }
});

it('counts an item down only once, and back up when marked unread', async () => {
  let unread = 1;
  serve({
    '/api/notifications/summary/': () => ({ unread_notifications: unread, latest_notification_id: 3, open_alerts: 0, modules: {}, alerts: [] }),
    '/api/notifications/feed/3/read/': () => { unread = 0; return item(3, { is_read: true, read_at: 'x' }); },
    '/api/notifications/feed/3/unread/': () => { unread = 1; return item(3); },
    '/api/notifications/feed/': () => [item(3)],
  });
  const { host, root, ctx } = await mount();
  try {
    expect(host.textContent).toBe('1|ready|3u');
    await act(async () => { await ctx().markRead(3); });
    expect(host.textContent).toBe('0|ready|3r');
    // already read: a second call is a no-op, never negative
    await act(async () => { await ctx().markRead(3); });
    expect(host.textContent).toBe('0|ready|3r');
    expect(vi.mocked(apiFetch).mock.calls.filter(([p]) => p === '/api/notifications/feed/3/read/')).toHaveLength(1);

    await act(async () => { await ctx().markUnread(3); });
    expect(host.textContent).toBe('1|ready|3u');
  } finally { await act(async () => root.unmount()); }
});

it('removes a dismissed notification for good', async () => {
  let deleted = false;
  serve({
    '/api/notifications/summary/': () => ({ unread_notifications: deleted ? 0 : 1, latest_notification_id: 9, open_alerts: 0, modules: {}, alerts: [] }),
    '/api/notifications/feed/9/': (_path, init) => { expect(init?.method).toBe('DELETE'); deleted = true; return undefined; },
    '/api/notifications/feed/': () => [item(9)],
  });
  const { host, root, ctx } = await mount();
  try {
    await act(async () => { await ctx().dismissNotification(9); });
    expect(deleted).toBe(true);
    expect(host.textContent).toBe('0|ready|');
  } finally { await act(async () => root.unmount()); }
});
