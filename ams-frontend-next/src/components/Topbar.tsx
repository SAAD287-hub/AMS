"use client";

import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { createPortal } from "react-dom";
import { BellIcon, BellRingIcon, MailIcon, MailOpenIcon, XIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ThemeToggle } from "@/components/ThemeToggle";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useAuth, type AuthUser } from "@/contexts/AuthContext";
import { useNotifications, type NotificationAlertRecord, type NotificationFeedItem } from "@/contexts/NotificationsContext";
import { API_BASE, apiFetch, friendlyMessage } from "@/lib/api";
import { useObjectUrl } from '@/lib/useObjectUrl';
import {
  buildNotificationAlertDisplay,
  buildNotificationFeedDisplay,
  getNotificationInitials,
  notificationToneClass,
} from "@/lib/notificationDisplay";
import {
  notificationPreferencesKey,
  readNotificationPreferences,
  writeNotificationPreferences,
  type NotificationPreferences,
} from "@/lib/notificationPreferences";
import {
  desktopPermission,
  requestDesktopPermission,
  type DesktopPermission,
} from "@/lib/desktopNotifications";
import { playNotificationSound } from "@/lib/notificationSound";

interface TopbarProps {
  breadcrumb: string[];
}

type NotificationPanelTab = "all" | "unread" | "action";

type ProfileSettingsPreferences = NotificationPreferences;

function mediaUrl(value: string | null | undefined) {
  if (!value) return null;
  return /^(https?:|blob:|data:)/.test(value) ? value : `${API_BASE}${value}`;
}

const readProfilePreferences = readNotificationPreferences;
const writeProfilePreferences = writeNotificationPreferences;

function ToggleRow({
  title,
  checked,
  onChange,
  disabled,
  note,
}: {
  title: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
  note?: string | null;
}) {
  return (
    <label className={`profile-toggle-row${disabled ? " is-disabled" : ""}`}>
      <span>
        <span className="profile-toggle-title">{title}</span>
        {note ? <span className="profile-toggle-note">{note}</span> : null}
      </span>
      <Switch aria-label={title} checked={checked} onCheckedChange={onChange} disabled={disabled} />
    </label>
  );
}

function desktopPermissionNote(permission: DesktopPermission) {
  if (permission === "unsupported") return "This browser does not support desktop notifications.";
  if (permission === "denied") return "Blocked in the browser. Allow notifications for this site in the address bar to turn them on.";
  return null;
}

type ProfileSettingsResult = {
  user: AuthUser;
  preferences: ProfileSettingsPreferences;
};

function UserAvatar({ src, initials, className }: { src?: string | null; initials: string; className: string }) {
  const href = mediaUrl(src);
  return (
    <div className={className}>
      {href ? <img src={href} alt="" /> : initials}
    </div>
  );
}

