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

export function KV({ k, v, tone, title }: { k: string; v: ReactNode; tone?: string; title?: string }) {
  return (
    <div className={`kv ${tone ? `tone-${tone}` : ""}`} title={title}>
      <span className="k">{k}</span>
      <span className="v">{v}</span>
    </div>
  );
}
