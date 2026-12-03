// Signed-out setup: remix the demo kwiz without signing in, and return the
// private edit link that kwizzes made that way show, since nothing links to
// it. The crawl starts from the paths this returns.

import { remixDemoKwiz } from "./demo.mjs";

export default async function ({ page, ...api }) {
  await remixDemoKwiz(page, api);
  await page.goto(page.url().replace(/edit\/$/, ""));
  return [await page.getByTestId("edit-link").inputValue()];
}
