import { useState } from "react";
import { login } from "../api.js";
import Button from "../components/Button.jsx";

export default function LoginPage({ onLoggedIn }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(e) {
    e.preventDefault();
    setError("");
    setSubmitting(true);
    try {
      const data = await login(username, password);
      onLoggedIn(data);
    } catch (err) {
      setError(err.message || "Login failed");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div style={{ maxWidth: 360, margin: "80px auto", padding: "0 var(--space-4)" }}>
      <h1>SafeShelf AI</h1>
      <form onSubmit={handleSubmit}>
        <label style={{ display: "block", marginBottom: 10 }}>
          Username
          <input
            type="text"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            style={{ display: "block", width: "100%", padding: 8, marginTop: 4, boxSizing: "border-box" }}
            autoFocus
          />
        </label>
        <label style={{ display: "block", marginBottom: 10 }}>
          Password
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            style={{ display: "block", width: "100%", padding: 8, marginTop: 4, boxSizing: "border-box" }}
          />
        </label>
        {error && <p style={{ color: "var(--color-critical-border)" }}>{error}</p>}
        <Button type="submit" variant="primary" block disabled={submitting} style={{ marginTop: 8 }}>
          {submitting ? "Logging in..." : "Log in"}
        </Button>
      </form>
    </div>
  );
}
