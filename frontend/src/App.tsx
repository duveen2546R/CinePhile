import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  ApiError,
  bookingsConfirmed,
  AppSettings,
  NotificationLog,
  setUnauthorizedHandler,
  Feed,
  Opening,
  SeatWatch,
  ShowEvent,
  Source,
  useEventStream,
  User,
  Watch,
} from "./api";
import { Statement, Wordmark } from "./components/Type";
import { Alerts } from "./pages/Alerts";
import { AuthRoute, authRouteFromHash, AuthScreen, goTo } from "./pages/Auth";
import { Openings } from "./pages/Shows";
import { Theatres } from "./pages/Theatres";
import { AddWatch, Posters } from "./pages/Watches";
import { SeatAlerts, SeatForm } from "./pages/Seats";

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

// Remembers only that someone was signed in here, to choose what to show until the server answers.
const SIGNED_IN_KEY = "cinephile_signed_in";
function wasSignedIn(): boolean {
  try {
    return localStorage.getItem(SIGNED_IN_KEY) === "1";
  } catch {
    return false; // storage blocked
  }
}
function rememberSignedIn(on: boolean) {
  try {
    if (on) localStorage.setItem(SIGNED_IN_KEY, "1");
    else localStorage.removeItem(SIGNED_IN_KEY);
  } catch {
    /* storage blocked */
  }
}

/** Shown to someone signed in until the server answers. A sleeping host takes about a minute. */
function Waking() {
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => setSlow(true), 3000);
    return () => clearTimeout(t);
  }, []);
  return (
    <div className="page waking" role="status">
      <Wordmark />
      <p>{slow ? "Waking the server up. This can take about a minute." : "Loading your watches…"}</p>
    </div>
  );
}

export default function App() {
  // undefined = the server hasn't said yet whether this browser is signed in
  const [user, setUserState] = useState<User | null | undefined>(undefined);
  const settled = useRef(false);
  const setUser = useCallback((u: User | null) => {
    settled.current = true;
    rememberSignedIn(u !== null);
    setUserState(u);
  }, []);
  const [welcome, setWelcome] = useState(false);
  const [authRoute, setAuthRoute] = useState<AuthRoute>(() => authRouteFromHash());

  useEffect(() => {
    setUnauthorizedHandler(() => setUser(null));
    let stopped = false;
    let retry: ReturnType<typeof setTimeout> | undefined;
    // Only a 401 means signed out. Anything else is a server still starting: ask again.
    const ask = () => {
      const done = () => stopped || settled.current; // e.g. they signed in meanwhile
      if (done()) return;
      const timeout = new AbortController();
      const timer = setTimeout(() => timeout.abort(), 30000);
      api
        .me(timeout.signal)
        .then((u) => done() || setUser(u))
        .catch((e) => {
          if (done()) return;
          if (e instanceof ApiError && e.status === 401) setUser(null);
          else retry = setTimeout(ask, 3000);
        })
        .finally(() => clearTimeout(timer));
    };
    ask();
    const onHash = () => setAuthRoute(authRouteFromHash());
    window.addEventListener("hashchange", onHash);
    return () => {
      stopped = true;
      clearTimeout(retry);
      window.removeEventListener("hashchange", onHash);
    };
  }, [setUser]);

  if (user === undefined && wasSignedIn() && authRoute.page !== "reset") return <Waking />;
  // A reset link opens its page even in a browser that is already signed in.
  // New and signed-out visitors get the page at once, without waiting for the server.
  if (!user || authRoute.page === "reset")
    return (
      <AuthScreen
        route={authRoute}
        onSignedIn={(u, isNew) => {
          setWelcome(isNew);
          setAuthRoute({ page: "landing" });
          goTo("watches");
          setUser(u);
        }}
      />
    );
  return (
    <Home
      user={user}
      onUser={setUser}
      welcome={welcome}
      onSignedOut={() => {
        setWelcome(false);
        goTo("signin");
        setAuthRoute({ page: "signin" });
        setUser(null);
      }}
    />
  );
}

