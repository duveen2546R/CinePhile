import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  AppSettings,
  NotificationLog,
  setUnauthorizedHandler,
  ShowEvent,
  Source,
  useEventStream,
  User,
  Watch,
} from "./api";
import { Wordmark } from "./components/Type";
import { Alerts } from "./pages/Alerts";
import { AuthScreen } from "./pages/Auth";
import { ShowRows } from "./pages/Shows";
import { Theatres } from "./pages/Theatres";
import { AddWatch, Posters } from "./pages/Watches";

function chime() {
  try {
    const ctx = new AudioContext();
    [880, 1320].forEach((f, i) => {
      const o = ctx.createOscillator();
      const g = ctx.createGain();
      o.frequency.value = f;
      g.gain.setValueAtTime(0.0001, ctx.currentTime + i * 0.18);
      g.gain.exponentialRampToValueAtTime(0.2, ctx.currentTime + i * 0.18 + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + i * 0.18 + 0.3);
      o.connect(g).connect(ctx.destination);
      o.start(ctx.currentTime + i * 0.18);
      o.stop(ctx.currentTime + i * 0.18 + 0.32);
    });
  } catch {
    /* audio not allowed yet */
  }
}

export default function App() {
  const [user, setUser] = useState<User | null | undefined>(undefined);
  const [welcome, setWelcome] = useState(false);

  useEffect(() => {
    setUnauthorizedHandler(() => setUser(null));
    api.me().then(setUser).catch(() => setUser(null));
  }, []);

  if (user === undefined) return <div className="page loading" aria-busy="true" />;
  if (user === null)
    return (
      <AuthScreen
        onSignedIn={(u, isNew) => {
          setWelcome(isNew);
          setUser(u);
          window.scrollTo(0, 0);
        }}
      />
    );
  return (
    <Home
      user={user}
      welcome={welcome}
      onSignedOut={() => {
        setWelcome(false);
        setUser(null);
      }}
    />
  );
}

