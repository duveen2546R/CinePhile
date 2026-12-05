import { FormEvent, forwardRef, useEffect, useMemo, useState } from "react";
import { api, City, fmtAgo, NewWatch, Source, Venue, Watch } from "../api";
import { CityPicker, MoviePicker, TheatreList } from "../components/Pickers";
import { Slab } from "../components/Type";

const FORMAT_PRESETS = ["IMAX", "4DX", "Dolby", "ScreenX", "MX4D", "3D", "2D"];
const LANGUAGES = ["English", "Hindi", "Tamil", "Telugu", "Malayalam", "Kannada", "Marathi", "Bengali"];
const POSTERS = ["sky", "cream", "red", "paper"] as const;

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

/** What the card says. Always about this watch's own dates and theatres, never the whole city. */
type Status = { text: string; detail?: string; tone: "open" | "maybe" | "wait" | "error" };

/** Short headline plus one quiet detail line, always about this watch's own date and theatres. */
function watchStatus(w: Watch): Status {
  const range = dateRange(w);
  const forDates = !range ? "" : /^(from|until) /.test(range) ? ` ${range}` : ` for ${range}`;
  const city = w.city_name || w.city_code;
  const narrowed = w.venue_ids.length > 0 || w.formats.length > 0 || !!w.language;
  const n = w.last_show_count ?? 0;
  switch (w.last_movie_status) {
    case "bookable":
      return { text: `Booking open${forDates}`, detail: `${n} matching show${n === 1 ? "" : "s"}`, tone: "open" };
    case "open_at_theatre":
      return { text: `Booking open${forDates}`, detail: "At your theatre. Show times aren't listed yet.", tone: "open" };
    case "likely_at_theatre":
      return {
        text: `Probably open${forDates}`,
        detail: "Your theatre opened this date, but District doesn't say for which movie yet.",
        tone: "maybe",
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
        : { text: "First check in progress", tone: "wait" };
  }
}


export function Posters({
  watches,
  onChange,
  onDelete,
}: {
  watches: Watch[];
  onChange: (w: Watch) => void;
  onDelete: (id: number) => void;
}) {
  const [busy, setBusy] = useState<number | null>(null);
  const [, tick] = useState(0);
  useEffect(() => {
    const t = setInterval(() => tick((n) => n + 1), 15000);
    return () => clearInterval(t);
  }, []);

  async function run(id: number, fn: () => Promise<Watch | void>) {
    setBusy(id);
    try {
      const w = await fn();
      if (w) onChange(w);
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="posters">
      {watches.map((w, i) => {
        const title = w.movie_name || w.movie_query;
        const st: Status = w.active || w.completed ? watchStatus(w) : { text: "Paused", tone: "wait" };
        return (
          <article key={w.id} className={`poster-card ${w.active || w.completed ? "" : "paused"}`}>
            <div className={`poster ${POSTERS[i % POSTERS.length]}`}>
              <span className="poster-city">{w.city_name || w.city_code}</span>
              <div
                className="poster-title"
                style={{ ["--longest" as string]: Math.max(...title.split(/\s+/).map((x) => x.length)) }}
              >
                <Slab align="left" as="h3">
                  {title}
                </Slab>
              </div>
              <span className="poster-formats">{w.formats.length ? w.formats.join(" / ") : "Any format"}</span>
            </div>
            <p className={`poster-status tone-${st.tone}`}>{st.text}</p>
            {st.detail && <p className="poster-detail">{st.detail}</p>}
            {w.completed && <p className="poster-detail">Monitoring finished. No further automatic checks.</p>}
            <p className="poster-meta">
              {[
                w.language || "Any language",
                w.venue_ids.length ? `${w.venue_ids.length} theatre${w.venue_ids.length === 1 ? "" : "s"}` : "All theatres",
                dateRange(w) || "Any date",
              ].join(", ")}
              <br />
              Checked {fmtAgo(w.last_polled_at)}
            </p>
            {w.last_error && st.tone === "error" && <p className="error small">{w.last_error}</p>}
            <div className="text-actions">
              {!w.completed && <button
                disabled={busy === w.id}
                onClick={() =>
                  run(w.id, async () => {
                    await api.pollNow(w.id);
                    return (await api.watches()).find((x) => x.id === w.id);
                  })
                }
              >
                {busy === w.id ? "Checking…" : "Check now"}
              </button>}
              <button onClick={() => run(w.id, () => api.updateWatch(w.id, { active: !w.active }))}>
                {w.completed ? "Watch again" : w.active ? "Pause" : "Resume"}
              </button>
              <button
                onClick={() => {
                  if (confirm(`Stop watching ${title}?`))
                    run(w.id, async () => {
                      await api.deleteWatch(w.id);
                      onDelete(w.id);
                    });
                }}
              >
                Delete
              </button>
            </div>
          </article>
        );
      })}
    </div>
  );
}

export const AddWatch = forwardRef<HTMLInputElement, { sources: Source[]; onCreated: (w: Watch) => void }>(
  function AddWatch({ sources, onCreated }, movieRef) {
    const [source, setSource] = useState(sources[0]?.name ?? "bookmyshow");
    const [cities, setCities] = useState<City[]>([]);
    const [citiesSource, setCitiesSource] = useState("");
    const [city, setCity] = useState("");
    const readyCity = citiesSource === source ? city : "";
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
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
      if (!sources.find((s) => s.name === source) && sources[0]) setSource(sources[0].name);
    }, [sources, source]);

    useEffect(() => {
      let live = true;
      setCities([]);
      setCitiesSource("");
      setCity("");
      setMovie(null);
      api
        .cities(source)
        .then((c) => {
          if (!live) return;
          setCities(c);
          setCitiesSource(source);
          setCity((cur) => (c.find((x) => x.code === cur) ? cur : (c[0]?.code ?? "")));
        })
        .catch(() => live && setCities([]));
      return () => { live = false; };
    }, [source]);

    useEffect(() => {
      if (!readyCity) return;
      setMovie(null);
      setVenueIds([]);
      setVenues([]);
      setVenuesError(null);
      setVenuesLoading(true);
      let live = true;
      api
        .venues(source, readyCity)
        .then((v) => live && setVenues(v))
        .catch((e: Error) => live && setVenuesError(e.message))
        .finally(() => live && setVenuesLoading(false));
      return () => {
        live = false;
      };
    }, [source, readyCity]);


    const cityName = useMemo(() => cities.find((c) => c.code === city)?.name, [cities, city]);
    const toggle = <T,>(list: T[], v: T) => (list.includes(v) ? list.filter((x) => x !== v) : [...list, v]);

    async function submit(e: FormEvent) {
      e.preventDefault();
      setError(null);
      if (!readyCity) return setError("Choose a city.");
      if (!movie) return setError("Pick a movie from the list, or paste its link from the ticketing site.");
      const body: NewWatch = {
        source,
        city_code: readyCity,
        city_name: cityName,
        movie_query: movie.name,
        movie_id: movie.id,
        movie_name: movie.name,
        venue_ids: venueIds,
        formats,
        language: language || undefined,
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
      } catch (err) {
        setError((err as Error).message);
      } finally {
        setSaving(false);
      }
    }

    return (
      <form className="add-form" onSubmit={submit}>
        <div className="field-row">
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
          {cities.length ? (
            <CityPicker cities={cities} value={city} onChange={setCity} />
          ) : (
            <label>
              City
              <input value={city} onChange={(e) => setCity(e.target.value)} placeholder="Loading cities…" />
            </label>
          )}
        </div>
        {source === "district" && (
          <p className="hint source-note">
            District alerts cover bookings opening and new shows on the first open date, in the city's main
            language. That's all District's public pages show.
          </p>
        )}
        {source === "bookmyshow" && (
          <p className="hint source-note">
            BookMyShow checks available dates and language versions. Choose a movie and optionally narrow your
            alerts to a theatre, format, language, or date. If this server is blocked by BookMyShow, alerts
            cannot run until its connection is restored.
          </p>
        )}

        <MoviePicker source={source} city={readyCity} value={movie} onPick={setMovie} inputRef={movieRef} />

        <fieldset>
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
        </fieldset>

        <div className="field-row">
          <label>
            Language
            <select value={language} onChange={(e) => setLanguage(e.target.value)}>
              <option value="">Any</option>
              {LANGUAGES.map((l) => (
                <option key={l}>{l}</option>
              ))}
            </select>
          </label>
          <label>
            Date
            <input type="date" value={showDate} min={today} onChange={(e) => setShowDate(e.target.value)} />
            <span className="hint">The day you want to watch. Leave empty for any date.</span>
          </label>
        </div>

        <fieldset>
          <legend>Theatres in {cityName ?? "this city"}</legend>
          <TheatreList
            venues={venues}
            loading={venuesLoading}
            error={venuesError}
            selected={venueIds}
            onToggle={(id) => setVenueIds(toggle(venueIds, id))}
            sourceLabel={sources.find((s) => s.name === source)?.label}
          />
          {!venueIds.length && venues.length > 0 && <span className="hint">Leave all unticked to watch every theatre.</span>}
        </fieldset>

        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <p className="hint">Monitoring stops once bookings matching your choices are confirmed open.</p>
        <button className="btn-black" disabled={saving}>
          {saving ? "Adding…" : "Start watching"}
        </button>
      </form>
    );
  },
);
