"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Ban, Contact as ContactIcon, Eye, FileUp, Globe, History, MailCheck, MousePointerClick, Plus, Reply, Search, Send, Tag as TagIcon, Trash } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { AddContactModal } from "@/components/AddContactModal";
import { ContactHistoryModal, OutreachBadges } from "@/components/outreach";
import { TagBadge, TagInput } from "@/components/tags";
import { toast } from "@/components/toast";
import { Empty, Field, Modal, PageHeader, Seg, Skeleton, Spinner, VerifyBadge, confirmAction } from "@/components/ui";
import { del, get, post } from "@/lib/api";
import { ago, num } from "@/lib/format";
import type { Contact, Paged, TagSummary, VerifyStatus } from "@/lib/types";

interface Summary { total: number; contacted: number; never_contacted: number; dnc: number; dnc_entries: number }
interface DncRow { email: string; is_domain: boolean; reason: string; label: string; note: string; created_at: string }

const SIZE = 50;

function Pager({ page, total, onPage }: { page: number; total: number; onPage: (p: number) => void }) {
  if (total <= SIZE) return null;
  return (
    <div className="flex justify-end items-center gap-2 mt-4 text-[12.5px] text-txt-2">
      Page {page} of {Math.ceil(total / SIZE)}
      <button className="btn btn-sm btn-dark" disabled={page === 1} onClick={() => onPage(page - 1)}>Prev</button>
      <button className="btn btn-sm btn-dark" disabled={page * SIZE >= total} onClick={() => onPage(page + 1)}>Next</button>
    </div>
  );
}

type Show = "all" | "contacted" | "never" | "dnc";
const SHOW_QS: Record<Show, Record<string, string>> = { all: {}, contacted: { contacted: "yes" }, never: { contacted: "no" }, dnc: { dnc: "yes" } };
type Health = "" | VerifyStatus;
const HEALTH: { value: Health; label: string }[] = [
  { value: "", label: "Any email health" }, { value: "valid", label: "Valid" }, { value: "risky", label: "Risky" },
  { value: "catch_all", label: "Catch-all" }, { value: "invalid", label: "Invalid" }, { value: "unknown", label: "Not verified yet" },
];
const UNTAGGED = "\u0000untagged";

type BulkAction = "add_tags" | "remove_tags" | "set_tags" | "delete" | "verify" | "campaign";
interface BulkResult { action: BulkAction; affected: number; queued?: number; skipped_no_credits?: number; campaign_id?: string }
/** Who a bulk action covers: hand-picked rows, or every contact matching the current filters. */
type Target = { ids: string[] } | { filter: Record<string, unknown> };

/** Tag a set of contacts (add / remove), or edit one contact's tags (set). */
function TagModal({ mode, count, initial, suggestions, busy, onClose, onSubmit }: {
  mode: "add_tags" | "remove_tags" | "set_tags"; count: number; initial: string[]; suggestions: string[]; busy: boolean;
  onClose: () => void; onSubmit: (tags: string[]) => void;
}) {
  const [tags, setTags] = useState<string[]>(initial);
  const title = { add_tags: "Add tags", remove_tags: "Remove tags", set_tags: "Edit tags" }[mode];
  const sub = mode === "set_tags" ? "Tags on this contact" : `${num(count)} contact${count === 1 ? "" : "s"}`;
  return (
    <Modal open onClose={onClose} title={title} sub={sub}
      footer={<><button className="btn btn-dark" onClick={onClose}>Cancel</button>
        <button className="btn btn-primary" disabled={busy || (mode !== "set_tags" && !tags.length)} onClick={() => onSubmit(tags)}>{busy ? <Spinner /> : mode === "remove_tags" ? "Remove" : "Save"}</button></>}>
      <TagInput value={tags} onChange={setTags} suggestions={suggestions} autoFocus />
      {mode === "remove_tags" && suggestions.length > 0 && (
        <div className="flex flex-wrap gap-1.5 mt-3">
          {suggestions.filter((t) => !tags.includes(t)).slice(0, 24).map((t) => (
            <button key={t} type="button" className="chip" style={{ padding: "3px 10px", fontSize: 12 }} onClick={() => setTags([...tags, t])}><span>{t}</span></button>
          ))}
        </div>
      )}
      <p className="text-[11.5px] text-muted mt-3">Tags are stored lower-case. Use them to filter here, and to pick who a campaign goes to.</p>
    </Modal>
  );
}

