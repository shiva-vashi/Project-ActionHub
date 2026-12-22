// Pages that load themselves again, such as the Runs page.
(function () {
  "use strict";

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
})();
