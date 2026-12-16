"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import { Logo } from "@/components/Logo";
import { useApi } from "@/lib/hooks";
import type { Health } from "@/lib/types";

const SCREENS = [
  { href: "/", name: "Command Centre", about: "Start work and watch it" },
  { href: "/requirements", name: "Blueprint", about: "Turn an idea into a requirement" },
  { href: "/agents", name: "Taskforce", about: "The agents and what they may do" },
  { href: "/models", name: "Neural Core", about: "Choose, measure and tune the models" },
  { href: "/settings", name: "Protocols", about: "The settings in use" },
];

function Clock() {
  const [now, setNow] = useState<Date | null>(null); // unknown on the server, whose time could differ
  useEffect(() => {
    const tick = () => setNow(new Date());
    tick();
    const timer = setInterval(tick, 1000);
    return () => clearInterval(timer);
  }, []);
  return <span className="clock num">{now?.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" })}</span>;
}

export function Rail() {
  const path = usePathname();
  const { data, error } = useApi<Health>("/health", 0, 15000);
  const failing = data?.checks.filter((c) => !c.ok).length ?? 0;
  const state = error ? "Offline" : !data ? "Checking" : failing ? `${failing} ${failing === 1 ? "check" : "checks"} failing` : "All systems ready";
  return (
    <header className="topbar">
      <span className="brand">
        <Logo />
        Sonio
      </span>
      <nav className="nav" aria-label="Main">
        {SCREENS.map((s) => {
          const current = s.href === "/" ? path === "/" || path.startsWith("/projects") : path.startsWith(s.href);
          return (
            <Link key={s.href} href={s.href} title={s.about} aria-current={current ? "page" : undefined}>
              {s.name}
            </Link>
          );
        })}
      </nav>
      <div className="side">
        <span className="status" data-tone={error || failing ? "bad" : data ? "good" : "idle"}>
          {state}
        </span>
        <Clock />
      </div>
    </header>
  );
}
