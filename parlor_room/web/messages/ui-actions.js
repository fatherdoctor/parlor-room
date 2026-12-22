// What the buttons of a message do: copy its text or one code block, and read it aloud with a local voice.
import { setNotice } from "../core/legacy-dom.js";

export function copyReply(button, text, target = button.closest(".message").querySelector(".copy")) {
  const done = () => {
    button.dataset.done = "true";
    setTimeout(() => delete button.dataset.done, 1500);
  };
  const selectInstead = () => {
    // Select only the requested text when clipboard access is unavailable or refused.
    const range = document.createRange();
    range.selectNodeContents(target);
    getSelection().removeAllRanges();
    getSelection().addRange(range);
  };
  if (!navigator.clipboard) return selectInstead();
  navigator.clipboard.writeText(text).then(done, selectInstead);
}

let playing = null;

export function stopPlayback() {
  playing?.stop();
}

// `button` is the same object for each press of one button. Only its `textContent` is written here.
export function playMessage(button, text) {
  const synth = window.speechSynthesis;
  const previous = playing;
  const canceled = Boolean(previous?.stop());
  if (previous?.button === button) return;
  if (!synth) return setNotice("No local playback voice is available.", true);
  let timer = null;
  let onVoices = null;
  let speech = null;
  const entry = { button, stop: null };
  const cleanup = () => {
    if (timer !== null) clearTimeout(timer);
    timer = null;
    if (onVoices) synth.removeEventListener?.("voiceschanged", onVoices);
    onVoices = null;
  };
  const finish = () => {
    cleanup();
    if (playing !== entry) return;
    playing = null;
    button.textContent = "Play";
  };
  entry.stop = () => {
    const hadSpeech = Boolean(speech);
    finish();
    if (hadSpeech) synth.cancel();
    return hadSpeech;
  };
  playing = entry;
  button.textContent = "Stop";

  const speakVoices = voices => {
    if (playing !== entry) return;
    const voice = voices.find(item => item.localService);
    if (!voice) {
      finish();
      return setNotice("No local playback voice is available.", true);
    }
    speech = new SpeechSynthesisUtterance(text);
    speech.voice = voice;
    speech.onend = speech.onerror = finish;
    const startSpeech = () => {
      timer = null;
      if (playing !== entry) return;
      synth.speak(speech);
    };
    // Defer speak() across a 0 ms turn after cancel() or while speech is tearing down so iOS does not drop it.
    if (canceled || synth.speaking || synth.pending) {
      timer = setTimeout(startSpeech, 0);
    } else {
      startSpeech();
    }
  };

  const voices = synth.getVoices();
  if (!voices.length && typeof synth.addEventListener === "function") {
    onVoices = () => {
      synth.removeEventListener?.("voiceschanged", onVoices);
      onVoices = null;
      if (playing !== entry) return;
      speakVoices(synth.getVoices());
    };
    synth.addEventListener("voiceschanged", onVoices, { once: true });
    return;
  }
  speakVoices(voices);
}
