import { Suspense } from "react";
import { EstimateWorkbench } from "@/components/estimate/EstimateWorkbench";
import { ShimmerBlock } from "@/components/ui/ShimmerBlock";

export const metadata = {
  title: "Price your app | WhichCloud",
  description:
    "Describe your app and get three priced architectures across AWS, Azure and Google Cloud.",
};

export default function EstimatePage() {
  return (
    <div className="mx-auto max-w-6xl px-6 py-14">
      <h1 className="text-balance text-[clamp(1.75rem,3.4vw,2.375rem)] font-semibold leading-[1.06] tracking-[-0.03em]">
        Price your app
      </h1>
      <p className="mt-4 max-w-2xl text-[17px] leading-relaxed text-ink-2">
        {/* The three names are the engine's own labels. This used to promise
            "cheapest, balanced, most reliable" -- one name the product does
            not use, for a tier that is in fact the dearest of the three. */}
        Describe it in a sentence, or set the details yourself. You get three
        architectures — cheapest, most reliable, most optimized — priced
        against live provider rates.
      </p>

      {/* The workbench reads ?describe= so the hero can hand it a sentence.
          useSearchParams on a statically prerendered route must sit inside
          a Suspense boundary or the production build fails outright
          ("Missing Suspense boundary with useSearchParams") -- and keeping
          it static matters here, since this page is prerendered and served
          before the backend is even awake. Same pattern as /finops. */}
      <div className="mt-10">
        <Suspense fallback={<ShimmerBlock height={420} />}>
          <EstimateWorkbench />
        </Suspense>
      </div>
    </div>
  );
}
