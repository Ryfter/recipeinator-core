"use strict";

function matchCommand(text) {
  if (typeof text !== "string") {
    return null;
  }
  var normalized = text
    .toLowerCase()
    .replace(/[^a-z0-9\s]+/g, " ")
    .replace(/\s+/g, " ")
    .replace(/^\s+|\s+$/g, "");
  if (!normalized) {
    return null;
  }
  var words = normalized.split(" ");
  var fillers = { "okay": true, "ok": true, "hey": true, "please": true };
  if (words.length > 0 && Object.prototype.hasOwnProperty.call(fillers, words[0])) {
    words = words.slice(1);
  }
  if (words.length > 0 && words[words.length - 1] === "please") {
    words = words.slice(0, words.length - 1);
  }
  if (!words.length) {
    return null;
  }
  if (words.length > 4) {
    var longPhrase = words.join(" ");
    if (longPhrase === "go to the next step") {
      return "next";
    }
    if (longPhrase === "go to the previous step") {
      return "back";
    }
    return null;
  }
  var phrase = words.join(" ");
  var commands = {
    "next": "next",
    "next step": "next",
    "go next": "next",
    "continue": "next",
    "go on": "next",
    "forward": "next",
    "next one": "next",
    "back": "back",
    "go back": "back",
    "previous": "back",
    "previous step": "back",
    "last step": "back",
    "step back": "back",
    "repeat": "repeat",
    "repeat that": "repeat",
    "again": "repeat",
    "say again": "repeat",
    "say that again": "repeat",
    "read it": "repeat",
    "read that": "repeat",
    "read it again": "repeat",
    "read step": "repeat",
    "start timer": "timer",
    "start the timer": "timer",
    "timer": "timer",
    "set timer": "timer",
    "start a timer": "timer",
    "stop timer": "stop-timer",
    "stop the timer": "stop-timer",
    "pause timer": "stop-timer",
    "pause the timer": "stop-timer",
    "cancel timer": "stop-timer"
  };
  if (Object.prototype.hasOwnProperty.call(commands, phrase)) {
    return commands[phrase];
  }
  return null;
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { matchCommand: matchCommand };
}
if (typeof window !== "undefined") {
  window.matchCommand = matchCommand;
}
