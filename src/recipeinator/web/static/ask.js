// The Ask page: type or talk, hear the answer. Works with any speaker or headset, including audio glasses.
(function () {
  var form = document.getElementById("ask-form");
  var text = document.getElementById("ask-text");
  var log = document.getElementById("ask-log");
  var speak = document.getElementById("ask-speak");
  var loop = document.getElementById("ask-loop");
  var mic = document.getElementById("ask-mic");
  var history = [];
  var busy = false;

  speak.checked = localStorage.getItem("ask_speak") === "1";
  speak.addEventListener("change", function () { localStorage.setItem("ask_speak", speak.checked ? "1" : "0"); });

  function add(kind, words) {
    var line = document.createElement("p");
    line.className = "ask-" + kind;
    line.textContent = words;
    log.appendChild(line);
    line.scrollIntoView({ block: "nearest" });
    return line;
  }

  function say(words, then) {
    if (!speak.checked || !window.speechSynthesis) { then(); return; }
    speechSynthesis.cancel();
    var utterance = new SpeechSynthesisUtterance(words);
    utterance.onend = utterance.onerror = then;
    speechSynthesis.speak(utterance);
  }

  function send(words) {
    words = words.trim();
    if (!words || busy) return;
    busy = true;
    add("you", words);
    var waiting = add("reply", "Thinking…");
    var body = new FormData(form);
    body.set("text", words);
    body.set("history", JSON.stringify(history));
    text.value = "";
    fetch("/ask", { method: "POST", body: body })
      .then(function (response) { if (!response.ok) throw new Error(); return response.json(); })
      .then(function (answer) {
        waiting.textContent = answer.reply;
        (answer.did || []).forEach(function (change) { add("did", "Done: " + change); });
        history.push({ role: "user", content: words }, { role: "assistant", content: answer.reply });
        history = history.slice(-6);
        busy = false;
        say(answer.reply, function () { if (loop && loop.checked) listen(); });
      })
      .catch(function () { waiting.textContent = "That did not go through. Reload the page and try again."; busy = false; });
  }

  form.addEventListener("submit", function (event) { event.preventDefault(); send(text.value); });
  document.getElementById("ask-ideas").addEventListener("click", function (event) {
    if (event.target.tagName === "BUTTON") send(event.target.textContent);
  });

  var Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  var listening = false;
  function listen() {
    if (!Recognition || listening || busy) return;
    var recognition = new Recognition();
    var heard = false;
    listening = true;
    mic.textContent = "Listening…";
    recognition.onresult = function (event) { heard = true; listening = false; send(event.results[0][0].transcript); };
    recognition.onend = function () {
      listening = false;
      mic.textContent = "Talk";
      if (!heard && loop.checked) setTimeout(listen, 400);
    };
    recognition.onerror = function (event) { if (event.error === "not-allowed") loop.checked = false; };
    recognition.start();
  }
  if (Recognition && window.isSecureContext) {
    mic.hidden = false;
    document.getElementById("ask-hands").hidden = false;
    mic.addEventListener("click", function () { speak.checked = true; listen(); });
    loop.addEventListener("change", function () { if (loop.checked) { speak.checked = true; listen(); } });
  } else {
    document.getElementById("ask-note").hidden = false;
  }
})();