function Home({
  user,
  onUser,
  welcome,
  onSignedOut,
}: {
  user: User;
  onUser: (u: User) => void;
  welcome: boolean;
  onSignedOut: () => void;
}) {
  const [watches, setWatches] = useState<Watch[]>([]);
  const [events, setEvents] = useState<ShowEvent[]>([]);
  const [fresh, setFresh] = useState<Set<number>>(new Set());
  const [sources, setSources] = useState<Source[]>([]);
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [notifications, setNotifications] = useState<NotificationLog[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [view, setView] = useState<View>(() => viewFromHash());
  const [adding, setAdding] = useState(false);
  const [seatWatches, setSeatWatches] = useState<SeatWatch[]>([]);
  const [feed, setFeed] = useState<Feed>({ premium: false, mine: [], nearby: null, seats: null });
  const loadFeed = useCallback(() => api.feed().then(setFeed).catch(() => {}), []);
  const [addingSeat, setAddingSeat] = useState(false);
  const [showWelcome, setShowWelcome] = useState(welcome);
  const [desktopAlerts, setDesktopAlerts] = useState(
    typeof Notification !== "undefined" && Notification.permission === "granted",
  );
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
    api.seatWatches().then(setSeatWatches).catch(() => {});
    loadFeed();
  }, [loadFeed]);
  // Premium unlocked (or ended): the "Just opened" section follows.
  useEffect(() => {
    loadFeed();
  }, [user.premium, loadFeed]);

  // Tabs follow the URL hash, so Back works and a tab can be bookmarked.
  useEffect(() => {
    const onHash = () => setView(viewFromHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(() => {
    const t = setInterval(() => api.watches().then(setWatches).catch(() => {}), 30000);
    return () => clearInterval(t);
  }, []);

  // Coming back to the page (another tab, phone screen off, the installed app reopened):
  // the times shown are from when it was last open, so load the current ones at once.
  const refreshNow = useCallback(() => {
    api.watches().then(setWatches).catch(() => {});
    api.seatWatches().then(setSeatWatches).catch(() => {});
    loadFeed();
  }, [loadFeed]);
  useEffect(() => {
    const onVisible = () => document.visibilityState === "visible" && refreshNow();
    const onShow = (e: PageTransitionEvent) => e.persisted && refreshNow(); // restored from the back/forward cache
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("pageshow", onShow);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("pageshow", onShow);
    };
  }, [refreshNow]);

  const connected = useEventStream({
    show_event: (e) => {
      setEvents((prev) => (prev.some((x) => x.id === e.id) ? prev : [e, ...prev]));
      setFresh((prev) => new Set(prev).add(e.id));
      loadFeed();
      chime();
      if (desktopAlerts && document.visibilityState !== "visible") {
        const title = e.kind === "booking_opened" ? `Bookings open: ${e.movie_name}` : `${e.movie_name}: ${e.format}`;
        new Notification(title, { body: e.venue_name ?? e.city_code });
      }
    },
    watch: (w) =>
      setWatches((prev) =>
        prev.some((x) => x.id === w.id)
          ? prev.map((x) => (x.id === w.id ? { ...x, ...w, next_poll_at: w.active ? x.next_poll_at : null } : x))
          : [w, ...prev].sort((a, b) => b.id - a.id),
      ),
    source_health: () => refreshSources(),
    notification: (n) => setNotifications((prev) => [n, ...prev.filter((x) => x.id !== n.id)]),
    opening: () => loadFeed(),
    seat_watch: (w) => {
      setSeatWatches((prev) => (prev.some((x) => x.id === w.id) ? prev.map((x) => (x.id === w.id ? w : x)) : [w, ...prev]));
      if (w.alerted_rows.length || w.released_rows?.length) loadFeed(); // releases show up in Openings too
    },
  });
  // Live updates reconnected after a drop (the server restarted or woke up): catch up on
  // whatever changed while they were off.
  const wasConnected = useRef(false);
  useEffect(() => {
    if (connected && wasConnected.current === false && watches.length) refreshNow();
    wasConnected.current = connected;
  }, [connected]); // eslint-disable-line react-hooks/exhaustive-deps

  const go = (v: View) => {
    if (v !== view) history.pushState(null, "", `#${v}`);
    setView(v);
    window.scrollTo({ top: 0 });
  };
  const openAdd = () => {
    setAdding(true);
    setTimeout(() => movieInput.current?.focus(), 250);
  };

  const signOut = async () => {
    await api.logout().catch(() => {});
    onSignedOut();
  };

  // Watches whose tickets opened (monitoring finished) live in History; the rest are current.
  const finished = watches.filter((w) => w.completed || w.expired);
  const current = watches.filter((w) => !w.completed && !w.expired);
  const open = current.filter((w) => w.active && bookingsConfirmed(w)).length;
  // History cards show their still-bookable show times (from the feed's openings).
  const bookable = Object.fromEntries(
    feed.mine.filter((o) => o.watch_id != null).map((o) => [o.watch_id as number, o]),
  ) as Record<number, Opening>;
  const updateWatch = (w: Watch) => setWatches((prev) => prev.map((x) => (x.id === w.id ? w : x)));
  const removeWatch = (id: number) => setWatches((prev) => prev.filter((x) => x.id !== id));
  const freshCount = events.filter((e) => fresh.has(e.id)).length;
  const emailOff = settings && !settings.email_configured;
  const failedEmails = notifications.filter((n) => n.kind !== "test").slice(0, 5).filter((n) => n.status === "failed").length;
  const first = user.name.split(" ")[0];

  const tabs: { id: View; label: string; badge?: number | string }[] = [
    { id: "watches", label: "Watches", badge: current.length || undefined },
    { id: "history", label: "History", badge: freshCount || finished.length || undefined },
    {
      id: "openings",
      label: "Openings",
      badge: feed.premium ? (feed.seats?.length ?? 0) + (feed.nearby?.length ?? 0) || undefined : "Premium",
    },
    { id: "seats", label: "Seat alerts", badge: user.premium ? seatWatches.filter((w) => w.active).length || undefined : "Premium" },
    { id: "theatres", label: "Theatres" },
    { id: "alerts", label: "Alerts", badge: emailOff || failedEmails ? "!" : undefined },
  ];

  return (
    <div className="page home">
      <header className="topbar">
        <div className="wrap topbar-inner">
          <a href="#watches" className="topbar-mark" onClick={(e) => { e.preventDefault(); go("watches"); }}>
            <Wordmark />
          </a>
          <nav className="tabs-nav" aria-label="Sections">
            {tabs.map((t) => (
              <a
                key={t.id}
                href={`#${t.id}`}
                aria-current={view === t.id ? "page" : undefined}
                onClick={(e) => {
                  e.preventDefault();
                  go(t.id);
                }}
              >
                {t.label}
                {t.badge !== undefined && <span className="badge">{t.badge}</span>}
              </a>
            ))}
          </nav>
          <div className="topbar-right">
            <span
              className={`live ${connected ? "on" : ""}`}
              title={connected ? "Live updates on" : "Reconnecting…"}
              aria-label={connected ? "Live updates on" : "Reconnecting"}
            />
            <details className="account">
              <summary aria-label="Account">{first.charAt(0).toUpperCase()}</summary>
              <div className="account-menu">
                <p className="account-name">{user.name}</p>
                <p className="account-email">{user.email}</p>
                {typeof Notification !== "undefined" && !desktopAlerts && (
                  <button
                    onClick={() => Notification.requestPermission().then((p) => setDesktopAlerts(p === "granted"))}
                  >
                    Alert me on this computer
                  </button>
                )}
                <button onClick={signOut}>Sign out</button>
              </div>
            </details>
          </div>
        </div>
      </header>

      <main className="wrap home-main">
        {loadError && (
          <p className="error banner">Can't reach the server ({loadError}). Try again in a moment.</p>
        )}
        {showWelcome && (
          <div className="notice">
            <p>
              <strong>Welcome, {first}.</strong> Add a watch and we'll email you the moment tickets open.
            </p>
            <button className="notice-close" aria-label="Dismiss" onClick={() => setShowWelcome(false)}>
              ×
            </button>
          </div>
        )}
        {emailOff && view !== "alerts" && (
          <div className="notice warn">
            <p>Email alerts are paused right now. New alerts still appear here.</p>
            <button className="inline-link" onClick={() => go("alerts")}>
              Details
            </button>
          </div>
        )}

        {view === "watches" && (
          <section>
            <div className="hero-block">
              <Statement
                parts={[
                  { mark: "Cinephile" },
                  " keeps watch on ticket counters for the ",
                  { i: "films you love" },
                  ", the ",
                  { br: "theatres" },
                  " you trust, and the day you ",
                  { serif: "can't miss." },
                ]}
              />
              <ScrollCue target="watch-list" label={current.length ? "Scroll to your watches" : "Scroll to add a watch"} />
            </div>
            <div className="section-bar" id="watch-list">
              <p>
                {current.length === 0
                  ? finished.length
                    ? "No active watches. Ones whose tickets opened are in History."
                    : "Nothing watched yet."
                  : `${current.length} watch${current.length === 1 ? "" : "es"}` +
                    (open ? `, ${open} open now` : ", none open yet") +
                    ". When tickets open or the date passes, a watch moves to History."}
              </p>
              <button className="btn-black" onClick={openAdd}>
                Add a watch
              </button>
            </div>
            {current.length === 0 ? (
              <div className="empty-state">
                <p>Pick a movie, your city and the theatre you want. We'll email you the moment tickets open.</p>
                <button className="btn-black" onClick={openAdd}>
                  {finished.length ? "Add a watch" : "Add your first watch"}
                </button>
              </div>
            ) : (
              <Posters watches={current} onChange={updateWatch} onDelete={removeWatch} />
            )}
          </section>
        )}

        {view === "history" && (
          <section>
            <div className="view-head">
              <div>
                <h1 className="view-title">Your <em>history</em></h1>
                <p className="view-sub">
                  A record of your finished watches, newest first: tickets opened, or the date passed without
                  them opening.
                </p>
              </div>
            </div>
            {finished.length === 0 ? (
              <div className="empty-state">
                <p>Nothing here yet. When tickets open for one of your watches, or its date passes, it moves here.</p>
                <button className="btn-black" onClick={() => go("watches")}>
                  See your watches
                </button>
              </div>
            ) : (
              <Posters watches={finished} onChange={updateWatch} onDelete={removeWatch} bookable={bookable} />
            )}
          </section>
        )}

        {view === "openings" && (
          <section>
            <div className="view-head">
              <div>
                <h1 className="view-title">Ticket <em>openings</em></h1>
                <p className="view-sub">
                  Premium: seats released for shows you follow, and other movies opening at your theatres. Past shows
                  drop off on their own.
                </p>
              </div>
            </div>
            <Openings nearby={feed.nearby} seats={feed.seats} premium={feed.premium} onUpgrade={() => go("seats")} />
          </section>
        )}

        {view === "seats" && (
          <section>
            <div className="view-head">
              <div>
                <h1 className="view-title">Seat <em>alerts</em></h1>
                <p className="view-sub">
                  Follow one exact show and hear the moment held-back rows of seats are released.
                </p>
              </div>
            </div>
            <SeatAlerts
              user={user}
              watches={seatWatches}
              onChange={(w) => setSeatWatches((prev) => prev.map((x) => (x.id === w.id ? w : x)))}
              onDelete={(id) => setSeatWatches((prev) => prev.filter((x) => x.id !== id))}
              onAdd={() => setAddingSeat(true)}
              onUser={onUser}
            />
          </section>
        )}

        {view === "theatres" && (
          <section>
            <div className="view-head">
              <div>
                <h1 className="view-title">Every <em>theatre</em></h1>
                <p className="view-sub">Every theatre a ticketing site lists in a city.</p>
              </div>
            </div>
            {sources.length > 0 && <Theatres sources={sources} />}
          </section>
        )}

        {view === "alerts" && (
          <section>
            <div className="view-head">
              <div>
                <h1 className="view-title">Your <em>alerts</em></h1>
                <p className="view-sub">How we reach you when tickets open, and the emails we've sent.</p>
              </div>
            </div>
            <Alerts
              settings={settings}
              notifications={notifications}
              sources={sources}
              desktopAlerts={desktopAlerts}
              onEnableDesktop={() => Notification.requestPermission().then((p) => setDesktopAlerts(p === "granted"))}
            />
          </section>
        )}
      </main>

      {adding && (
        <div className="sheet-backdrop" onClick={() => setAdding(false)}>
          <aside
            className="sheet"
            role="dialog"
            aria-modal="true"
            aria-label="Add a watch"
            onClick={(e) => e.stopPropagation()}
            onKeyDown={(e) => e.key === "Escape" && setAdding(false)}
          >
            <div className="sheet-head">
              <h2 className="view-title small">Add a watch</h2>
              <button className="notice-close" aria-label="Close" onClick={() => setAdding(false)}>
                ×
              </button>
            </div>
            {sources.length > 0 && (
              <AddWatch
                ref={movieInput}
                sources={sources}
                watchLimit={settings?.watch_limit ?? null}
                running={watches.filter((w) => w.active).length}
                onCreated={(w) => {
                  setWatches((prev) => [w, ...prev]);
                  setAdding(false);
                  go("watches");
                }}
              />
            )}
          </aside>
        </div>
      )}

      {addingSeat && (
        <div className="sheet-backdrop" onClick={() => setAddingSeat(false)}>
          <aside className="sheet" role="dialog" aria-modal="true" aria-label="Follow a show"
            onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.key === "Escape" && setAddingSeat(false)}>
            <div className="sheet-head">
              <h2 className="view-title small">Follow a show</h2>
              <button className="notice-close" aria-label="Close" onClick={() => setAddingSeat(false)}>×</button>
            </div>
            <SeatForm
              sources={sources}
              limit={settings?.seat_watch_limit ?? null}
              following={seatWatches.filter((w) => w.active).length}
              onCreated={(w) => {
                setSeatWatches((prev) => [w, ...prev.filter((x) => x.id !== w.id)]);
                setAddingSeat(false);
              }}
            />
          </aside>
        </div>
      )}
    </div>
  );
}

/** A gently bouncing "scroll down" hint under the headline. Click jumps to `target`; it
 *  fades out once the page has been scrolled. */
function ScrollCue({ target, label }: { target: string; label: string }) {
  const [hidden, setHidden] = useState(() => window.scrollY > 80);
  useEffect(() => {
    const onScroll = () => setHidden(window.scrollY > 80);
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);
  return (
    <button
      type="button"
      className={`scroll-cue${hidden ? " gone" : ""}`}
      aria-hidden={hidden}
      tabIndex={hidden ? -1 : 0}
      onClick={() => document.getElementById(target)?.scrollIntoView({ behavior: "smooth", block: "start" })}
    >
      <span className="scroll-cue-ring" aria-hidden="true">
        <span className="scroll-cue-arrow">↓</span>
      </span>
      {label}
    </button>
  );
}

type View = "watches" | "history" | "openings" | "seats" | "theatres" | "alerts";
const VIEWS: View[] = ["watches", "history", "openings", "seats", "theatres", "alerts"];
function viewFromHash(): View {
  const raw = window.location.hash.replace("#", "");
  const h = (raw === "shows" ? "openings" : raw) as View;
  return VIEWS.includes(h) ? h : "watches";
}
