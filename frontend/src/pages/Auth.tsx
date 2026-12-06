import { FormEvent, ReactNode, useEffect, useState } from "react";
import { api, User } from "../api";
import { Statement, Wordmark } from "../components/Type";

/** Signed-out pages, each at its own address so Back and bookmarks work:
 *  #            landing page
 *  #signin      sign in
 *  #signup      create an account
 *  #forgot      ask for a password reset email
 *  #reset=TOKEN choose a new password (the link from that email) */
export type AuthRoute = { page: "landing" | "signin" | "signup" | "forgot" } | { page: "reset"; token: string };

export function authRouteFromHash(hash = window.location.hash): AuthRoute {
  const h = hash.replace(/^#\/?/, "");
  if (h === "reset" || h.startsWith("reset="))
    return { page: "reset", token: decodeURIComponent(h.slice("reset=".length)) };
  if (h === "signin" || h === "signup" || h === "forgot") return { page: h };
  return { page: "landing" };
}

export function goTo(hash: string) {
  if (window.location.hash !== `#${hash}`) window.location.hash = hash;
  window.scrollTo(0, 0);
}

export function AuthScreen({
  route,
  onSignedIn,
}: {
  route: AuthRoute;
  onSignedIn: (u: User, isNew: boolean) => void;
}) {
  return (
    <div className="page">
      <div className="wrap">
        <header className="auth-top">
          <a href="#" className="topbar-mark" onClick={(e) => { e.preventDefault(); goTo(""); }}>
            <Wordmark />
          </a>
          {route.page === "landing" ? (
            <nav className="auth-nav">
              <a className="btn-ghost" href="#signin">Sign in</a>
              <a className="btn-black" href="#signup">Create account</a>
            </nav>
          ) : (
            <nav className="auth-nav">
              <a className="btn-ghost" href="#">Back</a>
            </nav>
          )}
        </header>

        {route.page === "landing" && <Landing />}
        {route.page === "signin" && <SignIn onSignedIn={onSignedIn} />}
        {route.page === "signup" && <SignUp onSignedIn={onSignedIn} />}
        {route.page === "forgot" && <Forgot />}
        {route.page === "reset" && <Reset token={route.token} onSignedIn={onSignedIn} />}
      </div>
    </div>
  );
}

function Landing() {
  return (
    <>
      <div className="hero-block">
        <Statement
          parts={[
            { mark: "Cinephile" },
            " tells you the moment tickets open for the ",
            { i: "films you love" },
            ", at the ",
            { br: "theatres" },
            " you trust, on the day you ",
            { serif: "can't miss." },
          ]}
        />
      </div>
      <main className="auth landing">
        <div className="auth-intro">
          <p>
            Tickets go on sale without warning. Cinephile watches the movies, theatres, screens and dates you pick,
            and emails you the second a matching show opens.
          </p>
        </div>
        <div className="landing-cta">
          <a className="btn-black" href="#signup">Create a free account</a>
          <p className="fine">
            Already have one? <a href="#signin" className="inline-link">Sign in</a>
          </p>
        </div>
      </main>
    </>
  );
}

/** The shared frame of the form pages: a title on the left, the form on the right. */
function FormPage({ title, intro, children }: { title: ReactNode; intro: ReactNode; children: ReactNode }) {
  return (
    <main className="auth form-page">
      <div className="auth-intro">
        <h1 className="view-title">{title}</h1>
        <p>{intro}</p>
      </div>
      {children}
    </main>
  );
}

function useSubmit() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function run(fn: () => Promise<void>) {
    setError(null);
    setBusy(true);
    try {
      await fn();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, setError, run };
}

function ErrorLine({ error }: { error: string | null }) {
  return error ? (
    <p className="error" role="alert">
      {error}
    </p>
  ) : null;
}

function SignIn({ onSignedIn }: { onSignedIn: (u: User, isNew: boolean) => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const { busy, error, run } = useSubmit();

  function submit(e: FormEvent) {
    e.preventDefault();
    run(async () => onSignedIn(await api.login(email, password), false));
  }

  return (
    <FormPage title={<>Welcome <em>back</em></>} intro="Sign in to see your watches and alerts.">
      <form className="auth-form" onSubmit={submit}>
        <label>
          Email
          <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" required autoFocus />
        </label>
        <label>
          Password
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password" required />
          <a href="#forgot" className="hint link-hint">Forgot your password?</a>
        </label>
        <ErrorLine error={error} />
        <button className="btn-black" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
        <p className="fine">
          New to Cinephile? <a href="#signup" className="inline-link">Create an account</a>
        </p>
      </form>
    </FormPage>
  );
}

function SignUp({ onSignedIn }: { onSignedIn: (u: User, isNew: boolean) => void }) {
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const { busy, error, run } = useSubmit();

  function submit(e: FormEvent) {
    e.preventDefault();
    run(async () => onSignedIn(await api.register(name, email, password), true));
  }

  return (
    <FormPage title={<>Create your <em>account</em></>} intro="It's free. Add your first watch right after.">
      <form className="auth-form" onSubmit={submit}>
        <label>
          Your name
          <input value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" required autoFocus />
        </label>
        <label>
          Email
          <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" required />
        </label>
        <label>
          Password
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)}
            autoComplete="new-password" minLength={8} required />
          <span className="hint">At least 8 characters.</span>
        </label>
        <ErrorLine error={error} />
        <button className="btn-black" disabled={busy}>{busy ? "Creating your account…" : "Create account"}</button>
        <p className="fine">
          We'll send a welcome email to this address, and your ticket alerts after that. Already have an account?{" "}
          <a href="#signin" className="inline-link">Sign in</a>
        </p>
      </form>
    </FormPage>
  );
}

