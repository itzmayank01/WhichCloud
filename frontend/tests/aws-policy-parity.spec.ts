import { test, expect } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";

/**
 * The IAM policy exists in two languages, and only one of them takes effect.
 *
 * The connect page builds the shell command that CREATES the customer's
 * role. Whatever actions that command names ARE the grant — the backend's
 * list is just what the product believes it asked for. When the two
 * disagree, the backend's tests, its consent sentence and its docs all
 * describe a role nobody has.
 *
 * They had already disagreed once in spirit: nine resource-reading actions
 * were added while the sentence above them still promised "it cannot see
 * your resources". These tests make the next divergence loud.
 */

const BACKEND = join(
  __dirname,
  "..",
  "..",
  "backend",
  "whichcloud",
  "connections",
  "aws.py",
);
const PAGE = join(__dirname, "..", "app", "connect", "aws", "page.tsx");

/** Pull a `NAME = [ "a", "b" ]` list out of source without importing it. */
function actionsIn(source: string, name: string): string[] {
  const start = source.indexOf(`${name} = [`);
  if (start === -1) throw new Error(`${name} not found`);
  const end = source.indexOf("]", start);
  if (end === -1) throw new Error(`${name} is not closed`);
  return [...source.slice(start, end).matchAll(/"([a-z0-9-]+:[A-Za-z]+)"/g)].map(
    (m) => m[1],
  );
}

test("the page's fallback policy matches the backend's", () => {
  const backend = actionsIn(readFileSync(BACKEND, "utf8"), "POLICY_ACTIONS");
  const page = actionsIn(readFileSync(PAGE, "utf8"), "FALLBACK_POLICY_ACTIONS");

  expect(backend.length).toBeGreaterThan(0);
  /* Order included. The command embeds this list verbatim into a policy
     document the customer reads before running it, and a list in a
     different order from the one the docs show invites them to wonder
     which is right. */
  expect(page).toEqual(backend);
});

test("the fallback is a fallback, not the source", () => {
  /* If the page ever stops preferring the server's list, the mirror above
     silently becomes the only truth again and the parity test is the only
     thing standing between a stale deploy and a wrong grant. */
  const page = readFileSync(PAGE, "utf8");
  expect(page).toContain("setupData?.policy_actions?.length");
  expect(page).toContain("Action: policyActions");
});

test("no wildcard can reach the command", () => {
  /* A single "*" here would hand WhichCloud the customer's whole account
     while the page above still described a read-only cost role. */
  const page = actionsIn(readFileSync(PAGE, "utf8"), "FALLBACK_POLICY_ACTIONS");
  for (const action of page) {
    expect(action).not.toContain("*");
    expect(action.split(":")[1]).toMatch(/^(Describe|List|Get)/);
  }
});
