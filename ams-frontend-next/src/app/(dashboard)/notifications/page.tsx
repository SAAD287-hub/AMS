"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Bell,
  ClipboardList,
  type LucideIcon,
  MailIcon,
  MailOpenIcon,
  ShieldAlert,
  XIcon,
} from "lucide-react";
import { Topbar } from "@/components/Topbar";
import { useNotifications, type NotificationAlertRecord, type NotificationFeedItem } from "@/contexts/NotificationsContext";
import {
  buildNotificationAlertDisplay,
  buildNotificationFeedDisplay,
  formatNotificationModuleLabel,
  getNotificationInitials,
  notificationToneClass,
} from "@/lib/notificationDisplay";
import { Button } from "@/components/ui/button";


type StatCardProps = {
  title: string;
  value: number | string;
  hint?: string;
  badge?: { label: string; tone: "neutral" | "warning" | "critical" | "ok" };
  icon: LucideIcon;
  iconTone: "neutral" | "warning" | "critical" | "ok";
};

function StatCard({ title, value, hint, badge, icon: Icon, iconTone }: StatCardProps) {
  return (
    <div className="notif-stat" data-tone={iconTone}>
      <div className="notif-stat-body">
        <div className="notif-stat-title">{title}</div>
        <div className="notif-stat-value">{value}</div>
        <div className="notif-stat-meta">
          {hint ? <span className="notif-stat-hint">{hint}</span> : null}
          {badge ? (
            <span className={`notif-stat-badge is-${badge.tone}`}>{badge.label}</span>
          ) : null}
        </div>
      </div>
      <div className="notif-stat-icon" aria-hidden="true">
        <Icon size={16} strokeWidth={2} />
      </div>
    </div>
  );
}

function NotificationAvatar({ label, severity, unread }: { label: string; severity: string; unread?: boolean }) {
  return (
    <span className={`tb-notify-avatar ${notificationToneClass(severity)}${unread ? " is-unread" : ""}`} aria-hidden="true">
      {getNotificationInitials(label, severity === "critical" ? "!" : "AM")}
    </span>
  );
}

function NotificationMeta({ parts }: { parts: string[] }) {
  return (
    <span className="tb-notify-meta">
      {parts.map((part, index) => (
        <span key={`${part}-${index}`}>
          {index > 0 ? <span aria-hidden="true"> - </span> : null}
          {part}
        </span>
      ))}
    </span>
  );
}

function NotificationAlertRow({ alert }: { alert: NotificationAlertRecord }) {
  const display = buildNotificationAlertDisplay(alert);

  return (
    <Link href={alert.href || "#"} className={`tb-notify-row ${notificationToneClass(alert.severity)}`}>
      <NotificationAvatar label={display.avatarLabel} severity={alert.severity} unread />
      <span className="tb-notify-copy">
        <span className="tb-notify-line">
          <strong>{display.headline}</strong>
        </span>
        <span className="tb-notify-preview">{display.preview}</span>
        <NotificationMeta parts={display.metaParts} />
      </span>
    </Link>
  );
}

