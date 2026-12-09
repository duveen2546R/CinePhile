import { FormEvent, useEffect, useMemo, useState } from "react";
import { api, can, City, fmtAgo, PremiumStatus, SeatShow, SeatWatch, siteLabel, Source, User, Venue } from "../api";
import { payWithRazorpay } from "../components/Checkout";
import { CityPicker, MoviePicker, TheatreList } from "../components/Pickers";

/** "Mon, 8 Dec · 8:00 PM" */
function showTime(iso: string) {
  const d = new Date(iso);
  const day = d.toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" });
  const time = d.toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" });
  return `${day} · ${time}`;
}

const screenLine = (x: { screen: string | null; screen_label: string | null; format: string }) =>
  [x.screen, x.screen_label, x.format].filter(Boolean).join(" · ");

function statusOf(w: SeatWatch): { text: string; detail: string; tone: "open" | "wait" | "error" | "checking" } {
  if (w.status === "show_gone")
    return { text: `Show no longer on ${siteLabel(w.source)}`, detail: "It was cancelled or moved. Pick the show again.", tone: "error" };
  if (w.status === "ended") return { text: "Show has started", detail: "Seat alerts for this show are finished.", tone: "wait" };
  if (w.status === "stopped") return { text: "Stopped", detail: "You stopped this alert.", tone: "wait" };
  if (!w.last_checked_at) return { text: "Checking…", detail: "Reading the seat map now.", tone: "checking" };
  const counted = (w.released_rows ?? []).filter((r) => r.kind === "count");
  if (!w.alerted_rows.length && counted.length) {
    const last = counted[counted.length - 1];
    return { text: `Seats opened: ${last.area_label ?? last.area} +${last.gained ?? ""}`,
             detail: "We emailed you. Row letters appear here if the seat map becomes readable.", tone: "open" };
  }
  if (w.alerted_rows.length) {
    const rows = w.alerted_rows.map((k) => k.split(":").slice(1).join(":"));
    return { text: `Released: ${rows.length === 1 ? "Row" : "Rows"} ${rows.join(", ")}`,
             detail: "We emailed you. Still watching for more.", tone: "open" };
  }
  if (w.map_read === false)
    return { text: "Watching seat counts", detail: "We'll email you if seats suddenly open up.", tone: "wait" };
  if (w.held_rows.length)
    return { text: "Watching held-back rows", detail: "We'll email you the moment one opens up.", tone: "wait" };
  return { text: "No rows held back right now", detail: "We'll email you if a held-back row opens up.", tone: "wait" };
}

export function SeatAlerts({
  user,
  watches,
  onChange,
  onDelete,
  onAdd,
  onUser,
}: {
  onUser: (u: User) => void;
  user: User;
  watches: SeatWatch[];
  onChange: (w: SeatWatch) => void;
  onDelete: (id: number) => void;
  onAdd: () => void;
}) {
  if (!user.premium) return <Upgrade onUser={onUser} />;
  const active = watches.filter((w) => w.active).length;
  // Movie posters from each city's stored movie list (our database), as on watch cards.
  const [posters, setPosters] = useState<Record<string, Record<string, string>>>({});
  const cityKeys = useMemo(() => [...new Set(watches.map((w) => w.city_code))].sort().join(","), [watches]);
  useEffect(() => {
    for (const city of cityKeys ? cityKeys.split(",") : []) {
      if (posters[city]) continue;
      api
        .movieList("district", city)
        .then((r) =>
          setPosters((cur) => ({
            ...cur,
            [city]: Object.fromEntries(r.movies.filter((m) => m.poster).map((m) => [m.id, m.poster as string])),
          })),
        )
        .catch(() => {});
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cityKeys]);
  const until = user.premium_until ? new Date(user.premium_until) : null;
  return (
    <div className="seat-alerts">
      <div className="section-bar">
        <p>
          {watches.length ? `${active} active seat alert${active === 1 ? "" : "s"}.` : "No seat alerts yet."}
          {until && until > new Date() && (
            <span className="muted"> Premium until {until.toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })}.</span>
          )}
        </p>
        <button className="btn-black" onClick={onAdd}>Follow a show</button>
      </div>
      <div className="seat-cards">
        {watches.map((w) => {
          const st = statusOf(w);
          const poster = posters[w.city_code]?.[w.movie_id];
          return (
            <article
              key={w.id}
              className={`seat-card${w.active ? "" : " paused"}${poster ? " has-art" : ""}`}
              style={poster ? ({ "--art": `url("${poster.replace(/"/g, "%22")}")` } as React.CSSProperties) : undefined}
            >
              <div className="seat-card-head">
                <span className={`chip-status tone-${st.tone}`}>{w.active ? "Premium" : "Finished"}</span>
                <span className="muted small">{w.last_checked_at ? `Checked ${fmtAgo(w.last_checked_at)}` : ""}</span>
              </div>
              <h3 className="seat-movie">{w.movie_name}</h3>
              <p className={`poster-status tone-${st.tone}`}>{st.text}</p>
              <p className="poster-detail">{st.detail}</p>
              {w.last_error && w.active && <p className="hint warn">{w.last_error}</p>}
              <dl className="poster-facts">
                <div><dt>Theatre</dt><dd>{w.venue_name}</dd></div>
                <div><dt>Screen</dt><dd>{screenLine(w)}</dd></div>
                <div><dt>Show</dt><dd>{showTime(w.show_datetime)}</dd></div>
                <div><dt>Language</dt><dd>{w.language || "As listed"}</dd></div>
                <div><dt>Classes</dt><dd>{w.seat_classes.length ? w.seat_classes.join(", ") : "All classes"}</dd></div>
              </dl>
              <div className="text-actions">
                {w.booking_url && w.active && (
                  <a className="btn-black small" href={w.booking_url} target="_blank" rel="noreferrer">Seats on {siteLabel(w.source)}</a>
                )}
                {w.active && <button onClick={() => api.stopSeatWatch(w.id).then(onChange)}>Stop</button>}
                <button
                  onClick={() => {
                    if (confirm(`Delete the seat alert for ${w.movie_name}?`))
                      api.deleteSeatWatch(w.id).then(() => onDelete(w.id));
                  }}
                >
                  Delete
                </button>
              </div>
            </article>
          );
        })}
      </div>
    </div>
  );
}

