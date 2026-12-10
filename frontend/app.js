/* ═══════════════════════════════════════════════════════════
   ATLAS v5 — Frontend controller (6a design)
   1920×1080 HUD scaled to window · all data live from backend
   ═══════════════════════════════════════════════════════════ */

const API = window.location.origin;

const COLORS = { cy: "#4fd1ff", am: "#ffb547", gr: "#3fd98a" };

// ── AUDIO CONTEXT (Web Audio — bypasses system audio hooks) ──
// Don't force a sample rate — let the browser use the system default (typically
// 44.1/48kHz) and rely on Web Audio's built-in resampling of the 24kHz WAV.
// Forcing 24kHz on a system that runs at 48kHz makes the *entire* output pipeline
// resample continuously, which introduces the buzzing/vibrating artifact.
let _audioCtx = null;
function getAudioContext() {
  if (!_audioCtx || _audioCtx.state === "closed") {
    _audioCtx = new (window.AudioContext || window.webkitAudioContext)();
  }
  if (_audioCtx.state === "suspended") _audioCtx.resume();
  return _audioCtx;
}

// ── STATE ──
const state = {
  conversation: [],
  muted: false,
  mode: "ops",                    // ops | focus | evening
  orb: "standby",                 // standby | listening | thinking | speaking | searching | sleeping
  sleeping: false,
  searching: false,
  recording: false,
  speaking: false,
  processing: false,
  activeTab: "all",
  bulkSelectedByTab: {},          // per-tab Set/boolean for bulk select
  items: [],                      // unified interrupt cards
  orchJobs: [],                   // T3 orchestrator sessions & approvals
  agents: {},                     // registry snapshot
  unreadCount: 0,
  eventsToday: 0,
  connectors: { gmail: "down", cal: "down", vault: "down", voice: "down" },
  mediaRecorder: null,
  audioChunks: [],
  abortController: null,
  currentAudio: null,
  ttsAborted: false,
  hoverNode: null,
};

// ═══════════════════════════════════════════════════════════
// BOOT
// ═══════════════════════════════════════════════════════════

document.addEventListener("DOMContentLoaded", () => {
  fitStage();
  window.addEventListener("resize", fitStage);

  updateClock();
  setInterval(updateClock, 1000);

  bindInput();
  bindTopology();
  setOrbState("standby");

  checkConnectors();
  loadAgents();       setInterval(loadAgents, 20000);
  loadCost();         setInterval(loadCost, 120000);
  loadMission();      setInterval(loadMission, 300000);
  loadTimeline();     setInterval(loadTimeline, 300000);
  loadVault();        setInterval(loadVault, 60000);
  loadInterrupts();   setInterval(loadInterrupts, 300000);
  loadOrchestratorJobs(); setInterval(loadOrchestratorJobs, 20000);
  loadStudioPulse();  setInterval(loadStudioPulse, 60000);
  connectWS();

  // Global stop from Electron (Ctrl+Shift+X)
  if (window.atlas && window.atlas.onStop) {
    window.atlas.onStop(() => stopSpeaking());
  }

  // Auto-focus the command input so Wispr Flow (Ctrl+Win) types straight into it
  // without needing to click first. Re-focus whenever the window regains focus.
  const focusInput = () => {
    const modalOpen = document.getElementById("task-modal")?.classList.contains("on");
    const overlayOpen = document.getElementById("stage-overlay")?.classList.contains("on");
    if (modalOpen || overlayOpen) return;
    const active = document.activeElement;
    if (active && ["INPUT", "TEXTAREA"].includes(active.tagName)) return;
    document.getElementById("cmd-input")?.focus();
  };
  focusInput();
  window.addEventListener("focus", focusInput);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) focusInput();
  });
  // Clicking anywhere non-interactive returns focus to the input
  document.addEventListener("click", (e) => {
    if (e.target.closest("input, textarea, button, [contenteditable]")) return;
    focusInput();
  });
  document.addEventListener("keydown", (e) => {
    const modalOpen = document.getElementById("task-modal").classList.contains("on");
    const videoOpen = document.getElementById("video-modal")?.classList.contains("on");
    const reviseOpen = document.getElementById("revise-modal")?.classList.contains("on");
    if (e.key === "Escape") {
      if (videoOpen) closeVideoModal();
      else if (reviseOpen) closeReviseModal();
      else if (modalOpen) closeTaskModal();
      else if (document.getElementById("stage-overlay").classList.contains("on")) closeOverlay();
      else if (state.processing || state.speaking) stopSpeaking();
    }
    if (e.key === "Enter" && modalOpen) {
      e.preventDefault();
      saveTaskModal();
    }
    if (e.key === "Enter" && reviseOpen) {
      e.preventDefault();
      submitReviseModal();
    }
  });
});

// ── SCALE-TO-FIT ──
function fitStage() {
  const hud = document.getElementById("hud");
  const s = Math.min(window.innerWidth / 1920, window.innerHeight / 1080);
  hud.style.transform = `scale(${s})`;
  hud.style.left = `${Math.max(0, (window.innerWidth - 1920 * s) / 2)}px`;
  hud.style.top = `${Math.max(0, (window.innerHeight - 1080 * s) / 2)}px`;
}

// ═══════════════════════════════════════════════════════════
// CLOCK · GREETING · EYEBROW
// ═══════════════════════════════════════════════════════════

let _missionDay = null;

function updateClock() {
  const now = new Date();
  const d = now.toLocaleDateString("en-GB", { weekday: "short", day: "2-digit", month: "short", year: "numeric" }).toUpperCase().replace(/,/g, " ·");
  document.getElementById("top-date").textContent = d.replace(/\s+/g, " ");
  document.getElementById("top-time").textContent =
    now.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });

  const h = now.getHours();
  const seg = h < 12 ? "MORNING" : h < 17 ? "AFTERNOON" : "EVENING";
  document.getElementById("hero-eyebrow").textContent =
    `${seg} OPS · ${now.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })} IST`;
}

const NUM_WORDS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"];

function updateGreeting() {
  const h = new Date().getHours();
  const word = h < 5 ? "Late night" : h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
  const urgent = state.items.filter(i => i.urgent && !i.done).length;
  const pending = state.items.filter(i => !i.done).length;

  let phrase;
  if (urgent > 0) {
    const n = urgent < 10 ? NUM_WORDS[urgent] : urgent;
    phrase = `${n} matter${urgent > 1 ? "s" : ""} need${urgent > 1 ? "" : "s"} you`;
    const nextEvt = state.items.find(i => i.kind === "event" && !i.done && i.shortName);
    if (nextEvt) phrase += ` before ${nextEvt.shortName}`;
  } else if (pending > 0) {
    phrase = `${pending} item${pending > 1 ? "s" : ""} on your plate, nothing urgent`;
  } else {
    phrase = "all clear, systems nominal";
  }
  document.getElementById("hero-greet").innerHTML =
    `${word}, <b>Sujay</b> — ${escapeHtml(phrase)}.`;
}

// ═══════════════════════════════════════════════════════════
// ORB STATE MACHINE
// ═══════════════════════════════════════════════════════════

const COLORS_DIM = { cy: "#1a4a5a", am: "#5a3a10", gr: "#1a4a2a" };

const ORB_STATES = {
  standby:   { color: COLORS.cy, tag: "STANDBY",   quote: `"Standing by for your command, sir."`, wave: false },
  listening: { color: COLORS.gr, tag: "LISTENING", quote: `"Go ahead, Sujay — I'm listening."`,   wave: true },
  thinking:  { color: COLORS.am, tag: "THINKING",  quote: `"One moment — cross-referencing the vault…"`, wave: false },
  searching: { color: COLORS.cy, tag: "SEARCHING", quote: `"Searching the web…"`, wave: false },
  speaking:  { color: COLORS.am, tag: "SPEAKING",  quote: "",                                      wave: true },
  sleeping:  { color: COLORS.cy, tag: "SLEEPING",  quote: `"Rest well, sir. I'll keep watch."`,   wave: false },
};

function setOrbState(name, quoteOverride) {
  const st = ORB_STATES[name];
  if (!st) return;
  state.orb = name;
  const c = st.color;

  const ring = document.getElementById("orb-ring");
  const pulse = document.getElementById("orb-pulse");
  const core = document.getElementById("orb-core");
  ring.setAttribute("stroke", c);
  pulse.setAttribute("stroke", c);
  core.setAttribute("fill", c);
  core.style.filter = `drop-shadow(0 0 10px ${c})`;

  const dot = document.getElementById("orb-tag-dot");
  dot.style.background = c;
  dot.style.boxShadow = `0 0 8px ${c}`;
  const tag = document.getElementById("orb-tag");
  tag.style.color = c;
  document.getElementById("orb-tag-text").textContent = `ATLAS · ${st.tag}`;

  const quote = quoteOverride || st.quote;
  if (quote) document.getElementById("orb-quote").textContent = quote;

  document.getElementById("waveform").classList.toggle("running", st.wave);

  // stop button visibility
  const stopBtn = document.getElementById("stop-btn");
  stopBtn.style.display = (name === "thinking" || name === "speaking") ? "inline-block" : "none";
}

function enterSleepMode() {
  state.sleeping = true;
  document.getElementById("hud").classList.add("sleep-mode");
  setOrbState("sleeping");
}

function exitSleepMode() {
  if (!state.sleeping) return;
  state.sleeping = false;
  document.getElementById("hud").classList.remove("sleep-mode");
  setOrbState("standby");
}

// ── WEB SEARCH SOURCES ──
const SEARCH_FILLERS = [
  "Let me look that up, sir.",
  "One moment — checking the web.",
  "Searching the web for that now.",
  "Let me find that for you.",
  "Give me a second — pulling that from the web.",
];
function pickSearchFiller() {
  return SEARCH_FILLERS[Math.floor(Math.random() * SEARCH_FILLERS.length)];
}

function hostOf(url) {
  try { return new URL(url).hostname.replace(/^www\./, ""); }
  catch { return url; }
}

function openSource(url) {
  if (window.atlas?.openExternal) window.atlas.openExternal(url);
  else window.open(url, "_blank", "noopener");
}

function renderSources(sources) {
  const wrap = document.getElementById("orb-sources");
  const list = document.getElementById("src-list");
  if (!wrap || !list) return;
  if (!sources.length) { clearSources(); return; }
  list.innerHTML = "";
  sources.slice(0, 6).forEach((s, i) => {
    const el = document.createElement("button");
    el.className = "src-item";
    el.type = "button";
    el.innerHTML = `<span class="src-n">${i + 1}</span>` +
      `<span class="src-title">${escapeHtml(s.title || s.url)}</span>` +
      `<span class="src-host">${escapeHtml(hostOf(s.url))}</span>`;
    el.addEventListener("click", () => openSource(s.url));
    list.appendChild(el);
  });
  wrap.hidden = false;
}

function clearSources() {
  const wrap = document.getElementById("orb-sources");
  const list = document.getElementById("src-list");
  if (list) list.innerHTML = "";
  if (wrap) wrap.hidden = true;
}

// Orb click drives the real pipeline
document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("orb").addEventListener("click", () => {
    if (state.sleeping) { exitSleepMode(); return; }
    if (state.processing || state.speaking) { stopSpeaking(); return; }
    if (state.recording) stopRecording();
    else startRecording();
  });
});

// ═══════════════════════════════════════════════════════════
// CHAT — SSE STREAMING
// ═══════════════════════════════════════════════════════════

