export function formatDateTime(value: string | null): string {
  if (!value) return "—";
  const date = new Date(value.endsWith("Z") ? value : `${value}Z`);
  return date.toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

export function formatScore(score: number | null): string {
  if (score === null || score === undefined) return "—";
  return score.toFixed(2);
}