/** Not premium yet: what it is, and paying for it with Razorpay. */
function Upgrade({ onUser }: { onUser: (u: User) => void }) {
  const [st, setSt] = useState<PremiumStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.premium().then(setSt).catch(() => setSt(null));
  }, []);

  async function pay() {
    setError(null);
    setBusy(true);
    try {
      const order = await api.premiumOrder();
      const done = await payWithRazorpay(order);
      if (!done) return; // closed the window: nothing charged
      // Only the server's check of Razorpay's signature unlocks premium.
      await api.verifyPremium(done);
      onUser(await api.me());
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="premium-box">
      <span className="chip-status tone-open">Premium</span>
      <h2 className="sub">Know the moment held-back seats are released</h2>
      <p className="lead">
        Theatres often keep whole rows of a show back and release them later, sometimes minutes before it starts.
        Pick one exact show (movie, theatre, screen and time) and we'll email you the moment a held-back row opens
        up, with the row letters.
      </p>
      <ul className="premium-points">
        <li>Follow up to 2 shows at a time</li>
        <li>An email the moment a held-back row opens, naming the rows</li>
        <li>A link straight to the show's seat page on District or BookMyShow</li>
        <li>A phone alarm (free ntfy app) when tickets open or seats are released, even at midnight</li>
        <li>Other movies the moment they open at the theatres and dates you watch</li>
      </ul>
      {st?.can_pay ? (
        <>
          <button className="btn-black" disabled={busy} onClick={pay}>
            {busy ? "Opening payment…" : `Unlock Premium · ₹${st.price_inr} for ${st.days} days`}
          </button>
          <p className="fine">Secure payment by Razorpay. One-time payment, no auto-renewal.</p>
        </>
      ) : (
        <p className="lead muted">{st ? "Payments open soon." : "Loading…"}</p>
      )}
      {error && <p className="error" role="alert">{error}</p>}
    </div>
  );
}

