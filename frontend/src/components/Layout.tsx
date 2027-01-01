'use client';

import { ReactNode, useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import Link from 'next/link';
import { useRouter, usePathname } from 'next/navigation';
import {
  LayoutDashboard, Target, Briefcase, GraduationCap, FileText,
  UserCircle, LogOut, Bell, ShieldCheck, Megaphone, FileCheck, Users,
  Menu, X, UserPlus, ClipboardCheck
} from 'lucide-react';
import { useAuth } from '@/src/context/AuthContext';
import { cn } from '@/src/lib/utils';
import { cachedJson } from '@/src/lib/cachedJson';
import { PENDING_REVIEWS_CHANGED_EVENT } from '@/src/lib/adminReviewEvents';
import { Logo } from './Logo';

// How often the bell and the review badge ask again, and how long their last
// answer serves the next page. Every check is several database queries on a
// metered connection, so an open tab asks every five minutes; opening the
// panel, returning to the tab and reviewing an item all ask sooner.
const POLL_MS = 5 * 60_000;
const REUSE_MS = 60_000;

interface SidebarItem {
  icon: React.ElementType;
  label: string;
  path: string;
}


interface NotificationItem {
  kind: 'APPLICATION' | 'CERTIFICATE' | 'TRANSCRIPT' | 'ANNOUNCEMENT' | 'REVIEW';
  at: string;
  title: string;
  detail: string;
  status: string | null;
  href: string;
}

// When this browser/account last opened the panel. The feed is derived from
// existing records rather than stored rows, so there is nothing server-side
// to mark. Scoping the key prevents one role/account from clearing another's
// badge on a shared browser.
const SEEN_KEY_PREFIX = 'mq_notifications_seen_at';

function readSeenAt(key: string): string {
  try {
    return localStorage.getItem(key) ?? '';
  } catch {
    return '';
  }
}

// Read through useSyncExternalStore rather than an effect. The server has no
// localStorage, so the first paint has to be the empty snapshot and the real
// value can only arrive on hydration; expressing that as setState inside an
// effect is the cascading render React now warns about. getSnapshot returns a
// string, so React's identity check settles on its own.
const seenAtListeners = new Set<() => void>();

function subscribeSeenAt(onChange: () => void) {
  seenAtListeners.add(onChange);
  // Another tab opening the panel should settle the dot here too.
  window.addEventListener('storage', onChange);
  return () => {
    seenAtListeners.delete(onChange);
    window.removeEventListener('storage', onChange);
  };
}

function writeSeenAt(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* a browser blocking storage still gets a working panel */
  }
  seenAtListeners.forEach(notify => notify());
}

const KIND_ICON: Record<NotificationItem['kind'], typeof Bell> = {
  APPLICATION: Briefcase,
  CERTIFICATE: FileCheck,
  TRANSCRIPT: GraduationCap,
  ANNOUNCEMENT: Megaphone,
  REVIEW: ClipboardCheck,
};

function relativeTime(iso: string): string {
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return '';
  const minutes = Math.round((Date.now() - then) / 60000);
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  if (days < 7) return `${days}d ago`;
  return new Date(iso).toLocaleDateString('en-MY', { day: 'numeric', month: 'short' });
}

