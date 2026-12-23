import { useEffect, useRef, useState } from "react";

export type Watch = {
  id: number;
  source: string;
  city_code: string;
  city_name: string | null;
  movie_id: string | null;
  movie_query: string;
  movie_name: string | null;
  venue_ids: string[];
  formats: string[];
  language: string | null;
  /** "<theatre id>:<screen>", e.g. "1022274:AUDI 5". Empty = any screen. */
  screens: string[];
  date_from: string | null;
  date_to: string | null;
  poll_seconds: number | null;
  active: boolean;
  completed: boolean;
  /** Stopped because its date passed without tickets opening. */
  expired?: boolean;
  created_at: string;
  last_polled_at: string | null;
  last_movie_status: "bookable" | "open_at_theatre" | "likely_at_theatre" | "dates_open" | "not_open_yet" | "coming_soon" | "not_listed" | null;
  last_show_count: number | null;
  last_error: string | null;
  next_poll_at?: string | null;
  interval_seconds?: number;
  /** One movie, one date, one theatre: the card says Tickets Opened / Not Yet Released. */
  strict?: boolean;
};

/** Strict watch (every District watch, and BookMyShow watches made since it went strict). */
export const isStrict = (w: Watch) => w.strict ?? w.source === "district";

const SITE_LABELS: Record<string, string> = { district: "District", bookmyshow: "BookMyShow" };
/** "BookMyShow" for "bookmyshow". */
export const siteLabel = (source?: string | null) => SITE_LABELS[source ?? "district"] ?? source ?? "District";

/** Keep the open count consistent with the backend's completion rules. */
export function bookingsConfirmed(w: Watch): boolean {
  return w.last_movie_status === "bookable"
    || (w.last_movie_status === "open_at_theatre" && !w.formats.length && !w.language)
    || (w.last_movie_status === "dates_open" && !w.venue_ids.length && !w.formats.length && !w.language);
}

export type ShowEvent = {
  id: number;
  watch_id: number | null;
  kind: "booking_opened" | "new_show";
  source: string;
  city_code: string;
  movie_id: string | null;
  movie_name: string;
  venue_id: string | null;
  venue_name: string | null;
  show_datetime: string | null;
  format: string | null;
  language: string | null;
  booking_url: string | null;
  confidence?: "confirmed" | "likely" | null;
  detected_at: string;
};

export type Health = {
  source: string;
  last_ok_at: string | null;
  last_error: string | null;
  last_error_at: string | null;
  consecutive_failures: number;
  backoff_until: string | null;
  degraded: boolean;
};

export type Source = { name: string; label: string; capabilities?: string[]; health: Health | null };
/** Does this ticketing site offer a feature ("strict_watch", "screens", "theatre_day", "seat_alerts")? */
export const can = (s: Source | undefined, capability: string) => !!s?.capabilities?.includes(capability);
export type User = {
  id: number;
  email: string;
  name: string;
  premium?: boolean;
  premium_until?: string | null;
  created_at: string;
};
export type PremiumStatus = {
  premium: boolean;
  premium_until: string | null;
  granted: boolean;
  can_pay: boolean;
  price_inr: number;
  days: number;
};
export type PremiumOrder = {
  order_id: string;
  amount: number;
  currency: string;
  key_id: string;
  name: string;
  email: string;
  description: string;
};

/** Premium seat alerts: one exact show (movie + theatre + screen + time). */
/** free/total are null when the site lists no counts (BookMyShow): `availability` says "filling fast" etc. */
export type SeatClass = {
  code: string; label: string; free: number | null; total: number | null; price: number | null;
  availability?: string | null;
};
export type SeatShow = {
  session_id: string;
  show_datetime: string;
  screen: string | null;
  screen_label: string | null;
  format: string;
  language: string | null;
  classes: SeatClass[];
  free: number | null;
  total: number | null;
};
/** The Openings tab. */
export type OpeningShow = {
  time: string;
  screen: string | null;
  label: string | null;
  format: string;
  language: string | null;
  availability: string | null;
};
export type Opening = {
  id?: number;
  watch_id?: number | null;
  movie_id: string | null;
  movie_name: string;
  venue_name: string | null;
  city?: string | null;
  day: string | null;
  found_at: string;
  booking_url: string | null;
  shows: OpeningShow[];
  source?: string;
};
export type SeatRelease = {
  id: number;
  movie_name: string;
  venue_name: string;
  screen: string | null;
  screen_label: string | null;
  format: string;
  language: string | null;
  show_datetime: string;
  booking_url: string | null;
  released_at: string | null;
  counts_at: string | null;
  rows: {
    kind: "row" | "count";
    area: string;
    row: string | null; // null: seats opened in this class, rows not known (seat map unavailable)
    free: number;
    total: number;
    gained?: number | null;
    released_at: string | null;
  }[];
};
export type Feed = { premium: boolean; mine: Opening[]; nearby: Opening[] | null; seats: SeatRelease[] | null };
export type HeldRow = { area: string; row: string; free: number; total: number };
export type SeatWatch = {
  id: number;
  source?: string;
  city_code: string;
  city_name: string | null;
  movie_id: string;
  movie_name: string;
  venue_id: string;
  venue_name: string;
  session_id: string;
  show_datetime: string;
  screen: string | null;
  screen_label: string | null;
  format: string;
  language: string | null;
  booking_url: string | null;
  seat_classes: string[];
  active: boolean;
  status: "watching" | "show_gone" | "ended" | "stopped";
  held_rows: HeldRow[];
  alerted_rows: string[];
  /** The show's seat map has been read at least once (else only seat counts are watched). */
  map_read?: boolean;
  released_rows?: { kind?: "row" | "count"; area: string; area_label?: string; row?: string; gained?: number }[];
  last_checked_at: string | null;
  last_error: string | null;
};
export type NewSeatWatch = {
  source?: string;
  city_code: string;
  city_name?: string;
  movie_id: string;
  venue_id: string;
  day: string;
  session_id: string;
  seat_classes: string[];
};
export type City = { code: string; name: string; popular?: boolean };
export type Movie = {
  id: string;
  name: string;
  status: string; // bookable / coming_soon / listed
  url: string | null;
  languages?: string[];
  release_date?: string | null;
  censor?: string | null;
  /** Portrait poster image from the ticketing site, if it has one. */
  poster?: string | null;
};
export type MovieList = { updated_at: string; movies: Movie[] };
export type Venue = { id: string; name: string; details?: string | null; url?: string | null };
export type NotificationLog = {
  id: number;
  kind: string;
  subject: string;
  status: "sent" | "failed" | "skipped";
  error: string | null;
  sent_at: string;
};
/** Urgent phone alarms through the free ntfy app: the account's private topic. */
export type PhoneAlarm = {
  set_up: boolean; enabled: boolean; topic: string | null; server: string; link: string | null;
  /** Phone alarms are a premium feature. */
  premium?: boolean;
};

