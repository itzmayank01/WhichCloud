"use client";

import Link from "next/link";
import { useEffect } from "react";

/**
 * There was no error boundary anywhere in the app, so an unhandled runtime
 * error got the browser's stock treatment: in production that is the bare
 * line "Application error: a client-side exception has occurred", on a
 * white page, with no header, no explanation and no way to retry. The
 * reader cannot tell whether their work is gone, whether it is their fault,
 * or whether pressing anything would help.
 *
 * Note for anyone editing this: in this version of Next the recovery prop
 * is `retry`, NOT the `reset` that older examples use -- see
 * node_modules/next/dist/docs/01-app/03-api-reference/03-file-conventions/error.md.
 * Naming it wrong fails silently: the button renders and does nothing.
 */
export default function Error({
  error,
  retry,
}: {
  error: Error & { digest?: string };
  retry: () => void;
}) {
  useEffect(() => {
    /* No error reporting service is wired up, so the console is the only
       record. Logging the digest too: in a production build that is the
       only thing that ties what the reader saw to the server-side stack,
       and without it a bug report is "it broke". */
    console.error("Unhandled error", { digest: error.digest, error });
  }, [error]);

  return (
    <div className="mx-auto flex max-w-3xl flex-col px-6 py-20">
      <p className="font-mono text-[13px] uppercase tracking-[0.14em] text-spend">
        Something broke
      </p>
      <h1 className="mt-3 text-balance text-[clamp(1.75rem,3.4vw,2.375rem)] font-semibold leading-[1.06] tracking-[-0.03em]">
        This page hit an error
      </h1>
      <p className="mt-4 max-w-xl text-[17px] leading-relaxed text-ink-2">
        Not your doing, and nothing you had saved is affected — WhichCloud
        stores architectures on the server, not in this page. Trying again
        often works, because the most common cause is a request that failed
        while the backend was waking up.
      </p>

      <div className="mt-8 flex flex-wrap items-center gap-3">
        <button
          type="button"
          onClick={() => retry()}
          className="rounded-lg bg-accent px-5 py-2.5 text-[15px] font-medium text-canvas transition-opacity hover:opacity-90"
        >
          Try again
        </button>
        <Link
          href="/"
          className="rounded-lg border border-line-strong bg-surface px-5 py-2.5 text-[15px] font-medium text-ink transition-colors hover:bg-sunk"
        >
          Go home
        </Link>
      </div>

      {error.digest && (
        /* Shown because it is the one thing that makes a report actionable,
           and in a mono block so it can be copied without reformatting. */
        <p className="mt-10 font-mono text-[12.5px] text-ink-3">
          If you report this, include:{" "}
          <span className="rounded border border-line bg-sunk px-1.5 py-0.5 text-ink-2">
            {error.digest}
          </span>
        </p>
      )}
    </div>
  );
}
