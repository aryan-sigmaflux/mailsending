import csv
import io
import json
import re
import uuid
from datetime import datetime

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import String, cast, delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import ARRAY, insert

from app.core.deps import DB, CurrentUser, get_owned
from app.models import Campaign, Contact, ContactList, Event, Mailbox, Message, SiteResearch, Suppression, Template, list_contacts
from app.models.campaign import DEFAULT_SCHEDULE, DEFAULT_SETTINGS
from app.models.contact import STANDARD_FIELDS
from app.schemas import ORM
from app.services import bulk_verify, graph, limits, outreach
from app.services.renderer import ALIASES, norm_key
from app.services.research import ENRICH_FIELDS

router = APIRouter(tags=["contacts"])

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
FIELD_LEN = {"first_name": 120, "last_name": 120, "city": 120, "country": 120, "phone": 60, "company": 200, "title": 200}


def _clip(k: str, v):
    return v[: FIELD_LEN.get(k, 255)] if isinstance(v, str) else v


MAX_TAGS = 30


def clean_tags(raw) -> list[str]:
    """Tags as stored: trimmed, lower-case, inner whitespace collapsed, ≤50 chars, unique, sorted.

    Accepts a list, or one string split on commas / semicolons / pipes (how tags usually look in a CSV cell)."""
    items = re.split(r"[,;|]", raw) if isinstance(raw, str) else (raw or [])
    out = {" ".join(str(t).split()).lower()[:50].strip() for t in items}
    return sorted(t for t in out if t)[:MAX_TAGS]


class ListIn(BaseModel):
    name: str
    description: str = ""


class ListOut(ORM):
    id: uuid.UUID
    name: str
    description: str
    source: str
    columns: list
    created_at: datetime
    contact_count: int = 0


class ContactOut(ORM):
    id: uuid.UUID
    email: str
    first_name: str
    last_name: str
    company: str
    title: str
    phone: str
    website: str
    linkedin_url: str
    city: str
    country: str
    fields: dict
    source: str
    tags: list[str] = []
    verify_status: str
    verify_reason: str
    unsubscribed: bool
    research_domain: str | None = None
    created_at: datetime
    # Filled per page: the do-not-contact entry blocking this address, and what we've sent it so far.
    dnc: dict | None = None
    history: dict | None = None


async def annotate(db, user_id, contacts) -> list[ContactOut]:
    emails = [c.email for c in contacts]
    dnc, hist = await outreach.dnc_entries(db, user_id, emails), await outreach.history(db, user_id, emails)
    return [ContactOut.model_validate(c).model_copy(update={"dnc": dnc.get(c.email), "history": hist.get(c.email)})
            for c in contacts]


class ContactIn(BaseModel):
    """One contact entered by hand. Blank fields leave an existing contact's values untouched."""
    email: EmailStr
    first_name: str = ""
    last_name: str = ""
    full_name: str = Field("", description="Split into first / last name when those are blank; kept as {{FullName}} if it differs")
    company: str = ""
    title: str = ""
    phone: str = ""
    website: str = ""
    linkedin_url: str = ""
    city: str = ""
    country: str = ""
    fields: dict = {}
    tags: list[str] = []
    list_id: uuid.UUID | None = None


class ContactAddOut(ContactOut):
    existed: bool = False  # the address was already in the account; blank fields kept their old values


async def _count_in_list(db, list_id) -> int:
    return (await db.execute(select(func.count()).select_from(list_contacts).where(list_contacts.c.list_id == list_id))).scalar_one()


# ── Lists ───────────────────────────────────────────────────────

@router.get("/lists", response_model=list[ListOut])
async def get_lists(user: CurrentUser, db: DB):
    rows = (await db.execute(
        select(ContactList, func.count(list_contacts.c.contact_id))
        .outerjoin(list_contacts, list_contacts.c.list_id == ContactList.id)
        .where(ContactList.user_id == user.id).group_by(ContactList.id).order_by(ContactList.created_at.desc())
    )).all()
    return [ListOut.model_validate(lst).model_copy(update={"contact_count": n}) for lst, n in rows]


