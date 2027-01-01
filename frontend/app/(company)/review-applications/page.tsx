'use client';

import { useEffect, useState } from 'react';
import { Search, CheckCircle2, XCircle, Clock, ChevronDown, Star, BadgeCheck, FileText, Mail } from 'lucide-react';
import { DashboardLayout } from '@/src/components/Layout';
import { Card, Badge, Button } from '@/src/components/ui';
import { ConfirmDialog } from '@/src/components/ConfirmDialog';
import { cn } from '@/src/lib/utils';
import { apiFetch } from '@/src/lib/apiFetch';

type AppStatus = 'PENDING' | 'REVIEWED' | 'SHORTLISTED' | 'ACCEPTED' | 'REJECTED';

interface StudentSkill {
  skill_name: string;
  verified: boolean;
}

interface ApplicantSnapshot {
  skills: { skill_id: number; skill_name: string }[];
  education: string[];
  experience: string[];
  captured_at?: string;
}

interface Application {
  id: number;
  student_name: string;
  student_email: string;
  // An employer sees the verification *result* and nothing behind it. A
  // verified skill is one an administrator approved a certificate for; the
  // certificate, the document and any identification number on it are never
  // part of this payload.
  student_skills: StudentSkill[];
  // Null when the advert lists no skills — there is nothing to score against,
  // and 0% would read as "this applicant matches none of it".
  match_score: number | null;
  job_title: string;
  // The applicant as submitted, alongside the CV itself. Reading a CV loses
  // what a person would notice -- how a candidate describes their own work,
  // what they chose to put first -- so this is the extraction and the CV is
  // the document they actually wrote.
  applicant_snapshot: ApplicantSnapshot;
  /** Whether there is a file to open. The path is never sent; the download
   *  route is what checks who is asking. */
  has_cv: boolean;
  cv_original_name: string;
  status: AppStatus;
  applied_time: string;
  is_read: boolean;
  needs_work_permit: boolean | null;
  available_from: string | null;
  phone: string;
  cover_note: string;
  status_history: {
    from_status: AppStatus;
    to_status: AppStatus;
    changed_at: string;
  }[];
}

const statusVariants: Record<AppStatus, 'neutral' | 'primary' | 'danger' | 'success' | 'warning'> = {
  PENDING:     'neutral',
  REVIEWED:    'warning',
  SHORTLISTED: 'primary',
  ACCEPTED:    'success',
  REJECTED:    'danger',
};

const filterTabs = [
  { label: 'All',         value: 'All' },
  { label: 'Pending',     value: 'PENDING' },
  { label: 'Shortlisted', value: 'SHORTLISTED' },
  { label: 'Rejected',    value: 'REJECTED' },
];

