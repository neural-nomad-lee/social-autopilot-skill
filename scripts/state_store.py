from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Generator, Literal, Optional

from sqlalchemy import event
from sqlmodel import Field, Session, SQLModel, create_engine, select

from scripts.config import AccountProfile, Settings, load_account_profile

SlotType = Literal[
    "morning_digest",
    "top_story",
    "opensource_spot",
    "paper_spot",
    "evening_radar",
    "custom_note",
]

CardType = Literal["cover", "digest", "spotlight", "radar"]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ContentPoint(SQLModel):
    """Flexible labeled bullet row inside a visual card item."""

    label: str
    text: str


class CardItem(SQLModel):
    """Single item rendered on a card and compiled into long-form articles."""

    title: str
    source_name: str = ""
    source_url: str = ""
    category: str = "general"
    points: list[ContentPoint] = Field(default_factory=list)
    fact: str = ""
    impact: str = ""
    judgment: str = ""
    tags: list[str] = Field(default_factory=list)

    def resolved_points(self) -> list[ContentPoint]:
        """Return explicit points or map legacy fact/impact/judgment fields uniformly."""
        if self.points:
            return [p for p in self.points if p.text.strip()]
        mapped: list[ContentPoint] = []
        if self.fact.strip():
            mapped.append(ContentPoint(label="事实", text=self.fact.strip()))
        if self.impact.strip():
            mapped.append(ContentPoint(label="影响", text=self.impact.strip()))
        if self.judgment.strip():
            mapped.append(ContentPoint(label="判断", text=self.judgment.strip()))
        return mapped


class CardSpec(SQLModel):
    """Visual card blueprint rendered into high-DPI PNG files."""

    card_type: CardType = "digest"
    kicker: str = "BRIEF"
    heading: str
    subtitle: str = ""
    items: list[CardItem] = Field(default_factory=list)
    takeaway: str = ""


class PostDraft(SQLModel):
    """Single queued post slot synced across Weibo, Zhihu Pins, and Xiaohongshu."""

    slot_index: int = Field(..., ge=1, le=10)
    slot_type: SlotType = "morning_digest"
    headline: str
    xhs_title: str = ""
    weibo_text: str = Field(..., min_length=10)
    zhihu_pin_text: str = ""
    xhs_text: str = ""
    cards: list[CardSpec] = Field(default_factory=list, min_length=1, max_length=9)
    used_candidate_urls: list[str] = Field(default_factory=list)


class PostBatchPayload(SQLModel):
    """Daily or on-demand batch containing 1-5 social posts plus an optional Zhihu article."""

    issue_date: str
    title: str
    tldr: str = ""
    action_takeaway: str = ""
    zhihu_article_title: str = ""
    zhihu_article_markdown: str = ""
    posts: list[PostDraft] = Field(..., min_length=1, max_length=5)


class PostBatch(SQLModel, table=True):
    """Persisted batch record corresponding to one issue_date."""

    id: Optional[int] = Field(default=None, primary_key=True)
    issue_date: str = Field(index=True, unique=True)
    title: str
    tldr: str = ""
    draft_json: str = "{}"
    status: str = "ready"  # ready | partial | completed
    zhihu_article_title: str = ""
    zhihu_article_markdown: str = ""
    zhihu_article_status: str = "pending"  # pending | dry_run_ok | published | failed
    zhihu_article_url: Optional[str] = None
    zhihu_article_published_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class PostSlot(SQLModel, table=True):
    """Individual post slot with independent status tracking across all 3 platforms."""

    id: Optional[int] = Field(default=None, primary_key=True)
    batch_id: int = Field(foreign_key="postbatch.id", index=True)
    issue_date: str = Field(index=True)
    slot_index: int = Field(index=True)
    slot_type: str = "morning_digest"
    headline: str
    weibo_text: str
    zhihu_pin_text: str = ""
    xhs_title: str = ""
    xhs_text: str = ""
    cards_payload_json: str = "[]"
    card_paths_json: str = "[]"
    xhs_card_paths_json: str = "[]"
    status: str = "pending"  # pending | rendered | dry_run_ok | published | failed
    published_url: Optional[str] = None
    published_at: Optional[datetime] = None
    zhihu_pin_status: str = "pending"
    zhihu_pin_url: Optional[str] = None
    zhihu_pin_published_at: Optional[datetime] = None
    xhs_status: str = "pending"
    xhs_url: Optional[str] = None
    xhs_published_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class PublishAudit(SQLModel, table=True):
    """Audit trail for every publish or dry-run attempt."""

    id: Optional[int] = Field(default=None, primary_key=True)
    slot_id: Optional[int] = Field(default=None, foreign_key="postslot.id", index=True)
    issue_date: str = Field(index=True)
    platform: str
    mode: str
    status: str
    message: str = ""
    post_url: Optional[str] = None
    screenshot_path: Optional[str] = None
    steps_log_json: str = "[]"
    created_at: datetime = Field(default_factory=utc_now)


