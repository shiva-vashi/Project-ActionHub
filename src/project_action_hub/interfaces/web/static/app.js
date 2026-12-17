// ActionHub's web UI: the theme toggle, and live progress on a run's page.
(function () {
  "use strict";

  // Theme: light, dark, or (no choice stored) the system's preference.
  function currentTheme() {
    var chosen = document.documentElement.dataset.theme;
    if (chosen) { return chosen; }
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }

  document.querySelectorAll("[data-theme-toggle]").forEach(function (button) {
    button.textContent = currentTheme() === "dark" ? "Light theme" : "Dark theme";
    button.addEventListener("click", function () {
      var next = currentTheme() === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      try { localStorage.setItem("theme", next); } catch (e) { /* private mode: not remembered */ }
      button.textContent = next === "dark" ? "Light theme" : "Dark theme";
    });
  });

  // Progress: while the run is queued or running, fetch its panel again every few seconds. When the run's status
  // changes (it starts, or ends), reload the whole page once, for its heading, buttons, result and steps.
  var panel = document.querySelector("[data-progress-url]");
  if (!panel || panel.dataset.finished === "true") { return; }
  var every = Number(panel.dataset.pollMs || 2000);

  function poll() {
    fetch(panel.dataset.progressUrl, { headers: { "Accept": "text/html" }, cache: "no-store" })
      .then(function (response) {
        if (!response.ok) { throw new Error("HTTP " + response.status); }
        return response.text();
      })
      .then(function (html) {
        var holder = document.createElement("div");
        holder.innerHTML = html;
        var fresh = holder.querySelector("[data-progress-url]");
        if (!fresh) { return; }
        if (fresh.dataset.status !== panel.dataset.status) { window.location.reload(); return; }
        panel.innerHTML = fresh.innerHTML;
        window.setTimeout(poll, every);
      })
      .catch(function () { window.setTimeout(poll, every * 3); });
  }

  window.setTimeout(poll, every);
})();
