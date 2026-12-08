import { defineConfig } from "@playwright/test";

/* The port `next dev` actually uses.
   This was 3001, which nothing in the repo serves -- `npm run dev` is a
   bare `next dev`, so it binds 3000. A plain `npx playwright test` therefore
   produced a wall of ERR_CONNECTION_REFUSED against a port that was never
   going to answer, and every one of them looked like a product failure
   until you checked the config. */
const PORT = Number(process.env.QA_PORT || 3000);
const BASE_URL = process.env.QA_BASE_URL || `http://127.0.0.1:${PORT}`;

export default defineConfig({
  testDir: "./tests",
  timeout: 45_000,
  expect: {
    timeout: 20_000,
  },
  retries: 0,
  use: {
    baseURL: BASE_URL,
    headless: true,
    viewport: { width: 1440, height: 900 },
    screenshot: "only-on-failure",
  },
  /* Start the frontend if it is not already up.
     There was no webServer block at all, so the suite assumed someone had
     remembered to start a dev server on exactly the right port. `next dev`
     is slow to boot cold, hence the long timeout; `reuseExistingServer`
     means a dev server you already have running is used as-is rather than
     fought over.

     Only the frontend. The backend is a separate process on 8010 and these
     tests exercise it through the browser, so if it is down the failures
     are real assertion failures naming the page that broke -- which is the
     honest outcome, not a connection-refused pile. Skipped entirely when
     QA_BASE_URL points somewhere else (production, a preview deploy),
     since there is nothing local to start in that case. */
  webServer: process.env.QA_BASE_URL
    ? undefined
    : {
        command: "npm run dev",
        url: BASE_URL,
        reuseExistingServer: true,
        timeout: 120_000,
        stdout: "ignore",
        stderr: "pipe",
      },
});
