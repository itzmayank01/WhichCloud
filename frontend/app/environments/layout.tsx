/* Metadata only, because app/environments/page.tsx is a Client Component,
   and `metadata` is resolved on the server before the page renders -- see
   node_modules/next/dist/docs/01-app/03-api-reference/04-functions/generate-metadata.md.
   Without this the route inherited the root layout's metadata, so its tab
   read "WhichCloud: know what it costs before you build it" and a shared
   link to it described the landing page instead. */
export const metadata = {
  title: "What dev, staging and production cost | WhichCloud",
  description:
    "An estimate prices one environment; you have to run three. A complete AWS stack costed across dev, staging and production, which cuts are safe below production, and the Terraform that builds all three.",
};

export default function EnvironmentsLayout({ children }: LayoutProps<"/environments">) {
  return children;
}
