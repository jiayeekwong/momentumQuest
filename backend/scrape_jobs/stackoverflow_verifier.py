"""Verify unknown technical skills using only the Stack Overflow taxonomy."""

from __future__ import annotations

import gzip
import hashlib
import html
import json
import re
from dataclasses import asdict, dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.cache import cache
from django.utils.html import strip_tags


class StackOverflowVerificationError(RuntimeError):
    """The authoritative source could not complete a verification."""


@dataclass(frozen=True)
class StackOverflowVerification:
    accepted: bool
    reason: str
    tag: str = ""
    question_count: int | None = None
    wiki_excerpt: str = ""
    synonym_from: str = ""
    source_error: bool = False


class StackOverflowSkillVerifier:
    """Require an exact tag/synonym, a wiki, and meaningful usage volume."""

    API_ROOT = "https://api.stackexchange.com/2.3"

    @staticmethod
    def _normalise_tag(value: str) -> str:
        value = html.unescape(str(value or "")).strip().casefold()
        value = re.sub(r"\s+", "-", value)
        return value[:100]

    def _candidate_tags(self, name: str, surface: str, tag_hint: str) -> list[str]:
        candidates = []
        for value in (tag_hint, name, surface):
            tag = self._normalise_tag(value)
            if tag and tag not in candidates:
                candidates.append(tag)
        return candidates

    def _request_json(self, path: str, **params) -> dict:
        params["site"] = settings.STACKEXCHANGE_SITE
        if settings.STACKEXCHANGE_API_KEY:
            params["key"] = settings.STACKEXCHANGE_API_KEY
        url = f"{self.API_ROOT}/{path}?{urlencode(params)}"
        request = Request(
            url,
            headers={
                "Accept": "application/json",
                "Accept-Encoding": "gzip",
                "User-Agent": "MomentumQuest-skill-verifier/1.0",
            },
        )
        try:
            with urlopen(request, timeout=settings.STACKEXCHANGE_TIMEOUT_SECONDS) as response:
                raw = response.read()
                if response.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            raise StackOverflowVerificationError(
                "Stack Overflow verification is temporarily unavailable.") from exc

        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StackOverflowVerificationError(
                "Stack Overflow returned an invalid response.") from exc
        if not isinstance(payload, dict):
            raise StackOverflowVerificationError(
                "Stack Overflow returned an invalid response.")
        if payload.get("error_id"):
            raise StackOverflowVerificationError(
                str(payload.get("error_message") or
                    "Stack Overflow rejected the verification request."))
        # Stack Exchange requires clients to honour a returned backoff before
        # calling that method again. Failing this verification temporarily is
        # safer than sleeping inside a web request or continuing through the
        # remaining tag/wiki calls and violating the source's rate contract.
        if payload.get("backoff"):
            raise StackOverflowVerificationError(
                "Stack Overflow asked the verifier to back off temporarily.")
        if payload.get("quota_remaining") == 0:
            raise StackOverflowVerificationError(
                "The Stack Overflow API quota is temporarily exhausted.")
        return payload

    def _tag_info(self, tag: str) -> dict | None:
        payload = self._request_json(
            f"tags/{quote(tag, safe='')}/info")
        for row in payload.get("items", []):
            if str(row.get("name") or "").casefold() == tag.casefold():
                return row
        return None

    def _synonym_target(self, tag: str) -> str:
        payload = self._request_json(
            f"tags/{quote(tag, safe='')}/synonyms", pagesize=100)
        for row in payload.get("items", []):
            if str(row.get("from_tag") or "").casefold() == tag.casefold():
                return str(row.get("to_tag") or "").strip()
        return ""

    def _wiki(self, tag: str) -> str:
        payload = self._request_json(
            f"tags/{quote(tag, safe='')}/wikis", filter="withbody")
        items = payload.get("items", [])
        if not items:
            return ""
        row = items[0]
        text = str(row.get("excerpt") or row.get("body") or "")
        text = html.unescape(strip_tags(text))
        return re.sub(r"\s+", " ", text).strip()[:1000]

    def _cache_key(self, candidates: list[str]) -> str:
        material = "|".join([
            settings.STACKEXCHANGE_SITE,
            str(settings.STACKEXCHANGE_MIN_QUESTION_COUNT),
            *candidates,
        ])
        digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
        return f"stackoverflow-skill-verification:{digest}"

    def verify(self, name: str, *, surface: str = "",
               tag_hint: str = "") -> StackOverflowVerification:
        if not settings.STACKOVERFLOW_SKILL_VERIFICATION_ENABLED:
            return StackOverflowVerification(
                accepted=False,
                reason="Stack Overflow skill verification is disabled.",
                source_error=True,
            )

        candidates = self._candidate_tags(name, surface, tag_hint)
        if not candidates:
            return StackOverflowVerification(False, "No exact tag candidate was available.")

        cache_key = self._cache_key(candidates)
        cached = cache.get(cache_key)
        if isinstance(cached, dict):
            return StackOverflowVerification(**cached)

        try:
            result = self._verify_candidates(candidates)
        except StackOverflowVerificationError as exc:
            return StackOverflowVerification(
                accepted=False, reason=str(exc), source_error=True)

        cache.set(
            cache_key, asdict(result),
            timeout=settings.STACKEXCHANGE_VERIFICATION_CACHE_SECONDS)
        return result

    def _verify_candidates(self, candidates: list[str]) -> StackOverflowVerification:
        for proposed in candidates:
            synonym_from = ""
            canonical = proposed
            info = self._tag_info(canonical)
            if info is None:
                canonical = self._synonym_target(proposed)
                if not canonical:
                    continue
                synonym_from = proposed
                info = self._tag_info(canonical)
                if info is None:
                    continue

            count = int(info.get("count") or 0)
            if info.get("is_moderator_only"):
                return StackOverflowVerification(
                    False, "The matching Stack Overflow tag is moderator-only.",
                    tag=canonical, question_count=count)
            if count < settings.STACKEXCHANGE_MIN_QUESTION_COUNT:
                return StackOverflowVerification(
                    False,
                    "The matching Stack Overflow tag has too few questions "
                    "to establish a real technical skill.",
                    tag=canonical, question_count=count,
                    synonym_from=synonym_from)

            wiki = self._wiki(canonical)
            if len(wiki) < 20:
                return StackOverflowVerification(
                    False, "The matching Stack Overflow tag has no usable wiki.",
                    tag=canonical, question_count=count,
                    synonym_from=synonym_from)

            return StackOverflowVerification(
                True, "Exact Stack Overflow tag and wiki verified.",
                tag=canonical, question_count=count, wiki_excerpt=wiki,
                synonym_from=synonym_from)

        return StackOverflowVerification(
            False, "No exact Stack Overflow tag or official synonym exists.")
