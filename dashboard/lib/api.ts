/**
 * Server-side client for RingRoute's read-only dashboard API
 * (`app/dashboard_api.py` in the FastAPI backend).
 *
 * Every call here runs on the server (React Server Components / server
 * actions only, never `"use client"`), talking directly to the FastAPI
 * backend over the docker-network / localhost — per the RR-10 brief, this
 * intentionally avoids a client-side fetch and the CORS setup that would
 * otherwise require.
 */

const API_BASE_URL = (process.env.RINGROUTE_API_BASE_URL ?? "http://localhost:8000").replace(/\/+$/, "");

export interface CallSummary {
  id: number;
  direction: string;
  status: string;
  qualification_score: number | null;
  is_qualified_lead: boolean | null;
  escalated: boolean;
  started_at: string;
  ended_at: string | null;
}

export interface Lead {
  id: number;
  name: string | null;
  phone: string | null;
  email: string | null;
}

export interface Appointment {
  id: number;
  start_time: string;
  end_time: string;
  status: string;
}

export interface SmsMessage {
  direction: string;
  body: string;
  created_at: string;
}

export interface CallDetail extends CallSummary {
  transcript: string | null;
  summary: string | null;
  escalation_reason: string | null;
  lead: Lead | null;
  appointment: Appointment | null;
  sms_messages: SmsMessage[];
}

async function apiFetch<T>(path: string, options?: { allow404?: boolean }): Promise<T | null> {
  const res = await fetch(`${API_BASE_URL}${path}`, {
    // Demo-scale dashboard reading from a local, single-process demo
    // backend — always fetch fresh rather than caching stale call data.
    cache: "no-store",
  });
  if (res.status === 404 && options?.allow404) {
    return null;
  }
  if (!res.ok) {
    throw new Error(`RingRoute API request to ${path} failed: ${res.status} ${res.statusText}`);
  }
  return res.json() as Promise<T>;
}

export async function listCalls(): Promise<CallSummary[]> {
  return (await apiFetch<CallSummary[]>("/api/calls")) ?? [];
}

export async function getCall(id: number | string): Promise<CallDetail | null> {
  return apiFetch<CallDetail>(`/api/calls/${id}`, { allow404: true });
}
