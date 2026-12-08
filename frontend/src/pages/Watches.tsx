import { FormEvent, forwardRef, useEffect, useMemo, useState } from "react";
import { api, bookingsConfirmed, can, City, fmtAgo, isStrict, NewWatch, Opening, siteLabel, Source, Venue, Watch, WatchOptions } from "../api";
import { CityPicker, MoviePicker, TheatreList } from "../components/Pickers";
import { Slab } from "../components/Type";

const FORMAT_PRESETS = ["IMAX", "4DX", "Dolby", "ScreenX", "MX4D", "3D", "2D"];
const LANGUAGES = ["English", "Hindi", "Tamil", "Telugu", "Malayalam", "Kannada", "Marathi", "Bengali"];
const POSTERS = ["sky", "cream", "red", "paper"] as const;
/** Each theatre page is read on every check; keep checks fast. Matches the backend. */
const STRICT_MAX_THEATRES = 1; // one theatre per watch

const shortDate = (iso: string) =>
  new Date(iso + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" });

/** "21–22 Dec", "from 21 Dec", "until 22 Dec", or "" for no range. */
function dateRange(w: Watch) {
  if (w.date_from && w.date_to)
    return w.date_from === w.date_to ? shortDate(w.date_from) : `${shortDate(w.date_from)} to ${shortDate(w.date_to)}`;
  if (w.date_from) return `from ${shortDate(w.date_from)}`;
  if (w.date_to) return `until ${shortDate(w.date_to)}`;
  return "";
}

/** "Mon, 7 Dec 2026" for one day, otherwise the short range ("from 21 Dec", "Any date"). */
function watchDate(w: Watch) {
  if (w.date_from && (!w.date_to || w.date_to === w.date_from))
    return new Date(w.date_from + "T00:00:00").toLocaleDateString("en-IN", {
      weekday: "short", day: "numeric", month: "short", year: "numeric",
    });
  return dateRange(w) || "Any date";
}

/** Screens picked at one theatre, e.g. ["SCREEN 1", "LASER 4"]. Empty = any screen. */
function screensAt(w: Watch, venueId: string) {
  return w.screens.filter((k) => k.split(":")[0] === venueId).map((k) => k.split(":").slice(1).join(":"));
}

/** What the card says. Always about this watch's own dates and theatres, never the whole city. */
type Status = { text: string; detail?: string; tone: "open" | "maybe" | "wait" | "error" | "checking" };

/** Added (or its filters changed) and the first check hasn't come back yet. */
const awaitingFirstCheck = (w: Watch) => w.active && !w.last_polled_at && !w.last_movie_status && !w.last_error;

/** Strict watches: exactly two answers for your movie, date and theatre. Nothing in between. */
function strictStatus(w: Watch): Status {
  const range = dateRange(w);
  const forDates = range ? ` for ${range}` : "";
  if (awaitingFirstCheck(w))
    return { text: "Checking…", detail: `Looking up your theatre and date on ${siteLabel(w.source)} now.`, tone: "checking" };
  if (bookingsConfirmed(w)) return { text: "Tickets Opened", detail: `Booking is live${forDates}${w.venue_ids.length ? " at your theatre" : ""}.`, tone: "open" };
  return {
    text: "Tickets Not Yet Released",
    detail: !w.active && !w.completed ? "Paused." : w.last_error ? "Last check failed. Retrying automatically." : undefined,
    tone: "wait",
  };
}

/** Short headline plus one quiet detail line, always about this watch's own date and theatres. */
function watchStatus(w: Watch): Status {
  if (w.expired)
    return { text: "Date passed", detail: "Tickets didn't open for this date, so checking stopped.", tone: "wait" };
  if (isStrict(w)) return strictStatus(w);
  const range = dateRange(w);
  const forDates = !range ? "" : /^(from|until) /.test(range) ? ` ${range}` : ` for ${range}`;
  const city = w.city_name || w.city_code;
  const narrowed = w.venue_ids.length > 0 || w.formats.length > 0 || !!w.language;
  const n = w.last_show_count ?? 0;
  switch (w.last_movie_status) {
    case "bookable":
      return { text: `Booking open${forDates}`, detail: `${n} matching show${n === 1 ? "" : "s"}`, tone: "open" };
    case "open_at_theatre":
      if (w.formats.length || w.language) return {
        text: `Awaiting show details${forDates}`,
        detail: "Movie listed at your theatre. Still checking for your selected language and format.", tone: "wait",
      };
      return { text: `Booking open${forDates}`, detail: "At your theatre. Show times aren't listed yet.", tone: "open" };
    case "likely_at_theatre":
      return {
        text: `Awaiting movie confirmation${forDates}`,
        detail: "Your theatre lists this date, but hasn't identified this movie. We'll keep checking.",
        tone: "wait",
      };
    case "dates_open":
      return narrowed
        ? { text: `Not at your ${w.venue_ids.length ? "theatre" : "format"} yet`, detail: `On sale elsewhere in ${city}${forDates}.`, tone: "wait" }
        : { text: `Booking open${forDates}`, detail: `On sale in ${city}.`, tone: "open" };
    case "not_open_yet":
      return { text: range ? `Not open${forDates} yet` : "No matching shows yet", tone: "wait" };
    case "coming_soon":
      return { text: "Coming soon", detail: `Not on sale in ${city} yet.`, tone: "wait" };
    case "not_listed":
      return { text: `Not listed in ${city}`, tone: "wait" };
    default:
      return w.last_error
        ? { text: "Couldn't check yet", tone: "error" }
        : { text: "Checking…", detail: "The first check is running now.", tone: "checking" };
  }
}


/** The small ✳ chip on the tile: a two-word version of the status. */
function chipLabel(w: Watch, st: Status): string {
  if (w.expired) return "Date passed";
  if (!w.active && !w.completed) return "Paused";
  if (st.tone === "checking") return "Checking";
  if (isStrict(w)) return st.tone === "open" ? "Opened" : "Not released";
  if (st.tone === "open") return "Open";
  if (st.tone === "error") return "Check failed";
  return w.last_polled_at ? "Watching" : "New";
}

export function Posters({
  watches,
  onChange,
  onDelete,
  bookable,
}: {
  watches: Watch[];
  onChange: (w: Watch) => void;
  onDelete: (id: number) => void;
  /** History: show times still bookable per watch id (tickets opened, date not passed). */
  bookable?: Record<number, Opening>;
}) {
  const [, tick] = useState(0);
  // Theatre names, looked up per site and city (watches only store theatre ids).
  const [venueNames, setVenueNames] = useState<Record<string, Record<string, string>>>({});
  const cityKeys = useMemo(
    () => [...new Set(watches.filter((w) => w.venue_ids.length).map((w) => `${w.source}|${w.city_code}`))].sort().join(","),
    [watches],
  );
  useEffect(() => {
    for (const key of cityKeys ? cityKeys.split(",") : []) {
      if (venueNames[key]) continue;
      const [source, city] = key.split("|");
      api
        .venues(source, city)
        .then((vs) => setVenueNames((cur) => ({ ...cur, [key]: Object.fromEntries(vs.map((v) => [v.id, v.name])) })))
        .catch(() => {});
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cityKeys]);

  // Movie posters, from each city's stored movie list (read from our database, not the site).
  const [posters, setPosters] = useState<Record<string, Record<string, string>>>({});
  const movieCityKeys = useMemo(
    () => [...new Set(watches.map((w) => `${w.source}|${w.city_code}`))].sort().join(","),
    [watches],
  );
  useEffect(() => {
    for (const key of movieCityKeys ? movieCityKeys.split(",") : []) {
      if (posters[key]) continue;
      const [source, city] = key.split("|");
      api
        .movieList(source, city)
        .then((r) =>
          setPosters((cur) => ({
            ...cur,
            [key]: Object.fromEntries(r.movies.filter((m) => m.poster).map((m) => [m.id, m.poster as string])),
          })),
        )
        .catch(() => {});
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [movieCityKeys]);
  useEffect(() => {
    const t = setInterval(() => tick((n) => n + 1), 15000);
    return () => clearInterval(t);
  }, []);

  async function run(fn: () => Promise<Watch | void>) {
    const w = await fn();
    if (w) onChange(w);
  }

  return (
    <div className="posters">
      {watches.map((w, i) => {
        const title = w.movie_name || w.movie_query;
        const poster = w.movie_id ? posters[`${w.source}|${w.city_code}`]?.[w.movie_id] : undefined;
        const st: Status =
          w.active || w.completed || w.expired || isStrict(w) ? watchStatus(w) : { text: "Paused", tone: "wait" };
        return (
          <article key={w.id} className={`poster-card ${w.active || w.completed || w.expired ? "" : "paused"}`}>
            <div
              className={`poster ${POSTERS[i % POSTERS.length]}${poster ? " has-image" : ""}`}
              style={
                poster
                  ? {
                      // A dark fade top and bottom keeps the tag and city readable on any poster.
                      backgroundImage:
                        "linear-gradient(180deg, rgba(0,0,0,.45) 0%, rgba(0,0,0,0) 28%, rgba(0,0,0,0) 62%, rgba(0,0,0,.8) 100%)," +
                        ` url("${poster.replace(/"/g, "%22")}")`,
                    }
                  : undefined
              }
              role={poster ? "img" : undefined}
              aria-label={poster ? `${title} poster` : undefined}
            >
              <div className="poster-top">
                <span className={`chip-status tone-${st.tone}`}>{chipLabel(w, st)}</span>
              </div>
              {poster ? (
                <div />
              ) : (
                <div
                  className="poster-title"
                  style={{ ["--longest" as string]: Math.max(...title.split(/\s+/).map((x) => x.length)) }}
                >
                  <Slab align="left" as="h3">
                    {title}
                  </Slab>
                </div>
              )}
              <div className="poster-foot">
                <span className="poster-city">{w.city_name || w.city_code}</span>
                {!isStrict(w) && (
                  <span className="poster-formats">{w.formats.length ? w.formats.join(" / ") : "Any format"}</span>
                )}
              </div>
            </div>
            <p className="poster-name">
              {title}
              <span className="arrow" aria-hidden="true">→</span>
            </p>
            <p className={`poster-status tone-${st.tone}`}>{st.text}</p>
            {st.detail && <p className="poster-detail">{st.detail}</p>}
            {w.completed && <p className="poster-detail">Monitoring finished. No further automatic checks.</p>}
            <dl className="poster-facts">
              <div>
                <dt>{w.venue_ids.length > 1 ? "Theatres" : "Theatre"}</dt>
                <dd>
                  {w.venue_ids.length ? (
                    w.venue_ids.map((vid) => {
                      const scr = screensAt(w, vid);
                      return (
                        <span key={vid} className="fact-theatre">
                          {venueNames[`${w.source}|${w.city_code}`]?.[vid] ?? `Theatre ${vid}`}
                          {isStrict(w) && (
                            <small>{scr.length ? `Screen${scr.length === 1 ? "" : "s"}: ${scr.join(", ")}` : "Any screen"}</small>
                          )}
                        </span>
                      );
                    })
                  ) : (
                    "All theatres"
                  )}
                </dd>
              </div>
              <div>
                <dt>Date</dt>
                <dd>{watchDate(w)}</dd>
              </div>
              <div>
                <dt>Language</dt>
                <dd>{w.language || "Any language"}</dd>
              </div>
              {!isStrict(w) && w.formats.length > 0 && (
                <div>
                  <dt>Format</dt>
                  <dd>{w.formats.join(", ")}</dd>
                </div>
              )}
            </dl>
            <p className="poster-meta">
              {w.completed
                ? `Tickets opened ${fmtAgo(w.last_polled_at)}`
                : w.expired
                  ? `Last checked ${fmtAgo(w.last_polled_at)}`
                  : `Checked ${fmtAgo(w.last_polled_at)}`}
            </p>
            {w.last_error && st.tone === "error" && <p className="error small">{w.last_error}</p>}
            {/* History: while the date hasn't passed, the show times you can still book. */}
            {w.completed && bookable?.[w.id] && (
              <div className="history-book">
                {bookable[w.id].shows.length > 0 && (
                  <p className="opening-times">
                    {bookable[w.id].shows
                      .map((s) => new Date(s.time).toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" }))
                      .join("  ·  ")}
                  </p>
                )}
                {bookable[w.id].booking_url && (
                  <a className="btn-black small" href={bookable[w.id].booking_url!} target="_blank" rel="noreferrer">
                    Book
                  </a>
                )}
              </div>
            )}
            {/* Finished watches (History) are otherwise a record only: no other actions. */}
            {!w.completed && !w.expired && (
              <div className="text-actions">
                <button onClick={() => run(() => api.updateWatch(w.id, { active: !w.active }))}>
                  {w.active ? "Pause" : "Resume"}
                </button>
                <button
                  onClick={() => {
                    if (confirm(`Stop watching ${title}?`))
                      run(async () => {
                        await api.deleteWatch(w.id);
                        onDelete(w.id);
                      });
                  }}
                >
                  Delete
                </button>
              </div>
            )}
          </article>
        );
      })}
    </div>
  );
}

export const AddWatch = forwardRef<
  HTMLInputElement,
  { sources: Source[]; onCreated: (w: Watch) => void; watchLimit?: number | null; running?: number }
>(
  function AddWatch({ sources: allSources, onCreated, watchLimit = null, running = 0 }, movieRef) {
    const atLimit = watchLimit != null && running >= watchLimit;
    // The demo source is a developer tool: people only pick real ticketing sites.
    const sources = useMemo(() => allSources.filter((s) => s.name !== "fake"), [allSources]);
    const [source, setSource] = useState(sources[0]?.name ?? "district");
    const [cities, setCities] = useState<City[]>([]);
    const [city, setCity] = useState("");
    const [movie, setMovie] = useState<{ id: string; name: string } | null>(null);
    const [formats, setFormats] = useState<string[]>([]);
    const [customFormat, setCustomFormat] = useState("");
    const [language, setLanguage] = useState("");
    const [showDate, setShowDate] = useState("");
    const today = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
    const [venues, setVenues] = useState<Venue[]>([]);
    const [venuesLoading, setVenuesLoading] = useState(false);
    const [venuesError, setVenuesError] = useState<string | null>(null);
    const [venueIds, setVenueIds] = useState<string[]>([]);
    const [screens, setScreens] = useState<string[]>([]);
    const [options, setOptions] = useState<WatchOptions | null>(null);
    const [optionsLoading, setOptionsLoading] = useState(false);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
      if (!sources.find((s) => s.name === source) && sources[0]) setSource(sources[0].name);
    }, [sources, source]);

    useEffect(() => {
      setCities([]);
      api
        .cities(source)
        .then((c) => {
          setCities(c);
          // No default city: people type theirs ("Enter the city").
          setCity((cur) => (c.find((x) => x.code === cur) ? cur : ""));
        })
        .catch(() => setCities([]));
    }, [source]);

    useEffect(() => {
      if (!city) return;
      setMovie(null);
      setVenueIds([]);
      setVenues([]);
      setVenuesError(null);
      setVenuesLoading(true);
      let live = true;
      api
        .venues(source, city)
        .then((v) => live && setVenues(v))
        .catch((e: Error) => live && setVenuesError(e.message))
        .finally(() => live && setVenuesLoading(false));
      return () => {
        live = false;
      };
    }, [source, city]);


    const site = sources.find((s) => s.name === source);
    const label = site?.label ?? siteLabel(source);
    // Strict sites (District, BookMyShow): one movie, one date, one theatre, real screens.
    const strict = can(site, "strict_watch") || (!site?.capabilities && source === "district");

    // The real screens at the chosen theatres and the movie's language versions.
    const venueKey = venueIds.join(",");
    useEffect(() => {
      if (!strict || !city || (!movie && !venueIds.length)) {
        setOptions(null);
        return;
      }
      let live = true;
      let gotLive = false;
      setOptionsLoading(true);
      // 1. Instantly: the screens already stored in the database (no request to the site).
      api
        .watchOptions(source, city, movie?.id ?? "", venueIds, true)
        .then((o) => live && !gotLive && (o.screens.length || o.languages.length) && setOptions(o))
        .catch(() => {});
      // 2. In the background: the live read, which adds new screens and the movie's languages.
      api
        .watchOptions(source, city, movie?.id ?? "", venueIds)
        .then((o) => {
          gotLive = true;
          if (live) setOptions(o);
        })
        .catch(() => {}) // keep what the database showed
        .finally(() => live && setOptionsLoading(false));
      return () => {
        live = false;
      };
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [strict, source, city, movie?.id, venueKey]);
    useEffect(() => {
      // drop screens of theatres that were unticked
      setScreens((cur) => cur.filter((k) => venueIds.includes(k.split(":")[0])));
    }, [venueKey]); // eslint-disable-line react-hooks/exhaustive-deps
    const languageChoices = strict && options?.languages.length ? options.languages : LANGUAGES;

    const cityName = useMemo(() => cities.find((c) => c.code === city)?.name, [cities, city]);
    const toggle = <T,>(list: T[], v: T) => (list.includes(v) ? list.filter((x) => x !== v) : [...list, v]);

    async function submit(e: FormEvent) {
      e.preventDefault();
      setError(null);
      if (!city) return setError("Choose a city.");
      if (!movie) return setError("Pick a movie from the list, or paste its link from the ticketing site.");
      if (strict && !showDate) return setError("Choose the ticketing date.");
      if (strict && !venueIds.length) return setError("Choose at least one theatre.");
      if (strict && venueIds.length > STRICT_MAX_THEATRES)
        return setError("Choose one theatre. Add another watch for another theatre.");
      const body: NewWatch = {
        source,
        city_code: city,
        city_name: cityName,
        movie_query: movie.name,
        movie_id: movie.id,
        movie_name: movie.name,
        venue_ids: venueIds,
        // Strict watches pick real screens instead of format names.
        formats: strict ? [] : formats,
        language: language || undefined,
        screens: strict ? screens : [],
        // one fixed date: the backend's range is that single day
        date_from: showDate || undefined,
        date_to: showDate || undefined,
      };
      setSaving(true);
      try {
        onCreated(await api.createWatch(body));
        setMovie(null);
        setFormats([]);
        setVenueIds([]);
        setScreens([]);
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
            You can watch up to {watchLimit} movies at a time, and you already have {running}. Stop or delete one of
            your watches to add another.
          </p>
        )}
        <div className="field-row">
          {sources.length > 1 && (
            <label>
              Ticketing site
              <select value={source} onChange={(e) => setSource(e.target.value)}>
                {sources.map((s) => (
                  <option key={s.name} value={s.name}>
                    {s.label}
                  </option>
                ))}
              </select>
            </label>
          )}
          {cities.length ? (
            <CityPicker cities={cities} value={city} onChange={setCity} />
          ) : (
            <label>
              City
              <input value={city} onChange={(e) => setCity(e.target.value)} placeholder="Loading cities…" />
            </label>
          )}
        </div>
        {strict ? (
          <p className="hint source-note">
            Pick the movie, the ticketing date and your theatre on {label}, then optionally a language and the exact
            screens. Watching another theatre too? Add a second watch. Each watch shows one of two answers: Tickets
            Opened or Tickets Not Yet Released. We check about every 15 seconds.
          </p>
        ) : (
          <p className="hint source-note">
            Choose a movie and optionally narrow your alerts to a theatre, format, language, or date.
          </p>
        )}

        <MoviePicker source={source} city={city} value={movie} onPick={setMovie} inputRef={movieRef} />

        {!strict && <fieldset>
          <legend>Formats</legend>
          <div className="chips">
            {[...FORMAT_PRESETS, ...formats.filter((f) => !FORMAT_PRESETS.includes(f))].map((f) => (
              <button
                type="button"
                key={f}
                className={formats.includes(f) ? "chip on" : "chip"}
                aria-pressed={formats.includes(f)}
                onClick={() => setFormats(toggle(formats, f))}
              >
                {f}
              </button>
            ))}
            <input
              className="chip-input"
              value={customFormat}
              placeholder="Other"
              aria-label="Other format"
              onChange={(e) => setCustomFormat(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && customFormat.trim()) {
                  e.preventDefault();
                  setFormats([...formats, customFormat.trim()]);
                  setCustomFormat("");
                }
              }}
            />
          </div>
          <span className="hint">Leave all off to hear about every format.</span>
        </fieldset>}

        <div className="field-row">
          <label>
            Language
            <select value={language} onChange={(e) => setLanguage(e.target.value)}>
              <option value="">Any language</option>
              {[...languageChoices, ...(language && !languageChoices.includes(language) ? [language] : [])].map((l) => (
                <option key={l}>{l}</option>
              ))}
            </select>
            {strict && (
              <span className="hint">
                {optionsLoading
                  ? "Loading this movie's languages…"
                  : options?.languages.length
                    ? `Leave on Any language to hear about every version ${label} lists.`
                    : "Leave on Any language to hear about every version."}
              </span>
            )}
          </label>
          <label>
            {strict ? "Ticketing date (required)" : "Date"}
            <input type="date" value={showDate} min={today} required={strict}
              onChange={(e) => setShowDate(e.target.value)} />
            <span className="hint">
              {strict ? "The day you want tickets for." : "The day you want to watch. Leave empty for any date."}
            </span>
          </label>
        </div>

        <fieldset>
          <legend>{strict ? `Theatre in ${cityName ?? "this city"} (required)` : `Theatres in ${cityName ?? "this city"}`}</legend>
          {!city ? (
            <span className="hint">Enter the city to see its theatres.</span>
          ) : <TheatreList
            venues={venues}
            loading={venuesLoading}
            error={venuesError}
            selected={venueIds}
            onToggle={(id) => {
              setError(null);
              // Strict watches: one theatre per watch, so picking another one replaces it.
              if (strict) return setVenueIds(venueIds.includes(id) ? [] : [id]);
              setVenueIds(toggle(venueIds, id));
            }}
            sourceLabel={label}
            single={strict}
          />}
          {!venueIds.length && venues.length > 0 && (
            <span className="hint">
              {strict ? "Choose your theatre." : "Leave all unticked to watch every theatre."}
            </span>
          )}
        </fieldset>

        {strict && venueIds.length > 0 && (
          <fieldset>
            <legend>Screens</legend>
            {venueIds.map((vid) => {
              const list = (options?.screens ?? []).filter((s) => s.venue_id === vid);
              const vname = venues.find((v) => v.id === vid)?.name ?? vid;
              return (
                <div key={vid} className="screen-group">
                  {venueIds.length > 1 && <p className="screen-theatre">{vname}</p>}
                  {optionsLoading && !list.length ? (
                    <span className="hint">Loading screens…</span>
                  ) : list.length ? (
                    <div className="chips">
                      {list.map((s) => {
                        const k = `${vid}:${s.name}`;
                        const on = screens.includes(k);
                        return (
                          <button
                            type="button"
                            key={k}
                            className={on ? "chip on" : "chip"}
                            aria-pressed={on}
                            onClick={() => setScreens(toggle(screens, k))}
                          >
                            {s.name}
                            {s.label && <strong className="chip-label">{s.label}</strong>}
                            <em className="chip-sub">{s.formats.join(" / ")}</em>
                          </button>
                        );
                      })}
                    </div>
                  ) : (
                    <span className="hint">No screens recorded for this theatre yet. Any screen will count.</span>
                  )}
                </div>
              );
            })}
            <span className="hint">
              {optionsLoading && (options?.screens.length ?? 0) > 0 ? "Checking for new screens… " : ""}
              Leave all off to accept any screen at that theatre. Screens are remembered as we see them, so the list
              grows over time.
            </span>
          </fieldset>
        )}

        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <p className="hint">
          {strict
            ? "Monitoring stops once tickets open for your date at your theatre."
            : "Monitoring stops once bookings matching your choices are confirmed open."}
        </p>
        <button className="btn-black" disabled={saving || atLimit}>
          {saving ? "Adding…" : "Start watching"}
        </button>
      </form>
    );
  },
);
