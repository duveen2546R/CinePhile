import { AppSettings, fmtAgo, NotificationLog, Source } from "../api";

/** What each email was, in the reader's words. Internal kinds (test emails) are left out. */
const KIND: Record<string, string> = {
  digest: "Ticket alert",
  degraded: "Site notice",
  welcome: "Welcome",
  password_reset: "Password reset",
};

/** Sites people can actually watch. The demo source is a developer tool, never shown here. */
const shownSources = (sources: Source[]) => sources.filter((s) => s.name !== "fake");

export function Sites({ sources }: { sources: Source[] }) {
  return (
    <ul className="sites">
      {shownSources(sources).map((s) => {
        const h = s.health;
        const state = !h || (!h.last_ok_at && !h.last_error) ? "idle" : h.degraded ? "down" : "ok";
        return (
          <li key={s.name} className={state}>
            <span className="site-name">{s.label}</span>
            <span className="site-state">
              {state === "idle"
                ? "Ready. Checks start when you add a watch."
                : state === "down"
                  ? "Not responding right now. We'll keep trying automatically."
                  : `Working normally. Last checked ${fmtAgo(h!.last_ok_at)}.`}
            </span>
            {state === "down" && (
              <span className="site-why">Alerts from {s.label} may be delayed until it's back.</span>
            )}
          </li>
        );
      })}
    </ul>
  );
}

export function Alerts({
  settings,
  notifications,
  sources,
  desktopAlerts,
  onEnableDesktop,
}: {
  settings: AppSettings | null;
  notifications: NotificationLog[];
  sources: Source[];
  desktopAlerts: boolean;
  onEnableDesktop?: () => void;
}) {
  const emails = notifications.filter((n) => n.kind in KIND).slice(0, 8);
  const canNotify = typeof Notification !== "undefined";

  return (
    <div className="alerts">
      <div>
        <h3 className="sub">Email</h3>
        {settings?.email_configured ? (
          <p className="lead">
            We email your alerts to <strong>{settings.alert_email_to}</strong> the moment tickets open.
          </p>
        ) : (
          <p className="lead warn">
            Email alerts are paused right now. New alerts still appear on this page and under New shows.
          </p>
        )}

        <h3 className="sub sub-gap">On this computer</h3>
        {!canNotify ? (
          <p className="lead">This browser doesn't support desktop notifications.</p>
        ) : desktopAlerts ? (
          <p className="lead">Desktop notifications are on. You'll also hear a chime while Cinephile is open.</p>
        ) : (
          <div className="lead-row">
            <p className="lead">Get a desktop notification as well as the email, while Cinephile is open.</p>
            {onEnableDesktop && (
              <button className="btn-ghost" onClick={onEnableDesktop}>
                Turn on notifications
              </button>
            )}
          </div>
        )}

        <h3 className="sub sub-gap">Recent emails</h3>
        {emails.length === 0 ? (
          <p className="lead muted">No emails yet. Your first ticket alert will show up here.</p>
        ) : (
          <ul className="log">
            {emails.map((n) => (
              <li key={n.id} className={n.status}>
                <span className="log-kind">{KIND[n.kind]}</span>
                <span className="log-subject">{n.subject}</span>
                <span className="log-status">
                  {n.status === "sent" ? "Sent" : "Not delivered"}, {fmtAgo(n.sent_at)}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div>
        <h3 className="sub">Ticketing sites</h3>
        <Sites sources={sources} />
        <p className="muted small">
          We check each of your watches every few seconds and stop once tickets for your date, theatre, screen and
          language are confirmed open.
        </p>
      </div>
    </div>
  );
}