@router.post("/lists", response_model=ListOut, status_code=201)
async def create_list(body: ListIn, user: CurrentUser, db: DB):
    lst = ContactList(user_id=user.id, name=body.name.strip() or "Untitled list", description=body.description)
    db.add(lst)
    await db.commit()
    await db.refresh(lst)
    return lst


@router.patch("/lists/{list_id}", response_model=ListOut)
async def rename_list(list_id: uuid.UUID, body: ListIn, user: CurrentUser, db: DB):
    lst = await get_owned(db, ContactList, list_id, user)
    lst.name, lst.description = body.name.strip() or lst.name, body.description
    await db.commit()
    return ListOut.model_validate(lst).model_copy(update={"contact_count": await _count_in_list(db, lst.id)})


@router.delete("/lists/{list_id}", status_code=204)
async def delete_list(list_id: uuid.UUID, user: CurrentUser, db: DB, delete_contacts: bool = False):
    lst = await get_owned(db, ContactList, list_id, user)
    if delete_contacts:
        ids = select(list_contacts.c.contact_id).where(list_contacts.c.list_id == lst.id)
        await db.execute(delete(Contact).where(Contact.user_id == user.id, Contact.id.in_(ids)))
    await db.delete(lst)
    await db.commit()


def _map_header(h: str) -> str:
    """CSV header → standard field name, or a cleaned custom field name."""
    k = norm_key(h)
    for f in STANDARD_FIELDS:
        if norm_key(f) == k:
            return f
    if k in ("emailaddress", "mail", "workemail", "emailid"):
        return "email"
    if k in ("tags", "tag", "labels", "label"):
        return "tags"
    if k in ALIASES and ALIASES[k] in STANDARD_FIELDS:
        return ALIASES[k]
    return h.strip()


