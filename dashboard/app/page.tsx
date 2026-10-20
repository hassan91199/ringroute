import Link from "next/link";

import { Badge, statusColor } from "@/components/Badge";
import { listCalls } from "@/lib/api";
import { formatDateTime, formatScore } from "@/lib/format";

export const dynamic = "force-dynamic";

export default async function CallsPage() {
  const calls = await listCalls();

  return (
    <main className="mx-auto max-w-5xl px-4 py-10 sm:px-6">
      <header className="mb-8">
        <h1 className="text-2xl font-semibold tracking-tight text-slate-900">RingRoute</h1>
        <p className="mt-1 text-sm text-slate-500">
          Inbound calls, qualification scores, and outcomes — demo-scale data, newest first.
        </p>
      </header>

      {calls.length === 0 ? (
        <div className="rounded-lg border border-dashed border-slate-300 px-6 py-12 text-center text-sm text-slate-500">
          No calls yet. Run <code className="rounded bg-slate-100 px-1 py-0.5">scripts/seed_demo_data.py</code> to
          populate some demo data.
        </div>
      ) : (
        <div className="overflow-hidden rounded-lg border border-slate-200 shadow-sm">
          <table className="min-w-full divide-y divide-slate-200 text-sm">
            <thead className="bg-slate-50 text-left text-xs font-medium uppercase tracking-wide text-slate-500">
              <tr>
                <th className="px-4 py-3">Started</th>
                <th className="px-4 py-3">Direction</th>
                <th className="px-4 py-3">Status</th>
                <th className="px-4 py-3">Score</th>
                <th className="px-4 py-3">Qualified</th>
                <th className="px-4 py-3">Escalated</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 bg-white">
              {calls.map((call) => (
                <tr key={call.id} className="hover:bg-slate-50">
                  <td className="whitespace-nowrap px-4 py-3">
                    <Link href={`/calls/${call.id}`} className="block font-medium text-slate-900 hover:underline">
                      {formatDateTime(call.started_at)}
                    </Link>
                  </td>
                  <td className="whitespace-nowrap px-4 py-3 capitalize text-slate-600">{call.direction}</td>
                  <td className="whitespace-nowrap px-4 py-3">
                    <Badge color={statusColor(call.status)}>{call.status}</Badge>
                  </td>
                  <td className="whitespace-nowrap px-4 py-3 text-slate-600">{formatScore(call.qualification_score)}</td>
                  <td className="whitespace-nowrap px-4 py-3">
                    {call.is_qualified_lead === null ? (
                      <span className="text-slate-400">—</span>
                    ) : call.is_qualified_lead ? (
                      <Badge color="green">Qualified</Badge>
                    ) : (
                      <Badge color="red">Not qualified</Badge>
                    )}
                  </td>
                  <td className="whitespace-nowrap px-4 py-3">
                    {call.escalated ? <Badge color="amber">Escalated</Badge> : <span className="text-slate-400">—</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </main>
  );
}
