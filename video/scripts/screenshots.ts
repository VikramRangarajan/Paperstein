// Capture the app screenshots the demo scenes use, from a running frontend.
// Usage: PAPERSTEIN_WEB=http://localhost:8080 PAPERSTEIN_USER=alice PAPERSTEIN_PASSWORD=... \
//   PAPERSTEIN_PROJECT=<project id to feature> npm run screenshots
import puppeteer from "puppeteer";

const web = process.env.PAPERSTEIN_WEB ?? "http://localhost:8080";
const out = "public/img/";
const browser = await puppeteer.launch();
const page = await browser.newPage();
await page.setViewport({ width: 1600, height: 900, deviceScaleFactor: 1.2 });
const settle = () => new Promise((r) => setTimeout(r, 1500));
// The site-wide notice is real but distracting in a video.
const hideBanner = () => page.addStyleTag({ content: ".banner-warning{display:none!important}" });

await page.goto(`${web}/login`, { waitUntil: "networkidle0" });
// The app shows a loading screen first and then renders the form, so wait for it.
await page.waitForSelector("form input[autocomplete=username]");
await page.type("input[autocomplete=username]", process.env.PAPERSTEIN_USER ?? "alice");
await page.type("input[type=password]", process.env.PAPERSTEIN_PASSWORD ?? "paperstein");
await page.keyboard.press("Enter");
await page.waitForFunction(() => !location.pathname.startsWith("/login"), { timeout: 60000 });
await page.waitForNetworkIdle();
await settle();
await hideBanner();
await page.screenshot({ path: `${out}feed.png` });

const project = process.env.PAPERSTEIN_PROJECT
  ? `/projects/${process.env.PAPERSTEIN_PROJECT}`
  : await page.$eval("a[href^='/projects/']", (a) => a.getAttribute("href"));
await page.goto(`${web}${project}`, { waitUntil: "networkidle0" });
await settle();
await hideBanner();
await page.screenshot({ path: `${out}project-top.png` });
const cards = await page.$$("section.card");
await cards[1]?.screenshot({ path: `${out}results.png` });

await page.goto(`${web}/knowledge`);
await settle();
// /knowledge redirects to the team's knowledge base when the user has one team,
// and lists the teams to choose from otherwise.
if (!/\/teams\/.+\/knowledge/.test(new URL(page.url()).pathname)) {
  const kb = await page.$$eval("a", (as) =>
    as.map((a) => a.getAttribute("href") ?? "").filter((h) => /\/teams\/.+\/knowledge/.test(h)),
  );
  if (kb.length > 0) await page.goto(`${web}${kb[kb.length - 1]}`);
}
await new Promise((r) => setTimeout(r, 3000));
await hideBanner();
await page.screenshot({ path: `${out}kb.png` });
await browser.close();
console.log("wrote", out);
