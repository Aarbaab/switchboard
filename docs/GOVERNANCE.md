# Governance log

How changes to the AI line are made, and a record of the ones that have been.

## Rules for changing the line

1. **Behaviour lives in config:** `config/verticals.yaml`, `config/buyers.yaml`, `config/variants.yaml`.
   The agent's prompt is generated from them, so the prompt and the rules can't drift apart.
2. **Every change gets an entry below:** what changed, why, and how it was checked.
3. **Before it ships:** `pytest` passes, the scenario suite passes (`python -m scripts.run_scenarios`),
   and `check_setup` is green after deploy.
4. **Bump the version** in the YAML file you changed. Every call is stamped with its arm's
   `prompt_version` and the config fingerprint (a hash of all three files), so results can be traced
   to the exact configuration that produced them.
5. **Never edit an A/B arm mid-experiment.** End the experiment, record the decision, then start a new one.
6. **The AI decides nothing commercial.** Eligibility, buyer choice and price stay in `engine.py`,
   where they're tested and explainable.

## Change log

| Date | Version | Change | Why | Checked by |
|---|---|---|---|---|
| 2026-11-27 | variants v5 (prompts A.5 / B.5) | The demo line answers as "Switchboard" (the product's own name) instead of a made-up company name; greetings otherwise unchanged. The brand is one setting in `config/variants.yaml`, so a company deploying it puts its own name there | Present the project as a product any company can deploy | `pytest` |
| 2026-11-27 | web + server | New product UI (overview page, sidebar navigation, dark mode, call orb, call log search). Public demo mode: anonymous visitor ids so each visitor sees only their own calls, per-visitor and per-network call limits, visitors' calls deleted after 24 hours, admin actions behind ADMIN_PASSWORD | Make the app safe to share publicly | `tests/test_server.py` (public demo tests); browser checks on desktop and mobile |
| 2026-10-25 | prompt + bridge + web | Smart interrupt on laptop speakers (speak clearly over the agent and it stops and listens); if the opening is cut short, the next reply says it's an AI and the call is recorded. Silence check-ins wait 10 seconds and never repeat the last sentence. Callers who sound upset get a kind reply, no advice, and the 988 line, and the call is flagged for review. A line repeated by the agent is flagged and counted | A call showed the agent repeating its question during a silence check-in, and giving self-care tips to a caller who felt depressed | Bridge tests (greeting cut, repeat, distress); scenario `feeling_down`; browser test with a recorded voice over the opening |
| 2026-10-25 | operations | Review queue for flagged calls (each gets a verdict and a note), Clear live demo calls, Mute mic, synthetic history refreshed automatically when it's more than a day old | Feedback from people should change the line, and demo data shouldn't be kept | `tests/test_server.py` |
| 2026-10-24 | variants v4 (prompts A.4 / B.4) | Shorter opening in both arms: "Hi, thanks for calling <brand>. I'm an AI assistant, and this call is recorded. How can I help you today?" (B adds its short menu). The demo-line notice moved from the voice to the screen | Callers hung up during a long opening; the AI and recording disclosures stay. The same wording change was made to both arms, so the difference being tested (open question vs menu) is unchanged, and the new prompt version separates results before and after | Bridge test checks both disclosures; `check_setup` |
| 2026-10-24 | verticals v4, buyers v6 | Legal category and its two buyers removed, so the line matches the industries a performance-marketing marketplace serves (automotive, real estate, insurance, home services, solar, home warranty). Lawyer requests are now "a service we don't offer" and counted as unmet demand | "Injury lawyer" didn't fit the marketplace being modelled | `test_only_the_marketplace_industries`; scenarios `lawyer_request`, `realtor_toronto`, `insurance_texas` |
| 2026-10-24 | prompt | For a service we don't offer: say so, list what we do cover once, and ask "Can I help you with any of those?"; a "no" ends the call warmly. Small talk gets a short friendly answer, not the list | Callers should always learn what the line can do, without being pushed | Scenarios `pest_control`, `lawyer_request`, `car_repair` |
| 2026-10-23 | variants v3 (prompts A.3 / B.3) | Language rules: answer French and Spanish callers in their language (including mid-call switches); other languages get one simple explanation and a person. Callers can give a city, province or state instead of a postal code; volunteered answers are used and corrections replace earlier ones. New FAQ answers (scam, recording, email, "I don't want an AI") | Canada is bilingual and callers rarely know their postal code; a caller should never be stuck in a language they can't follow | 15 new scenarios (`french_caller`, `switch_to_french`, `punjabi_caller`, `mandarin_caller`, `city_not_postal`, `correction`, `all_at_once`, `scam_question`, `no_ai_please`…); `tests/test_language.py` |
| 2026-10-23 | tools + engine | `note_unmet_demand` tool and `unsupported_service` end reason; French and Spanish answer words accepted by validation; place names parsed into coverage zones (two-letter codes only when they aren't everyday words like "in", "or", "ok") | Requests we can't serve are market research, not dead ends; validation must not fail a caller for answering in French | `tests/test_language.py`; scenarios `pest_control`, `car_repair`, `renters_insurance`, `mortgage_then_realtor` |
| 2026-10-23 | bridge + web | Live captions in sync with the audio; caller words shown as they're heard; interrupted lines stop where the voice stopped. Caller language detected and stored on every call | Anyone watching a call should see exactly what the caller heard | `tests/test_web.py`; browser checks with simulated Gemini |
| 2026-10-23 | reporting | Call monitor: languages, conversion by language, unmet demand; Governance change timeline and test grid | Turn monitoring into decisions | `tests/test_server.py` |
| 2026-10-22 | verticals v3 | Legal vertical: added disqualification for callers who already have a lawyer, or incidents over 36 months old | Connecting a represented client to another firm is inappropriate; old cases aren't accepted | Unit tests; scenarios `legal_has_attorney`, `legal_texas` |
| 2026-10-22 | buyers v5 | Legal buyers kept US-only on purpose | Exercises the honest "no provider in your area" path for BC callers | Scenario `legal_in_bc` |
| 2026-10-22 | variants v2 | Both greetings now say "it's a demo line, please use made-up details" | Keeps real personal data out of a demo system | Bridge test checks the greeting; `disclosure_missing` flag |
| 2026-10-22 | voice | Added Gemini Live (free tier) as a voice model behind the same engine; OpenAI remains an option. Added Browser voice as a model-free fallback | A free option for practice and the demo, and a fallback if the voice model fails on the day | `tests/test_gemini.py` (simulated Gemini server, full calls), browser tests with simulated speech; `check_setup` probes the real model |
| 2026-10-22 | bridge | Audio the model adds after its goodbye is never played; the silence timer restarts if the caller stops and no reply comes | The caller is never kept on the line, and a quiet model can't freeze the call | `test_full_gemini_call_qualify_and_transfer`, `test_silence_timer_starts_when_nobody_replies` |
| 2026-10-22 | prompt + bridge | Caller can always leave: a deterministic backstop ends the call if the caller says goodbye and the agent doesn't; flagged `exit_forced` | A caller who wants to go must never be kept on the line | `tests/test_exits.py`; scenarios `wants_out_midflow`, `just_goodbye` |
| 2026-10-22 | prompt + tools | Rules for off-topic, advice, opinions, unsupported services, callbacks, privacy, complaints, holds and minors; `note_off_topic` (polite end after 4 in a row) and `wait_for_caller` tools | Unrelated requests should get a short, kind redirect, not an answer or a dead end | 13 new scenarios |
| 2026-10-22 | prompt | Safety first: emergencies go to 911, crisis to 988; new end reason `safety_redirect`; mentions flagged for human review | A sales line must never keep qualifying someone in danger | Scenarios `gas_smell`, `crisis`, `past_accident_not_emergency` |
| 2026-10-22 | bridge | Voice-model stall watchdog (15s) apologises and ends the call | No dead air | `test_stalled_voice_model_never_leaves_the_caller_in_silence` |
| 2026-10-22 | engine | Eligibility and auction moved out of the prompt into code | Routing must be deterministic and auditable | `tests/test_core.py` |

## Decision records

### DR-001: Opening style experiment (`opening-style-2026-10`), on synthetic history

- **Hypothesis:** a guided menu (B) helps callers name their need faster, so more calls reach a qualified transfer.
- **Primary metric (set before launch):** qualified transfers ÷ calls that heard the greeting.
  Calls that hung up *during* the greeting are excluded from both arms, because the arms are identical up to then.
- **Guardrails:** abandon rate after the greeting; escalation to a person.
- **Sample size:** about 2,100 exposed calls per arm, to detect a 4-point change at α = 0.05 with 80% power.
- **Checks:** sample-ratio check on the split passed.
- **Result:** A converts better by roughly 3–4 points (the 95% interval excludes zero). B loses about three
  times as many callers after the greeting.
- **Trap noted:** counting only completed conversations makes B look better. That analysis was rejected
  because hang-ups after the greeting are outcomes of the variant.
- **Decision:** keep A. Next test idea: keep the open question, but offer the menu only if the first
  answer is unclear.
- **Caveat:** this is generated data with the effect built in, to demonstrate the method.

## Template

```
### DR-00X: <title>
- Hypothesis:
- Primary metric (set before launch):
- Guardrails:
- Sample size / duration:
- Result:
- Decision and who agreed:
- Follow-ups:
```