@router.post("/lists/{list_id}/import")
async def import_csv(
    list_id: uuid.UUID, user: CurrentUser, db: DB,
    file: UploadFile = File(...),
    mapping: str = Form("{}", description='Optional JSON {"CSV Header": "first_name" | "custom name" | ""}'),
    skip_dnc: bool = Form(True, description="Leave out addresses on the do-not-contact list (by address or domain)"),
    tags: str = Form("", description="Comma-separated tags added to every imported row (on top of a 'tags' column)"),
):
    lst = await get_owned(db, ContactList, list_id, user)
    raw = await file.read()
    if len(raw) > 20 * 1024 * 1024:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "CSV is larger than 20 MB")
    text = raw.decode("utf-8-sig", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    headers = reader.fieldnames or []
    user_map: dict = json.loads(mapping or "{}")
    col_map = {h: (user_map[h] if h in user_map else _map_header(h)) for h in headers}
    if "email" not in col_map.values():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No email column found — map one of the columns to 'email'")

    remaining = await limits.contacts_remaining(db, user)
    suppressed = set((await db.execute(select(Suppression.email).where(Suppression.user_id == user.id))).scalars())
    stats = {"rows": 0, "imported": 0, "updated": 0, "invalid": 0, "duplicates": 0, "suppressed": 0, "over_limit": 0,
             "previously_contacted": 0}
    custom_cols: set[str] = set(lst.columns or [])
    seen: set[str] = set()
    import_tags = clean_tags(tags)

    for row in reader:
        stats["rows"] += 1
        values = {"fields": {}}
        row_tags = list(import_tags)
        for h, target in col_map.items():
            if not target:
                continue
            v = (row.get(h) or "").strip()
            if target == "tags":
                row_tags += clean_tags(v)
            elif target in STANDARD_FIELDS:
                values[target] = v
            elif v:
                values["fields"][target] = v
                custom_cols.add(target)
        email = (values.get("email") or "").lower()
        if not EMAIL_RE.match(email):
            stats["invalid"] += 1
            continue
        if email in seen:
            stats["duplicates"] += 1
            continue
        seen.add(email)
        if email in suppressed or outreach.domain_key(email) in suppressed:
            stats["suppressed"] += 1
            if skip_dnc:
                continue
        values["email"] = email
        existing = (await db.execute(select(Contact).where(Contact.user_id == user.id, Contact.email == email))).scalar_one_or_none()
        if existing:
            for k, v in values.items():
                if k == "fields":
                    existing.fields = {**(existing.fields or {}), **v}
                elif v and k != "email":
                    setattr(existing, k, _clip(k, v))
            existing.tags = clean_tags([*(existing.tags or []), *row_tags])
            contact = existing
            stats["updated"] += 1
        else:
            if remaining <= 0:
                stats["over_limit"] += 1
                continue
            contact = Contact(user_id=user.id, source="csv", tags=clean_tags(row_tags), **{k: _clip(k, v) for k, v in values.items()})
            db.add(contact)
            await db.flush()
            remaining -= 1
            stats["imported"] += 1
        await db.execute(insert(list_contacts).values(list_id=lst.id, contact_id=contact.id).on_conflict_do_nothing())

    lst.columns = sorted(custom_cols)
    lst.source = "csv" if lst.source == "manual" else lst.source
    await db.commit()

    # Flag, right in the import result, every row we must not email or have emailed before.
    dnc = await outreach.dnc_entries(db, user.id, seen)
    hist = await outreach.history(db, user.id, seen)
    stats["previously_contacted"] = len(hist)
    flagged = [{"email": e, "dnc": dnc.get(e), "history": hist.get(e), "skipped": skip_dnc and e in dnc}
               for e in sorted(set(dnc) | set(hist))]
    flagged.sort(key=lambda f: (f["dnc"] is None, -(f["history"] or {}).get("sent", 0), f["email"]))
    return {**stats, "skip_dnc": skip_dnc, "flagged": flagged[:500], "flagged_total": len(flagged), "columns": col_map}


@router.post("/lists/{list_id}/preview-headers")
async def preview_headers(list_id: uuid.UUID, user: CurrentUser, db: DB, file: UploadFile = File(...)):
    await get_owned(db, ContactList, list_id, user)
    text = (await file.read(256 * 1024)).decode("utf-8-sig", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    sample = [row for _, row in zip(range(3), reader)]
    headers = reader.fieldnames or []
    return {"headers": [{"name": h, "suggested": _map_header(h), "sample": [r.get(h, "") for r in sample]} for h in headers]}


# ── Contacts ────────────────────────────────────────────────────

class ContactFilter(BaseModel):
    """Which contacts a list view (or a bulk action on "everything matching") covers."""
    list_id: uuid.UUID | None = None
    q: str = ""
    status: str = Field("", description="Verification status: valid | invalid | catch_all | risky | unknown")
    tags: list[str] = Field([], description="Contacts carrying ANY of these tags")
    untagged: bool = False
    research: str = Field("", pattern="^(|none|done|pending|failed)$")
    contacted: str = Field("", pattern="^(|yes|no)$")
    dnc: str = Field("", pattern="^(|yes|no)$")


def filtered(user_id, f: ContactFilter):
    stmt = select(Contact).where(Contact.user_id == user_id)
    if f.research:
        has = select(SiteResearch.id).where(SiteResearch.user_id == user_id, SiteResearch.domain == Contact.research_domain)
        if f.research == "none":
            stmt = stmt.where(~has.where(SiteResearch.status.in_(("done", "queued", "running"))).exists())
        else:
            states = {"done": ("done",), "pending": ("queued", "running"), "failed": ("failed", "cancelled")}[f.research]
            stmt = stmt.where(has.where(SiteResearch.status.in_(states)).exists())
    if f.list_id:
        stmt = stmt.where(Contact.id.in_(select(list_contacts.c.contact_id).where(list_contacts.c.list_id == f.list_id)))
    if f.q:
        like = f"%{f.q.lower()}%"
        stmt = stmt.where(or_(Contact.email.like(like), func.lower(Contact.first_name).like(like),
                              func.lower(Contact.last_name).like(like), func.lower(Contact.company).like(like)))
    if f.status:
        stmt = stmt.where(Contact.verify_status == f.status)
    if f.tags:
        stmt = stmt.where(Contact.tags.overlap(cast(clean_tags(f.tags), ARRAY(String))))
    if f.untagged:
        stmt = stmt.where(func.cardinality(Contact.tags) == 0)
    if f.contacted:
        cond = outreach.contacted_clause(user_id, Contact.email)
        stmt = stmt.where(cond if f.contacted == "yes" else ~cond)
    if f.dnc:
        cond = outreach.dnc_clause(user_id, Contact.email)
        stmt = stmt.where(cond if f.dnc == "yes" else ~cond)
    return stmt


@router.get("/contacts")
async def get_contacts(
    user: CurrentUser, db: DB,
    list_id: uuid.UUID | None = None, q: str = "", status_filter: str = Query("", alias="status"),
    page: int = Query(1, ge=1), size: int = Query(50, ge=1, le=500),
    tag: list[str] = Query([], description="Repeat to match contacts carrying any of several tags"),
    untagged: bool = Query(False, description="Only contacts without any tag"),
    research: str = Query("", pattern="^(|none|done|pending|failed)$", description="Filter by website research state"),
    contacted: str = Query("", pattern="^(|yes|no)$", description="Only leads we have (yes) / haven't (no) emailed"),
    dnc: str = Query("", pattern="^(|yes|no)$", description="Only leads on (yes) / off (no) the do-not-contact list"),
    id: list[uuid.UUID] = Query([], description="Only these contacts (e.g. to show a campaign's hand-picked leads)"),
):
    f = ContactFilter(list_id=list_id, q=q, status=status_filter, tags=tag, untagged=untagged, research=research,
                      contacted=contacted, dnc=dnc)
    stmt = filtered(user.id, f)
    if id:
        stmt = stmt.where(Contact.id.in_(id))
    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    rows = (await db.execute(stmt.order_by(Contact.created_at.desc(), Contact.id).offset((page - 1) * size).limit(size))).scalars().all()
    return {"total": total, "items": await annotate(db, user.id, rows)}


@router.get("/contacts/tags")
async def contact_tags(user: CurrentUser, db: DB):
    """Every tag in use, with how many contacts carry it (most used first), plus the untagged count."""
    t = func.unnest(Contact.tags).label("tag")
    sub = select(t).where(Contact.user_id == user.id).subquery()
    rows = (await db.execute(select(sub.c.tag, func.count()).group_by(sub.c.tag).order_by(func.count().desc(), sub.c.tag))).all()
    untagged = (await db.execute(select(func.count()).select_from(Contact)
                                 .where(Contact.user_id == user.id, func.cardinality(Contact.tags) == 0))).scalar_one()
    return {"tags": [{"tag": tag, "count": n} for tag, n in rows], "untagged": untagged}


class BulkIn(BaseModel):
    """Act on hand-picked contacts (``ids``) or on every contact matching ``filter`` — exactly one of the two."""
    ids: list[uuid.UUID] | None = None
    filter: ContactFilter | None = None
    action: str = Field(pattern="^(add_tags|remove_tags|set_tags|delete|verify|campaign)$")
    tags: list[str] = []
    campaign_name: str = ""


async def _resolve_ids(db, user, body: BulkIn) -> list[uuid.UUID]:
    if (body.ids is None) == (body.filter is None):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Pass either ids or filter")
    if body.ids is not None:
        stmt = select(Contact.id).where(Contact.user_id == user.id, Contact.id.in_(body.ids))
    else:
        if body.filter.list_id:
            await get_owned(db, ContactList, body.filter.list_id, user)
        stmt = filtered(user.id, body.filter).with_only_columns(Contact.id)
    return list((await db.execute(stmt.order_by(Contact.created_at.desc(), Contact.id))).scalars())


def _chunks(ids: list, n: int = 5000):
    for i in range(0, len(ids), n):
        yield ids[i:i + n]


@router.post("/contacts/bulk")
async def bulk_contacts(body: BulkIn, user: CurrentUser, db: DB):
    """Tag, untag, delete, verify, or start a draft campaign for a set of contacts."""
    ids = await _resolve_ids(db, user, body)
    tags = clean_tags(body.tags)
    if body.action in ("add_tags", "remove_tags") and not tags:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Name at least one tag")
    if not ids:
        return {"action": body.action, "affected": 0}

    if body.action == "verify":
        credits = await limits.verification_credits_left(db, user)
        if credits <= 0:
            raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, "No verification credits left this month")
        emails = list((await db.execute(select(Contact.email).where(Contact.id.in_(ids)))).scalars())
        queued, skipped = await bulk_verify.enqueue(user.id, emails, credits)
        return {"action": "verify", "affected": len(ids), "queued": queued, "skipped_no_credits": skipped}

    if body.action == "campaign":
        camp = Campaign(user_id=user.id, name=(body.campaign_name.strip() or f"Campaign · {len(ids)} contacts")[:200],
                        contact_ids=[str(i) for i in ids], schedule={**DEFAULT_SCHEDULE, "mode": "instant"},
                        settings=dict(DEFAULT_SETTINGS))
        db.add(camp)
        await db.commit()
        return {"action": "campaign", "affected": len(ids), "campaign_id": camp.id}

    for chunk in _chunks(ids):
        where = (Contact.user_id == user.id, Contact.id.in_(chunk))
        if body.action == "delete":
            await db.execute(delete(Contact).where(*where))
        elif body.action == "set_tags":
            await db.execute(update(Contact).where(*where).values(tags=tags))
        elif body.action == "add_tags":
            await db.execute(update(Contact).where(*where).values(tags=text(
                "ARRAY(SELECT DISTINCT t FROM unnest(contacts.tags || CAST(:new_tags AS varchar(50)[])) AS t ORDER BY t)"
            ).bindparams(new_tags=tags)))
        else:
            await db.execute(update(Contact).where(*where).values(tags=text(
                "ARRAY(SELECT t FROM unnest(contacts.tags) AS t WHERE t <> ALL(CAST(:old_tags AS varchar(50)[])) ORDER BY t)"
            ).bindparams(old_tags=tags)))
    await db.commit()
    return {"action": body.action, "affected": len(ids)}


@router.get("/contacts/summary")
async def contacts_summary(user: CurrentUser, db: DB):
    """Counts for the Contacts tab filter chips."""
    base = select(func.count()).select_from(Contact).where(Contact.user_id == user.id)
    total = (await db.execute(base)).scalar_one()
    contacted = (await db.execute(base.where(outreach.contacted_clause(user.id, Contact.email)))).scalar_one()
    dnc = (await db.execute(base.where(outreach.dnc_clause(user.id, Contact.email)))).scalar_one()
    entries = (await db.execute(select(func.count()).select_from(Suppression).where(Suppression.user_id == user.id))).scalar_one()
    return {"total": total, "contacted": contacted, "never_contacted": total - contacted, "dnc": dnc, "dnc_entries": entries}


@router.get("/contacts/{contact_id}/history")
async def contact_history(contact_id: uuid.UUID, user: CurrentUser, db: DB):
    """Every email sent to this lead: campaign, step, mailbox, and what they did with it (opens, clicked links, reply)."""
    c = await get_owned(db, Contact, contact_id, user)
    rows = (await db.execute(
        select(Message, Campaign, Mailbox.email, Template.name)
        .outerjoin(Campaign, Campaign.id == Message.campaign_id)
        .outerjoin(Mailbox, Mailbox.id == Message.mailbox_id)
        .outerjoin(Template, Template.id == Message.template_id)
        .where(Message.user_id == user.id, Message.to_email == c.email).order_by(Message.sent_at.desc())
    )).all()
    clicks = await human_clicks(db, [m.id for m, *_ in rows])
    graphs: dict = {}
    messages = []
    for m, camp, mb, tname in rows:
        stage = None
        if camp:
            stage = {**graph.stage_of(graphs.setdefault(camp.id, graph.campaign_graph(camp)), m.node_id), "template": tname}
        messages.append({
            "id": m.id, "subject": m.subject, "status": m.status, "error": m.error, "sent_at": m.sent_at, "mailbox": mb,
            "campaign": camp.name if camp else None, "campaign_id": camp.id if camp else None,
            "campaign_kind": camp.kind if camp else None, "stage": stage, "template": tname,
            "opened_at": m.opened_at, "open_count": m.open_count, "clicked_at": m.clicked_at, "click_count": m.click_count,
            "clicks": clicks.get(m.id, []), "replied_at": m.replied_at, "reply": m.reply_snippet, "reply_by_other": m.reply_by_other,
        })
    out = (await annotate(db, user.id, [c]))[0]
    return {"contact": out, "messages": messages}


async def human_clicks(db, message_ids: list) -> dict:
    """message id → [{url, at}] for link clicks by people (security scanners click every link on delivery)."""
    out: dict = {}
    if not message_ids:
        return out
    for ev in (await db.execute(
        select(Event).where(Event.message_id.in_(message_ids), Event.kind == "click").order_by(Event.created_at)
    )).scalars():
        if not (ev.meta or {}).get("machine"):
            out.setdefault(ev.message_id, []).append({"url": ev.url, "at": ev.created_at})
    return out


@router.post("/contacts", response_model=ContactAddOut, status_code=201)
async def add_contact(body: ContactIn, user: CurrentUser, db: DB):
    """Add one contact by hand (or fill in details on an existing one with the same email)."""
    email = body.email.lower()
    if body.list_id:
        await get_owned(db, ContactList, body.list_id, user)
    values = {f: " ".join(str(getattr(body, f)).split()) for f in STANDARD_FIELDS if f != "email"}
    full = " ".join(body.full_name.split())
    if full and not values["first_name"] and not values["last_name"]:
        first, _, last = full.partition(" ")
        values["first_name"], values["last_name"] = first, last
    fields = {k: v for k, v in body.fields.items() if v not in (None, "")}
    if full and full != f"{values['first_name']} {values['last_name']}".strip():
        fields["FullName"] = full  # e.g. a middle name — {{FullName}} uses this over "First Last"

    c = (await db.execute(select(Contact).where(Contact.user_id == user.id, Contact.email == email))).scalar_one_or_none()
    existed = c is not None
    if not c:
        if await limits.contacts_remaining(db, user) <= 0:
            raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, f"Contact limit reached ({user.max_contacts})")
        c = Contact(user_id=user.id, email=email, source="manual", tags=[], fields={})
        db.add(c)
    for k, v in values.items():
        if v:
            setattr(c, k, _clip(k, v))
    if fields:
        c.fields = {**(c.fields or {}), **fields}
    if body.tags:
        c.tags = clean_tags([*(c.tags or []), *body.tags])
    await db.flush()
    if body.list_id:
        await db.execute(insert(list_contacts).values(list_id=body.list_id, contact_id=c.id).on_conflict_do_nothing())
    await db.commit()
    await db.refresh(c)
    out = (await annotate(db, user.id, [c]))[0]
    return ContactAddOut(**out.model_dump(), existed=existed)