async function sendChat(message, route, extras) {
  if (state.processing) return;
  if (state.sleeping) exitSleepMode();

  state.conversation.push({ role: "user", content: message });
  state.processing = true;
  clearSources();
  state.searching = false;
  setOrbState("thinking", extras?.articleUrl
    ? `"Fetching the article…"`
    : undefined);
  setCoreThought(`▸ ${message.slice(0, 90)}`);
  document.getElementById("core-load").textContent = "ACTIVE";

  const body = { message, conversation: state.conversation.slice(-10) };
  if (route) body.route = route;
  if (extras?.articleUrl) body.article_url = extras.articleUrl;

  // Pass visible UI items so the dismisser matches what the user actually sees
  const visibleItems = state.items
    .filter(i => !i.done && !i.snoozed)
    .map(i => ({ id: i.id, kind: i.kind, title: i.title, meta: i.meta }));
  if (visibleItems.length) body.visible_items = visibleItems;

  try {
    if (state.abortController) state.abortController.abort();
    stopAudioOnly();
    state.abortController = new AbortController();

    const resp = await fetch(`${API}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: state.abortController.signal,
    });
    if (!resp.ok) throw new Error(`Chat error: ${resp.status}`);

    // ── Overlapped TTS pipeline ──
    // Instead of waiting for the full LLM response before speaking, we feed
    // completed sentences into a queue and play them concurrently with the
    // ongoing stream. This cuts perceived latency by 2-4 seconds.
    const ttsQueue = [];       // [{text, blobPromise}]
    let ttsStreamDone = false;
    let spokenUpTo = 0;        // chars of fullResponse already queued for TTS
    let playbackStarted = false;
    let firstChunkDone = false;   // speak the first chunk sooner (clause boundary)
    let searchFillerDone = false; // spoken filler played once per web search

    // Playback loop — runs concurrently with the reader loop
    const playbackLoop = async () => {
      if (state.muted) return;
      state.speaking = true;
      state.ttsAborted = false;
      setVoxBadge("SPEAKING", true);

      while (true) {
        if (state.ttsAborted) break;
        if (ttsQueue.length > 0) {
          const entry = ttsQueue.shift();
          if (!playbackStarted) {
            playbackStarted = true;
            setOrbState("speaking");
          }
          const blob = await entry.blobPromise;
          if (blob && !state.ttsAborted) await playAudioBlob(blob);
        } else if (ttsStreamDone) {
          break;
        } else {
          await new Promise(r => setTimeout(r, 40));
        }
      }

      state.speaking = false;
      state.currentAudio = null;
      setVoxBadge("READY", false);
      document.getElementById("core-load").textContent = "STANDBY";
    };

    function enqueueSentences(text, force) {
      const available = stripMarkdownForSpeech(text.substring(spokenUpTo));
      if (!available.trim()) return;
      let lastEnd = 0;
      if (!firstChunkDone) {
        // First audio out ASAP: break on the first clause (,;:) or sentence end,
        // or a word boundary near ~60 chars if no punctuation has arrived yet.
        const clause = /[^.!?\n,;:]+[.!?\n,;:]+(\s|$)/.exec(available);
        if (clause) {
          lastEnd = clause.index + clause[0].length;
        } else if (available.length >= 60) {
          const cut = available.lastIndexOf(" ", 70);
          lastEnd = cut > 30 ? cut : 0;
        }
        if (force && lastEnd <= 0) lastEnd = available.length;
      } else {
        // Subsequent chunks: full sentences for natural prosody.
        const sentenceRe = /[^.!?\n]+[.!?\n]+(\s|$)/g;
        let m;
        while ((m = sentenceRe.exec(available)) !== null) {
          lastEnd = m.index + m[0].length;
        }
        if (force) lastEnd = available.length;
      }
      if (lastEnd <= 0) return;
      const chunk = available.substring(0, lastEnd).trim();
      if (chunk.length < 3) return;
      spokenUpTo += lastEnd;
      firstChunkDone = true;
      // Split into ~200-char speech chunks for natural pacing
      const subChunks = splitIntoSpeechChunks(chunk);
      for (const sc of subChunks) {
        ttsQueue.push({ text: sc, blobPromise: fetchTTSAudio(sc) });
      }
    }

    let playbackPromise = null;
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let fullResponse = "";
    let buffer = "";

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop();

      for (const line of lines) {
        if (!line.startsWith("data: ")) continue;
        const payload = line.slice(6).trim();
        if (!payload || payload === "[DONE]") continue;
        try {
          const evt = JSON.parse(payload);
          if (evt.type === "intent" && evt.intent === "sleep_mode") {
            state.sleeping = true;
          } else if (evt.type === "text_delta") {
            fullResponse += evt.text;
            if (!playbackStarted) {
              setOrbState("thinking", `"${trimForQuote(fullResponse)}"`);
            }
            // Queue completed sentences for TTS as they arrive
            if (!state.muted) {
              enqueueSentences(fullResponse, false);
              if (!playbackPromise && ttsQueue.length > 0) {
                playbackPromise = playbackLoop();
              }
            }
          } else if (evt.type === "web_search") {
            // Claude kicked off a live web search — fill the silence with a short
            // spoken acknowledgment and show it on the orb.
            state.searching = true;
            const line = pickSearchFiller();
            if (!playbackStarted) setOrbState("searching", `"${line}"`);
            if (!state.muted && !searchFillerDone) {
              searchFillerDone = true;
              ttsQueue.push({ text: line, blobPromise: fetchTTSAudio(line) });
              if (!playbackPromise && ttsQueue.length > 0) {
                playbackPromise = playbackLoop();
              }
            }
          } else if (evt.type === "sources") {
            renderSources(evt.sources || []);
          } else if (evt.type === "article_fetched") {
            setOrbState("thinking", `"Read ${evt.chars.toLocaleString()} chars. Composing…"`);
          } else if (evt.type === "article_failed") {
            setOrbState("thinking", `"Couldn't reach that article — summarizing from headline."`);
          } else if (evt.type === "sleep_mode") {
            state.sleeping = true;
          } else if (evt.type === "error") {
            fullResponse = `Error: ${evt.message || "Unknown error"}`;
            setOrbState("standby", `"${trimForQuote(fullResponse)}"`);
          }
        } catch (_) { /* skip malformed lines */ }
      }
    }

    // Flush any remaining unspoken text
    if (fullResponse && !state.muted) {
      enqueueSentences(fullResponse, true);
      if (!playbackPromise && ttsQueue.length > 0) {
        playbackPromise = playbackLoop();
      }
    }
    ttsStreamDone = true;

    if (fullResponse) {
      state.conversation.push({ role: "assistant", content: fullResponse });
      if (playbackPromise) await playbackPromise;
      if (state.sleeping) {
        enterSleepMode();
      } else {
        setOrbState("standby", `"${trimForQuote(fullResponse)}"`);
      }
    }
  } catch (err) {
    if (err.name !== "AbortError") {
      setOrbState("standby", `"Connection error: ${err.message}"`);
    }
  } finally {
    state.processing = false;
    state.abortController = null;
    if (!state.speaking) {
      document.getElementById("core-load").textContent = "STANDBY";
      if (state.sleeping) {
        enterSleepMode();
      } else if (state.orb === "thinking") {
        setOrbState("standby");
      }
    }
  }
}

function trimForQuote(text) {
  const t = stripMarkdownForSpeech(text).replace(/\s+/g, " ").trim();
  if (t.length <= 180) return t;
  let cut = t.lastIndexOf(". ", 170);
  if (cut < 60) cut = t.lastIndexOf(" ", 170);
  return t.slice(0, cut + 1).trim() + " …";
}

// ═══════════════════════════════════════════════════════════
// VOICE — TTS
// ═══════════════════════════════════════════════════════════

async function speak(text, prefetchedFirstBlob, displayText) {
  if (state.muted || !text) return;
  state.speaking = true;
  state.ttsAborted = false;
  setOrbState("speaking", `"${trimForQuote(displayText || text)}"`);
  setVoxBadge("SPEAKING", true);

  const chunks = splitIntoSpeechChunks(text);
  let nextBlobPromise = null;

  try {
    for (let i = 0; i < chunks.length; i++) {
      if (state.ttsAborted) break;
      const blobPromise = (i === 0 && prefetchedFirstBlob)
        ? prefetchedFirstBlob
        : (nextBlobPromise || fetchTTSAudio(chunks[i]));
      nextBlobPromise = (i + 1 < chunks.length) ? fetchTTSAudio(chunks[i + 1]) : null;

      const blob = await blobPromise;
      if (!blob || state.ttsAborted) break;
      await playAudioBlob(blob);
    }
  } catch (err) {
    console.error("TTS error:", err);
  }

  state.speaking = false;
  state.currentAudio = null;
  setVoxBadge("READY", false);
  document.getElementById("core-load").textContent = "STANDBY";
  setOrbState("standby", `"${trimForQuote(displayText || text)}"`);
}

function stopAudioOnly() {
  state.ttsAborted = true;
  if (state.currentAudio) {
    try { state.currentAudio.stop(); } catch (_) {}
    state.currentAudio = null;
  }
  state.speaking = false;
}

function stopSpeaking() {
  stopAudioOnly();
  if (state.abortController) {
    state.abortController.abort();
    state.abortController = null;
  }
  if (state.recording) stopRecording(true);
  state.processing = false;
  setVoxBadge("READY", false);
  document.getElementById("core-load").textContent = "STANDBY";
  setCoreThought("▸ Awaiting instructions, sir.");
  setOrbState("standby");
}

function splitIntoSpeechChunks(text) {
  const sentences = text.match(/[^.!?\n]+[.!?\n]+/g) || [text];
  const chunks = [];
  let current = "";
  for (const s of sentences) {
    if ((current + s).length > 200 && current) {
      chunks.push(current.trim());
      current = s;
    } else {
      current += s;
    }
  }
  if (current.trim()) chunks.push(current.trim());
  return chunks;
}

async function fetchTTSAudio(text) {
  try {
    const resp = await fetch(`${API}/voice/tts`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    if (!resp.ok) return null;
    return await resp.blob();
  } catch { return null; }
}

function playAudioBlob(blob) {
  return new Promise(async (resolve) => {
    try {
      const ctx = getAudioContext();
      if (ctx.state === "suspended") {
        await ctx.resume();
      }
      const arrayBuf = await blob.arrayBuffer();
      const audioBuf = await ctx.decodeAudioData(arrayBuf);
      const source = ctx.createBufferSource();
      source.buffer = audioBuf;
      // No gain boost — Kokoro output is already normalized. Boosting caused
      // hard-clipping on peaks and produced the buzzing/vibrating distortion.
      source.connect(ctx.destination);
      state.currentAudio = source;
      source.onended = () => resolve();
      source.start(0);
    } catch (err) {
      console.error("Audio playback error:", err);
      resolve();
    }
  });
}

async function speakProactiveAlert(text) {
  if (!text || state.muted || state.speaking || state.recording || state.processing) return;
  try {
    state.speaking = true;
    const blob = await fetchTTSAudio(text);
    if (blob) {
      await playAudioBlob(blob);
    } else if ("speechSynthesis" in window) {
      await new Promise((res) => {
        const u = new SpeechSynthesisUtterance(text);
        u.onend = res;
        u.onerror = res;
        window.speechSynthesis.speak(u);
      });
    }
  } catch (err) {
    console.debug("Proactive voice alert failed:", err);
  } finally {
    state.speaking = false;
  }
}

function setVoxBadge(text, live) {
  const b = document.getElementById("vox-badge");
  if (!b) return;
  b.textContent = text;
  b.classList.add("show");
  b.classList.toggle("live", !!live);
}

// ═══════════════════════════════════════════════════════════
// VOICE — STT
// ═══════════════════════════════════════════════════════════

async function startRecording() {
  try {
    // Disable Chrome's aggressive audio processing on the mic — it enables
    // Windows Voice Communications mode which double-processes anything
    // Wispr Flow is also trying to capture. Kokoro STT works fine on raw audio.
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: false,
        noiseSuppression: false,
        autoGainControl: false,
      },
    });
    state.mediaRecorder = new MediaRecorder(stream);
    state.audioChunks = [];
    state.mediaRecorder.ondataavailable = (e) => {
      if (e.data.size > 0) state.audioChunks.push(e.data);
    };
    state.mediaRecorder.onstop = async () => {
      stream.getTracks().forEach(t => t.stop());
      if (state._discardRecording) { state._discardRecording = false; return; }
      const blob = new Blob(state.audioChunks, { type: "audio/webm" });
      await transcribeAudio(blob);
    };
    state.mediaRecorder.start();
    state.recording = true;
    document.getElementById("mic-btn").classList.add("recording");
    setOrbState("listening");
  } catch (err) {
    console.error("Mic access denied:", err);
    setOrbState("standby", `"Microphone access denied, sir. Please allow mic access."`);
  }
}

function stopRecording(discard) {
  state._discardRecording = !!discard;
  if (state.mediaRecorder && state.mediaRecorder.state !== "inactive") {
    state.mediaRecorder.stop();
  }
  state.recording = false;
  document.getElementById("mic-btn").classList.remove("recording");
  if (discard) setOrbState("standby");
}

async function transcribeAudio(blob) {
  setOrbState("thinking", `"Transcribing…"`);
  try {
    const form = new FormData();
    form.append("audio", blob, "recording.webm");
    const resp = await fetch(`${API}/voice/stt`, { method: "POST", body: form });
    if (!resp.ok) throw new Error("STT failed");
    const data = await resp.json();
    if (data.text) {
      document.getElementById("cmd-input").value = "";
      sendChat(data.text);
    } else {
      setOrbState("standby", `"I didn't catch that, sir."`);
    }
  } catch (err) {
    console.error("STT error:", err);
    setOrbState("standby", `"Transcription failed — please type your command."`);
  }
}

// ═══════════════════════════════════════════════════════════
// INPUT BINDINGS
// ═══════════════════════════════════════════════════════════

function bindInput() {
  const input = document.getElementById("cmd-input");
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      const msg = input.value.trim();
      if (!msg) return;
      input.value = "";
      sendChat(msg);
    }
  });
  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key === "k") {
      e.preventDefault();
      input.focus();
    }
  });
  document.getElementById("mic-btn").addEventListener("click", () => {
    if (state.recording) stopRecording();
    else startRecording();
  });
}

// ═══════════════════════════════════════════════════════════
// MODES · MUTE
// ═══════════════════════════════════════════════════════════

function setMode(mode) {
  state.mode = mode;
  ["ops", "focus", "evening"].forEach(m => {
    document.getElementById(`chip-${m}`).classList.toggle("active", m === mode);
  });
  document.getElementById("ops-badge-label").textContent = `${mode.toUpperCase()} MODE`;
  if (mode === "evening") {
    sendChat("Give me my evening digest — day recap, unresolved items, and tomorrow's top priorities. Be concise.", "freeform");
  } else if (mode === "focus") {
    sendChat("Entering focus mode. Hold all non-urgent interrupts and keep responses minimal until I say otherwise.", "quick_ack");
  }
}

function toggleMute() {
  state.muted = !state.muted;
  const btn = document.getElementById("mute-btn");
  btn.textContent = state.muted ? "UNMUTE" : "MUTE";
  if (state.muted) stopAudioOnly();
}

// ═══════════════════════════════════════════════════════════
// AGENT TOPOLOGY — LIVE REGISTRY
// ═══════════════════════════════════════════════════════════

async function loadAgents() {
  try {
    const r = await fetch(`${API}/topology/live`);
    if (!r.ok) return;
    const data = await r.json();
    state.agents = data.agents || {};
    const tc = document.getElementById("topo-count");
    if (tc) tc.textContent = `${data.online} ONLINE · ${data.thinking} THINKING`;
    Object.values(state.agents).forEach(applyAgentToNode);
  } catch (err) { console.error("Agents load failed:", err); }
}

function applyAgentToNode(a) {
  state.agents[a.id] = a;

  if (a.id === "core") {
    const bar = document.getElementById("tn-core");
    if (bar) bar.classList.toggle("thinking", a.state === "thinking");
    const cl = document.getElementById("core-load");
    if (a.detail && cl) cl.textContent = a.detail;
    if (a.lines && a.lines.length) setCoreThought(`▸ ${a.lines[0].replace(/^\d\d:\d\d · /, "")}`);
    return;
  }

  const node = document.getElementById(`tn-${a.id}`);
  if (!node) return;
  node.classList.toggle("thinking", a.state === "thinking");
  node.classList.toggle("standby", a.state === "standby");
  if (a.detail) node.querySelector(".d1").textContent = a.detail;
  if (a.sub) node.querySelector(".d2").textContent = a.sub;

  const prog = node.querySelector(".prog i");
  if (a.state === "thinking" && a.progress != null) prog.style.width = `${a.progress}%`;
  else prog.style.width = "0%";

  // amber flow overlays follow thinking states
  const flowMap = { mail: "af-mail", news: "af-news", intel: "af-intel", brief: "af-brief" };
  if (flowMap[a.id]) {
    document.getElementById(flowMap[a.id]).classList.toggle("on", a.state === "thinking");
  }

  // badges for actuators (vox handled locally while speaking)
  if (a.id === "dispatch" && a.lines) {
    const b = node.querySelector(".badge");
    b.textContent = "READY";
    b.classList.add("show");
  }
  if (a.id === "library") {
    const b = node.querySelector(".badge");
    if (b.textContent) b.classList.add("show");
  }
}

function setCoreThought(text) {
  document.getElementById("core-thought").textContent = text;
}

// hover briefs + drill-downs
function bindTopology() {
  document.querySelectorAll("[data-node]").forEach(node => {
    const id = node.dataset.node;
    node.addEventListener("mouseenter", () => showBrief(id));
    node.addEventListener("mouseleave", () => hideBrief());
    node.addEventListener("click", () => openAgentDrilldown(id));
  });
}

function showBrief(id) {
  const a = state.agents[id];
  const leg = document.getElementById("topo-legend");
  const brief = document.getElementById("topo-brief");
  if (!a || !leg || !brief) return;
  state.hoverNode = id;
  leg.classList.add("off");
  brief.classList.add("on");
  const title = document.getElementById("brief-title");
  title.textContent = a.title;
  title.classList.toggle("amber", a.state === "thinking");
  document.getElementById("brief-body").textContent = a.brief;
  const kv = document.getElementById("brief-kv");
  kv.innerHTML = (a.stats || []).slice(0, 3).map(([k, v]) =>
    `<div><div class="k">${escapeHtml(k)}</div><div class="v">${escapeHtml(v)}</div></div>`
  ).join("");
}

function hideBrief() {
  state.hoverNode = null;
  document.getElementById("topo-legend")?.classList.remove("off");
  document.getElementById("topo-brief")?.classList.remove("on");
}

async function openAgentDrilldown(id) {
  const a = state.agents[id];
  if (!a) return;

  // Open with a loading state first so the click feels responsive
  openOverlay(
    `${a.title} · DRILL-DOWN`,
    a.brief,
    [{ kind: "kv", k: "Loading", v: "Fetching latest…", valueClass: "dim" }],
    "DRILL-DOWN · LIVE AGENT DATA"
  );

  // Enriched views for specific sensors — show actual data, not just log lines
  const enricher = AGENT_DRILLDOWNS[id];
  let lines = null;
  if (enricher) {
    try { lines = await enricher(a); } catch (err) { console.error("drilldown fetch failed:", err); }
  }
  if (!lines || !lines.length) {
    lines = (a.lines && a.lines.length)
      ? a.lines
      : ["No recent activity recorded."];
  }

  openOverlay(
    `${a.title} · DRILL-DOWN`,
    a.brief,
    lines,
    "DRILL-DOWN · LIVE AGENT DATA"
  );
}

// Per-agent enricher: fetch and format live data as overlay rows.
const AGENT_DRILLDOWNS = {
  mail: async (a) => {
    const r = await fetch(`${API}/gmail/unread?max_results=5`);
    if (!r.ok) return null;
    const data = await r.json();
    const messages = data.messages || [];
    if (!messages.length) {
      return [{ kind: "kv", k: "Status", v: "Inbox is empty — no unread mail", valueClass: "dim" }];
    }
    const rows = [
      { kind: "kv", k: "Unread", v: `${data.count} messages` },
    ];
    messages.forEach(m => {
      rows.push({
        kind: "msg",
        from: cleanSender(m.from),
        time: m.date ? relativeWhen(m.date) : "",
        subject: m.subject || "(no subject)",
        body: m.snippet || "(no preview)",
      });
    });
    return rows;
  },
  cal: async (a) => {
    const r = await fetch(`${API}/calendar/today`);
    if (!r.ok) return null;
    const data = await r.json();
    const events = data.events || [];
    if (!events.length) {
      return [{ kind: "kv", k: "Today", v: "No events scheduled", valueClass: "dim" }];
    }
    const now = new Date();
    const rows = [{ kind: "kv", k: "Today", v: `${events.length} events` }];
    events.slice(0, 6).forEach(evt => {
      const start = evt.start ? new Date(evt.start) : null;
      const time = evt.all_day
        ? "ALL DAY"
        : (start ? start.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" }) : "—");
      const past = start && start < now;
      rows.push({
        kind: "msg",
        from: time,
        time: past ? "PAST" : (evt.location || ""),
        subject: evt.summary || "(untitled)",
        body: evt.description
          ? evt.description.replace(/<[^>]+>/g, " ").slice(0, 200)
          : ((evt.attendees && evt.attendees.length) ? `${evt.attendees.length} attendees` : ""),
      });
    });
    return rows;
  },
  news: async (a) => {
    const r = await fetch(`${API}/news/latest`);
    if (!r.ok) return null;
    const data = await r.json();
    const items = data.items || [];
    if (!items.length) {
      return [{ kind: "kv", k: "Last scan", v: "No relevant headlines this cycle", valueClass: "dim" }];
    }
    const rows = [
      { kind: "kv", k: "Sources", v: `${data.sources || 0}` },
      { kind: "kv", k: "Headlines", v: `${data.raw_count || 0} raw · ${data.new_24h || 0} new` },
      { kind: "kv", k: "Competitors", v: `${data.competitors_tracked || 0} tracked` },
    ];
    items.forEach(it => {
      rows.push({
        kind: "msg",
        from: it.source,
        time: `${Math.round((it.relevance || 0) * 100)}%`,
        subject: it.title,
        body: it.why || (it.competitor ? `Overlaps: ${it.competitor}` : ""),
      });
    });
    return rows;
  },
  intel: async (a) => AGENT_DRILLDOWNS.news(a),  // Intel scanner shares its output
  library: async (a) => {
    const r = await fetch(`${API}/vault/recent`);
    if (!r.ok) return null;
    const data = await r.json();
    const files = data.files || [];
    if (!files.length) {
      return [{ kind: "kv", k: "Vault", v: "No files indexed", valueClass: "dim" }];
    }
    return [
      { kind: "kv", k: "Items", v: `${data.count} in 08 - ATLAS` },
      { kind: "kv", k: "Last write", v: data.last_write || "—" },
      ...files.map(f => ({
        kind: "kv",
        k: f.recent ? "★ HOT" : "FILE",
        v: `${f.name}   ·   ${f.ago}`,
        valueClass: f.recent ? "" : "dim",
      })),
    ];
  },
};

// ═══════════════════════════════════════════════════════════
// STAGE OVERLAY
// ═══════════════════════════════════════════════════════════

function openOverlay(title, body, lines, foot, opts) {
  document.getElementById("ov-title").textContent = title;
  const bodyEl = document.getElementById("ov-body");
  if (typeof body === "string") {
    bodyEl.innerHTML = opts && opts.isHtml ? body : escapeHtml(body);
  } else {
    bodyEl.innerHTML = "";
  }
  const box = document.getElementById("ov-lines");
  box.innerHTML = (lines || []).map(renderOverlayLine).join("");
  document.getElementById("ov-foot").textContent = foot || "DRILL-DOWN · LIVE DATA";
  document.getElementById("stage-overlay").classList.add("on");
}

function renderMarkdownToHtml(md) {
  if (!md) return "";
  // Strip optional YAML frontmatter
  let text = String(md).replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n?/, "");
  const lines = text.split(/\r?\n/);
  const out = [];
  let inUl = false;
  let inOl = false;

  const closeLists = () => {
    if (inUl) { out.push("</ul>"); inUl = false; }
    if (inOl) { out.push("</ol>"); inOl = false; }
  };

  const inlineFmt = (raw) => {
    let s = escapeHtml(raw);
    // Clean file:/// links into readable highlighted labels; keep https links clickable
    s = s.replace(/\[([^\]]+)\]\((file:\/\/\/[^)]+)\)/g, '<span class="md-ref">$1</span>');
    s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
    s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/\*([^*]+)\*/g, "<em>$1</em>");
    return s;
  };

  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) {
      closeLists();
      continue;
    }
    if (/^---+$/.test(line)) {
      closeLists();
      out.push("<hr>");
      continue;
    }
    if (line.startsWith("### ")) {
      closeLists();
      out.push(`<h3>${inlineFmt(line.slice(4))}</h3>`);
      continue;
    }
    if (line.startsWith("## ")) {
      closeLists();
      out.push(`<h2>${inlineFmt(line.slice(3))}</h2>`);
      continue;
    }
    if (line.startsWith("# ")) {
      closeLists();
      out.push(`<h2>${inlineFmt(line.slice(2))}</h2>`);
      continue;
    }
    if (/^[-*+]\s+/.test(line)) {
      if (inOl) { out.push("</ol>"); inOl = false; }
      if (!inUl) { out.push("<ul>"); inUl = true; }
      out.push(`<li>${inlineFmt(line.replace(/^[-*+]\s+/, ""))}</li>`);
      continue;
    }
    if (/^\d+\.\s+/.test(line)) {
      if (inUl) { out.push("</ul>"); inUl = false; }
      if (!inOl) { out.push("<ol>"); inOl = true; }
      out.push(`<li>${inlineFmt(line.replace(/^\d+\.\s+/, ""))}</li>`);
      continue;
    }
    closeLists();
    out.push(`<p>${inlineFmt(line)}</p>`);
  }
  closeLists();
  return `<div class="md-doc">${out.join("")}</div>`;
}

function renderOverlayLine(l) {
  if (typeof l === "string") {
    return `<div class="ov-line"><span class="b">▸</span><span class="tx">${escapeHtml(l)}</span></div>`;
  }
  if (l.kind === "kv") {
    const cls = l.valueClass ? ` ${l.valueClass}` : "";
    return `<div class="ov-kv"><span class="k">${escapeHtml(l.k)}</span><span class="v${cls}">${l.html || escapeHtml(l.v || "")}</span></div>`;
  }
  if (l.kind === "msg") {
    return `<div class="ov-msg">
      <div class="hdr"><span class="from">${escapeHtml(l.from || "Unknown")}</span><span class="time">${escapeHtml(l.time || "")}</span></div>
      ${l.subject ? `<div class="subj">${escapeHtml(l.subject)}</div>` : ""}
      <div class="body">${escapeHtml(l.body || "")}</div>
    </div>`;
  }
  if (l.kind === "attendee") {
    const resp = (l.response || "needsAction").toLowerCase();
    return `<div class="ov-attendee">
      <span class="who">${escapeHtml(l.name || l.email || "Guest")}</span>
      <span class="resp ${escapeHtml(resp)}">${escapeHtml(resp)}</span>
    </div>`;
  }
  // Fallback: legacy {html} or {tx}
  return `<div class="ov-line"><span class="b">▸</span><span class="tx">${l.html || escapeHtml(l.tx || "")}</span></div>`;
}

function closeOverlay() {
  document.getElementById("stage-overlay").classList.remove("on");
}

// ═══════════════════════════════════════════════════════════
// KNOWLEDGE VAULT PANEL
// ═══════════════════════════════════════════════════════════

let _vaultFiles = [];

async function loadVault() {
  try {
    const r = await fetch(`${API}/vault/recent`);
    if (!r.ok) { updateConnector("vault", "down"); return; }
    const data = await r.json();
    _vaultFiles = data.files || [];
    updateConnector("vault", "up");

    const vc = document.getElementById("vault-count");
    if (vc) vc.textContent = `${data.count} ITEMS · LOCAL`;
    const vl = document.getElementById("vault-list");
    if (vl) {
      vl.innerHTML = _vaultFiles.slice(0, 4).map(f => `
        <div class="vault-item ${f.recent ? "hot" : ""}" onclick="openVaultFile('${escapeAttr(f.name)}')">
          <span class="fi">▤</span>
          <span class="fn">${escapeHtml(f.name)}</span>
          <span class="fm">${escapeHtml(f.ago)}</span>
        </div>
      `).join("");
    }
  } catch (err) {
    updateConnector("vault", "down");
  }
}

async function openVaultFile(name) {
  try {
    const r = await fetch(`${API}/vault/file?path=${encodeURIComponent("08 - ATLAS/" + name)}`);
    if (!r.ok) return;
    const data = await r.json();
    openOverlay(
      `VAULT · ${name.toUpperCase()}`,
      renderMarkdownToHtml(data.content || ""),
      [],
      `08 - ATLAS/${name}`,
      { isHtml: true }
    );
  } catch (err) { console.error("Vault file failed:", err); }
}

function openVaultOverlay() {
  openOverlay(
    "KNOWLEDGE VAULT · ALL ITEMS",
    "Local filesystem vault — everything ATLAS knows lives here, on your machine. Click a file in the panel to preview it.",
    _vaultFiles.map(f => `${f.name} — ${f.ago}`),
    "VAULT · LOCAL DISK"
  );
}

// ═══════════════════════════════════════════════════════════
// INTERRUPTS / RIGHT PANEL
// ═══════════════════════════════════════════════════════════

async function loadInterrupts() {
  await Promise.allSettled([loadTasks(), loadUnread(), loadCalendarCards(), loadNews()]);
  renderCards();
  updateGreeting();
}

function upsertItem(item) {
  const idx = state.items.findIndex(i => i.id === item.id);
  if (idx >= 0) {
    const existing = state.items[idx];
    state.items[idx] = { ...item, done: existing.done };
  } else {
    state.items.push(item);
  }
}

// tasks from vault tasks.md (source of truth for all Cowork + ATLAS sessions)
async function loadTasks() {
  try {
    const r = await fetch(`${API}/tasks/list`);
    if (!r.ok) return;
    const data = await r.json();

    // Drop any previous task cards from the item list — the file IS the source
    state.items = state.items.filter(i => i.kind !== "task");

    (data.tasks || []).forEach(t => {
      const priority = (t.priority || "MEDIUM").toUpperCase();
      upsertItem({
        id: t.id,
        kind: "task",
        kick: `TASK · ${priority}`,
        when: t.added ? relativeAddedWhen(t.added) : "OPEN",
        title: t.title,
        meta: t.description || "from 00 - Context/tasks.md",
        urgent: priority === "HIGH",
        done: false,
        rawTask: t,
        btns: [
          { label: "DETAILS", cls: "", fn: `viewTask('${escapeAttr(t.id)}')` },
          { label: "START FOCUS", cls: "pri", fn: `startFocusTask('${escapeAttr(t.id)}')` },
          { label: "MARK DONE", cls: "amber", fn: `markTaskDone('${escapeAttr(t.id)}')` },
        ],
      });
    });
  } catch (err) { console.error("Tasks load failed:", err); }
}

function relativeAddedWhen(iso) {
  const d = new Date(iso + "T00:00:00");
  if (isNaN(d)) return "OPEN";
  const days = Math.floor((Date.now() - d.getTime()) / 86400000);
  if (days <= 0) return "TODAY";
  if (days === 1) return "YESTERDAY";
  if (days < 7) return `${days}D AGO`;
  return `+${days}D`;
}

async function loadUnread() {
  try {
    const r = await fetch(`${API}/gmail/unread?max_results=8`);
    if (!r.ok) { updateConnector("gmail", "warn"); return; }
    const data = await r.json();
    state.unreadCount = data.count || 0;
    updateConnector("gmail", "up");

    (data.messages || []).slice(0, 10).forEach(msg => {
      const from = (msg.from || "Unknown").replace(/<.*>/, "").trim();
      upsertItem({
        id: `email-${msg.id}`,
        kind: "email",
        kick: "EMAIL · UNREAD",
        when: relativeWhen(msg.date),
        title: msg.subject || "(No subject)",
        meta: `From: ${from}`,
        urgent: false,
        done: false,
        data: msg,
        btns: [{ label: "VIEW", cls: "", fn: `viewEmail('email-${msg.id}')` },
               { label: "REPLY", cls: "pri", fn: `replyEmail('email-${msg.id}')` },
               { label: "MARK READ", cls: "", fn: `markRead('email-${msg.id}')` }],
      });
    });
    document.getElementById("bb-inbox").innerHTML =
      `${state.unreadCount} <small>unread</small>`;
  } catch (err) {
    updateConnector("gmail", "down");
  }
}

async function loadCalendarCards() {
  try {
    const r = await fetch(`${API}/calendar/today`);
    if (!r.ok) { updateConnector("cal", "warn"); return; }
    const data = await r.json();
    const events = data.events || [];
    state.eventsToday = data.count || events.length;
    updateConnector("cal", "up");

    const now = new Date();
    events.forEach(evt => {
      const start = evt.start ? new Date(evt.start) : null;
      if (!start) return;
      const timeStr = evt.all_day ? "ALL DAY"
        : start.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
      const soon = start > now && (start - now) < 90 * 60000;
      upsertItem({
        id: `event-${evt.id}`,
        kind: "event",
        kick: soon ? "EVENT · SOON" : "EVENT · TODAY",
        when: timeStr,
        title: evt.summary || "(No title)",
        meta: evt.location || (evt.attendees?.length ? `${evt.attendees.length} attendees` : ""),
        urgent: soon,
        done: start < now && !evt.all_day,
        shortName: extractShortName(evt.summary),
        data: evt,
        btns: [{ label: "DETAILS", cls: "", fn: `viewEvent('event-${evt.id}')` }],
      });
    });
    const next = events.map(e => new Date(e.start)).filter(d => d > now).sort((a, b) => a - b)[0];
    document.getElementById("bb-sched").innerHTML =
      `${state.eventsToday} <small>events${next ? " · next " + next.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" }) : ""}</small>`;
  } catch (err) {
    updateConnector("cal", "down");
  }
}

async function loadNews() {
  try {
    const r = await fetch(`${API}/news/latest`);
    if (!r.ok) return;
    const data = await r.json();
    (data.items || []).slice(0, 10).forEach(it => {
      upsertItem({
        id: `news-${it.url}`,
        kind: "news",
        kick: it.competitor ? "NEWS · COMPETITOR" : "NEWS · RELEVANT",
        when: data.scanned_at ? relativeWhen(data.scanned_at) : "",
        title: it.title,
        meta: it.why || it.source,
        urgent: it.relevance >= 0.85,
        done: false,
        data: it,
        btns: [{ label: "SUMMARY", cls: it.relevance >= 0.85 ? "amber" : "", fn: `newsSummary('news-${escapeAttr(it.url)}')` },
               { label: "OPEN", cls: "", fn: `openNews('news-${escapeAttr(it.url)}')` }],
      });
    });
    // news node card counts
    const newsNode = document.getElementById("tn-news");
    if (newsNode && data.sources) {
      newsNode.querySelector(".d1").textContent = `${data.sources} sources · ${data.new_24h ?? 0} new`;
    }
  } catch (err) { console.error("News load failed:", err); }
}

function renderCardHTML(item) {
  return `<div class="card ${item.urgent && !item.done ? "urgent" : ""} ${item.done ? "done" : ""}">
    <div class="bar"></div>
    <div class="card-row">
      <div class="card-check" onclick="toggleItem('${escapeAttr(item.id)}')">${item.done ? "✓" : ""}</div>
      <div class="card-main">
        <div class="card-kick"><span>${escapeHtml(item.kick)}</span><span class="when">${escapeHtml(item.when || "")}</span></div>
        <div class="title">${escapeHtml(item.title)}</div>
        ${item.meta ? `<div class="meta">${escapeHtml(item.meta)}</div>` : ""}
        ${item.btns?.length ? `<div class="card-btns">${item.btns.map(b =>
          `<button class="cbtn ${b.cls}" onclick="${b.fn}">${escapeHtml(b.label)}</button>`).join("")}</div>` : ""}
      </div>
    </div>
  </div>`;
}

function renderCards() {
  const list = document.getElementById("card-list");
  const tab = state.activeTab;

  // Update Active Sessions & Approvals banner + STUDIO tab count
  const orchJobs = state.orchJobs || [];
  const orchAwaiting = orchJobs.filter(j => j.state === "awaiting_sujay");
  const orchActive = orchJobs.filter(j => ["queued", "running", "inspecting", "dispatched_to_publish"].includes(j.state));
  const orchTabBadge = document.getElementById("tabc-orch");
  if (orchTabBadge) orchTabBadge.textContent = orchAwaiting.length + orchActive.length;

  const banner = document.getElementById("orch-banner");
  const bannerTxt = document.getElementById("orch-banner-txt");
  if (banner && bannerTxt) {
    if ((orchAwaiting.length > 0 || orchActive.length > 0) && tab !== "orch") {
      banner.hidden = false;
      bannerTxt.textContent =
        `${orchAwaiting.length} AWAITING APPROVAL · ${orchActive.length} RUNNING`;
    } else {
      banner.hidden = true;
    }
  }

  updateBulkBar();
  if (tab === "orch") {
    if (!orchJobs.length) {
      list.innerHTML = `<div class="empty-note">No T3 sessions dispatched yet. Say "Make today's Twist Mechanics Short" or dispatch via API.</div>`;
    } else {
      const awaitingHtml = orchAwaiting.length
        ? `<div class="card-section-label">AWAITING YOUR APPROVAL (${orchAwaiting.length})</div>` + orchAwaiting.map(renderOrchestratorCardHTML).join("")
        : "";
      const activeHtml = orchActive.length
        ? `<div class="card-section-label">ACTIVE SESSIONS (${orchActive.length})</div>` + orchActive.map(renderOrchestratorCardHTML).join("")
        : "";
      const rest = orchJobs.filter(j => !orchAwaiting.includes(j) && !orchActive.includes(j));
      const restHtml = rest.length
        ? `<div class="card-section-label">RECENT (${rest.length})</div>` + rest.map(renderOrchestratorCardHTML).join("")
        : "";
      list.innerHTML = awaitingHtml + activeHtml + restHtml;
    }
    const pending = state.items.filter(i => !i.done && !i.snoozed);
    const urgent = pending.filter(i => i.urgent).length + orchAwaiting.length;
    document.getElementById("pn-count").innerHTML =
      `<b>${pending.length + orchAwaiting.length}</b> · ${urgent} URGENT`;
    ["all", "task", "email", "news", "event"].forEach(k => {
      const n = k === "all" ? pending.length : pending.filter(i => i.kind === k).length;
      document.getElementById(`tabc-${k}`).textContent = n;
    });
    return;
  }

  const visible = state.items
    .filter(i => !i.snoozed)
    .filter(i => tab === "all" || i.kind === tab)
    .sort((a, b) => (b.urgent && !b.done) - (a.urgent && !a.done));

  let prefixHtml = "";
  if (tab === "all" && orchAwaiting.length) {
    prefixHtml = `<div class="card-section-label">APPROVALS NEEDED (${orchAwaiting.length})</div>` +
      orchAwaiting.map(renderOrchestratorCardHTML).join("");
  }

  if (!visible.length && !prefixHtml) {
    list.innerHTML = `<div class="empty-note">Nothing here right now, sir.</div>`;
  } else if (tab === "news" || (tab === "all" && visible.some(i => i.kind === "news"))) {
    // Group news items: competitor intel first, then industry
    const nonNews = visible.filter(i => i.kind !== "news");
    const compNews = visible.filter(i => i.kind === "news" && i.data?.competitor);
    const indNews = visible.filter(i => i.kind === "news" && !i.data?.competitor);
    let html = prefixHtml + nonNews.map(renderCardHTML).join("");
    if (compNews.length) {
      html += `<div class="card-section-label">COMPETITOR INTEL</div>`;
      html += compNews.map(renderCardHTML).join("");
    }
    if (indNews.length) {
      html += `<div class="card-section-label">INDUSTRY</div>`;
      html += indNews.map(renderCardHTML).join("");
    }
    list.innerHTML = html;
  } else {
    list.innerHTML = prefixHtml + visible.map(renderCardHTML).join("");
  }

  // counts
  const pending = state.items.filter(i => !i.done && !i.snoozed);
  const urgent = pending.filter(i => i.urgent).length + orchAwaiting.length;
  document.getElementById("pn-count").innerHTML =
    `<b>${pending.length + orchAwaiting.length}</b> · ${urgent} URGENT`;
  ["all", "task", "email", "news", "event"].forEach(k => {
    const n = k === "all" ? pending.length : pending.filter(i => i.kind === k).length;
    document.getElementById(`tabc-${k}`).textContent = n;
  });
}

function switchTab(tab) {
  state.activeTab = tab;
  document.querySelectorAll(".tab").forEach(t =>
    t.classList.toggle("active", t.dataset.tab === tab));
  renderCards();
}

function toggleItem(id) {
  const item = state.items.find(i => i.id === id);
  if (!item) return;
  item.done = !item.done;
  renderCards();
  updateGreeting();
  if (item.kind === "email" && item.done && item.data?.id) {
    fetch(`${API}/gmail/mark-read/${item.data.id}`, { method: "POST" }).catch(() => {});
  }
  if (item.kind === "task" && item.done && item.rawTask) {
    fetch(`${API}/tasks/complete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: item.id }),
    }).catch(() => {});
  }
  // Auto-remove dismissed items after 1 minute
  if (item.done) {
    setTimeout(() => {
      state.items = state.items.filter(i => i.id !== id);
      renderCards();
      updateGreeting();
    }, 60_000);
  }
}

function markTaskDone(id) {
  const item = state.items.find(i => i.id === id);
  if (!item || item.done) return;
  item.done = true;
  renderCards();
  updateGreeting();
  fetch(`${API}/tasks/complete`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id }),
  }).catch(() => {});
  setTimeout(() => {
    state.items = state.items.filter(i => i.id !== id);
    renderCards();
    updateGreeting();
  }, 60_000);
}

function viewTask(id) {
  const item = state.items.find(i => i.id === id);
  if (!item?.rawTask) return;
  const t = item.rawTask;
  const pClass = t.priority === "HIGH" ? "amber" : (t.priority === "LOW" ? "dim" : "");
  const lines = [
    { kind: "kv", k: "Priority",
      html: `<span class="badge ${pClass}">${escapeHtml(t.priority)}</span>` },
    { kind: "kv", k: "Added", v: t.added || "unknown",
      valueClass: t.added ? "" : "dim" },
    { kind: "kv", k: "Source", v: "00 - Context/tasks.md", valueClass: "dim" },
    { kind: "kv", k: "Shared with",
      v: "All Claude Cowork sessions on this project", valueClass: "dim" },
  ];
  const desc = t.description || "(no description provided)";
  openOverlay(`TASK · ${t.title}`, desc, lines, "TASKS.MD · LIVE");
}

function snoozeItem(id) {
  const item = state.items.find(i => i.id === id);
  if (!item) return;
  item.snoozed = true;
  renderCards();
  setTimeout(() => { item.snoozed = false; renderCards(); }, 60 * 60000);
}

function startFocusTask(id) {
  const item = state.items.find(i => i.id === id);
  if (!item) return;
  setMode("focus");
  sendChat(`Starting a focus block on: "${item.title}". Give me a quick plan of attack for it, then keep quiet unless something urgent comes in.`);
}

// Electron blocks window.prompt() — use an in-app modal instead.
function addTask() {
  const modal = document.getElementById("task-modal");
  document.getElementById("tm-title").value = "";
  document.getElementById("tm-desc").value = "";
  selectPriority("MEDIUM");
  modal.classList.add("on");
  setTimeout(() => document.getElementById("tm-title").focus(), 50);
}

function closeTaskModal() {
  document.getElementById("task-modal").classList.remove("on");
}

function selectPriority(prio) {
  document.querySelectorAll(".tm-prio-btn").forEach(b => {
    b.classList.toggle("active", b.dataset.prio === prio);
  });
}

async function saveTaskModal() {
  const title = document.getElementById("tm-title").value.trim();
  if (!title) {
    document.getElementById("tm-title").focus();
    return;
  }
  const description = document.getElementById("tm-desc").value.trim();
  const priority = document.querySelector(".tm-prio-btn.active")?.dataset.prio || "MEDIUM";

  try {
    const r = await fetch(`${API}/tasks/add`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title, description, priority }),
    });
    if (r.ok) {
      closeTaskModal();
      await loadTasks();
    } else {
      console.error("addTask failed:", await r.text());
    }
  } catch (err) { console.error("addTask failed:", err); }
}

// ── card actions ──
async function viewEmail(id) {
  const item = state.items.find(i => i.id === id);
  if (!item?.data) return;
  const senderName = cleanSender(item.data.from);
  const meta = item.data.date ? `From ${senderName} · ${relativeWhen(item.data.date)}` : `From ${senderName}`;
  openOverlay(`EMAIL · ${item.title}`, meta,
    [{ kind: "kv", k: "Loading", v: "Fetching thread from Gmail…", valueClass: "dim" }], "GMAIL");

  if (item.data.threadId) {
    try {
      const r = await fetch(`${API}/gmail/thread/${item.data.threadId}`);
      if (r.ok) {
        const thread = await r.json();
        const messages = thread.messages || [thread];
        const lines = messages.map(m => ({
          kind: "msg",
          from: cleanSender(m.from),
          time: m.date ? relativeWhen(m.date) : "",
          subject: m.subject && m.subject !== item.title ? m.subject : "",
          body: m.body || m.snippet || "(no content)",
        }));
        openOverlay(`EMAIL · ${item.title}`, meta, lines,
          `GMAIL · ${messages.length} MESSAGE${messages.length > 1 ? "S" : ""}`);
        return;
      }
    } catch (_) {}
  }
  openOverlay(`EMAIL · ${item.title}`, meta,
    [{ kind: "msg", from: senderName, time: item.data.date ? relativeWhen(item.data.date) : "",
       body: item.data.body || item.data.snippet || "(no preview available)" }],
    "GMAIL");
}

function cleanSender(from) {
  if (!from) return "Unknown";
  // "Name <email@x.com>" → "Name"; "email@x.com" → "email@x.com"
  const match = from.match(/^(.+?)\s*<[^>]+>$/);
  return (match ? match[1] : from).replace(/^["']|["']$/g, "").trim();
}

function replyEmail(id) {
  const item = state.items.find(i => i.id === id);
  if (!item?.data) return;
  closeOverlay();
  sendChat(`Draft a reply to the email "${item.title}" from ${item.data.from || "the sender"}. Match my usual tone — concise and warm.`, "draft_reply");
}

function markRead(id) {
  const item = state.items.find(i => i.id === id);
  if (!item) return;
  item.done = true;
  renderCards();
  if (item.data?.id) fetch(`${API}/gmail/mark-read/${item.data.id}`, { method: "POST" }).catch(() => {});
  setTimeout(() => {
    state.items = state.items.filter(i => i.id !== id);
    renderCards();
    updateGreeting();
  }, 60_000);
}

function viewEvent(id) {
  const item = state.items.find(i => i.id === id);
  if (!item?.data) return;
  const evt = item.data;

  const fmt = (iso) => {
    if (!iso) return "";
    const d = new Date(iso);
    if (isNaN(d)) return iso;
    const day = d.toLocaleDateString("en-GB", { weekday: "short", day: "2-digit", month: "short" });
    const time = evt.all_day ? "" : ", " + d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
    return `${day}${time}`;
  };

  const start = fmt(evt.start);
  const end = fmt(evt.end);
  const timeStr = start && end
    ? (start === end ? start : `${start} → ${end.split(", ").pop()}`)
    : (start || "unscheduled");

  const now = new Date();
  const startDt = evt.start ? new Date(evt.start) : null;
  let status = "SCHEDULED";
  let statusCls = "";
  if (startDt) {
    const mins = (startDt - now) / 60000;
    if (mins < -60) { status = "PAST"; statusCls = "dim"; }
    else if (mins < 0) { status = "IN PROGRESS"; statusCls = "amber"; }
    else if (mins < 60) { status = `IN ${Math.round(mins)} MIN`; statusCls = "amber"; }
    else if (mins < 60 * 24) { status = `IN ${Math.round(mins / 60)}H`; statusCls = ""; }
  }

  const lines = [
    { kind: "kv", k: "When", v: timeStr },
    { kind: "kv", k: "Status", html: `<span class="badge ${statusCls}">${escapeHtml(status)}</span>` },
  ];
  if (evt.location) lines.push({ kind: "kv", k: "Location", v: evt.location });
  if (evt.attendees?.length) {
    lines.push({ kind: "kv", k: "Attendees",
                 v: `${evt.attendees.length} invited`, valueClass: "dim" });
    evt.attendees.slice(0, 6).forEach(a => lines.push({
      kind: "attendee", name: a.name, email: a.email, response: a.response || "needsAction",
    }));
    if (evt.attendees.length > 6) {
      lines.push({ kind: "kv", k: "", v: `+ ${evt.attendees.length - 6} more`, valueClass: "dim" });
    }
  }
  if (evt.html_link) {
    lines.push({ kind: "kv", k: "Open", v: "in Google Calendar", valueClass: "dim" });
  }

  const description = evt.description
    ? evt.description.replace(/<[^>]+>/g, " ").slice(0, 400)
    : "";

  openOverlay(`EVENT · ${evt.summary || "(untitled)"}`, description, lines, "GOOGLE CALENDAR");
}

function newsSummary(id) {
  const item = state.items.find(i => i.id === id);
  if (!item?.data) return;
  const url = item.data.url;
  const message = url
    ? `Summarize this article for me and tell me what it means for Cureo's positioning. Cite specifics from the article, not the headline.`
    : `Summarize this news item and what it means for Cureo's positioning: "${item.data.title}" (${item.data.source}). ${item.data.why || ""}`;
  sendChat(message, "freeform", url ? { articleUrl: url } : undefined);
}

function openNews(id) {
  const item = state.items.find(i => i.id === id);
  if (item?.data?.url) window.open(item.data.url, "_blank");
}

// ═══════════════════════════════════════════════════════════
// TIMELINE
// ═══════════════════════════════════════════════════════════

let _tlDeadlines = [];

async function loadTimeline() {
  try {
    const r = await fetch(`${API}/timeline/today`);
    if (!r.ok) return;
    const data = await r.json();
    const strip = document.getElementById("tl-strip");

    strip.querySelectorAll(".tl-block, .tl-deadline").forEach(el => el.remove());
    _tlDeadlines = [];

    (data.blocks || []).forEach(b => {
      if (b.kind === "deadline") {
        const d = document.createElement("div");
        d.className = "tl-deadline";
        d.style.left = `${b.left_pct}%`;
        d.title = `${b.label} · ${b.time}`;
        strip.appendChild(d);
        _tlDeadlines.push(b);
      } else {
        const el = document.createElement("div");
        el.className = `tl-block ${b.kind}`;
        el.style.left = `${b.left_pct}%`;
        el.style.width = `${b.width_pct}%`;
        el.title = `${b.label} · ${b.time}`;
        el.textContent = b.kind === "focus" ? "FOCUS"
          : (b.width_pct > 4 ? b.label.toUpperCase().slice(0, 10) : "");
        strip.appendChild(el);
      }
    });

    const c = data.counts || {};
    document.getElementById("tl-summary").textContent =
      `${c.events || 0} EVENTS · ${c.focus || 0} FOCUS BLOCKS · ${c.deadlines || 0} DEADLINES`;

    renderTimelineLabels();
  } catch (err) { console.error("Timeline load failed:", err); }
}

function renderTimelineLabels() {
  const box = document.getElementById("tl-labels");
  const now = new Date();
  const nowPct = Math.max(0, Math.min(100, ((now.getHours() + now.getMinutes() / 60) - 6) / 18 * 100));

  const taken = [nowPct, ..._tlDeadlines.map(d => d.left_pct)];
  const hourLabels = [6, 9, 12, 15, 18, 21, 24].map(h => {
    const pct = (h - 6) / 18 * 100;
    if (taken.some(t => Math.abs(t - pct) < 4)) return "";
    const cls = h === 6 ? "h0" : h === 24 ? "h24" : "";
    const style = (h === 6 || h === 24) ? "" : `style="left:${pct}%"`;
    return `<span class="${cls}" ${style}>${String(h).padStart(2, "0")}</span>`;
  }).join("");

  const deadlineLabels = _tlDeadlines.map(d =>
    `<span class="warn" style="left:${d.left_pct}%">⚠ ${d.time}</span>`).join("");

  box.innerHTML = `${hourLabels}<span class="now" style="left:${nowPct}%">NOW</span>${deadlineLabels}`;
  document.getElementById("tl-now").style.left = `${nowPct}%`;
}

setInterval(renderTimelineLabels, 60000);

// ═══════════════════════════════════════════════════════════
// BOTTOM BAR — COST · MISSION · SYSTEM
// ═══════════════════════════════════════════════════════════

async function loadCost() {
  try {
    const r = await fetch(`${API}/metrics/cost`);
    if (!r.ok) return;
    const data = await r.json();

    document.getElementById("bb-cost").innerHTML =
      `$${(data.month_total || 0).toFixed(2)} <small>this month</small>`;

    const trend = document.getElementById("bb-trend");
    if (data.trend_pct != null) {
      trend.classList.add("show");
      trend.classList.toggle("down", data.trend_pct < 0);
      trend.textContent = `${data.trend_pct >= 0 ? "↗ +" : "↘ "}${data.trend_pct}%`;
    } else {
      trend.classList.remove("show");
    }

    // sparkline
    const series = data.daily || [];
    const max = Math.max(0.01, ...series.map(p => p.total));
    const pts = series.map((p, i) => {
      const x = series.length > 1 ? (i / (series.length - 1)) * 180 : 180;
      const y = 26 - (p.total / max) * 20;
      return [x, y];
    });
    if (pts.length) {
      document.getElementById("spark-line").setAttribute("points",
        pts.map(p => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" "));
      document.getElementById("spark-area").setAttribute("d",
        `M ${pts.map(p => `${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(" L ")} L 180 28 L 0 28 Z`);
      const last = pts[pts.length - 1];
      const dot = document.getElementById("spark-dot");
      dot.setAttribute("cx", last[0].toFixed(1));
      dot.setAttribute("cy", last[1].toFixed(1));
    }

    // per-model split
    const split = (data.split || []).slice(0, 2);
    split.push({ model: "TTS", cost: 0 });  // Kokoro is local — always $0
    document.getElementById("bb-split").innerHTML = split.map(s =>
      `<span>${escapeHtml(s.model)} · <b>$${s.cost.toFixed(2)}</b></span>`).join("");
  } catch (err) { console.error("Cost load failed:", err); }
}

async function loadMission() {
  // Replaced by live Content Studio Pulse + Earnings in bottom bar
  if (!document.getElementById("ring-mission")) return;
}

// ═══════════════════════════════════════════════════════════
// CONNECTORS · SYSTEM HEALTH
// ═══════════════════════════════════════════════════════════

async function checkConnectors() {
  try {
    const r = await fetch(`${API}/health`);
    updateConnector("vault", r.ok ? "up" : "down");
  } catch { updateConnector("vault", "down"); }

  try {
    const r = await fetch(`${API}/voice/voices`);
    updateConnector("voice", r.ok ? "up" : "warn");
  } catch { updateConnector("voice", "down"); }

  // gmail/cal are checked by their data loads
  setTimeout(checkConnectors, 60000);
}

function updateConnector(name, status) {
  state.connectors[name] = status;
  const el = document.getElementById(`up-${name === "cal" ? "cal" : name}`);
  if (el) {
    el.classList.remove("warn", "down");
    if (status === "warn") el.classList.add("warn");
    else if (status === "down") el.classList.add("down");
  }

  const vals = Object.values(state.connectors);
  const up = vals.filter(s => s === "up").length;
  const sysDot = document.getElementById("sys-dot");
  const sysText = document.getElementById("sys-text");
  const sysSub = document.getElementById("sys-sub");
  sysDot.classList.remove("warn", "down");
  if (up === vals.length) {
    sysText.textContent = "OK";
    sysSub.textContent = "all services";
  } else {
    sysText.textContent = `${up}/${vals.length}`;
    sysSub.textContent = "services up";
    sysDot.classList.add(up > vals.length / 2 ? "warn" : "down");
  }
}

// AGENTS uplink dot follows registry thinking state
setInterval(() => {
  const anyThinking = Object.values(state.agents).some(a => a.state === "thinking");
  const el = document.getElementById("up-agents");
  el.classList.toggle("warn", anyThinking);
}, 5000);

// ═══════════════════════════════════════════════════════════
// WEBSOCKET — LIVE PUSH + 25s HEARTBEAT (SURVIVES PC SLEEP)
// ═══════════════════════════════════════════════════════════

let _ws = null;
let _wsHeartbeat = null;
let _wsLastPong = 0;

function connectWS() {
  if (_ws && (_ws.readyState === WebSocket.OPEN || _ws.readyState === WebSocket.CONNECTING)) {
    return;
  }
  try {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws`);
    _ws = ws;

    ws.onopen = () => {
      _wsLastPong = Date.now();
      if (_wsHeartbeat) clearInterval(_wsHeartbeat);
      _wsHeartbeat = setInterval(() => {
        if (!_ws || _ws.readyState !== WebSocket.OPEN) return;
        if (Date.now() - _wsLastPong > 65000) {
          try { _ws.close(); } catch (_) {}
          return;
        }
        try { _ws.send(JSON.stringify({ type: "ping" })); } catch (_) {}
      }, 25000);
    };

    ws.onmessage = (e) => {
      try {
        const msg = JSON.parse(e.data);
        if (msg.type === "pong") {
          _wsLastPong = Date.now();
          return;
        }
        if (msg.event === "agent_update") {
          applyAgentToNode(msg.data);
        } else if (msg.event === "interrupt") {
          handleInterrupt(msg.data);
        } else if (msg.event === "task_completed") {
          const item = state.items.find(i => i.id === msg.data.id);
          if (item) {
            item.done = true;
            renderCards();
            updateGreeting();
          }
          setTimeout(() => {
            state.items = state.items.filter(i => i.id !== msg.data.id);
            renderCards();
            updateGreeting();
          }, 60_000);
        } else if (msg.event === "wake_word") {
          // "Hey ATLAS" fired from the wake listener — bring window forward
          // (Electron IPC) and start recording so the user can just speak.
          window.atlas?.requestFocus?.();
          if (!state.recording && !state.processing && !state.speaking) {
            startRecording();
          }
        } else if (msg.event === "item_dismissed") {
          const item = state.items.find(i => i.id === msg.data.id);
          if (item) {
            item.done = true;
            renderCards();
            updateGreeting();
          }
          setTimeout(() => {
            state.items = state.items.filter(i => i.id !== msg.data.id);
            renderCards();
            updateGreeting();
          }, 60_000);
        } else if (msg.event === "task_added") {
          loadTasks();
        } else if (["job_updated", "approval_needed", "job_completed"].includes(msg.event)) {
          const job = msg.data?.job;
          if (msg.event === "approval_needed" && job && !_notifiedAwaitingIds.has(job.id)) {
            _notifiedAwaitingIds.add(job.id);
            const ch = (job.workflow || "studio").replace(/-/g, " ");
            notifyDesktop(
              `ATLAS · Review Needed (${ch.toUpperCase()})`,
              `${job.title} — ready to review in STUDIO tab.`
            );
            speakProactiveAlert(`Sir, ${ch} needs your review in the Studio tab.`);
          } else if (msg.event === "job_completed" && job) {
            notifyDesktop(
              `ATLAS · Completed (${(job.workflow || "STUDIO").toUpperCase()})`,
              `${job.title} (${job.state.replace(/_/g, " ")})`
            );
          }
          loadOrchestratorJobs();
          loadStudioPulse();
        }
      } catch (_) {}
    };
    ws.onclose = () => {
      if (_wsHeartbeat) { clearInterval(_wsHeartbeat); _wsHeartbeat = null; }
      _ws = null;
      setTimeout(connectWS, 3000);
    };
    ws.onerror = () => { try { ws.close(); } catch (_) {} };
  } catch (_) {
    setTimeout(connectWS, 5000);
  }
}

window.addEventListener("online", () => {
  connectWS();
  loadOrchestratorJobs();
  loadStudioPulse();
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    connectWS();
    loadOrchestratorJobs();
    loadStudioPulse();
  }
});

function handleInterrupt(data) {
  if (data.type === "email") {
    upsertItem({
      id: `email-${data.id}`,
      kind: "email",
      kick: "EMAIL · NEW",
      when: "JUST NOW",
      title: data.title,
      meta: `From: ${(data.subtitle || "").replace(/<.*>/, "").trim()}`,
      urgent: data.priority === "high",
      done: false,
      data: { id: data.id, from: data.subtitle, subject: data.title },
      btns: [{ label: "VIEW", cls: "", fn: `viewEmail('email-${data.id}')` },
             { label: "REPLY", cls: "pri", fn: `replyEmail('email-${data.id}')` },
             { label: "MARK READ", cls: "", fn: `markRead('email-${data.id}')` }],
    });
  } else if (data.type === "calendar") {
    upsertItem({
      id: `event-${data.id}`,
      kind: "event",
      kick: "EVENT · SOON",
      when: data.subtitle || "",
      title: data.title,
      meta: "Starting within the hour",
      urgent: true,
      done: false,
      data: { id: data.id, summary: data.title },
      btns: [],
    });
  } else if (data.type === "news") {
    upsertItem({
      id: `news-${data.id}`,
      kind: "news",
      kick: data.competitor ? "NEWS · COMPETITOR" : "NEWS · RELEVANT",
      when: "JUST NOW",
      title: data.title,
      meta: data.subtitle || data.source || "",
      urgent: data.priority === "high",
      done: false,
      data: { title: data.title, url: data.url, source: data.source, why: data.subtitle },
      btns: [{ label: "SUMMARY", cls: data.priority === "high" ? "amber" : "", fn: `newsSummary('news-${escapeAttr(data.id)}')` },
             { label: "OPEN", cls: "", fn: `openNews('news-${escapeAttr(data.id)}')` }],
    });
  } else {
    return;
  }
  renderCards();
  updateGreeting();
}

// ═══════════════════════════════════════════════════════════
// UTILITIES
// ═══════════════════════════════════════════════════════════

function extractShortName(title) {
  if (!title) return null;
  // Strip emoji and non-word symbols, then split on separators, take the first clean chunk
  const cleaned = title.replace(/[\p{Emoji_Presentation}\p{Extended_Pictographic}]/gu, "").trim();
  const first = cleaned.split(/[—\-·|:,()]/)[0].trim();
  if (!first || first.length < 3 || first.length > 20) return null;
  return first.toLowerCase();
}

function relativeWhen(dateStr) {
  if (!dateStr) return "";
  const d = new Date(dateStr);
  if (isNaN(d)) return "";
  const mins = Math.floor((Date.now() - d.getTime()) / 60000);
  if (mins < 1) return "JUST NOW";
  if (mins < 60) return `${mins}m AGO`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h AGO`;
  return `${Math.floor(hours / 24)}d AGO`;
}

function stripMarkdownForSpeech(text) {
  return text
    .replace(/\*\*(.+?)\*\*/g, "$1")
    .replace(/\*(.+?)\*/g, "$1")
    .replace(/__(.+?)__/g, "$1")
    .replace(/_(.+?)_/g, "$1")
    .replace(/~~(.+?)~~/g, "$1")
    .replace(/`(.+?)`/g, "$1")
    .replace(/^#{1,6}\s+/gm, "")
    .replace(/^[-*+]\s+/gm, "")
    .replace(/^\d+\.\s+/gm, "")
    .replace(/\[(.+?)\]\(.+?\)/g, "$1")
    .replace(/^>\s+/gm, "")
    .replace(/---+/g, "")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

function escapeHtml(str) {
  if (!str) return "";
  return String(str).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function escapeAttr(str) {
  return String(str).replace(/'/g, "\\'").replace(/"/g, "&quot;");
}

// ═══════════════════════════════════════════════════════════
// ACTIVE SESSIONS & APPROVALS (ORCHESTRATOR HUD)
// ═══════════════════════════════════════════════════════════

let _reviseTargetJobId = null;
const _notifiedAwaitingIds = new Set();
let _orchInitialLoadDone = false;

async function loadOrchestratorJobs() {
  try {
    const r = await fetch(`${API}/orchestrator/jobs?limit=30`);
    if (!r.ok) return;
    const data = await r.json();
    const jobs = data.jobs || [];
    state.orchJobs = jobs;

    // Fire a Windows desktop toast + voice alert for any newly appearing awaiting_sujay job
    for (const j of jobs) {
      if (j.state === "awaiting_sujay" && !_notifiedAwaitingIds.has(j.id)) {
        _notifiedAwaitingIds.add(j.id);
        if (_orchInitialLoadDone) {
          const ch = (j.workflow || "studio").replace(/-/g, " ");
          notifyDesktop(
            `ATLAS · Review Needed (${ch.toUpperCase()})`,
            `${j.title} — click to open in STUDIO tab.`
          );
          speakProactiveAlert(`Sir, ${ch} needs your review in the Studio tab.`);
        }
      }
    }
    _orchInitialLoadDone = true;
    renderCards();
  } catch (err) {
    console.debug("Orchestrator jobs load failed:", err);
  }
}

function renderOrchestratorCardHTML(job) {
  const wf = job.workflow || "custom";
  const wo = job.worker_output || {};
  const verdict = wo.video_reviewer_verdict || job.qa_verdict || "—";
  const summary = wo.summary || job.qa_notes || job.error || (job.last_reply ? job.last_reply.slice(0, 140) : "");
  const isAwaiting = job.state === "awaiting_sujay";
  const isActive = ["queued", "running", "inspecting", "dispatched_to_publish"].includes(job.state);

  const links = [];
  if (wo.preview_url) {
    links.push(`<a href="${escapeAttr(wo.preview_url)}" target="_blank" rel="noopener">PREVIEW ↗</a>`);
  }
  if (job.thread_link) {
    links.push(`<a href="${escapeAttr(job.thread_link)}" target="_blank" rel="noopener">T3 THREAD ↗</a>`);
  }
  if (Array.isArray(wo.artifact_paths) && wo.artifact_paths.length) {
    const firstPath = wo.artifact_paths[0];
    const fileUrl = "file:///" + String(firstPath).replace(/\\/g, "/");
    const baseName = String(firstPath).split(/[\\/]/).pop();
    links.push(`<a href="${escapeAttr(fileUrl)}" title="${escapeAttr(firstPath)}">RENDER: ${escapeHtml(baseName)}</a>`);
  }

  const btns = [];
  const hasPlayableVideo = Array.isArray(wo.artifact_paths) &&
    wo.artifact_paths.some(p => /\.(mp4|mov|webm)$/i.test(String(p)));
  if (hasPlayableVideo) {
    btns.push(`<button class="cbtn pri" onclick="openVideoModal('${escapeAttr(job.id)}')">▶ WATCH VIDEO</button>`);
  }
  if (isAwaiting) {
    btns.push(`<button class="cbtn green" onclick="approveOrchJob('${escapeAttr(job.id)}')">APPROVE &amp; SCHEDULE</button>`);
    btns.push(`<button class="cbtn amber" onclick="openReviseModal('${escapeAttr(job.id)}', '${escapeAttr(job.title)}')">REQUEST CHANGES</button>`);
  }
  if (isAwaiting || isActive) {
    btns.push(`<button class="cbtn danger" onclick="cancelOrchJob('${escapeAttr(job.id)}')">CANCEL</button>`);
  }

  const canDismiss = !isAwaiting && !isActive;
  return `<div class="card orch-card ${isAwaiting ? "urgent" : ""}">
    <div class="bar"></div>
    <div class="card-row">
      ${canDismiss ? `<div class="card-check" title="Remove finished session" onclick="dismissOrchJob('${escapeAttr(job.id)}')"></div>` : ""}
      <div class="card-main" style="width:100%">
        <div class="orch-badges">
          <span class="orch-badge ch-${escapeAttr(wf)}">${escapeHtml(wf.replace("-", " "))}</span>
          <span class="orch-pill st-${escapeAttr(job.state)}">${escapeHtml(job.state.replace(/_/g, " "))}</span>
          <span class="when" style="margin-left:auto">${escapeHtml(relativeWhen(job.updated_at))}</span>
        </div>
        <div class="title">${escapeHtml(job.title)}</div>
        <div class="orch-submeta">
          <span>ID: ${escapeHtml(job.id)}</span>
          <span>REV ${job.revision_count}/${job.max_revisions}</span>
          <span>QA: ${escapeHtml(verdict)}</span>
          ${wo.proposed_publish_at_ist ? `<span>SLOT: ${escapeHtml(wo.proposed_publish_at_ist)}</span>` : ""}
        </div>
        ${summary ? `<div class="meta">${escapeHtml(summary)}</div>` : ""}
        ${links.length ? `<div class="orch-links">${links.join("")}</div>` : ""}
        ${btns.length ? `<div class="card-btns">${btns.join("")}</div>` : ""}
      </div>
    </div>
  </div>`;
}

async function approveOrchJob(jobId) {
  try {
    const r = await fetch(`${API}/orchestrator/jobs/${encodeURIComponent(jobId)}/approve`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ note: "Approved from ATLAS HUD" }),
    });
    if (r.ok) await loadOrchestratorJobs();
  } catch (err) { console.error("Approve failed:", err); }
}

function openReviseModal(jobId, title) {
  _reviseTargetJobId = jobId;
  const modal = document.getElementById("revise-modal");
  const head = document.getElementById("rm-head-title");
  const inp = document.getElementById("rm-feedback");
  if (head) head.textContent = `REQUEST CHANGES · ${title.slice(0, 36)}`;
  if (inp) inp.value = "";
  if (modal) modal.classList.add("on");
  setTimeout(() => inp?.focus(), 50);
}

function closeReviseModal() {
  _reviseTargetJobId = null;
  document.getElementById("revise-modal")?.classList.remove("on");
}

async function submitReviseModal() {
  const feedback = (document.getElementById("rm-feedback")?.value || "").trim();
  if (!_reviseTargetJobId || !feedback) return;
  const jid = _reviseTargetJobId;
  closeReviseModal();
  try {
    const r = await fetch(`${API}/orchestrator/jobs/${encodeURIComponent(jid)}/revise`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ feedback }),
    });
    if (r.ok) await loadOrchestratorJobs();
  } catch (err) { console.error("Revise failed:", err); }
}

async function cancelOrchJob(jobId) {
  try {
    const r = await fetch(`${API}/orchestrator/jobs/${encodeURIComponent(jobId)}/cancel`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reason: "Cancelled from ATLAS HUD" }),
    });
    if (r.ok) await loadOrchestratorJobs();
  } catch (err) { console.error("Cancel failed:", err); }
}

async function dismissOrchJob(jobId) {
  // Optimistically remove from HUD immediately, then persist in SQLite
  state.orchJobs = (state.orchJobs || []).filter(j => j.id !== jobId);
  renderCards();
  try {
    await fetch(`${API}/orchestrator/jobs/${encodeURIComponent(jobId)}/dismiss`, {
      method: "POST",
    });
  } catch (err) {
    console.error("Dismiss failed:", err);
    await loadOrchestratorJobs();
  }
}

// ── PER-TAB BULK SELECT & CROSS ALL ──
function _getBulkTargetsForTab(tab) {
  if (!tab || tab === "all") return [];
  if (tab === "orch") {
    return (state.orchJobs || []).filter(
      j => j.state !== "awaiting_sujay" && !["queued", "running", "inspecting", "dispatched_to_publish"].includes(j.state)
    );
  }
  return state.items.filter(i => !i.snoozed && !i.done && i.kind === tab);
}

function updateBulkBar() {
  const bar = document.getElementById("bulk-bar");
  const box = document.getElementById("bulk-box");
  const lbl = document.getElementById("bulk-label");
  const btn = document.getElementById("bulk-apply-btn");
  if (!bar) return;

  const tab = state.activeTab;
  const targets = _getBulkTargetsForTab(tab);
  if (tab === "all" || targets.length === 0) {
    bar.hidden = true;
    return;
  }

  const isSelected = !!state.bulkSelectedByTab[tab];
  const tabName = tab === "orch" ? "FINISHED STUDIO" : tab.toUpperCase();
  bar.hidden = false;
  if (box) {
    box.classList.toggle("checked", isSelected);
    box.textContent = isSelected ? "✓" : "";
  }
  if (lbl) {
    lbl.textContent = isSelected
      ? `SELECTED ALL ${targets.length} ${tabName}`
      : `SELECT ALL ${tabName} (${targets.length})`;
  }
  if (btn) {
    btn.textContent = tab === "orch"
      ? `CLEAR ${targets.length}`
      : `CROSS ${targets.length}`;
    btn.disabled = !isSelected;
    btn.style.opacity = isSelected ? "1" : "0.45";
  }
}

function toggleBulkSelectTab() {
  const tab = state.activeTab;
  if (!tab || tab === "all") return;
  state.bulkSelectedByTab[tab] = !state.bulkSelectedByTab[tab];
  updateBulkBar();
}

async function applyBulkCrossTab() {
  const tab = state.activeTab;
  if (!tab || tab === "all" || !state.bulkSelectedByTab[tab]) return;
  const targets = _getBulkTargetsForTab(tab);
  state.bulkSelectedByTab[tab] = false;
  if (tab === "orch") {
    for (const j of targets) {
      await dismissOrchJob(j.id);
    }
  } else {
    for (const item of targets) {
      toggleItem(item.id);
    }
  }
  updateBulkBar();
}

// ── DESKTOP NOTIFICATIONS (Electron IPC + Web fallback) ──
function notifyDesktop(title, body) {
  try {
    if (window.atlas?.notify) {
      window.atlas.notify(title, body);
      return;
    }
    if ("Notification" in window) {
      if (Notification.permission === "granted") {
        new Notification(title, { body });
      } else if (Notification.permission !== "denied") {
        Notification.requestPermission().then(p => {
          if (p === "granted") new Notification(title, { body });
        });
      }
    }
  } catch (_) {}
}

// ── INLINE VIDEO REVIEW MODAL ──
function openVideoModal(jobId) {
  const job = (state.orchJobs || []).find(j => j.id === jobId);
  if (!job) return;
  const wo = job.worker_output || {};
  const modal = document.getElementById("video-modal");
  const player = document.getElementById("vm-player");
  const titleEl = document.getElementById("vm-title");
  const metaEl = document.getElementById("vm-meta");
  const actEl = document.getElementById("vm-actions");

  if (titleEl) titleEl.textContent = `${(job.workflow || "STUDIO").toUpperCase()} · ${job.title}`;
  if (player) {
    player.src = `${API}/orchestrator/media/${encodeURIComponent(jobId)}?t=${Date.now()}`;
    player.load();
  }
  if (metaEl) {
    const bits = [
      `ID: ${job.id}`,
      `QA: ${wo.video_reviewer_verdict || job.qa_verdict || "—"}`,
      wo.proposed_publish_at_ist ? `Slot: ${wo.proposed_publish_at_ist}` : "",
    ].filter(Boolean).join(" · ");
    metaEl.innerHTML = `<div style="font-family:var(--mono);font-size:10px;color:var(--cy);margin-bottom:4px">${escapeHtml(bits)}</div>` +
      escapeHtml(wo.summary || job.qa_notes || "");
  }
  if (actEl) {
    const isAwaiting = job.state === "awaiting_sujay";
    actEl.innerHTML =
      `<button class="tm-cancel" onclick="closeVideoModal()">CLOSE</button>` +
      (isAwaiting
        ? `<button class="cbtn amber" onclick="closeVideoModal(); openReviseModal('${escapeAttr(job.id)}', '${escapeAttr(job.title)}')">REQUEST CHANGES</button>` +
          `<button class="tm-save" onclick="closeVideoModal(); approveOrchJob('${escapeAttr(job.id)}')">APPROVE &amp; SCHEDULE</button>`
        : "");
  }
  if (modal) modal.classList.add("on");
}

function closeVideoModal() {
  const player = document.getElementById("vm-player");
  if (player) {
    player.pause();
    player.removeAttribute("src");
    player.load();
  }
  document.getElementById("video-modal")?.classList.remove("on");
}

// ── CONTENT STUDIO PULSE & NIGHTLY EVALS (LEFT COLUMN) ──
async function loadStudioPulse() {
  try {
    const r = await fetch(`${API}/orchestrator/studio-pulse`);
    if (!r.ok) return;
    const data = await r.json();

    const upd = document.getElementById("studio-updated");
    if (upd) {
      upd.textContent = data.target_date
        ? `EVAL ${data.target_date}`
        : "LIVE";
    }

    const tg = document.getElementById("tg-status");
    if (tg) {
      tg.textContent = data.telegram_configured ? "TELEGRAM: LIVE" : "TELEGRAM: SET .ENV";
      tg.classList.toggle("on", !!data.telegram_configured);
    }

    const cl = document.getElementById("core-load");
    if (cl && data.orchestrator) {
      cl.textContent = data.orchestrator.awaiting > 0
        ? `${data.orchestrator.awaiting} AWAITING`
        : data.orchestrator.running > 0
          ? `${data.orchestrator.running} RUNNING`
          : "STANDBY";
    }

    const ch = data.channels || {};
    const tm = ch.twist_mechanics || {};
    const mr = ch.mic_respawn || {};
    const gr = ch.grain || {};
    const orch = data.orchestrator || {};
    const earn = data.earnings || {};

    // Top-bar studio status
    const topSt = document.getElementById("top-studio");
    if (topSt) {
      topSt.textContent = orch.awaiting > 0
        ? `STUDIO · ${orch.awaiting} AWAITING`
        : orch.running > 0
          ? `STUDIO · ${orch.running} RUNNING`
          : `STUDIO · ${orch.done || 0} SHIPPED`;
    }

    // Bottom bar: STUDIO · VIEWS
    const totalViews = Number(tm.views || 0) + Number(mr.views || 0);
    const totalVideos = Number(tm.videos || 0) + Number(mr.videos || 0);
    const viewsShort = totalViews >= 1000 ? `${(totalViews / 1000).toFixed(1)}K` : String(totalViews);
    const ringV = document.getElementById("ring-studio-views");
    const ringVTxt = document.getElementById("ring-studio-views-text");
    const bbViews = document.getElementById("bb-studio-views");
    if (ringV) ringV.setAttribute("stroke-dashoffset", (138.2 * (1 - Math.min(1, totalViews / 50000))).toFixed(1));
    if (ringVTxt) ringVTxt.textContent = viewsShort;
    if (bbViews) bbViews.innerHTML = `${totalViews.toLocaleString()} <small>· ${totalVideos} videos</small>`;

    // Bottom bar: STUDIO · QUEUE
    const ringQ = document.getElementById("ring-studio-queue");
    const ringQTxt = document.getElementById("ring-studio-queue-text");
    const bbQ = document.getElementById("bb-studio-queue");
    const qActive = (orch.running || 0) + (orch.awaiting || 0);
    const qTotal = Math.max(1, orch.total || 0);
    if (ringQ) ringQ.setAttribute("stroke-dashoffset", (138.2 * (1 - Math.min(1, (orch.done || 0) / qTotal))).toFixed(1));
    if (ringQTxt) ringQTxt.textContent = `${orch.done || 0}/${orch.total || 0}`;
    if (bbQ) bbQ.innerHTML = `${orch.running || 0} running <small>· ${orch.awaiting || 0} awaiting</small>`;

    // Bottom bar: EARNINGS · CR + VYRO
    const bbEarn = document.getElementById("bb-earnings");
    if (bbEarn) {
      const appUsd = Number(earn.approved_usd || 0).toFixed(2);
      const pendClips = Number(earn.pending_clips || 0);
      const estPend = Number(earn.est_pending_usd || 0);
      bbEarn.innerHTML = `$${appUsd} <small>approved · ${pendClips} pending${estPend > 0 ? ` (~$${estPend.toFixed(0)} est)` : ""}</small>`;
    }

    const cardsEl = document.getElementById("studio-cards");
    if (cardsEl) {
      const campsHtml = (mr.campaigns || []).map(c =>
        `<div>▸ ${escapeHtml(c.name)} · ${escapeHtml(c.rate)} · ${escapeHtml(c.budget)}</div>`
      ).join("");

      cardsEl.innerHTML = `
        <div class="st-card ch-twist-mechanics">
          <div class="st-card-head">
            <span class="st-card-name">TWIST MECHANICS</span>
            <button class="cbtn pri" onclick="quickDispatchChannel('twist-mechanics')">RUN SHORT</button>
          </div>
          <div class="st-stat-row">
            <span>VIEWS <b>${Number(tm.views || 0).toLocaleString()}</b></span>
            <span>VIDEOS <b>${tm.videos || 0}</b></span>
            <span>LAST ENG <b>${tm.latest_eng || 0}%</b></span>
          </div>
          <div class="st-brief">Today: ${escapeHtml(tm.today_brief || "No brief loaded")}</div>
        </div>

        <div class="st-card ch-mic-respawn">
          <div class="st-card-head">
            <span class="st-card-name">MIC RESPAWN</span>
            <button class="cbtn green" onclick="quickDispatchChannel('mic-respawn')">RUN CLIPS</button>
          </div>
          <div class="st-stat-row">
            <span>YT VIEWS <b>${Number(mr.views || 0).toLocaleString()}</b></span>
            <span>VIDEOS <b>${mr.videos || 0}</b></span>
          </div>
          ${campsHtml ? `<div class="st-camps">${campsHtml}</div>` : `<div class="st-brief">No funded campaigns loaded</div>`}
        </div>

        <div class="st-card ch-grain">
          <div class="st-card-head">
            <span class="st-card-name">GRAIN · @grain.animation</span>
            <button class="cbtn amber" onclick="quickDispatchChannel('grain')">RUN REEL</button>
          </div>
          <div class="st-stat-row">
            <span>STYLE <b>editorial2d / flat2d</b></span>
          </div>
          <div class="st-brief">Today: ${escapeHtml(gr.today_brief || "2-3 flagship Reels/wk")}</div>
        </div>
      `;
    }

    const evalsEl = document.getElementById("evals-list");
    if (evalsEl) {
      const reports = data.eval_reports || [];
      if (!reports.length) {
        evalsEl.innerHTML = `<div class="empty-note">No nightly eval reports yet.</div>`;
      } else {
        evalsEl.innerHTML = reports.map((rep, idx) => `
          <div class="vault-item ${idx === 0 ? "hot" : ""}" onclick="openEvalReport('${escapeAttr(rep.date)}')">
            <span class="fi">◈</span>
            <span class="fn">Content Eval · ${escapeHtml(rep.date)}</span>
            <span class="fm">${escapeHtml(rep.size_kb)} KB</span>
          </div>
        `).join("");
      }
    }
  } catch (err) {
    console.debug("Studio pulse load failed:", err);
  }
}

async function openEvalReport(dateStr) {
  try {
    const r = await fetch(`${API}/orchestrator/eval-report/${encodeURIComponent(dateStr)}`);
    if (!r.ok) return;
    const data = await r.json();
    openOverlay(
      `NIGHTLY CONTENT EVAL · ${data.date}`,
      renderMarkdownToHtml(data.content || ""),
      [],
      `SOURCE · ${data.path}`,
      { isHtml: true }
    );
  } catch (err) {
    console.error("Failed to open eval report:", err);
  }
}

async function triggerMorningDispatch() {
  try {
    const r = await fetch(`${API}/orchestrator/morning-dispatch?force=true`, { method: "POST" });
    const data = await r.json();
    await loadOrchestratorJobs();
    await loadStudioPulse();
    switchTab("orch");
    setCoreThought(
      data.dispatched_count
        ? `▸ Morning dispatch launched ${data.dispatched_count} studio session(s).`
        : `▸ Morning dispatch checked (${data.reason || "0 dispatched"}).`
    );
  } catch (err) {
    console.error("Morning dispatch failed:", err);
  }
}

async function quickDispatchChannel(workflow) {
  const prompts = {
    "twist-mechanics": "Execute today's Twist Mechanics Short brief from C:\\Content\\memory\\evals\\latest-briefs.json.",
    "mic-respawn": "Execute today's Mic Respawn funded clip slots from C:\\Content\\memory\\evals\\latest-briefs.json after live budget verification.",
    "grain": "Execute the next studio-grade editorial2d/flat2d GRAIN flagship Reel step from C:\\Content\\memory\\evals\\latest-briefs.json.",
  };
  try {
    await fetch(`${API}/orchestrator/dispatch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        project: "content",
        workflow,
        message: prompts[workflow] || `Run ${workflow} production workflow.`,
      }),
    });
    await loadOrchestratorJobs();
    switchTab("orch");
    setCoreThought(`▸ Dispatched ${workflow} production thread.`);
  } catch (err) {
    console.error("Quick dispatch failed:", err);
  }
}
