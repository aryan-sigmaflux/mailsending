"""Warmup engine: the shared pool's sender, the IMAP spam-rescue checker, and each mailbox's progress score.

Pool: every mailbox with warmup on that is active, has IMAP access, and whose owner is active with the warmup feature.
Pool mailboxes send short natural emails to each other (any tenant; content is generic), spread through the
owner's day (07:00–21:00 local), ramping from `start_per_day` by `ramp_per_day` up to `max_per_day`. The ramp day
only advances on days the engine actually sent, so a stopped worker never skips a mailbox ahead.

Checker: logs into each recipient over IMAP, finds the warmup email by Message-ID, marks it read (sometimes
starred / important) and, if it landed in spam, moves it to the inbox. Then, at the sender's reply rate, the
recipient replies in-thread a little later.

Progress (0–100) = volume × placement:
  volume    = warmup emails actually sent since warmup was switched on ÷ what the full ramp needs (at least 14 days)
  placement = share of this mailbox's warmup emails that reached the inbox, last 7 days (95%+ counts as full)
100% means the ramp is finished AND the mailbox lands in the inbox — it is warmed up and ready for campaigns.
"""

import asyncio
import logging
import math
import random
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import async_session
from app.models import Mailbox, User, WarmupEmail
from app.models.mailing import DEFAULT_WARMUP
from app.services import shutdown, transport, warmup_content
from app.services.schedule import tz

log = logging.getLogger("warmup")

MIN_RAMP_DAYS = 14          # even a high start volume warms for at least two weeks
DAY_START, DAY_END = 7, 21  # local hours warmup sends happen in
MIN_GAP_SECONDS = 180       # never two warmup sends from one mailbox closer than this
MAX_SENDS_PER_TICK = 25
CHECK_AFTER = timedelta(minutes=2)    # give delivery a moment before looking
GIVE_UP_AFTER = timedelta(hours=12)   # not found by then → "missing"
STATS_DAYS = 7
INBOX_GOAL = 0.95           # inbox rate that counts as full marks
ATTENTION_RATE = 0.80       # below this (with enough data) the mailbox needs attention
ERR_SEND, ERR_CHECK = "Sending failed", "Checking the inbox failed"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ── Ramp plan ───────────────────────────────────────────────────

def settings_of(mb: Mailbox) -> dict:
    w = {**DEFAULT_WARMUP, **(mb.warmup or {})}
    start = max(1, int(w["start_per_day"] or 1))
    return {
        "start_per_day": start,
        "ramp_per_day": max(0, int(w["ramp_per_day"] or 0)),
        "max_per_day": max(1, int(w["max_per_day"] or 1)),
        "reply_rate": min(100, max(0, int(w["reply_rate"] or 0))),
    }


def daily_target(w: dict, day: int) -> int:
    """Warmup emails to send on ramp day `day` (1-based)."""
    return min(w["max_per_day"], w["start_per_day"] + w["ramp_per_day"] * (max(1, day) - 1))


def plan(w: dict) -> tuple[int, int]:
    """(ramp length in days, warmup emails the whole ramp sends)."""
    start, ramp, top = w["start_per_day"], w["ramp_per_day"], w["max_per_day"]
    to_max = math.ceil((top - start) / ramp) + 1 if start < top and ramp > 0 else 1
    days = max(MIN_RAMP_DAYS, to_max)
    return days, sum(daily_target(w, d) for d in range(1, days + 1))


def has_imap(mb: Mailbox) -> bool:
    return mb.provider in ("google", "microsoft") or bool(mb.imap_host)


def blocked_reason(mb: Mailbox, user: User) -> str | None:
    """Why a mailbox with warmup switched on can't take part in the pool right now (None = it can)."""
    if user.status != "active":
        return "The account is suspended"
    if not user.is_admin and not (user.features or {}).get("warmup", False):
        return "Warmup isn't enabled on this account"
    if mb.status == "paused":
        return "The mailbox is paused"
    if mb.status == "error":
        return "The mailbox has a connection error. Fix it on the Mailboxes page"
    if not has_imap(mb):
        return "Add an IMAP host. Warmup needs it to see where emails land"
    return None


