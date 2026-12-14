'use client';

import { useState, useEffect, useRef } from 'react';
import {
  Award, FileText, Upload, CheckCircle2, XCircle, Clock,
  ChevronDown, ChevronRight, ExternalLink, AlertTriangle, ShieldCheck, Trash2, X, Plus,
} from 'lucide-react';
import { Card, Badge, Button, Checkbox } from '@/src/components/ui';
import { cn } from '@/src/lib/utils';
import { apiFetch } from '@/src/lib/apiFetch';
import { usePrivacyNotice, toParagraphs, DocumentNotice } from '@/src/lib/privacyNotice';

interface ParsedSubject {
  code: string;
  name: string;
  credit: number;
  grade: string;
  semester: string;
  session: string;
  checksum_ok: boolean;
  skills: string[];
}

interface Transcript {
  id: number;
  original_name: string;
  uploaded_time: string;
  status: 'PARSED' | 'FAILED';
  parsed_subjects: ParsedSubject[];
  skills_added: number;
  error_message: string;
  // Parsing and verification are separate states. "Parsed" means the file was
  // readable; only verification_status says whether it changed any skills.
  document_type_status: 'LIKELY_TRANSCRIPT' | 'UNCERTAIN' | 'NOT_TRANSCRIPT' | 'LEGACY_UNVERIFIED';
  verification_status: 'PENDING' | 'AUTO_VERIFIED' | 'MANUALLY_VERIFIED' | 'REJECTED';
  detected_institution: string;
  rejection_reason: string;
  skills_applied_at: string | null;
}

type ProficiencyLevel = 'BEGINNER' | 'INTERMEDIATE' | 'ADVANCED';

interface SkillEvidence {
  id: number;
  skill: string;
  skill_id: number;
  claimed_level: ProficiencyLevel;
  approved_level: ProficiencyLevel | '';
  // What this declaration currently contributes to the skill profile.
  granted_level: ProficiencyLevel | null;
  review_status: 'SELF_DECLARED' | 'PENDING' | 'APPROVED' | 'REJECTED';
  review_note: string;
}

interface Certificate {
  id: number;
  certificate_name: string;
  // One document, several declarations: a "Data Analytics Programme"
  // certificate may add Python, SQL and Data Visualisation at once.
  skill_evidence: SkillEvidence[];
  cert_url: string;
  source: string;
  original_name: string;
  has_file: boolean;
  uploaded_time: string;
  verified_status: 'SELF_DECLARED' | 'PENDING' | 'APPROVED' | 'REJECTED';
  // Plain-language explanation of a rejection. The admin's internal notes are
  // never sent to the student, only this.
  rejection_message: string;
}

interface ResumeSkillEvidence {
  id: number;
  skill: string;
  skill_id: number;
  claimed_level: ProficiencyLevel;
  granted_level: ProficiencyLevel | null;
}

interface ResumeImport {
  id: number;
  original_name: string;
  status: 'ACTIVE';
  uploaded_time: string;
  confirmed_at: string;
  skill_evidence: ResumeSkillEvidence[];
  accuracy_declaration_recorded: boolean;
}

/** Mirrors CertificateSkillEvidence.MAX_SKILLS_PER_CERTIFICATE. */
const MAX_CLAIMED_SKILLS = 10;

/** Convert DRF's string/list/object error shapes into readable text. */
function readableApiError(value: unknown, fallback: string): string {
  if (typeof value === 'string' && value.trim()) return value;
  if (Array.isArray(value)) {
    const messages = value.map(item => readableApiError(item, '')).filter(Boolean);
    if (messages.length) return messages.join(' ');
  }
  if (value && typeof value === 'object') {
    const record = value as Record<string, unknown>;
    const preferred = record.detail ?? record.message ?? record.non_field_errors;
    if (preferred !== undefined) return readableApiError(preferred, fallback);
    const messages = Object.entries(record).flatMap(([field, error]) => {
      const text = readableApiError(error, '');
      return text ? [`${field}: ${text}`] : [];
    });
    if (messages.length) return messages.join(' ');
  }
  return fallback;
}

const LEVEL_LABEL: Record<ProficiencyLevel, string> = {
  BEGINNER: 'Beginner',
  INTERMEDIATE: 'Intermediate',
  ADVANCED: 'Advanced',
};

const LEVEL_DESCRIPTION: Record<ProficiencyLevel, string> = {
  BEGINNER: 'Understands fundamentals and completes basic tasks with guidance.',
  INTERMEDIATE: 'Completes common real-world tasks independently and troubleshoots typical problems.',
  ADVANCED: 'Designs or optimises complex work and solves unfamiliar problems.',
};

interface SkillOption {
  id: number;
  skill_name: string;
  skill_category: string;
}

// The resume parser names the key skill_id, not id (job_listings/cv_parser.py).
interface ParsedResumeSkill {
  skill_id: number;
  skill_name: string;
  skill_category: string;
}

interface ParsedResume {
  id: number;
  original_name: string;
  detail: string;
  skills: ParsedResumeSkill[];
}

type Tab = 'transcripts' | 'certificates' | 'resumes';

const STATUS_BADGE: Record<string, { variant: 'primary' | 'success' | 'warning' | 'danger'; icon: typeof Clock }> = {
  SELF_DECLARED: { variant: 'primary', icon: Award },
  APPROVED: { variant: 'success', icon: CheckCircle2 },
  PENDING:  { variant: 'warning', icon: Clock },
  REJECTED: { variant: 'danger',  icon: XCircle },
};

function formatDate(value: string) {
  return new Date(value).toLocaleDateString('en-MY', {
    day: 'numeric', month: 'short', year: 'numeric',
  });
}

// ─── Transcript row ──────────────────────────────────────────────────────────

