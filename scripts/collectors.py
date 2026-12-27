from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Coroutine, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import feedparser
import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

from scripts.config import Settings

TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "ref",
    "source",
    "fbclid",
    "gclid",
    "spm",
}

DEFAULT_HEADERS = {
    "User-Agent": "SocialAutopilotCollector/0.1 (feed-aggregator)",
    "Accept": "application/json, application/xml, text/html, */*",
}


class SourceSpec(BaseModel):
    """Configurable content source entry in sources.json."""

    name: str
    source_type: str  # rss | github | hackernews | reddit
    url_or_query: str
    category_hint: str = "general"
    weight: float = 1.0
    keywords: list[str] = Field(default_factory=list)


class CollectedItem(BaseModel):
    """Normalized signal candidate fetched from an external source."""

    title: str
    url: str
    canonical_url: str = ""
    source_name: str
    source_type: str
    category_hint: str = "general"
    summary: str = ""
    published_at: Optional[datetime] = None
    metrics: dict[str, Any] = Field(default_factory=dict)
    score: float = 0.0


@dataclass
class CollectionReport:
    date: str
    sources_attempted: int
    sources_succeeded: int
    fetched_raw: int
    saved_new: int
    candidate_file: str
    errors: list[dict[str, str]] = field(default_factory=list)


def canonicalize_url(url: str) -> str:
    """Normalize URLs for deterministic cross-source deduplication."""
    raw = url.strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower() or "https"
    if scheme == "http":
        scheme = "https"
    netloc = parsed.netloc.lower().removeprefix("www.")
    path = parsed.path.rstrip("/") or "/"
    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in TRACKING_PARAMS
    ]
    return urlunparse((scheme, netloc, path, "", urlencode(sorted(filtered_query)), ""))


def title_similarity(title_a: str, title_b: str) -> float:
    """Compute fuzzy similarity between two candidate headlines."""
    a_clean = " ".join(title_a.strip().lower().split())
    b_clean = " ".join(title_b.strip().lower().split())
    if not a_clean or not b_clean:
        return 0.0
    return SequenceMatcher(None, a_clean, b_clean).ratio()


def _strip_html(raw: str) -> str:
    if not raw:
        return ""
    soup = BeautifulSoup(raw, "html.parser")
    return " ".join(soup.get_text(" ", strip=True).split())[:1000]


