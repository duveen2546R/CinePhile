import { useEffect, useState } from "react";
import { api, City, Source, Venue } from "../api";
import { CityPicker, TheatreList } from "../components/Pickers";

const LAST_CITY = "cinephile:theatre-city";

/** Browse every theatre a ticketing site lists in a city. */
export function Theatres({ sources }: { sources: Source[] }) {
  const browsable = sources.filter((s) => s.name !== "fake");
  const [source, setSource] = useState(browsable[0]?.name ?? "district");
  const [cities, setCities] = useState<City[]>([]);
  const [city, setCity] = useState(() => localStorage.getItem(LAST_CITY) ?? "");
  const [venues, setVenues] = useState<Venue[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!browsable.find((s) => s.name === source) && browsable[0]) setSource(browsable[0].name);
  }, [browsable, source]);

  useEffect(() => {
    api
      .cities(source)
      .then((c) => {
        setCities(c);
        // Keep the city you last looked at; otherwise start empty ("Enter the city").
        setCity((cur) => (c.find((x) => x.code === cur) ? cur : ""));
      })
      .catch(() => setCities([]));
  }, [source]);

  useEffect(() => {
    if (!city) return;
    localStorage.setItem(LAST_CITY, city);
    setVenues([]);
    setError(null);
    setLoading(true);
    let live = true;
    api
      .venues(source, city)
      .then((v) => live && setVenues(v))
      .catch((e: Error) => live && setError(e.message))
      .finally(() => live && setLoading(false));
    return () => {
      live = false;
    };
  }, [source, city]);

  const cityName = cities.find((c) => c.code === city)?.name ?? city;
  const label = browsable.find((s) => s.name === source)?.label;

  return (
    <div className="theatre-browser">
      <div className="field-row">
        {browsable.length > 1 && (
          <label>
            Ticketing site
            <select value={source} onChange={(e) => setSource(e.target.value)}>
              {browsable.map((s) => (
                <option key={s.name} value={s.name}>
                  {s.label}
                </option>
              ))}
            </select>
          </label>
        )}
        <CityPicker cities={cities} value={city} onChange={setCity} />
      </div>
      <p className="lead">
        {loading
          ? `Finding theatres in ${cityName}…`
          : venues.length
            ? `${venues.length} theatre${venues.length === 1 ? "" : "s"} in ${cityName} on ${label}.`
            : ""}
      </p>
      {source === "district" && venues.length >= 100 && (
        <p className="hint">
          {label} lists at most 100 theatres per city on its public pages, so this list may be cut off. Theatres
          that your watches come across are added too.
        </p>
      )}
      {city ? (
        <TheatreList venues={venues} loading={loading} error={error} sourceLabel={label} />
      ) : (
        <p className="hint">Enter the city to see its theatres.</p>
      )}
    </div>
  );
}
