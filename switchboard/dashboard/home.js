/* Overview: what Switchboard is, who would use it, and a way straight into the live demo. */
(() => {
  const { $, esc, icon, api, getCatalog } = SB;
  let rendered = false;

  // How a call goes, from the deploying company's point of view.
  const STEPS = [
    ["phone", "A customer calls your line", "From your ads, your website or a listing: “My roof is leaking.” The AI answers in seconds, day or night, with no hold queue and no forms."],
    ["message", "The AI agent qualifies them", "It asks only what matters (where they are, what they need, how soon) in English, French or Spanish. Your rules, checked by code, decide whether they qualify."],
    ["route", "The call goes to the right provider", "Your partners, branches or buyers are matched by the rules you set: area, opening hours, daily capacity and price. The best match is connected live, and every decision is logged."],
  ];

  const WHO = [
    ["chart", "Lead-generation & pay-per-call companies", "Sell qualified calls to buyers: a bid-based routing auction, billable-call tracking, and profit and loss per ad source."],
    ["home", "Service networks & franchises", "Send each caller to the nearest branch or contractor that's open and has capacity, instead of a shared call centre."],
    ["shield", "Insurance, real-estate & auto brokers", "Pre-qualify callers around the clock in several languages, so licensed agents only take calls that are worth their time."],
  ];

  const GETS = [
    ["phone", "24/7 answering", "Every call picked up in seconds, interruptible like a real conversation, with a person one request (or a press of 0) away."],
    ["list", "Rules in config, not code", "Services, questions, eligibility rules and providers live in two YAML files. The agent's script is generated from them."],
    ["route", "Transparent routing", "Code, not the AI, decides who gets the call and at what price. Every provider considered, and why, is on the call record."],
    ["chart", "Analytics built in", "Conversion funnel, margin by ad source, reply speed, languages, coverage gaps and unmet demand, with alerts when something slips."],
    ["flask", "A/B testing built in", "Try two greetings on random halves of callers and read the result properly, with confidence intervals and guardrail metrics."],
    ["lock", "Safety & compliance", "AI disclosure, card numbers removed from transcripts, emergency and crisis handling, a kill switch, and an audit log of every change."],
  ];

  const GLOSSARY = [
    ["Provider (or buyer)", "A business that receives calls from the line and pays for qualified ones. All fictional in this demo."],
    ["Qualified transfer", "A call that met the provider's rules and was connected to it."],
    ["Routing auction", "How the line picks a provider: every eligible one bids, and the highest bid wins."],
    ["Traffic source", "Where the caller came from, such as a search ad or a partner website."],
    ["A/B test", "Two versions of the greeting tried on random halves of callers, to see which works better."],
    ["Guardrail", "A hard rule enforced in code around the AI, like time limits, emergencies or redacting card numbers."],
  ];

  const FALLBACK_SERVICES = ["Auto insurance", "Home insurance", "Home services (roofing, HVAC, plumbing…)", "Solar installation", "Home warranty", "Real estate agent", "Buying a car"];

  const FEATURES = [
    ["talk", "phone", "Live demo", "Be the caller. Talk to the agent by voice or type, and watch it understand you, check your answers and pick a provider in real time."],
    ["monitor", "chart", "Analytics", "What the company running the line sees: how many callers become paid calls, which ads make or lose money, and what callers ask for that isn't offered."],
    ["experiment", "flask", "A/B test", "Two opening greetings tried on random halves of callers, read properly with confidence intervals, so the better one ships."],
    ["overview", "list", "Call log", "Every call with its transcript, the answers collected, and why each provider did or didn't get it."],
    ["governance", "shield", "Safety & config", "Rules the AI can't talk its way past, a log of every change, and 69 role-played callers that must pass before anything ships."],
  ];

  const FLOW = [
    ["01", "mic", "Caller", "Speaks in the browser, or on a real phone line. Audio is streamed as 8 kHz μ-law, the phone-call format.", "AudioWorklet · WebSocket"],
    ["02", "zap", "Voice bridge", "Handles interruptions, silence, time limits and hang-ups, and removes card numbers from the transcript.", "voice_bridge.py"],
    ["03", "cpu", "AI model", "Has the conversation and calls tools. It never decides price, eligibility or which provider gets the call.", "Gemini Live · OpenAI Realtime"],
    ["04", "route", "Rules engine", "Validates the answers, applies each provider's rules and runs the auction. Every decision is logged.", "engine.py"],
    ["05", "database", "Analytics", "Every call, event and tool call is stored and feeds the live panel, the dashboards and the A/B test.", "SQLite · SVG charts"],
  ];

  const HIGHLIGHTS = [
    ["route", "The AI talks; code decides", "Qualification, provider choice and price are deterministic code, so every routing decision is explainable and testable."],
    ["message", "Captions in step with the voice", "The agent's words arrive with the audio and appear as they're heard. Cut in and the caption stops exactly where the voice did."],
    ["hand", "A caller is never trapped", "Hang up, say goodbye, ask for a person or press 0 at any moment. Silence, stalls and crashes all end gracefully."],
    ["shield", "Guardrails around the model", "Emergencies, distress, prompt injection, off-topic chat, other languages and services it doesn't offer each have a tested path."],
    ["check", "Tested like a product", "180+ offline tests with simulated voice servers, plus 69 role-played callers graded automatically against the real prompt."],
    ["phone", "Phone-ready", "The browser speaks the Twilio Media Streams protocol, so the same engine can answer a real phone number with no changes."],
  ];

  const STACK = ["Python", "FastAPI", "WebSockets", "Gemini Live API", "OpenAI Realtime", "Twilio Media Streams", "SQLite",
    "Vanilla JS", "Web Audio · AudioWorklet", "Web Speech API", "Hand-built SVG charts", "pytest", "Docker"];

  const title = (h, p, id = "") => `<div class="section-title" ${id ? `id="${id}"` : ""}><div><h2>${h}</h2>${p ? `<p>${p}</p>` : ""}</div></div>`;
  const cards = (list) => `<div class="features three">${list.map(([ic, h, p]) => `
    <div class="feature"><span class="fi">${icon(ic, 20)}</span><h3>${esc(h)}</h3><p>${esc(p)}</p></div>`).join("")}</div>`;

  async function render() {
    if (rendered) return;
    rendered = true;
    $("#home").innerHTML = `
      <section class="hero">
        <div>
          <span class="eyebrow"><span class="dot on"></span>AI voice agent · inbound call qualification &amp; routing</span>
          <h1>An AI phone agent that answers, qualifies and <span class="grad">routes every call</span>.</h1>
          <p class="lead">Switchboard is an AI call agent a company can put on its phone line. It answers in seconds, finds out
            what the caller needs, checks they qualify, and connects them to the best-matched provider, with analytics, A/B testing
            and safety controls built in. <b>Try the demo below: you're the caller.</b></p>
          <div class="cta">
            <a class="btn primary lg" href="#/talk">${icon("phone", 18)} Try the live demo</a>
            <button class="btn ghost lg" type="button" data-scroll="how">How it works ${icon("arrow", 16)}</button>
          </div>
          <div class="fineprint">
            <span>${icon("lock", 14)} No sign-up</span>
            <span>${icon("globe", 14)} English, French, Spanish</span>
            <span>${icon("user", 14)} Demo providers are fictional · use made-up details</span>
          </div>
          <div class="byline"><span class="avatar">${esc(SB.AUTHOR.initials)}</span><span>Designed &amp; built by <b>${esc(SB.AUTHOR.name)}</b></span></div>
        </div>
        <div class="preview" aria-hidden="true">
          <div class="preview-bar">${icon("phone", 15)} Inbound call · AI agent <span class="live"><i></i>On a call · 0:24</span></div>
          <div class="preview-body">
            <div class="pv b" style="animation-delay:.2s">Hi, thanks for calling. I'm an AI assistant. How can I help you today?</div>
            <div class="pv c" style="animation-delay:1s">My roof is leaking over the kitchen. I'm in Victoria, V8W 2Y2.</div>
            <div class="pv sys" style="animation-delay:1.8s">${icon("check", 15)} <span>Need: <b>Home services · roofing</b> · location checked by code</span></div>
            <div class="pv b" style="animation-delay:2.5s">Sorry to hear that. Do you own the home, and how soon do you need someone?</div>
            <div class="pv c" style="animation-delay:3.3s">Yes, I own it. Within two weeks.</div>
            <div class="pv sys" style="animation-delay:4.1s">${icon("route", 15)} <span>5 local roofers checked · best eligible match wins the call</span></div>
            <div class="pv win" style="animation-delay:4.8s"><span>Qualified · connecting the caller to the roofer</span><span>✓</span></div>
          </div>
        </div>
      </section>

      ${title("How it works", "Three steps on every call. The company deploying it sets the rules; the AI handles the conversation.", "how")}
      <div class="steps">${STEPS.map(([ic, h, p], i) => `
        <div class="step-card"><div class="step-top"><span class="step-n">${i + 1}</span><span class="fi">${icon(ic, 20)}</span></div>
          <h3>${esc(h)}</h3><p>${esc(p)}</p></div>`).join("")}</div>

      ${title("Who it's for", "Any company that answers inbound calls and has to send each caller to the right person or business.")}
      ${cards(WHO)}

      ${title("What a company gets", "Everything needed to run an AI call line in production, not just the voice.")}
      ${cards(GETS)}

      <div class="covers card">
        <div><h3>How this demo is set up</h3><p>As a home-services and insurance marketplace with <b data-k="buyers">20+</b> fictional providers across Canada and
          the US. Callers can ask for any of these; anything else gets a kind “sorry, we don't offer that” and is logged as unmet demand.
          A real company swaps in its own services, questions and providers in two config files.</p></div>
        <div class="stack" id="home-services">${FALLBACK_SERVICES.map((s) => `<span>${esc(s)}</span>`).join("")}</div>
      </div>

      <div class="stats" id="home-stats" style="margin-top:22px">
        <div class="stat"><b data-k="calls">6,300+</b><span>calls in the sample history</span></div>
        <div class="stat"><b data-k="verticals">7</b><span>services in the demo setup</span></div>
        <div class="stat"><b data-k="scenarios">69</b><span>role-played test callers</span></div>
        <div class="stat"><b>180+</b><span>automated tests</span></div>
      </div>

      ${title("Explore the demo", "Start by making a call, then look at what the company running the line would see.")}
      <div class="features">${FEATURES.map(([tab, ic, h, p]) => `
        <a class="feature" href="#/${tab}"><span class="fi">${icon(ic, 20)}</span><h3>${esc(h)}</h3><p>${esc(p)}</p>
          <span class="go">Open ${icon("arrow", 14)}</span></a>`).join("")}</div>

      ${title("Words you'll see in the app")}
      <div class="card glossary"><dl>${GLOSSARY.map(([t, d]) => `<div><dt>${esc(t)}</dt><dd>${esc(d)}</dd></div>`).join("")}</dl></div>

      ${title("Under the hood", "From the caller's voice to a routing decision in well under a second per turn.")}
      <div class="flow">${FLOW.map(([n, ic, h, p, tag]) => `
        <div class="fl"><span class="n">${n}</span><h4>${icon(ic, 17)} ${esc(h)}</h4><p>${esc(p)}</p><span class="tag">${esc(tag)}</span></div>`).join("")}</div>

      ${title("Engineering highlights", "The parts that make it feel like a product, not a prompt.")}
      <div class="highlights">${HIGHLIGHTS.map(([ic, h, p]) => `
        <div class="hl"><span class="fi">${icon(ic, 18)}</span><div><h3>${esc(h)}</h3><p>${esc(p)}</p></div></div>`).join("")}</div>

      ${title("Built with")}
      <div class="stack">${STACK.map((s) => `<span>${esc(s)}</span>`).join("")}</div>

      <div class="cta-band">
        <div><h2>See it handle a real conversation</h2><p>Pretend your roof is leaking or you need car insurance. Say what you need and watch the agent qualify you and pick a provider.</p></div>
        <a class="btn lg" href="#/talk">${icon("phone", 18)} Try the live demo</a>
      </div>`;
    document.querySelector('[data-scroll="how"]').addEventListener("click", () =>
      $("#how").scrollIntoView({ behavior: "smooth", block: "start" }));
    loadStats();
  }

  async function loadStats() {
    const set = (k, v) => document.querySelectorAll(`#home [data-k="${k}"]`).forEach((el) => { if (v) el.textContent = v; });
    try { const o = await api("/api/overview?source=synthetic"); set("calls", o.total.toLocaleString()); } catch { /* keep the default */ }
    try { const s = await api("/api/scenarios"); set("scenarios", String(s.length)); } catch { /* keep the default */ }
    try {
      const c = await getCatalog();
      if (c.buyer_count) set("buyers", String(c.buyer_count));
      const labels = Object.values(c.verticals).map((v) => v.label);
      if (labels.length) { set("verticals", String(labels.length)); $("#home-services").innerHTML = labels.map((l) => `<span>${esc(l)}</span>`).join(""); }
    } catch { /* keep the default */ }
  }

  SB.pages.home = { render };
})();
