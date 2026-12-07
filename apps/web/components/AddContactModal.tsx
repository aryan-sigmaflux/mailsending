"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { UserPlus } from "lucide-react";
import { useState } from "react";
import { TagInput } from "@/components/tags";
import { toast } from "@/components/toast";
import { Field, Modal, Spinner } from "@/components/ui";
import { get, post } from "@/lib/api";
import type { Contact, ContactList, TagSummary } from "@/lib/types";

type Key = "first_name" | "last_name" | "full_name" | "email" | "company" | "title" | "website" | "city" | "country" | "linkedin_url" | "phone";

const FIELDS: { key: Key; label: string; variable: string; type?: string; placeholder: string; max: number }[] = [
  { key: "first_name", label: "First name", variable: "FirstName", placeholder: "Priya", max: 120 },
  { key: "last_name", label: "Last name", variable: "LastName", placeholder: "Sharma", max: 120 },
  { key: "full_name", label: "Full name", variable: "FullName", placeholder: "", max: 250 },
  { key: "email", label: "Email *", variable: "Email", type: "email", placeholder: "priya@acme.com", max: 320 },
  { key: "company", label: "Company", variable: "Company", placeholder: "Acme Industries", max: 200 },
  { key: "title", label: "Job title", variable: "Title", placeholder: "Head of Operations", max: 200 },
  { key: "website", label: "Website", variable: "Website", type: "url", placeholder: "https://acme.com", max: 255 },
  { key: "city", label: "City", variable: "City", placeholder: "Pune", max: 120 },
  { key: "country", label: "Country", variable: "Country", placeholder: "India", max: 120 },
  { key: "linkedin_url", label: "LinkedIn URL", variable: "LinkedinUrl", type: "url", placeholder: "https://linkedin.com/in/…", max: 255 },
  { key: "phone", label: "Phone", variable: "Phone", type: "tel", placeholder: "+91 98765 43210", max: 60 },
];

const EMPTY = Object.fromEntries(FIELDS.map((f) => [f.key, ""])) as Record<Key, string>;
const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

/** Add one contact by hand. With `list`, it joins that list; otherwise a list can be picked (optional). */
export function AddContactModal({ list, onClose }: { list?: ContactList | null; onClose: () => void }) {
  const qc = useQueryClient();
  const [v, setV] = useState(EMPTY);
  const [tags, setTags] = useState<string[]>([]);
  const [listId, setListId] = useState(list?.id ?? "");
  const lists = useQuery({ queryKey: ["lists"], queryFn: () => get<ContactList[]>("/lists"), enabled: !list });
  const tagSummary = useQuery({ queryKey: ["contact-tags"], queryFn: () => get<TagSummary>("/contacts/tags") });

  const derivedFull = [v.first_name, v.last_name].map((s) => s.trim()).filter(Boolean).join(" ");
  const email = v.email.trim();
  const emailOk = EMAIL_RE.test(email);

  const save = useMutation({
    // eslint-disable-next-line @typescript-eslint/no-unused-vars
    mutationFn: (_again: boolean) => post<Contact & { existed: boolean }>("/contacts", {
      ...Object.fromEntries(FIELDS.map((f) => [f.key, v[f.key].trim()])), email, tags, list_id: listId || null,
    }),
    onSuccess: (c, again) => {
      const who = [c.first_name, c.last_name].filter(Boolean).join(" ") || c.email;
      if (c.existed) toast.ok(`${c.email} was already in your contacts — details updated`);
      else toast.ok(`Added ${who}`);
      if (c.dnc) toast.err(new Error(`${c.email} is on your do-not-contact list — campaigns will skip it`));
      ["contacts", "contacts-summary", "contact-tags", "lists"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
      if (again) { setV(EMPTY); setTags([]); } else onClose();
    },
    onError: toast.err,
  });
  const submit = (again = false) => { if (emailOk && !save.isPending) save.mutate(again); };

  return (
    <Modal open wide onClose={onClose} title="Add contact" sub={list ? `Adds to “${list.name}”` : "Every field becomes a template variable, e.g. {{FirstName}}"}
      footer={<>
        <button className="btn btn-dark" onClick={onClose}>Cancel</button>
        <button className="btn btn-dark" disabled={!emailOk || save.isPending} onClick={() => submit(true)}>Save & add another</button>
        <button className="btn btn-primary" disabled={!emailOk || save.isPending} onClick={() => submit()}>{save.isPending ? <Spinner /> : <><UserPlus /> Add contact</>}</button>
      </>}>
      <form className="grid gap-3" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))" }}
        onSubmit={(e) => { e.preventDefault(); submit(); }}>
        {FIELDS.map((f) => (
          <Field key={f.key} label={f.label} hint={<code>{`{{${f.variable}}}`}</code>}>
            <input className="input" type={f.type ?? "text"} maxLength={f.max} value={v[f.key]} autoFocus={f.key === "first_name"}
              placeholder={f.key === "full_name" ? (derivedFull || "Priya Sharma") : f.placeholder}
              onChange={(e) => setV({ ...v, [f.key]: e.target.value })} />
          </Field>
        ))}
        <button type="submit" hidden />
      </form>
      {v.full_name.trim() && !v.first_name.trim() && !v.last_name.trim() && (
        <p className="text-[11.5px] text-muted mt-2">First and last name will be taken from the full name.</p>
      )}
      {!!email && !emailOk && <p className="text-[12px] text-red mt-2">Enter a valid email address.</p>}
      <div className="grid gap-3 mt-3" style={{ gridTemplateColumns: list ? "1fr" : "repeat(auto-fit, minmax(220px, 1fr))" }}>
        {!list && (
          <Field label="Add to list (optional)">
            <select className="select" value={listId} onChange={(e) => setListId(e.target.value)}>
              <option value="">No list</option>
              {lists.data?.map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}
            </select>
          </Field>
        )}
        <Field label="Tags (optional)">
          <TagInput value={tags} onChange={setTags} suggestions={tagSummary.data?.tags.map((t) => t.tag) ?? []} />
        </Field>
      </div>
      <p className="text-[11.5px] text-muted mt-3">If this email is already in your contacts, the fields you fill in here update it; blank fields keep their current values.</p>
    </Modal>
  );
}
