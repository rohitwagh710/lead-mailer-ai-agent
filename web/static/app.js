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

  // dismiss flash messages
  document.querySelectorAll("[data-dismiss]").forEach(function (b) {
    b.addEventListener("click", function () { b.closest(".flash").remove(); });
  });

  // mobile sidebar
  var menu = document.querySelector("[data-menu]");
  var side = document.getElementById("sidebar");
  if (menu && side) {
    var scrim = null;
    var close = function () { side.classList.remove("open"); if (scrim) { scrim.remove(); scrim = null; } };
    menu.addEventListener("click", function () {
      side.classList.add("open");
      scrim = document.createElement("div");
      scrim.className = "scrim";
      scrim.addEventListener("click", close);
      document.body.appendChild(scrim);
    });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape") close(); });
  }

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
        status.className = "tag " + (d.status === "done" ? "done-job" : d.status);
        if (d.summary) {
          summary.textContent = d.summary;
          summary.classList.remove("hidden");
          summary.classList.toggle("success", d.status === "done");
        }
        if (d.status === "queued" || d.status === "running") setTimeout(poll, 2500);
        else document.querySelectorAll("[data-while-running]").forEach(function (x) { x.classList.add("hidden"); });
      }).catch(function () { setTimeout(poll, 5000); });
    };
    poll();
  }

  // ---------------------------------------------------------------- public website
  var header = document.querySelector("[data-header]");
  if (header) {
    var onScroll = function () { header.classList.toggle("scrolled", window.scrollY > 4); };
    window.addEventListener("scroll", onScroll, { passive: true });
    onScroll();
  }

  // mobile drawer
  var drawer = document.getElementById("drawer");
  var opener = document.querySelector("[data-drawer-open]");
  if (drawer && opener) {
    var closeDrawer = function () {
      drawer.hidden = true;
      document.body.classList.remove("no-scroll");
      opener.setAttribute("aria-expanded", "false");
      opener.focus();
    };
    opener.addEventListener("click", function () {
      drawer.hidden = false;
      document.body.classList.add("no-scroll");
      opener.setAttribute("aria-expanded", "true");
      var first = drawer.querySelector("a, button");
      if (first) first.focus();
    });
    drawer.addEventListener("click", function (e) {
      if (e.target === drawer || e.target.closest("[data-drawer-close]")) closeDrawer();
    });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && !drawer.hidden) closeDrawer(); });
  }

  // product tour tabs (arrow keys move between tabs)
  document.querySelectorAll("[data-tabs]").forEach(function (box) {
    var tabs = Array.prototype.slice.call(box.querySelectorAll("[role=tab]"));
    var select = function (tab) {
      tabs.forEach(function (t) {
        var on = t === tab;
        t.setAttribute("aria-selected", on ? "true" : "false");
        t.tabIndex = on ? 0 : -1;
        document.getElementById(t.getAttribute("aria-controls")).hidden = !on;
      });
    };
    tabs.forEach(function (t, i) {
      t.addEventListener("click", function () { select(t); });
      t.addEventListener("keydown", function (e) {
        var j = e.key === "ArrowRight" ? i + 1 : e.key === "ArrowLeft" ? i - 1 : null;
        if (j === null) return;
        var next = tabs[(j + tabs.length) % tabs.length];
        select(next); next.focus(); e.preventDefault();
      });
    });
  });

  // "Try it" live email preview
  var tryForm = document.querySelector("[data-try]");
  if (tryForm) {
    var LINES = {
      "restaurant": ["hospitality and dining", "table bookings, event enquiries, supplier orders and review responses"],
      "dental clinic": ["private dental care", "appointment booking, patient reminders, treatment enquiries and recall letters"],
      "hotel": ["hospitality and guest stays", "booking enquiries, guest messages, housekeeping schedules and review replies"],
      "manufacturer": ["manufacturing and production", "order processing, quoting, production reporting and quality documentation"],
      "accountant": ["accounting and tax services", "client onboarding, document collection, deadline reminders and routine reporting"],
      "gym": ["fitness and memberships", "membership enquiries, class bookings, renewal reminders and member messages"]
    };
    var out = function (k) { return tryForm.closest(".try").querySelector('[data-out="' + k + '"]'); };
    var mark = out("line");
    var render = function () {
      var biz = tryForm.biz.value.trim() || "The Olive Tree";
      var me = tryForm.me.value.trim() || "Raj";
      var co = tryForm.co.value.trim() || "Vishverse AI";
      var l = LINES[tryForm.type.value];
      var slug = biz.toLowerCase().replace(/^the\s+/, "").replace(/[^a-z0-9]+/g, "") || "business";
      out("to").textContent = "hello@" + slug + ".co.uk";
      out("subject").textContent = "AI automation for " + biz;
      out("greet").textContent = "Hi " + biz + " team,";
      out("intro").textContent = "I came across " + biz + " and wanted to introduce myself. I'm the Tech Lead of " + co +
        ", a UK-based AI solutions company helping businesses improve efficiency through AI automation.";
      mark.textContent = "Given " + biz + "'s work in " + l[0] + ", I believe there could be opportunities to add value through AI automation of " + l[1] + ".";
      out("close").textContent = "We're a small, hands-on team that builds tailored solutions that deliver real value. I'd be keen to explore whether we could support " + biz + ".";
      out("sign").textContent = me + ", Tech Lead, " + co;
    };
    tryForm.addEventListener("submit", function (e) { e.preventDefault(); });
    tryForm.addEventListener("input", render);
    tryForm.type.addEventListener("change", function () {
      render(); mark.classList.add("flash-on"); setTimeout(function () { mark.classList.remove("flash-on"); }, 400);
    });
    render();
  }

  // reveal sections as they scroll into view (skips what is already visible)
  if ("IntersectionObserver" in window && !window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) { if (en.isIntersecting) { en.target.classList.add("in"); io.unobserve(en.target); } });
    }, { rootMargin: "0px 0px -8% 0px" });
    document.querySelectorAll(".reveal").forEach(function (el) {
      if (el.getBoundingClientRect().top < window.innerHeight) return;
      el.classList.add("pending"); io.observe(el);
    });
  }
})();