function ChangePasswordModal({
  open,
  userId,
  onClose,
}: {
  open: boolean;
  userId: number | null;
  onClose: () => void;
}) {
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setCurrentPassword("");
    setNewPassword("");
    setConfirmPassword("");
    setSubmitting(false);
    setError(null);
  }, [open]);

  if (!open) return null;

  const submit = async () => {
    if (!userId || submitting) return;
    if (!currentPassword.trim()) {
      setError("Enter your current password.");
      return;
    }
    if (!newPassword.trim()) {
      setError("Enter a new password.");
      return;
    }
    if (newPassword !== confirmPassword) {
      setError("New password and confirmation do not match.");
      return;
    }

    setSubmitting(true);
    setError(null);
    try {
      await apiFetch<AuthUser>(`/api/users/management/${userId}/`, {
        method: "PATCH",
        body: JSON.stringify({
          current_password: currentPassword,
          password: newPassword,
        }),
      });
      onClose();
    } catch (err) {
      setError(friendlyMessage(err instanceof Error ? err.message : "Failed to change password."));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="profile-password-layer" role="presentation">
      <div className="modal profile-password-modal" role="dialog" aria-modal="true" aria-labelledby="profile-password-title">
        <header className="modal-head">
          <div>
            <h2 id="profile-password-title">Change password</h2>
          </div>
          <button type="button" className="modal-close" onClick={onClose} aria-label="Close change password">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
              <path d="M6 6l12 12M6 18L18 6" />
            </svg>
          </button>
        </header>
        <form
          onSubmit={event => {
            event.preventDefault();
            void submit();
          }}
        >
          <div className="modal-body profile-password-body">
            <div className="field">
              <label className="field-label" htmlFor="topbar-current-password">Current password</label>
              <input id="topbar-current-password" type="password" value={currentPassword} onChange={event => setCurrentPassword(event.target.value)} autoComplete="current-password" />
            </div>
            <div className="field">
              <label className="field-label" htmlFor="topbar-new-password">New password</label>
              <input id="topbar-new-password" type="password" value={newPassword} onChange={event => setNewPassword(event.target.value)} autoComplete="new-password" />
            </div>
            <div className="field">
              <label className="field-label" htmlFor="topbar-confirm-new-password">Confirm new password</label>
              <input id="topbar-confirm-new-password" type="password" value={confirmPassword} onChange={event => setConfirmPassword(event.target.value)} autoComplete="new-password" />
            </div>
          </div>
          <footer className="modal-foot">
            <div className="modal-foot-meta mono">{error ? <span className="foot-err">{error}</span> : null}</div>
            <div className="modal-foot-actions">
              <button type="button" className="btn btn-md" onClick={onClose} disabled={submitting}>Cancel</button>
              <button type="submit" className="btn btn-md btn-primary" disabled={submitting}>{submitting ? "Saving..." : "Change password"}</button>
            </div>
          </footer>
        </form>
      </div>
    </div>
  );
}

