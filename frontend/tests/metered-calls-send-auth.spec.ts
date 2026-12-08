import { test, expect } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

/**
 * Every call to a metered endpoint must carry the caller's token.
 *
 * `/describe`, `/recommend` and `/compare` are metered per owner. A call
 * without an Authorization header is not rejected -- it is counted against
 * the ANONYMOUS pool, which is 5 a month shared by everyone on an IP. So
 * omitting the token fails silently and in the worst possible direction: a
 * signed-in user, paid plan included, spends someone else's free allowance
 * and is then told "you have used all 5 available without an account this
 * month. Signing in gives you your own allowance" -- while signed in. There
 * is nothing they can do with that message.
 *
 * It had gone wrong in three places at once, and `api.describe` had no
 * `token` parameter at all, so every caller of it was anonymous by
 * construction. Nothing failed, nothing logged, and the typechecker was
 * happy. The only way to catch this class is to assert it.
 *
 * This reads source rather than driving a browser: the condition is "the
 * token is passed at the call site", and exercising it through the UI would
 * need a signed-in Clerk session and a spent allowance to even show a
 * difference.
 */

const ROOT = path.resolve(__dirname, "..");

/* Call sites that spend metered allowance or need an entitlement.
   Checked against the backend rather than assumed: `/describe` takes
   `entitlements.optional_plan_context`, and the two export routes are
   Pro-gated. `/recommend` and `/compare` take no authorization parameter at
   all -- they are the deterministic pricer, not the LLM path -- so they are
   deliberately NOT listed here, and the landing page's server routes that
   call `/compare` with no user are correct as they stand. */
const METERED = [
  "api.describe(",
  "api.describeExportTf(",
  "api.planExportTf(",
  'postJson<Recommendation>(path',
];

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name === "node_modules" || entry.name.startsWith(".")) continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...sourceFiles(full));
    else if (/\.tsx?$/.test(entry.name)) out.push(full);
  }
  return out;
}

test("every component that spends metered allowance sends the caller's token", () => {
  const files = [
    ...sourceFiles(path.join(ROOT, "app")),
    ...sourceFiles(path.join(ROOT, "components")),
  ];

  const offenders: string[] = [];

  for (const file of files) {
    const src = fs.readFileSync(file, "utf8");
    const callsMetered = METERED.some((m) => src.includes(m));
    if (!callsMetered) continue;

    /* The token has to come from somewhere. Either the file resolves it
       itself (useAuth/getToken) or it is handed one as a prop -- both are
       fine; neither being present is not. */
    const resolvesToken =
      src.includes("getToken") || /\btoken\b/.test(src);

    if (!resolvesToken) {
      offenders.push(
        `${path.relative(ROOT, file)} calls a metered endpoint but never mentions a token`,
      );
    }
  }

  expect(offenders, offenders.join("\n")).toEqual([]);
});

test("api.describe accepts a token, so callers are not anonymous by construction", () => {
  const api = fs.readFileSync(path.join(ROOT, "lib", "api.ts"), "utf8");

  /* The exact bug: the signature was `describe(body, signal)` with no way
     to pass a token, so every call site was anonymous however careful it
     was. Pin the parameter's existence. */
  const describeDecl = api.slice(api.indexOf("  describe: ("));
  const signature = describeDecl.slice(0, describeDecl.indexOf("=>"));

  expect(
    signature,
    "api.describe must take a token — without one no caller can send auth",
  ).toContain("token");

  /* And it must actually be forwarded, not merely accepted. `post()` takes
     (path, body, revalidate, token, signal) -- the token is the 4th. */
  const body = describeDecl.slice(
    describeDecl.indexOf("=>"),
    describeDecl.indexOf("\n\n"),
  );
  expect(
    body.replace(/\s+/g, " "),
    "api.describe accepts a token but drops it before calling post()",
  ).toContain("body, undefined, token");
});
