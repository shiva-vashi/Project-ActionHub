// The theme toggle, on every page.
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
})();
