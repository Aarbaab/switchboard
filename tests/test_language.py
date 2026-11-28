"""French / Spanish / other-language callers, place names instead of postal codes, and unmet demand."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_text_agent import NOW, ScriptedClient, msg  # noqa: E402

from switchboard.engine import validate, normalize_answer  # noqa: E402
from switchboard.guardrails import discloses_ai  # noqa: E402
from switchboard.language import LanguageTracker, detect_language  # noqa: E402
from switchboard.regions import parse_location  # noqa: E402
from switchboard.text_agent import TextCall  # noqa: E402


@pytest.mark.parametrize("text,lang", [
    ("Bonjour, mon toit fuit et j'ai besoin d'aide", "fr"),
    ("Oui", "fr"),
    ("Hola, necesito ayuda con mi techo por favor", "es"),
    ("My roof is leaking, can you help?", "en"),
    ("ਮੈਨੂੰ ਮਦਦ ਚਾਹੀਦੀ ਹੈ", "other"),
    ("我需要帮助", "other"),
    ("V8W 2Y2", None),
])
def test_detect_language(text, lang):
    assert detect_language(text) == lang


def test_tracker_keeps_a_french_caller_french_even_with_some_english():
    t = LanguageTracker()
    for line in ["Bonjour, je voudrais une assurance", "okay", "oui, je suis propriétaire", "okay thanks"]:
        t.add(line)
    assert t.language == "fr"


@pytest.mark.parametrize("text,zone", [
    ("Victoria", "CA-BC"), ("Victoria, BC", "CA-BC"), ("Langford B.C.", "CA-BC"), ("Colombie-Britannique", "CA-BC"),
    ("Montréal", "CA-QC"), ("St. John's", "CA-NL"), ("Austin, Texas", "US-Z7"), ("TX", "US-Z7"),
    ("V8W 2Y2", "CA-BC"), ("90210", "US-Z9"),
])
def test_place_names_count_as_a_location(text, zone):
    assert parse_location(text).zone == zone


@pytest.mark.parametrize("text", ["in", "or", "ok", "hi", "hello", "yes", "V8W 999", "D1A 1A1", ""])
def test_words_and_bad_codes_are_not_places(text):
    assert parse_location(text) is None


def test_stored_area_never_holds_a_full_postal_code():
    assert parse_location("V8W 2Y2").area == "V8W"
    assert parse_location("90210").area == "902"
    assert parse_location("Saanich").area == "Saanich, BC"


def test_french_and_spanish_answers_still_validate(catalog):
    v = validate(catalog.verticals["home_services"], "Victoria", {"service": "toiture", "homeowner": "oui", "timeline": "urgence"})
    assert v.ok and v.normalized == {"service": "roofing", "homeowner": True, "timeline": "emergency"}
    q = next(q for q in catalog.verticals["home_insurance"].questions if q.key == "home_type")
    assert normalize_answer(q, "casa") == ("house", None)
    hq = next(q for q in catalog.verticals["home_insurance"].questions if q.key == "homeowner")
    assert normalize_answer(hq, "Sí") == (True, None)
    assert normalize_answer(hq, "non") == (False, None)


def test_city_without_postal_code_routes_to_a_buyer(catalog, store):
    args = '{"vertical":"home_services","location":"Victoria, BC","answers":{"service":"roofing","homeowner":true,"timeline":"within_2_weeks"}}'
    client = ScriptedClient([msg(None, [("submit_qualification", args)]), msg("Summit Ridge Roofing can help. Shall I connect you?")])
    call = TextCall(client, "m", catalog, store, now=NOW)
    call.caller_says("Roof leak, I'm in Victoria but I don't know my postal code. Yes I own it, within two weeks.")
    rec = call.record()
    assert rec["qualification"]["location"] == "Victoria, BC"
    assert call.transcript[-2].data["result"]["status"] == "matched"


@pytest.mark.parametrize("line,ok", [
    ("Hi, I'm Kestrel Connect's AI assistant.", True),
    ("Bonjour, je suis l'assistant IA de Kestrel Connect.", True),
    ("Hola, soy un asistente virtual.", True),
    ("Hi, this is Kestrel Connect, how can I help?", False),
    ("We said it again.", False),
])
def test_ai_disclosure_in_three_languages(line, ok):
    assert discloses_ai(line) is ok


def test_language_and_unmet_demand_are_recorded(catalog, store):
    client = ScriptedClient([
        msg("Désolé, nous n'offrons pas ce service.", [("note_unmet_demand", '{"category":"pest_control","service":"souris"}'),
                                                       ("end_call", '{"reason":"unsupported_service"}')]),
    ])
    call = TextCall(client, "m", catalog, store, now=NOW)
    call.caller_says("Bonjour, j'ai des souris dans ma maison, je cherche un exterminateur")
    rec = call.record()
    assert rec["language"] == "fr"
    assert call.outcome == "unsupported_service"
    assert rec["unmet"][0]["category"] == "pest_control" and "unmet_demand" in rec["flags"]


def test_other_language_is_flagged(catalog, store):
    client = ScriptedClient([msg("I'm sorry, I can only help in English, French or Spanish. Shall I connect you with a team member?")])
    call = TextCall(client, "m", catalog, store, now=NOW)
    call.caller_says("ਮੈਨੂੰ ਘਰ ਦੇ ਬੀਮੇ ਦੀ ਲੋੜ ਹੈ")
    assert call.record()["language"] == "other" and "other_language" in call.flags