export default function ReviewApplicationsPage() {
  const [filter, setFilter] = useState('All');
  const [search, setSearch] = useState('');
  const [applications, setApplications] = useState<Application[]>([]);
  const [expanded, setExpanded] = useState<number | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [actionLoading, setActionLoading] = useState<number | null>(null);
  const [actionError, setActionError] = useState('');
  const [rejecting, setRejecting] = useState<Application | null>(null);

  /** Open an applicant's CV in a new tab.
   *
   *  Fetched rather than linked. The download route checks who is asking, so
   *  it needs the bearer token, and an <a href> cannot carry one. The blob URL
   *  is revoked once the tab has taken it -- it is a handle to personal data
   *  and there is no reason to leave it lying in the page.
   */
  const openCV = async (app: Application) => {
    const res = await apiFetch(`/api/job-listings/applications/${app.id}/cv/`);
    if (!res.ok) {
      alert('That CV is no longer available. CVs are deleted six months after the application.');
      return;
    }
    const url = URL.createObjectURL(await res.blob());
    window.open(url, '_blank', 'noopener');
    setTimeout(() => URL.revokeObjectURL(url), 60_000);
  };

  useEffect(() => {
    apiFetch('/api/job-listings/company/applications/')
      .then(r => r.json())
      .then(data => setApplications(Array.isArray(data) ? data : []))
      .catch(() => {})
      .finally(() => setIsLoading(false));
  }, []);

  const updateStatus = async (id: number, status: AppStatus) => {
    const application = applications.find(a => a.id === id);
    if (!application || application.status === status) return;

    setActionError('');
    setActionLoading(id);
    try {
      const res = await apiFetch(`/api/job-listings/applications/${id}/status/`, {
        method: 'PATCH',
        body: JSON.stringify({ status }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const message = Array.isArray(data.status) ? data.status[0] : data.detail;
        setActionError(message || 'Could not update the application.');
        return;
      }
      const changedAt = new Date().toISOString();
      setApplications(prev => prev.map(a => a.id === id ? {
        ...a,
        status,
        status_history: [{
          from_status: a.status, to_status: status, changed_at: changedAt,
        }, ...(a.status_history ?? [])],
      } : a));
    } catch {
      setActionError('Network error. Please try again.');
    } finally {
      setActionLoading(null);
    }
  };

  const emailCandidate = (app: Application) => {
    const subject = encodeURIComponent(`Regarding your application for ${app.job_title}`);
    const body = encodeURIComponent(
      `Hello ${app.student_name},\n\nWe are contacting you regarding your application for ${app.job_title}.\n\n`
    );
    window.location.href = `mailto:${encodeURIComponent(app.student_email)}?subject=${subject}&body=${body}`;
  };

  const filtered = applications.filter(a => {
    const matchFilter = filter === 'All' || a.status === filter;
    const matchSearch = a.student_name.toLowerCase().includes(search.toLowerCase())
      || a.job_title.toLowerCase().includes(search.toLowerCase());
    return matchFilter && matchSearch;
  });

  const formatDate = (d: string) =>
    new Date(d).toLocaleDateString('en-MY', { day: 'numeric', month: 'short', year: 'numeric' });

  return (
    <DashboardLayout title="Review Applications">
      <div className="max-w-5xl mx-auto space-y-6">
        {actionError && (
          <div role="alert" className="p-4 rounded-xl border border-red-200 bg-red-50 text-sm font-medium text-red-700">
            {actionError}
          </div>
        )}
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
          <div className="flex p-1 bg-neutral-100 rounded-xl">
            {filterTabs.map(({ label, value }) => (
              <button key={value} onClick={() => setFilter(value)}
                className={cn('px-4 py-2 text-xs font-bold rounded-lg transition-all',
                  filter === value ? 'bg-white shadow-sm text-primary' : 'text-neutral-500 hover:text-neutral-900')}>
                {label}
              </button>
            ))}
          </div>
          <div className="relative md:w-64">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 text-neutral-400" size={16} />
            <input type="text" placeholder="Search applicants..." value={search} onChange={e => setSearch(e.target.value)}
              className="w-full h-10 pl-10 pr-4 bg-white border border-neutral-300 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-primary/20" />
          </div>
        </div>

        {isLoading ? (
          <div className="flex items-center justify-center py-20">
            <div className="w-8 h-8 border-4 border-primary/20 border-t-primary rounded-full animate-spin" />
          </div>
        ) : (
          <div className="space-y-3">
            {filtered.map(app => (
              <Card key={app.id} className="p-0 overflow-hidden hover:border-primary/30 transition-all">
                <div className="p-5 flex flex-col md:flex-row md:items-center justify-between gap-4">
                  <div className="flex items-center gap-4">
                    <div className="w-12 h-12 rounded-xl bg-gradient-to-br from-primary to-secondary flex items-center justify-center text-white font-black text-lg shrink-0">
                      {app.student_name[0]}
                    </div>
                    <div>
                      <h3 className="font-bold text-neutral-900">{app.student_name}</h3>
                      <p className="text-sm font-medium text-neutral-500">{app.job_title} · Applied {formatDate(app.applied_time)}</p>
                      <div className="flex flex-wrap gap-1.5 mt-2">
                        {app.student_skills.slice(0, 3).map(s => (
                          <span
                            key={s.skill_name}
                            title={s.verified
                              ? 'Verified — an administrator reviewed the supporting document.'
                              : 'Self-reported, not verified.'}
                            className={cn(
                              'inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-bold',
                              s.verified
                                ? 'bg-emerald-50 text-emerald-700'
                                : 'bg-neutral-100 text-neutral-600'
                            )}
                          >
                            {s.verified && <BadgeCheck size={11} />}
                            {s.skill_name}
                          </span>
                        ))}
                      </div>
                    </div>
                  </div>
                  <div className="flex items-center gap-3 shrink-0">
                    <div className="text-center">
                      <p className="text-[10px] font-black text-neutral-400 uppercase tracking-widest">Match</p>
                      {app.match_score === null ? (
                        <p className="text-xl font-black text-neutral-300" title="This listing has no required skills to score against.">—</p>
                      ) : (
                        <p className={cn('text-xl font-black',
                          app.match_score > 70 ? 'text-success' : app.match_score > 40 ? 'text-warning' : 'text-danger')}>
                          {app.match_score}%
                        </p>
                      )}
                    </div>
                    <Badge variant={statusVariants[app.status]} className="capitalize text-[10px] font-black tracking-widest px-3 py-1.5">
                      {app.status.toLowerCase()}
                    </Badge>
                    <Button variant="outline" size="sm" className="h-9 w-9 p-0"
                      onClick={() => setExpanded(expanded === app.id ? null : app.id)}>
                      <ChevronDown size={16} className={cn('transition-transform', expanded === app.id ? 'rotate-180' : '')} />
                    </Button>
                  </div>
                </div>

                {expanded === app.id && (
                  <div className="px-5 pb-5 pt-0 border-t border-neutral-100">
                    {/* Application answers */}
                    <div className="grid grid-cols-2 md:grid-cols-4 gap-4 pt-4">
                      <div>
                        <p className="text-[10px] font-black text-neutral-400 uppercase tracking-widest">Work permit needed</p>
                        <p className="text-sm font-bold text-neutral-900">
                          {app.needs_work_permit === null ? '—' : app.needs_work_permit ? 'Yes' : 'No'}
                        </p>
                      </div>
                      <div>
                        <p className="text-[10px] font-black text-neutral-400 uppercase tracking-widest">Earliest start</p>
                        <p className="text-sm font-bold text-neutral-900">{app.available_from ? formatDate(app.available_from) : '—'}</p>
                      </div>
                      <div>
                        <p className="text-[10px] font-black text-neutral-400 uppercase tracking-widest">Phone</p>
                        <p className="text-sm font-bold text-neutral-900">{app.phone || '—'}</p>
                      </div>
                      <div>
                        <p className="text-[10px] font-black text-neutral-400 uppercase tracking-widest">Email</p>
                        <p className="text-sm font-bold text-neutral-900 truncate">{app.student_email}</p>
                      </div>
                    </div>
                    {app.has_cv && (
                      <div className="mt-4">
                        <p className="text-[10px] font-black text-neutral-400 uppercase tracking-widest mb-1">CV</p>
                        {/* Fetched rather than linked: the download carries the
                            bearer token, which an anchor cannot. The blob is
                            revoked once the tab has it. */}
                        <button type="button"
                          onClick={() => openCV(app)}
                          className="inline-flex items-center gap-2 text-sm font-bold text-primary hover:underline underline-offset-2">
                          <FileText size={14} />
                          {app.cv_original_name || 'Open CV'}
                        </button>
                      </div>
                    )}
                    {app.cover_note && (
                      <div className="mt-4">
                        <p className="text-[10px] font-black text-neutral-400 uppercase tracking-widest mb-1">Why they&apos;re a good fit</p>
                        <p className="text-sm text-neutral-700 whitespace-pre-line bg-neutral-50 rounded-lg p-3">{app.cover_note}</p>
                      </div>
                    )}
                    {(app.applicant_snapshot?.education?.length > 0 ||
                      app.applicant_snapshot?.experience?.length > 0) && (
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 pt-3">
                        {app.applicant_snapshot.education?.length > 0 && (
                          <div>
                            <p className="text-[10px] font-black text-neutral-400 uppercase tracking-widest mb-1">Education</p>
                            <ul className="text-xs text-neutral-600 space-y-0.5">
                              {app.applicant_snapshot.education.slice(0, 5).map((line, i) => (
                                <li key={i}>{line}</li>
                              ))}
                            </ul>
                          </div>
                        )}
                        {app.applicant_snapshot.experience?.length > 0 && (
                          <div>
                            <p className="text-[10px] font-black text-neutral-400 uppercase tracking-widest mb-1">Experience</p>
                            <ul className="text-xs text-neutral-600 space-y-0.5">
                              {app.applicant_snapshot.experience.slice(0, 5).map((line, i) => (
                                <li key={i}>{line}</li>
                              ))}
                            </ul>
                          </div>
                        )}
                      </div>
                    )}

                    <div className="flex flex-wrap gap-3 pt-4 items-center">

                      <Button size="sm" variant="outline"
                        className="h-9 text-xs flex items-center gap-1.5 border-primary/30 text-primary hover:bg-primary/5 hover:border-primary/50"
                        onClick={() => emailCandidate(app)}>
                        <Mail size={14} /> Email Candidate
                      </Button>

                      {app.status_history?.length > 0 && (
                        <p className="text-[10px] text-neutral-400 font-medium">
                          Last decision {formatDate(app.status_history[0].changed_at)}
                        </p>
                      )}

                      <div className="flex gap-2 ml-auto">
                        {(app.status === 'PENDING' || app.status === 'REVIEWED') && <Button size="sm"
                          className="h-9 text-xs bg-success hover:bg-success/90 text-white flex items-center gap-1.5"
                          disabled={actionLoading === app.id}
                          onClick={() => updateStatus(app.id, 'SHORTLISTED')}>
                          <CheckCircle2 size={14} /> Shortlist
                        </Button>}
                        {app.status === 'SHORTLISTED' && <Button size="sm"
                          className="h-9 text-xs bg-primary hover:bg-primary/90 text-white flex items-center gap-1.5"
                          disabled={actionLoading === app.id}
                          onClick={() => updateStatus(app.id, 'ACCEPTED')}>
                          <Star size={14} /> Accept
                        </Button>}
                        {!['ACCEPTED', 'REJECTED'].includes(app.status) && <Button size="sm" variant="outline"
                          className="h-9 text-xs text-danger border-danger/30 hover:bg-danger/5 flex items-center gap-1.5"
                          disabled={actionLoading === app.id}
                          onClick={() => setRejecting(app)}>
                          <XCircle size={14} /> Reject
                        </Button>}
                      </div>
                    </div>
                  </div>
                )}
              </Card>
            ))}
          </div>
        )}

        {!isLoading && filtered.length === 0 && (
          <div className="py-20 text-center">
            <div className="w-20 h-20 bg-neutral-100 rounded-full flex items-center justify-center mx-auto mb-4 text-neutral-300">
              <Clock size={40} />
            </div>
            <h3 className="text-xl font-bold text-neutral-900">No applications found</h3>
            <p className="text-neutral-500 mt-1">Applications matching your filter will appear here.</p>
          </div>
        )}
      </div>

      {rejecting && (
        <ConfirmDialog
          title="Reject this application?"
          confirmLabel="Reject Application"
          onCancel={() => setRejecting(null)}
          onConfirm={() => {
            setRejecting(null);
            updateStatus(rejecting.id, 'REJECTED');
          }}
        >
          <strong className="text-neutral-900">{rejecting.student_name}</strong> applied for{' '}
          <strong className="text-neutral-900">{rejecting.job_title}</strong> and will be notified in
          MomentumQuest. This cannot be undone.
        </ConfirmDialog>
      )}
    </DashboardLayout>
  );
}
