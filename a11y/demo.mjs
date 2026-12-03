// Shared by the scan's setup and flow modules.

// app_info.py gives the demo kwiz's ID, so remixes with the same title
// can't be mistaken for it.
export async function openDemoKwiz(page, { app, baseUrl }) {
  if (!app.demo_kwiz) throw new Error("no demo kwiz in app_info.py's output; run manage.py seed_demo first");
  await page.goto(`${baseUrl}/kwizzes/${app.demo_kwiz}/`);
}

// Remix the demo kwiz and wait for the editor it opens.
export async function remixDemoKwiz(page, api) {
  await openDemoKwiz(page, api);
  await page.getByTestId("remix").click();
  await page.waitForURL(/\/kwizzes\/\d+\/edit\/$/);
}
