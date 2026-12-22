// ActionHub's web UI: the theme toggle, the Runs page's refresh, and live progress and output on a run's page.
// A schedule's form shows only the time fields its frequency uses.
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

  // Refresh: a page with [data-reload-ms] loads itself again that often, but not while a form that holds it back is in
  // use: the focus is in it, or something in it was changed.
  function changed(field) {
    if (field.type === "checkbox" || field.type === "radio") { return field.checked !== field.defaultChecked; }
    if (field.options) {
      var first = Array.prototype.findIndex.call(field.options, function (option) { return option.defaultSelected; });
      return field.selectedIndex !== Math.max(first, 0);
    }
    return "defaultValue" in field && field.value !== field.defaultValue;
  }

  function inUse(form) { return form.contains(document.activeElement) || Array.from(form.elements).some(changed); }

  var reloading = document.querySelector("[data-reload-ms]");
  if (reloading) {
    window.setInterval(function () {
      if (!Array.from(document.querySelectorAll("[data-hold-reload]")).some(inUse)) { window.location.reload(); }
    }, Number(reloading.dataset.reloadMs));
  }

  // A schedule's form: [data-for] names the frequencies a field is for.
  document.querySelectorAll("[data-every]").forEach(function (every) {
    function show() {
      every.form.querySelectorAll("[data-for]").forEach(function (field) {
        field.hidden = field.dataset.for.split(" ").indexOf(every.value) < 0;
        // A hidden field isn't sent, and can't stop the form with a value the user no longer sees.
        field.querySelectorAll("input").forEach(function (input) { input.disabled = field.hidden; });
      });
    }
    every.addEventListener("change", show);
    window.addEventListener("pageshow", show);  // the browser may have restored another choice
    show();
  });

  // Output: each stream's box starts at its end, where the latest lines are. A page that reloads itself (below) keeps
  // which streams are open and where each [data-keep] box was scrolled to, for this tab only.
  var KEPT = "kept:" + window.location.pathname;

  function atEnd(box) { return box.scrollHeight - box.scrollTop - box.clientHeight < 5; }
  function toEnd(box) { box.scrollTop = box.scrollHeight; }

  function keepView() {
    var kept = {};
    document.querySelectorAll("[data-keep]").forEach(function (part) {
      kept[part.dataset.keep] = part.tagName === "DETAILS" ? { open: part.open }
        : { top: part.scrollTop, end: atEnd(part) };
    });
    try { sessionStorage.setItem(KEPT, JSON.stringify(kept)); } catch (e) { /* private mode: not kept */ }
  }

  function restoreView() {
    var kept = {};
    try {
      kept = JSON.parse(sessionStorage.getItem(KEPT)) || {};
      sessionStorage.removeItem(KEPT);
    } catch (e) { /* private mode, nothing kept */ }
    document.querySelectorAll("[data-keep]").forEach(function (part) {
      var was = kept[part.dataset.keep];
      if (part.tagName === "DETAILS") {
        if (was) { part.open = was.open; }
        var open = part.open;  // a stream that starts open fires "toggle" too, once the page has loaded
        part.addEventListener("toggle", function () {
          if (part.open && !open) { toEnd(part.querySelector("pre")); }
          open = part.open;
        });
      } else if (was && !was.end) {
        part.scrollTop = was.top;
      } else if (was || part.classList.contains("output")) {
        toEnd(part);
      }
    });
  }

  restoreView();

  // Progress: while the run is queued or running, fetch its panel and output again every few seconds. When the run's
  // status changes (it starts, or ends), reload the whole page once, for its heading, buttons, result and steps.
  var panel = document.querySelector("[data-progress-url]");
  if (!panel || panel.dataset.finished === "true") { return; }
  var every = Number(panel.dataset.pollMs || 2000);

  function updateProgress(fresh) {
    if (fresh.innerHTML === panel.innerHTML) { return; }
    var log = panel.querySelector(".log");
    var top = log ? log.scrollTop : 0;
    var follow = top > 0 && atEnd(log);
    panel.innerHTML = fresh.innerHTML;
    log = panel.querySelector(".log");
    if (log) { if (follow) { toEnd(log); } else { log.scrollTop = top; } }
  }

  // Only what changed is replaced, in place. A box the user scrolled up in keeps its text until they scroll back to
  // its end, so what they're reading doesn't move away. The sidebar's worker line is such a part too.
  function updateParts(holder) {
    document.querySelectorAll("[data-part]").forEach(function (part) {
      var fresh = holder.querySelector('[data-part="' + part.dataset.part + '"]');
      if (!fresh || fresh.innerHTML === part.innerHTML) { return; }
      var box = part.classList.contains("output");
      if (box && !atEnd(part)) { return; }
      if (box) {
        part.textContent = fresh.textContent;
        part.hidden = fresh.hidden;
        toEnd(part);
      } else {
        part.innerHTML = fresh.innerHTML;
      }
    });
  }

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
        if (fresh.dataset.status !== panel.dataset.status) { keepView(); window.location.reload(); return; }
        updateProgress(fresh);
        updateParts(holder);
        window.setTimeout(poll, every);
      })
      .catch(function () { window.setTimeout(poll, every * 3); });
  }

  window.setTimeout(poll, every);
})();
