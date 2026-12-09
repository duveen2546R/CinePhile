import { useEffect, useState } from "react";
import { api, AppSettings, fmtAgo, NotificationLog, PhoneAlarm, Source } from "../api";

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

/** Urgent phone alarms (ntfy): rings the phone when tickets open, even at midnight. */
export function PhoneAlarmSetup() {
  const [alarm, setAlarm] = useState<PhoneAlarm | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ text: string; error?: boolean } | null>(null);
  const [copied, setCopied] = useState(false);
  // Instructions for the phone this page is open on (people often set it up on the phone itself).
  const [phone, setPhone] = useState<"iphone" | "android">(() =>
    /android/i.test(navigator.userAgent) ? "android" : "iphone");

  useEffect(() => {
    api.phoneAlarm().then(setAlarm).catch(() => setAlarm(null));
  }, []);

  async function run(fn: () => Promise<PhoneAlarm | void>, ok?: string) {
    setBusy(true);
    setNote(null);
    try {
      const a = await fn();
      if (a) setAlarm(a);
      if (ok) setNote({ text: ok });
    } catch (e) {
      setNote({ text: (e as Error).message, error: true });
    } finally {
      setBusy(false);
    }
  }

  const copy = (t: string) =>
    navigator.clipboard?.writeText(t).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    });

  if (!alarm) return <p className="lead muted">Loading…</p>;

  if (!alarm.premium)
    return (
      <div className="lead-row">
        <p className="lead">
          <strong>Premium:</strong> an urgent alarm on your phone (free ntfy app, iPhone and Android) when tickets open
          for your watch or held-back seats are released, so you don't miss them at midnight.
        </p>
        <a className="btn-ghost" href="#seats">See Premium</a>
      </div>
    );

  if (!alarm.set_up || !alarm.enabled)
    return (
      <div className="lead-row">
        <p className="lead">
          Emails are easy to miss when tickets open at midnight. Get an urgent alarm on your phone as well, through the
          free ntfy app (iPhone and Android). Setting it up takes about 2 minutes.
        </p>
        <button className="btn-ghost" disabled={busy} onClick={() => run(api.setUpPhoneAlarm)}>
          {alarm.set_up ? "Turn phone alarm on" : "Set up phone alarm"}
        </button>
        {note && <p className={note.error ? "error" : "hint"}>{note.text}</p>}
      </div>
    );

  const ios = phone === "iphone";
  return (
    <div className="phone-alarm">
      <p className="lead">
        Phone alarm is <strong>on</strong>. Your phone rings, as well as the email, whenever tickets open for one of
        your watches and when held-back seats are released. Follow these steps once on your phone:
      </p>

      <div className="chips phone-pick" role="tablist" aria-label="Your phone">
        {(["iphone", "android"] as const).map((p) => (
          <button key={p} type="button" role="tab" aria-selected={phone === p}
            className={phone === p ? "chip on" : "chip"} onClick={() => setPhone(p)}>
            {p === "iphone" ? "iPhone" : "Android"}
          </button>
        ))}
      </div>

      <ol className="steps">
        <li>
          <strong className="step-title">Install the free ntfy app.</strong>
          <span className="step-body">
            <a className="btn-ghost small" target="_blank" rel="noreferrer"
              href={ios ? "https://apps.apple.com/us/app/ntfy/id1625396347"
                        : "https://play.google.com/store/apps/details?id=io.heckel.ntfy"}>
              {ios ? "Get ntfy on the App Store" : "Get ntfy on Google Play"}
            </a>
          </span>
        </li>
        <li>
          <strong className="step-title">Allow notifications.</strong>
          <span className="step-body">
            Open ntfy. When your phone asks whether ntfy may send notifications, tap <strong>Allow</strong>.
          </span>
        </li>
        <li>
          <strong className="step-title">Subscribe to your private topic.</strong>
          <span className="step-body">
            In ntfy, tap <strong>+</strong> ({ios ? "top right" : "bottom right"}), paste this topic name, leave the
            server as it is (ntfy.sh, don't switch on "Use another server"), and tap <strong>Subscribe</strong>.
          </span>
          <span className="topic-row">
            <code className="topic">{alarm.topic}</code>
            <button className="btn-ghost small" onClick={() => copy(alarm.topic!)}>{copied ? "Copied" : "Copy"}</button>
          </span>
          <span className="hint">
            Easiest: open this page on your phone and tap Copy. Keep the name private: anyone who has it can read your
            alerts.
          </span>
        </li>
        <li>
          <strong className="step-title">Send a test alarm.</strong>
          <span className="step-body">
            <button className="btn-black small" disabled={busy}
              onClick={() => run(() => api.testPhoneAlarm().then(() => undefined),
                                 "Test alarm sent. Your phone should ring within a few seconds.")}>
              Send test alarm
            </button>
          </span>
          <span className="hint">You should get "Cinephile test alarm" within a few seconds.</span>
        </li>
        <li>
          <strong className="step-title">Make sure it rings at night.</strong>
          {ios ? (
            <span className="step-body">
              Settings → <strong>Focus</strong> → <strong>Sleep</strong> → Apps (Allowed Notifications) → Add →{" "}
              <strong>ntfy</strong>. Do the same for <strong>Do Not Disturb</strong>. Then Settings → Notifications → ntfy:
              turn on Sounds, and Time Sensitive Notifications if you see it. Keep the ring/silent switch on ring.
            </span>
          ) : (
            <span className="step-body">
              Settings → Apps → ntfy → <strong>Notifications</strong>: turn on <strong>Override Do Not Disturb</strong>{" "}
              (and a sound) for its alerts. Then Settings → Apps → ntfy → <strong>Battery</strong> →{" "}
              <strong>Unrestricted</strong>, so your phone doesn't put ntfy to sleep. Names vary a little by phone.
            </span>
          )}
        </li>
      </ol>
      {note && <p className={note.error ? "error" : "hint"} role="status">{note.text}</p>}

      <div className="alarm-example">
        <span className="muted small">What an alarm looks like</span>
        <strong>Tickets opened: Dune: Part Three</strong>
        <span>PVR Palazzo · Fri 19 Dec · Book on District</span>
        <span className="muted small">Tap it, or Book now, to open the booking page.</span>
      </div>

      <details className="alarm-help">
        <summary>Didn't ring?</summary>
        <ul>
          <li>Check that the topic in ntfy matches exactly. Copy and paste it rather than typing.</li>
          <li>Check that notifications for ntfy are on in your phone's Settings.</li>
          {ios ? (
            <li>Make sure the ring/silent switch (or Action button) isn't on silent, and the volume is up.</li>
          ) : (
            <li>Set ntfy's battery use to Unrestricted, so your phone doesn't stop it in the background.</li>
          )}
          <li>Still nothing? Tap "New private topic" below, subscribe to the new name, and send a test again.</li>
        </ul>
      </details>

      <div className="text-actions">
        <button className="btn-ghost small" disabled={busy} onClick={() => run(api.phoneAlarmOff, "Phone alarm is off.")}>
          Turn off
        </button>
        <button className="btn-ghost small" disabled={busy}
          onClick={() =>
            confirm("Get a new private topic? You'll need to subscribe to the new one in ntfy.") &&
            run(api.newPhoneAlarmTopic, "New topic ready. Subscribe to it in ntfy (step 3), then send a test.")}>
          New private topic
        </button>
      </div>
    </div>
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

        <h3 className="sub sub-gap">On your phone</h3>
        <PhoneAlarmSetup />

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
