import { fmtAgo, Opening, OpeningShow, SeatRelease } from "../api";

/** "Tue, 16 Dec" */
const dayLabel = (iso: string | null) =>
  iso ? new Date(iso + "T00:00:00").toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" }) : "";
const timeLabel = (iso: string) => new Date(iso).toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" });

function ShowChip({ s, href }: { s: OpeningShow; href: string | null }) {
  const details = [s.screen, s.label, s.format, s.language].filter(Boolean).join(" · ");
  const busy = s.availability && /fast|almost|sold/i.test(s.availability) ? s.availability : null;
  const body = (
    <>
      <strong>{timeLabel(s.time)}</strong>
      <span>{details}</span>
      {busy && <em className={/sold/i.test(busy) ? "sold" : "fast"}>{busy}</em>}
    </>
  );
  return href ? (
    <a className="show-chip" href={href} target="_blank" rel="noreferrer">{body}</a>
  ) : (
    <span className="show-chip">{body}</span>
  );
}

function OpeningCard({ o, kind }: { o: Opening; kind: "mine" | "nearby" }) {
  return (
    <article className="opening-card">
      <div className="opening-head">
        <span className={`chip-status ${kind === "mine" ? "tone-open" : ""}`}>
          {kind === "mine" ? "Tickets Opened" : "Just opened"}
        </span>
        <span className="muted small">Found {fmtAgo(o.found_at)}</span>
      </div>
      <h3 className="seat-movie">{o.movie_name}</h3>
      <p className="opening-where">
        {o.venue_name ?? o.city}
        {o.day ? ` · ${dayLabel(o.day)}` : ""}
      </p>
      {o.shows.length > 0 ? (
        <div className="show-chips">
          {o.shows.map((s) => <ShowChip key={s.time + (s.screen ?? "")} s={s} href={o.booking_url} />)}
        </div>
      ) : (
        <p className="poster-detail">Show times will appear here once your theatre lists them.</p>
      )}
      {o.booking_url && (
        <div className="text-actions">
          <a className="btn-black small" href={o.booking_url} target="_blank" rel="noreferrer">Book on District</a>
        </div>
      )}
    </article>
  );
}

function SeatReleaseCard({ r }: { r: SeatRelease }) {
  const when = new Date(r.show_datetime);
  const show = `${when.toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" })}, ${timeLabel(r.show_datetime)}`;
  return (
    <article className="opening-card">
      <div className="opening-head">
        <span className="chip-status tone-open">Seats released</span>
        <span className="muted small">{r.released_at ? `Released ${fmtAgo(r.released_at)}` : ""}</span>
      </div>
      <h3 className="seat-movie">{r.movie_name}</h3>
      <p className="opening-where">
        {[r.venue_name, [r.screen, r.screen_label].filter(Boolean).join(" "), show].filter(Boolean).join(" · ")}
      </p>
      <div className="show-chips">
        {r.rows.map((x) => (
          <span key={x.area + (x.row ?? "")} className="show-chip">
            <strong>{x.row ? `Row ${x.row}` : x.area}</strong>
            <span>{x.free} of {x.total} free now</span>
            <span>{x.row ? x.area : `+${x.gained ?? "?"} seats opened · rows not known yet`}</span>
          </span>
        ))}
      </div>
      {r.counts_at && <p className="poster-detail">Seat counts as of {fmtAgo(r.counts_at)}. Released seats go fast.</p>}
      {r.booking_url && (
        <div className="text-actions">
          <a className="btn-black small" href={r.booking_url} target="_blank" rel="noreferrer">Pick your seats on District</a>
        </div>
      )}
    </article>
  );
}

/** The Openings tab: your openings (grouped, still bookable) and, for premium, other movies
 *  that just opened at the theatres and dates you watch. */
export function Openings({
  mine,
  nearby,
  seats,
  premium,
  onUpgrade,
}: {
  mine: Opening[];
  nearby: Opening[] | null;
  seats: SeatRelease[] | null;
  premium: boolean;
  onUpgrade: () => void;
}) {
  return (
    <div className="openings">
      <section>
        <h2 className="sub">Your openings</h2>
        {mine.length === 0 ? (
          <div className="rows-empty">
            <p>When tickets open for one of your watches, it shows up here with every show time you can still book.</p>
          </div>
        ) : (
          <div className="opening-cards">{mine.map((o) => <OpeningCard key={`m${o.id}`} o={o} kind="mine" />)}</div>
        )}
      </section>

      <section>
        <h2 className="sub">
          Seats released <span className="badge premium-badge">Premium</span>
        </h2>
        {!premium ? (
          <div className="premium-box">
            <p className="lead">
              Follow an exact show in Seat alerts and see here, live, when held-back rows open up, with how many
              seats are free right now.
            </p>
            <button className="btn-black" onClick={onUpgrade}>Unlock with Premium</button>
          </div>
        ) : !seats?.length ? (
          <div className="rows-empty">
            <p>No released seats right now. When held-back rows open for a show you follow in Seat alerts, they show up here.</p>
          </div>
        ) : (
          <div className="opening-cards">{seats.map((r) => <SeatReleaseCard key={r.id} r={r} />)}</div>
        )}
      </section>

      <section>
        <h2 className="sub">
          Just opened at your theatres <span className="badge premium-badge">Premium</span>
        </h2>
        {!premium ? (
          <div className="premium-box">
            <p className="lead">
              See other movies the moment they open at the theatres and dates you're watching, with their show times.
            </p>
            <button className="btn-black" onClick={onUpgrade}>Unlock with Premium</button>
          </div>
        ) : !nearby?.length ? (
          <div className="rows-empty">
            <p>Nothing new yet. When another movie opens at a theatre and date you're watching, it shows up here.</p>
          </div>
        ) : (
          <div className="opening-cards">
            {nearby.map((o) => <OpeningCard key={`n${o.movie_id}${o.venue_name}${o.day}`} o={o} kind="nearby" />)}
          </div>
        )}
      </section>
    </div>
  );
}
