const SEVERITY_CLASS = {
  critical: "badge--critical",
  warning: "badge--warning",
};

export default function FlagChip({ flag }) {
  const severityClass = SEVERITY_CLASS[flag.severity] || "badge--warning";
  return (
    <span title={flag.detail} className={`badge ${severityClass}`}>
      {flag.code}
    </span>
  );
}
