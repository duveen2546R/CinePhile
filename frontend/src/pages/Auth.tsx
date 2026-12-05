import { FormEvent, useState } from "react";
import { api, User } from "../api";
import { Wordmark } from "../components/Type";

export function AuthScreen({ onSignedIn }: { onSignedIn: (u: User, isNew: boolean) => void }) {
  const [mode, setMode] = useState<"signin" | "register">("register");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const user =
        mode === "register" ? await api.register(name, email, password) : await api.login(email, password);
      onSignedIn(user, mode === "register");
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const switchTo = (m: "signin" | "register") => {
    setMode(m);
    setError(null);
  };

  return (
    <div className="page">
      <div className="band" />
      <div className="wrap">
        <header className="hero">
          <Wordmark />
        </header>

        <main className="auth">
          <div className="auth-intro">
            <p className="statement">
              <strong>TICKETS GO ON SALE WITHOUT WARNING.</strong> Cinephile gives you one. It watches for the movies,
              theatres and formats you care about, and emails you the moment a matching show opens.
            </p>
          </div>

          <form className="auth-form" onSubmit={submit} noValidate>
            <div className="tabs" role="tablist">
              <button
                type="button"
                role="tab"
                aria-selected={mode === "register"}
                className={mode === "register" ? "on" : ""}
                onClick={() => switchTo("register")}
              >
                Create account
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={mode === "signin"}
                className={mode === "signin" ? "on" : ""}
                onClick={() => switchTo("signin")}
              >
                Sign in
              </button>
            </div>

            {mode === "register" && (
              <label>
                Your name
                <input value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" required />
              </label>
            )}
            <label>
              Email
              <input
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                autoComplete="email"
                required
              />
            </label>
            <label>
              Password
              <input
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete={mode === "register" ? "new-password" : "current-password"}
                minLength={8}
                required
              />
              {mode === "register" && <span className="hint">At least 8 characters.</span>}
            </label>

            {error && (
              <p className="error" role="alert">
                {error}
              </p>
            )}
            <button className="btn-black" disabled={busy}>
              {busy ? "One moment…" : mode === "register" ? "Create account" : "Sign in"}
            </button>
            {mode === "register" && (
              <p className="fine">We'll send a welcome email to this address, and your ticket alerts after that.</p>
            )}
          </form>
        </main>
      </div>
    </div>
  );
}
