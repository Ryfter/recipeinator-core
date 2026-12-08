// Heads-up cooking. Arrow keys move, Enter (a pinch on display glasses) presses. Follows the shared cook session,
// so a phone, an agent or a voice shortcut can turn the page.
(function () {
  var csrf = document.body.dataset.csrf;
  var pick = document.getElementById("hud-pick");
  var step = document.getElementById("hud-step");
  var current = null;
  var seen = -1;

  function say(words) {
    if (!window.speechSynthesis) return;
    speechSynthesis.cancel();
    speechSynthesis.speak(new SpeechSynthesisUtterance(words));
  }

  function show(session) {
    var fresh = !session ? !current : session.version === seen;
    current = session;
    pick.hidden = !!session;
    step.hidden = !session;
    if (!session) { if (!fresh || !pick.contains(document.activeElement)) focusFirst(pick); seen = -1; return; }
    if (fresh) return;
    var spoken = seen !== -1;
    seen = session.version;
    document.getElementById("hud-title").textContent = session.title;
    document.getElementById("hud-count").textContent = session.number + " / " + session.total;
    var text = document.getElementById("hud-text");
    text.textContent = session.text;
    text.classList.toggle("long", session.text.length > 220);
    text.scrollTop = 0;
    document.querySelector("#hud-bar i").style.width = (100 * session.number / session.total) + "%";
    if (!step.contains(document.activeElement)) document.getElementById("hud-next").focus();
    offerTimer(session.text);
    if (spoken) say(session.text);
  }

  // A step that names a time ("simmer 20 minutes", "1 hour") offers a countdown. Timers keep running across steps.
  var timers = [];
  function offerTimer(words) {
    var button = document.getElementById("hud-timer");
    var found = /(\d+)(?:\s*(?:-|to)\s*\d+)?\s*(hours?|hrs?|minutes?|mins?)\b/i.exec(words);
    button.hidden = !found;
    if (!found) return;
    var minutes = Number(found[1]) * (/^h/i.test(found[2]) ? 60 : 1);
    button.dataset.minutes = minutes;
    button.textContent = "Start " + minutes + " min timer";
  }
  document.getElementById("hud-timer").addEventListener("click", function (event) {
    timers.push({ minutes: Number(event.target.dataset.minutes), ends: Date.now() + 60000 * event.target.dataset.minutes });
    tick();
  });
  function tick() {
    timers = timers.filter(function (timer) {
      if (timer.ends > Date.now()) return true;
      say(timer.minutes + " minute timer is done.");
      return false;
    });
    document.getElementById("hud-running").textContent = timers.map(function (timer) {
      var left = Math.ceil((timer.ends - Date.now()) / 1000);
      return Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0");
    }).join("   ");
  }
  setInterval(tick, 1000);

  function focusFirst(box) { var button = box.querySelector("button"); if (button) button.focus(); }

  function refresh() {
    fetch("/cook-session", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (data) { show(data.session); })
      .catch(function () {});
  }

  function post(path, fields) {
    var body = new FormData();
    body.set("csrf_token", csrf);
    Object.keys(fields).forEach(function (key) { body.set(key, fields[key]); });
    return fetch(path, { method: "POST", body: body }).then(function (r) { return r.json(); });
  }

  function go(to) {
    if (!current) return;
    var number = Math.max(0, Math.min(current.total - 1, current.step + to));
    post("/cook-session", { recipe_id: current.recipe_id, step: number }).then(function (d) { show(d.session); });
  }

  pick.addEventListener("click", function (event) {
    var id = event.target.dataset.recipe;
    if (id) post("/cook-session", { recipe_id: id, step: 0 }).then(function (d) { show(d.session); if (d.session) say(d.session.text); });
  });
  document.getElementById("hud-back").addEventListener("click", function () { go(-1); });
  document.getElementById("hud-next").addEventListener("click", function () { go(1); });
  document.getElementById("hud-say").addEventListener("click", function () { if (current) say(current.text); });
  document.getElementById("hud-stop").addEventListener("click", function () {
    post("/cook-session/stop", {}).then(function () { show(null); });
  });

  // Up and down walk the buttons; left and right turn the page while cooking.
  document.addEventListener("keydown", function (event) {
    if (event.target.tagName === "INPUT" && event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
    if (current && (event.key === "ArrowLeft" || event.key === "ArrowRight")) {
      event.preventDefault();
      go(event.key === "ArrowRight" ? 1 : -1);
      return;
    }
    if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
    var items = Array.prototype.filter.call(document.querySelectorAll("button, input[type=text]"), function (el) { return el.offsetParent; });
    if (!items.length) return;
    event.preventDefault();
    var at = items.indexOf(document.activeElement);
    items[(at + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length].focus();
  });

  var ask = document.getElementById("hud-ask");
  if (ask) ask.addEventListener("submit", function (event) {
    event.preventDefault();
    var words = ask.text.value.trim();
    if (!words) return;
    var answer = document.getElementById("hud-answer");
    answer.textContent = "Thinking…";
    ask.text.value = "";
    post("/ask", { text: words }).then(function (data) { answer.textContent = data.reply; say(data.reply); refresh(); });
  });

  refresh();
  setInterval(refresh, 2000);
})();