function ProfileSettingsModal({
  open,
  displayName,
  displayRole,
  initials,
  username,
  userId,
  avatarUrl,
  firstName,
  lastName,
  chatbotEnabled,
  canEnableChatbot,
  preferences,
  onClose,
  onSave,
}: {
  open: boolean;
  displayName: string;
  displayRole: string;
  initials: string;
  username: string;
  userId: number | null;
  avatarUrl?: string | null;
  firstName: string;
  lastName: string;
  chatbotEnabled: boolean;
  /** Only an administrator may switch the assistant on (audit M-23). */
  canEnableChatbot: boolean;
  preferences: ProfileSettingsPreferences;
  onClose: () => void;
  onSave: (result: ProfileSettingsResult) => void;
}) {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [notificationsEnabled, setNotificationsEnabled] = useState(preferences.notificationsEnabled);
  const [soundEnabled, setSoundEnabled] = useState(preferences.soundEnabled);
  const [desktopEnabled, setDesktopEnabled] = useState(preferences.desktopEnabled);
  const [permission, setPermission] = useState<DesktopPermission>("default");
  const [draftChatbotEnabled, setDraftChatbotEnabled] = useState(chatbotEnabled);
  const [draftFirstName, setDraftFirstName] = useState(firstName);
  const [draftLastName, setDraftLastName] = useState(lastName);
  const [passwordModalOpen, setPasswordModalOpen] = useState(false);
  const [avatarFile, setAvatarFile] = useState<File | null>(null);
  const avatarPreview = useObjectUrl(open ? avatarFile : null);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setNotificationsEnabled(preferences.notificationsEnabled);
    setSoundEnabled(preferences.soundEnabled);
    setDesktopEnabled(preferences.desktopEnabled);
    setPermission(desktopPermission());
    setDraftChatbotEnabled(chatbotEnabled);
    setDraftFirstName(firstName);
    setDraftLastName(lastName);
    setPasswordModalOpen(false);
    setAvatarFile(null);
    setSubmitError(null);
  }, [chatbotEnabled, firstName, lastName, open, preferences]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose, open]);

  if (!open || typeof document === "undefined") return null;

  const selectedAvatarUrl = avatarPreview ?? avatarUrl;
  const canSave = !submitting && Boolean(userId);

  const submit = async () => {
    if (!userId || !canSave) return;
    setSubmitting(true);
    setSubmitError(null);
    try {
      const formData = new FormData();
      formData.set("first_name", draftFirstName.trim());
      formData.set("last_name", draftLastName.trim());
      formData.set("ai_enabled", String(draftChatbotEnabled));
      if (avatarFile) formData.set("avatar", avatarFile);
      const saved = await apiFetch<AuthUser>(`/api/users/management/${userId}/`, {
        method: "PATCH",
        body: formData,
      });
      onSave({ user: saved, preferences: { notificationsEnabled, soundEnabled, desktopEnabled } });
    } catch (err) {
      setSubmitError(friendlyMessage(err instanceof Error ? err.message : "Failed to save profile settings."));
    } finally {
      setSubmitting(false);
    }
  };

  return createPortal((
    <div className="modal-backdrop profile-settings-backdrop" role="presentation" onMouseDown={event => {
      if (event.target === event.currentTarget) onClose();
    }}>
      <ChangePasswordModal
        open={passwordModalOpen}
        userId={userId}
        onClose={() => setPasswordModalOpen(false)}
      />
      <div className="modal modal-lg profile-settings-modal" role="dialog" aria-modal="true" aria-labelledby="profile-settings-title">
        <header className="modal-head">
          <div>
            <h2 id="profile-settings-title">Profile settings</h2>
          </div>
          <button type="button" className="modal-close" onClick={onClose} aria-label="Close profile settings">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
              <path d="M6 6l12 12M6 18L18 6" />
            </svg>
          </button>
        </header>

        <form
          onSubmit={event => {
            event.preventDefault();
            void submit();
          }}
        >
          <div className="modal-body profile-settings-body">
            <aside className="profile-settings-card">
              <UserAvatar src={selectedAvatarUrl} initials={initials} className="profile-settings-avatar" />
              <div className="profile-settings-name">{displayName}</div>
              <div className="profile-settings-role">{displayRole}</div>
              <div className="profile-settings-meta mono">@{username}</div>
              <input
                ref={fileInputRef}
                type="file"
                accept="image/png,image/jpeg,image/webp,image/gif"
                className="sr-only"
                onChange={event => {
                  const file = event.target.files?.[0] ?? null;
                  setAvatarFile(file);
                }}
              />
              <button type="button" className="btn btn-sm btn-ghost profile-avatar-action" onClick={() => fileInputRef.current?.click()}>
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
                  <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                  <path d="M17 8l-5-5-5 5" />
                  <path d="M12 3v12" />
                </svg>
                Update avatar
              </button>
              <div className="profile-settings-note">PNG, JPG, WebP, or GIF.</div>
            </aside>

            <div className="profile-settings-main">
              <section className="form-section profile-settings-section">
                <header className="form-section-head">
                  <div className="form-section-n mono">01</div>
                  <div>
                    <h3>Personal details</h3>
                  </div>
                </header>
                <div className="form-section-body">
                  <div className="form-grid cols-2">
                    <div className="field">
                      <label className="field-label" htmlFor="topbar-first-name">First name</label>
                      <input id="topbar-first-name" value={draftFirstName} onChange={event => setDraftFirstName(event.target.value)} autoComplete="given-name" />
                    </div>
                    <div className="field">
                      <label className="field-label" htmlFor="topbar-last-name">Last name</label>
                      <input id="topbar-last-name" value={draftLastName} onChange={event => setDraftLastName(event.target.value)} autoComplete="family-name" />
                    </div>
                    <div className="field profile-password-action-field">
                      <div className="field-label">Password</div>
                      <button type="button" className="btn btn-sm" onClick={() => setPasswordModalOpen(true)}>
                        Change password
                      </button>
                    </div>
                  </div>
                </div>
              </section>

              <section className="form-section profile-settings-section">
                <header className="form-section-head">
                  <div className="form-section-n mono">02</div>
                  <div>
                    <h3>Preferences</h3>
                  </div>
                </header>
                <div className="form-section-body">
                  <ToggleRow
                    title="Enable notifications"
                    checked={notificationsEnabled}
                    onChange={setNotificationsEnabled}
                  />
                  <ToggleRow
                    title="Notification sound"
                    checked={notificationsEnabled && soundEnabled}
                    disabled={!notificationsEnabled}
                    onChange={checked => {
                      setSoundEnabled(checked);
                      // Let the user hear what they are switching on.
                      if (checked) playNotificationSound("info");
                    }}
                  />
                  <ToggleRow
                    title="Desktop notifications"
                    note={notificationsEnabled ? desktopPermissionNote(permission) : null}
                    checked={notificationsEnabled && desktopEnabled && permission === "granted"}
                    disabled={!notificationsEnabled || permission === "unsupported" || permission === "denied"}
                    onChange={checked => {
                      if (!checked) {
                        setDesktopEnabled(false);
                        return;
                      }
                      setDesktopEnabled(true);
                      if (permission !== "granted") {
                        void requestDesktopPermission().then(setPermission);
                      }
                    }}
                  />
                  <ToggleRow
                    title="Enable chatbot"
                    checked={draftChatbotEnabled}
                    onChange={setDraftChatbotEnabled}
                    disabled={!chatbotEnabled && !canEnableChatbot}
                    note={!chatbotEnabled && !canEnableChatbot ? "An administrator enables the chatbot." : null}
                  />
                </div>
              </section>
            </div>
          </div>

          <footer className="modal-foot">
            <div className="modal-foot-meta mono">
              {submitError ? <span className="foot-err">{submitError}</span> : null}
            </div>
            <div className="modal-foot-actions">
              <button type="button" className="btn btn-md" onClick={onClose} disabled={submitting}>
                Close
              </button>
              <button type="submit" className="btn btn-md btn-primary" disabled={!canSave}>
                {submitting ? "Saving..." : "Save settings"}
              </button>
            </div>
          </footer>
        </form>
      </div>
    </div>
  ), document.body);
}

