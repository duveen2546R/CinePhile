import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { api, City, fmtAgo, Movie, Venue } from "../api";

/** Type-to-search city picker. Shows popular cities until you type. */
export function CityPicker({
  cities,
  value,
  onChange,
  label = "City",
}: {
  cities: City[];
  value: string;
  onChange: (code: string) => void;
  label?: string;
}) {
  const [query, setQuery] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const listId = useId();
  const activeOptionRef = useRef<HTMLLIElement | null>(null);
  const selected = cities.find((c) => c.code === value);

  const matches = useMemo(() => {
    const q = (query ?? "").trim().toLowerCase();
    if (!q) return cities.filter((c) => c.popular);
    const starts = cities.filter((c) => c.name.toLowerCase().startsWith(q));
    const contains = cities.filter((c) => !c.name.toLowerCase().startsWith(q) && c.name.toLowerCase().includes(q));
    return [...starts, ...contains];
  }, [cities, query]);
  const activeIndex = Math.min(active, Math.max(0, matches.length - 1));

  useEffect(() => {
    if (open) activeOptionRef.current?.scrollIntoView({ block: "nearest" });
  }, [activeIndex, open, matches]);

  const pick = (c: City) => {
    onChange(c.code);
    setQuery(null);
    setOpen(false);
  };

  return (
    <label className="picker">
      {label}
      <input
        role="combobox"
        aria-expanded={open}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={open && matches.length ? `${listId}-${activeIndex}` : undefined}
        value={query ?? selected?.name ?? ""}
        placeholder={cities.length ? "Enter the city" : "Loading cities…"}
        onFocus={(e) => {
          setOpen(true);
          setActive(0);
          e.currentTarget.select();
        }}
        onBlur={() => {
          // A typed city counts without clicking it: an exact name, or the only match.
          const q = (query ?? "").trim().toLowerCase();
          if (q) {
            const exact = cities.find((c) => c.name.toLowerCase() === q || c.code.toLowerCase() === q);
            const only = matches.length === 1 ? matches[0] : undefined;
            if (exact ?? only) pick((exact ?? only)!);
          }
          setTimeout(() => setOpen(false), 150);
        }}
        onChange={(e) => {
          setQuery(e.target.value);
          setOpen(true);
          setActive(0);
        }}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown") {
            e.preventDefault();
            setOpen(true);
            setActive(Math.min(activeIndex + 1, Math.max(0, matches.length - 1)));
          } else if (e.key === "ArrowUp") {
            e.preventDefault();
            setOpen(true);
            setActive(Math.max(activeIndex - 1, 0));
          } else if (e.key === "Enter" && matches[activeIndex] && (open || query)) {
            e.preventDefault();
            pick(matches[activeIndex]);
          } else if (e.key === "Escape") {
            setQuery(null);
            setOpen(false);
          }
        }}
      />
      {open && matches.length > 0 && (
        <ul className="results" role="listbox" id={listId}>
          {!query?.trim() && <li className="results-head" role="presentation">Popular cities</li>}
          {matches.map((c, i) => (
            <li key={c.code} id={`${listId}-${i}`} role="option" aria-selected={i === activeIndex}
                ref={i === activeIndex ? activeOptionRef : undefined}>
              <button
                type="button"
                tabIndex={-1}
                className={i === activeIndex ? "active" : ""}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => pick(c)}
              >
                <span>{c.name}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {open && query && matches.length === 0 && <span className="hint">No city matches "{query}".</span>}
      {!open && query?.trim() && !selected && (
        <span className="hint warn">Pick your city from the list.</span>
      )}
    </label>
  );
}

/** Searchable list of theatres. With `selected`/`onToggle` it becomes a multi-select. */
export function TheatreList({
  venues,
  loading,
  error,
  selected,
  onToggle,
  sourceLabel,
  single = false,
}: {
  venues: Venue[];
  loading?: boolean;
  error?: string | null;
  selected?: string[];
  onToggle?: (id: string) => void;
  sourceLabel?: string;
  /** One theatre only: radio buttons instead of checkboxes. */
  single?: boolean;
}) {
  const [q, setQ] = useState("");
  const group = useId();
  const shown = useMemo(() => {
    const s = q.trim().toLowerCase();
    return s ? venues.filter((v) => `${v.name} ${v.details ?? ""}`.toLowerCase().includes(s)) : venues;
  }, [venues, q]);

  if (loading) return <p className="hint">Loading theatres…</p>;
  if (error) return <p className="hint warn">Couldn't load theatres: {error}</p>;
  if (!venues.length) return <p className="hint">No theatres listed for this city{sourceLabel ? ` on ${sourceLabel}` : ""}.</p>;

  return (
    <div className="theatres">
      {venues.length > 6 && (
        <input
          className="theatre-search"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder={`Search ${venues.length} theatres`}
          aria-label="Search theatres"
        />
      )}
      <ul className={onToggle ? "theatre-list pick" : "theatre-list"}>
        {shown.map((v) => (
          <li key={v.id}>
            {onToggle ? (
              <label className="check">
                <input
                  type={single ? "radio" : "checkbox"}
                  name={single ? group : undefined}
                  checked={selected?.includes(v.id) ?? false}
                  onChange={() => onToggle(v.id)}
                />
                <span>
                  <span className="t-name">{v.name}</span>
                  {v.details && <span className="t-details">{v.details}</span>}
                </span>
              </label>
            ) : (
              <>
                <span className="t-name">{v.name}</span>
                {v.details && <span className="t-details">{v.details}</span>}
                {v.url && (
                  <a className="t-link" href={v.url} target="_blank" rel="noreferrer">
                    Showtimes{sourceLabel ? ` on ${sourceLabel}` : ""}
                  </a>
                )}
              </>
            )}
          </li>
        ))}
      </ul>
      {q && shown.length === 0 && <p className="hint">No theatre matches "{q}".</p>}
      {onToggle && selected && selected.length > 0 && (
        <p className="hint">
          {single
            ? `${venues.find((v) => v.id === selected[0])?.name ?? "1 theatre"} selected. Only its shows will alert you.`
            : `${selected.length} selected. Only shows at these theatres will alert you.`}
        </p>
      )}
    </div>
  );
}

const REFRESH_MS = 10 * 60 * 1000;

function releaseLabel(m: Movie) {
  if (!m.release_date) return "";
  const d = new Date(m.release_date + "T00:00:00");
  return d.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
}

function movieTag(m: Movie, today: string) {
  if (m.status === "coming_soon") return m.release_date ? `Coming ${releaseLabel(m)}` : "Coming soon";
  if (m.release_date && m.release_date > today) return `Advance booking, releases ${releaseLabel(m)}`;
  return "In theatres";
}

/** Dropdown of every movie the site lists for the city, with type-to-filter. Refreshes itself. */
export function MoviePicker({
  source,
  city,
  value,
  onPick,
  inputRef,
}: {
  source: string;
  city: string;
  value: { id: string; name: string } | null;
  onPick: (m: { id: string; name: string } | null) => void;
  inputRef?: React.Ref<HTMLInputElement>;
}) {
  const [movies, setMovies] = useState<Movie[]>([]);
  const [updatedAt, setUpdatedAt] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const [tick, setTick] = useState(0);
  const listId = useId();
  const inputId = useId();
  const innerRef = useRef<HTMLInputElement | null>(null);
  const today = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });

  const load = useCallback(
    (refresh: boolean) => {
      if (!city) return;
      setLoading(true);
      setError(null);
      api
        .movieList(source, city, refresh)
        .then((r) => {
          setMovies(r.movies);
          setUpdatedAt(r.updated_at);
        })
        .catch((e: Error) => {
          setMovies([]);
          setError(e.message);
        })
        .finally(() => setLoading(false));
    },
    [source, city],
  );

  // Load on city/site change, then every 10 minutes and whenever the tab comes back into view.
  useEffect(() => {
    setMovies([]);
    load(false);
    const t = setInterval(() => load(false), REFRESH_MS);
    const onVisible = () => document.visibilityState === "visible" && load(false);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      clearInterval(t);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [load]);

  useEffect(() => {
    const t = setInterval(() => setTick((n) => n + 1), 30000);
    return () => clearInterval(t);
  }, []);

  const matches = useMemo(() => {
    const q = (query ?? "").trim().toLowerCase();
    const list = q
      ? movies.filter((m) => m.name.toLowerCase().includes(q) || (m.languages ?? []).some((l) => l.toLowerCase().startsWith(q)))
      : movies;
    return list.slice(0, 300);
  }, [movies, query]);

  const pick = (m: Movie) => {
    onPick({ id: m.id, name: m.name });
    setQuery(null);
    setOpen(false);
  };

  const onType = (text: string) => {
    const pasted = parseMovieLink(text.trim());
    if (pasted) {
      onPick(pasted);
      setQuery(null);
      setOpen(false);
      return;
    }
    onPick(null);
    setQuery(text);
    setOpen(true);
    setActive(0);
  };

  const groups: { label: string; items: Movie[] }[] = [
    { label: "In theatres and advance booking", items: matches.filter((m) => m.status !== "coming_soon") },
    { label: "Coming soon", items: matches.filter((m) => m.status === "coming_soon") },
  ].filter((g) => g.items.length);
  const flat = groups.flatMap((g) => g.items);
  void tick;

  return (
    <div className="picker movie-field">
      <label htmlFor={inputId}>Movie</label>
      <div className="picker-row">
        <input
          id={inputId}
          ref={(el) => {
            innerRef.current = el;
            if (typeof inputRef === "function") inputRef(el);
            else if (inputRef) (inputRef as React.MutableRefObject<HTMLInputElement | null>).current = el;
          }}
          role="combobox"
          aria-expanded={open}
          aria-controls={listId}
          aria-autocomplete="list"
          value={query ?? value?.name ?? ""}
          disabled={!city}
          placeholder={
            !city
              ? "Pick a city above first"
              : loading && !movies.length
                ? "Loading movies…"
                : `Pick from ${movies.length} movies, or type to search`
          }
          onFocus={(e) => {
            setOpen(true);
            e.currentTarget.select();
          }}
          onBlur={() => setTimeout(() => setOpen(false), 150)}
          onChange={(e) => onType(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "ArrowDown") {
              e.preventDefault();
              setOpen(true);
              setActive((a) => Math.min(a + 1, flat.length - 1));
            } else if (e.key === "ArrowUp") {
              e.preventDefault();
              setActive((a) => Math.max(a - 1, 0));
            } else if (e.key === "Enter" && open && flat[active]) {
              e.preventDefault();
              pick(flat[active]);
            } else if (e.key === "Escape") {
              setQuery(null);
              setOpen(false);
            }
          }}
        />
        <button
          type="button"
          className="picker-toggle"
          aria-label={open ? "Close movie list" : "Show all movies"}
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => {
            if (open) return setOpen(false);
            setOpen(true);
            innerRef.current?.focus();
          }}
        >
          {open ? "▲" : "▼"}
        </button>
      </div>
      {open && flat.length > 0 && (
        <ul className="results" role="listbox" id={listId}>
          {groups.map((g) => (
            <li key={g.label} className="results-group">
              <span className="results-head">{g.label}</span>
              <ul>
                {g.items.map((m) => {
                  const i = flat.indexOf(m);
                  return (
                    <li key={m.id} role="option" aria-selected={i === active}>
                      <button
                        type="button"
                        className={i === active ? "active" : ""}
                        onMouseDown={(e) => e.preventDefault()}
                        onClick={() => pick(m)}
                      >
                        <span>
                          {m.name}
                          {m.languages && m.languages.length > 0 && <em> {m.languages.slice(0, 3).join(", ")}{m.languages.length > 3 ? " +" : ""}</em>}
                        </span>
                        <small>{movieTag(m, today)}</small>
                      </button>
                    </li>
                  );
                })}
              </ul>
            </li>
          ))}
        </ul>
      )}
      {open && query && !flat.length && !loading && (
        <span className="hint">No movie matches "{query}". You can also paste the movie's link.</span>
      )}
      {error ? (
        <span className="hint warn">Couldn't load movies: {error}. Paste the movie's link instead.</span>
      ) : (
        <span className="hint">
          {value ? `Watching ${value.name} (${value.id}). ` : ""}
          {updatedAt ? `List updated ${fmtAgo(updatedAt)}, refreshed every 12 hours. ` : ""}
          {!loading && (
            <button type="button" className="inline-link" onClick={() => load(true)}>
              Refresh now
            </button>
          )}
          {loading && "Refreshing…"}
        </span>
      )}
    </div>
  );
}

const titleCase = (slug: string) => slug.replace(/-/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

/** A pasted movie link from District (…-movie-tickets(-in-city)-MV123) or BookMyShow (…/ET00439706). */
export function parseMovieLink(text: string): { id: string; name: string } | null {
  const district = text.match(/\/movies\/([a-z0-9-]+?)-movie-tickets(?:-in-[a-z0-9-]+)?-(MV\d+)/i);
  if (district) return { id: district[2].toUpperCase(), name: titleCase(district[1]) };
  const bms = text.match(/\/movies\/[a-z0-9-]+\/([a-z0-9-]+)\/(ET\d{8})/i);
  if (bms) return { id: bms[2].toUpperCase(), name: titleCase(bms[1]) };
  const code = text.match(/^((?:ET\d{8})|(?:MV\d+))$/i);
  return code ? { id: code[1].toUpperCase(), name: code[1].toUpperCase() } : null;
}
