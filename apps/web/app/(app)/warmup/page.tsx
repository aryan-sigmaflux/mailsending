"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Flame, Info } from "lucide-react";
import { toast } from "@/components/toast";
import { Empty, Field, Meter, PageHeader, ProviderBadge, Skeleton, Toggle, confirmAction } from "@/components/ui";
import { get, patch } from "@/lib/api";
import { ago } from "@/lib/format";
import type { Mailbox, WarmupProgress } from "@/lib/types";

const TONE: Record<WarmupProgress["state"], "pink" | "green" | "amber" | "red"> = {
  off: "pink", starting: "pink", ramping: "pink", great: "green", attention: "amber", blocked: "red",
};
const TEXT: Record<WarmupProgress["state"], string> = {
  off: "text-muted", starting: "text-pink", ramping: "text-pink", great: "text-green", attention: "text-amber", blocked: "text-red",
};

function headline(p: WarmupProgress): string {
  switch (p.state) {
    case "off": return "Warmup off";
    case "blocked": return "Paused";
    case "starting": return "Starting";
    case "great": return "Working great";
    case "attention": return "Needs attention";
    default: return `Day ${p.day} of ${p.total_days}`;
  }
}

function detail(p: WarmupProgress): string {
  switch (p.state) {
    case "off": return `Switch on to join the pool. The ramp takes at least ${p.total_days} days (${p.required_total} warmup emails).`;
    case "blocked": return p.reason ?? "Warmup can't run right now.";
    case "starting": return `First warmup emails go out shortly, between 07:00 and 21:00 your time. Today: ${p.sent_today} / ${p.today_target}.`;
    case "great": return `Ramp finished and ${p.inbox_rate}% of warmup emails reach the inbox. Ready for campaigns. Warmup keeps running at ${p.today_target}/day to hold the reputation.`;
    case "attention": return `Only ${p.inbox_rate}% of warmup emails reach the inbox (last 7 days). Check this domain's SPF, DKIM and DMARC on the Domains page, and slow down campaigns from this mailbox.`;
    default: return `${p.sent_total} of ${p.required_total} ramp emails sent · ${p.sent_today} / ${p.today_target} today`;
  }
}

function Stat({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div title={hint}>
      <div className="text-[11px] text-muted">{label}</div>
      <div className="text-[15px] text-txt">{value}</div>
    </div>
  );
}

/** Last 14 days of warmup sends: green = reached the inbox, amber = landed in spam (then rescued), faint = not checked yet / missing. */
function DailyStrip({ daily }: { daily: WarmupProgress["daily"] }) {
  const top = Math.max(1, ...daily.map((d) => d.sent));
  return (
    <div className="flex items-end gap-[3px] h-8 mt-3" aria-label="Warmup emails sent per day, last 14 days">
      {daily.map((d) => {
        const h = (n: number) => `${(n / top) * 100}%`;
        const rest = Math.max(0, d.sent - d.inbox - d.spam);
        return (
          <div key={d.day} className="flex-1 h-full flex flex-col justify-end rounded-[2px] overflow-hidden" style={{ background: "rgba(255,255,255,.04)" }}
            title={`${d.day}: ${d.sent} sent · ${d.inbox} inbox · ${d.spam} spam (rescued)`}>
            {rest > 0 && <div style={{ height: h(rest), background: "rgba(238,178,220,.35)" }} />}
            {d.spam > 0 && <div style={{ height: h(d.spam), background: "var(--amber)" }} />}
            {d.inbox > 0 && <div style={{ height: h(d.inbox), background: "var(--green)" }} />}
          </div>
        );
      })}
    </div>
  );
}

function ProgressPanel({ p }: { p: WarmupProgress | undefined }) {
  if (!p) return <div className="mt-4"><Skeleton h={64} /></div>;
  const running = p.state !== "off";
  return (
    <div className="mt-4">
      <div className="flex justify-between text-[12px] mb-1.5">
        <span className={p.state === "off" ? "text-muted" : "text-txt-2"}>{headline(p)}</span>
        <span className={TEXT[p.state]}>{p.score}%</span>
      </div>
      <Meter value={p.score} max={100} tone={TONE[p.state]} />
      <p className={`text-[11.5px] mt-1.5 ${p.state === "blocked" ? "text-red" : "text-muted"}`}>{detail(p)}</p>
      {running && (
        <>
          <div className="grid grid-cols-4 gap-2 mt-3">
            <Stat label="Ramp volume" value={`${p.volume_percent}%`} hint={`${p.sent_total} of ${p.required_total} warmup emails the ramp needs`} />
            <Stat label="Inbox rate" value={p.inbox_rate == null ? "—" : `${p.inbox_rate}%`} hint="Share of this mailbox's warmup emails that reached the inbox, last 7 days" />
            <Stat label="Rescued" value={String(p.spam)} hint="Warmup emails that landed in spam and were moved to the inbox, last 7 days" />
            <Stat label="Replies" value={String(p.replies_received)} hint="Warmup replies received, last 7 days" />
          </div>
          <DailyStrip daily={p.daily} />
          <div className="flex justify-between text-[10.5px] text-muted mt-1"><span>14 days ago</span><span>{p.last_sent_at ? `last sent ${ago(p.last_sent_at)}` : "nothing sent yet"}</span></div>
          {p.missing > 0 && <p className="text-[11.5px] text-amber mt-2">{p.missing} warmup email{p.missing > 1 ? "s" : ""} never arrived in the last 7 days.</p>}
          {p.last_error && <p className="text-[11.5px] text-red mt-2 break-words">{p.last_error}</p>}
        </>
      )}
    </div>
  );
}

