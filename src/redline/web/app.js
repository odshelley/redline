import { renderHome } from "./home.js";
import { renderReview } from "./review.js";
import { report } from "./api.js";

// Anything that goes wrong in the page is reported to the server's client.log.
window.addEventListener("error", (e) => report(e.message, `${e.filename || ""}:${e.lineno || ""}`));
window.addEventListener("unhandledrejection", (e) => report(`unhandled: ${e.reason && (e.reason.stack || e.reason.message || e.reason)}`, "promise"));

let dispose = null;

function route() {
  if (dispose) dispose();
  const app = document.getElementById("app");
  app.replaceChildren();
  const match = location.hash.match(/^#\/review\/([^?]+)/);
  dispose = match ? renderReview(app, decodeURIComponent(match[1])) : renderHome(app);
}

window.addEventListener("hashchange", route);
route();
