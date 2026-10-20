const PALETTES: Record<string, string> = {
  neutral: "bg-slate-100 text-slate-700 ring-slate-600/20",
  green: "bg-emerald-50 text-emerald-700 ring-emerald-600/20",
  red: "bg-rose-50 text-rose-700 ring-rose-600/20",
  amber: "bg-amber-50 text-amber-800 ring-amber-600/20",
  blue: "bg-blue-50 text-blue-700 ring-blue-600/20",
};

export function Badge({
  children,
  color = "neutral",
}: {
  children: React.ReactNode;
  color?: keyof typeof PALETTES;
}) {
  return (
    <span
      className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${PALETTES[color]}`}
    >
      {children}
    </span>
  );
}

export function statusColor(status: string): keyof typeof PALETTES {
  switch (status) {
    case "ended":
      return "neutral";
    case "in_progress":
      return "blue";
    case "registered":
      return "amber";
    default:
      return "neutral";
  }
}
