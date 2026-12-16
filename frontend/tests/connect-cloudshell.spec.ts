import { test, expect } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";

/**
 * Every connector should offer the same safe way to run its setup.
 *
 * The AWS page hands people a console that is already signed in as them.
 * Azure and GCP told them to run CLI commands and left finding a terminal
 * as an exercise — which in practice means installing a CLI and
 * authenticating it on a machine that then keeps those credentials in
 * ~/.azure or ~/.config/gcloud.
 *
 * These are source assertions, not browser ones, and that is a real
 * limitation worth stating rather than hiding: /connect(.*) is
 * Clerk-protected (see proxy.ts), so a signed-out run never reaches the
 * markup. What this can still catch is the regression that matters — the
 * link being dropped, pointed somewhere else, or losing `rel="noopener"`
 * on a page that carries someone's connection setup. What it cannot catch
 * is the link being rendered but invisible.
 */

const page = (...parts: string[]) => join(__dirname, "..", ...parts);

const COMPONENT = readFileSync(
  page("components", "ui", "CloudShellLink.tsx"),
  "utf8",
);

const PAGES = [
  {
    name: "azure",
    source: readFileSync(page("app", "connect", "azure", "page.tsx"), "utf8"),
    host: "https://shell.azure.com",
    label: "Azure Cloud Shell",
  },
  {
    name: "gcp",
    source: readFileSync(page("app", "connect", "gcp", "page.tsx"), "utf8"),
    host: "https://shell.cloud.google.com",
    label: "Google Cloud Shell",
  },
];

for (const { name, source, host, label } of PAGES) {
  test(`${name} renders a shell link to ${host}`, () => {
    expect(source).toContain("CloudShellLink");
    expect(source).toContain(`href="${host}"`);
    expect(source).toContain(`label="${label}"`);
  });

  test(`${name} imports the shared component rather than hand-rolling a link`, () => {
    /* A hand-rolled anchor is how one of these ends up without rel, or
       pointing at a host that merely looks right. */
    expect(source).toContain(
      'import { CloudShellLink } from "@/components/ui/CloudShellLink"',
    );
  });
}

test("the shared link opens a new tab and cannot reach back", () => {
  expect(COMPONENT).toContain('target="_blank"');
  expect(COMPONENT).toContain("noopener");
  expect(COMPONENT).toContain("noreferrer");
});

/** Source with comments removed: the file DISCUSSES window.open in its
 *  docstring, and a check that cannot tell prose from code fails on the
 *  explanation of why the code is the way it is. */
const CODE = COMPONENT.replace(/\/\*[\s\S]*?\*\//g, "").replace(
  /^\s*\/\/.*$/gm,
  "",
);

test("the shared link is an anchor, not a scripted popup", () => {
  /* window.open is routinely blocked on mobile, and a button that
     silently does nothing is worse than no button. */
  expect(CODE).not.toContain("window.open");
  expect(CODE).toMatch(/<a\b/);
});

test("only the two providers' real shells are linked", () => {
  /* Guards against a typo'd or look-alike host reaching a page that is
     about to be handed cloud credentials. */
  const hosts = [...CODE.matchAll(/https?:\/\/[^\s"'<>]+/g)].map((m) => m[0]);
  expect(hosts).toEqual([]);
  for (const { source, host } of PAGES) {
    const shellHosts = [
      ...source.matchAll(/https:\/\/[a-z0-9.-]*shell[a-z0-9.-]*/gi),
    ].map((m) => m[0]);
    expect(new Set(shellHosts)).toEqual(new Set([host]));
  }
});
