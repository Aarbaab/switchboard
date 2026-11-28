"""Turn a spoken ZIP or postal code, or a city / province / state, into a coverage zone.

Canada: the first letter of a postal code identifies the province.
US:     the first digit of a ZIP code identifies a group of states.
Callers who don't know their code can give a city, province or state instead.
Coarse on purpose: buyers in this demo buy by province / ZIP zone.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

CA_PROVINCE_BY_LETTER = {
    "A": ("NL", "Newfoundland and Labrador"),
    "B": ("NS", "Nova Scotia"),
    "C": ("PE", "Prince Edward Island"),
    "E": ("NB", "New Brunswick"),
    "G": ("QC", "Quebec"),
    "H": ("QC", "Quebec"),
    "J": ("QC", "Quebec"),
    "K": ("ON", "Ontario"),
    "L": ("ON", "Ontario"),
    "M": ("ON", "Ontario"),
    "N": ("ON", "Ontario"),
    "P": ("ON", "Ontario"),
    "R": ("MB", "Manitoba"),
    "S": ("SK", "Saskatchewan"),
    "T": ("AB", "Alberta"),
    "V": ("BC", "British Columbia"),
    "X": ("NT", "Northwest Territories / Nunavut"),
    "Y": ("YT", "Yukon"),
}

US_ZONE_STATES = {
    "0": "CT, MA, ME, NH, NJ, PR, RI, VT",
    "1": "DE, NY, PA",
    "2": "DC, MD, NC, SC, VA, WV",
    "3": "AL, FL, GA, MS, TN",
    "4": "IN, KY, MI, OH",
    "5": "IA, MN, MT, ND, SD, WI",
    "6": "IL, KS, MO, NE",
    "7": "AR, LA, OK, TX",
    "8": "AZ, CO, ID, NM, NV, UT, WY",
    "9": "AK, CA, HI, OR, WA",
}

# Plain-English names for the coverage zones, for charts.
ZONE_LABELS = {
    "CA-BC": "BC", "CA-AB": "Alberta", "CA-ON": "Ontario", "CA-QC": "Quebec", "CA-MB": "Manitoba",
    "CA-SK": "Saskatchewan", "CA-NS": "Nova Scotia", "CA-NB": "New Brunswick", "CA-NL": "Newfoundland",
    "CA-PE": "PEI", "CA-NT": "NWT / Nunavut", "CA-YT": "Yukon",
    "US-Z0": "US Northeast", "US-Z1": "NY & PA", "US-Z2": "Mid-Atlantic", "US-Z3": "US Southeast",
    "US-Z4": "Ohio Valley", "US-Z5": "Upper Midwest", "US-Z6": "Central Plains", "US-Z7": "Texas & South",
    "US-Z8": "Mountain West", "US-Z9": "US West Coast",
}


def zone_label(zone: str | None) -> str:
    return ZONE_LABELS.get(zone or "", zone or "Unknown")


# Full postal code (A1A 1A1) or just the first three characters (A1A).
_CA_FULL = re.compile(r"^([ABCEGHJ-NPRSTVXY])(\d)([ABCEGHJ-NPRSTV-Z])(?:(\d)([ABCEGHJ-NPRSTV-Z])(\d))?$")
_US_ZIP = re.compile(r"^(\d{5})(?:\d{4})?$")


@dataclass(frozen=True)
class Region:
    country: str      # "CA" or "US"
    zone: str         # e.g. "CA-BC", "US-Z9"
    code: str         # normalised postal code / ZIP, or the place name
    label: str        # human-readable
    area: str = ""    # what's safe to store: the first 3 characters of a code, or the place name


_PROVINCES = {
    "BC": ("British Columbia", ["british columbia", "colombie britannique", "b c"]),
    "AB": ("Alberta", ["alberta"]), "SK": ("Saskatchewan", ["saskatchewan"]), "MB": ("Manitoba", ["manitoba"]),
    "ON": ("Ontario", ["ontario"]), "QC": ("Quebec", ["quebec", "province of quebec"]),
    "NB": ("New Brunswick", ["new brunswick", "nouveau brunswick"]),
    "NS": ("Nova Scotia", ["nova scotia", "nouvelle ecosse"]),
    "PE": ("Prince Edward Island", ["prince edward island", "pei"]),
    "NL": ("Newfoundland and Labrador", ["newfoundland", "newfoundland and labrador", "labrador"]),
    "YT": ("Yukon", ["yukon"]), "NT": ("Northwest Territories", ["northwest territories", "nwt"]),
    "NU": ("Nunavut", ["nunavut"]),
}
_CA_CITIES = {
    "BC": "victoria saanich langford colwood sooke sidney oak bay esquimalt view royal metchosin nanaimo duncan "
          "courtenay comox campbell river parksville port alberni vancouver north vancouver west vancouver burnaby "
          "surrey richmond coquitlam port coquitlam port moody langley abbotsford delta new westminster white rock "
          "maple ridge chilliwack mission squamish whistler kelowna west kelowna kamloops vernon penticton "
          "prince george prince rupert cranbrook nelson fort st john salmon arm",
    "AB": "calgary edmonton red deer lethbridge medicine hat airdrie st albert grande prairie fort mcmurray banff canmore",
    "SK": "regina saskatoon moose jaw prince albert",
    "MB": "winnipeg brandon steinbach",
    "ON": "toronto ottawa mississauga brampton hamilton london kitchener waterloo windsor markham vaughan oakville "
          "burlington oshawa barrie guelph kingston sudbury thunder bay niagara falls st catharines",
    "QC": "montreal laval gatineau quebec city sherbrooke trois rivieres longueuil levis saguenay",
    "NB": "fredericton moncton saint john", "NS": "halifax dartmouth sydney truro",
    "PE": "charlottetown summerside", "NL": "st johns corner brook", "YT": "whitehorse",
    "NT": "yellowknife", "NU": "iqaluit",
}
_US_STATES = {
    "AL": "alabama", "AK": "alaska", "AZ": "arizona", "AR": "arkansas", "CA": "california", "CO": "colorado",
    "CT": "connecticut", "DE": "delaware", "DC": "district of columbia", "FL": "florida", "GA": "georgia",
    "HI": "hawaii", "ID": "idaho", "IL": "illinois", "IN": "indiana", "IA": "iowa", "KS": "kansas",
    "KY": "kentucky", "LA": "louisiana", "ME": "maine", "MD": "maryland", "MA": "massachusetts",
    "MI": "michigan", "MN": "minnesota", "MS": "mississippi", "MO": "missouri", "MT": "montana",
    "NE": "nebraska", "NV": "nevada", "NH": "new hampshire", "NJ": "new jersey", "NM": "new mexico",
    "NY": "new york state", "NC": "north carolina", "ND": "north dakota", "OH": "ohio", "OK": "oklahoma",
    "OR": "oregon", "PA": "pennsylvania", "PR": "puerto rico", "RI": "rhode island", "SC": "south carolina",
    "SD": "south dakota", "TN": "tennessee", "TX": "texas", "UT": "utah", "VT": "vermont", "VA": "virginia",
    "WA": "washington state", "WV": "west virginia", "WI": "wisconsin", "WY": "wyoming",
}
_US_CITIES = {
    "WA": "seattle tacoma spokane bellevue", "OR": "portland eugene salem", "CA": "los angeles san francisco "
    "san diego san jose sacramento oakland fresno", "NV": "las vegas reno", "AZ": "phoenix tucson scottsdale",
    "CO": "denver colorado springs boulder", "UT": "salt lake city", "TX": "dallas houston austin san antonio "
    "fort worth el paso", "IL": "chicago", "NY": "new york new york city brooklyn manhattan buffalo",
    "MA": "boston", "PA": "philadelphia pittsburgh", "FL": "miami orlando tampa jacksonville", "GA": "atlanta",
    "MI": "detroit", "MN": "minneapolis saint paul", "OH": "columbus cleveland cincinnati", "MO": "st louis kansas city",
    "TN": "nashville memphis", "NC": "charlotte raleigh", "DC": "washington dc",
}


def _norm_place(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower().replace("'", "")
    text = re.sub(r"\bst\.?\s", "st ", text)
    return " ".join(re.sub(r"[^a-z]+", " ", text).split())


_MULTI_WORD = [
    "oak bay", "view royal", "campbell river", "port alberni", "north vancouver", "west vancouver",
    "port coquitlam", "port moody", "new westminster", "white rock", "maple ridge", "west kelowna",
    "prince george", "prince rupert", "fort st john", "salmon arm", "red deer", "medicine hat", "st albert",
    "grande prairie", "fort mcmurray", "moose jaw", "prince albert", "thunder bay", "niagara falls",
    "st catharines", "quebec city", "trois rivieres", "saint john", "corner brook", "st johns", "los angeles",
    "san francisco", "san diego", "san jose", "las vegas", "colorado springs", "salt lake city", "san antonio",
    "fort worth", "el paso", "new york", "new york city", "saint paul", "st louis", "kansas city",
    "washington dc",
]


def _split_cities(blob: str) -> list[str]:
    out, words, i = [], blob.split(), 0
    while i < len(words):
        for size in (3, 2):
            phrase = " ".join(words[i:i + size])
            if len(words[i:i + size]) == size and phrase in _MULTI_WORD:
                out.append(phrase)
                i += size
                break
        else:
            out.append(words[i])
            i += 1
    return out


def _places() -> dict[str, tuple]:
    zip_digit = {st: d for d, states in US_ZONE_STATES.items() for st in states.split(", ")}
    places: dict[str, tuple] = {}
    for prov, (name, aliases) in _PROVINCES.items():
        for alias in aliases:
            places[alias] = ("CA", f"CA-{prov}", name)
    for prov, blob in _CA_CITIES.items():
        for city in _split_cities(blob):
            places[city] = ("CA", f"CA-{prov}", f"{city.title()}, {prov}")
    for st, name in _US_STATES.items():
        places[name] = ("US", f"US-Z{zip_digit[st]}", name.title())
        places[name.replace(" state", "")] = places[name]
    for st, blob in _US_CITIES.items():
        for city in _split_cities(blob):
            places.setdefault(city, ("US", f"US-Z{zip_digit[st]}", f"{city.title()}, {st}"))
    return places


_CODES = {**{p: ("CA", f"CA-{p}") for p in _PROVINCES}}
_WORD_CODES = {"IN", "OR", "OK", "HI", "ME", "OH", "ID", "DE", "LA", "AL", "MO", "MA", "PA", "CO", "NO", "SO", "GA"}
PLACES: dict[str, tuple] = {}


def _place_region(raw: str) -> Region | None:
    """A city, province or state, e.g. "Victoria", "Victoria, BC", "Colombie-Britannique", "Texas"."""
    global PLACES
    if not PLACES:
        PLACES = _places()
        zip_digit = {st: d for d, states in US_ZONE_STATES.items() for st in states.split(", ")}
        for st in _US_STATES:
            _CODES.setdefault(st, ("US", f"US-Z{zip_digit[st]}"))
    text = _norm_place(raw)
    if not text:
        return None
    # Two-letter codes only count when they're the whole answer ("BC", "TX"), and never the ones that
    # are also everyday words ("in", "or", "ok", "hi", "me").
    compact = text.replace(" ", "").upper()
    if len(compact) == 2 and compact in _CODES and compact not in _WORD_CODES:
        country, zone = _CODES[compact]
        name = _PROVINCES[compact][0] if country == "CA" else _US_STATES[compact].replace(" state", "").title()
        return Region(country, zone, compact, f"{name} (no postal code given)", name)
    candidates = [text] + [_norm_place(part) for part in re.split(r"[,/]| in ", raw)]
    for cand in candidates:
        if cand in PLACES:
            country, zone, name = PLACES[cand]
            return Region(country, zone, name, f"{name} (no postal code given)", name)
    # "Victoria BC", "Austin Texas": try the last word(s) as the province / state, then the rest as a city.
    words = text.split()
    for cut in range(len(words) - 1, 0, -1):
        city, region = " ".join(words[:cut]), " ".join(words[cut:])
        if region.upper() in _CODES and city in PLACES and PLACES[city][1] == _CODES[region.upper()][1]:
            country, zone, name = PLACES[city]
            return Region(country, zone, name, f"{name} (no postal code given)", name)
        if region in PLACES and PLACES[region][1] == PLACES.get(city, (None, None))[1]:
            country, zone, name = PLACES[city]
            return Region(country, zone, name, f"{name} (no postal code given)", name)
    return None


def parse_location(raw: str | None) -> Region | None:
    """Return a Region, or None if the text isn't a postal code, ZIP, or a place we know."""
    if not raw:
        return None
    cleaned = re.sub(r"[\s\-\.]", "", str(raw)).upper()
    # Speech-to-text sometimes writes "O" for zero inside a ZIP.
    if len(cleaned) in (5, 9) and re.fullmatch(r"[\dO]+", cleaned):
        cleaned = cleaned.replace("O", "0")

    m = _CA_FULL.match(cleaned)
    if m:
        letter = m.group(1)
        prov, name = CA_PROVINCE_BY_LETTER[letter]
        code = cleaned[:3] + (" " + cleaned[3:] if len(cleaned) == 6 else "")
        return Region("CA", f"CA-{prov}", code, f"{name} ({code[:3]} area)", code[:3])

    m = _US_ZIP.match(cleaned)
    if m:
        zip5 = m.group(1)
        digit = zip5[0]
        return Region("US", f"US-Z{digit}", zip5, f"US ZIP {zip5[:3]}xx (zone {digit}: {US_ZONE_STATES[digit]})",
                      zip5[:3])
    if re.search(r"\d", str(raw)):
        return None               # a mistyped code, not a place name
    return _place_region(str(raw))
