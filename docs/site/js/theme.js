/* Theme toggle. The page follows the system colour scheme until the visitor
   picks one; the choice is kept in localStorage when it is available. */
(function () {
  var root = document.documentElement;
  var KEY = "pinwheel-theme";
  try {
    var saved = localStorage.getItem(KEY);
    if (saved === "light" || saved === "dark") root.setAttribute("data-theme", saved);
  } catch (e) { /* storage blocked: follow the system */ }

  function effective() {
    var t = root.getAttribute("data-theme");
    if (t) return t;
    return window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  function announce() { window.dispatchEvent(new Event("themechange")); }

  document.addEventListener("DOMContentLoaded", function () {
    var btn = document.getElementById("theme-toggle");
    if (btn) {
      btn.addEventListener("click", function () {
        var next = effective() === "dark" ? "light" : "dark";
        root.setAttribute("data-theme", next);
        try { localStorage.setItem(KEY, next); } catch (e) { /* ignore */ }
        btn.setAttribute("aria-label", "Switch to " + (next === "dark" ? "light" : "dark") + " theme");
        announce();
      });
      btn.setAttribute("aria-label", "Switch to " + (effective() === "dark" ? "light" : "dark") + " theme");
    }
  });
  if (window.matchMedia) {
    var mq = matchMedia("(prefers-color-scheme: dark)");
    var h = function () { if (!root.getAttribute("data-theme")) announce(); };
    if (mq.addEventListener) mq.addEventListener("change", h); else if (mq.addListener) mq.addListener(h);
  }
})();
