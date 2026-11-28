export default function LoadingState({ label = "Loading..." }) {
  return (
    <div role="status" aria-live="polite">
      <div className="skeleton" style={{ width: "60%" }} />
      <div className="skeleton" style={{ width: "90%" }} />
      <div className="skeleton" style={{ width: "40%" }} />
      <span style={{ position: "absolute", left: "-9999px" }}>{label}</span>
    </div>
  );
}
