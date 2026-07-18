/* ═══════════════════════════════════════════════════════════
   ATLAS v4 — Frontend Controller (app.js)
   All fetch-based API calls, SSE streaming, DOM manipulation
   ═══════════════════════════════════════════════════════════ */

const API = window.location.origin;

// ── AUDIO CONTEXT (Web Audio API — bypasses system-level audio processing) ──
let _audioCtx = null;
function getAudioContext() {
  if (!_audioCtx || _audioCtx.state === "closed") {
    _audioCtx = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: 24000 });
  }
  if (_audioCtx.state === "suspended") _audioCtx.resume();
  return _audioCtx;
}

// ── STATE ──
const state = {
  conversation: [],
  muted: false,
  recording: false,
  speaking: false,
  processing: false,
  activeTab: "all",
  interrupts: [],          // unified list: {id, kind, title, meta, urgent, done, data}
  unreadCount: 0,
  eventsToday: 0,
  pendingTasks: 0,
  connectors: { gmail: "down", cal: "down", vault: "down", voice: "down" },
  mediaRecorder: null,
  audioChunks: [],
  abortController: null,   // for cancelling in-flight chat
  currentAudio: null,       // currently playing Audio element (for cancel)
  ttsAborted: false,        // flag to stop queued TTS chunks
};

// ── BOOT ──
document.addEventListener("DOMContentLoaded", () => {
  updateClock();
  setInterval(updateClock, 1000);
  updateGreeting();
  initWaveform();
  bindInputEvents();
  checkConnectors();
  loadInitialData();

  // Listen for global stop command from Electron (Ctrl+Shift+X)
  if (window.atlas && window.atlas.onStop) {
    window.atlas.onStop(() => stopSpeaking());
  }

  // Escape key stops ATLAS when processing or speaking
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && (state.processing || state.speaking)) {
      stopSpeaking();
    }
  });
});

// ═══════════════════════════════════════════════════════════
// CLOCK & GREETING
// ═══════════════════════════════════════════════════════════

function updateClock() {
  const now = new Date();
  const opts = { weekday: "short", day: "2-digit", month: "short", year: "numeric" };
  document.getElementById("top-date").textContent = now.toLocaleDateString("en-GB", opts).toUpperCase();
  document.getElementById("top-time").textContent = now.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function updateGreeting() {
  const h = new Date().getHours();
  let tag, body;
  if (h < 5)       { tag = "LATE NIGHT"; body = "Burning the midnight oil, <b>sir</b>. How can I assist?"; }
  else if (h < 12)  { tag = "GOOD MORNING"; body = "Good morning, <b>sir</b>. Systems are online and ready."; }
  else if (h < 17)  { tag = "GOOD AFTERNOON"; body = "Good afternoon, <b>sir</b>. What shall we work on?"; }
  else if (h < 21)  { tag = "GOOD EVENING"; body = "Good evening, <b>sir</b>. Ready for your commands."; }
  else              { tag = "LATE EVENING"; body = "Late evening, <b>sir</b>. Systems standing by."; }
  document.getElementById("greeting-tag").textContent = tag;
  document.getElementById("greeting-body").innerHTML = body;
}

// ═══════════════════════════════════════════════════════════
// INPUT EVENTS
// ═══════════════════════════════════════════════════════════

function bindInputEvents() {
  const input = document.getElementById("voice-in");

  // Enter to send
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      const msg = input.value.trim();
      if (!msg) return;
      input.value = "";
      sendChat(msg);
    }
  });

  // Cmd/Ctrl+K for command palette
  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key === "k") {
      e.preventDefault();
      openCommandPalette();
    }
    // Escape to close overlay
    if (e.key === "Escape") {
      closeOverlay();
    }
  });

  // Mic button — click to toggle recording
  const mic = document.getElementById("mic-btn");
  mic.addEventListener("click", toggleRecording);
}

// ═══════════════════════════════════════════════════════════
// CHAT — SSE STREAMING
// ═══════════════════════════════════════════════════════════

