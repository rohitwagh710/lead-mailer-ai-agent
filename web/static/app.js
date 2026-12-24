// Small helpers only. No inline scripts (the Content Security Policy forbids them).
(function () {
  // "Are you sure?" for destructive buttons: <button data-confirm="...">
  document.addEventListener("click", function (e) {
    var el = e.target.closest("[data-confirm]");
    if (el && !window.confirm(el.getAttribute("data-confirm"))) e.preventDefault();
  });

  // select-all checkbox in tables
  var all = document.querySelector("[data-select-all]");
  if (all) {
    all.addEventListener("change", function () {
      document.querySelectorAll("input[name=ids]").forEach(function (c) { c.checked = all.checked; });
    });
  }

  // show / hide a password field
  document.querySelectorAll("[data-toggle-password]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var input = document.getElementById(btn.getAttribute("data-toggle-password"));
      var show = input.type === "password";
      input.type = show ? "text" : "password";
      btn.textContent = show ? "Hide" : "Show";
    });
  });

  // copy text: <button data-copy="element-id">
  document.querySelectorAll("[data-copy]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var text = document.getElementById(btn.getAttribute("data-copy")).textContent;
      navigator.clipboard.writeText(text).then(function () {
        var old = btn.textContent;
        btn.textContent = "Copied";
        setTimeout(function () { btn.textContent = old; }, 1500);
      });
    });
  });

  // prevent double submit
  document.querySelectorAll("form[data-once]").forEach(function (form) {
    form.addEventListener("submit", function () {
      form.querySelectorAll("button[type=submit]").forEach(function (b) {
        setTimeout(function () { b.disabled = true; b.textContent = b.getAttribute("data-busy") || "Working..."; }, 0);
      });
    });
  });

  // live job log
  var job = document.querySelector("[data-job-url]");
  if (job) {
    var url = job.getAttribute("data-job-url");
    var log = document.getElementById("job-log");
    var status = document.getElementById("job-status");
    var summary = document.getElementById("job-summary");
    var poll = function () {
      fetch(url, { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (d) {
        var atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 20;
        log.textContent = d.log || "Waiting to start...";
        if (atBottom) log.scrollTop = log.scrollHeight;
        status.textContent = d.status.charAt(0).toUpperCase() + d.status.slice(1);
        status.className = "tag " + d.status;
        if (d.summary) { summary.textContent = d.summary; summary.classList.remove("hidden"); }
        if (d.status === "queued" || d.status === "running") setTimeout(poll, 2500);
        else document.querySelectorAll("[data-while-running]").forEach(function (x) { x.classList.add("hidden"); });
      }).catch(function () { setTimeout(poll, 5000); });
    };
    poll();
  }
})();
