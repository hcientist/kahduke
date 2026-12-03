// Signed-in setup: own a kwiz, so the editor and owner-only links get crawled.

import { remixDemoKwiz } from "./demo.mjs";

export default async function ({ page, ...api }) {
  await remixDemoKwiz(page, api);
  await page.waitForLoadState("networkidle");
}
