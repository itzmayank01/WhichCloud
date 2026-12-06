/* Metadata only, because app/diagram-lab/page.tsx is a Client Component,
   and `metadata` is resolved on the server before the page renders -- see
   node_modules/next/dist/docs/01-app/03-api-reference/04-functions/generate-metadata.md.
   Without this the route inherited the root layout's metadata, so its tab
   read "WhichCloud: know what it costs before you build it" and a shared
   link to it described the landing page instead. */
export const metadata = {
  title: "Diagram lab | WhichCloud",
  description: "The architecture diagram renderer on its own, with every node and edge shape it can draw.",
};

export default function DiagramLabLayout({ children }: LayoutProps<"/diagram-lab">) {
  return children;
}