function TranscriptCard({ transcript }: { transcript: Transcript }) {
  const [expanded, setExpanded] = useState(false);

  const recognised = transcript.parsed_subjects.filter(s => s.skills.length > 0);

  // Verification, not parsing, decides what the student is told. A document
  // can parse perfectly and still have granted nothing.
  const isVerified =
    transcript.verification_status === 'MANUALLY_VERIFIED' ||
    transcript.verification_status === 'AUTO_VERIFIED';

  // A refused upload never reaches this list: it is deleted before the
  // response is written, and the student is shown the reason as a message
  // instead of a failed submission parked in their history. So the only
  // states a card can be in are verified, or an older row from before that.
  const statusBadge: { label: string; variant: 'success' | 'neutral' } =
    isVerified
      ? { label: 'Verified', variant: 'success' }
      : { label: 'Processed', variant: 'neutral' };

  return (
    <Card className="p-0 overflow-hidden">
      <div className="flex flex-col sm:flex-row sm:items-center gap-4 p-5">
        <div className="h-10 w-10 rounded-lg bg-indigo-50 flex items-center justify-center shrink-0">
          <FileText size={18} className="text-primary" />
        </div>

        <div className="flex-1 min-w-0">
          <p className="font-medium text-neutral-900 truncate">
            {transcript.original_name || 'Transcript'}
          </p>
          <p className="text-sm text-neutral-500 mt-0.5">
            Uploaded {formatDate(transcript.uploaded_time)}
            {transcript.parsed_subjects.length > 0 && (
              <> · {transcript.parsed_subjects.length} subjects</>
            )}
            {/* Skill counts appear only once skills were actually applied.
                Showing them while pending would tell the student their
                profile had changed when nothing had. */}
            {isVerified && (
              <> · {transcript.skills_added} skills added</>
            )}
            {transcript.detected_institution && (
              <> · {transcript.detected_institution}</>
            )}
          </p>
        </div>

        {/* No "View PDF": the file was deleted the moment its subjects were
            read, so there is nothing to open. The subjects below are what the
            document left behind. */}
        <div className="flex items-center gap-2 shrink-0">
          <Badge variant={statusBadge.variant}>{statusBadge.label}</Badge>
        </div>
      </div>

      {isVerified && (
        <div className="px-5 pb-4 -mt-1">
          <div className="flex gap-2 text-sm text-emerald-800 bg-emerald-50 border border-emerald-100 rounded-lg p-3">
            <ShieldCheck size={16} className="shrink-0 mt-0.5" />
            <span>
              Your subjects and grades were read and the PDF was deleted. Only
              the subjects, grades and skills below are kept.
            </span>
          </div>
        </div>
      )}

      {transcript.error_message && (
        <div className="px-5 pb-4 -mt-1">
          <div className="flex gap-2 text-sm text-amber-700 bg-amber-50 border border-amber-100 rounded-lg p-3">
            <AlertTriangle size={16} className="shrink-0 mt-0.5" />
            <span className="whitespace-pre-line">{transcript.error_message}</span>
          </div>
        </div>
      )}

      {transcript.parsed_subjects.length > 0 && (
        <>
          <button
            onClick={() => setExpanded(v => !v)}
            className="w-full flex items-center gap-2 px-5 py-3 border-t border-neutral-100 text-sm font-medium text-neutral-600 hover:bg-neutral-50 transition-colors"
          >
            {expanded ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
            {expanded ? 'Hide' : 'Show'} subjects ({recognised.length} of {transcript.parsed_subjects.length} mapped to skills)
          </button>

          {expanded && (
            <div className="border-t border-neutral-100 overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="bg-neutral-50 text-neutral-500">
                  <tr>
                    <th className="text-left font-medium px-5 py-2">Module</th>
                    <th className="text-left font-medium px-3 py-2">Subject</th>
                    <th className="text-left font-medium px-3 py-2">Grade</th>
                    <th className="text-left font-medium px-5 py-2">Skills recognised</th>
                  </tr>
                </thead>
                <tbody>
                  {transcript.parsed_subjects.map((subject, i) => (
                    <tr key={`${subject.code}-${i}`} className="border-t border-neutral-100">
                      <td className="px-5 py-2 font-mono text-xs text-neutral-600">{subject.code}</td>
                      <td className="px-3 py-2 text-neutral-800">{subject.name}</td>
                      <td className="px-3 py-2">
                        <span className="font-medium text-neutral-700">{subject.grade}</span>
                      </td>
                      <td className="px-5 py-2">
                        {subject.skills.length > 0 ? (
                          <div className="flex flex-wrap gap-1">
                            {subject.skills.map(skill => (
                              <Badge key={skill} variant="primary">{skill}</Badge>
                            ))}
                          </div>
                        ) : (
                          <span className="text-neutral-400 text-xs">
                            {subject.checksum_ok ? 'No matching skill' : 'Could not read this row'}
                          </span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </Card>
  );
}

/**
 * The acknowledgement a student gives before handing over a document.
 *
 * The wording comes from the server rather than from this file: it is the
 * text they are agreeing to, and a stale local copy would mean recording
 * consent to something they never read.
 */
function DocumentConsentPanel({
  notice,
  checked,
  onChange,
}: {
  notice: DocumentNotice | null;
  checked: boolean;
  onChange: (value: boolean) => void;
}) {
  if (!notice) {
    return (
      <div className="space-y-2 rounded-lg border border-neutral-200 bg-neutral-50 p-4">
        <div className="h-3 w-1/3 animate-pulse rounded bg-neutral-200" />
        <div className="h-3 w-full animate-pulse rounded bg-neutral-200" />
      </div>
    );
  }

  return (
    <div className="space-y-3 rounded-lg border border-amber-200 bg-amber-50/60 p-4 text-left">
      <div className="flex items-center gap-2">
        <ShieldCheck size={15} className="text-amber-600" />
        <p className="text-sm font-semibold text-neutral-800">{notice.heading}</p>
      </div>
      {toParagraphs(notice.body).map(paragraph => (
        <p key={paragraph} className="text-xs leading-relaxed text-neutral-600">
          {paragraph}
        </p>
      ))}
      <a
        href="/privacy-notice"
        target="_blank"
        rel="noopener noreferrer"
        className="inline-block text-xs font-semibold text-primary hover:underline"
      >
        Read the full Privacy Notice
      </a>
      <Checkbox
        checked={checked}
        onChange={e => onChange(e.target.checked)}
        label={notice.acknowledgement}
      />
    </div>
  );
}


// ─── Certificate upload ───────────────────────────────────────

/**
 * Adds one certificate with one or more self-declared skills.
 *
 * A single document routinely evidences several skills, so the form collects
 * a list of claims rather than one skill. Each claim carries the level the
 * student is asserting and is added to the skill profile immediately.
 *
 * Two kinds of proof are accepted because students hold them in two forms: a
 * downloaded PDF/image, or a credential URL from the issuing platform. The
 * backend requires exactly one of them, so the button stays disabled until at
 * least one skill and at least one proof are present.
 */
function CertificateUploadForm({
  skillOptions,
  uploadNotice,
  onUploaded,
}: {
  skillOptions: SkillOption[];
  uploadNotice: DocumentNotice | null;
  onUploaded: (message: { kind: 'ok' | 'err'; text: string }) => void;
}) {
  const [claims, setClaims] = useState<{ skillId: string; level: ProficiencyLevel }[]>([]);
  const [pendingSkill, setPendingSkill] = useState('');
  const [pendingLevel, setPendingLevel] = useState<ProficiencyLevel>('INTERMEDIATE');
  const [source, setSource] = useState('');
  const [certUrl, setCertUrl] = useState('');
  const [file, setFile] = useState<File | null>(null);
  // Acknowledged per submission, not once per account: the student is
  // consenting to *this* document being read, so it resets with the form.
  const [consentAck, setConsentAck] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const certInput = useRef<HTMLInputElement>(null);

  const canSubmit =
    claims.length > 0 && Boolean(file || certUrl.trim()) && consentAck
    && Boolean(uploadNotice) && !submitting;

  const addClaim = () => {
    if (!pendingSkill) return;
    // Refused rather than silently merged: two entries for one skill at two
    // levels is a claim the student has not decided on, and quietly keeping
    // the higher one would ask for a level they may not have meant.
    if (claims.some(claim => claim.skillId === pendingSkill)) return;
    if (claims.length >= MAX_CLAIMED_SKILLS) return;
    setClaims([...claims, { skillId: pendingSkill, level: pendingLevel }]);
    setPendingSkill('');
    setPendingLevel('INTERMEDIATE');
  };

  const removeClaim = (skillId: string) =>
    setClaims(claims.filter(claim => claim.skillId !== skillId));

  const skillName = (id: string) =>
    skillOptions.find(option => String(option.id) === id)?.skill_name ?? id;

  const reset = () => {
    setClaims([]);
    setPendingSkill('');
    setPendingLevel('INTERMEDIATE');
    setSource('');
    setCertUrl('');
    setFile(null);
    setConsentAck(false);
    if (certInput.current) certInput.current.value = '';
  };

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canSubmit) return;
    setSubmitting(true);

    const body = new FormData();
    // A JSON string, because multipart has no representation for a list of
    // objects and the request carries a file.
    body.append('skills', JSON.stringify(claims.map(claim => ({
      skill_id: Number(claim.skillId),
      claimed_level: claim.level,
    }))));
    if (source.trim()) body.append('source', source.trim());
    if (certUrl.trim()) body.append('cert_url', certUrl.trim());
    if (file) body.append('file', file);
    body.append('document_consent_ack', 'true');

    try {
      const res = await apiFetch('/api/resources/certificates/', { method: 'POST', body });
      const data = await res.json();
      if (res.ok) {
        reset();
        onUploaded({
          kind: 'ok',
          text: 'Certificate and self-declared skills added to your profile.',
        });
      } else {
        // DRF returns {field: [message]}; surface the first one rather than [object Object].
        const first = Object.values(data ?? {})[0];
        onUploaded({
          kind: 'err',
          text: Array.isArray(first) ? String(first[0]) : String(first ?? 'Upload failed.'),
        });
      }
    } catch {
      onUploaded({ kind: 'err', text: 'Upload failed. Please try again.' });
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Card className="p-5">
      <form onSubmit={submit} className="space-y-4">
        <div>
          <p className="font-medium text-neutral-800">Upload a certificate</p>
          <p className="text-sm text-neutral-500 mt-0.5">
            Attach the certificate file, or paste the credential URL your course
            platform issued.
          </p>
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <div className="sm:col-span-2 space-y-2">
            <span className="text-sm font-medium text-neutral-700">
              Skills this certificate proves <span className="text-red-500">*</span>
            </span>

            {claims.length > 0 && (
              <ul className="flex flex-wrap gap-2">
                {claims.map(claim => (
                  <li
                    key={claim.skillId}
                    className="inline-flex items-center gap-2 rounded-full bg-indigo-50
                               px-3 py-1.5 text-xs font-semibold text-primary"
                  >
                    {skillName(claim.skillId)}
                    <span className="font-normal text-primary/70">
                      {LEVEL_LABEL[claim.level]}
                    </span>
                    <button
                      type="button"
                      onClick={() => removeClaim(claim.skillId)}
                      className="text-primary/60 hover:text-danger"
                      aria-label={`Remove ${skillName(claim.skillId)}`}
                    >
                      <X size={12} />
                    </button>
                  </li>
                ))}
              </ul>
            )}

            <div className="grid grid-cols-1 gap-2 sm:grid-cols-[minmax(0,1fr)_9rem_auto]">
              <select
                value={pendingSkill}
                onChange={e => setPendingSkill(e.target.value)}
                className="h-10 w-full min-w-0 rounded-lg border border-neutral-200 px-3 text-sm
                           focus:border-primary focus:outline-none focus:ring-1 focus:ring-primary"
              >
                <option value="">Select a skill…</option>
                {skillOptions
                  .filter(skill => !claims.some(c => c.skillId === String(skill.id)))
                  .map(skill => (
                    <option key={skill.id} value={skill.id}>
                      {skill.skill_name}
                      {skill.skill_category ? ` — ${skill.skill_category}` : ''}
                    </option>
                  ))}
              </select>
              <select
                value={pendingLevel}
                onChange={e => setPendingLevel(e.target.value as ProficiencyLevel)}
                className="h-10 w-full min-w-0 rounded-lg border border-neutral-200 px-3 text-sm
                           focus:border-primary focus:outline-none focus:ring-1 focus:ring-primary"
              >
                {(Object.keys(LEVEL_LABEL) as ProficiencyLevel[]).map(level => (
                  <option key={level} value={level}>{LEVEL_LABEL[level]}</option>
                ))}
              </select>
              <Button
                type="button"
                variant="outline"
                onClick={addClaim}
                disabled={!pendingSkill || claims.length >= MAX_CLAIMED_SKILLS}
                className="h-10 shrink-0 whitespace-nowrap px-4"
              >
                <Plus size={14} /> Add
              </Button>
            </div>
            <p className="text-xs text-neutral-400">
              Choose the level you want to self-declare. It will be used in
              your skill profile and job recommendation matching immediately.
              {claims.length >= MAX_CLAIMED_SKILLS
                && ` Up to ${MAX_CLAIMED_SKILLS} skills per certificate.`}
            </p>
          </div>

          <label className="block">
            <span className="text-sm font-medium text-neutral-700">Issuer</span>
            <input
              type="text"
              value={source}
              onChange={e => setSource(e.target.value)}
              placeholder="Coursera, Microsoft Learn…"
              className="mt-1 h-10 w-full rounded-lg border border-neutral-200 px-3 text-sm
                         focus:border-primary focus:outline-none focus:ring-1 focus:ring-primary"
            />
          </label>
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <span className="text-sm font-medium text-neutral-700">Certificate file</span>
            <input
              ref={certInput}
              type="file"
              accept=".pdf,.png,.jpg,.jpeg"
              className="hidden"
              onChange={e => setFile(e.target.files?.[0] ?? null)}
            />
            {/* min-w-0 on the flex child, shrink-0 on the button: without
                both, a long filename squeezed the button until its own label
                wrapped onto two lines. */}
            <div className="mt-1 flex items-center gap-2">
              <Button type="button" variant="outline"
                      onClick={() => certInput.current?.click()}
                      className="h-10 shrink-0 whitespace-nowrap px-4">
                <Upload size={14} /> Choose
              </Button>
              <span className="min-w-0 flex-1 truncate text-sm text-neutral-500"
                    title={file ? file.name : undefined}>
                {file ? file.name : 'PDF, PNG or JPG · max 10MB'}
              </span>
            </div>
          </div>

          <label className="block">
            <span className="text-sm font-medium text-neutral-700">or credential URL</span>
            <input
              type="url"
              value={certUrl}
              onChange={e => setCertUrl(e.target.value)}
              placeholder="https://coursera.org/verify/…"
              className="mt-1 h-10 w-full rounded-lg border border-neutral-200 px-3 text-sm
                         focus:border-primary focus:outline-none focus:ring-1 focus:ring-primary"
            />
          </label>
        </div>


        {/* Acknowledged separately from the consent given at signup: this one
            is about the specific document being handed over. */}
        <DocumentConsentPanel
          notice={uploadNotice}
          checked={consentAck}
          onChange={setConsentAck}
        />

        <div className="flex items-center gap-3">
          <Button type="submit" disabled={!canSubmit} isLoading={submitting}>
            {submitting ? 'Adding…' : 'Add certificate and skills'}
          </Button>
          {claims.length === 0 && (
            <span className="text-xs text-neutral-400">Add at least one skill to submit.</span>
          )}
          {claims.length > 0 && !consentAck && (
            <span className="text-xs text-neutral-400">
              Acknowledge the verification notice to submit.
            </span>
          )}
        </div>
      </form>
    </Card>
  );
}


// ─── Section ─────────────────────────────────────────────────────────────────

/**
 * Skill Validation, rendered inside the student's profile.
 *
 * `onSkillsChanged` fires whenever a transcript, certificate or resume changes the
 * materialized StudentSkill rows so the surrounding portfolio can refresh.
 */
export function SkillValidation({ onSkillsChanged }: { onSkillsChanged?: () => void }) {
  const [tab, setTab] = useState<Tab>('transcripts');
  const [transcripts, setTranscripts] = useState<Transcript[]>([]);
  const [certificates, setCertificates] = useState<Certificate[]>([]);
  const [resumes, setResumes] = useState<ResumeImport[]>([]);
  const [parsedResume, setParsedResume] = useState<ParsedResume | null>(null);
  const [resumeClaims, setResumeClaims] = useState<
    { skillId: number; skillName: string; level: ProficiencyLevel | '' }[]
  >([]);
  const [isLoading, setIsLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [message, setMessage] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);

  const [skillOptions, setSkillOptions] = useState<SkillOption[]>([]);
  const [deletingId, setDeletingId] = useState<number | null>(null);
  // A transcript is an examination result and is the document most likely to
  // show an NRIC, so it is acknowledged before upload just like a certificate.
  const [transcriptConsent, setTranscriptConsent] = useState(false);
  const [resumeConsent, setResumeConsent] = useState(false);
  const [resumeUploading, setResumeUploading] = useState(false);
  const [resumeConfirming, setResumeConfirming] = useState(false);
  const [resumeDeleting, setResumeDeleting] = useState(false);
  const [resumeAccuracyDeclared, setResumeAccuracyDeclared] = useState(false);
  const [isLegacyResumeReview, setIsLegacyResumeReview] = useState(false);
  const { notice } = usePrivacyNotice();

  const fileInput = useRef<HTMLInputElement>(null);
  const resumeFileInput = useRef<HTMLInputElement>(null);

  const loadTranscripts = () =>
    apiFetch('/api/resources/skill-validation/transcripts/')
      .then(r => r.json())
      .then((data: Transcript[]) => setTranscripts(Array.isArray(data) ? data : []))
      .catch(() => {});

  const openCertificate = async (cert: Certificate) => {
    try {
      const res = await apiFetch(`/api/resources/certificates/${cert.id}/file/`);
      if (!res.ok) {
        setMessage({ kind: 'err', text: 'Could not open this certificate.' });
        return;
      }
      const url = URL.createObjectURL(await res.blob());
      window.open(url, '_blank');
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
    } catch {
      setMessage({ kind: 'err', text: 'Could not open this certificate.' });
    }
  };

  const loadCertificates = () =>
    apiFetch('/api/resources/certificates/')
      .then(r => r.json())
      .then((data: Certificate[]) => setCertificates(Array.isArray(data) ? data : []))
      .catch(() => {});

  const loadResumes = () =>
    apiFetch('/api/resources/skill-validation/resumes/')
      .then(r => r.json())
      .then((data: ResumeImport[]) => setResumes(Array.isArray(data) ? data : []))
      .catch(() => {});

  /**
   * Remove a self-declared certificate and recalculate its covered skills.
   */
  const deleteCertificate = async (id: number) => {
    setDeletingId(id);
    try {
      const res = await apiFetch(`/api/resources/certificates/${id}/`, { method: 'DELETE' });
      if (res.ok) {
        setCertificates(prev => prev.filter(c => c.id !== id));
        setMessage({ kind: 'ok', text: 'Certificate removed and your skills recalculated.' });
        onSkillsChanged?.();
      } else {
        setMessage({ kind: 'err', text: 'This submission could not be withdrawn.' });
      }
    } catch {
      setMessage({ kind: 'err', text: 'This submission could not be withdrawn.' });
    } finally {
      setDeletingId(null);
    }
  };

  const parseResume = async (file: File) => {
    setResumeUploading(true);
    setMessage(null);
    const body = new FormData();
    body.append('file', file);
    body.append('document_consent_ack', 'true');

    try {
      const res = await apiFetch('/api/resources/skill-validation/resumes/', {
        method: 'POST',
        body,
      });
      const data = await res.json();
      if (!res.ok) {
        setMessage({
          kind: 'err',
          text: readableApiError(data, 'This resume could not be read.'),
        });
        return;
      }
      const parsed = data as ParsedResume;
      setParsedResume(parsed);
      setResumeClaims(parsed.skills.map(skill => ({
        skillId: skill.skill_id,
        skillName: skill.skill_name,
        level: '',
      })));
      setResumeAccuracyDeclared(false);
      setIsLegacyResumeReview(false);
      setMessage({ kind: 'ok', text: parsed.detail });
    } catch {
      setMessage({ kind: 'err', text: 'Resume upload failed. Please try again.' });
    } finally {
      setResumeUploading(false);
      setResumeConsent(false);
      if (resumeFileInput.current) resumeFileInput.current.value = '';
    }
  };

  const confirmResume = async () => {
    if (!parsedResume || resumeClaims.length === 0
        || resumeClaims.some(claim => !claim.level)
        || !resumeAccuracyDeclared) return;
    setResumeConfirming(true);
    setMessage(null);
    try {
      const res = await apiFetch(
        `/api/resources/skill-validation/resumes/${parsedResume.id}/confirm/`,
        {
          method: 'POST',
          body: JSON.stringify({
            skills: resumeClaims.map(claim => ({
              skill_id: claim.skillId,
              claimed_level: claim.level as ProficiencyLevel,
            })),
            accuracy_declaration_ack: true,
          }),
        },
      );
      const data = await res.json();
      if (!res.ok) {
        setMessage({
          kind: 'err',
          text: readableApiError(data, 'Skills could not be updated.'),
        });
        return;
      }
      setParsedResume(null);
      setResumeClaims([]);
      setResumeAccuracyDeclared(false);
      setIsLegacyResumeReview(false);
      setMessage({ kind: 'ok', text: data.detail || 'Resume skills added to your profile.' });
      await loadResumes();
      onSkillsChanged?.();
    } catch {
      setMessage({ kind: 'err', text: 'Skills could not be updated. Please try again.' });
    } finally {
      setResumeConfirming(false);
    }
  };

  const removeResume = async (id: number) => {
    setResumeDeleting(true);
    setMessage(null);
    try {
      const res = await apiFetch(`/api/resources/skill-validation/resumes/${id}/`, {
        method: 'DELETE',
      });
      if (!res.ok) {
        setMessage({ kind: 'err', text: 'Resume skills could not be removed.' });
        return;
      }
      setResumes([]);
      setMessage({ kind: 'ok', text: 'Resume skills removed and your profile recalculated.' });
      onSkillsChanged?.();
    } catch {
      setMessage({ kind: 'err', text: 'Resume skills could not be removed.' });
    } finally {
      setResumeDeleting(false);
    }
  };

  const discardResumeDraft = async () => {
    if (!parsedResume) return;
    try {
      if (!isLegacyResumeReview) {
        await apiFetch(`/api/resources/skill-validation/resumes/${parsedResume.id}/`, {
          method: 'DELETE',
        });
      }
    } finally {
      // The PDF was already deleted by the server. Clearing this local draft
      // simply discards the extracted suggestions the student did not confirm.
      setParsedResume(null);
      setResumeClaims([]);
      setResumeAccuracyDeclared(false);
      setIsLegacyResumeReview(false);
      setMessage(null);
    }
  };

  const reviewLegacyResume = (resume: ResumeImport) => {
    setParsedResume({
      id: resume.id,
      original_name: resume.original_name,
      detail: 'Review every skill level and accept the accuracy declaration.',
      skills: resume.skill_evidence.map(evidence => ({
        skill_id: evidence.skill_id,
        skill_name: evidence.skill,
        skill_category: '',
      })),
    });
    setResumeClaims(resume.skill_evidence.map(evidence => ({
      skillId: evidence.skill_id,
      skillName: evidence.skill,
      level: '',
    })));
    setResumeAccuracyDeclared(false);
    setIsLegacyResumeReview(true);
    setMessage(null);
  };

  useEffect(() => {
    Promise.all([loadTranscripts(), loadCertificates(), loadResumes()])
      .finally(() => setIsLoading(false));
    // The skill must be a real Skill row, not free text, or the certificate
    // could never be matched to a gap the student is trying to close.
    apiFetch('/api/scrape-jobs/skills/')
      .then(r => r.json())
      .then((data: SkillOption[]) => setSkillOptions(Array.isArray(data) ? data : []))
      .catch(() => {});
  }, []);

  const handleTranscriptUpload = async (file: File) => {
    setUploading(true);
    setMessage(null);

    const body = new FormData();
    body.append('file', file);
    body.append('document_consent_ack', 'true');

    try {
      const res = await apiFetch('/api/resources/skill-validation/transcripts/', {
        method: 'POST',
        body,
      });
      const data = await res.json();

      if (res.ok) {
        setMessage({ kind: 'ok', text: data.detail ?? 'Transcript verified.' });
        // Only when skills were actually applied. A transcript left pending
        // changes nothing, and refreshing then would imply otherwise.
        if (data.verification_status === 'AUTO_VERIFIED'
            || data.verification_status === 'MANUALLY_VERIFIED') {
          onSkillsChanged?.();
        }
      } else {
        // A refused upload leaves no record: the backend deletes the row and
        // returns only the reason, so there is nothing to list and the
        // student sees a message rather than a failed submission sitting in
        // their history.
        setMessage({ kind: 'err', text: data.detail || 'Upload failed.' });
      }
      await loadTranscripts();
    } catch {
      setMessage({ kind: 'err', text: 'Upload failed. Please try again.' });
    } finally {
      setUploading(false);
      if (fileInput.current) fileInput.current.value = '';
    }
  };

  return (
    <Card className="p-6">
      <div className="space-y-6">
        <div>
          <h3 className="text-lg font-bold text-neutral-900 flex items-center gap-2">
            <ShieldCheck size={20} className="text-primary" /> Skill Validation
          </h3>
          <p className="text-sm text-neutral-500 mt-1">
            Build your skill profile from examination results, resumes or self-declared certificates.
          </p>
        </div>

        {/* Tabs */}
        <div className="flex flex-wrap gap-1 border-b border-neutral-200">
          {([
            { key: 'transcripts',  label: 'Exam Results', icon: FileText, count: transcripts.length },
            { key: 'resumes',      label: 'Resume',       icon: FileText, count: resumes.length },
            { key: 'certificates', label: 'Certificates', icon: Award,    count: certificates.length },
          ] as const).map(({ key, label, icon: Icon, count }) => (
            <button
              key={key}
              onClick={() => setTab(key)}
              className={cn(
                'flex items-center gap-2 px-4 py-2.5 text-sm font-medium border-b-2 -mb-px transition-colors',
                tab === key
                  ? 'border-primary text-primary'
                  : 'border-transparent text-neutral-500 hover:text-neutral-800'
              )}
            >
              <Icon size={16} /> {label}
              {count > 0 && <span className="text-xs text-neutral-400">({count})</span>}
            </button>
          ))}
        </div>

        {message && (
          <div className={cn(
            'rounded-lg p-4 text-sm border',
            message.kind === 'ok'
              ? 'bg-emerald-50 border-emerald-100 text-emerald-800'
              : 'bg-red-50 border-red-100 text-red-700'
          )}>
            {message.text}
          </div>
        )}

        {/* ─── Exam results ─────────────────────────────────────────────── */}
        {tab === 'transcripts' && (
          <div className="space-y-4">
            <Card className="border-dashed border-2 border-neutral-200 bg-neutral-50/50 text-center py-8">
              <Upload size={22} className="mx-auto text-neutral-400" />
              <p className="mt-3 font-medium text-neutral-800">Upload your academic transcript</p>
              <p className="text-sm text-neutral-500 mt-1 max-w-md mx-auto">
                Your subjects and grades are read automatically and matched to
                skills, which are added to your profile straight away. The PDF is
                deleted as soon as it has been read — only the subjects, grades
                and skills are kept.
              </p>
              <input
                ref={fileInput}
                type="file"
                accept="application/pdf"
                className="hidden"
                onChange={e => {
                  const file = e.target.files?.[0];
                  if (file) handleTranscriptUpload(file);
                }}
              />
              <div className="mx-auto mt-5 max-w-md">
                <DocumentConsentPanel
                  notice={notice?.transcript_notice ?? null}
                  checked={transcriptConsent}
                  onChange={setTranscriptConsent}
                />
              </div>

              <Button
                className="mt-4 mx-auto"
                onClick={() => fileInput.current?.click()}
                isLoading={uploading}
                disabled={!transcriptConsent || !notice || uploading}
              >
                {uploading ? 'Reading transcript…' : 'Choose PDF'}
              </Button>
              {!transcriptConsent && (
                <p className="mt-2 text-xs text-neutral-400">
                  Acknowledge the notice above to upload.
                </p>
              )}
            </Card>

            {isLoading ? (
              <p className="text-sm text-neutral-500 py-4">Loading…</p>
            ) : transcripts.length === 0 ? (
              <p className="text-sm text-neutral-500 py-4 text-center">
                You have not uploaded any examination results yet.
              </p>
            ) : (
              transcripts.map(t => <TranscriptCard key={t.id} transcript={t} />)
            )}
          </div>
        )}

        {/* Resume skills */}
        {tab === 'resumes' && (
          <div className="space-y-4">
            <div className="rounded-lg border border-neutral-100 bg-neutral-50 p-4 text-sm text-neutral-500">
              Skills confirmed from your resume are self-declared and update your profile,
              skill gaps and job matching immediately. The PDF is deleted after it is read.
            </div>

            <Card className="border-dashed border-2 border-neutral-200 bg-neutral-50/50 text-center py-8">
              <Upload size={22} className="mx-auto text-neutral-400" />
              <p className="mt-3 font-medium text-neutral-800">Upload your resume</p>
              <p className="text-sm text-neutral-500 mt-1 max-w-md mx-auto">
                Upload a text-based PDF. Review the recognised skills and choose your
                level before they are added to your profile.
              </p>
              <input
                ref={resumeFileInput}
                type="file"
                accept="application/pdf"
                className="hidden"
                onChange={e => {
                  const file = e.target.files?.[0];
                  if (file) parseResume(file);
                }}
              />
              <div className="mx-auto mt-5 max-w-md">
                <DocumentConsentPanel
                  notice={notice?.resume_notice ?? null}
                  checked={resumeConsent}
                  onChange={setResumeConsent}
                />
              </div>
              <Button
                className="mt-4 mx-auto"
                onClick={() => resumeFileInput.current?.click()}
                isLoading={resumeUploading}
                disabled={!resumeConsent || !notice?.resume_notice || resumeUploading
                  || Boolean(parsedResume)}
              >
                {resumeUploading
                  ? 'Reading resume…'
                  : parsedResume
                    ? 'Finish reviewing the resume below'
                    : 'Choose PDF'}
              </Button>
            </Card>

            {parsedResume && (
              <Card className="p-5">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <p className="font-semibold text-neutral-900">Review recognised skills</p>
                    <p className="mt-1 text-sm text-neutral-500">
                      Remove anything incorrect and explicitly choose a level for every skill you keep.
                    </p>
                  </div>
                  <Badge variant="primary">SELF-DECLARED</Badge>
                </div>
                <ul className="mt-4 space-y-2">
                  {resumeClaims.map(claim => (
                    <li key={claim.skillId}
                        className="flex flex-wrap items-center gap-3 rounded-lg border border-neutral-100 p-3">
                      <span className="min-w-0 flex-1 font-medium text-neutral-800">
                        {claim.skillName}
                      </span>
                      <select
                        aria-label={`Level for ${claim.skillName}`}
                        value={claim.level}
                        onChange={e => setResumeClaims(current => current.map(item =>
                          item.skillId === claim.skillId
                            ? { ...item, level: e.target.value as ProficiencyLevel | '' }
                            : item))}
                        className="h-9 rounded-lg border border-neutral-200 px-3 text-sm focus:border-primary focus:outline-none"
                      >
                        <option value="" disabled>Select your proficiency</option>
                        {(Object.keys(LEVEL_LABEL) as ProficiencyLevel[]).map(level => (
                          <option key={level} value={level}>{LEVEL_LABEL[level]}</option>
                        ))}
                      </select>
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        className="text-danger border-danger/30 hover:bg-danger/5"
                        onClick={() => setResumeClaims(current =>
                          current.filter(item => item.skillId !== claim.skillId))}
                      >
                        <X size={14} /> Remove
                      </Button>
                    </li>
                  ))}
                </ul>
                <div className="mt-4 rounded-lg border border-neutral-200 bg-neutral-50 p-4">
                  <p className="text-xs font-semibold uppercase tracking-wide text-neutral-600">
                    Proficiency guide
                  </p>
                  <ul className="mt-2 space-y-1.5 text-xs text-neutral-600">
                    {(Object.keys(LEVEL_LABEL) as ProficiencyLevel[]).map(level => (
                      <li key={level}>
                        <span className="font-semibold text-neutral-800">{LEVEL_LABEL[level]}:</span>{' '}
                        {LEVEL_DESCRIPTION[level]}
                      </li>
                    ))}
                  </ul>
                </div>
                {notice?.resume_notice && (
                  <div className="mt-4 rounded-lg border border-indigo-200 bg-indigo-50/50 p-4">
                    <Checkbox
                      checked={resumeAccuracyDeclared}
                      onChange={event => setResumeAccuracyDeclared(event.target.checked)}
                      label={notice.resume_notice.accuracy_declaration}
                    />
                  </div>
                )}
                <div className="mt-4 flex flex-wrap items-center gap-3">
                  <Button
                    type="button"
                    onClick={confirmResume}
                    isLoading={resumeConfirming}
                    disabled={
                      resumeClaims.length === 0
                      || resumeClaims.some(claim => !claim.level)
                      || !resumeAccuracyDeclared
                      || !notice?.resume_notice
                      || resumeConfirming
                    }
                  >
                    {resumeConfirming ? 'Updating…' : 'Confirm and update skillset'}
                  </Button>
                  <Button
                    type="button"
                    variant="outline"
                    disabled={resumeConfirming}
                    onClick={discardResumeDraft}
                  >
                    Cancel
                  </Button>
                </div>
              </Card>
            )}

            {!parsedResume && !isLoading && resumes.length === 0 && (
              <p className="py-4 text-center text-sm text-neutral-500">
                You have not confirmed skills from a resume yet.
              </p>
            )}

            {resumes.map(resume => (
              <Card key={resume.id} className="flex flex-col gap-4 p-5 sm:flex-row sm:items-center">
                <div className="flex-1 min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <p className="font-medium text-neutral-900 truncate">
                      {resume.original_name || 'Resume'}
                    </p>
                    <Badge variant="primary">SELF-DECLARED</Badge>
                  </div>
                  <p className="mt-0.5 text-sm text-neutral-500">
                    Confirmed {formatDate(resume.confirmed_at || resume.uploaded_time)}
                  </p>
                  <ul className="mt-2 flex flex-wrap gap-1.5">
                    {resume.skill_evidence.map(evidence => (
                      <li key={evidence.id}
                          className="rounded-full bg-indigo-50 px-2.5 py-1 text-[11px] font-semibold text-primary">
                        {evidence.skill}{' '}
                        <span className="font-normal">{LEVEL_LABEL[evidence.claimed_level]}</span>
                      </li>
                    ))}
                  </ul>
                  {!resume.accuracy_declaration_recorded && (
                    <div className="mt-3 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
                      This resume was confirmed before the accuracy declaration was introduced.
                      Review every level and declare it again before relying on it as an explicit claim.
                    </div>
                  )}
                </div>
                {!resume.accuracy_declaration_recorded && (
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={resumeDeleting}
                    onClick={() => reviewLegacyResume(resume)}
                  >
                    Review levels
                  </Button>
                )}
                <Button
                  size="sm"
                  variant="outline"
                  className="text-danger border-danger/30 hover:bg-danger/5"
                  disabled={resumeDeleting}
                  onClick={() => removeResume(resume.id)}
                >
                  <Trash2 size={14} />
                  {resumeDeleting ? 'Removing…' : 'Remove'}
                </Button>
              </Card>
            ))}
          </div>
        )}

        {/* ─── Certificates ─────────────────────────────────────────────── */}
        {tab === 'certificates' && (
          <div className="space-y-3">
            <div className="text-sm text-neutral-500 bg-neutral-50 border border-neutral-100 rounded-lg p-4">
              Add the skills you earned from an external certificate. They are
              self-declared and are used in your profile and job matching immediately;
              MomentumQuest does not verify them with the issuer.
            </div>

            <CertificateUploadForm
              skillOptions={skillOptions}
              uploadNotice={notice?.upload_notice ?? null}
              onUploaded={result => {
                setMessage(result);
                if (result.kind === 'ok') {
                  loadCertificates();
                  onSkillsChanged?.();
                }
              }}
            />

            {isLoading ? (
              <p className="text-sm text-neutral-500 py-4">Loading…</p>
            ) : certificates.length === 0 ? (
              <p className="text-sm text-neutral-500 py-4 text-center">
                You have not uploaded any certificates yet.
              </p>
            ) : (
              certificates.map(cert => {
                const badge = STATUS_BADGE[cert.verified_status] ?? STATUS_BADGE.PENDING;
                const Icon = badge.icon;
                return (
                  <Card key={cert.id} className="flex flex-col sm:flex-row sm:items-center gap-4 p-5">
                    <div className="h-10 w-10 rounded-lg bg-amber-50 flex items-center justify-center shrink-0">
                      <Award size={18} className="text-amber-600" />
                    </div>
                    <div className="flex-1 min-w-0">
                      <p className="font-medium text-neutral-900 truncate">
                        {cert.certificate_name || cert.source || 'Certificate'}
                      </p>
                      <p className="text-sm text-neutral-500 mt-0.5">
                        {cert.source || cert.original_name || 'External course'}
                        {' · '}{formatDate(cert.uploaded_time)}
                      </p>
                      {/* One certificate, one row, with a badge per claim --
                          the same document is not listed once per skill. */}
                      {cert.skill_evidence.length > 0 && (
                        <ul className="mt-2 flex flex-wrap gap-1.5">
                          {cert.skill_evidence.map(evidence => (
                            <li
                              key={evidence.id}
                              className={cn(
                                'inline-flex items-center gap-1 rounded-full px-2.5 py-1',
                                'text-[11px] font-semibold',
                                evidence.review_status === 'SELF_DECLARED'
                                  ? 'bg-indigo-50 text-primary'
                                  : evidence.review_status === 'APPROVED'
                                  ? 'bg-emerald-50 text-emerald-700'
                                  : evidence.review_status === 'REJECTED'
                                    ? 'bg-neutral-100 text-neutral-400 line-through'
                                    : 'bg-amber-50 text-amber-700'
                              )}
                              title={evidence.review_note || undefined}
                            >
                              {evidence.skill}
                              <span className="font-normal">
                                {evidence.granted_level
                                  ? LEVEL_LABEL[evidence.granted_level]
                                  : `claimed ${LEVEL_LABEL[evidence.claimed_level]}`}
                              </span>
                            </li>
                          ))}
                        </ul>
                      )}
                      {cert.rejection_message && (
                        <p className="mt-1.5 text-xs leading-relaxed text-danger">
                          {cert.rejection_message}
                        </p>
                      )}
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                      <Badge variant={badge.variant} className="inline-flex items-center gap-1">
                        <Icon size={12} />
                        {cert.verified_status === 'SELF_DECLARED'
                          ? 'SELF-DECLARED'
                          : cert.verified_status}
                      </Badge>
                      {cert.has_file ? (
                        <Button size="sm" variant="outline" onClick={() => openCertificate(cert)}>
                          <ExternalLink size={14} /> View
                        </Button>
                      ) : cert.cert_url ? (
                        <a href={cert.cert_url} target="_blank" rel="noopener noreferrer">
                          <Button size="sm" variant="outline">
                            <ExternalLink size={14} /> View
                          </Button>
                        </a>
                      ) : null}
                      {(cert.verified_status === 'PENDING'
                        || cert.verified_status === 'SELF_DECLARED') && (
                        <Button
                          size="sm"
                          variant="outline"
                          className="text-danger border-danger/30 hover:bg-danger/5"
                          disabled={deletingId === cert.id}
                          onClick={() => deleteCertificate(cert.id)}
                        >
                          <Trash2 size={14} />
                          {deletingId === cert.id ? 'Removing…' : 'Remove'}
                        </Button>
                      )}
                    </div>
                  </Card>
                );
              })
            )}
          </div>
        )}
      </div>
    </Card>
  );
}
