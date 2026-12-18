"use client";

import { X } from "lucide-react";
import { useState } from "react";

/** Same cap the API enforces. */
export const MAX_CC = 20;

export const isEmail =(s: string) => /^[^\s@<>,;]+@[^\s@<>,;]+\.[^\s@<>,;]+$/.test(s);

/** Addresses in pasted text: "a@x.com, Bob <b@y.com>; c@z.com" → ["a@x.com", "b@y.com", "c@z.com"]. */
export function parse(raw: string): string[] {
  // Drop quoted display names first: Outlook pastes `"Lee, Ann" <ann@co.com>`, whose comma isn't a separator.
  return raw.replace(/"[^"]*"/g, " ").split(/[,;\n]+/).flatMap((seg) => {
    const found = seg.match(/[^\s<>,;"'()]+@[^\s<>,;"'()]+/g);
    // Nothing address-like (e.g. a typo with no @): keep it so it shows in red instead of vanishing.
    return (found ?? [seg.trim()]).map((e) => e.replace(/^mailto:/i, "").toLowerCase()).filter(Boolean);
  });
}

export const ccValid = (cc: string[]) => cc.every(isEmail) && cc.length <= MAX_CC;

/** Labelled CC box with its validation hint. A div, not a <label>: a label would "click" the first chip's remove button. */
export function CcField({ value, onChange, exclude }: { value: string[]; onChange: (v: string[]) => void; exclude?: string[] }) {
  return (
    <div className="field">
      <span>CC</span>
      <EmailListInput value={value} onChange={onChange} exclude={exclude} />
      <small>{ccValid(value) ? "Everyone in CC gets a copy and can see the other recipients"
        : <span className="text-red">{value.length > MAX_CC ? `At most ${MAX_CC} people in CC` : "Fix or remove the addresses in red"}</span>}</small>
    </div>
  );
}

/**
 * Several email addresses as chips (used for CC). Type and press Enter, comma, semicolon or space; paste a whole list.
 * Bad addresses show in red so they can be fixed before sending — check `value.every(isEmail)`.
 */
export function EmailListInput({ value, onChange, placeholder = "Add people — type an address and press Enter", exclude = [] }: {
  value: string[]; onChange: (v: string[]) => void; placeholder?: string; exclude?: string[];
}) {
  const [draft, setDraft] = useState("");
  const skip = exclude.map((e) => e.toLowerCase());
  const add = (raw: string) => {
    const next = parse(raw).filter((e) => !skip.includes(e));
    if (next.length) onChange([...new Set([...value, ...next])]);
    setDraft("");
  };
  return (
    <div className="input flex flex-wrap items-center gap-1.5" style={{ height: "auto", minHeight: 42, paddingTop: 6, paddingBottom: 6 }}>
      {value.map((e) => (
        <span key={e} className={`badge ${isEmail(e) ? "b-blue" : "b-red"}`} title={isEmail(e) ? e : "Not a valid email address"}>
          {e}
          <button type="button" aria-label={`Remove ${e}`} className="-mr-1 opacity-70 hover:opacity-100" onClick={() => onChange(value.filter((x) => x !== e))}>
            <X width={11} height={11} />
          </button>
        </span>
      ))}
      <input
        className="flex-1 bg-transparent outline-none min-w-[180px] text-[13.5px]"
        type="text"
        inputMode="email"
        value={draft}
        placeholder={value.length ? "" : placeholder}
        onChange={(e) => {
          const v = e.target.value;
          // A comma/semicolon always ends an address; a space only once a whole address has been typed.
          if (/[,;]$/.test(v) || (/\s$/.test(v) && isEmail(v.trim()))) add(v);
          else setDraft(v);
        }}
        onPaste={(e) => {
          const text = e.clipboardData.getData("text");
          if (/[,;\n]/.test(text.trim()) || parse(text).length > 1) { e.preventDefault(); add(draft + text); }
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter" && draft.trim()) { e.preventDefault(); add(draft); }
          else if (e.key === "Backspace" && !draft && value.length) onChange(value.slice(0, -1));
        }}
        onBlur={() => draft.trim() && add(draft)}
      />
    </div>
  );
}