export default function WarmupPage() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["mailboxes"], queryFn: () => get<Mailbox[]>("/mailboxes") });
  const prog = useQuery({
    queryKey: ["warmup-progress"], queryFn: () => get<WarmupProgress[]>("/mailboxes/warmup"), refetchInterval: 60_000,
  });
  const byId = new Map((prog.data ?? []).map((p) => [p.mailbox_id, p]));
  const save = useMutation({
    mutationFn: ({ id, body }: { id: string; body: Partial<Mailbox> }) => patch<Mailbox>(`/mailboxes/${id}`, body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["mailboxes"] });
      qc.invalidateQueries({ queryKey: ["warmup-progress"] });
    },
    onError: toast.err,
  });

  return (
    <>
      <PageHeader title="Warmup" sub="Mailboxes in the shared pool send to each other; our IMAP worker moves warmup mail out of spam and replies, building reputation" />
      <div className="card in flex gap-3 items-start" style={{ boxShadow: "inset 0 0 0 1px rgba(142,197,255,.35)" }}>
        <Info color="var(--blue)" width={18} className="flex-none mt-0.5" />
        <p className="text-[13px] text-txt-2">
          Progress comes from what the warmup engine has actually done: the share of the ramp&apos;s emails really sent, times how often they
          reach the inbox (last 7 days; 95% or more counts as full). <b className="font-normal text-txt">100% means the ramp is finished and the
          mailbox lands in the inbox, so it&apos;s ready for campaigns.</b> Warmup emails go out between 07:00 and 21:00 in your time zone while the worker is
          running. IMAP access is required.
        </p>
      </div>
      {q.isLoading ? <Skeleton h={200} /> : !q.data?.length ? <article className="card"><Empty icon={<Flame />} title="Connect a mailbox first" /></article> : (
        <div className="grid gap-4 in" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(320px, 1fr))", ["--d" as string]: 1 }}>
          {q.data.map((m) => {
            const w = m.warmup;
            const p = byId.get(m.id);
            const set = (k: keyof Mailbox["warmup"], v: number) => save.mutate({ id: m.id, body: { warmup: { ...w, [k]: v } } });
            const toggle = (v: boolean) => {
              if (!v && p && p.sent_total > 0 && !confirmAction(`Turn warmup off for ${m.email}? Its progress (${p.score}%) resets, and the ramp starts again from day 1 next time.`)) return;
              save.mutate({ id: m.id, body: { warmup_enabled: v } });
            };
            return (
              <article key={m.id} className={`card ${m.warmup_enabled ? "glow" : ""}`}>
                <div className="flex items-center gap-3">
                  <ProviderBadge provider={m.provider} />
                  <div className="min-w-0 flex-1"><b className="font-normal block truncate-1">{m.email}</b><small className="text-[11.5px] text-muted">{m.warmup_enabled ? "In warmup pool" : "Not warming"}</small></div>
                  <Toggle on={m.warmup_enabled} label="Warmup" onChange={toggle} />
                </div>
                <ProgressPanel p={p} />
                <div className="grid grid-cols-2 gap-3 mt-4">
                  <Field label="Start / day"><input className="input" type="number" min={1} defaultValue={w.start_per_day} onBlur={(e) => +e.target.value !== w.start_per_day && set("start_per_day", +e.target.value)} /></Field>
                  <Field label="Increase / day"><input className="input" type="number" min={0} defaultValue={w.ramp_per_day} onBlur={(e) => +e.target.value !== w.ramp_per_day && set("ramp_per_day", +e.target.value)} /></Field>
                  <Field label="Max / day"><input className="input" type="number" min={1} defaultValue={w.max_per_day} onBlur={(e) => +e.target.value !== w.max_per_day && set("max_per_day", +e.target.value)} /></Field>
                  <Field label="Reply rate %"><input className="input" type="number" min={0} max={100} defaultValue={w.reply_rate} onBlur={(e) => +e.target.value !== w.reply_rate && set("reply_rate", +e.target.value)} /></Field>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </>
  );
}