function NotificationBell({ accountKey, role }: {
  accountKey: string;
  role: 'student' | 'company' | 'admin';
}) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<NotificationItem[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const seenKey = `${SEEN_KEY_PREFIX}:${role}:${accountKey}`;
  const getSeenAt = useCallback(() => readSeenAt(seenKey), [seenKey]);
  const seenAt = useSyncExternalStore(subscribeSeenAt, getSeenAt, () => '');
  const panelRef = useRef<HTMLDivElement>(null);

  const loadNotifications = useCallback((maxAgeMs: number) => {
    return cachedJson<{ results?: NotificationItem[] }>(
      '/api/dashboard/notifications/', maxAgeMs)
      .then(data => setItems(Array.isArray(data?.results) ? data.results : []))
      .catch(() => {})
      .finally(() => setIsLoading(false));
  }, []);

  useEffect(() => {
    void loadNotifications(REUSE_MS);
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void loadNotifications(REUSE_MS);
    }, POLL_MS);
    const onReturn = () => {
      if (document.visibilityState === 'visible') void loadNotifications(REUSE_MS);
    };
    document.addEventListener('visibilitychange', onReturn);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onReturn);
    };
  }, [loadNotifications]);

  // Close on an outside click or Escape, so the panel does not strand the page.
  useEffect(() => {
    if (!open) return;
    const onClick = (event: MouseEvent) => {
      if (panelRef.current && !panelRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onClick);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onClick);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  const seenAtTime = Date.parse(seenAt);
  const unreadCount = items.filter(item => (
    !seenAt || Number.isNaN(seenAtTime) || Date.parse(item.at) > seenAtTime
  )).length;

  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (next) {
      // Marked seen on open, not on close: the user has now looked at them.
      writeSeenAt(seenKey, new Date().toISOString());
      void loadNotifications(0);
    }
  };

  return (
    <div className="relative" ref={panelRef}>
      <button
        type="button"
        onClick={toggle}
        aria-label={unreadCount ? `Notifications, ${unreadCount} new` : 'Notifications'}
        aria-expanded={open}
        className="relative rounded-full p-2 text-neutral-600 transition-colors hover:bg-neutral-100"
      >
        <Bell size={20} />
        {unreadCount > 0 && (
          <span className="absolute right-1 top-1 flex h-4 min-w-4 items-center justify-center
                           rounded-full border-2 border-white bg-danger px-1 text-[9px]
                           font-black leading-none text-white">
            {unreadCount > 9 ? '9+' : unreadCount}
          </span>
        )}
      </button>

      {open && (
        <div className="absolute right-0 z-50 mt-2 w-80 overflow-hidden rounded-xl border
                        border-neutral-200 bg-white shadow-lg">
          <div className="border-b border-neutral-100 px-4 py-3">
            <p className="text-[10px] font-black uppercase tracking-widest text-neutral-400">
              Notifications
            </p>
          </div>

          <div className="max-h-96 overflow-y-auto">
            {isLoading ? (
              <div className="space-y-2 p-4">
                {[0, 1, 2].map(i => (
                  <div key={i} className="h-10 animate-pulse rounded bg-neutral-100" />
                ))}
              </div>
            ) : items.length === 0 ? (
              <p className="px-4 py-8 text-center text-sm text-neutral-400">
                {role === 'student'
                  ? 'Nothing new yet. Application, document and announcement updates will show up here.'
                  : role === 'admin'
                    ? 'Nothing to review. New company submissions and announcements will show up here.'
                    : 'Nothing new yet. Review decisions and platform announcements will show up here.'}
              </p>
            ) : (
              items.map((item, index) => {
                const Icon = KIND_ICON[item.kind] ?? Bell;
                return (
                  <button
                    key={`${item.kind}-${item.at}-${index}`}
                    type="button"
                    onClick={() => { setOpen(false); router.push(item.href); }}
                    className="flex w-full items-start gap-3 border-b border-neutral-50 px-4 py-3
                               text-left transition-colors last:border-0 hover:bg-neutral-50"
                  >
                    <span className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center
                                     rounded-lg bg-indigo-50 text-primary">
                      <Icon size={14} />
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block text-sm font-semibold text-neutral-900">
                        {item.title}
                      </span>
                      {item.detail && (
                        <span className="mt-0.5 block text-xs leading-snug text-neutral-500">
                          {item.detail}
                        </span>
                      )}
                      <span className="mt-1 block text-[10px] font-medium text-neutral-400">
                        {relativeTime(item.at)}
                      </span>
                    </span>
                  </button>
                );
              })
            )}
          </div>
        </div>
      )}
    </div>
  );
}

// Which role each section belongs to.
//
// The sidebar already switched by role, but nothing stopped a student or an
// administrator *navigating* to a company page: the nav simply did not
// offer the link. Opening /post-job while signed in as anything but a
// company reached the form, filled it in, and failed on submit with the
// API's raw "You do not have permission to perform this action." -- which
// reads like a broken account rather than the wrong one.
//
// Routes not listed here are shared (/profile) or public.
const ROUTE_OWNER: Record<string, 'student' | 'company' | 'admin'> = {
  '/dashboard': 'student', '/skill-gap': 'student', '/jobs': 'student',
  '/resources': 'student', '/applications': 'student',
  '/company-dashboard': 'company', '/manage-listings': 'company',
  '/review-applications': 'company', '/post-training': 'company',
  '/post-job': 'company', '/company-announcements': 'company',
  '/admin-dashboard': 'admin', '/approvals': 'admin',
  '/manage-courses': 'admin',
  '/post-announcement': 'admin',
  '/manage-admins': 'admin',
};

