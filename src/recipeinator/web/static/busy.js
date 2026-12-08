// Slow uploads: say so, and stop a second click from queueing the same work again.
document.addEventListener("submit", function (event) {
  var message = event.target.getAttribute("data-busy");
  if (!message) return;
  var button = event.target.querySelector("button[type=submit], button:not([type])");
  if (!button || button.disabled) { event.preventDefault(); return; }
  var note = document.createElement("p");
  note.setAttribute("role", "status");
  note.textContent = message;
  event.target.appendChild(note);
  var started = Date.now();
  setInterval(function () { button.textContent = "Reading… " + Math.round((Date.now() - started) / 1000) + " s"; }, 1000);
  setTimeout(function () { button.disabled = true; }, 0);
});
window.addEventListener("pageshow", function (event) { if (event.persisted) location.reload(); });
