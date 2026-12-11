import { auth, currentUser } from "@clerk/nextjs/server";
import { UpgradeBanner } from "@/components/billing/UpgradeBanner";
import { WorkspaceView } from "@/components/workspace/WorkspaceView";

/* Behind sign-in, unlike the rest of the site. A description here is sent to
   a model and will shortly be stored against a person, which is the line
   between reading the argument for the product and using it. */
export const metadata = {
  title: "Workspace — WhichCloud",
  description: "Describe what you need and get a costed, drawn architecture.",
};

/* The description the reader typed somewhere else, usually the hero box on
   the landing page. Signed-in visitors are sent here rather than to
   /estimate, because this is their version of that page -- and arriving at
   an empty "Describe your app" box, having just typed the description into
   an identical box one click earlier, reads as the product having dropped
   it.

   Read as a prop here rather than with useSearchParams in the client: this
   route is already dynamic (it calls auth()), so there is nothing to lose,
   and it keeps the workspace free of a Suspense boundary it would otherwise
   need. Note the Promise -- searchParams is awaited in this version of
   Next. */
export default async function DashboardPage({
  searchParams,
}: {
  searchParams: Promise<{ [key: string]: string | string[] | undefined }>;
}) {
  /* A second check, behind the matcher in proxy.ts rather than instead of it.
     Clerk now deprecates `createRouteMatcher` on the grounds that a path
     matcher can diverge from how Next actually routes a request, leaving a
     page reachable by a path the matcher did not predict. The matcher stays
     because its bias is the safe one -- a new route is public until named --
     but the page that reads the data is the one place that cannot be missed,
     so it asks too. Without this, a divergence would not fail loudly: the
     workspace would render signed-out and greet the visitor as nobody. */
  const { isAuthenticated, redirectToSignIn } = await auth();
  if (!isAuthenticated) return redirectToSignIn();

  const user = await currentUser();
  const name = user?.firstName ?? user?.username ?? null;

  /* Full-bleed, not the site's centred column. The workspace is an
     application view -- the canvas is sized from the viewport, so a page
     container with its own max-width and vertical padding would be taking
     the space the diagram exists to use. */
  const params = await searchParams;
  const handed = typeof params.describe === "string" ? params.describe.trim() : "";
  /* `run=1` means price it on arrival. Without it the text is filled in and
     left for the reader to send, which is what a shared link should do. */
  const runOnArrival = params.run === "1" && handed !== "";

  /* Only a known paid plan id: this string is rendered, so it is checked
     against the list rather than trusted from the URL. */
  const upgraded =
    typeof params.upgraded === "string" &&
    ["pro", "team"].includes(params.upgraded)
      ? params.upgraded
      : "";

  return (
    <>
      {upgraded && <UpgradeBanner plan={upgraded} />}
      <WorkspaceView
        name={name}
        initialDescription={handed}
        autoRun={runOnArrival}
      />
    </>
  );
}
