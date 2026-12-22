// A schedule's form shows only the time fields its frequency uses.
(function () {
  "use strict";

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
})();
