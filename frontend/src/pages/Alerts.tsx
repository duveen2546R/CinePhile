import { useState } from "react";
import { api, AppSettings, fmtAgo, NotificationLog, Source } from "../api";

const KIND: Record<string, string> = {
  digest: "Ticket alert",
  degraded: "Site warning",
  test: "Test",
  welcome: "Welcome",
};

export function Sites({ sources }: { sources: Source[] }) {
  return (
    <ul className="sites">
      {sources.map((s) => {
        const h = s.health;
        const state = !h || (!h.last_ok_at && !h.last_error) ? "idle" : h.degraded ? "down" : "ok";
        return (
          <li key={s.name} className={state}>
            <span className="site-name">{s.label}</span>
            <span className="site-state">
              {state === "idle"
                ? "Not checked yet"
                : state === "down"
                  ? `Not responding. Next try ${fmtAgo(h!.backoff_until)}.`
                  : `Working. Last answer ${fmtAgo(h!.last_ok_at)}.`}
            </span>
            {state === "down" && h?.last_error && <span className="site-why">{h.last_error}</span>}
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
  onNotification,
}: {
  settings: AppSettings | null;
  notifications: NotificationLog[];
  sources: Source[];
  onNotification: (n: NotificationLog) => void;
}) {
  const [sending, setSending] = useState(false);
  const [demoMsg, setDemoMsg] = useState<string | null>(null);
  const hasDemo = sources.some((s) => s.name === "fake");

  return (
    <div className="alerts">
      <div>
        <h3 className="sub">Email</h3>
        {settings?.email_configured ? (
          <p className="lead">
            Alerts go to <strong>{settings.alert_email_to}</strong> via {settings.email_provider}.
          </p>
        ) : (
          <p className="lead warn">
            Email isn't set up on this server yet, so alerts only show here. Add <code>BREVO_API_KEY</code> and a verified{" "}
            <code>ALERT_EMAIL_FROM</code> to <code>.env</code> and restart the backend.
          </p>
        )}
        <button
          className="btn-black small"
          disabled={sending}
          onClick={async () => {
            setSending(true);
            try {
              onNotification(await api.testEmail());
            } finally {
              setSending(false);
            }
          }}
        >
          {sending ? "Sending…" : "Send test email"}
        </button>

        {notifications.length > 0 && (
          <ul className="log">
            {notifications.slice(0, 8).map((n) => (
              <li key={n.id} className={n.status}>
                <span className="log-kind">{KIND[n.kind] ?? n.kind}</span>
                <span className="log-subject">{n.subject}</span>
                <span className="log-status">
                  {n.status === "sent" ? "Accepted by email provider" : n.status === "skipped" ? "Not sent, email is off" : "Failed"},{" "}
                  {fmtAgo(n.sent_at)}
                </span>
                {n.status !== "sent" && n.error && <span className="error small">{n.error}</span>}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div>
        <h3 className="sub">Ticketing sites</h3>
        <Sites sources={sources} />
        {settings && (
          <p className="muted small">
            Active watches target a check every {Math.max(settings.poll_seconds, settings.poll_min_seconds)} seconds,
            with a little variation. Checks stop when matching bookings are confirmed open. Each site gets at most
            one request every {settings.source_min_interval_seconds} seconds, so busy queues and site rate limits can
            delay alerts. Live updates appear as soon as a check finishes; email delivery can take longer.
          </p>
        )}

        {hasDemo && (
          <div className="demo">
            <h3 className="sub">Try it without a real site</h3>
            <p className="muted small">
              Add a watch for Dune: Part Three on the demo source, wait for its first check, then release a show.
            </p>
            <button
              className="link-btn"
              onClick={async () => {
                await api.fakeRelease("IMAX 2D");
                setDemoMsg("Released. It shows up on that watch's next check, or press Check now.");
              }}
            >
              Release a demo IMAX show
            </button>
            {demoMsg && <p className="hint">{demoMsg}</p>}
          </div>
        )}
      </div>
    </div>
  );
}