def _parse_datetime(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(value)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _matches_keywords(text: str, keywords: list[str]) -> bool:
    if not keywords:
        return True
    lowered = text.lower()
    return any(kw.lower() in lowered for kw in keywords)


def compute_score(item: CollectedItem, weight: float = 1.0) -> float:
    """Score candidate item by source weight, community engagement, and freshness."""
    score = 20.0 * weight
    m = item.metrics or {}
    score += min(float(m.get("stars_today", 0) or 0) * 0.15, 25.0)
    score += min(float(m.get("points", 0) or 0) * 0.12, 25.0)
    score += min(float(m.get("upvotes", 0) or 0) * 0.25, 25.0)
    score += min(float(m.get("comments", 0) or 0) * 0.08, 10.0)
    if item.published_at:
        pub = item.published_at if item.published_at.tzinfo else item.published_at.replace(tzinfo=timezone.utc)
        age_hours = max(0.0, (datetime.now(timezone.utc) - pub).total_seconds() / 3600.0)
        if age_hours <= 24:
            score += 18.0
        elif age_hours <= 48:
            score += 8.0
    return round(max(score, 0.0), 2)


async def fetch_rss(client: httpx.AsyncClient, source: SourceSpec, **_kwargs) -> list[CollectedItem]:
    resp = await client.get(source.url_or_query, headers=DEFAULT_HEADERS)
    resp.raise_for_status()
    parsed = feedparser.parse(resp.text)
    results: list[CollectedItem] = []
    for entry in parsed.entries[:25]:
        link = (entry.get("link") or "").strip()
        title = (entry.get("title") or "").strip()
        if not link or not title:
            continue
        summary = _strip_html(entry.get("summary") or entry.get("description") or "")
        if not _matches_keywords(f"{title} {summary}", source.keywords):
            continue
        pub = None
        for key in ("published", "updated"):
            pub = _parse_datetime(entry.get(key))
            if pub:
                break
        results.append(
            CollectedItem(
                title=title,
                url=link,
                source_name=source.name,
                source_type=source.source_type,
                category_hint=source.category_hint,
                summary=summary,
                published_at=pub,
            )
        )
    return results


async def fetch_github(
    client: httpx.AsyncClient, source: SourceSpec, github_token: str = "", **_kwargs
) -> list[CollectedItem]:
    spec = source.url_or_query.strip()
    if spec.startswith("trending:"):
        lang = spec.split(":", 1)[1].strip()
        lang_path = f"/{lang}" if lang and lang != "all" else ""
        resp = await client.get(f"https://github.com/trending{lang_path}?since=daily", headers=DEFAULT_HEADERS)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        results: list[CollectedItem] = []
        for row in soup.select("article.Box-row")[:25]:
            anchor = row.select_one("h2 a")
            if not anchor or not anchor.get("href"):
                continue
            repo_path = anchor["href"].strip("/")
            desc_el = row.select_one("p")
            desc = " ".join(desc_el.get_text(" ", strip=True).split()) if desc_el else ""
            if not _matches_keywords(f"{repo_path} {desc}", source.keywords):
                continue
            results.append(
                CollectedItem(
                    title=f"{repo_path}: {desc[:90]}" if desc else repo_path,
                    url=f"https://github.com/{repo_path}",
                    source_name=source.name,
                    source_type=source.source_type,
                    category_hint=source.category_hint,
                    summary=desc or f"GitHub Trending repository {repo_path}",
                    published_at=datetime.now(timezone.utc),
                )
            )
        return results

    since_date = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    query = spec.split(":", 1)[1].strip() if spec.startswith("search:") else spec
    headers = {**DEFAULT_HEADERS, "Accept": "application/vnd.github+json"}
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"
    resp = await client.get(
        "https://api.github.com/search/repositories",
        params={"q": f"({query}) pushed:>={since_date}", "sort": "stars", "order": "desc", "per_page": 20},
        headers=headers,
    )
    resp.raise_for_status()
    results = []
    for repo in resp.json().get("items") or []:
        full_name = repo.get("full_name") or ""
        html_url = repo.get("html_url") or ""
        desc = (repo.get("description") or "").strip()
        if not full_name or not html_url:
            continue
        results.append(
            CollectedItem(
                title=f"{full_name}: {desc[:90]}" if desc else full_name,
                url=html_url,
                source_name=source.name,
                source_type=source.source_type,
                category_hint=source.category_hint,
                summary=desc,
                published_at=_parse_datetime(repo.get("pushed_at") or repo.get("created_at")),
                metrics={"stars": int(repo.get("stargazers_count") or 0)},
            )
        )
    return results


async def fetch_hackernews(client: httpx.AsyncClient, source: SourceSpec, **_kwargs) -> list[CollectedItem]:
    since_ts = int((datetime.now(timezone.utc) - timedelta(hours=48)).timestamp())
    resp = await client.get(
        "https://hn.algolia.com/api/v1/search",
        params={
            "tags": "story",
            "numericFilters": f"created_at_i>={since_ts},points>=25",
            "hitsPerPage": 35,
        },
        headers=DEFAULT_HEADERS,
    )
    resp.raise_for_status()
    keywords = source.keywords or [k for k in source.url_or_query.split() if len(k) > 1]
    results: list[CollectedItem] = []
    for hit in resp.json().get("hits") or []:
        title = (hit.get("title") or "").strip()
        url = (hit.get("url") or f"https://news.ycombinator.com/item?id={hit.get('objectID')}").strip()
        if not title or not _matches_keywords(title, keywords):
            continue
        results.append(
            CollectedItem(
                title=title,
                url=url,
                source_name=source.name,
                source_type=source.source_type,
                category_hint=source.category_hint,
                summary=f"Hacker News ({hit.get('points', 0)} points, {hit.get('num_comments', 0)} comments)",
                published_at=_parse_datetime(hit.get("created_at")),
                metrics={"points": int(hit.get("points") or 0), "comments": int(hit.get("num_comments") or 0)},
            )
        )
    return results


async def fetch_reddit(client: httpx.AsyncClient, source: SourceSpec, **_kwargs) -> list[CollectedItem]:
    subreddit = source.url_or_query.strip().lstrip("r/").strip("/")
    resp = await client.get(f"https://www.reddit.com/r/{subreddit}/hot.json?limit=25", headers=DEFAULT_HEADERS)
    if resp.status_code != 200:
        return await fetch_rss(
            client,
            SourceSpec(
                name=source.name,
                source_type="rss",
                url_or_query=f"https://www.reddit.com/r/{subreddit}/hot/.rss",
                category_hint=source.category_hint,
                weight=source.weight,
                keywords=source.keywords,
            ),
        )
    results: list[CollectedItem] = []
    for child in (resp.json().get("data") or {}).get("children") or []:
        post = child.get("data") or {}
        if post.get("stickied"):
            continue
        title = (post.get("title") or "").strip()
        permalink = f"https://www.reddit.com{post.get('permalink', '')}"
        target_url = (post.get("url_overridden_by_dest") or permalink).strip()
        selftext = " ".join((post.get("selftext") or "").split())[:900]
        if title and target_url and _matches_keywords(f"{title} {selftext}", source.keywords):
            results.append(
                CollectedItem(
                    title=title,
                    url=target_url,
                    source_name=source.name,
                    source_type=source.source_type,
                    category_hint=source.category_hint,
                    summary=selftext or f"Reddit r/{subreddit}",
                    metrics={"upvotes": int(post.get("ups") or 0), "comments": int(post.get("num_comments") or 0)},
                )
            )
    return results


CollectorFn = Callable[..., Coroutine[None, None, list[CollectedItem]]]

COLLECTOR_REGISTRY: dict[str, CollectorFn] = {
    "rss": fetch_rss,
    "github": fetch_github,
    "hackernews": fetch_hackernews,
    "reddit": fetch_reddit,
}


async def collect_from_sources(
    sources_path: Path,
    settings: Settings,
    target_date: str,
    seen_urls: Optional[set[str]] = None,
    recent_titles: Optional[list[str]] = None,
    limit_sources: Optional[int] = None,
) -> CollectionReport:
    """Fetch sources concurrently, deduplicate against history, and export candidate JSON."""
    raw_specs = json.loads(sources_path.read_text(encoding="utf-8"))
    sources = [SourceSpec.model_validate(item) for item in raw_specs]
    if limit_sources is not None:
        sources = sources[:limit_sources]

    async def _run_one(client: httpx.AsyncClient, src: SourceSpec):
        fn = COLLECTOR_REGISTRY.get(src.source_type)
        if fn is None:
            return [], f"Unsupported source_type: {src.source_type}"
        try:
            items = await fn(client, src, github_token=settings.github_token)
            for item in items:
                item.canonical_url = canonicalize_url(item.url)
                item.score = compute_score(item, weight=src.weight)
            return items, None
        except Exception as exc:
            return [], f"{type(exc).__name__}: {exc}"

    async with httpx.AsyncClient(timeout=18.0, follow_redirects=True) as client:
        results = await asyncio.gather(*[_run_one(client, src) for src in sources])

    all_items: list[CollectedItem] = []
    errors: list[dict[str, str]] = []
    succeeded = 0
    for src, (items, err) in zip(sources, results):
        if err:
            errors.append({"source": src.name, "error": err})
        else:
            succeeded += 1
            all_items.extend(items)

    accepted_urls = set(seen_urls or set())
    accepted_titles = list(recent_titles or [])
    deduped: list[CollectedItem] = []
    for item in sorted(all_items, key=lambda x: x.score, reverse=True):
        canon = item.canonical_url or canonicalize_url(item.url)
        if not canon or canon in accepted_urls:
            continue
        if any(title_similarity(item.title, existing) >= 0.72 for existing in accepted_titles):
            continue
        item.canonical_url = canon
        accepted_urls.add(canon)
        accepted_titles.append(item.title)
        deduped.append(item)

    out_file = settings.candidates_dir / f"{target_date}.json"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(
        json.dumps(
            {
                "date": target_date,
                "count": len(deduped),
                "candidates": [item.model_dump(mode="json") for item in deduped],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    return CollectionReport(
        date=target_date,
        sources_attempted=len(sources),
        sources_succeeded=succeeded,
        fetched_raw=len(all_items),
        saved_new=len(deduped),
        candidate_file=str(out_file),
        errors=errors,
    )
