"use client";

import type { Project, Spent as Used } from "@/lib/types";

const short = (n: number) => (n >= 1_000_000 ? `${(n / 1_000_000).toFixed(1)}M` : n >= 1000 ? `${Math.round(n / 1000)}k` : String(n));

/** What a piece of work has cost so far, next to what the developer allowed for it. It changes while agents work. */
export function Spent({ spent, settings }: { spent: Used; settings: Project["settings"] }) {
  const money = settings.budget_usd || 0;
  const minutes = settings.budget_minutes || 0;
  const cached = spent.input_tokens ? Math.round((spent.cached_tokens / spent.input_tokens) * 100) : 0;
  const near = (money > 0 && spent.usd >= money * 0.8) || (minutes > 0 && spent.minutes >= minutes * 0.8);
  const detail = [
    `${spent.input_tokens.toLocaleString()} tokens read, ${spent.cached_tokens.toLocaleString()} of them from the cache of the provider`,
    `${spent.output_tokens.toLocaleString()} tokens written`,
    spent.unpriced.length ? `No price is known for ${spent.unpriced.join(", ")}. Set one in Neural Core.` : "",
  ].filter(Boolean).join(". ");
  return (
    <span className={near ? "small num spent near" : "small num spent"} title={detail} aria-label="Cost of this work">
      <strong>{`$${spent.usd.toFixed(2)}`}</strong>
      {money > 0 && <span className="muted">{` of $${money.toFixed(2)}`}</span>}
      {minutes > 0 && <span className="muted">{`, ${Math.round(spent.minutes)} of ${minutes} min`}</span>}
      <span className="muted">{`, ${short(spent.tokens)} tokens`}</span>
      {cached > 0 && <span className="muted">{`, ${cached}% cached`}</span>}
      {spent.unpriced.length > 0 && <span className="muted">, price unknown</span>}
    </span>
  );
}