export type AppSettings = {
  email_configured: boolean;
  email_provider: string;
  alert_email_to: string | null;
  poll_seconds: number;
  poll_min_seconds: number;
  source_min_interval_seconds: number;
  scheduler_enabled: boolean;
  /** Watches this account may run at once; null = no limit. */
  watch_limit?: number | null;
  /** Shows this account may follow for seat alerts at once; null = no limit. */
  seat_watch_limit?: number | null;
};

export type NewWatch = {
  source: string;
  city_code: string;
  city_name?: string;
  movie_query: string;
  movie_id?: string;
  movie_name?: string;
  venue_ids: string[];
  formats: string[];
  language?: string;
  screens?: string[];
  date_from?: string;
  date_to?: string;
};

/** A screen remembered at a theatre; last_seen = when it last had a show listed. */
export type Screen = {
  venue_id: string;
  name: string;
  /** Premium name the site gives the screen, e.g. "BIGPIX". */
  label?: string | null;
  formats: string[];
  last_seen?: string;
};
/** complete: every theatre was read in full recently (false = a live read may add screens). */
export type WatchOptions = { languages: string[]; screens: Screen[]; complete?: boolean };

let onUnauthorized: () => void = () => {};
/** Called whenever the backend says the session is gone (expired or signed out elsewhere). */
export function setUnauthorizedHandler(fn: () => void) {
  onUnauthorized = fn;
}

