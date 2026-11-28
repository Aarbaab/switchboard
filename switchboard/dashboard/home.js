/* Overview: what Switchboard is, in 30 seconds, with a way straight into the live demo. */
(() => {
  const { $, esc, icon, api, getCatalog } = SB;
  let rendered = false;

  const FEATURES = [
    ["talk", "phone", "Talk to the agent", "Call it from your browser with your voice, or type. Interrupt it, change your mind, switch to French, or try to break it."],
    ["monitor", "chart", "See the business", "Five weeks of call history in plain charts: where callers drop out, which traffic makes money, what callers ask for that the line doesn't offer."],
    ["experiment", "flask", "Read an A/B test properly", "Two opening greetings compared with confidence intervals, guardrail metrics and a fixed sample size, plus the trap that flips the answer."],
    ["governance", "shield", "Keep it safe", "Hard limits the AI can't talk its way past, a change log on the chart it could have moved, and 69 role-played callers that must pass before any change ships."],
  ];

  const FLOW = [
    ["01", "mic", "Caller", "Speaks in the browser. Audio is streamed as 8 kHz μ-law, the same format a phone call uses.", "AudioWorklet · WebSocket"],
    ["02", "zap", "Voice bridge", "Handles interruptions, silence, time limits and hang-ups, and removes card numbers from the transcript.", "voice_bridge.py"],
    ["03", "cpu", "AI model", "Has the conversation and calls tools. It never decides price, eligibility or who gets the call.", "Gemini Live · OpenAI Realtime"],
    ["04", "route", "Rules engine", "Validates the answers, applies the rules and runs a buyer auction. Every buyer's reason is logged.", "engine.py"],
    ["05", "database", "Analytics", "Every call, event and tool call is stored and feeds the live panel, the dashboards and the A/B test.", "SQLite · SVG charts"],
  ];

  const HIGHLIGHTS = [
    ["route", "The AI talks; code decides", "Qualification, buyer choice and price are deterministic code, so every routing decision is explainable and testable."],
    ["message", "Captions in step with the voice", "The agent's words arrive with the audio and appear as they're heard. Cut in and the caption stops exactly where the voice did."],
    ["hand", "A caller is never trapped", "Hang up, say goodbye, ask for a person or press 0 at any moment. Silence, stalls and crashes all end gracefully."],
    ["shield", "Guardrails around the model", "Emergencies, distress, prompt injection, off-topic chat, other languages and services it doesn't offer each have a tested path."],
    ["check", "Tested like a product", "180+ offline tests with simulated voice servers, plus 69 role-played callers graded automatically against the real prompt."],
    ["phone", "Phone-ready", "The browser speaks the Twilio Media Streams protocol, so the same engine answers a real phone number with no changes."],
  ];

  const STACK = ["Python", "FastAPI", "WebSockets", "Gemini Live API", "OpenAI Realtime", "Twilio Media Streams", "SQLite",
    "Vanilla JS", "Web Audio · AudioWorklet", "Web Speech API", "Hand-built SVG charts", "pytest", "Docker"];

  async function render() {
    if (rendered) return;
    rendered = true;
    $("#home").innerHTML = `
      <section class="hero">
        <div>
          <span class="eyebrow"><span class="dot on"></span>Live demo · talk to it right now</span>
          <h1>An AI call agent you can <span class="grad">actually talk to</span>, and watch it think.</h1>
          <p class="lead">Switchboard is a working AI phone line. Call it from your browser, speak naturally, interrupt it, try to
            trip it up, and see in real time how it understands you, checks your answers and routes the call.</p>
          <div class="cta">
            <a class="btn primary lg" href="#/talk">${icon("phone", 18)} Start a live call</a>
            <a class="btn ghost lg" href="#/monitor">Explore the analytics ${icon("arrow", 16)}</a>
          </div>
          <div class="fineprint">
            <span>${icon("lock", 14)} No sign-up</span>
            <span>${icon("globe", 14)} English, French, Spanish</span>
            <span>${icon("user", 14)} Use made-up details</span>
          </div>
          <div class="byline"><span class="avatar">${esc(SB.AUTHOR.initials)}</span><span>Designed &amp; built by <b>${esc(SB.AUTHOR.name)}</b></span></div>
        </div>
        <div class="preview" aria-hidden="true">
          <div class="preview-bar">${icon("phone", 15)} Kestrel Connect <span class="live"><i></i>On a call · 0:24</span></div>
          <div class="preview-body">
            <div class="pv b" style="animation-delay:.2s">Thanks for calling Kestrel Connect. I'm an AI assistant. What can I help you find today?</div>
            <div class="pv c" style="animation-delay:1s">My roof is leaking over the kitchen. I'm in Victoria, V8W 2Y2.</div>
            <div class="pv sys" style="animation-delay:1.8s">${icon("check", 15)} <span>Need: <b>Home services · roofing</b> · location checked by code</span></div>
            <div class="pv b" style="animation-delay:2.5s">Sorry to hear that. Do you own the home, and how soon do you need someone?</div>
            <div class="pv c" style="animation-delay:3.3s">Yes, I own it. Within two weeks.</div>
            <div class="pv sys" style="animation-delay:4.1s">${icon("route", 15)} <span>Auction: 5 buyers checked · <b>Summit Ridge Roofing</b> wins at $55</span></div>
            <div class="pv win" style="animation-delay:4.8s"><span>Matched · transfer after the caller agrees</span><span>✓</span></div>
          </div>
        </div>
      </section>

      <div class="stats" id="home-stats">
        <div class="stat"><b data-k="calls">6,300+</b><span>calls in the sample history</span></div>
        <div class="stat"><b data-k="scenarios">69</b><span>role-played test callers</span></div>
        <div class="stat"><b data-k="verticals">10+</b><span>kinds of request it can route</span></div>
        <div class="stat"><b>180+</b><span>automated tests</span></div>
      </div>

      <div class="section-title"><div><h2>What you can do here</h2><p>Everything runs on this page: the agent, the data behind it, and the controls around it.</p></div></div>
      <div class="features">${FEATURES.map(([tab, ic, title, text]) => `
        <a class="feature" href="#/${tab}"><span class="fi">${icon(ic, 20)}</span><h3>${esc(title)}</h3><p>${esc(text)}</p>
          <span class="go">Open ${icon("arrow", 14)}</span></a>`).join("")}</div>

      <div class="section-title"><div><h2>How a call works</h2><p>From your microphone to a routing decision in well under a second per turn.</p></div></div>
      <div class="flow">${FLOW.map(([n, ic, title, text, tag]) => `
        <div class="fl"><span class="n">${n}</span><h4>${icon(ic, 17)} ${esc(title)}</h4><p>${esc(text)}</p><span class="tag">${esc(tag)}</span></div>`).join("")}</div>

      <div class="section-title"><div><h2>Engineering highlights</h2><p>The parts that make it feel like a product, not a prompt.</p></div></div>
      <div class="highlights">${HIGHLIGHTS.map(([ic, title, text]) => `
        <div class="hl"><span class="fi">${icon(ic, 18)}</span><div><h3>${esc(title)}</h3><p>${esc(text)}</p></div></div>`).join("")}</div>

      <div class="section-title"><div><h2>Built with</h2></div></div>
      <div class="stack">${STACK.map((s) => `<span>${esc(s)}</span>`).join("")}</div>

      <div class="cta-band">
        <div><h2>Ready to try it?</h2><p>Press call, allow the microphone, and say what you need. Ending the call is always one click away.</p></div>
        <a class="btn lg" href="#/talk">${icon("phone", 18)} Start a live call</a>
      </div>`;
    loadStats();
  }

  async function loadStats() {
    const set = (k, v) => { const el = document.querySelector(`#home-stats [data-k="${k}"]`); if (el && v) el.textContent = v; };
    try { const o = await api("/api/overview?source=synthetic"); set("calls", o.total.toLocaleString()); } catch { /* keep the default */ }
    try { const s = await api("/api/scenarios"); set("scenarios", String(s.length)); } catch { /* keep the default */ }
    try { const c = await getCatalog(); set("verticals", String(Object.keys(c.verticals).length)); } catch { /* keep the default */ }
  }

  SB.pages.home = { render };
})();
