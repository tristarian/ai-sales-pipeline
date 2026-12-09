/* Small vanilla helpers: board drag, citation pop-ups, flag acknowledgement, copy. No framework. */
(function () {
  "use strict";
  // htmx 2 does not swap 4xx answers by default; the screens answer 409/422/429 with a page that explains why.
  document.addEventListener("htmx:beforeSwap", function (e) {
    var s = e.detail.xhr.status;
    var ct = e.detail.xhr.getResponseHeader("Content-Type") || "";
    if (!/text\/html/.test(ct)) { return; }
    if (s === 409 || s === 422 || s === 429 || s === 401 || s === 403 || s === 404) {
      if (e.detail.xhr.getResponseHeader("HX-Redirect")) { return; }
      e.detail.shouldSwap = true;
      e.detail.isError = false;
    }
  });

  // ---- citation pop-ups
  document.addEventListener("click", function (e) {
    var cite = e.target.closest(".cite");
    document.querySelectorAll(".cite.open").forEach(function (c) {
      if (c !== cite) { c.classList.remove("open"); c.setAttribute("aria-expanded", "false"); }
    });
    if (cite && !e.target.closest(".pop")) {
      var open = cite.classList.toggle("open");
      cite.setAttribute("aria-expanded", open ? "true" : "false");
    }
  });
  document.addEventListener("keydown", function (e) {
    if ((e.key === "Enter" || e.key === " ") && e.target.classList && e.target.classList.contains("cite")) {
      e.preventDefault();
      e.target.click();
    }
  });

  // ---- acknowledge flags -> approve
  document.addEventListener("change", function (e) {
    var box = e.target.closest("input[data-gate]");
    if (!box) { return; }
    var btn = document.querySelector(box.getAttribute("data-gate"));
    var hint = document.querySelector(box.getAttribute("data-hint"));
    if (btn) { btn.disabled = !box.checked; btn.classList.toggle("dis", !box.checked); }
    if (hint) { hint.hidden = box.checked; }
  });

  // ---- copy the open questions as an email draft
  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-copy-questions]");
    if (!b) { return; }
    var items = document.querySelectorAll(b.getAttribute("data-copy-questions") + " li");
    var text = "Hello,\n\nA few details would help us finish your proposal:\n\n" +
      Array.prototype.map.call(items, function (li, i) { return (i + 1) + ". " + li.textContent.trim(); }).join("\n") +
      "\n\nThank you.";
    if (navigator.clipboard) { navigator.clipboard.writeText(text); }
  });

  // ---- board drag and drop: pointer events; the drop POSTs the new stage through htmx
  var drag = null;
  function csrf() {
    var h = document.body.getAttribute("hx-headers");
    try { return JSON.parse(h)["X-CSRF-Token"]; } catch (err) { return ""; }
  }
  function stackAt(x) {
    var cols = document.querySelectorAll("#board .bc");
    for (var i = 0; i < cols.length; i++) {
      var r = cols[i].getBoundingClientRect();
      if (x >= r.left && x <= r.right) { return cols[i]; }
    }
    return null;
  }
  document.addEventListener("pointerdown", function (e) {
    var card = e.target.closest("#board .dc");
    if (!card || e.button !== 0) { return; }
    drag = { card: card, id: card.getAttribute("data-deal"), from: card.closest(".bc").getAttribute("data-stage"),
             sx: e.clientX, sy: e.clientY, started: false, ghost: null, slot: null, to: null };
  });
  document.addEventListener("pointermove", function (e) {
    if (!drag) { return; }
    var main = document.querySelector("main.main");
    if (!drag.started) {
      if (Math.abs(e.clientX - drag.sx) + Math.abs(e.clientY - drag.sy) < 6) { return; }
      drag.started = true;
      var box = drag.card.getBoundingClientRect();
      drag.dx = drag.sx - box.left; drag.dy = drag.sy - box.top;
      drag.ghost = drag.card.cloneNode(true);
      drag.ghost.classList.add("drag");
      drag.ghost.removeAttribute("data-deal");
      main.appendChild(drag.ghost);
      drag.slot = document.createElement("div");
      drag.slot.className = "slot";
      document.body.classList.add("dragging");
    }
    var m = main.getBoundingClientRect();
    drag.ghost.style.left = (e.clientX - drag.dx - m.left + main.scrollLeft) + "px";
    drag.ghost.style.top = (e.clientY - drag.dy - m.top + main.scrollTop) + "px";
    var col = stackAt(e.clientX);
    if (!col) { return; }
    var stack = col.querySelector(".stack");
    var before = null;
    var cards = stack.querySelectorAll(".dc");
    for (var i = 0; i < cards.length; i++) {
      var r = cards[i].getBoundingClientRect();
      if (e.clientY < r.top + r.height / 2) { before = cards[i]; break; }
    }
    stack.insertBefore(drag.slot, before);
    drag.to = col.getAttribute("data-stage");
  });
  var justDragged = false;
  document.addEventListener("click", function (e) {
    var card = e.target.closest("#board .dc");
    if (card && !justDragged && card.getAttribute("data-deal")) {
      window.location.assign("/deals/" + encodeURIComponent(card.getAttribute("data-deal")));
    }
  });
  function finish(e, cancelled) {
    if (!drag) { return; }
    var d = drag; drag = null;
    if (!d.started) { return; }
    justDragged = true;
    setTimeout(function () { justDragged = false; }, 80);
    document.body.classList.remove("dragging");
    if (d.ghost) { d.ghost.remove(); }
    if (d.slot) { d.slot.remove(); }
    if (cancelled || !d.to || d.to === d.from) { return; }
    if (window.htmx) {
      window.htmx.ajax("POST", "/deals/" + encodeURIComponent(d.id) + "/stage",
        { target: "#board", swap: "outerHTML", values: { stage: d.to, csrf_token: csrf() } })
        .catch(function () { window.location.reload(); });
    }
  }
  document.addEventListener("pointerup", function (e) { finish(e, false); });
  document.addEventListener("pointercancel", function (e) { finish(e, true); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") { finish(e, true); } });
  // a drag that ends on a card must not also open it
  document.addEventListener("htmx:responseError", function (e) {
    if (e.detail.pathInfo && /\/stage$/.test(e.detail.pathInfo.requestPath)) { window.location.reload(); }
  });
})();