class TagsIn(BaseModel):
    tags: list[str]


@router.put("/contacts/{contact_id}/tags", response_model=list[str])
async def set_contact_tags(contact_id: uuid.UUID, body: TagsIn, user: CurrentUser, db: DB):
    c = await get_owned(db, Contact, contact_id, user)
    c.tags = clean_tags(body.tags)
    await db.commit()
    return c.tags


@router.delete("/contacts/{contact_id}", status_code=204)
async def delete_contact(contact_id: uuid.UUID, user: CurrentUser, db: DB):
    c = await get_owned(db, Contact, contact_id, user)
    await db.delete(c)
    await db.commit()


@router.get("/variables")
async def variables(user: CurrentUser, db: DB):
    """Every variable available to templates: standard fields + custom columns across lists."""
    custom: set[str] = set()
    for cols in (await db.execute(select(ContactList.columns).where(ContactList.user_id == user.id))).scalars():
        custom.update(cols or [])
    standard = [
        {"key": "FirstName", "label": "First name"}, {"key": "LastName", "label": "Last name"},
        {"key": "FullName", "label": "Full name"}, {"key": "Email", "label": "Email"},
        {"key": "Company", "label": "Company"}, {"key": "Title", "label": "Job title"},
        {"key": "Website", "label": "Website"}, {"key": "City", "label": "City"}, {"key": "Country", "label": "Country"},
        {"key": "LinkedinUrl", "label": "LinkedIn URL"}, {"key": "Phone", "label": "Phone"},
    ]
    system = [{"key": "sender_name", "label": "Sender name"}, {"key": "unsubscribe_url", "label": "Unsubscribe link"}]
    research_vars = [{"key": "".join(w.capitalize() for w in k.split("_")), "label": label} for k, label in ENRICH_FIELDS]
    custom -= {k for k, _ in ENRICH_FIELDS}
    return {"standard": standard, "custom": [{"key": c, "label": c} for c in sorted(custom)], "research": research_vars,
            "system": system}