/** Movie, date, theatre, then one exact show: every part fixed, nothing left to guess. */
export function SeatForm({
  sources: allSources = [],
  onCreated,
  limit = null,
  following = 0,
}: {
  sources?: Source[];
  onCreated: (w: SeatWatch) => void;
  /** Shows this account may follow at once (null = no limit), and how many it follows now. */
  limit?: number | null;
  following?: number;
}) {
  const atLimit = limit != null && following >= limit;
  // Sites whose seat maps we can read (District, BookMyShow).
  const sources = useMemo(() => allSources.filter((s) => can(s, "seat_alerts")), [allSources]);
  const [source, setSource] = useState("district");
  useEffect(() => {
    if (sources.length && !sources.find((s) => s.name === source)) setSource(sources[0].name);
  }, [sources, source]);
  const label = sources.find((s) => s.name === source)?.label ?? siteLabel(source);
  const [cities, setCities] = useState<City[]>([]);
  const [city, setCity] = useState("");
  const [movie, setMovie] = useState<{ id: string; name: string } | null>(null);
  const [day, setDay] = useState("");
  const [venues, setVenues] = useState<Venue[]>([]);
  const [venuesLoading, setVenuesLoading] = useState(false);
  const [venueId, setVenueId] = useState("");
  const [shows, setShows] = useState<SeatShow[] | null>(null);
  const [showsLoading, setShowsLoading] = useState(false);
  const [sessionId, setSessionId] = useState("");
  const [classes, setClasses] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const today = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });

  useEffect(() => {
    setCities([]);
    setCity((cur) => (source === "district" ? cur : ""));
    api.cities(source).then(setCities).catch(() => setCities([]));
  }, [source]);

  useEffect(() => {
    setMovie(null);
    setVenueId("");
    setVenues([]);
    if (!city) return;
    let live = true;
    setVenuesLoading(true);
    api
      .venues(source, city)
      .then((v) => live && setVenues(v))
      .finally(() => live && setVenuesLoading(false));
    return () => {
      live = false;
    };
  }, [city, source]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    setShows(null);
    setSessionId("");
    setClasses([]);
    if (!movie || !venueId || !day) return;
    let live = true;
    setShowsLoading(true);
    api
      .seatShows(movie.id, venueId, day, source, city)
      .then((s) => live && setShows(s))
      .catch((e: Error) => live && setError(e.message))
      .finally(() => live && setShowsLoading(false));
    return () => {
      live = false;
    };
  }, [movie?.id, venueId, day]); // eslint-disable-line react-hooks/exhaustive-deps

  const show = useMemo(() => shows?.find((s) => s.session_id === sessionId) ?? null, [shows, sessionId]);
  const cityName = cities.find((c) => c.code === city)?.name;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    if (!city || !movie || !day || !venueId) return setError("Choose the city, movie, date and theatre.");
    if (!show) return setError("Choose the exact show.");
    setSaving(true);
    try {
      onCreated(await api.createSeatWatch({ source, city_code: city, city_name: cityName, movie_id: movie.id,
                                            venue_id: venueId, day, session_id: show.session_id, seat_classes: classes }));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <form className="add-form" onSubmit={submit}>
      {atLimit && (
        <p className="error" role="alert">
          You can follow up to {limit} shows for seat alerts at a time, and you already follow {following}. Stop one of
          them to follow another.
        </p>
      )}
      <p className="hint source-note">
        Pick one exact show. Its movie, theatre, screen and time are all fixed, so the alert is about that show only.
      </p>
      {sources.length > 1 && (
        <label>
          Ticketing site
          <select value={source} onChange={(e) => setSource(e.target.value)}>
            {sources.map((s) => <option key={s.name} value={s.name}>{s.label}</option>)}
          </select>
        </label>
      )}
      <CityPicker cities={cities} value={city} onChange={setCity} />
      <MoviePicker source={source} city={city} value={movie} onPick={setMovie} />
      <label>
        Date (required)
        <input type="date" value={day} min={today} required onChange={(e) => setDay(e.target.value)} />
      </label>
      <fieldset>
        <legend>Theatre in {cityName ?? "this city"} (required)</legend>
        {!city ? (
          <span className="hint">Enter the city to see its theatres.</span>
        ) : (
          <TheatreList venues={venues} loading={venuesLoading} selected={venueId ? [venueId] : []}
            onToggle={(id) => setVenueId(id === venueId ? "" : id)} sourceLabel={label} single />
        )}
      </fieldset>
      <fieldset>
        <legend>Show (required)</legend>
        {!movie || !venueId || !day ? (
          <span className="hint">Pick the movie, date and theatre to see its shows.</span>
        ) : showsLoading ? (
          <span className="hint">Loading shows…</span>
        ) : !shows?.length ? (
          <span className="hint">No upcoming shows of this movie at this theatre on that date.</span>
        ) : (
          <div className="show-picks">
            {shows.map((s) => (
              <button type="button" key={s.session_id} aria-pressed={s.session_id === sessionId}
                className={`show-pick ${s.session_id === sessionId ? "on" : ""}`}
                onClick={() => { setSessionId(s.session_id); setClasses([]); }}>
                <strong>{new Date(s.show_datetime).toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" })}</strong>
                <span>{screenLine(s)}</span>
                <small>{[s.language, s.free != null && s.total ? `${s.free}/${s.total} free` : null].filter(Boolean).join(" · ")}</small>
              </button>
            ))}
          </div>
        )}
      </fieldset>
      {show && show.classes.length > 0 && (
        <fieldset>
          <legend>Seat classes</legend>
          <div className="chips">
            {show.classes.map((c) => (
              <button type="button" key={c.code} className={classes.includes(c.label) ? "chip on" : "chip"}
                aria-pressed={classes.includes(c.label)}
                onClick={() => setClasses(classes.includes(c.label) ? classes.filter((x) => x !== c.label) : [...classes, c.label])}>
                {c.label}
                <em className="chip-sub">{c.free != null && c.total ? `${c.free}/${c.total} free` : c.availability ?? ""}</em>
              </button>
            ))}
          </div>
          <span className="hint">Leave all off to hear about every class.</span>
        </fieldset>
      )}
      {error && <p className="error" role="alert">{error}</p>}
      <button className="btn-black" disabled={saving || atLimit}>{saving ? "Reading the seat map…" : "Follow this show"}</button>
    </form>
  );
}
