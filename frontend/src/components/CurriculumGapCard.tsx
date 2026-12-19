'use client';

import { useEffect, useState } from 'react';
import { GraduationCap } from 'lucide-react';

import { Card } from '@/src/components/ui';
import { apiFetch } from '@/src/lib/apiFetch';

interface GapSkill {
  skill: string;
  category: string;
  /** Weighted share of adverts asking for it: required 1, preferred 0.5. */
  demand_percentage: number;
  advert_count: number;
  courses: string[];
}

interface CurriculumGap {
  window_days: number;
  window_start: string;
  window_end: string;
  advert_count: number;
  high_demand_threshold: number;
  low_demand_threshold: number;
  summary: {
    courses: number;
    courses_with_synopsis: number;
    taught_skills: number;
    high_demand_skills: number;
    covered: number;
    gaps: number;
    coverage_percentage: number | null;
  };
  gaps: GapSkill[];
  covered: GapSkill[];
  low_demand_taught: GapSkill[];
  pending_review_skills: string[];
}

const formatDate = (iso: string) =>
  new Date(iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });

/** One ranked list of skills, each with a thin bar on the list's own scale. */
function DemandList({ rows, scaleMax, empty, showCourses }: {
  rows: GapSkill[]; scaleMax: number; empty: string; showCourses?: boolean;
}) {
  if (rows.length === 0) {
    return <p className="text-xs font-semibold text-neutral-400 py-6 text-center">{empty}</p>;
  }
  return (
    <ol className="space-y-2.5">
      {rows.map(row => {
        const width = scaleMax > 0 ? Math.max((row.demand_percentage / scaleMax) * 100, 1) : 0;
        const tip = `${row.skill}: ${row.demand_percentage}% weighted demand, `
          + `in ${row.advert_count} advert${row.advert_count === 1 ? '' : 's'}`
          + (row.courses.length ? `\nTaught in: ${row.courses.join(', ')}` : '\nNot taught by any course');
        return (
          <li key={row.skill} title={tip} className="group">
            <div className="flex items-baseline justify-between gap-3">
              <span className="text-xs font-bold text-neutral-900 truncate">{row.skill}</span>
              <span className="text-xs font-semibold text-neutral-600 tabular-nums shrink-0">
                {row.demand_percentage.toFixed(1)}%
              </span>
            </div>
            <div className="mt-1 h-1.5 w-full rounded-full bg-neutral-100">
              <div className="h-1.5 rounded-full bg-primary group-hover:opacity-80 transition-opacity"
                style={{ width: `${width}%` }} />
            </div>
            {showCourses && row.courses.length > 0 && (
              <p className="mt-1 text-[10px] font-medium text-neutral-500 truncate">
                {row.courses.join(' · ')}
              </p>
            )}
          </li>
        );
      })}
    </ol>
  );
}

