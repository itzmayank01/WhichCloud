"use client";

import { useRouter } from "next/navigation";
import { useAuth } from "@clerk/nextjs";
import { useEffect, useRef, useState } from "react";
import { SnowCap } from "@/components/seasonal/SnowCap";

/**
 * The one thing this site does, on the page that says so.
 *
 * The hero read "Describe your app in a sentence" above two links, neither
 * of which let you describe anything -- "Price my app" went to /estimate,
 * which opens on a form of dropdowns, so the first thing the product asked
 * of someone who had just been promised a sentence was to fill in six
 * fields. The sentence box was one tab away, unlabelled as the thing the
 * headline had just offered.
 *
 * So the promise is the control now. Type the sentence, press Enter, and
 * the estimate runs on arrival.
 */

/* Real workloads, not "my app". These double as the format hint -- what a
   good description contains (what it does, how big, any constraint) is far
   easier to show than to explain, and someone who clicks one instead of
   typing still gets a real answer rather than a tour. */
const EXAMPLES = [
  "A video streaming API for India, 50k users, busy all day",
  "A retail billing system for 40 stores, cannot go down",
  "Nightly ETL over 2 TB, finishes by 6am, can restart",
  "A fintech payments backend, PCI, 60k daily users",
];

/* Placeholder text cycles so the box reads as something you type into
   rather than decoration. Paused while focused or typing: a moving target
   under your cursor is irritating, and once you are typing it is noise. */
const ROTATE_MS = 3800;

export function HeroPrompt() {
  const router = useRouter();
  /* Where the sentence goes depends on who is asking.
     /estimate is the signed-out page; a signed-in reader has the same box
     in their Workspace, with the canvas, the saving and the rest attached
     to it. Sending them to /estimate meant their own version of this page
     sat one click away with an empty box in it. */
  const { isLoaded, isSignedIn } = useAuth();
  const [value, setValue] = useState("");
  const [index, setIndex] = useState(0);
  const [focused, setFocused] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const idle = !focused && value === "";

  useEffect(() => {
    if (!idle) return;
    /* Honour prefers-reduced-motion by not rotating at all: the hint is
       still there, it just stops moving. */
    if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return;
    const t = setInterval(
      () => setIndex((i) => (i + 1) % EXAMPLES.length),
      ROTATE_MS,
    );
    return () => clearInterval(t);
  }, [idle]);

  function submit(description: string) {
    const text = description.trim();
    if (!text) {
      inputRef.current?.focus();
      return;
    }
    /* `run=1` means price it on arrival rather than landing on a filled-in
       box the reader has to submit a second time.

       While Clerk is still loading we do not know who this is, so aim at
       /estimate: it works for everyone, whereas /dashboard would bounce a
       signed-out reader through a sign-in they never asked for. */
    const destination = isLoaded && isSignedIn ? "/dashboard" : "/estimate";
    router.push(`${destination}?describe=${encodeURIComponent(text)}&run=1`);
  }

  return (
    <div className="mx-auto mt-7 w-full max-w-2xl">
      <form
        onSubmit={(e) => {
          e.preventDefault();
          submit(value);
        }}
        className="flex flex-col gap-2.5 sm:flex-row"
      >
        <div className="relative flex-1">
          <input
            ref={inputRef}
            type="text"
            value={value}
            onChange={(e) => setValue(e.target.value)}
            onFocus={() => setFocused(true)}
            onBlur={() => setFocused(false)}
            aria-label="Describe your app in a sentence"
            /* The rotating example is the placeholder, so it disappears the
               moment anything is typed -- no clearing someone else's text. */
            placeholder={EXAMPLES[index]}
            className="w-full rounded-lg border border-line-strong bg-surface px-4 py-3 text-[15px] text-ink placeholder:text-ink-3 transition-colors focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/25"
          />
        </div>
        {/* `relative` so the drift can sit on this button's top edge, and
            the wrapper rather than the button itself so a snow cap never
            becomes part of the click target or the active:scale transform. */}
        <div className="relative shrink-0">
          <SnowCap inset="0.45rem" />
          <button
            type="submit"
            className="w-full whitespace-nowrap rounded-lg bg-accent px-6 py-3 text-[15px] font-medium text-canvas transition-all hover:opacity-90 active:scale-[.98] sm:w-auto"
          >
            Price it
          </button>
        </div>
      </form>

      <div className="mt-3 flex flex-wrap items-center justify-center gap-x-2 gap-y-1.5 text-[13px] text-ink-3">
        <span className="font-mono">Try:</span>
        {EXAMPLES.slice(0, 3).map((e) => (
          <button
            key={e}
            type="button"
            onClick={() => submit(e)}
            className="rounded-full border border-line bg-surface px-2.5 py-1 text-[12.5px] text-ink-2 transition-colors hover:border-accent/50 hover:text-ink"
          >
            {/* Shortened on the chip, sent in full. */}
            {e.split(",")[0]}
          </button>
        ))}
      </div>
    </div>
  );
}
