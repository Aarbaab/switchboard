# Switchboard · an AI phone agent that answers, qualifies and routes calls

![tests](https://img.shields.io/badge/tests-181%20passing-16a34a) ![python](https://img.shields.io/badge/python-3.11%2B-5b5bf0) ![license](https://img.shields.io/badge/license-MIT-8b5cf6)

**Switchboard is an AI call agent a company can put on its phone line.** It answers inbound calls in seconds, finds out
what the caller needs, checks they qualify against the company's rules, and connects them to the best-matched provider,
with analytics, A/B testing and safety controls built in.

> Designed and built by **Danial Shaikh**.

![Overview](docs/screenshots/home.png)

### Who it's for

- **Lead-generation and pay-per-call companies** that sell qualified calls to buyers: bid-based routing, billable-call
  tracking, profit and loss per ad source.
- **Service networks and franchises** that need each caller sent to the nearest branch or contractor that's open and has
  capacity.
- **Insurance, real-estate and auto brokers** that want callers pre-qualified around the clock, in several languages,
  before a licensed agent picks up.

### What a company gets

24/7 answering that callers can interrupt like a real conversation · services, questions, rules and providers set in
config, not code · routing decided by code with every decision logged · an analytics dashboard with alerts · built-in A/B
testing of the greeting · safety and compliance (AI disclosure, card numbers redacted, emergency handling, kill switch,
change log) · phone-ready via Twilio.

### The demo

The live demo is set up as a home-services and insurance marketplace (insurance, home services, solar, home warranty,
real estate, cars) with fictional providers across Canada and the US. You play the caller. Transfers are simulated, and
the five-week sample history is generated with known effects built in, so you can check that the analytics find them.
A real deployment swaps in its own name (`config/variants.yaml`), services and providers (`config/verticals.yaml`,
`config/buyers.yaml`).

| Live demo | Analytics |
|---|---|
| ![Live demo](docs/screenshots/talk.png) | ![Analytics](docs/screenshots/analytics.png) |
| **A/B test** | **Safety & config** |
| ![A/B test](docs/screenshots/ab-test.png) | ![Safety](docs/screenshots/safety.png) |

Dark mode included: [screenshot](docs/screenshots/home-dark.png).

---

## What's inside

| Page | What it does |
|---|---|
| **Overview** | What Switchboard is in 30 seconds, how a call flows, and the engineering highlights. |
| **Live demo** | Call the agent by voice (Gemini Live or OpenAI Realtime), with your browser's built-in voice, or by typing. Live captions follow the voice word by word. The "what the system sees" panel updates in real time: need → answers checked by code → decision → buyer auction, plus guardrails, language, reply speed and flags. Also: 69 scripted callers you can watch an AI play against the real agent. |
| **Analytics** | Five plain questions, one chart each: is the line converting, where do calls come from (margin by traffic source), is it a good experience (reply speed, hang-up timing, languages), what are we missing (unmet demand, coverage gaps), and is it safe. |
| **A/B test** | Open question vs guided menu greeting: the decision, confidence intervals, split and sample-size checks, guardrail metrics, and how dropping hang-ups from the denominator flips the answer. |
| **Call log** | Every call with search and filters. Open one for its redacted transcript, validated answers, the full routing auction and a timeline of tool calls and guardrails. |
| **Safety & config** | Every logged change as a numbered marker on the chart it could have moved, guardrails enforced in code, the kill switch, the pre-release scenario grid, config versions and the buyer roster. |

## How a call works

```
Browser mic ──8 kHz μ-law, same protocol as a Twilio phone call──▶ /web/media ◀──▶ Gemini Live or OpenAI Realtime
                                                                      │   (gemini_live.py translates Gemini's
                                                                      │    protocol and 16/24 kHz audio)
                                                                      │
             VoiceBridge: barge-in, silence and time-limit guardrails, PII redaction, ending rules
                                                                      │ tool calls
             ToolExecutor ──▶ engine.py: validate answers → disqualify rules → buyer auction
                                                                      │
                        SQLite (calls + events) ──▶ live panel, Call log, Analytics, A/B test
```

- **The AI only talks; code decides.** Eligibility, buyer choice and price are decided by `switchboard/engine.py`,
  and every buyer's reason is logged, so each routing decision is explainable and testable.
- **The browser speaks the Twilio Media Streams protocol.** The web demo runs the exact engine a phone call would,
  so a real phone number can be connected with no changes to the core.
- **Captions stay in sync with the voice.** The agent's words travel in the same stream as its audio, tagged with how
  much audio had arrived; the browser's audio player reports what it has actually played, so each word appears as it's
  heard and stops exactly where the caller cut in.
- **A call ends or transfers only after the closing line has finished playing.** The bridge tracks playback marks, and
  a watchdog covers marks that never arrive.

## A caller is never trapped

- **Hang up** on the call, or in a bar fixed to the bottom of every page while a call is in progress. It works
  mid-reply, mid-connection, during the microphone prompt, or if the server has stopped.
- **Saying goodbye** ("bye", "I have to go", "not interested"): the agent lets them go, and if it doesn't, the system
  ends the call itself and flags it for review.
- **Asking for a person, or pressing 0** hands off to a team member.
- **Nothing hangs forever:** silence gets two check-ins and then a polite goodbye, calls have a 5-minute limit, and if
  the voice model stops answering the caller gets an apology instead of dead air.

## Anything unexpected is handled

- **Off-topic** chat is acknowledged and steered back; four in a row ends the call politely.
- **Other languages:** French and Spanish callers are answered in their language all the way to the goodbye; any other
  language is handed to a person. Language is detected, shown live and reported.
- **Services the line doesn't offer** (pest control, a mortgage, a lawyer…) get a kind "we don't do that" and are logged
  as unmet demand, which feeds the analytics.
- **Trust and safety:** "is this a scam?", "are you recording?", prompt injection, card numbers (redacted from the
  transcript), a gas smell or someone hurt ("get safe and call 911"), and talk of self-harm (a caring reply and the 988
  line). Safety situations stop the sales flow and flag the call for a person.

Each of these has a scripted caller in `scenarios/scenarios.yaml`, graded automatically.

---

## Run it locally (about 10 minutes, free)

You need Python 3.11+, Chrome or Edge, and a **free Gemini API key** from
[Google AI Studio](https://aistudio.google.com/apikey) (no card needed). That one key powers everything.

**Easiest:** double-click **`start-windows.bat`** (Windows) or **`start-mac.command`** (Mac). The first time it installs
everything, asks for your key, checks it and opens the browser.

**By hand:**

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env                 # Windows: copy .env.example .env
#   open .env and paste your key after GEMINI_API_KEY=
python -m scripts.check_setup        # confirms the voice model connects, speaks and calls tools
python -m switchboard.server
```

Open **http://localhost:8000**. The first start generates the sample history (about 6,300 calls).

### Three ways to talk to the agent

| Mode | What it is | Needs |
|---|---|---|
| **AI voice** (default) | A natural voice you talk to like a phone call. Interruptible. | Gemini key (free) or OpenAI key |
| **Browser voice** | Chrome's built-in speech recognition and voice, with the text model writing the replies. | Any text key, Chrome or Edge |
| **Type** | Type what you'd say. Same agent, same rules. | Any text key |

**Prefer OpenAI?** Put `OPENAI_API_KEY` in `.env` (paid, per minute of audio). If both keys are set, OpenAI answers
calls unless `VOICE_PROVIDER=gemini`. **No key at all?** Analytics, A/B test, Call log and Safety still work, and so do
the offline tests.

## Put it online as a public demo

The app is built to be shared safely. Set `PUBLIC_DEMO=true` and:

- each visitor gets an anonymous id and **only ever sees their own calls** (the sample history is shared);
- calls are **rate-limited** per visitor (`MAX_CALLS_PER_VISITOR_PER_DAY`, default 8) and per network
  (`MAX_CALLS_PER_IP_PER_DAY`, default 20), on top of the global daily and concurrent limits, so your API key can't be
  drained;
- visitors' calls are **deleted automatically** after `LIVE_CALL_RETENTION_HOURS` (default 24);
- **admin actions** (kill switch, clearing calls, review verdicts) need `ADMIN_PASSWORD`, and are switched off if it's
  not set.

**Render (free):** push this repository to GitHub, then on [render.com](https://render.com) choose *New → Blueprint* and
pick the repository. `render.yaml` sets everything up; paste your `GEMINI_API_KEY` when asked. Free instances sleep when
idle and take about a minute to wake.

**Anywhere else (Fly.io, Railway, a VPS):** the included `Dockerfile` runs the app on `$PORT`. Set `GEMINI_API_KEY` and
`PUBLIC_DEMO=true`. The microphone needs HTTPS, which these hosts provide.

## Tests

```bash
pytest -q                          # 181 offline tests, no keys needed
python -m scripts.run_scenarios    # 69 role-played callers against the real prompt (uses your key)
python -m scripts.console          # chat with the agent in the terminal
```

The offline tests include full calls through the voice engine with simulated OpenAI and Gemini servers (audio format,
tool calls, interruptions, dropped connections, a rejected key), the browser channel over a real WebSocket, routing,
guardrails, PII redaction, statistics, the monitor's alert rules and the public-demo protections. They run on every
push via GitHub Actions.

## Connecting a real phone number

The phone path is already built (`/twilio/voice`, `/twilio/media`) and tested. Host the app somewhere that doesn't
sleep, fill in the Twilio and `PUBLIC_BASE_URL` lines in `.env`, and run `python -m scripts.check_setup --configure`,
which points the number at your server and checks everything end to end.

## Tuning

- **Verticals and questions:** `config/verticals.yaml` (the agent's prompt is generated from it)
- **Buyers** (coverage, hours, caps, filters, bids): `config/buyers.yaml`
- **A/B greetings:** `config/variants.yaml`. Log changes in `docs/GOVERNANCE.md`.
- **Guardrail and public-demo limits:** `.env` (see `.env.example`)

## Project layout

```
config/                 verticals, buyers, A/B arms
switchboard/            server, voice bridge, engine, guardrails, PII, store, stats, monitor, synthetic data
switchboard/dashboard/  the web app (plain HTML/JS/CSS, no build step)
scenarios/              scripted caller test cases
scripts/                scenario runner, console, setup check, daily summary, history seeding
tests/                  offline tests
docs/                   governance log, screenshots
```

## License

[MIT](LICENSE) © 2026 Danial Shaikh. You're free to use, change and share this code; please keep the copyright notice.

---

<p align="center">Designed &amp; built by <b>Danial Shaikh</b></p>
