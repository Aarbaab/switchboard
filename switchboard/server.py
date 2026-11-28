"""FastAPI app: Twilio webhooks, the media-stream WebSocket, and the dashboard API."""
from __future__ import annotations

import asyncio
import logging
import secrets
import sys
import threading
import time
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from twilio.request_validator import RequestValidator
from twilio.twiml.voice_response import Connect, VoiceResponse

from .catalog import Catalog, get_catalog
from .experiment import OUTCOME_LABELS, analyze
from .tools import HOLD_SECONDS, OFF_TOPIC_END_AT
from .pii import mask_phone
from .settings import Settings, get_settings
from .store import Store, hash_caller, utcnow
from .synthetic import assign_variant, seed_store
from .telephony import SYSTEM_VOICE
from .text_agent import TextCall, describe_model_error, make_text_client
from .voice_bridge import VoiceBridge, open_voice_connection
from .web_channel import BrowserTelephony, WebSocketChannel

log = logging.getLogger("switchboard")
TEXT_IDLE_SECONDS = 300      # a typed call with no message for 5 minutes is closed
TEXT_MAX_SECONDS = 1800
STATIC = Path(__file__).parent / "dashboard"
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:          # so the scenario runner in scripts/ can be imported
    sys.path.insert(0, str(ROOT))