# ── Suppression list ───────────────────────────────────────────

class SuppressIn(BaseModel):
    """Addresses ("a@x.com") or whole domains ("x.com", "@x.com"), e.g. pasted one per line."""
    emails: list[str]
    note: str = ""


@router.get("/suppressions")
async def list_suppressions(
    user: CurrentUser, db: DB, q: str = "", reason: str = Query("", pattern="^(|manual|unsubscribed|bounced|complained)$"),
    kind: str = Query("", pattern="^(|email|domain)$"), page: int = Query(1, ge=1), size: int = Query(50, ge=1, le=500),
):
    """The do-not-contact list, newest first."""
    stmt = select(Suppression).where(Suppression.user_id == user.id)
    if q:
        stmt = stmt.where(or_(Suppression.email.like(f"%{q.lower()}%"), func.lower(Suppression.note).like(f"%{q.lower()}%")))
    if reason:
        stmt = stmt.where(Suppression.reason == reason)
    if kind:
        stmt = stmt.where(Suppression.email.startswith("@") if kind == "domain" else ~Suppression.email.startswith("@"))
    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    counts = dict((await db.execute(
        select(Suppression.reason, func.count()).where(Suppression.user_id == user.id).group_by(Suppression.reason)
    )).all())
    rows = (await db.execute(stmt.order_by(Suppression.created_at.desc()).offset((page - 1) * size).limit(size))).scalars().all()
    return {"total": total, "counts": counts, "items": [
        {"email": s.email, "is_domain": s.email.startswith("@"), "reason": s.reason,
         "label": outreach.REASON_LABELS.get(s.reason, s.reason), "note": s.note or "", "created_at": s.created_at}
        for s in rows]}


@router.post("/suppressions")
async def add_suppressions(body: SuppressIn, user: CurrentUser, db: DB):
    entries, invalid = set(), []
    for raw in body.emails:
        e = outreach.normalize_entry(raw)
        if e:
            entries.add(e)
        elif raw.strip():
            invalid.append(raw.strip()[:200])
    added = 0
    for e in sorted(entries):
        res = await db.execute(insert(Suppression).values(user_id=user.id, email=e, reason="manual", note=body.note[:500])
                               .on_conflict_do_nothing())
        added += res.rowcount or 0
    await db.commit()
    return {"added": added, "already_listed": len(entries) - added, "invalid": invalid[:50]}


@router.delete("/suppressions/{email}", status_code=204)
async def remove_suppression(email: str, user: CurrentUser, db: DB):
    e = email.strip().lower()
    await db.execute(delete(Suppression).where(Suppression.user_id == user.id, Suppression.email == e))
    if not e.startswith("@"):  # an unsubscribe also flags the contact — taking them off the list clears that too
        for c in (await db.execute(select(Contact).where(Contact.user_id == user.id, Contact.email == e))).scalars():
            c.unsubscribed = False
    await db.commit()