export default function CurriculumGapCard() {
  const [data, setData] = useState<CurriculumGap | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    apiFetch('/api/dashboard/admin/curriculum-gap/')
      .then(r => (r.ok ? r.json() : Promise.reject()))
      .then(setData)
      .catch(() => setFailed(true));
  }, []);

  if (failed) {
    return (
      <Card className="p-6">
        <h3 className="text-lg font-bold text-neutral-900">Curriculum vs Industry Skill Gap</h3>
        <p className="text-sm text-neutral-500 mt-2">The skill gap could not be loaded.</p>
      </Card>
    );
  }

  if (!data) {
    return (
      <Card className="p-6 space-y-4">
        <div className="h-6 w-64 bg-neutral-100 animate-pulse rounded" />
        <div className="h-40 bg-neutral-100 animate-pulse rounded-xl" />
      </Card>
    );
  }

  const { summary } = data;
  // Both lists of high-demand skills share one scale, so a bar in one is
  // comparable with a bar in the other.
  const highScale = Math.max(0, ...data.gaps.map(r => r.demand_percentage),
    ...data.covered.map(r => r.demand_percentage));
  const lowScale = data.low_demand_threshold;

  const tiles = [
    {
      label: 'Coverage',
      value: summary.coverage_percentage === null ? '—' : `${summary.coverage_percentage}%`,
      note: `${summary.covered} of ${summary.high_demand_skills} high-demand skills taught`,
    },
    { label: 'Skill gaps', value: summary.gaps, note: 'High demand, no course teaches it' },
    { label: 'Skills taught', value: summary.taught_skills, note: `Across ${summary.courses} courses` },
    {
      label: 'From synopsis',
      value: `${summary.courses_with_synopsis}/${summary.courses}`,
      note: 'Courses with skills read by Gemini',
    },
  ];

  return (
    <Card className="p-6">
      <div className="flex items-start gap-3 mb-5">
        <div className="w-10 h-10 bg-indigo-50 text-primary rounded-lg flex items-center justify-center shrink-0">
          <GraduationCap size={18} />
        </div>
        <div>
          <h3 className="text-lg font-bold text-neutral-900">Curriculum vs Industry Skill Gap</h3>
          <p className="text-xs text-neutral-500 mt-0.5">
            Skills asked for in at least {data.high_demand_threshold}% of the{' '}
            {data.advert_count.toLocaleString()} adverts posted {formatDate(data.window_start)} –{' '}
            {formatDate(data.window_end)}, compared with the skills your courses teach.
            Required skills count fully, preferred ones half. Soft skills are left out.
          </p>
        </div>
      </div>

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 mb-6">
        {tiles.map(tile => (
          <div key={tile.label} className="p-3 bg-neutral-50 rounded-xl border border-neutral-100">
            <p className="text-[10px] font-black text-neutral-400 uppercase tracking-widest">{tile.label}</p>
            <p className="text-xl font-black text-neutral-900 mt-0.5 tabular-nums">{tile.value}</p>
            <p className="text-[10px] font-semibold text-neutral-400 mt-0.5">{tile.note}</p>
          </div>
        ))}
      </div>

      <div className="grid md:grid-cols-2 gap-6">
        <section>
          <h4 className="text-sm font-bold text-neutral-900">In demand, not taught</h4>
          <p className="text-[11px] text-neutral-500 mb-3">
            Share of adverts asking for the skill. No course in Manage Courses teaches these.
          </p>
          <div className="max-h-96 overflow-y-auto pr-1">
            <DemandList rows={data.gaps} scaleMax={highScale}
              empty="Every high-demand skill is taught by at least one course." />
          </div>
        </section>

        <section>
          <h4 className="text-sm font-bold text-neutral-900">Taught, low demand</h4>
          <p className="text-[11px] text-neutral-500 mb-3">
            Course skills in under {data.low_demand_threshold}% of adverts, with the courses teaching them.
          </p>
          <div className="max-h-96 overflow-y-auto pr-1">
            <DemandList rows={data.low_demand_taught} scaleMax={lowScale} showCourses
              empty="No taught skill falls below the low-demand line." />
          </div>
        </section>
      </div>

      {data.covered.length > 0 && (
        <section className="mt-6">
          <h4 className="text-sm font-bold text-neutral-900 mb-2">In demand and taught</h4>
          <div className="flex flex-wrap gap-1.5">
            {data.covered.map(row => (
              <span key={row.skill} title={`Taught in: ${row.courses.join(', ')}`}
                className="px-2 py-0.5 bg-indigo-50 text-neutral-700 rounded-full text-[11px] font-semibold">
                {row.skill} <span className="text-neutral-500 tabular-nums">{row.demand_percentage.toFixed(1)}%</span>
              </span>
            ))}
          </div>
        </section>
      )}

      {data.pending_review_skills.length > 0 && (
        <p className="mt-5 text-[11px] text-neutral-500">
          Not counted until reviewed in the skill catalogue: {data.pending_review_skills.join(', ')}.
        </p>
      )}
    </Card>
  );
}