function NotificationFeedRow({
  item,
  onOpen,
  onToggleRead,
  onRemove,
}: {
  item: NotificationFeedItem;
  onOpen: (item: NotificationFeedItem) => void;
  onToggleRead: (item: NotificationFeedItem) => void;
  onRemove: (item: NotificationFeedItem) => void;
}) {
  const display = buildNotificationFeedDisplay(item);
  const content = (
    <span className="tb-notify-copy">
      <span className="tb-notify-line">
        <strong>{display.headline}</strong>
        {!item.is_read ? <span className="tb-notify-unread-dot" aria-hidden="true" /> : null}
      </span>
      {display.preview ? <span className="tb-notify-preview">{display.preview}</span> : null}
      <NotificationMeta parts={display.metaParts} />
    </span>
  );

  return (
    <div className={`tb-notify-row has-dismiss has-row-actions ${notificationToneClass(item.severity)}${item.is_read ? " is-read" : " is-unread"}`}>
      <NotificationAvatar label={display.avatarLabel} severity={item.severity} unread={!item.is_read} />
      {item.href ? (
        <Link href={item.href} className="tb-notify-main" onClick={() => onOpen(item)}>{content}</Link>
      ) : (
        <button type="button" className="tb-notify-main" onClick={() => onOpen(item)}>{content}</button>
      )}
      <span className="tb-notify-row-actions">
        <Button
          variant="ghost"
          size="icon-xs"
          className="tb-notify-dismiss tb-notify-read-toggle"
          onClick={() => onToggleRead(item)}
          aria-label={item.is_read ? `Mark ${item.title} as unread` : `Mark ${item.title} as read`}
          title={item.is_read ? "Mark as unread" : "Mark as read"}
        >
          {item.is_read ? <MailIcon aria-hidden="true" /> : <MailOpenIcon aria-hidden="true" />}
        </Button>
        <Button
          variant="ghost"
          size="icon-xs"
          className="tb-notify-dismiss"
          onClick={() => onRemove(item)}
          aria-label={`Remove ${item.title}`}
          title="Remove"
        >
          <XIcon aria-hidden="true" />
        </Button>
      </span>
    </div>
  );
}