async def _pool(db: AsyncSession) -> list[tuple[Mailbox, User]]:
    rows = (await db.execute(
        select(Mailbox, User).join(User, User.id == Mailbox.user_id).where(Mailbox.warmup_enabled.is_(True))
    )).all()
    return [(mb, user) for mb, user in rows if blocked_reason(mb, user) is None]


def _partners(mb: Mailbox, pool: list[tuple[Mailbox, User]]) -> list[Mailbox]:
    return [p for p, _ in pool if p.id != mb.id and p.email.lower() != mb.email.lower()]


# ── Stats ───────────────────────────────────────────────────────

def _day_start(now: datetime, zone: ZoneInfo) -> datetime:
    return now.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


async def _raw_stats(db: AsyncSession, ids: list[uuid.UUID], zone: ZoneInfo, now: datetime) -> dict[uuid.UUID, dict]:
    """Per sender mailbox: sends since warmup started, today, active ramp days, last attempt, placement, replies, daily."""
    W = WarmupEmail
    out: dict[uuid.UUID, dict] = {i: {"sent_total": 0, "sent_today": 0, "active_days": 0, "last_attempt_at": None,
                                      "inbox": 0, "spam": 0, "missing": 0, "replies_received": 0, "days": {}}
                                  for i in ids}
    if not ids:
        return out
    today = _day_start(now, zone)
    local_day = func.date(func.timezone(zone.key, W.sent_at))
    initial_ok = (W.kind == "initial") & (W.status == "sent")
    since_start = W.sent_at >= Mailbox.warmup_started_at

    for sid, total, today_n, days, last in (await db.execute(
        select(W.sender_id,
               func.count().filter(initial_ok & since_start),
               func.count().filter(initial_ok & since_start & (W.sent_at >= today)),
               func.count(distinct(local_day)).filter(initial_ok & since_start & (W.sent_at < today)),
               func.max(W.sent_at).filter(W.kind == "initial"))
        .join(Mailbox, Mailbox.id == W.sender_id).where(W.sender_id.in_(ids)).group_by(W.sender_id)
    )).all():
        out[sid].update(sent_total=total, sent_today=today_n, active_days=days, last_attempt_at=last)

    for sid, placement, n in (await db.execute(
        select(W.sender_id, W.placement, func.count())
        .join(Mailbox, Mailbox.id == W.sender_id)
        .where(W.sender_id.in_(ids), W.status == "sent", W.placement.in_(("inbox", "spam", "missing")),
               W.sent_at >= now - timedelta(days=STATS_DAYS), since_start)
        .group_by(W.sender_id, W.placement)
    )).all():
        out[sid][placement] = n

    for rid, n in (await db.execute(
        select(W.recipient_id, func.count()).where(
            W.recipient_id.in_(ids), W.kind == "reply", W.status == "sent", W.sent_at >= now - timedelta(days=STATS_DAYS))
        .group_by(W.recipient_id)
    )).all():
        out[rid]["replies_received"] = n

    for sid, day, sent, inbox, spam in (await db.execute(
        select(W.sender_id, local_day,
               func.count().filter(initial_ok),
               func.count().filter((W.status == "sent") & (W.placement == "inbox")),
               func.count().filter((W.status == "sent") & (W.placement == "spam")))
        .join(Mailbox, Mailbox.id == W.sender_id)
        .where(W.sender_id.in_(ids), W.sent_at >= today - timedelta(days=13), since_start)
        .group_by(W.sender_id, local_day)
    )).all():
        out[sid]["days"][day.isoformat()] = {"sent": sent, "inbox": inbox, "spam": spam}
    return out


