import { apiFetch } from '@/src/lib/apiFetch';

/**
 * A GET whose answer is shared and reused for a short while.
 *
 * The layout is mounted again by every page, so whatever it loads was fetched
 * again on every navigation, and two components asking for the same list asked
 * twice. Each of those is several database queries. Callers now share one
 * request while it is in flight and its answer until `maxAgeMs` has passed.
 *
 * Only for lists that may be briefly out of date. Pass 0 to always ask.
 */
const entries = new Map<string, { at: number; answer: Promise<unknown> }>();
let owner: string | null = null;

export function cachedJson<T>(path: string, maxAgeMs: number): Promise<T | null> {
  // One account's answers must never be shown to the next one to sign in.
  const token = localStorage.getItem('accessToken');
  if (token !== owner) {
    entries.clear();
    owner = token;
  }

  const held = entries.get(path);
  if (held && Date.now() - held.at < maxAgeMs) return held.answer as Promise<T | null>;

  const entry = {
    at: Date.now(),
    answer: apiFetch(path)
      .then(response => (response.ok ? (response.json() as Promise<T>) : null))
      .then(data => {
        // A refusal is not an answer worth keeping.
        if (data === null && entries.get(path) === entry) entries.delete(path);
        return data;
      })
      .catch(error => {
        if (entries.get(path) === entry) entries.delete(path);
        throw error;
      }),
  };
  entries.set(path, entry);
  return entry.answer;
}