export default function NotificationsPage() {
  const { summary, alerts, feed, isPanelLoading, isPanelRefreshing, loadPanelData, loadUnread, refreshSummary, markRead, markUnread, dismissNotification, markAllRead, clearFeed } = useNotifications();
  const [feedFilter, setFeedFilter] = useState<"all" | "unread">("all");
  useEffect(() => {
    if (feedFilter === "unread") void loadUnread();
  }, [feedFilter, loadUnread]);
  const visibleFeed = useMemo(
    () => (feedFilter === "unread" ? feed.filter(item => !item.is_read) : feed),
    [feed, feedFilter],
  );

  useEffect(() => {
    void loadPanelData();
    void refreshSummary();
  }, [loadPanelData, refreshSummary]);

  const criticalAlertCount = Object.values(summary.modules ?? {}).reduce((total, moduleSummary) => total + (moduleSummary.critical ?? 0), 0);
  const topModule = useMemo(() => {
    const entries = Object.entries(summary.modules ?? {});
    if (entries.length === 0) return null;
    const sorted = [...entries].sort((a, b) => (b[1]?.count ?? 0) - (a[1]?.count ?? 0));
    const [moduleKey, moduleSummary] = sorted[0];
    if (!moduleSummary || (moduleSummary.count ?? 0) === 0) return null;
    return {
      key: moduleKey,
      label: formatNotificationModuleLabel(moduleKey),
      count: moduleSummary.count,
      critical: moduleSummary.critical ?? 0,
    };
  }, [summary.modules]);

  const handleRefresh = () => {
    void loadPanelData();
    void refreshSummary();
  };

  const handleOpenNotification = (item: NotificationFeedItem) => {
    if (!item.is_read) {
      void markRead(item.id);
    }
  };

  const handleToggleRead = (item: NotificationFeedItem) => {
    void (item.is_read ? markUnread(item.id) : markRead(item.id));
  };

  return (
    <div>
      <Topbar breadcrumb={["Operations", "Notifications"]} />
      <div className="page">
        <div className="page-head">
          <div className="page-title-group">
            <h1>Notifications & alerts</h1>
          </div>
        </div>

        <div className="notif-stat-grid">
          <StatCard
            title="Needs action"
            value={summary.open_alerts}
            badge={summary.open_alerts > 0
              ? { label: `${summary.open_alerts} open`, tone: "warning" }
              : { label: "All clear", tone: "ok" }}
            icon={ShieldAlert}
            iconTone={summary.open_alerts > 0 ? "warning" : "ok"}
          />
          <StatCard
            title="Critical"
            value={criticalAlertCount}
            badge={criticalAlertCount > 0
              ? { label: "Review now", tone: "critical" }
              : { label: "None", tone: "ok" }}
            icon={AlertTriangle}
            iconTone={criticalAlertCount > 0 ? "critical" : "ok"}
          />
          <StatCard
            title="Unread updates"
            value={summary.unread_notifications}
            badge={summary.unread_notifications > 0
              ? { label: `${summary.unread_notifications} new`, tone: "neutral" }
              : { label: "Caught up", tone: "ok" }}
            icon={Bell}
            iconTone="neutral"
          />
          <StatCard
            title={topModule ? topModule.label : "Top module"}
            value={topModule ? topModule.count : 0}
            hint={topModule ? "Most alerts in this module" : "No module breakdowns yet"}
            badge={topModule && topModule.critical > 0
              ? { label: `${topModule.critical} critical`, tone: "critical" }
              : topModule
                ? { label: "Open", tone: "warning" }
                : undefined}
            icon={ClipboardList}
            iconTone={topModule && topModule.critical > 0 ? "critical" : topModule ? "warning" : "neutral"}
          />
        </div>

        <div className="notifications-page-stack">
          <section className="table-card">
            <div className="table-card-head notifications-section-head">
              <div className="table-card-head-left">
                <div>
                  <div className="notifications-section-title">Needs action</div>
                </div>
              </div>
              <Button type="button" variant="ghost" size="xs" onClick={handleRefresh} disabled={isPanelLoading || isPanelRefreshing}>
                {isPanelRefreshing ? "Refreshing..." : "Refresh"}
              </Button>
            </div>
            <div className="notifications-section-body">
              {isPanelLoading ? (
                <div className="tb-notify-empty">Loading alerts...</div>
              ) : alerts.length > 0 ? (
                <div className="tb-notify-list">
                  {alerts.map(alert => (
                    <NotificationAlertRow key={alert.key} alert={alert} />
                  ))}
                </div>
              ) : (
                <div className="tb-notify-empty">No alerts need action right now.</div>
              )}
            </div>
          </section>

          <section className="table-card">
            <div className="table-card-head notifications-section-head">
              <div className="table-card-head-left">
                <div>
                  <div className="notifications-section-title">Notification feed</div>
                </div>
              </div>
              <div className="notifications-section-actions">
                <div className="seg" role="tablist" aria-label="Show">
                  {(["all", "unread"] as const).map(option => (
                    <button
                      key={option}
                      type="button"
                      role="tab"
                      aria-selected={feedFilter === option}
                      className={"seg-btn" + (feedFilter === option ? " active" : "")}
                      onClick={() => setFeedFilter(option)}
                    >
                      {option === "all" ? "All" : `Unread${summary.unread_notifications > 0 ? ` (${summary.unread_notifications})` : ""}`}
                    </button>
                  ))}
                </div>
                <Button type="button" variant="ghost" size="xs" onClick={() => void markAllRead()} disabled={summary.unread_notifications === 0}>
                  Mark all read
                </Button>
                <Button type="button" variant="ghost" size="xs" onClick={() => void clearFeed()} disabled={feed.length === 0}>
                  Clear updates
                </Button>
              </div>
            </div>
            <div className="notifications-section-body">
              {isPanelLoading && feed.length === 0 ? (
                <div className="tb-notify-empty">Loading notifications...</div>
              ) : visibleFeed.length > 0 ? (
                <div className="tb-notify-list">
                  {visibleFeed.map(item => (
                    <NotificationFeedRow
                      key={item.id}
                      item={item}
                      onOpen={handleOpenNotification}
                      onToggleRead={handleToggleRead}
                      onRemove={item => void dismissNotification(item.id)}
                    />
                  ))}
                </div>
              ) : (
                <div className="tb-notify-empty">
                  {feedFilter === "unread" && feed.length > 0 ? "You're all caught up." : "No notification updates are stored right now."}
                </div>
              )}
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