async def progress(db: AsyncSession, items: list[tuple[Mailbox, User]], now: datetime | None = None) -> dict[uuid.UUID, dict]:
    """The warmup engine's real progress for each mailbox (see the module docstring for the score)."""
    now = now or utcnow()
    pool = await _pool(db)
    by_zone: dict[str, list[Mailbox]] = {}
    zones: dict[str, ZoneInfo] = {}
    for mb, user in items:
        zone = tz(user.timezone)
        zones[zone.key] = zone
        by_zone.setdefault(zone.key, []).append(mb)
    raw: dict[uuid.UUID, dict] = {}
    for key, mbs in by_zone.items():
        raw.update(await _raw_stats(db, [m.id for m in mbs], zones[key], now))

    out: dict[uuid.UUID, dict] = {}
    for mb, user in items:
        zone = tz(user.timezone)
        s = raw[mb.id]
        w = settings_of(mb)
        total_days, required = plan(w)
        enabled = mb.warmup_enabled and mb.warmup_started_at is not None
        day = s["active_days"] + 1
        volume = min(1.0, s["sent_total"] / required) if required else 0.0
        checked = s["inbox"] + s["spam"] + s["missing"]
        inbox_rate = s["inbox"] / checked if checked else None
        placement = min(1.0, inbox_rate / INBOX_GOAL) if inbox_rate is not None else 0.0
        score = math.floor(100 * volume * placement + 1e-9) if enabled else 0
        reason = blocked_reason(mb, user) if mb.warmup_enabled else None
        partners = len(_partners(mb, pool))

        if not enabled:
            state = "off"
        elif reason:
            state = "blocked"
        elif partners == 0:
            state, reason = "blocked", "Waiting for another mailbox to join the warmup pool"
        elif volume >= 1 and inbox_rate is not None and inbox_rate >= INBOX_GOAL:
            state = "great"
        elif checked >= 5 and inbox_rate is not None and inbox_rate < ATTENTION_RATE:
            state = "attention"
        elif s["sent_total"] == 0:
            state = "starting"
        else:
            state = "ramping"

        today_local = now.astimezone(zone).date()
        daily = []
        for i in range(13, -1, -1):
            d = (today_local - timedelta(days=i)).isoformat()
            daily.append({"day": d, **s["days"].get(d, {"sent": 0, "inbox": 0, "spam": 0})})

        out[mb.id] = {
            "mailbox_id": mb.id, "state": state, "reason": reason, "score": score,
            "volume_percent": round(volume * 100), "inbox_rate": round(inbox_rate * 100) if inbox_rate is not None else None,
            "day": day, "total_days": total_days, "today_target": daily_target(w, day) if enabled else 0,
            "sent_today": s["sent_today"], "sent_total": s["sent_total"], "required_total": required,
            "inbox": s["inbox"], "spam": s["spam"], "missing": s["missing"], "replies_received": s["replies_received"],
            "partners": partners, "last_sent_at": s["last_attempt_at"], "last_error": mb.warmup_last_error,
            "daily": daily,
        }
    return out


# ── Sender ──────────────────────────────────────────────────────

def _is_due(user: User, s: dict, target: int, now: datetime) -> bool:
    """Spread today's remaining sends evenly over what's left of the owner's sending day."""
    local = now.astimezone(tz(user.timezone))
    if not (DAY_START <= local.hour < DAY_END):
        return False
    remaining = target - s["sent_today"]
    if remaining <= 0:
        return False
    left = (local.replace(hour=DAY_END, minute=0, second=0, microsecond=0) - local).total_seconds()
    gap = max(MIN_GAP_SECONDS, left / (remaining + 1))
    last = s["last_attempt_at"]
    return last is None or (now - last).total_seconds() >= gap * random.uniform(0.8, 1.2)


