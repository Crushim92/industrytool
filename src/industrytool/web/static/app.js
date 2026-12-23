// Small progressive enhancements; every page also works without JavaScript.
(function () {
  "use strict";

  // Keep the current filters when a POST form redirects back to the table.
  function addBack(root) {
    root.querySelectorAll("form[method=post]").forEach(function (form) {
      if (!form.querySelector("input[name=back]")) {
        var input = document.createElement("input");
        input.type = "hidden";
        input.name = "back";
        input.value = location.pathname === "/" ? location.search.replace(/^\?/, "") : "";
        form.appendChild(input);
      }
    });
  }
  addBack(document);

  // Forms that ask first. The question is in data-confirm, never in inline script,
  // so names typed by the user (projects, sites) can't run as code.
  document.addEventListener("submit", function (e) {
    var question = e.target.getAttribute && e.target.getAttribute("data-confirm");
    if (question && !window.confirm(question)) e.preventDefault();
  });

  // Re-apply filters as they change. Ticks inside a dropdown apply when it closes,
  // so several can be picked at once; the search box applies after a short pause.
  var filters = document.getElementById("filters");
  if (filters) {
    var dirty = false;
    filters.addEventListener("change", function (e) {
      if (e.target.closest("details.dropdown")) { dirty = true; return; }
      if (e.target.type === "checkbox" || e.target.type === "number") filters.submit();
    });
    filters.querySelectorAll("details.dropdown").forEach(function (d) {
      d.addEventListener("toggle", function () {
        if (d.open) {
          filters.querySelectorAll("details.dropdown[open]").forEach(function (o) {
            if (o !== d) o.open = false;
          });
        } else if (dirty) {
          filters.submit();
        }
      });
    });
    document.addEventListener("click", function (e) {
      filters.querySelectorAll("details.dropdown[open]").forEach(function (o) {
        if (!o.contains(e.target)) o.open = false;
      });
    });
    document.addEventListener("keydown", function (e) {
      if (e.key !== "Escape") return;
      filters.querySelectorAll("details.dropdown[open]").forEach(function (o) { o.open = false; });
    });
    var search = filters.querySelector("input[type=search]");
    if (search) {
      var end = search.value.length;
      search.setSelectionRange(end, end);
      var timer = null;
      search.addEventListener("input", function () {
        clearTimeout(timer);
        timer = setTimeout(function () { filters.submit(); }, 500);
      });
    }
  }

  // Runs per row: submit on change; "Other…" asks for a number. Keep the scroll
  // position across the reload so the row stays where it was.
  document.addEventListener("change", function (e) {
    var select = e.target.closest("select.runs");
    if (!select) return;
    if (select.value === "other") {
      var answer = window.prompt("Runs to cost this item at:", "");
      var runs = parseInt(answer || "", 10);
      if (!(runs >= 1)) { select.form.reset(); return; }
      var option = document.createElement("option");
      option.value = String(runs);
      select.appendChild(option);
      select.value = option.value;
    }
    sessionStorage.setItem("scrollY", String(window.scrollY));
    select.form.submit();
  });
  var savedScroll = sessionStorage.getItem("scrollY");
  if (savedScroll !== null) {
    sessionStorage.removeItem("scrollY");
    window.scrollTo(0, parseInt(savedScroll, 10));
  }

  // Expand a row into its build tree.
  document.addEventListener("click", function (e) {
    var button = e.target.closest("button.expand");
    if (!button) return;
    e.preventDefault();
    var row = button.closest("tr");
    var next = row.nextElementSibling;
    if (next && next.classList.contains("detail-row")) {
      next.remove();
      button.classList.remove("open");
      button.textContent = "▸";
      return;
    }
    var detail = document.createElement("tr");
    detail.className = "detail-row";
    var cell = document.createElement("td");
    cell.colSpan = row.children.length;
    cell.textContent = "Loading…";
    detail.appendChild(cell);
    row.after(detail);
    button.classList.add("open");
    button.textContent = "▾";
    fetch("/item/" + button.dataset.id)
      .then(function (r) { return r.text(); })
      .then(function (html) { cell.innerHTML = html; addBack(cell); })
      .catch(function () { cell.textContent = "Could not load the build tree."; });
  });

  // While a background job runs, poll and reload the page when it finishes.
  var jobs = document.getElementById("jobs");
  if (jobs && jobs.querySelector(".job")) {
    var timer = setInterval(function () {
      fetch("/api/status").then(function (r) { return r.json(); }).then(function (s) {
        var running = ["evaluate", "prices", "sde"].filter(function (k) { return s[k].running; });
        if (!running.length) {
          clearInterval(timer);
          if (!document.querySelector("tr.detail-row")) location.reload();
          return;
        }
        jobs.replaceChildren.apply(jobs, running.map(function (k) {
          var j = s[k];
          var span = document.createElement("span");
          span.className = "job";
          span.textContent = j.message + (j.total ? " " + j.done + "/" + j.total : "") + "…";
          return span;
        }));
      });
    }, 1500);
  }
})();