function Home({ user, welcome, onSignedOut }: { user: User; welcome: boolean; onSignedOut: () => void }) {
  const [watches, setWatches] = useState<Watch[]>([]);
  const [events, setEvents] = useState<ShowEvent[]>([]);
  const [fresh, setFresh] = useState<Set<number>>(new Set());
  const [sources, setSources] = useState<Source[]>([]);
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [notifications, setNotifications] = useState<NotificationLog[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [compact, setCompact] = useState(false);
  const [desktopAlerts, setDesktopAlerts] = useState(
    typeof Notification !== "undefined" && Notification.permission === "granted",
  );
  const heroRef = useRef<HTMLElement>(null);
  const addRef = useRef<HTMLElement>(null);
  const movieInput = useRef<HTMLInputElement>(null);

  const refreshSources = useCallback(() => api.sources().then(setSources).catch(() => {}), []);

  useEffect(() => {
    Promise.all([api.watches(), api.events(), api.sources(), api.settings(), api.notifications()])
      .then(([w, e, s, st, n]) => {
        setWatches(w);
        setEvents(e);
        setSources(s);
        setSettings(st);
        setNotifications(n);
      })
      .catch((err: Error) => setLoadError(err.message));
  }, []);

  // Swap the giant wordmark for the compact bar once it scrolls away.
  useEffect(() => {
    const el = heroRef.current;
    if (!el) return;
    const io = new IntersectionObserver(([entry]) => setCompact(!entry.isIntersecting), { threshold: 0 });
    io.observe(el);
    return () => io.disconnect();
  }, []);

  useEffect(() => {
    const t = setInterval(() => api.watches().then(setWatches).catch(() => {}), 30000);
    return () => clearInterval(t);
  }, []);

  const connected = useEventStream({
    show_event: (e) => {
      setEvents((prev) => (prev.some((x) => x.id === e.id) ? prev : [e, ...prev]));
      setFresh((prev) => new Set(prev).add(e.id));
      chime();
      if (desktopAlerts && document.visibilityState !== "visible") {
        const title = e.kind === "booking_opened" ? `Bookings open: ${e.movie_name}` : `${e.movie_name}: ${e.format}`;
        new Notification(title, { body: e.venue_name ?? e.city_code });
      }
    },
    watch: (w) =>
      setWatches((prev) =>
        prev.some((x) => x.id === w.id)
          ? prev.map((x) => (x.id === w.id ? { ...x, ...w, next_poll_at: x.next_poll_at } : x))
          : [w, ...prev].sort((a, b) => b.id - a.id),
      ),
    source_health: () => refreshSources(),
    notification: (n) => setNotifications((prev) => [n, ...prev.filter((x) => x.id !== n.id)]),
  });

  const goAdd = () => {
    addRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    setTimeout(() => movieInput.current?.focus({ preventScroll: true }), 400);
  };

  const signOut = async () => {
    await api.logout().catch(() => {});
    onSignedOut();
  };

  const nav = (
    <nav className="nav" aria-label="Main">
      <a href="#watches">Your watches</a>
      <a href="#shows">New shows</a>
      <a href="#theatres">Theatres</a>
      <a href="#alerts">Alerts</a>
      <button className="nav-link" onClick={signOut}>
        Sign out
      </button>
      <button className="btn-black" onClick={goAdd}>
        Add a watch
      </button>
    </nav>
  );

  const first = user.name.split(" ")[0];

  return (
    <div className="page">
      <div className="band">
        <span className={`live ${connected ? "on" : ""}`}>{connected ? "Live" : "Reconnecting…"}</span>
        <span className="who">Signed in as {user.email}</span>
      </div>

      <div className={`bar ${compact ? "show" : ""}`} inert={!compact}>
        <div className="wrap bar-inner">
          <a href="#top" className="bar-mark">
            <Wordmark />
          </a>
          {nav}
        </div>
      </div>

      <div className="wrap" id="top">
        <header className="hero" ref={heroRef}>
          <Wordmark />
          {nav}
        </header>

        <section className="intro">
          <p className="statement">
            {welcome ? (
              <>
                <strong>WELCOME, {first.toUpperCase()}.</strong> Your account is ready.
                {settings?.email_configured ? ` A welcome email is on its way to ${user.email}.` : ""}
              </>
            ) : (
              <>
                <strong>TICKETS GO ON SALE WITHOUT WARNING.</strong> Cinephile gives you one.
              </>
            )}
          </p>
          <p className="statement">
            Pick a movie, your city and the formats you love. We check every couple of minutes and email you the
            moment a matching show opens.
          </p>
          <p>
            {typeof Notification !== "undefined" && !desktopAlerts ? (
              <button
                className="link-btn"
                onClick={() => Notification.requestPermission().then((p) => setDesktopAlerts(p === "granted"))}
              >
                Also alert me on this computer
              </button>
            ) : (
              <a className="link-btn" href="#shows">
                See new shows
              </a>
            )}
          </p>
        </section>

        {loadError && (
          <p className="error banner">
            Can't reach the backend ({loadError}). Start it with <code>make backend</code>.
          </p>
        )}

        <section id="watches" className="section">
          <h2 className="section-title">Your watches</h2>
          <Posters
            watches={watches}
            onAdd={goAdd}
            onChange={(w) => setWatches((prev) => prev.map((x) => (x.id === w.id ? w : x)))}
            onDelete={(id) => setWatches((prev) => prev.filter((x) => x.id !== id))}
          />
        </section>

        <section id="add" className="section split" ref={addRef}>
          <h2 className="section-title">Add a watch</h2>
          {sources.length > 0 && (
            <AddWatch
              ref={movieInput}
              sources={sources}
              onCreated={(w) => {
                setWatches((prev) => [w, ...prev]);
                document.getElementById("watches")?.scrollIntoView({ behavior: "smooth" });
              }}
            />
          )}
        </section>

        <section id="shows" className="section">
          <h2 className="section-title">New shows</h2>
          <ShowRows events={events} freshIds={fresh} />
        </section>

        <section id="theatres" className="section split">
          <h2 className="section-title">Theatres</h2>
          {sources.length > 0 && <Theatres sources={sources} />}
        </section>

        <section id="alerts" className="section split">
          <h2 className="section-title">Alerts</h2>
          <Alerts
            settings={settings}
            notifications={notifications}
            sources={sources}
            onNotification={(n) => setNotifications((prev) => [n, ...prev.filter((x) => x.id !== n.id)])}
          />
        </section>

        <footer className="foot">
          <span>Cinephile</span>
          <span>All times IST</span>
        </footer>
      </div>
    </div>
  );
}
