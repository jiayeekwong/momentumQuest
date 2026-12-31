"""Compare Gemini's extracted skills with the checked labels, advert by advert.

    python scrape_jobs/testing/evaluate_gemini_skills.py --agreement
    python scrape_jobs/testing/evaluate_gemini_skills.py
    python scrape_jobs/testing/evaluate_gemini_skills.py --set final --runs 3

Only rows marked Done? = Yes are scored. The Tuning adverts are the default, so
the Final ones are not looked at until the prompt has stopped changing.

Each advert is scored twice: on Gemini's own answer, and on what the pipeline
would store after the catalogue and Stack Overflow checks. A skill lost between
the two is the check's doing, not Gemini's.

Nothing is written to the database: the session is opened read-only. Answers
are kept in results/gemini_answers.json as they arrive, so a run that stops
half way continues without paying for the same adverts again.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
from collections import Counter, namedtuple
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_FILE = HERE / "gemini_skill_labelling_ai_draft.xlsx"
RESULTS = HERE / "results"
STATUSES = ("REQUIRED", "PREFERRED", "ROLE_IMPLIED")
RANK = {status: -position for position, status in enumerate(STATUSES)}
LABEL_COLUMNS = {"REQUIRED": 3, "PREFERRED": 4, "ROLE_IMPLIED": 5}
DONE_COLUMN = 6

Score = namedtuple("Score", "correct extra missed status_right")


# --------------------------------------------------------------- scoring

def plain_key(name):
    return re.sub(r"[^\w+#]", "", str(name or "").casefold())


def split_skills(cell):
    return [part.strip() for part in re.split(r"[;\n]", str(cell or ""))
            if part.strip()]


def collapse(pairs, key):
    """{key: (name, status)}, one entry per skill, the strongest status kept."""
    kept = {}
    for name, status in pairs:
        at = key(name)
        if at and (at not in kept or RANK[status] > RANK[kept[at][1]]):
            kept[at] = (name, status)
    return kept


def score(expected, actual):
    correct = sorted(set(expected) & set(actual))
    return Score(
        correct=correct,
        extra=sorted(set(actual) - set(expected)),
        missed=sorted(set(expected) - set(actual)),
        status_right=[k for k in correct if expected[k][1] == actual[k][1]],
    )


def totals(scores):
    """Precision, recall, F1 and status accuracy over every skill together.

    None where nothing could be measured, which is not the same as zero.
    """
    correct = sum(len(s.correct) for s in scores)
    extra = sum(len(s.extra) for s in scores)
    missed = sum(len(s.missed) for s in scores)
    right = sum(len(s.status_right) for s in scores)

    def share(part, whole):
        return part / whole if whole else None

    return {
        "adverts": len(scores), "correct": correct, "extra": extra,
        "missed": missed,
        "precision": share(correct, correct + extra),
        "recall": share(correct, correct + missed),
        "f1": share(2 * correct, 2 * correct + extra + missed),
        "status_accuracy": share(right, correct),
    }


def percent(value):
    return "n/a" if value is None else f"{value:.1%}"


# ------------------------------------------------------------- workbook

def read_workbook(path):
    from openpyxl import load_workbook

    book = load_workbook(path, data_only=True)

    def labels(sheet):
        rows, unfinished = {}, []
        for row in book[sheet].iter_rows(min_row=2, values_only=True):
            if not row[0]:
                continue
            if str(row[DONE_COLUMN - 1] or "").strip().lower() != "yes":
                unfinished.append(row[0])
                continue
            rows[row[0]] = [
                (name, status) for status, column in LABEL_COLUMNS.items()
                for name in split_skills(row[column - 1])]
        return rows, unfinished

    info = {
        row[0]: {"listing": row[1], "set": row[2], "kind": row[3],
                 "sha": row[6]}
        for row in book["Advert info"].iter_rows(min_row=2, values_only=True)
        if row[0]}
    titles = {row[0]: row[1] for row in
              book["Label here"].iter_rows(min_row=2, values_only=True)
              if row[0]}
    # Optional: two names a person has ruled to be one skill.
    same = {}
    if "Same skill" in book.sheetnames:
        for row in book["Same skill"].iter_rows(min_row=2, values_only=True):
            if row[0] and row[1]:
                same[plain_key(row[0])] = str(row[1])
    return labels("Label here"), labels("Second person"), info, titles, same


# --------------------------------------------------------------- Gemini

def start_django():
    # Read by libpq for every connection, so a stray write fails loudly.
    os.environ["PGOPTIONS"] = "-c default_transaction_read_only=on"
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    sys.path.insert(0, str(HERE.parents[1]))
    import django
    django.setup()
    from django.db import connection
    with connection.cursor() as cursor:
        cursor.execute("SHOW default_transaction_read_only")
        if cursor.fetchone()[0] != "on":
            sys.exit("The database session is not read-only. Stopping.")


class SavedAnswers:
    def __init__(self, path, model):
        from scrape_jobs.gemini_skill_extractor import GeminiSkillExtractor

        self.path = path
        self.data = (json.loads(path.read_text(encoding="utf-8"))
                     if path.exists() else {})
        prompt = (GeminiSkillExtractor._INSTRUCTIONS
                  + json.dumps(GeminiSkillExtractor._SCHEMA, sort_keys=True))
        self.version = f"{model}|{hashlib.sha256(prompt.encode()).hexdigest()[:12]}"

    def key(self, text, run):
        return f"{self.version}|{hashlib.sha256(text.encode()).hexdigest()}|{run}"

    def get(self, text, run):
        return self.data.get(self.key(text, run))

    def put(self, text, run, mentions):
        self.data[self.key(text, run)] = mentions
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.data, ensure_ascii=False),
                             encoding="utf-8")
        temporary.replace(self.path)


def ask_gemini(text):
    from scrape_jobs.gemini_skill_extractor import (
        GeminiExtractionError, GeminiSkillExtractor)

    for wait in (15, 45, None):
        try:
            return [asdict(m) for m in GeminiSkillExtractor().extract(text)]
        except GeminiExtractionError as exc:
            if wait is None:
                raise RuntimeError(f"{exc} {exc.__cause__ or ''}".strip()) from exc
            time.sleep(wait)


def collect(texts, runs, answers, workers):
    """Every (test id, run) answered, from file or from Gemini."""
    from django.db import connection
    from scrape_jobs.gemini_skill_extractor import _known_vocabulary

    # Filled here, once, so the worker threads never touch the database.
    if not _known_vocabulary()[0]:
        sys.exit("The skill vocabulary could not be read from the database.")
    connection.close()

    found, failed, todo = {}, {}, []
    for tid, text in texts.items():
        for run in range(1, runs + 1):
            saved = answers.get(text, run)
            if saved is None:
                todo.append((tid, run))
            else:
                found[tid, run] = saved
    print(f"{len(found)} answer(s) already saved, {len(todo)} to ask Gemini.")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = {pool.submit(ask_gemini, texts[tid]): (tid, run)
                for tid, run in todo}
        for number, job in enumerate(as_completed(jobs), 1):
            tid, run = jobs[job]
            try:
                found[tid, run] = job.result()
                answers.put(texts[tid], run, found[tid, run])
                note = f"{len(found[tid, run])} skill(s)"
            except Exception as exc:
                failed[tid, run] = str(exc)[:200]
                note = f"FAILED: {failed[tid, run]}"
            print(f"  [{number}/{len(todo)}] {tid} run {run}: {note}", flush=True)
    return found, failed


def stored_result(text, mentions, taxonomy):
    """What the real pipeline would keep, given Gemini's saved answer."""
    from scrape_jobs.gemini_skill_extractor import TechnicalSkillMention
    from scrape_jobs.skill_pipeline import extract_description_skills

    class Replay:
        def extract(self, _description):
            return [TechnicalSkillMention(**m) for m in mentions]

    outcome = extract_description_skills(
        text, extractor=Replay(), taxonomy_service=taxonomy)
    taxonomy.discard_pending_audits()
    return outcome