def create_app(settings: Settings | None = None, store: Store | None = None, catalog: Catalog | None = None,
               telephony=None, connect_realtime=None) -> FastAPI:
    settings = settings or get_settings()
    catalog = catalog or get_catalog()
    store = store or Store(settings.db_path, settings.timezone)
    if telephony is None and settings.twilio_account_sid and settings.twilio_auth_token:
        from .telephony import TwilioTelephony
        telephony = TwilioTelephony(settings, catalog.brand)   # phone line is optional
    connect_realtime = connect_realtime or (lambda: open_voice_connection(settings, catalog))

    if settings.seed_synthetic_history:
        added = seed_store(store, catalog, tz=settings.timezone)
        if added:
            log.info("seeded %d synthetic historical calls", added)
    if settings.public_demo:
        log.info("public demo mode: per-visitor limits on, admin actions %s",
                 "need ADMIN_PASSWORD" if settings.admin_password else "turned off (no ADMIN_PASSWORD)")
    elif not settings.dashboard_password:
        log.warning("DASHBOARD_PASSWORD is not set: the dashboard is open to anyone with the URL")

    @asynccontextmanager
    async def lifespan(_app):
        async def sweeper():
            while True:
                await asyncio.sleep(20)
                try:
                    sweep()
                except Exception:  # pragma: no cover
                    log.exception("sweep failed")
        task = asyncio.create_task(sweeper())
        yield
        task.cancel()

    app = FastAPI(title="Switchboard", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.active_calls = 0
    app.state.store = store
    security = HTTPBasic(auto_error=False)

    def require_auth(creds: HTTPBasicCredentials | None = Depends(security)) -> None:
        if not settings.dashboard_password:
            return
        ok = creds is not None and secrets.compare_digest(creds.username, settings.dashboard_user) \
            and secrets.compare_digest(creds.password, settings.dashboard_password)
        if not ok:
            raise HTTPException(401, "Authentication required", headers={"WWW-Authenticate": "Basic"})

    def require_admin(creds: HTTPBasicCredentials | None = Depends(security)) -> None:
        """Kill switch, clearing calls and review verdicts. On a public demo these need ADMIN_PASSWORD."""
        if settings.admin_password:
            ok = creds is not None and secrets.compare_digest(creds.username, settings.admin_user) \
                and secrets.compare_digest(creds.password, settings.admin_password)
            if not ok:
                raise HTTPException(401, "Admin login required", headers={"WWW-Authenticate": 'Basic realm="admin"'})
            return
        if settings.public_demo:
            raise HTTPException(403, "Admin controls are turned off on the public demo.")
        require_auth(creds)

    # Every browser gets an anonymous visitor id, so on a public demo each visitor sees only their own calls.
    VISITOR_COOKIE = "sb_vid"

    @app.middleware("http")
    async def visitor_cookie(request: Request, call_next):
        vid = request.cookies.get(VISITOR_COOKIE, "")
        fresh = not (16 <= len(vid) <= 64 and vid.isalnum())
        if fresh:
            vid = secrets.token_hex(16)
        request.state.visitor = vid
        response = await call_next(request)
        if fresh:
            response.set_cookie(VISITOR_COOKIE, vid, max_age=365 * 24 * 3600, httponly=True, samesite="lax",
                                secure=request.url.scheme == "https")
        return response

    def visitor_of(request: Request) -> str:
        return getattr(request.state, "visitor", "") or ""

    def own_filter(request: Request, synthetic: bool | None) -> dict:
        """Arguments for store.list_calls: on a public demo, live data is only the visitor's own calls."""
        if settings.public_demo and synthetic is not True:
            return {"synthetic": False, "visitor": visitor_of(request)}
        return {"synthetic": synthetic}

    recent_by_key: dict[str, list[float]] = {}

    def take_slot(key: str, limit: int) -> bool:
        """In-memory daily counter (per IP, or per visitor for scenarios). Returns False when used up."""
        now = time.time()
        recent = [t for t in recent_by_key.get(key, []) if now - t < 86400]
        if len(recent) >= limit:
            recent_by_key[key] = recent
            return False
        recent.append(now)
        recent_by_key[key] = recent
        return True

    def client_ip(request: Request) -> str:
        return request.client.host if request.client else "unknown"

    def bot_enabled() -> bool:
        return settings.bot_enabled and store.get_kv("kill_switch", "off") != "on"

    def reject(text: str) -> Response:
        vr = VoiceResponse()
        vr.say(text, voice=SYSTEM_VOICE)
        vr.hangup()
        return Response(str(vr), media_type="application/xml")

    # ------------------------------------------------------------ Twilio
    @app.post("/twilio/voice")
    async def incoming_call(request: Request) -> Response:
        form = dict((await request.form()).items())
        if settings.validate_twilio_signature:
            url = (settings.public_base_url + "/twilio/voice") if settings.public_base_url else str(request.url)
            sig = request.headers.get("X-Twilio-Signature", "")
            if not RequestValidator(settings.twilio_auth_token).validate(url, form, sig):
                log.warning("rejected webhook with a bad Twilio signature")
                raise HTTPException(403, "invalid signature")

        call_sid = form.get("CallSid", "")
        caller = form.get("From", "")
        caller_hash = hash_caller(caller, settings.hash_salt)
        now = utcnow()
        today = store.local_date(now)

        reason = None
        if telephony is None:
            reason = ("not_configured", "This phone line isn't configured yet. Goodbye.")
        elif not bot_enabled():
            reason = ("kill_switch", "This demo line is offline right now. Thanks for calling. Goodbye.")
        elif store.count_calls(local_date=today) >= settings.max_calls_per_day:
            reason = ("daily_limit", "This demo line has reached its limit for today. Please try again tomorrow.")
        elif store.count_calls(local_date=today, caller_hash=caller_hash) >= settings.max_calls_per_number_per_day:
            reason = ("caller_limit", "You've reached the limit of demo calls for today from this number. "
                                      "Thanks for trying it. Goodbye.")
        elif app.state.active_calls >= settings.max_concurrent_calls:
            reason = ("busy", "All demo lines are busy right now. Please try again in a minute.")

        variant = assign_variant(call_sid, int(catalog.experiment.get("split_percent_b", 50)))
        arm = catalog.arms[variant]
        store.create_call(call_sid, started_at=now, caller_hash=caller_hash, caller_masked=mask_phone(caller),
                          variant=None if reason else variant, prompt_version=None if reason else arm.prompt_version,
                          config_fingerprint=catalog.fingerprint)
        if reason:
            store.update_call(call_sid, status="completed", outcome="rejected", end_reason=reason[0], duration_s=0)
            return reject(reason[1])

        if settings.public_base_url:
            ws_url = settings.public_base_url.replace("https://", "wss://").replace("http://", "ws://")
        else:
            ws_url = f"wss://{request.headers.get('host', request.url.hostname)}"
        vr = VoiceResponse()
        connect = Connect()
        stream = connect.stream(url=f"{ws_url}/twilio/media")
        stream.parameter(name="variant", value=variant)
        vr.append(connect)
        return Response(str(vr), media_type="application/xml")

    @app.websocket("/twilio/media")
    async def media_stream(ws: WebSocket) -> None:
        await ws.accept()
        app.state.active_calls += 1
        try:
            bridge = VoiceBridge(ws, settings=settings, catalog=catalog, store=store, telephony=telephony,
                                 connect_realtime=connect_realtime)
            await bridge.run()
        finally:
            app.state.active_calls -= 1

    # ------------------------------------------------------- web calls
    text_calls: dict[str, TextCall] = {}
    text_meta: dict[str, dict] = {}          # last activity / busy flag per typed call
    scenario_runs: dict[str, dict] = {}
    text_lock = threading.Lock()

    def finalize_text_call(sid: str, call: TextCall | None, outcome: str | None = None) -> None:
        """Close a typed call in the log. Safe to call more than once."""
        with text_lock:
            text_calls.pop(sid, None)
            meta = text_meta.pop(sid, None)
        rec = store.get_call(sid)
        if rec is None or rec["status"] == "completed":
            return
        if call is not None and not call.done:
            call.hang_up()
        started = meta["started"] if meta else time.monotonic()
        store.update_call(sid, status="completed", outcome=(call.outcome if call else None) or outcome or "caller_hung_up",
                          ended_at=utcnow().isoformat(), duration_s=round(time.monotonic() - started, 1),
                          exposed=True, flags=sorted(set(rec["flags"] or []) | (call.flags if call else set())))

    def sweep() -> None:
        """Nothing is ever left hanging: close abandoned typed calls and any call record a crash left open."""
        now_m = time.monotonic()
        for sid, meta in list(text_meta.items()):
            idle = now_m - meta["last"]
            if (idle > TEXT_IDLE_SECONDS and not meta["busy"]) or now_m - meta["started"] > TEXT_MAX_SECONDS:
                finalize_text_call(sid, text_calls.get(sid))
        now = utcnow()
        if settings.live_call_retention_hours > 0:
            removed = store.delete_live_calls_before(now - timedelta(hours=settings.live_call_retention_hours))
            if removed:
                log.info("deleted %d live calls older than %sh", removed, settings.live_call_retention_hours)
        for rec in store.open_live_calls():
            age = (now - datetime.fromisoformat(rec["started_at"])).total_seconds()
            if rec["status"] == "ringing" and age > 120:
                store.update_call(rec["call_sid"], status="completed", outcome="pre_exposure_hangup",
                                  end_reason="never_connected", duration_s=0)
            elif rec["channel"] == "web_text" and rec["call_sid"] not in text_calls and age > 60:
                store.update_call(rec["call_sid"], status="completed", outcome="caller_hung_up", end_reason="abandoned")
            elif rec["channel"] in ("web_voice", "phone") and age > settings.max_call_seconds + 90:
                store.update_call(rec["call_sid"], status="completed", outcome="error", end_reason="stale")
    app.state.sweep = sweep
    text_client = {"client": None}

    def get_text_client():
        if not settings.text_api_key:
            raise HTTPException(400, "No text model key is set. Add GEMINI_API_KEY (free), OPENAI_API_KEY or TEXT_API_KEY to .env.")
        if text_client["client"] is None:
            text_client["client"] = make_text_client(settings)
        return text_client["client"]

    def check_capacity(request: Request | None = None) -> None:
        sweep()
        if not bot_enabled():
            raise HTTPException(503, "The line is offline right now (the kill switch is on). Please try again later.")
        today = store.local_date(utcnow())
        if store.count_calls(local_date=today) >= settings.max_calls_per_day:
            raise HTTPException(429, "The demo line has reached its call limit for today. Please come back tomorrow, "
                                     "or explore the analytics in the meantime.")
        if app.state.active_calls >= settings.max_concurrent_calls:
            raise HTTPException(429, "All demo lines are busy right now. Try again in a minute.")
        if settings.public_demo and request is not None:
            limit = settings.max_calls_per_visitor_per_day
            if store.count_calls(local_date=today, visitor=visitor_of(request)) >= limit:
                raise HTTPException(429, f"You've used all {limit} of today's demo calls. They reset tomorrow. "
                                         "The analytics, A/B test and call log are still yours to explore.")
            if not take_slot("ip:" + client_ip(request), settings.max_calls_per_ip_per_day):
                raise HTTPException(429, "Too many demo calls from this network today. Please try again tomorrow.")

    def pick_variant(requested: str | None, sid: str) -> str:
        if requested in catalog.arms:
            return requested
        return assign_variant(sid, int(catalog.experiment.get("split_percent_b", 50)))

    def public_call(sid: str) -> dict | None:
        call = store.get_call(sid)
        if call:
            call.pop("caller_hash", None)
            call.pop("visitor", None)
            call["outcome_label"] = OUTCOME_LABELS.get(call["outcome"], call["outcome"])
        return call

    @app.get("/api/usage", dependencies=[Depends(require_auth)])
    async def usage(request: Request) -> dict:
        """How many demo calls this visitor has left today (public demo only)."""
        if not settings.public_demo:
            return {"public_demo": False}
        used = store.count_calls(local_date=store.local_date(utcnow()), visitor=visitor_of(request))
        limit = settings.max_calls_per_visitor_per_day
        return {"public_demo": True, "used": used, "limit": limit, "left": max(0, limit - used)}

    @app.get("/api/catalog", dependencies=[Depends(require_auth)])
    async def get_catalog_api() -> dict:
        return {
            "public_demo": settings.public_demo,
            "admin_enabled": bool(settings.admin_password) or not settings.public_demo,
            "retention_hours": settings.live_call_retention_hours,
            "buyer_count": len(catalog.buyers),
            "brand": catalog.brand,
            "fingerprint": catalog.fingerprint,
            "voice_ready": settings.active_voice_provider is not None,
            "voice_provider": settings.active_voice_provider,
            "voice_label": {"openai": "OpenAI Realtime", "gemini": "Gemini Live"}.get(settings.active_voice_provider or "", ""),
            "text_ready": bool(settings.text_api_key),
            "text_provider": settings.text_provider,
            "text_model": settings.text_model,
            "phone_ready": telephony is not None,
            "arms": {k: {"name": a.name, "prompt_version": a.prompt_version, "greeting": a.greeting}
                     for k, a in catalog.arms.items()},
            "verticals": {v.id: {"label": v.label, "group": v.group,
                                 "questions": [{"key": q.key, "ask": q.ask, "type": q.type, "options": list(q.options)}
                                               for q in v.questions]}
                          for v in catalog.verticals.values()},
            "outcomes": OUTCOME_LABELS,
        }

    @app.post("/api/web-call", dependencies=[Depends(require_auth)])
    async def start_web_call(request: Request) -> dict:
        body = await request.json() if (await request.body()) else {}
        if settings.active_voice_provider is None:
            raise HTTPException(400, "No voice model key is set (GEMINI_API_KEY is free). Use Browser voice or Type instead.")
        check_capacity(request)
        sid = "WB" + secrets.token_hex(16)
        variant = pick_variant(body.get("variant"), sid)
        arm = catalog.arms[variant]
        # Each demo call is a new "caller", so repeat practice calls aren't treated as duplicates
        # (the duplicate-caller rule is shown by the "Repeat caller" scenario instead).
        store.create_call(sid, started_at=utcnow(), caller_hash=hash_caller(f"web:{sid}", settings.hash_salt),
                          caller_masked="browser", variant=variant, prompt_version=arm.prompt_version,
                          config_fingerprint=catalog.fingerprint, channel="web_voice")
        store.update_call(sid, visitor=visitor_of(request))
        return {"call_sid": sid, "variant": variant, "arm": arm.name}

    @app.post("/api/web-call/{sid}/cancel", dependencies=[Depends(require_auth)])
    async def cancel_web_call(sid: str) -> dict:
        """The caller hung up before the call connected."""
        rec = store.get_call(sid)
        if rec and rec["status"] == "ringing":
            store.update_call(sid, status="completed", outcome="pre_exposure_hangup", end_reason="cancelled",
                              duration_s=0)
        return {"ok": True}

    @app.websocket("/web/media")
    async def web_media(ws: WebSocket) -> None:
        await ws.accept()
        channel = WebSocketChannel(ws)
        app.state.active_calls += 1
        try:
            bridge = VoiceBridge(channel, settings=settings, catalog=catalog, store=store,
                                 telephony=BrowserTelephony(channel, catalog.brand, catalog),
                                 connect_realtime=connect_realtime, observer=channel.monitor)
            await bridge.run()
        finally:
            app.state.active_calls -= 1
            await channel.close()

    @app.post("/api/text-call", dependencies=[Depends(require_auth)])
    async def start_text_call(request: Request) -> dict:
        body = await request.json() if (await request.body()) else {}
        client = get_text_client()
        check_capacity(request)
        sid = "WT" + secrets.token_hex(16)
        variant = pick_variant(body.get("variant"), sid)
        call = TextCall(client, settings.text_model, catalog, store, variant=variant, call_sid=sid,
                        caller_hash=hash_caller(f"web:{sid}", settings.hash_salt),
                        now=utcnow(), channel="web_text", max_unclear_turns=settings.max_unclear_turns,
                        max_silence_reprompts=settings.max_silence_reprompts)
        store.update_call(sid, caller_masked="browser (typed)", exposed=True, visitor=visitor_of(request))
        with text_lock:
            text_calls[sid] = call
            text_meta[sid] = {"started": time.monotonic(), "last": time.monotonic(), "busy": False}
        return {"call_sid": sid, "variant": variant, "arm": catalog.arms[variant].name,
                "turns": [t.__dict__ for t in call.transcript], "call": public_call(sid)}

    @app.post("/api/text-call/{sid}/say", dependencies=[Depends(require_auth)])
    async def text_say(sid: str, request: Request) -> dict:
        call = text_calls.get(sid)
        meta = text_meta.get(sid)
        if call is None or meta is None:
            rec = public_call(sid)
            if rec and rec["status"] == "completed":       # already ended (e.g. hung up mid-reply)
                return {"turns": [], "done": True, "outcome": rec["outcome"], "call": rec}
            raise HTTPException(404, "No such typed call (it may have ended).")
        if meta["busy"]:
            raise HTTPException(409, "The agent is still replying.")
        body = await request.json()
        before = len(call.transcript)
        meta["busy"] = True
        meta["last"] = time.monotonic()
        try:
            await asyncio.to_thread(call.caller_says, str(body.get("text", ""))[:1000])
        except Exception as exc:
            log.exception("text call failed")
            if sid in text_calls:
                raise HTTPException(502, f"{describe_model_error(exc)} You can say it again, or hang up.") from exc
        finally:
            meta["busy"] = False
            meta["last"] = time.monotonic()
        new_turns = list(call.transcript[before:])
        for t in new_turns:
            if t.who in ("caller", "bot"):
                store.add_event(sid, float(call.turn_count), t.who, t.text)
        if call.done:
            finalize_text_call(sid, call)
        return {"turns": [t.__dict__ for t in new_turns], "done": call.done,
                "outcome": call.outcome, "call": public_call(sid)}

    @app.post("/api/text-call/{sid}/end", dependencies=[Depends(require_auth)])
    async def text_end(sid: str) -> dict:
        """Hang up a typed call. Always succeeds, even while the agent is mid-reply."""
        call = text_calls.get(sid)
        if call is not None:
            call.hang_up()
            store.add_event(sid, float(call.turn_count), "system", "caller hung up")
        finalize_text_call(sid, call, outcome="caller_hung_up")
        return {"ok": True, "call": public_call(sid)}

    @app.get("/api/scenarios", dependencies=[Depends(require_auth)])
    async def list_scenarios() -> list[dict]:
        from scripts.run_scenarios import load_scenarios
        _, scenarios = load_scenarios()
        return [{"id": s["id"], "title": s["title"], "category": s.get("category", ""),
                 "persona": " ".join(s["persona"].split()), "expected": s["expect"].get("outcome", [])}
                for s in scenarios]

    @app.post("/api/scenario-play", dependencies=[Depends(require_auth)])
    async def play_scenario(request: Request) -> dict:
        from scripts.run_scenarios import load_scenarios, run_one
        body = await request.json()
        defaults, scenarios = load_scenarios()
        scenario = next((s for s in scenarios if s["id"] == body.get("id")), None)
        if scenario is None:
            raise HTTPException(404, "unknown scenario")
        client = get_text_client()
        if sum(1 for r in scenario_runs.values() if r["status"] == "running") >= 3:
            raise HTTPException(429, "Three scenarios are already running. Try again in a minute.")
        if settings.public_demo:
            per_visitor = max(2, settings.max_calls_per_visitor_per_day // 2)
            if not take_slot("scn:" + visitor_of(request), per_visitor):
                raise HTTPException(429, f"You've played {per_visitor} scripted callers today. They reset tomorrow.")
            if not take_slot("ip:" + client_ip(request), settings.max_calls_per_ip_per_day):
                raise HTTPException(429, "Too many demo calls from this network today. Please try again tomorrow.")
        run_id = secrets.token_hex(8)
        holder = {"status": "running", "scenario": scenario["id"], "result": None, "call": None, "cancel": False}
        scenario_runs[run_id] = holder

        def work():
            try:
                holder["result"] = run_one(scenario, defaults, client, settings.text_model, settings.text_model, 0,
                                           holder=holder)
            except Exception as exc:  # pragma: no cover
                holder["result"] = {"passed": False, "failures": [str(exc)]}
            holder["status"] = "done"

        threading.Thread(target=work, daemon=True).start()
        return {"run_id": run_id}

    @app.post("/api/scenario-play/{run_id}/stop", dependencies=[Depends(require_auth)])
    async def scenario_stop(run_id: str) -> dict:
        holder = scenario_runs.get(run_id)
        if holder is not None:
            holder["cancel"] = True
            if holder.get("call") is not None:
                holder["call"].hang_up()
        return {"ok": True}

    @app.get("/api/scenario-play/{run_id}", dependencies=[Depends(require_auth)])
    async def scenario_status(run_id: str) -> dict:
        holder = scenario_runs.get(run_id)
        if holder is None:
            raise HTTPException(404, "unknown run")
        call = holder.get("call")
        turns = [t.__dict__ for t in list(call.transcript)] if call else []
        snap = call.record() if call else None
        if snap:
            snap.pop("caller_hash", None)
        result = holder["result"]
        if result:
            result = {k: v for k, v in result.items() if k != "transcript"}
        status = "stopped" if holder["status"] == "done" and holder.get("cancel") else holder["status"]
        note = (call.note if call is not None and getattr(call, "note", "") else "") or holder.get("phase", "")
        return {"status": status, "turns": turns, "call": snap, "result": result, "phase": note}

    # --------------------------------------------------------- dashboard
    @app.get("/", include_in_schema=False, dependencies=[Depends(require_auth)])
    async def root() -> HTMLResponse:
        return HTMLResponse((STATIC / "index.html").read_text(encoding="utf-8"))

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"ok": True, "bot_enabled": bot_enabled(), "active_calls": app.state.active_calls}

    @app.get("/dashboard", response_class=HTMLResponse, dependencies=[Depends(require_auth)])
    async def dashboard() -> HTMLResponse:
        return HTMLResponse((STATIC / "index.html").read_text(encoding="utf-8"))

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    def _source(source: str) -> bool | None:
        return {"live": False, "synthetic": True}.get(source)

    @app.get("/api/overview", dependencies=[Depends(require_auth)])
    async def overview(request: Request, source: str = "live") -> dict:
        calls = [c for c in store.list_calls(**own_filter(request, _source(source))) if c["outcome"] != "rejected"]
        done = [c for c in calls if c["status"] == "completed"]
        exposed = [c for c in done if c["outcome"] != "pre_exposure_hangup"]
        transfers = [c for c in done if c["outcome"] == "transferred_buyer"]
        outcomes = Counter(c["outcome"] for c in done)
        verticals = Counter(c["vertical"] for c in done if c["vertical"])
        flags = Counter(f for c in done for f in (c["flags"] or []))
        revenue = sum(c["payout"] or 0 for c in transfers if c["billable"] in (1, None))
        today = store.local_date(utcnow())
        return {
            "source": source,
            "total": len(calls),
            "in_progress": sum(1 for c in calls if c["status"] != "completed"),
            "today": sum(1 for c in calls if c["local_date"] == today),
            "exposed": len(exposed),
            "transfers": len(transfers),
            "transfer_rate": len(transfers) / len(exposed) if exposed else 0,
            "revenue": round(revenue, 2),
            "revenue_note": "simulated transfers: bids shown, nothing billed" if source == "live" else
                            "billable transfers only",
            "avg_duration": (sum(c["duration_s"] or 0 for c in done) / len(done)) if done else 0,
            "outcomes": [{"key": k, "label": OUTCOME_LABELS.get(k, k), "count": v} for k, v in outcomes.most_common()],
            "verticals": [{"key": k, "label": catalog.verticals[k].label if k in catalog.verticals else k, "count": v}
                          for k, v in verticals.most_common()],
            "flags": dict(flags),
        }

    @app.get("/api/calls", dependencies=[Depends(require_auth)])
    async def calls(request: Request, source: str = "live", limit: int = 50) -> list[dict]:
        rows = store.list_calls(**own_filter(request, _source(source)), limit=min(limit, 500))
        keep = ("call_sid", "started_at", "duration_s", "caller_masked", "variant", "vertical", "zone",
                "buyer_name", "payout", "outcome", "flags", "status", "is_synthetic", "channel")
        out = []
        for r in rows:
            d = {k: r[k] for k in keep}
            d["outcome_label"] = OUTCOME_LABELS.get(r["outcome"], r["outcome"] or "in progress")
            d["vertical_label"] = catalog.verticals[r["vertical"]].label if r["vertical"] in catalog.verticals else None
            out.append(d)
        return out

    @app.get("/api/calls/{call_sid}", dependencies=[Depends(require_auth)])
    async def call_detail(call_sid: str, request: Request) -> dict:
        call = store.get_call(call_sid)
        if not call or (settings.public_demo and not call["is_synthetic"] and call.get("visitor") != visitor_of(request)):
            raise HTTPException(404, "not found")
        call.pop("visitor", None)
        call.pop("caller_hash", None)
        call["outcome_label"] = OUTCOME_LABELS.get(call["outcome"], call["outcome"])
        call["vertical_label"] = catalog.verticals[call["vertical"]].label if call["vertical"] in catalog.verticals else None
        return {"call": call, "events": store.events(call_sid)}

    @app.get("/api/experiment", dependencies=[Depends(require_auth)])
    async def experiment(request: Request, source: str = "synthetic") -> dict:
        return analyze(store.list_calls(**own_filter(request, _source(source))), catalog.experiment)

    @app.get("/api/monitor", dependencies=[Depends(require_auth)])
    async def monitor(request: Request, source: str = "synthetic") -> dict:
        from .monitor import compute
        out = compute(store.list_calls(**own_filter(request, _source(source))), catalog, settings.timezone)
        out["source"] = source
        return out

    def change_timeline() -> dict:
        """Daily transfer and hang-up rates over the synthetic history, with every logged change on it."""
        from .synthetic import CHANGE_HISTORY
        days: dict[str, list[int]] = {}
        for c in store.list_calls(synthetic=True):
            if c["outcome"] in (None, "rejected", "pre_exposure_hangup") or c["status"] != "completed":
                continue
            row = days.setdefault(c["local_date"], [0, 0, 0])
            row[0] += 1
            row[1] += c["outcome"] == "transferred_buyer"
            row[2] += c["outcome"] in ("caller_hung_up", "ended_silence")
        if not days:
            return {"days": [], "changes": []}
        dates = sorted(days)
        end = datetime.fromisoformat(dates[-1]).date() + timedelta(days=1)
        changes = [{"date": (end - timedelta(days=n)).isoformat(), "kind": kind, "text": text}
                   for n, kind, text in CHANGE_HISTORY]
        return {"days": [{"date": d, "transfer_rate": days[d][1] / days[d][0], "hangup_rate": days[d][2] / days[d][0]}
                         for d in dates], "changes": [c for c in changes if c["date"] >= dates[0]]}

    @app.get("/api/governance", dependencies=[Depends(require_auth)])
    async def governance(request: Request) -> dict:
        from scripts.run_scenarios import load_scenarios
        since = utcnow() - timedelta(days=7)
        live = store.list_calls(**own_filter(request, False), since=since)
        _, scenarios = load_scenarios()
        return {
            "timeline": change_timeline(),
            "scenarios": [{"id": s["id"], "title": s["title"], "category": s.get("category", "")} for s in scenarios],
            "bot_enabled": bot_enabled(),
            "kill_switch": store.get_kv("kill_switch", "off"),
            "config": {"fingerprint": catalog.fingerprint, "versions": catalog.versions,
                       "arms": {k: {"name": a.name, "prompt_version": a.prompt_version, "greeting": a.greeting}
                                for k, a in catalog.arms.items()},
                       "experiment": catalog.experiment},
            "limits": {
                "max_call_seconds": settings.max_call_seconds,
                "silence_reprompt_seconds": settings.silence_reprompt_seconds,
                "max_silence_reprompts": settings.max_silence_reprompts,
                "max_unclear_turns": settings.max_unclear_turns,
                "max_calls_per_number_per_day": settings.max_calls_per_number_per_day,
                "max_calls_per_day": settings.max_calls_per_day,
                "max_concurrent_calls": settings.max_concurrent_calls,
                "duplicate_window_days": settings.duplicate_window_days,
                "off_topic_end_at": OFF_TOPIC_END_AT,
                "hold_seconds": HOLD_SECONDS,
            },
            "flags_7d": dict(Counter(f for c in live for f in (c["flags"] or []))),
            "rejected_7d": dict(Counter(c["end_reason"] for c in live if c["outcome"] == "rejected")),
            "scenario_run": store.latest_scenario_run(),
            "buyers": [{"id": b.id, "name": b.name, "vertical": b.vertical, "zones": list(b.zones), "bid": b.bid,
                        "daily_cap": b.daily_cap, "billable_seconds": b.billable_seconds,
                        "hours": b.hours if b.hours == "always" else
                        f"{', '.join(d.title() for d in b.hours['days'])} {b.hours['open']}-{b.hours['close']} "
                        f"({b.hours['tz'].split('/')[-1].replace('_', ' ')})"}
                       for b in catalog.buyers],
        }

    # Flags that a person should look at. Each review becomes feedback the team can act on.
    REVIEW_FLAGS = {"distress_mentioned", "emergency_mentioned", "exit_forced", "repeated_line", "escalated_unclear",
                    "unmet_demand", "other_language", "caller_shared_pii", "bot_repeated_pii", "disclosure_missing"}

    @app.get("/api/review", dependencies=[Depends(require_admin)])
    async def review_queue() -> dict:
        feedback = store.list_feedback()
        reviewed = {f["call_sid"] for f in feedback}
        queue = []
        for c in store.list_calls(synthetic=False, limit=200):
            why = [f for f in (c["flags"] or []) if f in REVIEW_FLAGS]
            if c["status"] != "completed" or not why or c["call_sid"] in reviewed:
                continue
            first = next((e["text"] for e in store.events(c["call_sid"]) if e["kind"] == "caller"), "")
            queue.append({"call_sid": c["call_sid"], "started_at": c["started_at"], "flags": why,
                          "outcome": c["outcome"], "outcome_label": OUTCOME_LABELS.get(c["outcome"], c["outcome"]),
                          "first_words": (first or "")[:140]})
        verdicts = Counter(f["verdict"] for f in feedback)
        return {"queue": queue[:20], "feedback": feedback[:20],
                "counts": {"waiting": len(queue), "fine": verdicts["fine"], "fix": verdicts["fix"]}}

    @app.post("/api/review/{sid}", dependencies=[Depends(require_admin)])
    async def review_call(sid: str, request: Request) -> dict:
        body = await request.json()
        verdict = body.get("verdict")
        if verdict not in ("fine", "fix"):
            raise HTTPException(400, "verdict must be 'fine' or 'fix'")
        if store.get_call(sid) is None:
            raise HTTPException(404, "No such call.")
        item = store.add_feedback(sid, verdict, str(body.get("note") or "").strip(), str(body.get("reviewer") or "").strip())
        return {"ok": True, "feedback": item}

    @app.post("/api/live-calls/clear", dependencies=[Depends(require_admin)])
    async def clear_live_calls() -> dict:
        """Delete every live demo call (transcripts included). The synthetic history stays."""
        if app.state.active_calls or text_calls:
            raise HTTPException(409, "Hang up the call in progress first.")
        deleted = store.clear_live_calls()
        log.info("cleared %d live demo calls", deleted)
        return {"deleted": deleted}

    @app.post("/api/kill-switch", dependencies=[Depends(require_admin)])
    async def kill_switch(request: Request) -> dict:
        body = await request.json()
        store.set_kv("kill_switch", "on" if body.get("on") else "off")
        log.warning("kill switch set to %s", store.get_kv("kill_switch"))
        return {"kill_switch": store.get_kv("kill_switch"), "bot_enabled": bot_enabled()}

    return app


def main() -> None:  # pragma: no cover
    import os

    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run(create_app(), host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), proxy_headers=True,
                forwarded_allow_ips="*")


if __name__ == "__main__":  # pragma: no cover
    main()