def _fail(row: WarmupEmail, mb: Mailbox, e: Exception) -> None:
    import aiosmtplib

    err = f"{type(e).__name__}: {e}"[:500]
    row.status, row.error = "failed", err
    mb.warmup_last_error = f"{ERR_SEND}: {err}"[:500]
    if isinstance(e, (aiosmtplib.SMTPAuthenticationError, RuntimeError)):
        mb.status, mb.last_error = "error", err  # same as the campaign engine: credentials are broken
    log.warning("warmup send from %s failed: %s", mb.email, err)


def _ok(mb: Mailbox) -> None:
    if (mb.warmup_last_error or "").startswith(ERR_SEND):
        mb.warmup_last_error = None


async def _send(db: AsyncSession, sender: Mailbox, rcpt: Mailbox, now: datetime, parent: WarmupEmail | None = None) -> bool:
    if parent:
        subject, text, html = warmup_content.compose_reply(parent.subject, sender.from_name, rcpt.from_name)
    else:
        subject, text, html = warmup_content.compose(sender.from_name, rcpt.from_name)
    header_id = transport.new_message_id(sender)
    msg = transport.build_message(
        sender, to=rcpt.email, subject=subject, html=html, text=text, message_id=header_id,
        in_reply_to=parent.message_id_header if parent else None, references=parent.message_id_header if parent else None,
    )
    row = WarmupEmail(sender_id=sender.id, recipient_id=rcpt.id, kind="reply" if parent else "initial",
                      parent_id=parent.id if parent else None, message_id_header=header_id, subject=subject[:300],
                      status="sent", sent_at=now)
    db.add(row)
    try:
        await transport.send(sender, msg)
    except Exception as e:  # noqa: BLE001 — record it, keep the pool going
        _fail(row, sender, e)
        return False
    _ok(sender)
    return True


def _pick_recipient(mb: Mailbox, pool: list[tuple[Mailbox, User]], received: dict, pairs: dict) -> Mailbox | None:
    partners = _partners(mb, pool)
    domain = mb.email.rsplit("@", 1)[-1].lower()
    other_domain = [p for p in partners if p.email.rsplit("@", 1)[-1].lower() != domain]
    choices = other_domain or partners
    if not choices:
        return None
    # Least-used pairing first, then the least-loaded inbox; random among the best few so pairings vary.
    choices.sort(key=lambda p: (pairs.get(p.id, 0), received.get(p.id, 0), random.random()))
    return random.choice(choices[:3])


async def _send_replies(db: AsyncSession, by_id: dict[uuid.UUID, tuple[Mailbox, User]], now: datetime) -> int:
    W = WarmupEmail
    due = (await db.execute(
        select(W).where(W.kind == "initial", W.reply_due_at.is_not(None), W.reply_due_at <= now, W.replied_at.is_(None))
        .order_by(W.reply_due_at).limit(MAX_SENDS_PER_TICK)
    )).scalars().all()
    sent = 0
    for parent in due:
        replier, target = by_id.get(parent.recipient_id), by_id.get(parent.sender_id)
        if not replier or not target:
            parent.reply_due_at = None  # one side left the pool
            continue
        if await _send(db, replier[0], target[0], now, parent=parent):
            parent.replied_at = now
            sent += 1
        else:
            parent.reply_due_at = now + timedelta(minutes=30) if now - parent.sent_at < timedelta(days=2) else None
        await db.commit()
    return sent