/** An error answer from the backend; status tells "signed out" (401) from "not up yet" (502...). */
export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api${path}`, {
    credentials: "same-origin",
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
  });
  if (res.status === 401 && !path.startsWith("/auth/")) onUnauthorized();
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (typeof body?.detail === "string") detail = body.detail;
      else if (Array.isArray(body?.detail))
        detail = body.detail
          .map((d: { msg?: string; loc?: string[] }) =>
            `${d.loc?.[d.loc.length - 1] ?? ""}: ${(d.msg ?? "").replace(/^Value error, /, "")}`,
          )
          .join(" ");
    } catch {
      /* not json */
    }
    throw new ApiError(detail, res.status);
  }
  return res.status === 204 ? (undefined as T) : res.json();
}

const q = (o: Record<string, string>) => new URLSearchParams(o).toString();

export const api = {
  me: (signal?: AbortSignal) => req<User>("/auth/me", { signal }),
  register: (name: string, email: string, password: string) =>
    req<User>("/auth/register", { method: "POST", body: JSON.stringify({ name, email, password }) }),
  login: (email: string, password: string) =>
    req<User>("/auth/login", { method: "POST", body: JSON.stringify({ email, password }) }),
  logout: () => req<void>("/auth/logout", { method: "POST" }),
  forgot: (email: string) =>
    req<{ message: string }>("/auth/forgot", { method: "POST", body: JSON.stringify({ email }) }),
  reset: (token: string, password: string) =>
    req<User>("/auth/reset", { method: "POST", body: JSON.stringify({ token, password }) }),
  watches: () => req<Watch[]>("/watches"),
  createWatch: (w: NewWatch) => req<Watch>("/watches", { method: "POST", body: JSON.stringify(w) }),
  updateWatch: (id: number, patch: Partial<Watch>) =>
    req<Watch>(`/watches/${id}`, { method: "PATCH", body: JSON.stringify(patch) }),
  deleteWatch: (id: number) => req<void>(`/watches/${id}`, { method: "DELETE" }),
  events: () => req<ShowEvent[]>("/events?limit=200"),
  sources: () => req<Source[]>("/sources"),
  cities: (source: string) => req<City[]>(`/sources/${source}/cities`),
  movies: (source: string, city: string, query: string) =>
    req<Movie[]>(`/sources/${source}/movies?${q({ city, q: query })}`),
  movieList: (source: string, city: string, refresh = false) =>
    req<MovieList>(`/sources/${source}/movie-list?${q({ city, ...(refresh ? { refresh: "true" } : {}) })}`),
  venues: (source: string, city: string) => req<Venue[]>(`/sources/${source}/venues?${q({ city })}`),
  /** storedOnly: answer from the database only (instant), no request to the ticketing site. */
  watchOptions: (source: string, city: string, movie: string, venues: string[], storedOnly = false) =>
    req<WatchOptions>(`/sources/${source}/watch-options?${q({
      city, movie, venues: venues.join(","), ...(storedOnly ? { stored_only: "true" } : {}) })}`),
  settings: () => req<AppSettings>("/settings"),
  notifications: () => req<NotificationLog[]>("/notifications?limit=20"),
  feed: () => req<Feed>("/feed"),
  phoneAlarm: () => req<PhoneAlarm>("/phone-alarm"),
  setUpPhoneAlarm: () => req<PhoneAlarm>("/phone-alarm", { method: "POST" }),
  phoneAlarmOff: () => req<PhoneAlarm>("/phone-alarm/off", { method: "POST" }),
  newPhoneAlarmTopic: () => req<PhoneAlarm>("/phone-alarm/new-topic", { method: "POST" }),
  testPhoneAlarm: () => req<{ sent: boolean }>("/phone-alarm/test", { method: "POST" }),
  premium: () => req<PremiumStatus>("/premium"),
  premiumOrder: () => req<PremiumOrder>("/premium/order", { method: "POST" }),
  verifyPremium: (b: { razorpay_order_id: string; razorpay_payment_id: string; razorpay_signature: string }) =>
    req<PremiumStatus>("/premium/verify", { method: "POST", body: JSON.stringify(b) }),
  seatShows: (movie: string, venue: string, day: string, source = "district", city = "") =>
    req<SeatShow[]>(`/seat-shows?${q({ movie, venue, day, source, city })}`),
  seatWatches: () => req<SeatWatch[]>("/seat-watches"),
  createSeatWatch: (w: NewSeatWatch) =>
    req<SeatWatch>("/seat-watches", { method: "POST", body: JSON.stringify(w) }),
  stopSeatWatch: (id: number) => req<SeatWatch>(`/seat-watches/${id}/stop`, { method: "POST" }),
  deleteSeatWatch: (id: number) => req<void>(`/seat-watches/${id}`, { method: "DELETE" }),
};

type StreamHandlers = {
  opening?: (d: unknown) => void;
  seat_watch?: (w: SeatWatch) => void;
  show_event?: (e: ShowEvent) => void;
  watch?: (w: Watch) => void;
  source_health?: (h: Health) => void;
  notification?: (n: NotificationLog) => void;
};

/** Subscribes to the backend's Server-Sent Events stream. Returns whether it is connected. */
export function useEventStream(handlers: StreamHandlers): boolean {
  const ref = useRef(handlers);
  ref.current = handlers;
  const [connected, setConnected] = useState(false);

  useEffect(() => {
    const es = new EventSource("/api/events/stream");
    es.onopen = () => setConnected(true);
    es.onerror = () => setConnected(false);
    const on = (name: keyof StreamHandlers) =>
      es.addEventListener(name, (msg) => {
        const fn = ref.current[name] as ((d: unknown) => void) | undefined;
        fn?.(JSON.parse((msg as MessageEvent).data));
      });
    on("show_event");
    on("watch");
    on("source_health");
    on("notification");
    on("seat_watch");
    on("opening");
    return () => es.close();
  }, []);

  return connected;
}

// ---- formatting (all times from the backend are IST wall-clock, without offset)

const d = (iso: string) => new Date(iso.length === 19 ? iso : iso.slice(0, 19));

export function fmtTime(iso: string) {
  return d(iso).toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit", hour12: true });
}

export function fmtLongDate(iso: string) {
  return d(iso).toLocaleDateString("en-IN", { month: "long", day: "numeric", year: "numeric" });
}

export function fmtDay(iso: string) {
  return d(iso).toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" });
}

/** For a time that should be in the future ("next check"): never "… ago". */
export function fmtNext(iso: string | null) {
  const s = fmtAgo(iso);
  return s.startsWith("in ") ? s : "any moment";
}

export function fmtAgo(iso: string | null) {
  if (!iso) return "never";
  const istNow = new Date(new Date().toLocaleString("en-US", { timeZone: "Asia/Kolkata" }));
  const s = Math.round((istNow.getTime() - d(iso).getTime()) / 1000);
  if (s < 0) {
    const f = -s;
    return f < 60 ? `in ${f}s` : `in ${Math.round(f / 60)} min`;
  }
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return fmtDay(iso);
}