function NotificationAvatar({
  label,
  severity,
  unread,
}: {
  label: string | null | undefined;
  severity: string;
  unread?: boolean;
}) {
  return (
    <span className={`tb-notify-avatar ${notificationToneClass(severity)}${unread ? " is-unread" : ""}`} aria-hidden="true">
      {getNotificationInitials(label, severity === "critical" ? "!" : "AM")}
    </span>
  );
}

function DismissButton({ label, onDismiss }: { label: string; onDismiss: () => void }) {
  return (
    <Button variant="ghost" size="icon-xs" className="tb-notify-dismiss" onClick={onDismiss} aria-label={label} title={label}>
      <XIcon aria-hidden="true" />
    </Button>
  );
}

function NotificationAlertRow({
  alert,
  onNavigate,
  onDismiss,
}: {
  alert: NotificationAlertRecord;
  onNavigate: () => void;
  onDismiss: () => void;
}) {
  const display = buildNotificationAlertDisplay(alert);

  return (
    <div className={`tb-notify-row has-dismiss is-alert ${notificationToneClass(alert.severity)}`}>
      <NotificationAvatar label={display.avatarLabel} severity={alert.severity} unread />
      <Link href={alert.href || "/notifications"} className="tb-notify-main" onClick={onNavigate}>
        <span className="tb-notify-copy">
          <span className="tb-notify-line">
            <strong>{display.headline}</strong>
          </span>
          <span className="tb-notify-preview">{display.preview}</span>
          <span className="tb-notify-meta">
            {display.metaParts.map((part, index) => (
              <span key={`${part}-${index}`}>
                {index > 0 ? <span aria-hidden="true"> - </span> : null}
                {part}
              </span>
            ))}
          </span>
        </span>
      </Link>
      <DismissButton label={`Dismiss ${alert.title}`} onDismiss={onDismiss} />
    </div>
  );
}

function ReadToggleButton({ item, onToggleRead }: { item: NotificationFeedItem; onToggleRead: (item: NotificationFeedItem) => void }) {
  const label = item.is_read ? `Mark ${item.title} as unread` : `Mark ${item.title} as read`;
  return (
    <Button
      variant="ghost"
      size="icon-xs"
      className="tb-notify-dismiss tb-notify-read-toggle"
      onClick={() => onToggleRead(item)}
      aria-label={label}
      title={item.is_read ? "Mark as unread" : "Mark as read"}
    >
      {item.is_read ? <MailIcon aria-hidden="true" /> : <MailOpenIcon aria-hidden="true" />}
    </Button>
  );
}

