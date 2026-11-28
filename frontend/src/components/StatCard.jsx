export default function StatCard({ label, value, tone, delta, deltaLabel }) {
  const classes = ["card", "stat-card"];
  if (tone) classes.push(`card--${tone}`);

  return (
    <div className={classes.join(" ")}>
      <div className="stat-card__value">{value}</div>
      <div className="stat-card__label">{label}</div>
      {delta != null && delta !== 0 && (
        <div className="stat-card__delta" style={{ color: delta > 0 ? "var(--color-critical)" : "var(--color-success)" }}>
          {delta > 0 ? "▲" : "▼"} {Math.abs(delta)} {deltaLabel}
        </div>
      )}
    </div>
  );
}