# --------------------------------------------------------------- report

def possible_same_skill(expected, actual, result):
    """Missed/extra pairs that may be one skill under two names."""
    pairs = []
    for missed in result.missed:
        for extra in result.extra:
            a, b = expected[missed][0], actual[extra][0]
            short, long = sorted((plain_key(a), plain_key(b)), key=len)
            words = (set(re.findall(r"\w+", a.casefold()))
                     & set(re.findall(r"\w+", b.casefold())))
            if (len(short) > 2 and short in long) or any(
                    len(w) > 4 for w in words):
                pairs.append((a, b))
    return pairs


def write_report(path, summary, adverts, errors, pairs, failures):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    book = Workbook()
    book.remove(book.active)

    def sheet(title, header, rows, widths):
        page = book.create_sheet(title)
        page.append(header)
        for row in rows:
            page.append([None if v is None else v for v in row])
        for cell in page[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="1F3864")
        for column, width in zip(page.columns, widths):
            page.column_dimensions[column[0].column_letter].width = width
            for cell in column:
                cell.alignment = Alignment(wrap_text=True, vertical="top")
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    cell.data_type = "s"
        page.freeze_panes = "A2"

    sheet("Summary", ["Measure", "Value"], summary, [46, 60])
    sheet("Each advert",
          ["Test ID", "Job title", "Expected", "Actual (stored)", "Correct",
           "Extra", "Missed", "Extra skills", "Missed skills", "Wrong status"],
          adverts, [9, 34, 45, 45, 9, 8, 8, 32, 32, 40])
    sheet("Errors to review",
          ["Test ID", "Skill", "Problem", "Expected status", "Gemini status",
           "Gemini's quote or reason"], errors, [9, 30, 34, 16, 16, 80])
    sheet("Possible same skill",
          ["Test ID", "Your label", "Gemini's name"], pairs, [9, 34, 34])
    if failures:
        sheet("Not scored", ["Test ID", "Run", "Reason"], failures, [9, 8, 90])
    book.save(path)


