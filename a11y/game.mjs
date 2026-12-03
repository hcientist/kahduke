// Game flow: host a game in one browser, join it from two others, and play it
// to the end, scanning each new screen. The second player answers last, so
// the first player sees "answer locked in" before the kwestion closes.
//
// It finds controls by data-testid (in kwizzes/templates, games/templates and
// static/js/game.js), so changing their wording or styling doesn't break it.

import { openDemoKwiz } from "./demo.mjs";

export default async function (api) {
  const { baseUrl, newPage, scan, step } = api;
  const [host, player, player2] = await Promise.all([newPage(), newPage(), newPage()]);
  const join = async (page, nickname, code) => {
    await page.goto(`${baseUrl}/play/?code=${code}`);
    await page.locator("input[name=nickname]").fill(nickname);
    await page.getByTestId("join").click();
    await page.waitForURL(/\/games\/[^/]+\/play\/$/);
    await page.getByTestId("player-lobby").waitFor();
  };

  await step("host", async () => {
    await openDemoKwiz(host, api);
    await host.getByTestId("host-game").click();
    await host.waitForURL(/\/games\/[^/]+\/host\/$/);
    await host.getByTestId("start-game").waitFor();
  });
  await scan(host, "host");
  const shortcode = host.url().match(/\/games\/([^/]+)\/host\//)[1];

  await step("join", () => player.goto(`${baseUrl}/play/?code=${shortcode}`));
  await scan(player, "player");
  await step("join", async () => {
    await join(player, "A11y Bot", shortcode);
    await join(player2, "A11y Bot 2", shortcode);
  });
  await scan(player, "player (lobby)");

  const start = host.getByTestId("start-game");
  await step("start", () => start.and(host.locator(":enabled")).waitFor());
  await scan(host, "host (lobby with players)");
  await step("start", () => start.click());

  const next = host.getByTestId("next-kwestion");
  const locked = player.getByTestId("answer-locked");
  for (let first = true; ; first = false) {
    await step("kwestion", async () => {
      await player.getByTestId("answer-choice").first().waitFor();
      await player2.getByTestId("answer-choice").first().waitFor();
      await host.getByTestId("close-kwestion").waitFor();
    });
    if (first) {
      await scan(host, "host (kwestion)");
      await scan(player, "player (kwestion)");
    }
    await step("answer", async () => {
      await player.getByTestId("answer-choice").first().click();
      await locked.or(player.getByTestId("player-result")).waitFor();
    });
    if (first && await locked.isVisible()) await scan(player, "player (answered)");
    if (await player2.getByTestId("answer-choice").first().isVisible()) {
      await player2.getByTestId("answer-choice").last().click().catch(() => {});
    }

    await step("results", async () => {
      // Everyone answered, so results may already be showing.
      if (!(await next.isVisible())) {
        await host.getByTestId("close-kwestion").click({ timeout: 5000 }).catch(() => {});
      }
      await next.waitFor();
      await player.getByTestId("player-result").waitFor();
    });
    if (first) {
      await host.waitForTimeout(500);
      await scan(host, "host (results)");
      await scan(player, "player (results)");
    }
    const last = (await next.getAttribute("data-last")) !== null;
    await next.click();
    if (last) break;
  }

  await step("final", async () => {
    await host.getByTestId("final-results").waitFor();
    await player.getByTestId("final-results").waitFor();
  });
  await scan(host, "host (final)");
  await scan(player, "player (final)");
}
