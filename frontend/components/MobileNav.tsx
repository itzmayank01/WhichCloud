"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { TerraformLogo } from "@/components/Logo";

/** Same links as the desktop <nav> in layout.tsx, which is `hidden min-[1200px]:flex`
 *  -- below that breakpoint the primary navigation had no way to reach a
 *  reader at all, not even a button to open one. This is that button.
 *
 *  It carries two links the desktop bar no longer repeats, Projects and
 *  Pricing, because the desktop bar has HeaderAuth beside it and this panel
 *  does not. */
const LINKS = [
  { href: "/projects", label: "Projects Hub" },
  { href: "/pricing", label: "Pricing & Plans", pricingBadge: true },
  { href: "/prices", label: "Price index" },
  { href: "/estimate", label: "Price your app" },
  { href: "/audit", label: "Audit bill" },
  { href: "/connect", label: "Connect" },
  { href: "/finops", label: "FinOps Live", accent: true },
  { href: "/terraform", label: "Terraform IaC", terraform: true },
  { href: "/environments", label: "Environments" },
];

export function MobileNav() {
  const [open, setOpen] = useState(false);
  const pathname = usePathname();
  const panelRef = useRef<HTMLElement | null>(null);
  const buttonRef = useRef<HTMLButtonElement | null>(null);

  // A route change means a link was just followed -- close behind it,
  // otherwise the panel is still open over whatever page it navigated to.
  useEffect(() => {
    setOpen(false);
  }, [pathname]);

  /* Every other way out of this menu.
     Opening it and changing your mind had no exit: Escape did nothing,
     clicking the page did nothing, and the only two things that closed it
     were the X -- a 36px target you have to go back up and find -- and
     following a link, which is not "changing your mind", it is giving up
     and going somewhere. On a phone the panel covers most of the screen,
     so the reader was left tapping page content they could see but could
     not reach. Both of these are what everyone expects a menu to do, and
     doing neither reads as the menu being broken. */
  useEffect(() => {
    if (!open) return;

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as globalThis.Node | null;
      /* The toggle button is excluded so its own click is not counted as
         "outside" and closed here, only to be reopened by its onClick. */
      if (panelRef.current?.contains(target ?? null)) return;
      if (buttonRef.current?.contains(target ?? null)) return;
      setOpen(false);
    };

    document.addEventListener("keydown", onKeyDown);
    /* pointerdown, not click: it fires before the page underneath can act
       on the same press, so dismissing the menu does not also trigger
       whatever happened to be under your finger. */
    document.addEventListener("pointerdown", onPointerDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("pointerdown", onPointerDown);
    };
  }, [open]);

  return (
    <div className="min-[1200px]:hidden">
      <button
        ref={buttonRef}
        onClick={() => setOpen((v) => !v)}
        aria-label={open ? "Close menu" : "Open menu"}
        aria-expanded={open}
        className="flex h-9 w-9 items-center justify-center rounded-lg text-ink-2 transition-colors hover:bg-sunk hover:text-ink"
      >
        {open ? (
          <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden>
            <path d="M6 6l12 12M18 6L6 18" />
          </svg>
        ) : (
          <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden>
            <path d="M4 7h16M4 12h16M4 17h16" />
          </svg>
        )}
      </button>

      {/* Dims the page under the panel. Without it the menu read as part of
          the page rather than over it, and there was no visible sign that
          the content behind had stopped being the thing you were using.
          aria-hidden because the escape routes above are the real ones --
          this is appearance, not a second control. */}
      {open && (
        <div
          aria-hidden="true"
          className="fixed inset-0 top-14 z-20 bg-canvas/70 backdrop-blur-[2px] motion-safe:animate-[fadeIn_120ms_ease-out]"
        />
      )}

      {open && (
        <nav
          ref={panelRef}
          aria-label="Main"
          /* max-h + overflow so a short phone in landscape can still reach
             the last item instead of the list running off the screen. */
          className="fixed inset-x-0 top-14 z-30 flex max-h-[calc(100dvh-3.5rem)] flex-col gap-1 overflow-y-auto border-b border-line bg-canvas px-4 py-3 text-[14.5px] shadow-lg"
        >
          {LINKS.map((l) => (
            <Link
              key={l.href}
              href={l.href}
              className={`flex items-center gap-1.5 rounded-lg px-2 py-2.5 transition-colors hover:bg-sunk ${
                l.accent || l.pricingBadge ? "font-semibold text-accent" : "text-ink-2 hover:text-ink"
              }`}
            >
              {l.pricingBadge && <span className="h-1.5 w-1.5 rounded-full bg-accent" />}
              {l.accent && <span className="h-1.5 w-1.5 rounded-full bg-accent animate-pulse" />}
              {l.terraform && <TerraformLogo className="h-4 w-4" />}
              {l.label}
            </Link>
          ))}
        </nav>
      )}
    </div>
  );
}