function NotificationFeedRow({
  item,
  onNavigate,
  onDismiss,
  onToggleRead,
}: {
  item: NotificationFeedItem;
  onNavigate: (item: NotificationFeedItem) => void;
  onDismiss: (item: NotificationFeedItem) => void;
  onToggleRead: (item: NotificationFeedItem) => void;
}) {
  const display = buildNotificationFeedDisplay(item);
  const rowClassName = `tb-notify-row has-dismiss has-row-actions ${notificationToneClass(item.severity)}${item.is_read ? " is-read" : " is-unread"}`;
  const actions = (
    <span className="tb-notify-row-actions">
      <ReadToggleButton item={item} onToggleRead={onToggleRead} />
      <DismissButton label={`Remove ${item.title}`} onDismiss={() => onDismiss(item)} />
    </span>
  );
  const content = (
    <span className="tb-notify-copy">
      <span className="tb-notify-line">
        <strong>{display.headline}</strong>
        {!item.is_read ? <span className="tb-notify-unread-dot" aria-hidden="true" /> : null}
      </span>
      {display.preview ? <span className="tb-notify-preview">{display.preview}</span> : null}
      <span className="tb-notify-meta">
        {display.metaParts.map((part, index) => (
          <span key={`${part}-${index}`}>
            {index > 0 ? <span aria-hidden="true"> - </span> : null}
            {part}
          </span>
        ))}
      </span>
    </span>
  );

  if (item.href) {
    return (
      <div className={rowClassName}>
        <NotificationAvatar label={display.avatarLabel} severity={item.severity} unread={!item.is_read} />
        <Link href={item.href} className="tb-notify-main" onClick={() => onNavigate(item)}>
          {content}
        </Link>
        {actions}
      </div>
    );
  }

  return (
    <div className={rowClassName}>
      <NotificationAvatar label={display.avatarLabel} severity={item.severity} unread={!item.is_read} />
      <button type="button" className="tb-notify-main" onClick={() => onNavigate(item)}>
        {content}
      </button>
      {actions}
    </div>
  );
}

const PANEL_POLL_MS = 15_000;