async function sendChat(message, route) {
  if (state.processing) return;

  // Add user message to conversation
  state.conversation.push({ role: "user", content: message });

  // Show in trail
  addTrailMessage("user", message);

  // UI → processing
  setProcessing(true, "Analyzing your request...");
  setTopologyThinking(["triage"]);
  setCoreState("PROCESSING", "Routing intent...");

  // Prepare request
  const body = { message, conversation: state.conversation.slice(-10) };
  if (route) body.route = route;

  try {
    // Cancel any in-flight request and stop ongoing TTS
    if (state.abortController) state.abortController.abort();
    stopSpeaking();
    state.abortController = new AbortController();

    const resp = await fetch(`${API}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: state.abortController.signal,
    });

    if (!resp.ok) {
      throw new Error(`Chat error: ${resp.status}`);
    }

    // SSE stream
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let fullResponse = "";
    let buffer = "";
    let firstChunkPromise = null;
    let firstChunkSent = false;

    setTopologyThinking(["intel"]);
    setCoreState("ACTIVE", "Generating response...");

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;

      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop(); // keep incomplete line

      for (const line of lines) {
        if (!line.startsWith("data: ")) continue;
        const payload = line.slice(6).trim();
        if (!payload) continue;

        try {
          const evt = JSON.parse(payload);

          if (evt.type === "text_delta") {
            fullResponse += evt.text;
            updateResponseDisplay(fullResponse);
            setThinkingText(evt.text);

            // Pre-fetch first TTS chunk as soon as we have a complete sentence
            if (!firstChunkSent && !state.muted && fullResponse.length > 20) {
              const sentenceEnd = fullResponse.search(/[.!?\n]\s/);
              if (sentenceEnd > 10) {
                const cleaned = stripMarkdownForSpeech(fullResponse.substring(0, sentenceEnd + 1));
                const firstChunkText = splitIntoSpeechChunks(cleaned)[0];
                if (firstChunkText) {
                  firstChunkPromise = fetchTTSAudio(firstChunkText);
                  firstChunkSent = true;
                }
              }
            }
          } else if (evt.type === "intent") {
            setCoreState("ACTIVE", `Intent: ${evt.intent} (${Math.round((evt.confidence || 0) * 100)}%)`);
          } else if (evt.type === "done") {
            // Stream complete
          } else if (evt.type === "error") {
            fullResponse = `Error: ${evt.message || "Unknown error"}`;
            document.getElementById("atlas-response").textContent = fullResponse;
          }
        } catch (_) {
          // Skip malformed JSON
        }
      }
    }

    // Save assistant response
    if (fullResponse) {
      state.conversation.push({ role: "assistant", content: fullResponse });
      addTrailMessage("assistant", fullResponse);

      if (!state.muted && fullResponse) {
        speak(stripMarkdownForSpeech(fullResponse), firstChunkPromise);
      }
    }

  } catch (err) {
    if (err.name !== "AbortError") {
      document.getElementById("atlas-response").textContent = `Connection error: ${err.message}`;
    }
  } finally {
    setProcessing(false);
    setTopologyIdle();
    setCoreState("STANDBY", "Awaiting instructions, sir.");
    state.abortController = null;
  }
}

// ═══════════════════════════════════════════════════════════
// VOICE — TTS & STT
// ═══════════════════════════════════════════════════════════

async function speak(text, prefetchedFirstBlob) {
  if (state.muted || !text) return;
  state.speaking = true;
  state.ttsAborted = false;
  updateSpeakingUI(true);

  const chunks = splitIntoSpeechChunks(text);
  let nextBlobPromise = null;

  try {
    for (let i = 0; i < chunks.length; i++) {
      if (state.ttsAborted) break;

      // First chunk: use the pre-fetched blob from streaming if available
      const blobPromise = (i === 0 && prefetchedFirstBlob)
        ? prefetchedFirstBlob
        : (nextBlobPromise || fetchTTSAudio(chunks[i]));

      // Pre-fetch the NEXT chunk while we play this one
      nextBlobPromise = (i + 1 < chunks.length)
        ? fetchTTSAudio(chunks[i + 1])
        : null;

      const blob = await blobPromise;
      if (!blob || state.ttsAborted) break;
      await playAudioBlob(blob);
    }
  } catch (err) {
    console.error("TTS error:", err);
  }

  state.speaking = false;
  state.currentAudio = null;
  updateSpeakingUI(false);
}

function stopSpeaking() {
  state.ttsAborted = true;
  if (state.currentAudio) {
    try { state.currentAudio.stop(); } catch (_) {}
    state.currentAudio = null;
  }
  // Also abort any in-flight chat request
  if (state.abortController) {
    state.abortController.abort();
    state.abortController = null;
  }
  state.speaking = false;
  state.processing = false;
  updateSpeakingUI(false);
  setProcessing(false);
  setTopologyIdle();
  setCoreState("STANDBY", "Awaiting instructions, sir.");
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
  } catch {
    return null;
  }
}

function playAudioBlob(blob) {
  return new Promise(async (resolve) => {
    try {
      const ctx = getAudioContext();
      const arrayBuf = await blob.arrayBuffer();
      const audioBuf = await ctx.decodeAudioData(arrayBuf);

      const source = ctx.createBufferSource();
      source.buffer = audioBuf;

      // Gain node for volume control — slight boost for clarity
      const gain = ctx.createGain();
      gain.gain.value = 1.3;

      source.connect(gain);
      gain.connect(ctx.destination);

      state.currentAudio = source;
      source.onended = () => resolve();
      source.start(0);
    } catch (err) {
      console.error("Audio playback error:", err);
      resolve();
    }
  });
}

function updateSpeakingUI(isSpeaking) {
  const orb = document.getElementById("orb-wrap");
  const resp = document.getElementById("atlas-response");
  const voiceNode = document.getElementById("tn-voice");
  const waveform = document.getElementById("waveform");
  const stopBtn = document.getElementById("stop-btn");

  if (isSpeaking) {
    orb.classList.add("speaking");
    resp.classList.add("speaking");
    voiceNode?.classList.add("speaking");
    waveform.style.display = "flex";
    if (stopBtn) stopBtn.style.display = "inline-block";
    const badge = voiceNode?.querySelector(".live-badge");
    if (badge) badge.textContent = "LIVE";
  } else {
    orb.classList.remove("speaking");
    resp.classList.remove("speaking");
    voiceNode?.classList.remove("speaking");
    waveform.style.display = "none";
    if (stopBtn && !state.processing) stopBtn.style.display = "none";
    const badge = voiceNode?.querySelector(".live-badge");
    if (badge) badge.textContent = "READY";
  }
}

async function toggleRecording() {
  if (state.recording) {
    stopRecording();
  } else {
    startRecording();
  }
}

async function startRecording() {
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    state.mediaRecorder = new MediaRecorder(stream);
    state.audioChunks = [];

    state.mediaRecorder.ondataavailable = (e) => {
      if (e.data.size > 0) state.audioChunks.push(e.data);
    };

    state.mediaRecorder.onstop = async () => {
      stream.getTracks().forEach(t => t.stop());
      const blob = new Blob(state.audioChunks, { type: "audio/webm" });
      await transcribeAudio(blob);
    };

    state.mediaRecorder.start();
    state.recording = true;
    document.getElementById("mic-btn").classList.add("recording");
    document.getElementById("mic-btn").textContent = "⏹";
    setModeLabel("LISTENING");
  } catch (err) {
    console.error("Mic access denied:", err);
    document.getElementById("atlas-response").textContent = "Microphone access denied. Please allow mic access.";
  }
}

function stopRecording() {
  if (state.mediaRecorder && state.mediaRecorder.state !== "inactive") {
    state.mediaRecorder.stop();
  }
  state.recording = false;
  document.getElementById("mic-btn").classList.remove("recording");
  document.getElementById("mic-btn").textContent = "🎙";
  setModeLabel("STANDBY");
}

async function transcribeAudio(blob) {
  setProcessing(true, "Transcribing audio...");
  try {
    const form = new FormData();
    form.append("file", blob, "recording.webm");

    const resp = await fetch(`${API}/voice/stt`, {
      method: "POST",
      body: form,
    });

    if (!resp.ok) throw new Error("STT failed");
    const data = await resp.json();

    if (data.text) {
      document.getElementById("voice-in").value = data.text;
      // Auto-send transcribed text
      sendChat(data.text);
    }
  } catch (err) {
    console.error("STT error:", err);
    document.getElementById("atlas-response").textContent = "Transcription failed. Please type your command.";
    setProcessing(false);
  }
}

// ═══════════════════════════════════════════════════════════
// CONNECTOR STATUS
// ═══════════════════════════════════════════════════════════

async function checkConnectors() {
  // Health
  try {
    const r = await fetch(`${API}/health`);
    if (r.ok) updateConnector("vault", "up");
    else updateConnector("vault", "down");
  } catch { updateConnector("vault", "down"); }

  // Gmail
  try {
    const r = await fetch(`${API}/gmail/unread?max_results=1`);
    if (r.ok) updateConnector("gmail", "up");
    else updateConnector("gmail", "warn");
  } catch { updateConnector("gmail", "down"); }

  // Calendar
  try {
    const r = await fetch(`${API}/calendar/today`);
    if (r.ok) updateConnector("cal", "up");
    else updateConnector("cal", "warn");
  } catch { updateConnector("cal", "down"); }

  // Voice (always local)
  try {
    const r = await fetch(`${API}/voice/voices`);
    if (r.ok) updateConnector("voice", "up");
    else updateConnector("voice", "warn");
  } catch { updateConnector("voice", "down"); }

  // Recheck every 60s
  setTimeout(checkConnectors, 60000);
}

function updateConnector(name, status) {
  state.connectors[name] = status;
  const el = document.getElementById(`conn-${name}`);
  if (!el) return;
  el.className = "conn";
  if (status === "warn") el.classList.add("warn");
  else if (status === "down") el.classList.add("down");

  // Update system arc
  const total = Object.values(state.connectors).length;
  const up = Object.values(state.connectors).filter(s => s === "up").length;
  const pct = (up / total) * 100;
  const arc = document.getElementById("arc-system");
  if (arc) {
    const circumference = 2 * Math.PI * 14; // ~88
    arc.setAttribute("stroke-dashoffset", circumference * (1 - pct / 100));
    arc.setAttribute("stroke", pct === 100 ? "#4fd1ff" : pct > 50 ? "#ffb547" : "#ff5c5c");
  }
  const sysText = document.getElementById("bot-system");
  if (sysText) {
    sysText.innerHTML = pct === 100
      ? `OK <small>all services</small>`
      : `${up}/${total} <small>services up</small>`;
  }
}

// ═══════════════════════════════════════════════════════════
// INITIAL DATA LOAD
// ═══════════════════════════════════════════════════════════

async function loadInitialData() {
  await Promise.allSettled([
    loadUnread(),
    loadCalendarToday(),
    loadBudget(),
  ]);
  updateBottomBar();
}

async function loadUnread() {
  try {
    const r = await fetch(`${API}/gmail/unread?max_results=20`);
    if (!r.ok) return;
    const data = await r.json();
    state.unreadCount = data.count || 0;

    // Add emails to interrupts
    (data.messages || []).forEach((msg, i) => {
      state.interrupts.push({
        id: `email-${msg.id || i}`,
        kind: "email",
        title: msg.subject || "(No subject)",
        meta: `From: ${msg.from || "Unknown"}`,
        urgent: false,
        done: false,
        data: msg,
      });
    });

    // Update mail sensor node
    const mailNode = document.getElementById("tn-mail");
    if (mailNode) {
      mailNode.querySelector(".s2").textContent = `${state.unreadCount} new`;
    }

    renderInterrupts();
  } catch (err) {
    console.error("Load unread failed:", err);
  }
}

async function loadCalendarToday() {
  try {
    const r = await fetch(`${API}/calendar/today`);
    if (!r.ok) return;
    const data = await r.json();
    state.eventsToday = data.count || 0;

    // Add events to interrupts
    (data.events || []).forEach((evt, i) => {
      const start = evt.start ? new Date(evt.start) : null;
      const timeStr = start ? start.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" }) : "All day";

      state.interrupts.push({
        id: `event-${evt.id || i}`,
        kind: "events",
        title: evt.summary || "(No title)",
        meta: timeStr + (evt.location ? ` — ${evt.location}` : ""),
        urgent: false,
        done: false,
        data: evt,
      });
    });

    // Update calendar sensor node
    const calNode = document.getElementById("tn-calendar");
    if (calNode) {
      calNode.querySelector(".s2").textContent = `${state.eventsToday} today`;
    }

    renderInterrupts();
  } catch (err) {
    console.error("Load calendar failed:", err);
  }
}

async function loadBudget() {
  try {
    const r = await fetch(`${API}/budget`);
    if (!r.ok) return;
    const data = await r.json();
    const cost = data.total_cost_usd ?? 0;
    document.getElementById("bot-cost").innerHTML = `$${cost.toFixed(2)} <small>this month</small>`;
  } catch (err) {
    console.error("Load budget failed:", err);
  }
}

function updateBottomBar() {
  document.getElementById("bot-inbox").innerHTML = `${state.unreadCount} <small>messages</small>`;
  document.getElementById("bot-sched").innerHTML = `${state.eventsToday} <small>events today</small>`;
  document.getElementById("bot-tasks").innerHTML = `${state.pendingTasks} <small>pending</small>`;
}

// ═══════════════════════════════════════════════════════════
// INTERRUPTS / RIGHT PANEL
// ═══════════════════════════════════════════════════════════

function renderInterrupts() {
  const list = document.getElementById("interrupts-list");
  const tab = state.activeTab;

  const filtered = tab === "all"
    ? state.interrupts
    : state.interrupts.filter(i => i.kind === tab);

  list.innerHTML = filtered.map(item => `
    <div class="r-item ${item.urgent ? "urgent" : ""} ${item.done ? "done" : ""}" data-id="${item.id}">
      <div class="r-row">
        <div class="r-check" onclick="toggleItem('${item.id}')">${item.done ? "" : ""}</div>
        <div class="r-body">
          <div class="rt-kind">
            ${item.kind.toUpperCase()}
            <span class="when">${item.data?.when || ""}</span>
          </div>
          <div class="rt-title">${escapeHtml(item.title)}</div>
          <div class="rt-meta">${escapeHtml(item.meta)}</div>
          ${item.kind === "email" ? `
            <div class="r-actions">
              <button class="btn" onclick="drillDownEmail('${item.id}')">VIEW</button>
              <button class="btn" onclick="replyEmail('${item.id}')">REPLY</button>
            </div>
          ` : ""}
          ${item.kind === "events" ? `
            <div class="r-actions">
              <button class="btn" onclick="drillDownEvent('${item.id}')">DETAILS</button>
            </div>
          ` : ""}
        </div>
      </div>
    </div>
  `).join("");

  // Update count
  const pending = state.interrupts.filter(i => !i.done).length;
  document.getElementById("interrupts-count").textContent = pending;
  state.pendingTasks = state.interrupts.filter(i => i.kind === "tasks" && !i.done).length;
  updateBottomBar();
}

function switchTab(tab) {
  state.activeTab = tab;
  document.querySelectorAll(".r-tab").forEach(t => {
    t.classList.toggle("active", t.dataset.tab === tab);
  });
  renderInterrupts();
}

function toggleItem(id) {
  const item = state.interrupts.find(i => i.id === id);
  if (item) {
    item.done = !item.done;
    renderInterrupts();

    // If email, mark read on backend
    if (item.kind === "email" && item.done && item.data?.id) {
      fetch(`${API}/gmail/mark-read/${item.data.id}`, { method: "POST" }).catch(() => {});
    }
  }
}

function addTask() {
  const title = prompt("Task description:");
  if (!title) return;

  state.interrupts.unshift({
    id: `task-${Date.now()}`,
    kind: "tasks",
    title,
    meta: "Added just now",
    urgent: false,
    done: false,
    data: { when: "NOW" },
  });
  renderInterrupts();
}

// ═══════════════════════════════════════════════════════════
// DRILL-DOWNS (CENTER OVERLAY)
// ═══════════════════════════════════════════════════════════

function openOverlay(title, html) {
  document.getElementById("co-title").textContent = title;
  document.getElementById("co-body").innerHTML = html;
  document.getElementById("center-overlay").classList.add("on");
}

function closeOverlay() {
  document.getElementById("center-overlay").classList.remove("on");
}

async function drillDownEmail(id) {
  const item = state.interrupts.find(i => i.id === id);
  if (!item?.data) return;

  openOverlay("EMAIL DETAIL", "<p>Loading thread...</p>");

  if (item.data.threadId) {
    try {
      const r = await fetch(`${API}/gmail/thread/${item.data.threadId}`);
      if (r.ok) {
        const thread = await r.json();
        const msgs = (thread.messages || [thread]).map(m => `
          <div style="margin-bottom:14px;padding:10px;border-left:2px solid rgba(79,209,255,.3);">
            <div style="font:500 10px 'JetBrains Mono';color:#4fd1ff;margin-bottom:4px;">${escapeHtml(m.from || "Unknown")}</div>
            <div style="font:400 12px/1.5 'Space Grotesk';color:#cfe6f5;">${escapeHtml(m.snippet || m.body || "")}</div>
          </div>
        `).join("");
        document.getElementById("co-body").innerHTML = msgs;
        return;
      }
    } catch (err) {
      console.error("Thread fetch failed:", err);
    }
  }

  document.getElementById("co-body").innerHTML = `
    <div style="padding:10px;">
      <div style="font:500 13px 'Space Grotesk';color:#e6f4ff;margin-bottom:8px;">${escapeHtml(item.title)}</div>
      <div style="font:400 11px 'Space Grotesk';color:rgba(207,230,245,.7);">${escapeHtml(item.meta)}</div>
      <div style="margin-top:12px;font:400 12px/1.5 'Space Grotesk';color:#cfe6f5;">${escapeHtml(item.data.snippet || "")}</div>
    </div>
  `;
}

async function replyEmail(id) {
  const item = state.interrupts.find(i => i.id === id);
  if (!item?.data) return;
  // Route through chat — let ATLAS draft the reply
  sendChat(`Draft a reply to the email "${item.title}" from ${item.data.from || "the sender"}. Keep it concise and professional.`, "draft_reply");
}

function drillDownEvent(id) {
  const item = state.interrupts.find(i => i.id === id);
  if (!item?.data) return;

  const evt = item.data;
  openOverlay("EVENT DETAIL", `
    <div style="padding:10px;">
      <div style="font:500 16px 'Space Grotesk';color:#e6f4ff;margin-bottom:12px;">${escapeHtml(evt.summary || "")}</div>
      <div style="font:400 11px 'JetBrains Mono';color:#4fd1ff;margin-bottom:8px;">${evt.start || ""} — ${evt.end || ""}</div>
      ${evt.location ? `<div style="font:400 11px 'Space Grotesk';color:rgba(207,230,245,.7);margin-bottom:8px;">📍 ${escapeHtml(evt.location)}</div>` : ""}
      ${evt.description ? `<div style="margin-top:12px;font:400 12px/1.5 'Space Grotesk';color:#cfe6f5;">${escapeHtml(evt.description)}</div>` : ""}
      ${evt.attendees?.length ? `
        <div style="margin-top:14px;font:500 10px 'JetBrains Mono';letter-spacing:.2em;color:rgba(79,209,255,.7);margin-bottom:6px;">ATTENDEES</div>
        ${evt.attendees.map(a => `<div style="font:400 11px 'Space Grotesk';color:rgba(207,230,245,.7);">${escapeHtml(a.name || a.email)} — ${a.response}</div>`).join("")}
      ` : ""}
    </div>
  `);
}

// ═══════════════════════════════════════════════════════════
// TOPOLOGY NODE STATES
// ═══════════════════════════════════════════════════════════

function setTopologyThinking(agentNames) {
  // Reset all
  document.querySelectorAll(".tn").forEach(n => {
    n.classList.remove("thinking");
    const s1 = n.querySelector(".s1");
    if (s1) s1.textContent = "Idle";
    const prog = n.querySelector(".prog i");
    if (prog) prog.style.width = "0%";
  });

  // Activate specified
  agentNames.forEach(name => {
    const node = document.getElementById(`tn-${name}`);
    if (node) {
      node.classList.add("thinking");
      const s1 = node.querySelector(".s1");
      if (s1) s1.textContent = "Active";
      const prog = node.querySelector(".prog i");
      if (prog) {
        prog.style.width = "0%";
        animateProgress(prog);
      }
    }
  });
}

function setTopologyIdle() {
  document.querySelectorAll(".tn").forEach(n => {
    n.classList.remove("thinking");
    const s1 = n.querySelector(".s1");
    if (s1) s1.textContent = "Idle";
    const prog = n.querySelector(".prog i");
    if (prog) prog.style.width = "0%";
  });
}

function animateProgress(el) {
  let width = 0;
  const interval = setInterval(() => {
    width += Math.random() * 15;
    if (width >= 100) {
      el.style.width = "100%";
      clearInterval(interval);
    } else {
      el.style.width = width + "%";
    }
  }, 300);
}

// ═══════════════════════════════════════════════════════════
// CORE PROCESSOR BAR
// ═══════════════════════════════════════════════════════════

function setCoreState(loadText, subText) {
  document.getElementById("core-load").textContent = loadText;
  document.getElementById("core-sub").textContent = subText;
}

// ═══════════════════════════════════════════════════════════
// PROCESSING STATE
// ═══════════════════════════════════════════════════════════

function setProcessing(isProcessing, text) {
  state.processing = isProcessing;
  const thinkLine = document.getElementById("thinking-line");
  const modeLabel = document.getElementById("mode-label");
  const stopBtn = document.getElementById("stop-btn");

  if (isProcessing) {
    thinkLine.style.display = "block";
    setThinkingText(text || "Processing...");
    modeLabel.textContent = "ACTIVE";
    if (stopBtn) stopBtn.style.display = "inline-block";
  } else {
    thinkLine.style.display = "none";
    modeLabel.textContent = "STANDBY";
    if (stopBtn) stopBtn.style.display = "none";
  }
}

function setThinkingText(text) {
  const el = document.getElementById("thinking-text");
  if (el && text) el.textContent = text;
}

function setModeLabel(text) {
  document.getElementById("mode-label").textContent = text;
}

// ═══════════════════════════════════════════════════════════
// CONVERSATION TRAIL
// ═══════════════════════════════════════════════════════════

function addTrailMessage(role, text) {
  const trail = document.getElementById("trail");
  trail.style.display = "flex";

  const div = document.createElement("div");
  div.style.cssText = `
    font: 400 11px/1.5 'Space Grotesk';
    color: ${role === "user" ? "rgba(207,230,245,.7)" : "#4fd1ff"};
    padding: 4px 0;
    border-bottom: 1px solid rgba(79,209,255,.08);
  `;

  const prefix = role === "user" ? "▸ YOU: " : "▸ ATLAS: ";
  const truncated = text.length > 120 ? text.slice(0, 120) + "..." : text;
  div.textContent = prefix + truncated;
  trail.appendChild(div);

  // Keep last 6 messages
  while (trail.children.length > 6) {
    trail.removeChild(trail.firstChild);
  }

  trail.scrollTop = trail.scrollHeight;
}

// ═══════════════════════════════════════════════════════════
// WAVEFORM
// ═══════════════════════════════════════════════════════════

function initWaveform() {
  const wf = document.getElementById("waveform");
  for (let i = 0; i < 24; i++) {
    const bar = document.createElement("i");
    bar.style.animationDelay = `${i * 0.05}s`;
    bar.style.height = "20px";
    wf.appendChild(bar);
  }
}

// ═══════════════════════════════════════════════════════════
// BRIEF ME
// ═══════════════════════════════════════════════════════════

function sendBrief() {
  sendChat("Give me a brief. Summarize my inbox, today's calendar, and any pending tasks. Be concise.", "brief");
}

// ═══════════════════════════════════════════════════════════
// COMMAND PALETTE
// ═══════════════════════════════════════════════════════════

function openCommandPalette() {
  const commands = [
    { label: "Brief Me", desc: "Morning briefing — inbox, calendar, tasks", action: () => sendBrief() },
    { label: "Check Email", desc: "Scan inbox for new messages", action: () => sendChat("Check my email inbox and summarize what's new.", "email_check") },
    { label: "Today's Schedule", desc: "Show today's calendar events", action: () => sendChat("What's on my calendar today?", "calendar") },
    { label: "Sync Vault", desc: "Refresh vault context", action: () => sendChat("Sync and refresh vault context.", "sync") },
    { label: "System Status", desc: "Check all connector status", action: () => sendChat("Give me a system status report.", "status") },
    { label: "Add Task", desc: "Add a new task to the list", action: () => addTask() },
  ];

  const html = commands.map((cmd, i) => `
    <div style="padding:10px 14px;border:1px solid rgba(79,209,255,.14);margin-bottom:6px;border-radius:2px;cursor:pointer;transition:all .15s;"
         onmouseover="this.style.borderColor='#4fd1ff';this.style.background='rgba(79,209,255,.08)'"
         onmouseout="this.style.borderColor='rgba(79,209,255,.14)';this.style.background='transparent'"
         onclick="closeOverlay();window._cmdActions[${i}]()">
      <div style="font:500 12px 'Space Grotesk';color:#e6f4ff;">${cmd.label}</div>
      <div style="font:400 10px 'JetBrains Mono';color:rgba(207,230,245,.5);margin-top:3px;">${cmd.desc}</div>
    </div>
  `).join("");

  window._cmdActions = commands.map(c => c.action);
  openOverlay("COMMAND PALETTE", html);
}

// ═══════════════════════════════════════════════════════════
// MUTE TOGGLE
// ═══════════════════════════════════════════════════════════

function toggleMute() {
  state.muted = !state.muted;
  const btn = document.querySelector(".btn.amber");
  if (btn) {
    btn.textContent = state.muted ? "UNMUTE" : "MUTE";
    btn.style.opacity = state.muted ? "1" : "";
  }

  if (state.muted) {
    sendChat("Muting voice output.", "mute");
  }
}

// ═══════════════════════════════════════════════════════════
// UTILITY
// ═══════════════════════════════════════════════════════════

function updateResponseDisplay(text) {
  const el = document.getElementById("atlas-response");
  if (text.length <= 300) {
    el.textContent = text;
    return;
  }
  // For longer text, show first ~280 chars, cut at a sentence or line boundary
  let cut = text.lastIndexOf(". ", 280);
  if (cut < 100) cut = text.lastIndexOf("\n", 280);
  if (cut < 100) cut = text.lastIndexOf(" ", 280);
  if (cut < 100) cut = 280;
  el.textContent = text.substring(0, cut + 1).trim() + " ...";
}

function stripMarkdownForSpeech(text) {
  return text
    .replace(/\*\*(.+?)\*\*/g, "$1")   // **bold**
    .replace(/\*(.+?)\*/g, "$1")        // *italic*
    .replace(/__(.+?)__/g, "$1")        // __bold__
    .replace(/_(.+?)_/g, "$1")          // _italic_
    .replace(/~~(.+?)~~/g, "$1")        // ~~strikethrough~~
    .replace(/`(.+?)`/g, "$1")          // `code`
    .replace(/^#{1,6}\s+/gm, "")        // # headings
    .replace(/^[-*+]\s+/gm, "")         // - bullet lists
    .replace(/^\d+\.\s+/gm, "")         // 1. numbered lists
    .replace(/\[(.+?)\]\(.+?\)/g, "$1") // [links](url)
    .replace(/^>\s+/gm, "")             // > blockquotes
    .replace(/---+/g, "")               // horizontal rules
    .replace(/\n{3,}/g, "\n\n")         // collapse excess newlines
    .trim();
}

function escapeHtml(str) {
  if (!str) return "";
  return str.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}