function AllContacts({ summary }: { summary?: Summary }) {
  const qc = useQueryClient();
  const router = useRouter();
  const [show, setShow] = useState<Show>("all");
  const [q, setQ] = useState("");
  const [tags, setTags] = useState<string[]>([]);
  const [health, setHealth] = useState<Health>("");
  const [page, setPage] = useState(1);
  const [open, setOpen] = useState<string | null>(null);
  const [sel, setSel] = useState<Set<string>>(new Set());
  const [allMatching, setAllMatching] = useState(false);
  const [tagModal, setTagModal] = useState<{ mode: "add_tags" | "remove_tags" | "set_tags"; target: Target; count: number; initial: string[] } | null>(null);
  const [campaignFor, setCampaignFor] = useState<{ target: Target; count: number } | null>(null);
  const [campaignName, setCampaignName] = useState("");
  const [adding, setAdding] = useState(false);

  const untagged = tags.includes(UNTAGGED);
  const realTags = tags.filter((t) => t !== UNTAGGED);
  const filter = { q, status: health, tags: realTags, untagged, ...SHOW_QS[show] };
  const qs = new URLSearchParams({ q, page: String(page), size: String(SIZE), status: health, ...SHOW_QS[show], ...(untagged ? { untagged: "true" } : {}) });
  realTags.forEach((t) => qs.append("tag", t));
  const list = useQuery({ queryKey: ["contacts", "all", show, q, tags, health, page], queryFn: () => get<Paged<Contact>>(`/contacts?${qs}`) });
  const tagSummary = useQuery({ queryKey: ["contact-tags"], queryFn: () => get<TagSummary>("/contacts/tags") });
  const allTags = tagSummary.data?.tags.map((t) => t.tag) ?? [];

  // Any filter change starts a fresh selection — "all matching" would otherwise silently change meaning.
  const reset = () => { setPage(1); setSel(new Set()); setAllMatching(false); };
  const refresh = () => ["contacts", "contacts-summary", "contact-tags", "contact-history"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));

  const bulk = useMutation({
    mutationFn: (v: { action: BulkAction; target: Target; tags?: string[]; campaign_name?: string }) =>
      post<BulkResult>("/contacts/bulk", { ...v.target, action: v.action, tags: v.tags ?? [], campaign_name: v.campaign_name ?? "" }),
    onSuccess: (r) => {
      const n = `${num(r.affected)} contact${r.affected === 1 ? "" : "s"}`;
      if (r.action === "campaign" && r.campaign_id) { toast.ok(`Draft campaign created for ${n}`); router.push(`/campaigns/${r.campaign_id}`); return; }
      if (r.action === "verify") toast.ok(`${num(r.queued ?? 0)} queued for verification${r.skipped_no_credits ? ` · ${num(r.skipped_no_credits)} skipped (no credits left)` : ""} — progress is on the Verifier page`);
      else toast.ok({ add_tags: `Tagged ${n}`, remove_tags: `Removed tags from ${n}`, set_tags: "Tags saved", delete: `Deleted ${n}` }[r.action as "add_tags"]);
      setTagModal(null);
      if (r.action === "delete") { setSel(new Set()); setAllMatching(false); }
      refresh();
    },
    onError: toast.err,
  });

  const items = list.data?.items ?? [];
  const total = list.data?.total ?? 0;
  const pageIds = items.map((c) => c.id);
  const pageAll = pageIds.length > 0 && pageIds.every((id) => sel.has(id));
  const selCount = allMatching ? total : sel.size;
  const target: Target = allMatching ? { filter } : { ids: [...sel] };
  const toggle = (id: string) => { setAllMatching(false); setSel((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; }); };
  const togglePage = () => { setAllMatching(false); setSel((s) => { const n = new Set(s); pageIds.forEach((id) => (pageAll ? n.delete(id) : n.add(id))); return n; }); };
  const confirmDelete = (t: Target, what: string) => {
    if (confirmAction(`Delete ${what}?\n\nThey're removed from every list and from any campaign they're enrolled in. Emails already sent stay in your history and analytics. This can't be undone.`))
      bulk.mutate({ action: "delete", target: t });
  };

  const s = summary;
  const opts: { value: Show; label: string }[] = [
    { value: "all", label: `All${s ? ` · ${num(s.total)}` : ""}` },
    { value: "contacted", label: `Contacted${s ? ` · ${num(s.contacted)}` : ""}` },
    { value: "never", label: `Never contacted${s ? ` · ${num(s.never_contacted)}` : ""}` },
    { value: "dnc", label: `Do not contact${s ? ` · ${num(s.dnc)}` : ""}` },
  ];
  const filtered = q || show !== "all" || tags.length || health;

  return (
    <article className="card in" style={{ minWidth: 0 }}>
      <div className="flex items-center gap-3 flex-wrap">
        <Seg value={show} options={opts} onChange={(v) => { setShow(v); reset(); }} />
        <span className="flex-1" />
        <select className="select" style={{ width: 190 }} value={health} onChange={(e) => { setHealth(e.target.value as Health); reset(); }} aria-label="Email health">
          {HEALTH.map((h) => <option key={h.value} value={h.value}>{h.label}</option>)}
        </select>
        <div className="ask" style={{ height: 38, width: 260 }}><Search /><input placeholder="Search email, name, company" value={q} onChange={(e) => { setQ(e.target.value); reset(); }} /></div>
        <button className="btn btn-primary" onClick={() => setAdding(true)}><Plus /> Add contact</button>
      </div>

      {!!(tagSummary.data && (tagSummary.data.tags.length || tags.length)) && (
        <div className="flex items-center gap-1.5 flex-wrap mt-3">
          <TagIcon width={14} className="text-muted mr-1" />
          {tagSummary.data.tags.map(({ tag, count }) => (
            <button key={tag} type="button" className={`chip ${tags.includes(tag) ? "on" : ""}`} style={{ padding: "3px 10px", fontSize: 12 }}
              onClick={() => { setTags(tags.includes(tag) ? tags.filter((t) => t !== tag) : [...tags.filter((t) => t !== UNTAGGED), tag]); reset(); }}>
              <span>{tag} · {num(count)}</span>
            </button>
          ))}
          <button type="button" className={`chip ${untagged ? "on" : ""}`} style={{ padding: "3px 10px", fontSize: 12 }}
            onClick={() => { setTags(untagged ? [] : [UNTAGGED]); reset(); }}><span>No tag · {num(tagSummary.data.untagged)}</span></button>
          {tags.length > 0 && <button type="button" className="link text-[12px] ml-1" onClick={() => { setTags([]); reset(); }}>Clear</button>}
          {realTags.length > 1 && <span className="text-[11.5px] text-muted ml-1">showing contacts with any of these tags</span>}
        </div>
      )}

      {selCount > 0 && (
        <div className="tile flex items-center gap-2 flex-wrap mt-3" style={{ padding: "8px 12px", boxShadow: "inset 0 0 0 1px rgba(238,178,220,.45)" }}>
          <b className="font-medium text-[13px]">{num(selCount)} selected</b>
          {!allMatching && pageAll && total > pageIds.length && (
            <button className="link text-[12.5px]" onClick={() => setAllMatching(true)}>Select all {num(total)} matching</button>
          )}
          {allMatching && <span className="text-[12px] text-muted">every contact matching the filters above</span>}
          <button className="link text-[12.5px] text-muted" onClick={() => { setSel(new Set()); setAllMatching(false); }}>Clear</button>
          <span className="flex-1" />
          <button className="btn btn-sm btn-dark" onClick={() => setTagModal({ mode: "add_tags", target, count: selCount, initial: [] })}><TagIcon /> Add tag</button>
          <button className="btn btn-sm btn-dark" onClick={() => setTagModal({ mode: "remove_tags", target, count: selCount, initial: [] })}>Remove tag</button>
          <button className="btn btn-sm btn-dark" disabled={bulk.isPending} onClick={() => bulk.mutate({ action: "verify", target })} title="Check whether these addresses can receive email"><MailCheck /> Check health</button>
          <button className="btn btn-sm btn-primary" onClick={() => { setCampaignName(""); setCampaignFor({ target, count: selCount }); }}><Send /> Send campaign</button>
          <button className="btn btn-sm btn-dark text-red" disabled={bulk.isPending}
            onClick={() => confirmDelete(target, `${num(selCount)} contact${selCount === 1 ? "" : "s"}`)}><Trash /> Delete</button>
        </div>
      )}

      <div className="overflow-x-auto mt-4">
        {list.isLoading ? <Skeleton h={220} /> : !items.length ? (
          <Empty icon={<ContactIcon />} title={filtered ? "No contacts match" : "No contacts yet"}
            action={!filtered && <button className="btn btn-primary" onClick={() => setAdding(true)}><Plus /> Add contact</button>}>
            {!filtered && "Add a contact by hand or import a lead list — every address you store and every email you send is tracked here."}
          </Empty>
        ) : (
          <table className="table">
            <thead><tr>
              <th style={{ width: 34 }}><label className="check" title="Select this page"><input type="checkbox" checked={pageAll} onChange={togglePage} aria-label="Select this page" /></label></th>
              <th>Email</th><th>Name</th><th>Company</th><th>Tags</th><th title="Result of the last email verification">Health</th><th>Status</th><th>Last contacted</th><th title="Opened · clicked · replied">Engagement</th><th />
            </tr></thead>
            <tbody>
              {items.map((c) => {
                const h = c.history;
                const checked = allMatching || sel.has(c.id);
                return (
                  <tr key={c.id} className="cursor-pointer" onClick={() => setOpen(c.id)} style={checked ? { background: "rgba(238,178,220,.06)" } : undefined}>
                    <td onClick={(e) => e.stopPropagation()}><label className="check"><input type="checkbox" checked={checked} onChange={() => toggle(c.id)} aria-label={`Select ${c.email}`} /></label></td>
                    <td className="truncate-1 max-w-[240px]">{c.email}</td>
                    <td>{[c.first_name, c.last_name].filter(Boolean).join(" ") || <span className="text-faint">—</span>}</td>
                    <td className="truncate-1 max-w-[170px]">{c.company || <span className="text-faint">—</span>}</td>
                    <td onClick={(e) => e.stopPropagation()}>
                      <button type="button" className="flex flex-wrap gap-1 max-w-[220px] text-left" title="Edit tags"
                        onClick={() => setTagModal({ mode: "set_tags", target: { ids: [c.id] }, count: 1, initial: c.tags })}>
                        {c.tags.length ? c.tags.map((t) => <TagBadge key={t} tag={t} />) : <span className="text-faint text-[12px] inline-flex items-center gap-1"><Plus width={12} /> tag</span>}
                      </button>
                    </td>
                    <td title={c.verify_reason || undefined}><VerifyBadge status={c.verify_status} /></td>
                    <td>{c.dnc || h ? <OutreachBadges c={c} /> : <span className="badge b-gray">Never contacted</span>}</td>
                    <td className="text-txt-2 whitespace-nowrap" title={h ? `${new Date(h.last_sent_at).toLocaleString()} · ${[...h.campaigns.map((x) => x.name), ...(h.direct ? ["One-off"] : [])].join(", ")}` : undefined}>{h ? ago(h.last_sent_at) : <span className="text-faint">—</span>}</td>
                    <td className="whitespace-nowrap text-[12px]">
                      {h ? <span className="inline-flex gap-2.5 text-txt-2">
                        <span title="Emails opened" className={h.opened ? "" : "text-faint"}><Eye width={13} className="inline -mt-0.5" /> {h.opened}</span>
                        <span title="Emails with a link clicked" className={h.clicked ? "text-pink" : "text-faint"}><MousePointerClick width={13} className="inline -mt-0.5" /> {h.clicked}</span>
                        <span title="Replies" className={h.replied ? "text-green" : "text-faint"}><Reply width={13} className="inline -mt-0.5" /> {h.replied}</span>
                      </span> : <span className="text-faint">—</span>}
                    </td>
                    <td className="whitespace-nowrap" onClick={(e) => e.stopPropagation()}>
                      <button className="btn btn-icon btn-sm btn-dark" title="Outreach history" onClick={() => setOpen(c.id)}><History /></button>
                      <button className="btn btn-icon btn-sm btn-dark ml-1" title="Delete contact" onClick={() => confirmDelete({ ids: [c.id] }, c.email)}><Trash /></button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
      <Pager page={page} total={total} onPage={setPage} />
      <ContactHistoryModal contactId={open} onClose={() => setOpen(null)} />
      {adding && <AddContactModal onClose={() => setAdding(false)} />}
      {tagModal && <TagModal key={tagModal.mode + JSON.stringify(tagModal.target)} mode={tagModal.mode} count={tagModal.count} initial={tagModal.initial}
        suggestions={allTags} busy={bulk.isPending} onClose={() => setTagModal(null)}
        onSubmit={(t) => bulk.mutate({ action: tagModal.mode, target: tagModal.target, tags: t })} />}
      <Modal open={!!campaignFor} onClose={() => setCampaignFor(null)} title="Send a campaign" sub={campaignFor ? `To ${num(campaignFor.count)} selected contact${campaignFor.count === 1 ? "" : "s"}` : ""}
        footer={<><button className="btn btn-dark" onClick={() => setCampaignFor(null)}>Cancel</button>
          <button className="btn btn-primary" disabled={bulk.isPending} onClick={() => campaignFor && bulk.mutate({ action: "campaign", target: campaignFor.target, campaign_name: campaignName })}>{bulk.isPending ? <Spinner /> : <><Send /> Create draft</>}</button></>}>
        <Field label="Campaign name"><input className="input" autoFocus value={campaignName} onChange={(e) => setCampaignName(e.target.value)} placeholder={campaignFor ? `Campaign · ${campaignFor.count} contacts` : ""} /></Field>
        <p className="text-[12px] text-muted mt-3">Creates a draft with these contacts as its audience. You&apos;ll pick the template, mailboxes and schedule next, and can still add lists or tags. Unsubscribed, do-not-contact and invalid addresses are left out at launch.</p>
      </Modal>
    </article>
  );
}

type Reason = "" | "manual" | "unsubscribed" | "bounced" | "complained";

function DoNotContact() {
  const qc = useQueryClient();
  const [text, setText] = useState("");
  const [note, setNote] = useState("");
  const [reason, setReason] = useState<Reason>("");
  const [kind, setKind] = useState<"" | "email" | "domain">("");
  const [q, setQ] = useState("");
  const [page, setPage] = useState(1);
  const list = useQuery({
    queryKey: ["suppressions", reason, kind, q, page],
    queryFn: () => get<Paged<DncRow> & { counts: Record<string, number> }>(`/suppressions?${new URLSearchParams({ reason, kind, q, page: String(page), size: String(SIZE) })}`),
  });
  const refresh = () => ["suppressions", "contacts", "contacts-summary", "contact-history"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
  const entries = text.split(/[\s,;]+/).map((e) => e.trim()).filter(Boolean);
  const add = useMutation({
    mutationFn: () => post<{ added: number; already_listed: number; invalid: string[] }>("/suppressions", { emails: entries, note }),
    onSuccess: (r) => {
      toast.ok(`${num(r.added)} added${r.already_listed ? ` · ${num(r.already_listed)} already listed` : ""}${r.invalid.length ? ` · ${r.invalid.length} not valid (${r.invalid.slice(0, 3).join(", ")}${r.invalid.length > 3 ? "…" : ""})` : ""}`);
      if (!r.invalid.length) setText("");
      else setText(r.invalid.join("\n"));
      refresh();
    },
    onError: toast.err,
  });
  const remove = useMutation({ mutationFn: (e: string) => del(`/suppressions/${encodeURIComponent(e)}`), onSuccess: refresh, onError: toast.err });

  const counts = list.data?.counts ?? {};
  const all = Object.values(counts).reduce((a, b) => a + b, 0);
  const reasons: { value: Reason; label: string }[] = [
    { value: "", label: `All · ${num(all)}` },
    { value: "manual", label: `Added by you · ${num(counts.manual ?? 0)}` },
    { value: "unsubscribed", label: `Unsubscribed · ${num(counts.unsubscribed ?? 0)}` },
    { value: "bounced", label: `Bounced · ${num(counts.bounced ?? 0)}` },
    ...(counts.complained ? [{ value: "complained" as Reason, label: `Complained · ${num(counts.complained)}` }] : []),
  ];

  return (
    <div className="grid gap-4 in" style={{ gridTemplateColumns: "minmax(260px, 340px) minmax(0, 1fr)" }}>
      <article className="card" style={{ alignSelf: "start" }}>
        <h3>Add to do-not-contact</h3>
        <p className="card-sub">Addresses or whole domains. Campaigns and one-off emails will never send to them, and lead imports flag them.</p>
        <Field label="Emails or domains" className="mt-4" hint={<>One per line or comma-separated. <code>acme.com</code> or <code>@acme.com</code> blocks the whole domain.</>}>
          <textarea className="textarea" rows={7} value={text} onChange={(e) => setText(e.target.value)} placeholder={"ceo@acme.com\ncompetitor.io"} />
        </Field>
        <Field label="Note (optional)" className="mt-3"><input className="input" value={note} onChange={(e) => setNote(e.target.value)} placeholder="Existing client, asked not to be contacted…" maxLength={500} /></Field>
        <div className="flex items-center gap-2 mt-4">
          <label className="btn btn-sm btn-ghost cursor-pointer"><FileUp /> From CSV
            <input type="file" accept=".csv,.txt,text/csv,text/plain" className="hidden" onChange={async (e) => {
              const f = e.target.files?.[0];
              if (!f) return;
              const found = (await f.text()).match(/[^\s,;"'<>]+@[^\s,;"'<>]+\.[a-z]{2,}/gi) ?? [];
              setText([...new Set(found.map((x) => x.toLowerCase()))].join("\n"));
              if (!found.length) toast.err(new Error("No email addresses found in that file"));
              e.target.value = "";
            }} />
          </label>
          <span className="flex-1" />
          <button className="btn btn-primary" disabled={!entries.length || add.isPending} onClick={() => add.mutate()}>
            {add.isPending ? <Spinner /> : <><Plus /> Add {entries.length > 1 ? num(entries.length) : ""}</>}
          </button>
        </div>
      </article>

      <article className="card" style={{ minWidth: 0 }}>
        <div className="flex items-center gap-3 flex-wrap">
          <Seg value={reason} options={reasons} onChange={(v) => { setReason(v); setPage(1); }} />
          <span className="flex-1" />
          <select className="select" style={{ width: 200 }} value={kind} onChange={(e) => { setKind(e.target.value as typeof kind); setPage(1); }} aria-label="Entry type">
            <option value="">Addresses & domains</option><option value="email">Addresses only</option><option value="domain">Domains only</option>
          </select>
          <div className="ask" style={{ height: 38, width: 220 }}><Search /><input placeholder="Search" value={q} onChange={(e) => { setQ(e.target.value); setPage(1); }} /></div>
        </div>
        <div className="overflow-x-auto mt-4">
          {list.isLoading ? <Skeleton h={200} /> : !list.data?.items.length ? (
            <Empty icon={<Ban />} title={q || reason || kind ? "Nothing matches" : "The do-not-contact list is empty"}>
              {!q && !reason && !kind && "Unsubscribes and bounces are added automatically. Add anyone else you must never email."}
            </Empty>
          ) : (
            <table className="table">
              <thead><tr><th>Address / domain</th><th>Reason</th><th>Note</th><th>Added</th><th /></tr></thead>
              <tbody>
                {list.data.items.map((r) => (
                  <tr key={r.email}>
                    <td className="truncate-1 max-w-[280px]">{r.is_domain ? <span className="inline-flex items-center gap-1.5"><Globe width={14} className="text-amber" /> Everyone at <b className="font-medium">{r.email.slice(1)}</b></span> : r.email}</td>
                    <td><span className={`badge ${r.reason === "manual" ? "b-red" : r.reason === "bounced" ? "b-amber" : "b-gray"}`}>{r.label}</span></td>
                    <td className="text-txt-2 truncate-1 max-w-[260px]" title={r.note}>{r.note || <span className="text-faint">—</span>}</td>
                    <td className="text-txt-2 whitespace-nowrap" title={new Date(r.created_at).toLocaleString()}>{ago(r.created_at)}</td>
                    <td>
                      <button className="btn btn-icon btn-sm btn-dark" title="Remove — allow contacting again"
                        onClick={() => confirmAction(`Allow contacting ${r.is_domain ? `everyone at ${r.email.slice(1)}` : r.email} again?${r.reason !== "manual" ? `\n\nThey were added because: ${r.label.toLowerCase()}.` : ""}`) && remove.mutate(r.email)}>
                        <Trash />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
        <Pager page={page} total={list.data?.total ?? 0} onPage={setPage} />
      </article>
    </div>
  );
}

export default function ContactsView() {
  const router = useRouter();
  const pathname = usePathname();
  const tab = useSearchParams().get("tab") === "dnc" ? "dnc" : "all";
  const summary = useQuery({ queryKey: ["contacts-summary"], queryFn: () => get<Summary>("/contacts/summary") });
  const s = summary.data;

  return (
    <>
      <PageHeader title="Contacts" sub="Every lead you store — who has already been emailed, from which campaign and mailbox, and who must never be contacted"
        actions={<Seg value={tab} onChange={(v) => router.replace(v === "dnc" ? `${pathname}?tab=dnc` : pathname, { scroll: false })} options={[
          { value: "all", label: `All contacts${s ? ` · ${num(s.total)}` : ""}` },
          { value: "dnc", label: `Do not contact${s ? ` · ${num(s.dnc_entries)}` : ""}` },
        ]} />} />
      {tab === "dnc" ? <DoNotContact /> : <AllContacts summary={s} />}
    </>
  );
}
