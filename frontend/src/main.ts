import { greeting } from "./greeting.ts";

const app = document.querySelector<HTMLDivElement>("#app");

if (app) {
  const banner = document.createElement("h1");
  banner.textContent = greeting("");
  app.appendChild(banner);
}