function Forgot() {
  const [email, setEmail] = useState("");
  const [sent, setSent] = useState<string | null>(null);
  const { busy, error, run } = useSubmit();

  function submit(e: FormEvent) {
    e.preventDefault();
    run(async () => setSent((await api.forgot(email)).message));
  }

  return (
    <FormPage
      title={<>Forgot your <em>password?</em></>}
      intro="Enter the email you signed up with and we'll send you a link to choose a new password."
    >
      {sent ? (
        <div className="auth-form">
          <p className="notice-box">{sent}</p>
          <p className="fine">The link works once and expires in an hour. Didn't get it? Wait a minute, then try again.</p>
          <div className="row-actions">
            <button type="button" className="btn-ghost" onClick={() => setSent(null)}>Send again</button>
            <a className="btn-black" href="#signin">Back to sign in</a>
          </div>
        </div>
      ) : (
        <form className="auth-form" onSubmit={submit}>
          <label>
            Email
            <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" required autoFocus />
          </label>
          <ErrorLine error={error} />
          <button className="btn-black" disabled={busy}>{busy ? "Sending…" : "Send reset link"}</button>
          <p className="fine">
            Remembered it? <a href="#signin" className="inline-link">Sign in</a>
          </p>
        </form>
      )}
    </FormPage>
  );
}

function Reset({ token, onSignedIn }: { token: string; onSignedIn: (u: User, isNew: boolean) => void }) {
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const { busy, error, setError, run } = useSubmit();

  // Take the token out of the address bar so it isn't left in history or shared by accident.
  useEffect(() => {
    history.replaceState(null, "", window.location.pathname + "#reset");
  }, []);

  function submit(e: FormEvent) {
    e.preventDefault();
    if (password !== confirm) return setError("The two passwords don't match.");
    run(async () => onSignedIn(await api.reset(token, password), false));
  }

  if (!token)
    return (
      <FormPage title={<>Link <em>expired</em></>} intro="This reset link can't be used any more.">
        <div className="auth-form">
          <a className="btn-black" href="#forgot">Ask for a new link</a>
        </div>
      </FormPage>
    );

  return (
    <FormPage title={<>Choose a new <em>password</em></>} intro="You'll be signed in, and signed out on every other device.">
      <form className="auth-form" onSubmit={submit}>
        <label>
          New password
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)}
            autoComplete="new-password" minLength={8} required autoFocus />
          <span className="hint">At least 8 characters.</span>
        </label>
        <label>
          Confirm new password
          <input type="password" value={confirm} onChange={(e) => setConfirm(e.target.value)}
            autoComplete="new-password" minLength={8} required />
        </label>
        <ErrorLine error={error} />
        {error && /expired|already used/.test(error) && (
          <a href="#forgot" className="inline-link">Ask for a new link</a>
        )}
        <button className="btn-black" disabled={busy}>{busy ? "Saving…" : "Save new password"}</button>
      </form>
    </FormPage>
  );
}