class PublishedHistory(SQLModel, table=True):
    """Lightweight anti-repetition memory recording published source URLs and titles."""

    id: Optional[int] = Field(default=None, primary_key=True)
    canonical_url: str = Field(index=True)
    title: str
    issue_date: str = Field(index=True)
    created_at: datetime = Field(default_factory=utc_now)


_ENGINE_CACHE: dict[str, object] = {}


def get_engine(db_path: Path):
    """Create or return a cached SQLite engine with WAL and foreign keys enabled."""
    resolved = str(db_path.resolve())
    if resolved not in _ENGINE_CACHE:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(f"sqlite:///{resolved}", connect_args={"check_same_thread": False})

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.close()

        _ENGINE_CACHE[resolved] = engine
    return _ENGINE_CACHE[resolved]


def init_db(db_path: Path) -> None:
    """Initialize SQLite schema for state and audit tables."""
    engine = get_engine(db_path)
    SQLModel.metadata.create_all(engine)


@contextmanager
def session_scope(db_path: Path) -> Generator[Session, None, None]:
    """Yield a transactional SQLModel session."""
    engine = get_engine(db_path)
    with Session(engine, expire_on_commit=False) as session:
        yield session


def save_post_batch(
    session: Session,
    payload: PostBatchPayload,
    settings: Settings,
    profile: Optional[AccountProfile] = None,
    append_mode: bool = False,
) -> tuple[PostBatch, list[PostSlot]]:
    """Persist or update a PostBatch and its PostSlot rows while preserving published slots."""
    from scripts.adapters import (
        compile_zhihu_article,
        format_weibo_copy,
        format_xhs_note_copy,
        format_xhs_title,
        format_zhihu_pin_copy,
    )

    prof = profile or load_account_profile(settings)
    draft_path = settings.drafts_dir / f"{payload.issue_date}.json"
    draft_path.write_text(payload.model_dump_json(indent=2), encoding="utf-8")

    batch = session.exec(select(PostBatch).where(PostBatch.issue_date == payload.issue_date)).first()
    if batch is None:
        batch = PostBatch(
            issue_date=payload.issue_date,
            title=payload.title,
            tldr=payload.tldr,
            draft_json=payload.model_dump_json(),
            status="ready",
        )
        session.add(batch)
        session.commit()
        session.refresh(batch)
    else:
        batch.title = payload.title
        batch.tldr = payload.tldr
        batch.draft_json = payload.model_dump_json()
        batch.updated_at = utc_now()
        session.add(batch)
        session.commit()

    existing_slots = list(
        session.exec(
            select(PostSlot)
            .where(PostSlot.batch_id == batch.id)
            .order_by(PostSlot.slot_index)
        ).all()
    )
    published_slots = {
        slot.slot_index: slot
        for slot in existing_slots
        if (
            slot.status == "published"
            or slot.zhihu_pin_status == "published"
            or slot.xhs_status == "published"
        )
    }

    if not append_mode:
        for slot in existing_slots:
            if slot.slot_index not in published_slots:
                session.delete(slot)
        session.commit()

    next_free_slot = max([s.slot_index for s in existing_slots], default=0) + 1
    saved_slots: list[PostSlot] = list(published_slots.values())

    for draft_post in payload.posts:
        target_slot = draft_post.slot_index
        if append_mode or target_slot in published_slots:
            if target_slot in published_slots and not append_mode:
                continue
            target_slot = next_free_slot
            next_free_slot += 1

        if target_slot > prof.daily_max_posts:
            break

        weibo_text = format_weibo_copy(draft_post.weibo_text)
        pin_text = draft_post.zhihu_pin_text.strip() or format_zhihu_pin_copy(weibo_text)
        xhs_title = format_xhs_title(draft_post.xhs_title or draft_post.headline)
        xhs_text = draft_post.xhs_text.strip() or format_xhs_note_copy(weibo_text, draft_post.cards)

        slot_row = PostSlot(
            batch_id=batch.id,
            issue_date=payload.issue_date,
            slot_index=target_slot,
            slot_type=draft_post.slot_type,
            headline=draft_post.headline,
            weibo_text=weibo_text,
            zhihu_pin_text=pin_text,
            xhs_title=xhs_title,
            xhs_text=xhs_text,
            cards_payload_json=json.dumps(
                [c.model_dump() for c in draft_post.cards], ensure_ascii=False
            ),
            status="pending",
        )
        session.add(slot_row)
        session.commit()
        session.refresh(slot_row)
        saved_slots.append(slot_row)

        for raw_url in draft_post.used_candidate_urls:
            clean_url = raw_url.strip()
            if not clean_url:
                continue
            existing_hist = session.exec(
                select(PublishedHistory).where(PublishedHistory.canonical_url == clean_url)
            ).first()
            if existing_hist is None:
                session.add(
                    PublishedHistory(
                        canonical_url=clean_url,
                        title=draft_post.headline,
                        issue_date=payload.issue_date,
                    )
                )
        for card in draft_post.cards:
            for item in card.items:
                if item.source_url.strip():
                    existing_item_hist = session.exec(
                        select(PublishedHistory).where(
                            PublishedHistory.canonical_url == item.source_url.strip()
                        )
                    ).first()
                    if existing_item_hist is None:
                        session.add(
                            PublishedHistory(
                                canonical_url=item.source_url.strip(),
                                title=item.title,
                                issue_date=payload.issue_date,
                            )
                        )
        session.commit()

    saved_slots.sort(key=lambda s: s.slot_index)
    if batch.zhihu_article_status != "published":
        if payload.zhihu_article_markdown.strip():
            batch.zhihu_article_title = (payload.zhihu_article_title or batch.title).strip()[:95]
            batch.zhihu_article_markdown = payload.zhihu_article_markdown.strip()
        else:
            art_title, art_md = compile_zhihu_article(batch, saved_slots, prof, payload=payload)
            batch.zhihu_article_title = art_title
            batch.zhihu_article_markdown = art_md
        batch.updated_at = utc_now()
        session.add(batch)
        session.commit()
        session.refresh(batch)

    return batch, saved_slots


def get_recent_history(session: Session, days: int = 14) -> dict[str, object]:
    """Return recent published slots and URLs within the lookback window for anti-repetition."""
    cutoff = utc_now() - timedelta(days=days)
    recent_slots = list(
        session.exec(
            select(PostSlot)
            .where(PostSlot.created_at >= cutoff)
            .order_by(PostSlot.issue_date.desc(), PostSlot.slot_index)
        ).all()
    )
    recent_urls = list(
        session.exec(
            select(PublishedHistory)
            .where(PublishedHistory.created_at >= cutoff)
            .order_by(PublishedHistory.created_at.desc())
        ).all()
    )
    return {
        "days": days,
        "slots": recent_slots,
        "urls": recent_urls,
    }
