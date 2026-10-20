import Link from "next/link";
import { notFound } from "next/navigation";

import { Badge, statusColor } from "@/components/Badge";
import { getCall } from "@/lib/api";
import { formatDateTime, formatScore } from "@/lib/format";

export const dynamic = "force-dynamic";

export default async function CallDetailPage({ params }: { params: { id: string } }) {
  const call = await getCall(params.id);
  if (!call) {
    notFound();
  }

  return (
    <main className="mx-auto max-w-4xl px-4 py-10 sm:px-6">
      <Link href="/" className="text-sm text-slate-500 hover:text-slate-700 hover:underline">
        &larr; All calls
      </Link>

      <header className="mt-4 mb-8 flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">Call #{call.id}</h1>
          <p className="mt-1 text-sm text-slate-500">
            {formatDateTime(call.started_at)} &middot; {call.direction}
            {call.ended_at ? ` — ended ${formatDateTime(call.ended_at)}` : ""}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge color={statusColor(call.status)}>{call.status}</Badge>
          {call.is_qualified_lead === true && <Badge color="green">Qualified</Badge>}
          {call.is_qualified_lead === false && <Badge color="red">Not qualified</Badge>}
          {call.escalated && <Badge color="amber">Escalated</Badge>}
        </div>
      </header>

      <div className="grid grid-cols-1 gap-6 md:grid-cols-3">
        <section className="md:col-span-2">
          <h2 className="mb-2 text-sm font-medium uppercase tracking-wide text-slate-500">Transcript</h2>
          <div className="max-h-96 overflow-y-auto whitespace-pre-wrap rounded-lg border border-slate-200 bg-white p-4 text-sm leading-relaxed text-slate-700 shadow-sm">
            {call.transcript || <span className="text-slate-400">No transcript recorded for this call.</span>}
          </div>

          {call.summary && (
            <div className="mt-6">
              <h2 className="mb-2 text-sm font-medium uppercase tracking-wide text-slate-500">Summary</h2>
              <p className="rounded-lg border border-slate-200 bg-white p-4 text-sm leading-relaxed text-slate-700 shadow-sm">
                {call.summary}
              </p>
            </div>
          )}

          {call.escalated && (
            <div className="mt-6">
              <h2 className="mb-2 text-sm font-medium uppercase tracking-wide text-amber-700">Escalation</h2>
              <p className="rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm leading-relaxed text-amber-900">
                {call.escalation_reason || "No reason given by the agent."}
              </p>
            </div>
          )}
        </section>

        <aside className="space-y-6">
          <div>
            <h2 className="mb-2 text-sm font-medium uppercase tracking-wide text-slate-500">Qualification score</h2>
            <p className="rounded-lg border border-slate-200 bg-white p-4 text-2xl font-semibold text-slate-900 shadow-sm">
              {formatScore(call.qualification_score)}
            </p>
          </div>

          <div>
            <h2 className="mb-2 text-sm font-medium uppercase tracking-wide text-slate-500">Lead</h2>
            <div className="rounded-lg border border-slate-200 bg-white p-4 text-sm shadow-sm">
              {call.lead ? (
                <dl className="space-y-1">
                  <div>
                    <dt className="inline text-slate-500">Name: </dt>
                    <dd className="inline font-medium text-slate-900">{call.lead.name || "—"}</dd>
                  </div>
                  <div>
                    <dt className="inline text-slate-500">Phone: </dt>
                    <dd className="inline text-slate-900">{call.lead.phone || "—"}</dd>
                  </div>
                  <div>
                    <dt className="inline text-slate-500">Email: </dt>
                    <dd className="inline text-slate-900">{call.lead.email || "—"}</dd>
                  </div>
                </dl>
              ) : (
                <span className="text-slate-400">No lead captured for this call.</span>
              )}
            </div>
          </div>

          <div>
            <h2 className="mb-2 text-sm font-medium uppercase tracking-wide text-slate-500">Appointment</h2>
            <div className="rounded-lg border border-slate-200 bg-white p-4 text-sm shadow-sm">
              {call.appointment ? (
                <dl className="space-y-1">
                  <div>
                    <dt className="inline text-slate-500">When: </dt>
                    <dd className="inline font-medium text-slate-900">{formatDateTime(call.appointment.start_time)}</dd>
                  </div>
                  <div>
                    <dt className="inline text-slate-500">Status: </dt>
                    <dd className="inline">
                      <Badge color={call.appointment.status === "confirmed" ? "green" : "blue"}>
                        {call.appointment.status}
                      </Badge>
                    </dd>
                  </div>
                </dl>
              ) : (
                <span className="text-slate-400">No appointment booked.</span>
              )}
            </div>
          </div>

          <div>
            <h2 className="mb-2 text-sm font-medium uppercase tracking-wide text-slate-500">SMS thread</h2>
            {call.sms_messages.length === 0 ? (
              <div className="rounded-lg border border-slate-200 bg-white p-4 text-sm text-slate-400 shadow-sm">
                No messages.
              </div>
            ) : (
              <ul className="space-y-2">
                {call.sms_messages.map((message, index) => (
                  <li
                    key={index}
                    className={`rounded-lg border p-3 text-sm shadow-sm ${
                      message.direction === "outbound"
                        ? "border-blue-100 bg-blue-50 text-blue-900"
                        : "border-slate-200 bg-white text-slate-700"
                    }`}
                  >
                    <div className="mb-1 flex items-center justify-between text-xs uppercase tracking-wide text-slate-500">
                      <span>{message.direction}</span>
                      <span>{formatDateTime(message.created_at)}</span>
                    </div>
                    <p className="whitespace-pre-wrap">{message.body}</p>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </aside>
      </div>
    </main>
  );
}