export function Topbar({ breadcrumb }: TopbarProps) {
  const router = useRouter();
  const { user, logout, updateUser, can } = useAuth();
  const canEnableChatbot = can("edit_user_accounts");
  const { summary, alerts, feed, isPanelLoading, loadPanelData, loadUnread, markRead, markUnread, dismissNotification, markAllRead, clearFeed } = useNotifications();
  const [panelOpen, setPanelOpen] = useState(false);
  const [profileOpen, setProfileOpen] = useState(false);
  const [accountMenuOpen, setAccountMenuOpen] = useState(false);
  const [activeTab, setActiveTab] = useState<NotificationPanelTab>("all");
  const [dismissedPanelAlertKeys, setDismissedPanelAlertKeys] = useState<Set<string>>(new Set());
  const [permission, setPermission] = useState<DesktopPermission>("default");
  const panelRef = useRef<HTMLDivElement | null>(null);
  const accountRef = useRef<HTMLDivElement | null>(null);
  const preferencesStorageKey = notificationPreferencesKey(user?.id);
  const [profilePreferences, setProfilePreferences] = useState<ProfileSettingsPreferences>(() => readProfilePreferences(preferencesStorageKey));

  const { initials, displayName, displayRole } = useMemo(() => {
    const rawName = [user?.first_name, user?.last_name].filter(Boolean).join(" ").trim();
    const name = rawName || user?.username || "Unknown User";
    const computedInitials = name
      .split(/\s+/)
      .filter(Boolean)
      .map(part => part[0])
      .slice(0, 2)
      .join("")
      .toUpperCase() || "UU";

    const role = user?.is_superuser
      ? "Superuser"
      : user?.groups_display?.[0]
        ? user.groups_display[0]
        : user?.is_staff
          ? "Staff"
          : "Authenticated User";

    return {
      initials: computedInitials,
      displayName: name,
      displayRole: role,
    };
  }, [user]);

  useEffect(() => {
    setProfilePreferences(readProfilePreferences(preferencesStorageKey));
  }, [preferencesStorageKey]);

  useEffect(() => {
    // Keep in step with changes made from the toast host or another tab.
    const reload = () => setProfilePreferences(readProfilePreferences(preferencesStorageKey));
    const onStorage = (event: StorageEvent) => {
      if (event.key === preferencesStorageKey) reload();
    };
    window.addEventListener("ams:notification-preferences", reload);
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener("ams:notification-preferences", reload);
      window.removeEventListener("storage", onStorage);
    };
  }, [preferencesStorageKey]);

  const notificationsMuted = !profilePreferences.notificationsEnabled;
  // The bell counts unread notifications only, like any desktop inbox: it
  // drops as items are read. Work-queue alerts are not messages and cannot
  // be "read", so they live in their own tab (and the sidebar badges).
  const unreadTotal = summary.unread_notifications ?? 0;
  const badgeCount = notificationsMuted ? 0 : unreadTotal;
  const bellBadge = badgeCount > 99 ? "99+" : String(badgeCount);
  const panelAlerts = useMemo(
    () => alerts.filter(alert => !dismissedPanelAlertKeys.has(alert.key)),
    [alerts, dismissedPanelAlertKeys],
  );
  const unreadPanelFeed = useMemo(
    () => feed.filter(item => !item.is_read),
    [feed],
  );
  const showDesktopPrompt = panelOpen
    && !notificationsMuted
    && profilePreferences.desktopEnabled
    && permission === "default";

  const handleSaveProfileSettings = ({ user: savedUser, preferences }: ProfileSettingsResult) => {
    updateUser(savedUser);
    setProfilePreferences(preferences);
    writeProfilePreferences(preferencesStorageKey, preferences);
    if (!preferences.notificationsEnabled) setPanelOpen(false);
    setProfileOpen(false);
  };

  useEffect(() => {
    if (panelOpen) setPermission(desktopPermission());
  }, [panelOpen]);

  useEffect(() => {
    if (!panelOpen) return;

    const intervalId = window.setInterval(() => {
      void loadPanelData();
    }, PANEL_POLL_MS);

    return () => window.clearInterval(intervalId);
  }, [loadPanelData, panelOpen]);

  useEffect(() => {
    if (!panelOpen) return;

    const handlePointerDown = (event: MouseEvent) => {
      if (panelRef.current && !panelRef.current.contains(event.target as Node)) {
        setPanelOpen(false);
      }
    };

    const handleEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setPanelOpen(false);
    };

    document.addEventListener("mousedown", handlePointerDown);
    document.addEventListener("keydown", handleEscape);
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
      document.removeEventListener("keydown", handleEscape);
    };
  }, [panelOpen]);

  useEffect(() => {
    if (!accountMenuOpen) return;

    const handlePointerDown = (event: MouseEvent) => {
      if (accountRef.current && !accountRef.current.contains(event.target as Node)) {
        setAccountMenuOpen(false);
      }
    };

    const handleEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setAccountMenuOpen(false);
    };

    document.addEventListener("mousedown", handlePointerDown);
    document.addEventListener("keydown", handleEscape);
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
      document.removeEventListener("keydown", handleEscape);
    };
  }, [accountMenuOpen]);

  const handleTogglePanel = () => {
    if (notificationsMuted) return;
    const nextPanelOpen = !panelOpen;
    setPanelOpen(nextPanelOpen);

    if (!nextPanelOpen) return;

    setActiveTab(unreadTotal > 0 ? "unread" : "all");
    void loadPanelData();
    // The panel loads the newest page; older unread items come in here so
    // the Unread tab always matches its count.
    if (unreadTotal > 0) void loadUnread();
  };

  const handleFeedNavigate = (item: NotificationFeedItem) => {
    if (!item.is_read) {
      void markRead(item.id);
    }
    setPanelOpen(false);
  };

  const handleDismissFeedItem = (item: NotificationFeedItem) => {
    void dismissNotification(item.id);
  };

  const handleToggleRead = (item: NotificationFeedItem) => {
    void (item.is_read ? markUnread(item.id) : markRead(item.id));
  };

  const handleEnableDesktop = async () => {
    setPermission(await requestDesktopPermission());
  };

  const handleTabChange = (value: string) => {
    if (value === "all" || value === "unread" || value === "action") {
      setActiveTab(value);
      if (value === "unread") void loadUnread();
    }
  };

  const renderFeed = (items: NotificationFeedItem[], empty: string) => (
    items.length > 0 ? (
      <div className="tb-notify-list">
        {items.map(item => (
          <NotificationFeedRow
            key={item.id}
            item={item}
            onNavigate={handleFeedNavigate}
            onDismiss={handleDismissFeedItem}
            onToggleRead={handleToggleRead}
          />
        ))}
      </div>
    ) : (
      <div className="tb-notify-empty">{empty}</div>
    )
  );

  const handleLogout = async () => {
    setAccountMenuOpen(false);
    await logout();
    router.push("/login");
  };

  return (
    <div className="topbar">
      <ProfileSettingsModal
        open={profileOpen}
        displayName={displayName}
        displayRole={displayRole}
        initials={initials}
        username={user?.username ?? "unknown"}
        userId={user?.id ?? null}
        avatarUrl={user?.avatar_url}
        firstName={user?.first_name || ""}
        lastName={user?.last_name || ""}
        chatbotEnabled={user?.ai_enabled === true}
        canEnableChatbot={canEnableChatbot}
        preferences={profilePreferences}
        onClose={() => setProfileOpen(false)}
        onSave={handleSaveProfileSettings}
      />
      <div className="topbar-inner">
        <div className="tb-breadcrumb">
          {breadcrumb.map((crumb, i) => (
            <span key={i} style={{ display: "flex", alignItems: "center", gap: 8 }}>
              {i > 0 && <span className="tb-sep">&gt;</span>}
              <span className={"tb-crumb" + (i === breadcrumb.length - 1 ? " current" : "")}>{crumb}</span>
            </span>
          ))}
        </div>

        <div className="tb-actions">
          <div className="tb-search">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
              <circle cx="11" cy="11" r="7" /><path d="M21 21l-4.3-4.3" />
            </svg>
            <input placeholder="Search anything... Ctrl+K" />
          </div>

          <div className="tb-divider" />

          <ThemeToggle />

          <div className="tb-notify" ref={panelRef}>
            <Button
              variant="ghost"
              size="icon"
              className="tb-notify-trigger"
              title={notificationsMuted ? "Notifications muted in profile settings" : "Notifications and alerts"}
              onClick={handleTogglePanel}
              aria-expanded={panelOpen}
              aria-haspopup="dialog"
              data-muted={notificationsMuted}
            >
              <BellIcon aria-hidden="true" />
              {badgeCount > 0 ? <span className="tb-notify-badge" aria-label={`${badgeCount} unread`}>{bellBadge}</span> : null}
            </Button>

            {panelOpen ? (
              <div className="tb-notify-panel" role="dialog" aria-label="Notifications and alerts">
                <div className="tb-notify-panel-head">
                  <div className="tb-notify-panel-title">Notifications</div>
                  <div className="tb-notify-panel-head-actions">
                    <button
                      type="button"
                      className="tb-notify-header-action"
                      onClick={() => void markAllRead()}
                      disabled={unreadTotal === 0}
                    >
                      Mark all read
                    </button>
                    <button
                      type="button"
                      className="tb-notify-header-action"
                      onClick={() => void clearFeed()}
                      disabled={feed.length === 0}
                      title="Remove all updates from the feed"
                    >
                      Clear
                    </button>
                  </div>
                </div>

                {showDesktopPrompt ? (
                  <div className="tb-notify-desktop-prompt">
                    <BellRingIcon aria-hidden="true" />
                    <span>Get a desktop alert when something new arrives while AMS is in the background.</span>
                    <button type="button" className="tb-notify-header-action" onClick={() => void handleEnableDesktop()}>
                      Turn on
                    </button>
                  </div>
                ) : null}

                <Tabs value={activeTab} onValueChange={handleTabChange} className="tb-notify-tabs-root">
                  <TabsList className="tb-notify-tabs" aria-label="Notifications panel tabs">
                    <TabsTrigger value="all" className="tb-notify-tab">
                      All
                    </TabsTrigger>
                    <TabsTrigger value="unread" className="tb-notify-tab">
                      Unread
                      {unreadTotal > 0 ? <span className="tb-tab-count is-unread">{unreadTotal > 99 ? "99+" : unreadTotal}</span> : null}
                    </TabsTrigger>
                    <TabsTrigger value="action" className="tb-notify-tab">
                      Needs action
                      {panelAlerts.length > 0 ? <span className="tb-tab-count">{panelAlerts.length > 99 ? "99+" : panelAlerts.length}</span> : null}
                    </TabsTrigger>
                  </TabsList>

                  <div className="tb-notify-panel-body">
                    {isPanelLoading && feed.length === 0 ? (
                      <div className="tb-notify-empty">Loading notifications...</div>
                    ) : (
                      <>
                        <TabsContent value="all" className="tb-notify-tab-content">
                          {renderFeed(feed, "No notifications yet.")}
                        </TabsContent>

                        <TabsContent value="unread" className="tb-notify-tab-content">
                          {renderFeed(unreadPanelFeed, "You're all caught up.")}
                        </TabsContent>

                        <TabsContent value="action" className="tb-notify-tab-content">
                          {panelAlerts.length > 0 ? (
                            <div className="tb-notify-list">
                              {panelAlerts.map(alert => (
                                <NotificationAlertRow
                                  key={alert.key}
                                  alert={alert}
                                  onNavigate={() => setPanelOpen(false)}
                                  onDismiss={() => setDismissedPanelAlertKeys(prev => new Set(prev).add(alert.key))}
                                />
                              ))}
                            </div>
                          ) : (
                            <div className="tb-notify-empty">Nothing needs your action.</div>
                          )}
                        </TabsContent>
                      </>
                    )}
                  </div>
                </Tabs>
                <div className="tb-notify-panel-foot">
                  <Link href="/notifications" className="tb-notify-footer-link" onClick={() => setPanelOpen(false)}>
                    View all notifications
                  </Link>
                </div>
              </div>
            ) : null}
          </div>

          <div className="tb-divider" />

          <div className="tb-account" ref={accountRef}>
            <button type="button" className="tb-user" onClick={() => setAccountMenuOpen(current => !current)} aria-haspopup="menu" aria-expanded={accountMenuOpen} title="Open account menu">
              <UserAvatar src={user?.avatar_url} initials={initials} className="tb-avatar" />
              <div className="tb-user-text">
                <div className="tb-user-name">{displayName}</div>
                <div className="tb-user-role">{displayRole}</div>
              </div>
            </button>
            {accountMenuOpen ? (
              <div className="tb-account-menu" role="menu" aria-label="Account menu">
                <button type="button" className="tb-account-menu-item" role="menuitem" onClick={() => { setAccountMenuOpen(false); setProfileOpen(true); }}>
                  <span className="tb-account-menu-icon">
                    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
                      <path d="M20 21a8 8 0 0 0-16 0" />
                      <circle cx="12" cy="7" r="4" />
                    </svg>
                  </span>
                  Profile
                </button>
                <button type="button" className="tb-account-menu-item" role="menuitem" onClick={() => void handleLogout()}>
                  <span className="tb-account-menu-icon">
                    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
                      <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
                      <path d="M16 17l5-5-5-5" />
                      <path d="M21 12H9" />
                    </svg>
                  </span>
                  Sign out
                </button>
              </div>
            ) : null}
          </div>
        </div>
      </div>
    </div>
  );
}
