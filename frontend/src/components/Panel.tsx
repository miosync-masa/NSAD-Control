import type { ReactNode } from "react";

interface Props {
  code: string;
  title: string;
  subtitle?: string;
  tone?: string;
  className?: string;
  right?: ReactNode;
  children: ReactNode;
}

export function Panel({ code, title, subtitle, tone, className, right, children }: Props) {
  return (
    <section className={`panel ${tone ? `tone-${tone}` : ""} ${className ?? ""}`}>
      <header className="panel-head">
        <span className="panel-code">{code}</span>
        <span className="panel-title">{title}</span>
        {subtitle && <span className="panel-sub">{subtitle}</span>}
        <span className="panel-right">{right}</span>
      </header>
      <div className="panel-body">{children}</div>
    </section>
  );
}

/**
 * A labelled value.  Values may be shortened to fit; `full` (or a string value itself)
 * is always reachable: shown on hover and copied to the clipboard with the ⧉ button.
 */
export function KV({ k, v, tone, title, full }: { k: string; v: ReactNode; tone?: string; title?: string; full?: string | null }) {
  const complete = full ?? (typeof v === "string" || typeof v === "number" ? String(v) : undefined);
  return (
    <div className={`kv ${tone ? `tone-${tone}` : ""}`} title={title ?? complete}>
      <span className="k">{k}</span>
      <span className="v">
        <span className="v-text">{v}</span>
        {full && <CopyButton value={full} />}
      </span>
    </div>
  );
}

export function CopyButton({ value }: { value: string }) {
  return (
    <button type="button" className="copy" title={`完全値をコピー: ${value}`} aria-label={`完全値をコピー: ${value}`}
      onClick={(event) => { event.stopPropagation(); void navigator.clipboard?.writeText(value); }}>
      ⧉
    </button>
  );
}