async def send_tick() -> None:
    now = utcnow()
    async with async_session() as db:
        pool = await _pool(db)
        if len(pool) < 2:
            return
        by_id = {mb.id: (mb, user) for mb, user in pool}
        await _send_replies(db, by_id, now)

        stats: dict[uuid.UUID, dict] = {}
        by_zone: dict[str, list[uuid.UUID]] = {}
        for mb, user in pool:
            by_zone.setdefault(tz(user.timezone).key, []).append(mb.id)
        for key, ids in by_zone.items():
            stats.update(await _raw_stats(db, ids, ZoneInfo(key), now))
        received = dict((await db.execute(
            select(WarmupEmail.recipient_id, func.count()).where(
                WarmupEmail.recipient_id.in_(list(by_id)), WarmupEmail.sent_at >= now - timedelta(days=1))
            .group_by(WarmupEmail.recipient_id)
        )).all())

        order = list(pool)
        random.shuffle(order)
        sends = 0
        for mb, user in order:
            if sends >= MAX_SENDS_PER_TICK or shutdown.requested:
                break
            s = stats[mb.id]
            if not _is_due(user, s, daily_target(settings_of(mb), s["active_days"] + 1), now):
                continue
            pairs = dict((await db.execute(
                select(WarmupEmail.recipient_id, func.count()).where(
                    WarmupEmail.sender_id == mb.id, WarmupEmail.sent_at >= now - timedelta(days=STATS_DAYS))
                .group_by(WarmupEmail.recipient_id)
            )).all())
            rcpt = _pick_recipient(mb, pool, received, pairs)
            if not rcpt:
                continue
            if await _send(db, mb, rcpt, now):
                received[rcpt.id] = received.get(rcpt.id, 0) + 1
            sends += 1
            await db.commit()
        if sends:
            log.info("warmup: %d email(s) sent", sends)


# ── IMAP checker (placement + spam rescue) ──────────────────────

async def check_tick() -> None:
    now = utcnow()
    W = WarmupEmail
    async with async_session() as db:
        rids = (await db.execute(
            select(distinct(W.recipient_id)).where(W.status == "sent", W.placement.is_(None), W.sent_at <= now - CHECK_AFTER)
        )).scalars().all()
    for rid in rids:
        try:
            await check_recipient(rid, now)
        except Exception:  # noqa: BLE001 — one broken inbox must not stall the rest
            log.exception("warmup check failed for %s", rid)


async def check_recipient(recipient_id: uuid.UUID, now: datetime | None = None) -> dict[str, int]:
    now = now or utcnow()
    W = WarmupEmail
    counts = {"inbox": 0, "spam": 0, "missing": 0}
    async with async_session() as db:
        emails = (await db.execute(
            select(W).where(W.recipient_id == recipient_id, W.status == "sent", W.placement.is_(None),
                            W.sent_at <= now - CHECK_AFTER).order_by(W.sent_at).limit(100)
        )).scalars().all()
        if not emails:
            return counts
        mb = await db.get(Mailbox, recipient_id)
        senders = {m.id: m for m in (await db.execute(
            select(Mailbox).where(Mailbox.id.in_({e.sender_id for e in emails})))).scalars()}
        try:
            conn = await transport.imap_conn(mb) if mb else None
            if not conn:
                raise RuntimeError("no IMAP access")
            found = await asyncio.to_thread(transport.warmup_check, conn, [e.message_id_header for e in emails])
        except Exception as e:  # noqa: BLE001
            if mb:
                mb.warmup_last_error = f"{ERR_CHECK}: {type(e).__name__}: {e}"[:500]
            for em in emails:  # the recipient's inbox was unreadable, which says nothing about the sender
                if now - em.sent_at > GIVE_UP_AFTER:
                    em.placement, em.checked_at = "unknown", now
            await db.commit()
            log.warning("warmup IMAP check for %s failed: %s", recipient_id, e)
            return counts

        for em in emails:
            where = found.get(em.message_id_header)
            if where:
                em.placement, em.checked_at = where, now
                counts[where] += 1
                sender = senders.get(em.sender_id)
                if em.kind == "initial" and sender and random.random() * 100 < settings_of(sender)["reply_rate"]:
                    em.reply_due_at = now + timedelta(minutes=random.randint(5, 90))
            elif now - em.sent_at > GIVE_UP_AFTER:
                em.placement, em.checked_at = "missing", now
                counts["missing"] += 1
        if mb and (mb.warmup_last_error or "").startswith(ERR_CHECK):
            mb.warmup_last_error = None
        await db.commit()
    if any(counts.values()):
        log.info("warmup check %s: %s", recipient_id, counts)
    return counts
