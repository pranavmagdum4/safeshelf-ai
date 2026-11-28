export default function ErrorState({ children }) {
  return (
    <div className="state-block state-block--error" role="alert">
      {children}
    </div>
  );
}
