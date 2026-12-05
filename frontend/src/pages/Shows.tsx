import { fmtAgo, fmtLongDate, fmtTime, ShowEvent } from "../api";
import { Slab } from "../components/Type";

const SOURCE_LABEL: Record<string, string> = { bookmyshow: "BookMyShow", fake: "Demo source", district: "District" };

export function ShowRows({ events, freshIds }: { events: ShowEvent[]; freshIds: Set<number> }) {
  if (!events.length) {
    return (
      <div className="rows-empty">
        <p>New shows land here the moment they go on sale, and in your inbox at the same time.</p>
        <p className="muted">The first check of each watch only notes what's already on sale, so this starts empty.</p>
      </div>
    );
  }
  return (
    <ol className="rows">
      {events.map((e) => {
        const opened = e.kind === "booking_opened";
        const when = e.show_datetime ?? (opened ? null : e.detected_at);
        return (
          <li key={e.id} className={`row ${freshIds.has(e.id) ? "fresh" : ""}`}>
            <p className="row-kind">
              {opened ? (e.confidence === "likely" ? "Unconfirmed theatre activity" : "Bookings open") : e.format}
            </p>
            <div className="row-main">
              <Slab as="h3">{e.movie_name}</Slab>
              <p className="row-line">
                {opened
                  ? e.confidence === "likely"
                    ? "This earlier notice did not confirm the movie. Check its watch for the latest booking status."
                    : `Tickets are on sale in ${e.city_code}${e.show_datetime ? " for this date" : ""}.`
                  : `${e.venue_name}${e.language ? `, ${e.language}` : ""}`}
              </p>
              <p className="row-source">
                {SOURCE_LABEL[e.source] ?? e.source}, found {fmtAgo(e.detected_at)}
                {e.booking_url && (
                  <>
                    {" "}
                    <a href={e.booking_url} target="_blank" rel="noreferrer">
                      {e.confidence === "likely" ? "Check listing" : "Book tickets"}
                    </a>
                  </>
                )}
              </p>
            </div>
            {when && (
              <p className="row-when">
                {fmtLongDate(when)}
                <br />
                {opened ? "" : fmtTime(when).replace(/\s/g, "").toLowerCase()}
              </p>
            )}
          </li>
        );
      })}
    </ol>
  );
}
