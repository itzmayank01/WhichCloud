import Link from "next/link";

export const metadata = {
  title: "Page not found | WhichCloud",
};

/**
 * There was no 404 page, so a wrong URL got Next.js's stock one: the word
 * "404", "This page could not be found", and nothing else -- no header, no
 * navigation, no way back without reaching for the back button. A dead end
 * on an otherwise finished product reads as the product being broken.
 *
 * This is not a rare path, either. Clerk's `auth.protect()` falls through
 * to `notFound()` for any request it does not recognise as a page
 * navigation, so a protected route reached the wrong way lands here too --
 * which is why the list below leads with what a signed-out reader can
 * actually use rather than assuming they mistyped something.
 */

const DESTINATIONS = [
  {
    href: "/estimate",
    title: "Price your app",
    blurb: "Describe it in a sentence and get three priced architectures.",
  },
  {
    href: "/prices",
    title: "Price index",
    blurb: "Every machine type, at the providers' own published rates.",
  },
  {
    href: "/terraform",
    title: "Terraform Studio",
    blurb: "The architecture as a project you can download and run.",
  },
  {
    href: "/pricing",
    title: "Plans",
    blurb: "What is free, and what the paid tiers add.",
  },
];

export default function NotFound() {
  return (
    <div className="mx-auto flex max-w-3xl flex-col px-6 py-20">
      <p className="font-mono text-[13px] uppercase tracking-[0.14em] text-accent">
        404
      </p>
      <h1 className="mt-3 text-balance text-[clamp(1.75rem,3.4vw,2.375rem)] font-semibold leading-[1.06] tracking-[-0.03em]">
        That page isn&apos;t here
      </h1>
      <p className="mt-4 max-w-xl text-[17px] leading-relaxed text-ink-2">
        The address doesn&apos;t match anything on WhichCloud. It may have
        moved, or it may never have existed — either way, nothing is wrong
        with your account and nothing has been lost.
      </p>

      <div className="mt-10 grid gap-3 sm:grid-cols-2">
        {DESTINATIONS.map((d) => (
          <Link
            key={d.href}
            href={d.href}
            className="group rounded-xl border border-line bg-surface p-4 transition-colors hover:border-accent/50"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="text-[14.5px] font-medium text-ink">
                {d.title}
              </span>
              <span
                aria-hidden="true"
                className="text-ink-3 transition-transform group-hover:translate-x-0.5 group-hover:text-accent"
              >
                →
              </span>
            </div>
            <p className="mt-1 text-[13px] leading-relaxed text-ink-3">
              {d.blurb}
            </p>
          </Link>
        ))}
      </div>

      <p className="mt-8 text-[13.5px] text-ink-3">
        Or go back to the{" "}
        <Link
          href="/"
          className="text-accent underline-offset-4 hover:underline"
        >
          home page
        </Link>
        .
      </p>
    </div>
  );
}
