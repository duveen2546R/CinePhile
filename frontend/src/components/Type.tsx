/** The Cinephile wordmark: a serif italic name with a full stop. */
export function Wordmark({ className }: { className?: string }) {
  return (
    <span className={`wordmark ${className ?? ""}`} role="img" aria-label="Cinephile">
      Cinephile.
    </span>
  );
}

/** Large display type (tight grotesk). Kept under its old name so callers don't change. */
export function Slab({
  children,
  align = "center",
  as: Tag = "span",
}: {
  children: React.ReactNode;
  align?: "center" | "left";
  as?: "span" | "h3" | "h2";
}) {
  return <Tag className={`display ${align}`}>{children}</Tag>;
}

/**
 * The big mixed-type statement: roman grotesk, bold italic grotesk, muted ⟨brackets⟩ and a
 * serif italic word. Pass segments; each is plain text or one of the accent styles.
 */
export type Seg = string | { b: string } | { i: string } | { serif: string } | { br: string } | { mark: string };
export function Statement({ parts, as: Tag = "h1" }: { parts: Seg[]; as?: "h1" | "p" | "h2" }) {
  return (
    <Tag className="statement">
      {parts.map((p, n) =>
        typeof p === "string" ? (
          <span key={n}>{p}</span>
        ) : "b" in p ? (
          <strong key={n}>{p.b}</strong>
        ) : "i" in p ? (
          <em key={n}>{p.i}</em>
        ) : "serif" in p ? (
          <em key={n} className="serif">{p.serif}</em>
        ) : "br" in p ? (
          <span key={n}><span className="bracket" aria-hidden="true">⟨</span>{p.br}<span className="bracket" aria-hidden="true">⟩</span></span>
        ) : (
          <span key={n}><strong>{p.mark}</strong><span className="reg" aria-hidden="true">®</span></span>
        ),
      )}
    </Tag>
  );
}