export function DashboardLayout({ children, title }: { children: ReactNode; title: string }) {
  const { user, isLoading, logout } = useAuth();
  const router = useRouter();
  const pathname = usePathname();
  const [pendingReviewCount, setPendingReviewCount] = useState<number | null>(null);

  // Below lg the sidebar is a drawer rather than a column, because 240px of
  // it leaves a phone nothing to read. Closed on every navigation: tapping a
  // link and landing on a page still covered by the menu you tapped it in is
  // the one behaviour a drawer must not have.
  const [navOpenedOnPath, setNavOpenedOnPath] = useState<string | null>(null);
  // State remembers where the drawer was opened. A route change makes it
  // closed by derivation, without synchronously resetting state in an effect.
  const navOpen = navOpenedOnPath === pathname;

  useEffect(() => {
    if (!isLoading && !user) {
      router.replace('/login');
    }
  }, [isLoading, user, router]);

  // A page belonging to another role is not shown and not half-shown: the
  // user goes to their own dashboard rather than filling in a form that
  // cannot be submitted.
  const owner = pathname ? ROUTE_OWNER[pathname] : undefined;
  const wrongRole = Boolean(user && owner && owner !== user.role);

  useEffect(() => {
    if (!wrongRole || !user) return;
    router.replace(
      user.role === 'company' ? '/company-dashboard'
      : user.role === 'admin' ? '/admin-dashboard'
      : '/dashboard',
    );
  }, [wrongRole, user, router]);

  // The badge uses the same department-scoped total as the dashboard card.
  // Refreshed on an interval for new company submissions and immediately after
  // this admin approves or rejects an item on the approvals page.
  useEffect(() => {
    if (user?.role !== 'admin') return;
    let cancelled = false;

    const loadPendingReviews = (maxAgeMs: number) => {
      void cachedJson<{ pending_reviews?: number }>(
        '/api/dashboard/admin/pending-reviews/', maxAgeMs)
        .then(data => {
          const count = data?.pending_reviews;
          if (!cancelled && typeof count === 'number') {
            setPendingReviewCount(count);
          }
        })
        .catch(() => {});
    };

    const onReviewed = () => loadPendingReviews(0);
    const onReturn = () => {
      if (document.visibilityState === 'visible') loadPendingReviews(REUSE_MS);
    };

    loadPendingReviews(REUSE_MS);
    window.addEventListener(PENDING_REVIEWS_CHANGED_EVENT, onReviewed);
    document.addEventListener('visibilitychange', onReturn);
    const timer = window.setInterval(onReturn, POLL_MS);

    return () => {
      cancelled = true;
      window.removeEventListener(PENDING_REVIEWS_CHANGED_EVENT, onReviewed);
      document.removeEventListener('visibilitychange', onReturn);
      window.clearInterval(timer);
    };
  }, [user?.id, user?.role]);

  if (!isLoading && !user) return null;
  if (wrongRole) return null;

  const studentItems: SidebarItem[] = [
    { icon: LayoutDashboard, label: 'Dashboard', path: '/dashboard' },
    { icon: Target, label: 'Skill Gap', path: '/skill-gap' },
    { icon: FileText, label: 'Job Marketplace', path: '/jobs' },
    { icon: GraduationCap, label: 'Learning Resources', path: '/resources' },
    { icon: FileCheck, label: 'My Applications', path: '/applications' },
    { icon: UserCircle, label: 'Profile', path: '/profile' },
  ];

  const companyItems: SidebarItem[] = [
    { icon: LayoutDashboard, label: 'Dashboard', path: '/company-dashboard' },
    { icon: Briefcase, label: 'Manage Listings', path: '/manage-listings' },
    { icon: Users, label: 'Review Applicants', path: '/review-applications' },
    { icon: Megaphone, label: 'Announcements', path: '/company-announcements' },
    { icon: GraduationCap, label: 'Training Programme', path: '/post-training' },
    { icon: UserCircle, label: 'Profile', path: '/profile' },
  ];

  const adminItems: SidebarItem[] = [
    { icon: LayoutDashboard, label: 'Dashboard', path: '/admin-dashboard' },
    { icon: ShieldCheck, label: 'Pending Approvals', path: '/approvals' },
    { icon: GraduationCap, label: 'Manage Courses', path: '/manage-courses' },
    { icon: Megaphone, label: 'Post Announcement', path: '/post-announcement' },
    ...(user?.isSuperuser
      ? [{ icon: UserPlus, label: 'Manage Admins', path: '/manage-admins' }]
      : []),
  ];

  const menuItems =
    !user ? [] :
    user.role === 'student' ? studentItems :
    user.role === 'company' ? companyItems :
    adminItems;

  const handleLogout = () => {
    logout();
    router.push('/login');
  };

  return (
    <div className="flex min-h-screen bg-neutral-100">
      {/* Dimmed page behind the open drawer, and the way out of it for
          anyone who opened it by accident. */}
      {navOpen && (
        <button
          type="button"
          aria-label="Close menu"
          onClick={() => setNavOpenedOnPath(null)}
          className="fixed inset-0 bg-neutral-900/40 z-20 lg:hidden"
        />
      )}

      {/* Sidebar */}
      <aside
        className={cn(
          'w-60 bg-white border-r border-neutral-200 fixed h-full z-30 flex flex-col',
          'transition-transform duration-200 lg:translate-x-0',
          navOpen ? 'translate-x-0 shadow-xl' : '-translate-x-full'
        )}
      >
        <div className="h-16 px-6 flex items-center justify-between border-b border-neutral-100">
          <Logo size="sm" layout="horizontal" />
          <button
            type="button"
            onClick={() => setNavOpenedOnPath(null)}
            aria-label="Close menu"
            className="text-neutral-500 hover:text-neutral-900 lg:hidden"
          >
            <X size={20} />
          </button>
        </div>
        <nav className="flex-1 p-4 space-y-1">
          {menuItems.map((item) => {
            const isActive = pathname === item.path;
            const badgeCount = item.path === '/approvals' ? pendingReviewCount : null;
            return (
              <Link
                key={item.path}
                href={item.path}
                onClick={() => setNavOpenedOnPath(null)}
                className={cn(
                  'flex items-center gap-3 px-3 py-2.5 rounded-lg text-sm font-medium transition-colors',
                  isActive
                    ? 'bg-indigo-50 text-primary'
                    : 'text-neutral-600 hover:bg-neutral-100 hover:text-neutral-900'
                )}
              >
                <item.icon size={18} />
                <span className="flex-1">{item.label}</span>
                {badgeCount !== null && badgeCount > 0 && (
                  <span
                    aria-label={`${badgeCount} pending reviews`}
                    className="flex h-5 min-w-5 items-center justify-center rounded-full
                               bg-amber-100 px-1.5 text-[10px] font-black leading-none
                               text-amber-700"
                  >
                    {badgeCount > 99 ? '99+' : badgeCount}
                  </span>
                )}
              </Link>
            );
          })}
        </nav>
        <div className="p-4 border-t border-neutral-100">
          <button
            onClick={handleLogout}
            className="flex items-center gap-3 px-3 py-2.5 w-full text-left rounded-lg text-sm font-medium text-neutral-600 hover:bg-red-50 hover:text-danger transition-colors"
          >
            <LogOut size={18} />
            Logout
          </button>
        </div>
      </aside>

      {/* Main Content */}
      <div className="flex-1 min-w-0 lg:ml-60 flex flex-col">
        <header className="h-16 bg-white border-b border-neutral-200 sticky top-0 z-10 px-4 sm:px-6 lg:px-8 flex items-center justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            <button
              type="button"
              onClick={() => setNavOpenedOnPath(pathname)}
              aria-label="Open menu"
              aria-expanded={navOpen}
              className="text-neutral-600 hover:text-neutral-900 lg:hidden"
            >
              <Menu size={22} />
            </button>
            <span className="text-lg font-semibold text-neutral-900 truncate">{title}</span>
          </div>
          <div className="flex items-center gap-4">
            {user && (
              <NotificationBell accountKey={user.id || user.email} role={user.role} />
            )}
            <div className="flex items-center gap-3 pl-4 border-l border-neutral-200">
              <div className="text-right hidden sm:block">
                <p className="text-sm font-semibold text-neutral-900 leading-none">{user?.name}</p>
                <p className="text-xs text-neutral-500 capitalize mt-1">{user?.role}</p>
              </div>
            </div>
          </div>
        </header>
        <main className="p-4 sm:p-6 lg:p-8 pb-16">{children}</main>
      </div>
    </div>
  );
}
