"use client";

import { X } from "lucide-react";
import { useId, useState } from "react";

/** Same normalisation the API applies, so chips show what will actually be stored. */
export const cleanTag = (t: string) => t.trim().replace(/\s+/g, " ").toLowerCase().slice(0, 50);

export function TagBadge({ tag, onRemove }: { tag: string; onRemove?: () => void }) {
  return (
    <span className="badge b-blue">
      {tag}
      {onRemove && (
        <button type="button" aria-label={`Remove ${tag}`} className="-mr-1 opacity-70 hover:opacity-100" onClick={onRemove}>
          <X width={11} height={11} />
        </button>
      )}
    </span>
  );
}

/** Chip-style tag entry: type and press Enter or comma; suggestions come from tags already in use. */
export function TagInput({ value, onChange, suggestions = [], placeholder = "Type a tag and press Enter", autoFocus }: {
  value: string[]; onChange: (v: string[]) => void; suggestions?: string[]; placeholder?: string; autoFocus?: boolean;
}) {
  const [draft, setDraft] = useState("");
  const listId = useId();
  const add = (raw: string) => {
    const next = raw.split(/[,;|]/).map(cleanTag).filter(Boolean);
    if (next.length) onChange([...new Set([...value, ...next])]);
    setDraft("");
  };
  return (
    <div className="input flex flex-wrap items-center gap-1.5" style={{ height: "auto", minHeight: 42, paddingTop: 6, paddingBottom: 6 }}>
      {value.map((t) => <TagBadge key={t} tag={t} onRemove={() => onChange(value.filter((x) => x !== t))} />)}
      <input
        className="flex-1 bg-transparent outline-none min-w-[140px] text-[13.5px]"
        value={draft}
        list={listId}
        autoFocus={autoFocus}
        placeholder={value.length ? "" : placeholder}
        onChange={(e) => (/[,;|]/.test(e.target.value) ? add(e.target.value) : setDraft(e.target.value))}
        onKeyDown={(e) => {
          if (e.key === "Enter" && draft.trim()) { e.preventDefault(); add(draft); }
          else if (e.key === "Backspace" && !draft && value.length) onChange(value.slice(0, -1));
        }}
        onBlur={() => draft.trim() && add(draft)}
      />
      <datalist id={listId}>{suggestions.filter((s) => !value.includes(s)).map((s) => <option key={s} value={s} />)}</datalist>
    </div>
  );
}