# ----------------------------------------------------------------- main

def show_agreement(first, second, key):
    shared = sorted(set(first) & set(second))
    if not shared:
        sys.exit("No advert is marked Done in both 'Label here' and "
                 "'Second person' yet.")
    results = []
    for tid in shared:
        a, b = collapse(first[tid], key(tid)), collapse(second[tid], key(tid))
        result = score(a, b)
        results.append(result)
        print(f"{tid}: both {len(result.correct)}, only first "
              f"{[a[k][0] for k in result.missed]}, only second "
              f"{[b[k][0] for k in result.extra]}")
    total = totals(results)
    print(f"\n{len(shared)} advert(s) labelled by both people")
    print(f"  Agreement on skills (F1) : {percent(total['f1'])}")
    print(f"  Agreement on status      : {percent(total['status_accuracy'])}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE)
    parser.add_argument("--set", choices=("tuning", "final", "all"),
                        default="tuning")
    parser.add_argument("--runs", type=int, default=1,
                        help="Times to ask Gemini about each advert.")
    parser.add_argument("--model", default=None,
                        help="Default: GEMINI_SKILL_MODEL from settings.")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--agreement", action="store_true",
                        help="Compare the two people's labels. No Gemini calls.")
    args = parser.parse_args()
    if args.runs < 1 or args.workers < 1:
        parser.error("--runs and --workers must be at least 1.")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    (first, unfinished), (second, _), info, titles, same = read_workbook(args.file)

    start_django()
    from django.conf import settings
    from django.test.utils import override_settings
    from job_listings.models import JobListing
    from scrape_jobs.gemini_skill_extractor import description_to_plain_text
    from scrape_jobs.skill_taxonomy import SkillResolver, SkillTaxonomyService

    texts = {}
    listings = JobListing.objects.in_bulk([row["listing"] for row in info.values()])
    for tid, row in info.items():
        job = listings.get(row["listing"])
        text = f"{job.job_title} {job.description}" if job else ""
        if hashlib.sha256(text.encode()).hexdigest() == row["sha"]:
            texts[tid] = text

    resolver = SkillResolver()

    def key(tid):
        """Names compared as catalogue skills, so an alias is not an error."""
        context = description_to_plain_text(texts.get(tid, ""))

        def of(name):
            name = same.get(plain_key(name), name)
            found = resolver.resolve(name, context=context)
            return plain_key(found.skill.skill_name if found else name)
        return of

    if args.agreement:
        show_agreement(first, second, key)
        return

    chosen = [tid for tid in first
              if args.set in ("all", info[tid]["set"].lower())]
    skipped = [tid for tid in unfinished
               if args.set in ("all", info[tid]["set"].lower())]
    changed = [tid for tid in chosen if tid not in texts]
    chosen = [tid for tid in chosen if tid in texts]
    if skipped:
        print(f"Not marked Done, so not scored: {', '.join(skipped)}")
    if changed:
        print(f"Advert text changed since labelling, so not scored: "
              f"{', '.join(changed)}")
    if not chosen:
        sys.exit("Nothing to score. Check the labels and set Done? to Yes.")

    model = args.model or settings.GEMINI_SKILL_MODEL
    RESULTS.mkdir(exist_ok=True)
    # One model with no stand-ins, or the score would describe a mixture. The
    # cache is moved into memory because production keeps it in the database.
    with override_settings(
            GEMINI_SKILL_MODEL=model, GEMINI_SKILL_FALLBACK_MODEL="",
            GEMINI_SKILL_EXTRACTION_ENABLED=True,
            SKILL_EXTRACTION_LEGACY_FALLBACK=False,
            CACHES={"default": {"BACKEND":
                    "django.core.cache.backends.locmem.LocMemCache"}}):
        print(f"Model: {model}   Prompt: {settings.GEMINI_SKILL_PROMPT_VERSION}"
              f"   Adverts: {len(chosen)}   Runs: {args.runs}")
        answers = SavedAnswers(RESULTS / "gemini_answers.json", model)
        found, failed = collect({t: texts[t] for t in chosen}, args.runs,
                                answers, args.workers)

        taxonomy = SkillTaxonomyService(defer_audits=True)
        raw_scores = {r: {} for r in range(1, args.runs + 1)}
        end_scores = {r: {} for r in range(1, args.runs + 1)}
        names = {}
        adverts, errors, pairs, unchecked = [], [], [], set()
        for (tid, run), mentions in sorted(found.items()):
            of = key(tid)
            expected = collapse(first[tid], of)
            raw = collapse([(m["canonical_name"], m["requirement_status"])
                            for m in mentions], of)
            outcome = stored_result(texts[tid], mentions, taxonomy)
            stored = collapse([(s.skill_name, s.requirement_status)
                               for s in outcome.skills], of)
            if outcome.retryable:
                unchecked.add(tid)
            raw_scores[run][tid] = score(expected, raw)
            result = end_scores[run][tid] = score(expected, stored)
            names.setdefault(tid, []).append(frozenset(stored))
            if run != 1:
                continue

            quotes = {of(m["canonical_name"]): m["relationship_evidence"]
                      for m in mentions}
            reasons = {of(u.skill_name): u.reason for u in outcome.unverified}
            wrong = [k for k in result.correct if k not in result.status_right]
            listed = "; ".join
            adverts.append([
                tid, titles[tid],
                listed(f"{n} ({s})" for n, s in expected.values()),
                listed(f"{n} ({s})" for n, s in stored.values()),
                len(result.correct), len(result.extra), len(result.missed),
                listed(stored[k][0] for k in result.extra),
                listed(expected[k][0] for k in result.missed),
                listed(f"{expected[k][0]}: {expected[k][1]} -> {stored[k][1]}"
                       for k in wrong)])
            for k in result.missed:
                errors.append([tid, expected[k][0],
                               "Missed: removed by the skill check" if k in raw
                               else "Missed by Gemini", expected[k][1],
                               raw[k][1] if k in raw else None,
                               reasons.get(k)])
            for k in result.extra:
                errors.append([tid, stored[k][0], "Extra: not in your labels",
                               None, stored[k][1], quotes.get(k)])
            for k in wrong:
                errors.append([tid, stored[k][0], "Wrong status",
                               expected[k][1], stored[k][1], quotes.get(k)])
            pairs += [(tid, a, b) for a, b in
                      possible_same_skill(expected, raw, raw_scores[run][tid])]

    # Every run must be scored on the same adverts to be comparable.
    complete = [t for t in chosen if all((t, r) in found for r in end_scores)]
    if not complete:
        sys.exit("Gemini answered no advert completely. See the errors above.")
    by_run = [totals([end_scores[r][t] for t in complete]) for r in end_scores]
    raw_by_run = [totals([raw_scores[r][t] for t in complete]) for r in raw_scores]

    def spread(measure, rows):
        values = [row[measure] for row in rows if row[measure] is not None]
        if not values:
            return "n/a"
        mean = percent(sum(values) / len(values))
        return (mean if len(rows) == 1 else
                f"{mean} (runs: {percent(min(values))} to {percent(max(values))})")

    summary = [
        ("Date", datetime.now().strftime("%Y-%m-%d %H:%M")),
        ("Labels file", args.file.name), ("Advert set", args.set),
        ("Model", model), ("Prompt version", settings.GEMINI_SKILL_PROMPT_VERSION),
        ("Adverts scored", len(complete)), ("Runs", args.runs), (None, None),
        ("STORED RESULT (what students see)", None)]
    measures = (("Precision", "precision"), ("Recall", "recall"), ("F1", "f1"),
                ("Status accuracy", "status_accuracy"))
    summary += [(f"  {label}", spread(m, by_run)) for label, m in measures]
    summary += [("GEMINI ALONE (before the skill check)", None)]
    summary += [(f"  {label}", spread(m, raw_by_run)) for label, m in measures]
    if args.runs > 1:
        same_answer = sum(len(set(names[t])) == 1 for t in complete)
        summary.append(("Adverts with identical skills in every run",
                        f"{same_answer} of {len(complete)}"))
    summary += [(None, None), ("WRONG STATUS, run 1 (expected -> Gemini)", None)]
    moves = Counter((row[3], row[4]) for row in errors
                    if row[2] == "Wrong status" and row[0] in complete)
    summary += [(f"  {a} -> {b}", n) for (a, b), n in moves.most_common()]
    summary += [(None, None), ("BY ADVERT TYPE, run 1 (precision / recall)", None)]
    for kind in sorted({info[t]["kind"] for t in complete}):
        part = [t for t in complete if info[t]["kind"] == kind]
        total = totals([end_scores[1][t] for t in part])
        summary.append((f"  {kind} ({len(part)})",
                        f"{percent(total['precision'])} / {percent(total['recall'])}"))
    problems = [(tid, run, reason) for (tid, run), reason in sorted(failed.items())]
    problems += [(tid, None, "Not marked Done") for tid in skipped]
    problems += [(tid, None, "Advert text changed since labelling")
                 for tid in changed]
    summary += [(None, None), ("Adverts not scored",
                len(chosen) - len(complete) + len(skipped) + len(changed))]
    if unchecked:
        summary.append(("Stack Overflow unavailable for (score may be too low)",
                        ", ".join(sorted(unchecked))))

    path = RESULTS / f"gemini_skills_{args.set}_{datetime.now():%Y%m%d_%H%M%S}.xlsx"
    write_report(path, summary, adverts, errors, pairs, problems)

    print()
    for label, value in summary:
        if label:
            print(f"{label:52} {'' if value is None else value}")
    print(f"\nFull report: {path}")
    if failed:
        print("Some adverts failed. Run the same command again to retry only those.")
        sys.exit(1)


if __name__ == "__main__":
    main()
