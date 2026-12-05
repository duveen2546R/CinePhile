/** The Cinephile wordmark: heavy slab letters stretched to fill whatever width it is given. */
export function Wordmark({ className }: { className?: string }) {
  return (
    <svg className={`wordmark ${className ?? ""}`} viewBox="0 0 1000 242" role="img" aria-label="Cinephile">
      <text
        x="0"
        y="237"
        textLength="1000"
        lengthAdjust="spacingAndGlyphs"
        fontFamily="'Alfa Slab One', Georgia, serif"
        fontSize="298"
      >
        CINEPHILE
      </text>
    </svg>
  );
}

/** Display text in the condensed slab style. Wraps correctly despite being squeezed. */
export function Slab({
  children,
  align = "center",
  as: Tag = "span",
}: {
  children: React.ReactNode;
  align?: "center" | "left";
  as?: "span" | "h3" | "h2";
}) {
  return (
    <Tag className={`slab ${align}`}>
      <span>{children}</span>
    </Tag>
  );
}
