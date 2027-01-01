import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup


VERSION = "2.6.1 AREA_PARSER_FIX / web-parity"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "Chrome/124 Safari/537.36"
)

PORTALS = {
    "MP": {
        "name": "MP Tenders",
        "base": "https://mptenders.gov.in",
        "home": "https://mptenders.gov.in/nicgep/app",
        "org": "https://mptenders.gov.in/nicgep/app?page=FrontEndTendersByOrganisation&service=page",
    },
    "COAL": {
        "name": "Coal India Tenders",
        "base": "https://coalindiatenders.nic.in",
        "home": "https://coalindiatenders.nic.in/nicgep/app",
        "org": "https://coalindiatenders.nic.in/nicgep/app?page=FrontEndTendersByOrganisation&service=page",
    },
}

CONNECT_TIMEOUT = int(os.environ.get("CONNECT_TIMEOUT", "10"))
READ_TIMEOUT = int(os.environ.get("READ_TIMEOUT", "60"))
ORG_INDEX_READ_TIMEOUT = int(os.environ.get("ORG_INDEX_READ_TIMEOUT", "90"))
REQUEST_RETRIES = int(os.environ.get("REQUEST_RETRIES", "4"))
DETAIL_REFRESH_HOURS = int(os.environ.get("DETAIL_REFRESH_HOURS", "6"))
MAX_DETAIL_FETCH_PER_PORTAL = int(os.environ.get("MAX_DETAIL_FETCH_PER_PORTAL", "900"))
PORTAL_BUDGET_SECONDS = int(os.environ.get("PORTAL_BUDGET_SECONDS", "720"))
DATA_PATH = os.environ.get("TENDER_DATA_PATH", "data/tenders.json")
MP_PLACES_PATH = os.path.join(os.path.dirname(__file__), "data", "mp_places.json")
NCL_NAME = "Northern Coalfields Limited"
_MP_PLACE_INDEX = None

MP_DISTRICTS = [
    "Agar Malwa", "Alirajpur", "Anuppur", "Ashoknagar", "Balaghat", "Barwani",
    "Betul", "Bhind", "Bhopal", "Burhanpur", "Chhatarpur", "Chhindwara",
    "Damoh", "Datia", "Dewas", "Dhar", "Dindori", "Guna", "Gwalior", "Harda",
    "Indore", "Jabalpur", "Jhabua", "Katni", "Khandwa", "Khargone", "Maihar",
    "Mandla", "Mandsaur", "Mauganj", "Morena", "Narmadapuram", "Narsinghpur",
    "Neemuch", "Niwari", "Pandhurna", "Panna", "Raisen", "Rajgarh", "Ratlam",
    "Rewa", "Sagar", "Satna", "Sehore", "Seoni", "Shahdol", "Shajapur",
    "Sheopur", "Shivpuri", "Sidhi", "Singrauli", "Tikamgarh", "Ujjain",
    "Umaria", "Vidisha",
]

ORG_SHORT_OVERRIDES = {
    "Northern Coalfields Limited": "NCL",
    "South Eastern Coalfields Limited": "SECL",
    "Central Coalfields Limited": "CCL",
    "Eastern Coalfields Limited": "ECL",
    "Mahanadi Coalfields Limited": "MCL",
    "Western Coalfields Limited": "WCL",
    "Bharat Coking Coal Limited": "BCCL",
    "Coal India Limited": "CIL",
    "Central Mine Planning and Design Institute Limited": "CMPDI",
    "Directorate Urban Administration and Development": "UADD",
    "Directorate of Urban Administration and Development": "UADD",
    "Directorate of Health Services": "DHS",
    "Directorate of Public Instruction": "DPI",
    "Public Works Department": "PWD",
    "PWD- Roads and Bridges": "PWD",
    "PWD-PIU": "PWD PIU",
    "Public Health Engineering- O/o Engineer In Chief": "PHED",
    "Public Health Engineering Department": "PHED",
    "Rural Engineering Service": "RES",
    "Madhya Pradesh Building Development Corporation Limited": "MPBDC",
    "Madhya Pradesh Building Development Corporation": "MPBDC",
    "Madhya Pradesh Power Generating Company Limited": "MPPGCL",
    "Madhya Pradesh Poorv Kshetra Vidyut Vitaran Company Limited": "MPPKVVCL",
    "Madhya Pradesh Madhya Kshetra Vidyut Vitaran Company Limited": "MPMKVVCL",
    "Madhya Pradesh Paschim Kshetra Vidyut Vitaran Company Limited": "MPPKVVCL",
}


def clean(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def norm(value):
    value = str(value or "").casefold()
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def money_num(value):
    text = str(value or "")
    if not text or re.search(r"\b(?:nil|n/?a|not applicable)\b", text, re.I):
        return None
    match = re.search(r"[-+]?\d[\d,]*(?:\.\d+)?", text)
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", ""))
    except ValueError:
        return None


def parse_dt(value):
    text = clean(value)
    if not text:
        return None
    formats = (
        "%d-%b-%Y %I:%M %p",
        "%d-%b-%Y %H:%M",
        "%d/%m/%Y %I:%M %p",
        "%d/%m/%Y %H:%M",
        "%d-%m-%Y %I:%M %p",
        "%d-%m-%Y %H:%M",
        "%Y-%m-%dT%H:%M:%S",
    )
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    return None


def iso_dt(value):
    parsed = parse_dt(value)
    return parsed.isoformat() if parsed else ""


def organisation_short(name):
    name = clean(name)
    if not name:
        return ""
    if name in ORG_SHORT_OVERRIDES:
        return ORG_SHORT_OVERRIDES[name]
    low = name.casefold()
    rules = [
        (("municipal corporation", "singrauli"), "MCS"),
        (("nagar parishad", "bargawan"), "NP Bargawan"),
        (("nagar parishad", "sarai"), "NP Sarai"),
        (("rural engineering service",), "RES"),
        (("public health engineering",), "PHED"),
        (("pwd", "piu"), "PWD PIU"),
        (("public works department",), "PWD"),
        (("urban administration",), "UADD"),
        (("building development corporation",), "MPBDC"),
    ]
    for needles, label in rules:
        if all(n in low for n in needles):
            return label
    if len(name) <= 30:
        return name
    return " ".join(name.split()[:4]) + ("..." if len(name.split()) > 4 else "")


def coal_project_label(organisation, project):
    project = clean(project)
    if not project:
        return ""
    project = re.sub(r"\s+Project\s*$", "", project, flags=re.I).strip()
    project = re.sub(r"^NCL[-\s]*", "", project, flags=re.I).strip()
    return clean(f"{organisation_short(organisation) or 'CIL'} {project}")


def district_from_hints(value):
    text = " " + clean(value) + " "
    aliases = {
        "Singrauli": ["singrauli", "waidhan", "baidhan", "singroli", "486886", "486889"],
        "Anuppur": ["anuppur", "chachai", "amarkantak"],
        "Betul": ["betul", "sarni", "stps"],
        "Shahdol": ["shahdol", "bansagar"],
        "Umaria": ["umaria", "birsinghpur", "sgtps"],
        "Rewa": ["rewa", "tons hydel"],
        "Khandwa": ["khandwa", "omkareshwar"],
        "Chhatarpur": ["chhatarpur", "chhatrasal bundelkhand", "mcbu"],
        "Shivpuri": ["shivpuri", "pohari"],
        "Ujjain": ["ujjain", "umc"],
        "Sidhi": ["sidhi"],
        "Satna": ["satna"],
        "Jabalpur": ["jabalpur"],
        "Bhopal": ["bhopal"],
        "Indore": ["indore"],
        "Gwalior": ["gwalior"],
        "Sagar": ["sagar"],
    }
    for district in sorted(MP_DISTRICTS, key=len, reverse=True):
        if re.search(r"\b" + re.escape(district) + r"\b", text, re.I):
            return district
    low = text.casefold()
    for district, terms in aliases.items():
        if any(term in low for term in terms):
            return district
    for place, district in mp_place_index().items():
        if re.search(r"(?<![a-z0-9])" + re.escape(place) + r"(?![a-z0-9])", low):
            return district
    return ""


def mp_place_index():
    global _MP_PLACE_INDEX
    if _MP_PLACE_INDEX is not None:
        return _MP_PLACE_INDEX
    claims = {}
    try:
        with open(MP_PLACES_PATH, encoding="utf-8") as handle:
            districts = json.load(handle).get("districts", {})
        for district, places in districts.items():
            for place in places:
                key = re.sub(r"[^a-z0-9]+", " ", str(place).casefold()).strip()
                if len(key) >= 4:
                    claims.setdefault(key, set()).add(district)
    except Exception:
        claims = {}
    for place, district in {
        "ganjbasoda": "Vidisha",
        "pachmarhi": "Narmadapuram",
        # These names occur in more than one district; context must decide them.
        "shahpur": "Burhanpur",
        "manpur": "Indore",
    }.items():
        claims.setdefault(place, set()).add(district)
    _MP_PLACE_INDEX = {
        place: next(iter(districts))
        for place, districts in sorted(claims.items(), key=lambda item: len(item[0]), reverse=True)
        if len(districts) == 1
    }
    return _MP_PLACE_INDEX


def mp_place_match(value):
    """Return the most specific verified MP place and its district."""
    text = re.sub(r"[^a-z0-9]+", " ", clean(value).casefold()).strip()
    if not text:
        return "", ""
    padded = f" {text} "
    for place, district in mp_place_index().items():
        if f" {place} " in padded:
            return " ".join(word.capitalize() for word in place.split()), district
    return "", ""


def resolve_mp_district_city(row):
    location = clean(row.get("location"))
    pincode = clean(row.get("pincode"))
    city, location_district = mp_place_match(location)
    # An explicitly named district in a location is stronger than a town alias.
    named_district = next(
        (
            candidate
            for candidate in sorted(MP_DISTRICTS, key=len, reverse=True)
            if re.search(r"\b" + re.escape(candidate) + r"\b", location, re.I)
        ),
        "",
    )
    district = named_district or location_district or district_from_hints(clean(row.get("district")))
    if city and location_district != district:
        city = ""
    if not district:
        authority_text = " ".join(clean(row.get(k)) for k in ("org_unit", "listing_row_hint", "organisation"))
        city, district = mp_place_match(authority_text)
        district = district or district_from_hints(authority_text)
    if not district and pincode.startswith(("48688", "48689")):
        district = "Singrauli"
    if not district:
        district = district_from_hints(" ".join(clean(row.get(k)) for k in ("nit_ref", "work_en")))
    if district == "Singrauli" and (not location or location.casefold() == "singrauli"):
        if pincode in {"486886", "486889"} or any(
            x in norm(" ".join([row.get("work_en", ""), row.get("nit_ref", ""), row.get("org_unit", "")]))
            for x in ("waidhan", "baidhan")
        ):
            city = "Waidhan"
    if district:
        row["district"] = district
    if district and city and norm(city) != norm(district):
        return f"{district} / {city}"
    return district or location


def status_for(row, now=None):
    if row.get("cancelled"):   # dropped from the portal's live list before its last date
        return "Closed"
    now = now or datetime.now()
    bid_end = parse_dt(row.get("bid_end"))
    if not bid_end:
        return "Unknown"
    if bid_end < now:
        return "Closed"
    if (bid_end - now).total_seconds() <= 3 * 86400:
        return "Closing <=3 Days"
    return "Active"


def label_value_map(soup):
    values = {}
    for tr in soup.find_all("tr"):
        cells = [clean(c.get_text(" ", strip=True)) for c in tr.find_all(["td", "th"])]
        cells = [c for c in cells if c]
        for i in range(0, len(cells) - 1, 2):
            key, value = cells[i], cells[i + 1]
            if len(key) <= 90 and key not in values:
                values[key] = value
    return values


def exact_value(soup, *labels):
    wanted = {clean(x).rstrip(":").casefold() for x in labels}
    for cell in soup.find_all(["td", "th"]):
        key = clean(cell.get_text(" ", strip=True)).rstrip(":").casefold()
        if key not in wanted:
            continue
        sib = cell.find_next_sibling(["td", "th"])
        while sib is not None:
            value = clean(sib.get_text(" ", strip=True))
            if value and value not in (":", "-"):
                return value
            sib = sib.find_next_sibling(["td", "th"])
        nxt = cell.find_next(["td", "th"])
        while nxt is not None and nxt is not cell:
            value = clean(nxt.get_text(" ", strip=True))
            if value and value not in (":", "-"):
                return value
            nxt = nxt.find_next(["td", "th"])
    return ""


def section_value(soup, section_name, label):
    """Read a label only from the table immediately following a named section."""
    heading = soup.find(
        string=lambda value: isinstance(value, str)
        and clean(value).casefold() == section_name.casefold()
    )
    if heading is None:
        return ""
    section_table = heading.find_parent("table")
    table = section_table.find_next("table") if section_table else None
    if table is None:
        return ""
    wanted = label.casefold()
    for row in table.find_all("tr"):
        cells = row.find_all(["td", "th"])
        if len(cells) < 2 or clean(cells[0].get_text(" ", strip=True)).casefold() != wanted:
            continue
        return clean(cells[1].get_text(" ", strip=True))
    return ""


def all_portal_fields(soup):
    fields = {}
    for tr in soup.find_all("tr"):
        cells = tr.find_all(["td", "th"], recursive=False) or tr.find_all(["td", "th"])
        for i, cell in enumerate(cells[:-1]):
            key = clean(cell.get_text(" ", strip=True)).rstrip(":")
            if not key or len(key) > 120 or re.fullmatch(r"[\d\s,./:\-APMapm]+", key):
                continue
            value = ""
            for sib in cells[i + 1 :]:
                value = clean(sib.get_text(" ", strip=True))
                if value and value not in (":", "-"):
                    break
            if not value or value == key:
                continue
            if key in fields and fields[key] != value:
                current = fields[key]
                fields[key] = current + [value] if isinstance(current, list) else [current, value]
            else:
                fields[key] = value
    return fields


def extract_corrigenda(soup, base_url):
    heading = soup.find(
        string=lambda s: isinstance(s, str)
        and re.search(r"^\s*Latest\s+Corrigendum\s+List\s*$", s, re.I)
    )
    tables = []
    if heading is not None:
        for table in heading.parent.find_all_next("table", limit=8):
            text = " ".join(table.stripped_strings)
            if re.search(r"Corrigendum\s+Title", text, re.I) and re.search(
                r"Corrigendum\s+Type", text, re.I
            ):
                tables.append(table)
                break
    if not tables:
        for table in soup.find_all("table"):
            text = " ".join(table.stripped_strings)
            if re.search(r"Corrigendum\s+Title", text, re.I) and re.search(
                r"Corrigendum\s+Type", text, re.I
            ):
                tables.append(table)
                break
    if not tables:
        return []
    corr = []
    for tr in tables[0].find_all("tr"):
        cells = tr.find_all("td")
        if not cells:
            continue
        vals = [clean(c.get_text(" ", strip=True)) for c in cells]
        joined = " ".join(vals)
        if not joined or "corrigendum title" in joined.casefold():
            continue
        title = vals[1] if len(vals) >= 3 else (vals[0] if vals else "")
        ctype = vals[2] if len(vals) >= 3 else (vals[1] if len(vals) >= 2 else "")
        if not title and not ctype:
            continue
        a = tr.find("a", href=True)
        link = urljoin(base_url, a["href"]) if a else ""
        link_text = (title + " " + link).casefold()
        if "tendernotice_1" in link_text or link.split("?", 1)[0].casefold().endswith(".zip"):
            link = ""
        corr.append({"title": title or "Corrigendum", "type": ctype, "url": link})
    return corr


class PortalClient:
    def __init__(self, source):
        self.source = source
        self.profile = PORTALS[source]
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9"})

    def get(self, url, read_timeout=None):
        last = None
        read_timeout = read_timeout or READ_TIMEOUT
        for attempt in range(1, REQUEST_RETRIES + 1):
            try:
                res = self.session.get(
                    url,
                    timeout=(CONNECT_TIMEOUT, read_timeout),
                    allow_redirects=True,
                )
                res.raise_for_status()
                body = res.text.casefold()
                stale = (
                    "your session has timed out" in body
                    or "unauthorised access" in body
                    or "unauthorized access" in body
                    or "unauthorisedaccesspage" in res.url.casefold()
                )
                if stale:
                    try:
                        self.session.get(
                            self.profile["home"],
                            timeout=(CONNECT_TIMEOUT, min(30, read_timeout)),
                            allow_redirects=True,
                        )
                    except Exception:
                        pass
                    time.sleep(0.7)
                    res = self.session.get(
                        url,
                        timeout=(CONNECT_TIMEOUT, read_timeout),
                        allow_redirects=True,
                    )
                    res.raise_for_status()
                return res
            except Exception as exc:
                last = exc
                if attempt < REQUEST_RETRIES:
                    time.sleep((2, 5, 10, 15)[min(attempt - 1, 3)])
                    try:
                        self.session.get(
                            self.profile["home"],
                            timeout=(CONNECT_TIMEOUT, 30),
                            allow_redirects=True,
                        )
                    except Exception:
                        pass
        raise last or RuntimeError("Portal request failed")

    def soup(self, url, read_timeout=None):
        return BeautifulSoup(self.get(url, read_timeout=read_timeout).text, "html.parser")

    def organisation_links(self):
        soup = self.soup(self.profile["org"], read_timeout=ORG_INDEX_READ_TIMEOUT)
        out = []
        # The organisation table rows look like: <td>S.No</td><td>Organisation</td><td><a DirectLink>count</a></td>.
        # Read only a row's own cells, so outer layout rows (which contain the whole table) are ignored.
        for tr in soup.find_all("tr"):
            tds = tr.find_all("td", recursive=False)
            if len(tds) < 3 or not re.fullmatch(r"\d+", clean(tds[0].get_text(" ", strip=True))):
                continue
            a = tr.find("a", href=True)
            if not a or "directlink" not in a["href"].casefold():
                continue
            org = clean(tds[1].get_text(" ", strip=True))
            if org and not re.fullmatch(r"[\d\s./-]+", org):
                out.append((org, urljoin(self.profile["base"], a["href"])))
        if not out:
            # Fallback to the older, looser parser if the portal layout changes.
            for tr in soup.find_all("tr"):
                if tr.find("tr"):
                    continue
                a = tr.find("a", href=True)
                if not a:
                    continue
                href = a["href"]
                if "component=clear" in href.casefold() or not any(
                    token in href.casefold()
                    for token in ("frontendtendersbyorganisation", "tendersbyorganisation", "service=direct")
                ):
                    continue
                values = [clean(c.get_text(" ", strip=True)) for c in tr.find_all("td")]
                values = [v for v in values if v]
                org = values[1] if len(values) >= 2 else (values[0] if values else "")
                if org and not re.fullmatch(r"[\d\s./-]+", org):
                    out.append((org, urljoin(self.profile["base"], href)))
        seen, uniq = set(), []
        for item in out:
            if item[1] not in seen:
                seen.add(item[1])
                uniq.append(item)
        uniq.sort(
            key=lambda x: (
                0
                if self.source == "COAL" and NCL_NAME.casefold() in x[0].casefold()
                else 0
                if self.source == "MP" and "singrauli" in x[0].casefold()
                else 1,
                x[0].casefold(),
            )
        )
        return uniq

    def tender_links_from_org(self, org, url):
        soup = self.soup(url)
        out = []
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if any(
                token in href.casefold()
                for token in ("frontendviewtender", "viewtender", "frontendtenderdetails")
            ):
                tr = a.find_parent("tr")
                hint = clean(tr.get_text(" ", strip=True) if tr else a.get_text(" ", strip=True))
                out.append((urljoin(self.profile["base"], href), hint))
        seen, uniq = set(), []
        for item in out:
            if item[0] not in seen:
                seen.add(item[0])
                uniq.append(item)
        return uniq

    def parse_detail(self, org, url, row_hint=""):
        soup = self.soup(url)
        flat = clean(" ".join(soup.stripped_strings))
        pairs = label_value_map(soup)

        def pv(*labels):
            for label in labels:
                for key, value in pairs.items():
                    if key.casefold() == label.casefold() or label.casefold() in key.casefold():
                        return clean(value)
            return ""

        tender_id = exact_value(soup, "Tender ID") or pv("Tender ID")
        if not tender_id:
            match = re.search(r"\b20\d{2}_[A-Za-z0-9]+_\d+_\d+\b", flat)
            tender_id = match.group(0) if match else ""
        if not tender_id:
            return None

        nit_ref = exact_value(soup, "Tender Reference Number", "Tender Ref. No.", "Tender Ref.No")
        if not nit_ref:
            nit_ref = pv("Tender Reference Number")
        if not nit_ref:
            match = re.search(
                r"Tender Reference Number\s*[:\-]?\s*(.*?)\s+Tender ID\s+20\d{2}_[A-Za-z0-9]+_\d+_\d+",
                flat,
                re.I,
            )
            nit_ref = match.group(1).strip(" :-") if match else ""

        work = (
            exact_value(soup, "Work Description", "Tender Title", "Title")
            or pv("Work Description", "Tender Title", "Title")
        )
        location = exact_value(soup, "Location") or pv("Location")
        pincode = exact_value(soup, "Pincode", "Pin Code") or pv("Pincode", "Pin Code")
        bid_place = exact_value(soup, "Bid Opening Place") or pv("Bid Opening Place")
        published = (
            exact_value(soup, "Published Date", "Publish Date", "Publication Date")
            or pv("Published Date", "Publish Date", "Publication Date")
        )
        bid_end = (
            exact_value(soup, "Bid Submission End Date", "Bid Submission Closing Date", "Submission End Date")
            or pv("Bid Submission End Date", "Bid Submission Closing Date", "Submission End Date")
        )
        if parse_dt(published) is None:
            published = ""
        if not bid_end:
            match = re.search(
                r"Bid Submission End Date\s+(\d{1,2}-[A-Za-z]{3}-\d{4}\s+\d{1,2}:\d{2}\s+[AP]M)",
                flat,
                re.I,
            )
            bid_end = match.group(1) if match else ""

        tender_fee = money_num(
            exact_value(soup, "Tender Fee in ₹", "Tender Fee", "Document Fee", "Tender Document Fee")
            or pv("Tender Fee in ₹", "Tender Fee", "Document Fee", "Tender Document Fee")
        )
        processing_fee = money_num(
            exact_value(soup, "Processing Fee in ₹", "Processing Fee", "Portal Fee")
            or pv("Processing Fee in ₹", "Processing Fee", "Portal Fee")
        )
        emd = money_num(
            exact_value(soup, "EMD Amount in ₹", "EMD Amount", "EMD Fee", "Earnest Money Deposit")
            or pv("EMD Amount in ₹", "EMD Amount", "EMD Fee", "Earnest Money Deposit")
        )
        pac = money_num(
            exact_value(
                soup,
                "Tender Value in ₹",
                "Tender Value",
                "Estimated Cost in ₹",
                "Estimated Cost",
                "Estimated Value in ₹",
                "Estimated Value",
                "Estimated Tender Value",
            )
            or pv(
                "Tender Value in ₹",
                "Tender Value",
                "Estimated Cost in ₹",
                "Estimated Cost",
                "Estimated Value in ₹",
                "Estimated Value",
                "Estimated Tender Value",
            )
        )
        if pac is None:
            match = re.search(
                r"(?:Tender Value|Estimated Cost|Estimated Value|Estimated Tender Value)"
                r"(?:\s+in\s*₹)?\s*[:\-]?\s*₹?\s*([\d,]+(?:\.\d+)?)",
                flat,
                re.I,
            )
            pac = money_num(match.group(1)) if match else None
        total_fee = None
        match = re.search(r"Total Fee in\s*₹?\s*\*?\s*-\s*([\d,]+(?:\.\d+)?)", flat, re.I)
        if match:
            total_fee = money_num(match.group(1))
        if total_fee is None and (tender_fee is not None or processing_fee is not None):
            total_fee = (tender_fee or 0) + (processing_fee or 0)

        org_chain = exact_value(soup, "Organisation Chain", "Organization Chain") or pv(
            "Organisation Chain", "Organization Chain"
        )
        chain = [x.strip() for x in (org_chain or org).split("||") if x.strip()]
        organisation = chain[0] if chain else org
        org_unit = " > ".join(chain[1:]) if len(chain) > 1 else ""
        if not org_unit:
            org_unit = pv("Organisation Unit", "Organization Unit", "Office Name", "Department Name", "Division")
        if not org_unit:
            org_unit = section_value(soup, "Tender Inviting Authority", "Name")
        if not org_unit:
            org_unit = pv("Tender Inviting Authority Name", "Inviting Authority Name")
        if not org_unit:
            org_unit = location or bid_place
        project = ""
        if self.source == "COAL":
            if len(chain) >= 2:
                project = chain[1]
            if not project:
                match = re.search(
                    r"Northern Coalfields Limited\s*\|\|\s*([^|]+?)(?:\|\||Tender Reference|Tender ID)",
                    flat,
                    re.I,
                )
                project = match.group(1).strip() if match else ""
            if not project and location:
                project = location

        district = ""
        if self.source == "MP":
            district = district_from_hints(
                " ".join([bid_place, location, org, org_unit, work, nit_ref, row_hint, flat[-2500:]])
            )
        corr = extract_corrigenda(soup, self.profile["base"])
        corr_latest = ""
        corr_url = ""
        if corr:
            corr_latest = corr[0]["title"] + (f" ({corr[0]['type']})" if corr[0].get("type") else "")
            corr_url = corr[0].get("url", "")

        row = {
            "tender_id": tender_id,
            "source": self.source,
            "source_name": self.profile["name"],
            "project": project,
            "district": district,
            "district_city": "",
            "location": location or bid_place,
            "pincode": pincode,
            "organisation": organisation,
            "organisation_short": organisation_short(organisation),
            "org_unit": org_unit,
            "work_en": work,
            "work_hi": "",
            "nit_ref": nit_ref,
            "pac": pac,
            "tender_fee": tender_fee,
            "processing_fee": processing_fee,
            "total_fee": total_fee,
            "emd": emd,
            "total_payable": (total_fee or 0) + (emd or 0) if total_fee is not None or emd is not None else None,
            "published_date": published,
            "published_iso": iso_dt(published),
            "bid_end": bid_end,
            "bid_end_iso": iso_dt(bid_end),
            "detail_url": url,
            "detail_fetched": datetime.now(timezone.utc).isoformat(),
            "corrigendum_count": len(corr),
            "corrigendum_latest": corr_latest,
            "corrigendum_url": corr_url,
            "corrigenda": corr,
            "portal_fields": all_portal_fields(soup),
            "listing_row_hint": row_hint,
        }
        row["district_city"] = (
            coal_project_label(row["organisation"], row["project"])
            if self.source == "COAL"
            else resolve_mp_district_city(row)
        )
        row["status"] = status_for(row)
        return row


def load_old():
    try:
        with open(DATA_PATH, encoding="utf-8") as handle:
            payload = json.load(handle)
        tenders = payload.get("tenders", [])
        if isinstance(tenders, list):
            return tenders
    except Exception:
        pass
    return []


def restore_missing_sources(old_rows):
    """If a portal's tenders are missing from the cache (e.g. an empty list was saved
    during portal maintenance), bring them back from the newest saved list in git
    history that still had them, so the website never goes blank."""
    import subprocess
    minimum = {"MP": 2000, "COAL": 1}  # MP always has thousands; far fewer means a bad save
    have = {s: sum(1 for r in old_rows if r.get("source") == s) for s in minimum}
    missing = [s for s in minimum if have[s] < minimum[s]]
    if not missing:
        return old_rows
    print(f"cache has no tenders for {missing}; looking in git history")
    seen = set()
    for depth in (50, 100, 200, 400):
        subprocess.run(["git", "fetch", "-q", f"--deepen={depth}", "origin", "main"], check=False)
        try:
            shas = subprocess.run(["git", "log", "--format=%H", "--", DATA_PATH],
                                  capture_output=True, text=True, check=True).stdout.split()
        except Exception as exc:
            print(f"  git log failed: {exc}")
            return old_rows
        for sha in shas:
            if sha in seen:
                continue
            seen.add(sha)
            try:
                blob = subprocess.run(["git", "show", f"{sha}:{DATA_PATH}"], capture_output=True, check=True).stdout
                rows = json.loads(blob).get("tenders", [])
            except Exception:
                continue
            for src in list(missing):
                got = [r for r in rows if r.get("source") == src and r.get("tender_id")]
                if len(got) >= minimum[src]:
                    ids = {r.get("tender_id") for r in old_rows}
                    old_rows = old_rows + [r for r in got if r.get("tender_id") not in ids]
                    missing.remove(src)
                    print(f"  restored {len(got)} {src} tenders from {sha[:7]}")
            if not missing:
                return old_rows
    return old_rows


def should_refresh(old_row):
    if not old_row:
        return True
    if not old_row.get("detail_fetched"):
        return True
    try:
        fetched = datetime.fromisoformat(str(old_row["detail_fetched"]).replace("Z", "+00:00"))
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=timezone.utc)
    except Exception:
        return True
    bid_end = parse_dt(old_row.get("bid_end"))
    urgent = bid_end and 0 < (bid_end - datetime.now()).total_seconds() <= 7 * 86400
    return urgent or (datetime.now(timezone.utc) - fetched).total_seconds() >= DETAIL_REFRESH_HOURS * 3600


def merge_keep_good(old_row, new_row):
    if not old_row:
        return new_row
    merged = dict(old_row)
    for key, value in new_row.items():
        if value in (None, "", []):
            continue
        merged[key] = value
    if new_row.get("work_en") and normalize_translation_key(new_row.get("work_en")) != normalize_translation_key(old_row.get("work_en")):
        merged["work_hi"] = ""
    if old_row.get("bid_end") and new_row.get("bid_end"):
        old_dt = parse_dt(old_row.get("bid_end"))
        new_dt = parse_dt(new_row.get("bid_end"))
        if old_dt and new_dt and new_dt < old_dt:
            merged["bid_end"] = old_row["bid_end"]
            merged["bid_end_iso"] = old_row.get("bid_end_iso", "")
            merged["pending_backward_bid_end"] = new_row.get("bid_end")
    merged["status"] = status_for(merged)
    merged["district_city"] = (
        coal_project_label(merged.get("organisation"), merged.get("project"))
        if merged.get("source") == "COAL"
        else resolve_mp_district_city(merged)
    )
    return merged


def normalize_translation_key(text):
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def valid_hindi_text(text, source=""):
    text = str(text or "").strip()
    if not text or not re.search(r"[\u0900-\u097f]", text):
        return ""
    if source and normalize_translation_key(text) == normalize_translation_key(source):
        return ""
    text = re.sub(r"(?:वैधान|वैधन|वाइधान|वायधान)", "वैढ़न", text)
    return re.sub(r"(?:बैधान|बैधन)", "बैढ़न", text)


HINDI_TENDER_PHRASES = {
    "comprehensive annual maintenance contract": "समग्र वार्षिक रखरखाव अनुबंध",
    "operation and maintenance": "संचालन एवं रखरखाव",
    "repair and maintenance": "मरम्मत एवं रखरखाव",
    "annual maintenance contract": "वार्षिक रखरखाव अनुबंध",
    "comprehensive maintenance": "समग्र रखरखाव",
    "construction of": "निर्माण कार्य",
    "reconstruction of": "पुनर्निर्माण कार्य",
    "renovation of": "नवीनीकरण कार्य",
    "improvement of": "सुधार कार्य",
    "development of": "विकास कार्य",
    "maintenance of": "रखरखाव कार्य",
    "repairing of": "मरम्मत कार्य",
    "repair of": "मरम्मत कार्य",
    "supply and installation of": "आपूर्ति एवं स्थापना",
    "supply, installation, testing and commissioning": "आपूर्ति, स्थापना, परीक्षण एवं चालू करना",
    "installation and commissioning": "स्थापना एवं चालू करना",
    "providing and fixing": "उपलब्ध कराना एवं लगाना",
    "hiring of vehicle for government uses": "शासकीय उपयोग हेतु वाहन किराये पर लेना",
    "hiring of vehicle": "वाहन किराये पर लेना",
    "hiring of": "किराये पर लेना",
    "procurement of": "क्रय कार्य",
    "supply of": "आपूर्ति कार्य",
    "purchase of": "खरीद कार्य",
    "invitation of": "आमंत्रण",
    "expression of interest": "रुचि की अभिव्यक्ति",
    "request for proposal for": "प्रस्ताव आमंत्रण हेतु",
    "request for proposal": "प्रस्ताव हेतु अनुरोध",
    "consultancy services": "परामर्श सेवाएं",
    "manpower services": "मानव संसाधन सेवाएं",
    "security services": "सुरक्षा सेवाएं",
    "housekeeping services": "साफ-सफाई सेवाएं",
    "government uses": "शासकीय उपयोग",
    "different locations": "विभिन्न स्थानों",
    "different location": "विभिन्न स्थान",
    "railway track": "रेल पटरी",
    "open gym": "खुली व्यायामशाला",
    "medical equipment": "चिकित्सा उपकरण",
    "office equipment": "कार्यालय उपकरण",
    "sports equipment": "खेल उपकरण",
    "fire fighting": "अग्निशमन",
    "solid waste management": "ठोस अपशिष्ट प्रबंधन",
    "sewage treatment plant": "मलजल उपचार संयंत्र",
    "water treatment plant": "जल उपचार संयंत्र",
    "drinking water": "पेयजल",
    "water supply": "जलापूर्ति",
    "street light": "स्ट्रीट लाइट",
    "boundary wall": "चारदीवारी",
    "community hall": "सामुदायिक भवन",
    "school building": "विद्यालय भवन",
    "office building": "कार्यालय भवन",
    "hospital building": "अस्पताल भवन",
    "cement concrete road": "सीमेंट कंक्रीट सड़क",
    "cc road": "सीसी सड़क",
    "approach road": "पहुंच मार्ग",
    "road work": "सड़क कार्य",
    "road": "सड़क",
    "bridge": "पुल",
    "culvert": "पुलिया",
    "drainage": "जल निकासी",
    "drain": "नाली",
    "pipeline": "पाइपलाइन",
    "electrification": "विद्युतीकरण",
    "electrical work": "विद्युत कार्य",
    "civil work": "सिविल कार्य",
    "painting work": "पुताई कार्य",
    "sanitation": "स्वच्छता",
    "cleaning": "सफाई",
    "equipment": "उपकरण",
    "material": "सामग्री",
    "medicine": "औषधि",
    "food": "खाद्य सामग्री",
    "furniture": "फर्नीचर",
    "computer": "कंप्यूटर",
    "building": "भवन",
    "buildings": "भवनों",
    "department": "विभाग",
    "municipal corporation": "नगर निगम",
    "municipal council": "नगर पालिका परिषद",
    "government": "शासकीय",
    "hospital": "अस्पताल",
    "school": "विद्यालय",
    "college": "महाविद्यालय",
    "pump": "पंप",
    "plant": "संयंत्र",
    "lighting system": "प्रकाश व्यवस्था",
    "system": "प्रणाली",
    "contract": "अनुबंध",
    "tender": "निविदा",
    "period": "अवधि",
    "complete": "पूर्ण",
    "conversion": "परिवर्तन",
    "digital": "डिजिटल",
    "analog": "एनालॉग",
    "years": "वर्ष",
    "year": "वर्ष",
    "days": "दिन",
    "day": "दिन",
    "numbers": "संख्या",
    "number": "संख्या",
    "area": "क्षेत्र",
    "village": "ग्राम",
    "project": "परियोजना",
    "vehicle": "वाहन",
    "work": "कार्य",
    "services": "सेवाएं",
    "service": "सेवा",
    "ward no": "वार्ड क्रमांक",
    "various places": "विभिन्न स्थानों",
    "first call": "प्रथम आमंत्रण",
    "second call": "द्वितीय आमंत्रण",
    "third call": "तृतीय आमंत्रण",
    "two": "दो",
    "one": "एक",
    "of": "का",
    "under": "के अंतर्गत",
    "with": "सहित",
    "from": "से",
    "for": "हेतु",
    "and": "एवं",
    "at": "में",
    "in": "में",
}


def translate_hindi(text):
    result = clean(text)
    replacements = 0
    for english, hindi in sorted(HINDI_TENDER_PHRASES.items(), key=lambda item: len(item[0]), reverse=True):
        result, count = re.subn(r"(?<![A-Za-z])" + re.escape(english) + r"(?![A-Za-z])", hindi, result, flags=re.I)
        replacements += count
    result = re.sub(r"\s+", " ", result).strip(" .,-")
    return (result, "") if replacements and valid_hindi_text(result, text) else ("", "no_glossary_match")


# Hindi work names come from the owner's Google Apps Script (Google's LanguageApp).
# Google Translate's public endpoint refuses GitHub's servers (HTTP 429).
TRANSLATE_API = os.environ.get(
    "TRANSLATE_API",
    "https://script.google.com/macros/s/AKfycbz8DOoxFFaLOJOI2NsnbrN7kH7MAdBkjxtxEYcJJ56PA7B2xMun7SjWN3VUMTm5Aw/exec",
)
TRANSLATE_BUDGET_SECONDS = int(os.environ.get("TRANSLATE_BUDGET_SECONDS", "150"))
TRANSLATE_DIAG = {"errors": [], "calls": 0}


def google_hindi_batch(texts):
    """Translate several work names in one Apps Script call; returns a list (blank where unsure)."""
    texts = [clean(t).replace("\n", " ") for t in texts]
    TRANSLATE_DIAG["calls"] += 1
    res = requests.post(
        TRANSLATE_API,
        data=json.dumps({"action": "translate", "texts": texts}),
        headers={"Content-Type": "text/plain;charset=utf-8", "User-Agent": UA},
        timeout=(CONNECT_TIMEOUT, 90),
    )
    if res.status_code != 200:
        raise RuntimeError(f"HTTP {res.status_code}")
    data = res.json()
    if data.get("error"):
        raise RuntimeError(str(data["error"])[:150])
    hindi = data.get("hi") or []
    if len(hindi) != len(texts):
        raise RuntimeError(f"got {len(hindi)} of {len(texts)}")
    return [valid_hindi_text(h, e) for h, e in zip(hindi, texts)]


def add_hindi_translations(rows, old_rows):
    """Give every tender a Hindi work name (work_hi) once; translations are kept across runs."""
    cache = {}
    for row in old_rows or []:
        hi = valid_hindi_text(row.get("work_hi"), row.get("work_en"))
        if hi and row.get("work_en"):
            cache[normalize_translation_key(row["work_en"])] = hi
    todo = []
    for row in rows:
        key = normalize_translation_key(row.get("work_en"))
        row["work_hi"] = cache.get(key, "") if key else ""
        row["work_hi_method"] = "google" if row["work_hi"] else ""
        if key and not row["work_hi"]:
            todo.append(row)
    # Open tenders first, soonest closing first.
    todo.sort(key=lambda r: (r.get("status") == "Closed", parse_dt(r.get("bid_end")) or datetime.max))
    start, done, errors, i = time.monotonic(), 0, 0, 0
    while i < len(todo) and time.monotonic() - start < TRANSLATE_BUDGET_SECONDS and errors < 3:
        batch, size = [], 0
        while i < len(todo) and len(batch) < 50 and size + len(todo[i]["work_en"]) < 4000:
            batch.append(todo[i]); size += len(todo[i]["work_en"]) + 1; i += 1
        if not batch:
            batch.append(todo[i]); i += 1
        try:
            hindi = google_hindi_batch([clean(r["work_en"]) for r in batch])
            errors = 0
        except Exception as exc:
            errors += 1
            if len(TRANSLATE_DIAG["errors"]) < 5:
                TRANSLATE_DIAG["errors"].append(f"{type(exc).__name__}: {exc}"[:160])
            time.sleep(2)
            continue
        for row, hi in zip(batch, hindi):
            if hi:
                row["work_hi"], row["work_hi_method"] = hi, "google"
                done += 1
        time.sleep(0.3)
    return {
        "method": "apps_script_cached",
        "translated_this_run": done,
        "have_hindi": sum(1 for row in rows if row.get("work_hi")),
        "remaining": sum(1 for row in rows if row.get("work_en") and not row.get("work_hi")),
        "diagnostics": TRANSLATE_DIAG,
    }


def priority(source, org, hint, old):
    text = f"{org} {hint}".casefold()
    if source == "COAL" and NCL_NAME.casefold() in text:
        return (0, 0)
    if source == "MP" and any(x in text for x in ("singrauli", "waidhan", "baidhan", "486886")):
        return (0, 1)
    if old and not old.get("detail_fetched"):
        # Listed earlier but its detail page (PAC, fees, EMD) was never read: read it first.
        return (0, 3)
    if old:
        bid_end = parse_dt(old.get("bid_end"))
        if bid_end and bid_end > datetime.now():
            return (1, (bid_end - datetime.now()).total_seconds())
        return (2, 10**12)
    return (0, 2)


def strip_bracket_prefix(value):
    """Remove leading "[...]" blocks (e.g. a Tender ID) glued to an organisation name."""
    return clean(re.sub(r"^(?:\s*\[[^\]]*\]\s*)+", "", clean(value)))


def parse_listing_hint(hint):
    """Split a listing row's "[Title] [Ref No][Tender ID] Org||Unit" text.

    The Ref No can be identical to the Tender ID ("[ID][ID]"), so the LAST
    bracketed Tender ID marks the end of the title/ref blocks.
    """
    hint = hint or ""
    matches = list(re.finditer(r"\[\s*(20\d{2}_[A-Za-z0-9]+_\d+_\d+)\s*\]", hint))
    if not matches:
        plain = re.search(r"\b20\d{2}_[A-Za-z0-9]+_\d+_\d+\b", hint)
        return (plain.group(0) if plain else "", "", "", [])
    last = matches[-1]
    tender_id = last.group(1)
    head = hint[:last.start()]
    blocks = [clean(value) for value in re.findall(r"\[([^\]]*)\]", head)]
    nit_ref = blocks[-1] if blocks else ""
    work = blocks[-2] if len(blocks) >= 2 else ""
    tail = strip_bracket_prefix(hint[last.end():])
    chain = [clean(value) for value in tail.split("||") if clean(value)]
    return tender_id, work, nit_ref, chain


def row_from_listing(source, org, detail_url, hint):
    """Create a usable record from an organisation-list row before detail enrichment."""
    id_match = re.search(r"\b20\d{2}_[A-Za-z0-9]+_\d+_\d+\b", hint)
    if not id_match:
        return None
    tender_id, work, nit_ref, chain = parse_listing_hint(hint)
    dates = re.findall(r"\d{1,2}-[A-Za-z]{3}-\d{4}\s+\d{1,2}:\d{2}\s+[AP]M", hint, re.I)
    published = dates[0] if dates else ""
    bid_end = dates[1] if len(dates) > 1 else ""
    organisation = chain[0] if chain else strip_bracket_prefix(org)
    org_unit = " > ".join(chain[1:]) if len(chain) > 1 else organisation
    row = {
        "tender_id": tender_id,
        "source": source,
        "source_name": PORTALS[source]["name"],
        "project": chain[1] if source == "COAL" and len(chain) > 1 else "",
        "district": "",
        "district_city": "",
        "location": "",
        "pincode": "",
        "organisation": organisation,
        "organisation_short": organisation_short(organisation),
        "org_unit": org_unit,
        "work_en": work,
        "work_hi": "",
        "nit_ref": nit_ref,
        "pac": None,
        "tender_fee": None,
        "processing_fee": None,
        "total_fee": None,
        "emd": None,
        "total_payable": None,
        "published_date": published,
        "published_iso": iso_dt(published),
        "bid_end": bid_end,
        "bid_end_iso": iso_dt(bid_end),
        "detail_url": detail_url,
        "detail_fetched": "",
        "corrigendum_count": 0,
        "corrigendum_latest": "",
        "corrigendum_url": "",
        "corrigenda": [],
        "portal_fields": {},
        "listing_row_hint": hint,
    }
    row["district_city"] = (
        coal_project_label(organisation, row["project"])
        if source == "COAL"
        else resolve_mp_district_city(row)
    )
    row["status"] = status_for(row)
    return row


DATE_RE = re.compile(r"\d{1,2}-[A-Za-z]{3}-\d{4}\s+\d{1,2}:\d{2}\s+[AP]M", re.I)


def apply_listing_dates(row, hint, listed=True):
    """The organisation list on the portal shows: start date, closing date, opening date.
    It is what users see, and detail pages sometimes return a wrong date, so the
    closing / opening dates from the list always win. The list has no Published Date;
    it can only be checked (a tender is never published after its start date)."""
    if not row or not hint:
        return row
    dates = [clean(x) for x in DATE_RE.findall(hint)]
    if len(dates) < 2:
        return row
    start, end = parse_dt(dates[0]), parse_dt(dates[1])
    if not start or not end or end < start:
        return row
    pf0 = row.get("portal_fields") if isinstance(row.get("portal_fields"), dict) else {}
    pf_end = parse_dt(pf0.get("Bid Submission End Date"))
    has_date_corrigendum = any("date" in str(c.get("type", "")).lower() for c in (row.get("corrigenda") or []) if isinstance(c, dict))
    extended_after_listing = (
        not listed and has_date_corrigendum and pf_end and pf_end > end and parse_dt(row.get("bid_end")) == pf_end
    )
    if extended_after_listing:
        # A tender that already left the portal list keeps a genuine corrigendum extension.
        end_text = clean(row.get("bid_end"))
    else:
        end_text = dates[1]
        row["bid_end"], row["bid_end_iso"] = dates[1], iso_dt(dates[1])
        row.pop("pending_backward_bid_end", None)
    published = parse_dt(row.get("published_date"))
    if published is None or published > start:
        row["published_date"], row["published_iso"] = dates[0], iso_dt(dates[0])
    pf = row.get("portal_fields")
    if isinstance(pf, dict) and pf:
        pf["Bid Submission End Date"] = end_text
        if "Document Download / Sale End Date" in pf:
            pf["Document Download / Sale End Date"] = end_text
        if len(dates) > 2 and parse_dt(dates[2]):
            pf["Bid Opening Date"] = dates[2]
        pf["Published Date"] = row.get("published_date") or pf.get("Published Date", "")
    row["status"] = status_for(row)
    return row


def merge_listing(old_row, listing_row):
    if not old_row:
        return listing_row
    # Listing rows are authoritative for availability and dates, but must not
    # erase richer fee, authority, location, Hindi or corrigendum detail.
    update_keys = (
        "tender_id",
        "source",
        "source_name",
        "organisation",
        "organisation_short",
        "work_en",
        "nit_ref",
        "published_date",
        "published_iso",
        "bid_end",
        "bid_end_iso",
        "detail_url",
        "listing_row_hint",
    )
    update = {key: listing_row.get(key) for key in update_keys}
    if clean(update.get("work_en")) == clean(update.get("nit_ref")) and clean(old_row.get("work_en")):
        # The listing title is only the NIT number here; keep the detail page's Work Description.
        update.pop("work_en", None)
    if not clean(old_row.get("org_unit")):
        update["org_unit"] = listing_row.get("org_unit")
    if not clean(old_row.get("project")):
        update["project"] = listing_row.get("project")
    return merge_keep_good(old_row, update)


def apply_manual_detail(row, detail, captured_at=""):
    """Fill a manual-capture row from the label/value pairs the extension read on the tender's
    View page (same labels as the old portal detail page)."""
    fields = {clean(k): clean(v) for k, v in ((detail or {}).get("fields") or {}).items() if clean(k)}
    if not fields:
        return row

    def pv(*labels):
        for label in labels:
            if label in fields and fields[label]:
                return fields[label]
        for label in labels:
            for key, value in fields.items():
                if label.casefold() in key.casefold() and value:
                    return value
        return ""

    location = pv("Location")
    if location:
        row["location"] = location
    if pv("Pincode", "Pin Code"):
        row["pincode"] = pv("Pincode", "Pin Code")
    work = pv("Work Description", "Tender Title", "Title")
    if work:
        row["work_en"] = work
    ref = pv("Tender Reference Number")
    if ref:
        row["nit_ref"] = ref
    for key, labels in (("emd", ("EMD Amount in ₹", "EMD Amount")),
                        ("pac", ("Tender Value in ₹", "Tender Value")),
                        ("tender_fee", ("Tender Fee in ₹", "Tender Fee")),
                        ("processing_fee", ("Processing Fee in ₹", "Processing Fee"))):
        value = money_num(pv(*labels))
        if value is not None:
            row[key] = value
            if key == "processing_fee":
                row.pop("processing_fee_est", None)
    if row.get("tender_fee") is not None or row.get("processing_fee") is not None:
        row["total_fee"] = (row.get("tender_fee") or 0) + (row.get("processing_fee") or 0)
    if row.get("total_fee") is not None or row.get("emd") is not None:
        row["total_payable"] = (row.get("total_fee") or 0) + (row.get("emd") or 0)
    bid_end = pv("Bid Submission End Date")
    opening = pv("Bid Opening Date")
    # Bid opening before submission end is impossible: the page was mixed with another tender's
    # dates (several detail pages loaded at once in one login). Keep the earlier dates then.
    mixed = parse_dt(bid_end) and parse_dt(opening) and parse_dt(opening) < parse_dt(bid_end)
    if mixed:
        row["dates_doubtful"] = True
    else:
        row.pop("dates_doubtful", None)
        if parse_dt(bid_end):
            row["bid_end"], row["bid_end_iso"] = bid_end, iso_dt(bid_end)
        if parse_dt(opening):
            row["bid_opening"] = opening
    published = pv("Publish Date", "Published Date", "e-Published Date") or pv("Document Download / Sale Start Date")
    if parse_dt(published):
        row["published_date"], row["published_iso"] = published, iso_dt(published)
    corr = []
    for cells in (detail or {}).get("corr") or []:
        cells = [clean(c) for c in cells if clean(c)]
        if cells:
            corr.append({"title": cells[0], "type": cells[1] if len(cells) > 1 else "",
                         "date": next((c for c in cells if parse_dt(c)), ""), "url": ""})
    row["corrigenda"] = corr
    row["corrigendum_count"] = len(corr)
    row["corrigendum_latest"] = (corr[-1]["title"] + (f" ({corr[-1]['type']})" if corr[-1].get("type") else "")) if corr else ""
    row["portal_fields"] = fields
    row["detail_fetched"] = captured_at or datetime.now(timezone.utc).isoformat()
    return row


MANUAL_DIR = os.path.join(os.path.dirname(DATA_PATH) or ".", "manual")


def rows_from_manual(source, old_by_id, status):
    """New-style portals (list only after a captcha): use the list the owner captured with the
    RSP Tender Capture extension (data/manual/<SOURCE>.json). Coal India = NCL only.
    Returns None when there is no usable capture."""
    try:
        with open(os.path.join(MANUAL_DIR, f"{source}.json"), encoding="utf-8") as fh:
            cap = json.load(fh)
    except Exception:
        return None
    items = [r for r in cap.get("rows") or [] if r.get("tender_id")]
    if not items:
        return None
    rows = []
    client = PortalClient(source) if any(i.get("html") for i in items) else None
    for item in items:
        if item.get("html"):
            # Detail page HTML fetched by the extension inside a logged-in portal session:
            # same page format as the old public detail page, so parse it the usual way.
            html = item["html"]
            client.soup = lambda url, read_timeout=None, _h=html: BeautifulSoup(_h, "html.parser")
            try:
                row = client.parse_detail(item.get("chain") or PORTALS[source]["name"], "", "")
            except Exception as exc:
                print(f"  {item.get('tender_id')}: detail parse failed: {exc}")
                row = None
            if row and row.get("tender_id"):
                row["detail_fetched"] = cap.get("captured_at") or row.get("detail_fetched")
                rows.append(merge_keep_good(old_by_id.get(row["tender_id"]), row))
                continue
        if item.get("fields") and not item.get("closing"):
            # Login-mode capture: details read in the browser as label/value pairs.
            f = item["fields"]
            g = lambda *ks: next((str(f[k]) for k in ks if f.get(k)), "")
            hint = (f"{g('Published Date')} {g('Bid Submission End Date')} "
                    f"[{g('Title', 'Work Description', 'Tender Title')}][{g('Tender Reference Number')}][{item['tender_id']}] "
                    f"{g('Organisation Chain')}")
            row = row_from_listing(source, g("Organisation Chain"), "", hint)
            if row:
                apply_manual_detail(row, {"fields": f, "corr": item.get("corr") or []}, cap.get("captured_at", ""))
                old = old_by_id.get(row["tender_id"])
                if row.get("dates_doubtful") and old:   # mixed page: keep the dates we had
                    if old.get("date_extended_from"):
                        # the last "extension" came from a mixed page too (01/01/2027): undo it
                        row["bid_end"] = old["date_extended_from"]
                        row["bid_end_iso"] = iso_dt(old["date_extended_from"])
                        for k in ("date_extended_from", "date_extended_at", "is_extended"):
                            row[k] = None
                        old = {**old, "bid_end": row["bid_end"], "bid_end_iso": row["bid_end_iso"],
                               "date_extended_from": None, "date_extended_at": None, "is_extended": False}
                    else:
                        row["bid_end"], row["bid_end_iso"] = old.get("bid_end"), old.get("bid_end_iso")
                    row["bid_opening"] = None
                if source == "MP":
                    row["district"] = district_from_hints(" ".join(str(row.get(k) or "") for k in (
                        "location", "organisation", "org_unit", "work_en", "nit_ref")) + " " + g("Bid Opening Place"))
                    row["district_city"] = resolve_mp_district_city(row)
                row["status"] = status_for(row)
                merged = merge_keep_good(old if row.get("dates_doubtful") else old_by_id.get(row["tender_id"]), row)
                if not row.get("dates_doubtful") and parse_dt(row.get("bid_end")):
                    # the portal's own detail page is the truth, even when the date is earlier than
                    # what we had (undoes a wrong "extension" taken from a mixed page)
                    merged["bid_end"], merged["bid_end_iso"] = row["bid_end"], row.get("bid_end_iso")
                    was = parse_dt(merged.get("date_extended_from"))
                    if was and parse_dt(row["bid_end"]) <= was:
                        merged["is_extended"], merged["date_extended_from"], merged["date_extended_at"] = False, None, None
                    if row.get("bid_opening"):
                        merged["bid_opening"] = row["bid_opening"]
                    merged["status"] = status_for(merged)
                rows.append(merged)
            continue
        if item.get("listonly"):
            old = old_by_id.get(item["tender_id"])
            if old:
                rows.append(merge_keep_good(old, {}))
            continue
        hint = " ".join(str(item.get(k) or "") for k in ("published", "closing", "title", "chain"))
        row = row_from_listing(source, item.get("chain", ""), "", hint)
        if not row:
            continue
        try:
            row["pac"] = float(re.sub(r"[^\d.]", "", str(item.get("value") or ""))) or None
        except ValueError:
            pass
        if item.get("opening"):
            row["bid_opening"] = item["opening"]
        old = old_by_id.get(row["tender_id"])
        if item.get("detail"):
            apply_manual_detail(row, item["detail"], cap.get("captured_at", ""))
        elif old:  # the list has no corrigendum info: keep what we already know
            row.pop("corrigendum_count", None)
            if not old.get("corrigendum_count") and old.get("corrigenda"):
                row["corrigendum_count"] = len(old["corrigenda"])
        rows.append(merge_keep_good(old_by_id.get(row["tender_id"]), row))
    have = {r["tender_id"] for r in rows}
    for r in rows:   # in the portal's live list again: not cancelled
        r.pop("cancelled", None)
        r.pop("cancelled_at", None)
    old_active = sum(1 for r in old_by_id.values() if r.get("source") == source
                     and not r.get("cancelled") and status_for(r) != "Closed")
    # Tenders this login has already bid on are not in "Search Active Tenders" any more (they
    # move to the bid list): they are still live for everyone else.
    bid_ids = set(cap.get("bids") or [])
    for tid in bid_ids - have:
        old = old_by_id.get(tid)
        if old and old.get("source") == source:
            r = merge_keep_good(old, {})
            r.pop("cancelled", None)
            r.pop("cancelled_at", None)
            rows.append(r)
            have.add(tid)
    if cap.get("complete") and cap.get("mode") == "login" and cap.get("bids_ok") and len(items) >= 0.8 * old_active:
        # Full login list: a tender whose last date has not passed but which is no longer in the
        # portal's live list was cancelled / withdrawn. Keep it (hidden) for 30 days, so a later
        # re-tender can be linked to it.
        now_iso = datetime.now(timezone.utc).isoformat()
        month_ago = datetime.now() - timedelta(days=30)
        for r in old_by_id.values():
            if r.get("source") != source or r.get("tender_id") in have:
                continue
            end = parse_dt(r.get("bid_end"))
            if not r.get("cancelled") and end and end > datetime.now():
                r = merge_keep_good(r, {})
                r["cancelled"] = True
                r["cancelled_at"] = now_iso
                rows.append(r)
            elif end and end > month_ago:
                rows.append(merge_keep_good(r, {}))
        cancelled_now = sum(1 for r in rows if r.get("cancelled_at") == now_iso)
        print(f"{source}: {cancelled_now} tenders left the live list before their last date (cancelled)")
        keep_old = None
    elif source == "COAL" and cap.get("only") == "NCL":
        # website shows NCL only for Coal India; a partial capture keeps the NCL tenders it missed
        keep_old = lambda r: (not cap.get("complete")) and r.get("organisation_short") == "NCL"
    elif cap.get("complete") and len(items) >= 0.9 * sum(1 for r in old_by_id.values() if r.get("source") == source):
        keep_old = lambda r: False          # full list captured: anything missing is no longer live
    else:
        keep_old = lambda r: True
    if keep_old:
        rows += [merge_keep_good(r, {}) for r in old_by_id.values()
                 if r.get("source") == source and r.get("tender_id") not in have and keep_old(r)]
    status.update({
        "mode": "manual_capture",
        "manual_captured_at": cap.get("captured_at"),
        "organisations_total": len({r.get("organisation") for r in rows}) or 1,
        "organisations_scanned": len({r.get("organisation") for r in rows}) or 1,
        "links_found": len(items),
        "listing_records": len(items),
        "complete": True,
        "finished_at": datetime.now(timezone.utc).isoformat(),
    })
    print(f"{source}: using manual capture from {cap.get('captured_at')} ({len(items)} tenders)")
    return rows


def scan_portal(source, old_by_id):
    client = PortalClient(source)
    start = time.monotonic()
    status = {
        "source": source,
        "source_name": PORTALS[source]["name"],
        "started_at": datetime.now(timezone.utc).isoformat(),
        "complete": False,
        "organisations_total": 0,
        "organisations_scanned": 0,
        "links_found": 0,
        "listing_records": 0,
        "details_fetched": 0,
        "kept_from_cache": 0,
        "errors": [],
    }
    found = {}
    try:
        orgs = client.organisation_links()
        if not orgs:
            manual = rows_from_manual(source, old_by_id, status)
            if manual is not None:
                return manual, status
        if not orgs and any(row.get("source") == source for row in old_by_id.values()):
            # Maintenance / error page: no organisation table at all. Never wipe the list.
            raise RuntimeError("portal returned no organisation list (maintenance?) - kept previous tenders")
        status["organisations_total"] = len(orgs)
        status["organisation_names"] = sorted({clean(name) for name, _ in orgs if clean(name)}, key=str.casefold)
    except Exception as exc:
        manual = rows_from_manual(source, old_by_id, status)
        if manual is not None:   # portal blocked / changed: use the owner's latest capture
            status["portal_error"] = f"organisation index failed: {exc}"[:300]
            return manual, status
        status["errors"].append(f"organisation index failed: {exc}")
        cached = [
            merge_keep_good(row, {})
            for row in old_by_id.values()
            if row.get("source") == source and row.get("tender_id")
        ]
        status["kept_from_cache"] = len(cached)
        status["finished_at"] = datetime.now(timezone.utc).isoformat()
        return cached, status

    links = []
    for org, org_url in orgs:
        if time.monotonic() - start > PORTAL_BUDGET_SECONDS:
            status["errors"].append("portal time budget reached while reading organisation list")
            break
        try:
            status["organisations_scanned"] += 1
            for detail_url, hint in client.tender_links_from_org(org, org_url):
                links.append((org, detail_url, hint))
        except Exception as exc:
            status["errors"].append(f"{org}: {exc}")

    seen = set()
    uniq = []
    for org, detail_url, hint in links:
        if detail_url not in seen:
            seen.add(detail_url)
            tid_match = re.search(r"\b20\d{2}_[A-Za-z0-9]+_\d+_\d+\b", hint)
            old = old_by_id.get(tid_match.group(0)) if tid_match else None
            uniq.append((org, detail_url, hint, old))
    status["links_found"] = len(uniq)
    old_count = sum(1 for row in old_by_id.values() if row.get("source") == source)
    if not uniq:
        manual = rows_from_manual(source, old_by_id, status)
        if manual is not None:
            return manual, status
    if not uniq and old_count:
        # Every organisation page came back empty (portal maintenance). Keep the old list.
        status["errors"].append("portal returned no tenders (maintenance?) - kept previous tenders")
        cached = [merge_keep_good(row, {}) for row in old_by_id.values()
                  if row.get("source") == source and row.get("tender_id")]
        status["kept_from_cache"] = len(cached)
        status["finished_at"] = datetime.now(timezone.utc).isoformat()
        return cached, status
    uniq.sort(key=lambda item: priority(source, item[0], item[2], item[3]))

    for org, detail_url, hint, old in uniq:
        listing_row = row_from_listing(source, org, detail_url, hint)
        if listing_row:
            found[listing_row["tender_id"]] = merge_listing(old, listing_row)
            status["listing_records"] += 1

    for org, detail_url, hint, old in uniq:
        if time.monotonic() - start > PORTAL_BUDGET_SECONDS:
            status["errors"].append("portal time budget reached while reading tender details")
            break
        if status["details_fetched"] >= MAX_DETAIL_FETCH_PER_PORTAL:
            continue
        tid_hint_match = re.search(r"\b20\d{2}_[A-Za-z0-9]+_\d+_\d+\b", hint)
        tid_hint = tid_hint_match.group(0) if tid_hint_match else ""
        old = old_by_id.get(tid_hint) if tid_hint else old
        if old and not should_refresh(old):
            found[old["tender_id"]] = merge_keep_good(old, {})
            status["kept_from_cache"] += 1
            continue
        try:
            row = client.parse_detail(org, detail_url, hint)
            status["details_fetched"] += 1
            if row:
                found[row["tender_id"]] = merge_keep_good(found.get(row["tender_id"]), row)
        except Exception as exc:
            status["errors"].append(f"detail failed {detail_url}: {exc}")
            if old and old.get("tender_id"):
                found[old["tender_id"]] = merge_keep_good(old, {})

    for old in old_by_id.values():
        if old.get("source") == source and old.get("tender_id") not in found:
            if status["errors"] or status["details_fetched"] >= MAX_DETAIL_FETCH_PER_PORTAL:
                found[old["tender_id"]] = merge_keep_good(old, {})
                status["kept_from_cache"] += 1

    # Every row (also tenders that already left the portal list) keeps the list's dates.
    listed_ids = set()
    for _org, _url, _hint, _old in uniq:
        _m = re.search(r"\b20\d{2}_[A-Za-z0-9]+_\d+_\d+\b", _hint)
        if _m:
            listed_ids.add(_m.group(0))
    for tid, row in found.items():
        apply_listing_dates(row, row.get("listing_row_hint", ""), listed=tid in listed_ids)

    # The organisation lists are the portal's live tender list. When every list was read
    # without error, a tender missing from them for two runs in a row was withdrawn,
    # cancelled or closed on the portal, so it is removed instead of staying "active".
    list_errors = [e for e in status["errors"] if not e.startswith(("portal time budget reached while reading tender details", "detail failed"))]
    if status["organisations_total"] and status["organisations_scanned"] == status["organisations_total"] and not list_errors:
        status["removed_from_portal"] = 0
        for tid in list(found):
            row = found[tid]
            if tid in listed_ids:
                row.pop("missing_runs", None)
                continue
            row["missing_runs"] = int(row.get("missing_runs") or 0) + 1
            if row["missing_runs"] >= 2:
                del found[tid]
                status["removed_from_portal"] += 1

    status["complete"] = (
        not status["errors"]
        and status["organisations_scanned"] == status["organisations_total"]
        and status["details_fetched"] < MAX_DETAIL_FETCH_PER_PORTAL
    )
    status["finished_at"] = datetime.now(timezone.utc).isoformat()
    return list(found.values()), status


RETENDER_RE = re.compile(
    r"re[\s\-]*e?[\s\-]*tender|re[\s\-]*invit|\b(?:2nd|3rd|4th|5th|second|third|fourth|fifth)\s+(?:call|attempt|invitation)"
    r"|पुनः\s*निविदा|पुनर्निविदा|पुनः\s*टेंडर", re.I)


def estimate_processing_fee(pac):
    """MP Tenders portal charge: 0.01% of the tender value (rounded to the rupee), at least ₹250 and
    at most ₹1,300, plus 18% GST. Matches the portal exactly for 4294 of 4404 tenders checked
    (20/12/2026); some departments cap it at ₹1,000 (₹1,180 with GST)."""
    if not pac or pac <= 0:
        return None
    return float(round(min(max(round(pac * 0.0001), 250), 1300) * 1.18))


def fill_processing_fee(rows):
    """The login detail page does not show the portal processing fee, so most MP tenders had none and
    "Tender Fees + Portal Charges" showed the tender fee alone. Fill an estimate, marked with
    processing_fee_est (shown with ≈), until the portal's own figure is captured."""
    for r in rows:
        if r.get("source") != "MP":
            continue
        if r.get("processing_fee") is None or r.get("processing_fee_est"):
            est = estimate_processing_fee(r.get("pac"))
            if est is None:
                if r.pop("processing_fee_est", None):
                    r["processing_fee"] = None
            else:
                r["processing_fee"], r["processing_fee_est"] = est, True
        if r.get("tender_fee") is not None or r.get("processing_fee") is not None:
            r["total_fee"] = (r.get("tender_fee") or 0) + (r.get("processing_fee") or 0)
            r["total_payable"] = r["total_fee"] + (r.get("emd") or 0)


def fix_published(rows):
    """The login list gives no published date and its detail page calls it "Publish Date", so it was
    filled with the last date. Use the portal's Publish Date, else Document Download / Sale Start
    Date (set when the tender is published)."""
    for r in rows:
        pf = r.get("portal_fields") if isinstance(r.get("portal_fields"), dict) else {}
        pub = next((pf[k] for k in ("Publish Date", "Published Date", "e-Published Date") if parse_dt(pf.get(k))), "")
        if not pub and (not r.get("published_date") or r.get("published_date") == r.get("bid_end")):
            pub = pf.get("Document Download / Sale Start Date") if parse_dt(pf.get("Document Download / Sale Start Date")) else ""
        if pub and pub != r.get("published_date"):
            r["published_date"], r["published_iso"] = pub, iso_dt(pub)


def link_retenders(rows):
    """Mark re-tenders: the portal text says so (Re-tender / 2nd call / पुनः निविदा), or the same office
    published the same work again after the earlier tender was cancelled or closed. The earlier
    tender ID is kept in retender_of (shown on the website and in Telegram alerts)."""
    norm_work = lambda r: re.sub(r"[^a-z0-9]+", " ", str(r.get("work_en") or "").lower()).strip()
    groups = {}
    for r in rows:
        groups.setdefault((r.get("source"), r.get("org_unit") or r.get("organisation")), []).append(r)
    for group in groups.values():
        earlier = [r for r in group if r.get("cancelled") or not r.get("is_active")]
        for r in group:
            if not r.get("is_active"):
                continue
            text = " ".join(str(r.get(k) or "") for k in ("work_en", "title", "nit_ref", "work_description"))
            r["is_retender"] = bool(RETENDER_RE.search(text)) or bool(r.get("retender_of"))
            if r.get("retender_of"):
                continue
            w = norm_work(r)
            if len(w) < 35:   # short names like "Medicine Purchase" repeat for unrelated tenders
                continue
            base = r["tender_id"].rsplit("_", 1)[0]
            pub = parse_dt(r.get("published_date"))
            best = None
            for e in earlier:
                if e["tender_id"].rsplit("_", 1)[0] == base or e["tender_id"] > r["tender_id"] or norm_work(e) != w:
                    continue
                e_end = parse_dt(e.get("bid_end"))
                if pub and e_end and not (pub - timedelta(days=60) <= e_end <= pub + timedelta(days=30)) and not e.get("cancelled"):
                    continue
                if best is None or e["tender_id"] > best["tender_id"]:
                    best = e
            if best:
                r["retender_of"] = best["tender_id"]
                r["is_retender"] = True
        for r in group:
            if not r.get("is_retender"):
                r.pop("is_retender", None)


def enrich_counts(rows, old_by_id):
    today = datetime.now().date()
    for row in rows:
        row["status"] = status_for(row)
        row["is_active"] = row["status"] != "Closed"
        pub_dt = parse_dt(row.get("published_date"))
        row["is_today"] = bool(pub_dt and pub_dt.date() == today)
        bid_end = parse_dt(row.get("bid_end"))
        row["is_closing_soon"] = bool(bid_end and bid_end > datetime.now() and (bid_end - datetime.now()).total_seconds() <= 3 * 86400)
        old = old_by_id.get(row.get("tender_id", ""))
        tracked = ("bid_end", "pac", "tender_fee", "processing_fee", "total_fee", "emd", "work_en", "location", "corrigendum_count")
        row["is_new"] = old is None
        row["is_changed"] = bool(old and any(str(old.get(k, "")) != str(row.get(k, "")) for k in tracked))
        # Date extension (e.g. after portal maintenance): remember the old last date for 48 hours,
        # so the website can show "date extended" and the New/Changed filter picks it up.
        old_end = parse_dt(old.get("bid_end")) if old else None
        if old_end and bid_end and bid_end > old_end:
            row["date_extended_from"] = old.get("bid_end")
            row["date_extended_at"] = datetime.now(timezone.utc).isoformat()
        elif old and old.get("date_extended_at") and not row.get("date_extended_at"):
            row["date_extended_from"] = old.get("date_extended_from")
            row["date_extended_at"] = old.get("date_extended_at")
        try:
            ext_at = datetime.fromisoformat(str(row.get("date_extended_at") or ""))
            row["is_extended"] = (datetime.now(timezone.utc) - ext_at).total_seconds() <= 48 * 3600
        except ValueError:
            row["is_extended"] = False
        if row["is_extended"]:
            row["is_changed"] = True
        else:
            row.pop("date_extended_from", None)
            row.pop("date_extended_at", None)
        row["district_city"] = (
            coal_project_label(row.get("organisation"), row.get("project"))
            if row.get("source") == "COAL"
            else resolve_mp_district_city(row)
        )
    fix_published(rows)
    for r in rows:   # dates from a mixed page, or a date back at its old value, are not an extension
        was = parse_dt(r.get("date_extended_from"))
        if r.get("dates_doubtful") or (was and parse_dt(r.get("bid_end")) and parse_dt(r.get("bid_end")) <= was):
            r["is_extended"], r["date_extended_from"], r["date_extended_at"] = False, None, None
    fill_processing_fee(rows)
    link_retenders(rows)
    counts = {}
    for source in PORTALS:
        subset = [r for r in rows if r.get("source") == source]
        counts[source] = {
            "total": len(subset),
            "active": sum(1 for r in subset if r.get("is_active")),
            "today": sum(1 for r in subset if r.get("is_today")),
            "closing_soon": sum(1 for r in subset if r.get("is_closing_soon")),
            "new_changed": sum(1 for r in subset if r.get("is_new") or r.get("is_changed")),
            "corrigendum": sum(1 for r in subset if int(r.get("corrigendum_count") or 0) > 0),
            "extended": sum(1 for r in subset if r.get("is_extended")),
            "cancelled": sum(1 for r in subset if r.get("cancelled")),
            "retender": sum(1 for r in subset if r.get("is_retender")),
        }
    return counts


def repair_organisation_names(rows):
    known_units = {
        "directorate sports and youth welfare": "DIRECTOR SPORTS AND YOUTH WELFARE",
    }
    for row in rows:
        hint = row.get("listing_row_hint") or ""
        if (
            clean(row.get("organisation")).startswith("[")
            or not clean(row.get("work_en"))
            or clean(row.get("work_en")) == clean(row.get("nit_ref"))
        ):
            _, work, nit_ref, chain = parse_listing_hint(hint)
            if chain and clean(row.get("organisation")).startswith("["):
                row["organisation"] = chain[0]
            if work and not clean(row.get("work_en")):
                row["work_en"] = work
            if work and nit_ref and clean(row.get("nit_ref")) == work and nit_ref != work:
                row["nit_ref"] = nit_ref
        fields = row.get("portal_fields") if isinstance(row.get("portal_fields"), dict) else {}
        description = clean(fields.get("Work Description"))
        if description and clean(row.get("work_en")) == clean(row.get("nit_ref")) and description != clean(row.get("nit_ref")):
            row["work_en"] = description
            row["work_hi"] = ""
        if row.get("pac") == 0:
            row["pac"] = None
        for key in ("organisation", "org_unit"):
            if clean(row.get(key)).startswith("["):
                row[key] = strip_bracket_prefix(row.get(key))
        if clean(row.get("organisation_short")).startswith("[") or not clean(row.get("organisation_short")):
            row["organisation_short"] = organisation_short(row.get("organisation"))
        organisation = clean(row.get("organisation"))
        if not organisation:
            organisation = clean(row.get("source_name")) or ("Coal India" if row.get("source") == "COAL" else "MP Tenders")
            row["organisation"] = organisation
            row["organisation_short"] = organisation_short(organisation)
        if clean(row.get("org_unit")):
            continue
        fields = row.get("portal_fields") if isinstance(row.get("portal_fields"), dict) else {}
        authority = clean(fields.get("Tender Inviting Authority Name") or fields.get("Inviting Authority Name") or fields.get("Name"))
        if authority.casefold() in {"name", "nil", "na", "n/a"}:
            authority = ""
        fallback = (
            authority
            or known_units.get(organisation.casefold(), "")
            or clean(row.get("location"))
            or clean(row.get("project"))
            or organisation
        )
        if fallback:
            row["org_unit"] = fallback


# Only these detail-page fields are used by the website, the alerts or this scraper.
# The portal page has hundreds of other label/value pairs (fee tables, bank lists,
# footer text); keeping them made data/tenders.json several times bigger and slower.
PORTAL_FIELDS_KEEP = {
    "Organisation Chain", "Tender Reference Number", "Tender ID", "Tender Type", "Form of contract",
    "Tender Category", "Product Category", "Sub category", "Sub Category", "Contract Type", "Publish Date",
    "Tender Value in ₹", "Location", "Pincode", "Bid Opening Place", "Period Of Work(Days)",
    "Work Description", "Title", "Pre Bid Meeting Place", "Pre Bid Meeting Date",
    "Published Date", "Bid Opening Date", "Document Download / Sale Start Date",
    "Document Download / Sale End Date", "Clarification Start Date", "Clarification End Date",
    "Bid Submission Start Date", "Bid Submission End Date", "Name", "Address",
    "Inviting Authority Name", "Tender Inviting Authority Name",
    "EMD Amount in ₹", "Tender Fee in ₹", "Processing Fee in ₹",
}


def slim_portal_fields(rows):
    for row in rows:
        fields = row.get("portal_fields")
        if isinstance(fields, dict):
            row["portal_fields"] = {k: v for k, v in fields.items() if k in PORTAL_FIELDS_KEEP}


PORTAL_LABEL = {"MP": ("MP Tenders", "mptenders.gov.in"), "COAL": ("Coal India", "coalindiatenders.nic.in")}
IST_TZ = timezone(timedelta(hours=5, minutes=30))


def ist_text(iso):
    try:
        d = datetime.fromisoformat(str(iso))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.astimezone(IST_TZ).strftime("%d/%m/%Y %I:%M %p")
    except Exception:
        return ""


def send_telegram(text):
    """Plain text message to @TenderAlert (or TELEGRAM_CHAT_IDS). Never fails the run."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        print("telegram: no token, message not sent")
        return
    chats = [c.strip() for c in (os.environ.get("TELEGRAM_CHAT_IDS", "").strip() or "@TenderAlert").split(",") if c.strip()]
    import urllib.parse
    import urllib.request
    for chat in chats:
        try:
            data = urllib.parse.urlencode({"chat_id": chat, "text": text, "disable_web_page_preview": "true"}).encode()
            urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=30).read()
            print(f"telegram: sent to {chat}")
        except Exception as exc:
            print(f"telegram: failed for {chat}: {exc}")



def alert_updates(rows, old_by_id):
    """After every refresh: post new tenders and extended last dates (Singrauli MP + NCL, the
    same tenders as the channel's daily PDFs) to Telegram, and tell the workflow to refresh
    the pdf.html PDFs. Returns True when something changed for those tenders."""
    def watched(r):
        if r.get("source") == "COAL":
            return r.get("organisation_short") == "NCL"
        return "singrauli" in f"{r.get('district', '')} {r.get('district_city', '')}".lower()

    def money(v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return ""
        return "₹" + f"{v:,.0f}" if v else ""

    old_sources = {o.get("source") for o in old_by_id.values()}
    new, extended, cancelled, changed = [], [], [], False
    for r in rows:
        if not watched(r) or r.get("source") not in old_sources:
            continue   # no earlier list for this portal: everything would look "new"
        old = old_by_id.get(r.get("tender_id", ""))
        if r.get("cancelled"):
            if old and not old.get("cancelled"):
                changed = True
                cancelled.append(r)
            continue
        if old is None:
            changed = True
            if r.get("is_active"):
                new.append(r)
            continue
        if r.get("is_changed") and any(str(old.get(k, "")) != str(r.get(k, "")) for k in
                                       ("bid_end", "pac", "tender_fee", "processing_fee", "emd", "corrigendum_count")):
            changed = True
        o_end, n_end = parse_dt(old.get("bid_end")), parse_dt(r.get("bid_end"))
        corr_up = int(r.get("corrigendum_count") or 0) > int(old.get("corrigendum_count") or 0)
        if o_end and n_end and n_end > o_end and r.get("is_active") and corr_up:
            extended.append((r, old.get("bid_end")))   # only with a new corrigendum on the portal
    # Never post the same alert twice (a run whose data commit failed is repeated by the next run).
    state_path = os.path.join(os.path.dirname(DATA_PATH) or ".", "alert_state.json")
    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        with open(state_path, encoding="utf-8") as fh:
            sent = json.load(fh).get("sent") or {}
    except FileNotFoundError:
        # First run with this file (18/12/2026: that day's alerts were already posted once):
        # remember every current tender, post nothing.
        sent = {}
        for r in rows:
            if watched(r):
                sent[f"N|{r.get('tender_id')}"] = now_iso
                sent[f"E|{r.get('tender_id')}|{r.get('bid_end')}"] = now_iso
    except Exception:
        sent = {}
    cutoff = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
    sent = {k: v for k, v in sent.items() if v >= cutoff}
    new = [r for r in new if f"N|{r.get('tender_id')}" not in sent]
    extended = [(r, was) for r, was in extended if f"E|{r.get('tender_id')}|{r.get('bid_end')}" not in sent]
    cancelled = [r for r in cancelled if f"C|{r.get('tender_id')}" not in sent]
    for r in cancelled:
        sent[f"C|{r.get('tender_id')}"] = now_iso
    for r in new:
        sent[f"N|{r.get('tender_id')}"] = now_iso
    for r, _ in extended:
        sent[f"E|{r.get('tender_id')}|{r.get('bid_end')}"] = now_iso
    with open(state_path, "w", encoding="utf-8") as fh:
        json.dump({"sent": sent}, fh, ensure_ascii=False, separators=(",", ":"))
    if not (new or extended or cancelled):
        return changed

    def item(r):
        work = clean(r.get("work_hi") or r.get("work_en") or r.get("title") or "")
        work = work[:110] + ("…" if len(work) > 110 else "")
        org = r.get("organisation_short") or r.get("organisation") or ""
        place = r.get("district_city") or r.get("district") or ""
        extra = " | ".join(x for x in (f"EMD {money(r.get('emd'))}" if money(r.get("emd")) else "",
                                        f"लागत {money(r.get('pac'))}" if money(r.get("pac")) else "") if x)
        return f"• {work}\n  {org}{' – ' + place if place else ''}\n  ID: {r.get('tender_id')}" + (f"\n  {extra}" if extra else "")

    LIMIT = 25
    parts = []
    if new:
        lines = [f"🆕 नए टेंडर / New Tenders: {len(new)}"]
        for r in sorted(new, key=lambda x: parse_dt(x.get("bid_end")) or datetime.max)[:LIMIT]:
            rt = ""
            if r.get("is_retender"):
                rt = "\n  🔁 पुनः टेंडर / Re-tender" + (f" (पहले / Earlier ID: {r['retender_of']})" if r.get("retender_of") else "")
            lines.append(item(r) + rt + f"\n  अंतिम तिथि / Last Date: {r.get('bid_end')}")
        if len(new) > LIMIT:
            lines.append(f"…और {len(new) - LIMIT} नए टेंडर वेबसाइट पर")
        parts.append("\n".join(lines))
    if extended:
        lines = [f"📅 तारीख बढ़ी / Date Extended: {len(extended)}"]
        for r, was in sorted(extended, key=lambda x: parse_dt(x[0].get("bid_end")) or datetime.max)[:LIMIT]:
            lines.append(item(r) + f"\n  पहले / Earlier: {was}\n  अब / Now: {r.get('bid_end')}")
        if len(extended) > LIMIT:
            lines.append(f"…और {len(extended) - LIMIT} टेंडर की तारीख बढ़ी – वेबसाइट पर देखें")
        parts.append("\n".join(lines))
    if cancelled:
        lines = [f"❌ रद्द / Cancelled (पोर्टल की लाइव लिस्ट से हटे): {len(cancelled)}"]
        for r in sorted(cancelled, key=lambda x: parse_dt(x.get("bid_end")) or datetime.max)[:LIMIT]:
            lines.append(item(r) + f"\n  अंतिम तिथि थी / Last date was: {r.get('bid_end')}")
        if len(cancelled) > LIMIT:
            lines.append(f"…और {len(cancelled) - LIMIT} टेंडर रद्द")
        parts.append("\n".join(lines))
    head = f"🔔 टेंडर अपडेट (सिंगरौली MP + NCL) – {datetime.now(IST_TZ).strftime('%d/%m/%Y %I:%M %p')}"
    foot = ("🌐 पूरी लिस्ट: https://tenders.rsparvat.com\n📄 PDF: https://tenders.rsparvat.com/pdf.html\n"
            "🏢 https://rsparvat.com\n– रमाशंकर पर्वत (9752318084)")
    blocks = [head] + "\n\n".join(parts).split("\n") + ["", foot]
    msg, out = "", []
    for line in blocks:   # Telegram allows 4096 characters per message
        if len(msg) + len(line) + 1 > 3900:
            out.append(msg)
            msg = ""
        msg += line + "\n"
    out.append(msg)
    for m in out:
        send_telegram(m.strip())
    return True


def track_portal_health(scan_status, prev_status, rows, counts):
    """Mark each portal up/down, keep when it was last OK, and post to Telegram once when a
    portal goes down (after 3 failed runs in a row, ~1.5 h) and once when it comes back."""
    now = datetime.now(timezone.utc).isoformat()
    for source, st in scan_status.items():
        prev = prev_status.get(source) or {}
        ok = bool(st.get("organisations_total")) and bool(st.get("links_found"))
        manual_at = st.get("manual_captured_at") if st.get("mode") == "manual_capture" else None
        if manual_at:   # list came from the extension: fresh only if captured in the last 30 hours
            try:
                ok = (datetime.now(timezone.utc) - datetime.fromisoformat(manual_at.replace("Z", "+00:00"))).total_seconds() < 30 * 3600
            except ValueError:
                ok = False
        st["portal_ok"] = ok
        if ok:
            st["portal_ok_at"] = manual_at or now
            st["down_runs"] = 0
        else:
            st["down_runs"] = int(prev.get("down_runs") or (0 if prev.get("organisations_total") else 1)) + 1
            last = prev.get("portal_ok_at")
            if not last:
                fetched = [str(r.get("detail_fetched") or "") for r in rows if r.get("source") == source]
                last = max(fetched) if fetched else ""
            st["portal_ok_at"] = last
            st["down_since"] = prev.get("down_since") or (now if prev.get("portal_ok") else (last or now))
        st["down_alerted"] = bool(prev.get("down_alerted")) and not ok
        name, host = PORTAL_LABEL.get(source, (source, ""))
        if manual_at:
            # The list comes from the owner's login capture. An old capture only means it has not been
            # refreshed yet – not that the portal is down – so nothing is posted to the channel.
            st["down_alerted"] = False
            continue
        if not ok and st["down_runs"] >= 3 and not prev.get("down_alerted"):
            st["down_alerted"] = True
            send_telegram(
                f"⚠️ {name} पोर्टल ({host}) से अभी टेंडर लिस्ट नहीं मिल रही (मेंटेनेंस / बदलाव चल रहा है)।\n"
                f"वेबसाइट पर {ist_text(st['portal_ok_at']) or 'पिछली'} तक की लिस्ट दिख रही है।\n"
                f"पोर्टल चालू होते ही बढ़ी हुई तारीखें अपने-आप अपडेट होंगी और यहाँ सूचना दी जाएगी।\n\n"
                f"लाइव लिस्ट: https://tenders.rsparvat.com/\n📢 Telegram टेंडर अलर्ट चैनल जॉइन करें: https://t.me/TenderAlert\n🌐 वेबसाइट: https://rsparvat.com/")
        if ok and prev.get("down_alerted"):
            ext = (counts.get(source) or {}).get("extended", 0)
            active = (counts.get(source) or {}).get("active", 0)
            send_telegram(
                f"✅ {name} पोर्टल ({host}) फिर से चालू हो गया।\n"
                f"बंद था: {ist_text(prev.get('down_since')) or '—'} से।\n"
                f"अब तक {ext} टेंडरों की अंतिम तारीख बढ़ी है, कुल {active} टेंडर लाइव हैं "
                f"(बाकी तारीखें अगले अपडेट में आती रहेंगी)।\n\n"
                f"बढ़ी तारीख वाले टेंडर: https://tenders.rsparvat.com/list/\n📢 Telegram टेंडर अलर्ट चैनल जॉइन करें: https://t.me/TenderAlert\n🌐 वेबसाइट: https://rsparvat.com/")


def main():
    os.makedirs(os.path.dirname(DATA_PATH) or ".", exist_ok=True)
    try:
        with open(DATA_PATH, encoding="utf-8") as fh:
            prev_status = json.load(fh).get("scan_status") or {}
    except Exception:
        prev_status = {}
    old_rows = restore_missing_sources(load_old())
    old_by_id = {row.get("tender_id"): row for row in old_rows if row.get("tender_id")}
    rows = []
    scan_status = {}
    for source in ("MP", "COAL"):
        portal_rows, status = scan_portal(source, old_by_id)
        rows.extend(portal_rows)
        scan_status[source] = status

    deduped = {}
    for row in rows:
        if row.get("tender_id"):
            deduped[row["tender_id"]] = row
    rows = sorted(
        deduped.values(),
        key=lambda row: (
            row.get("source", ""),
            parse_dt(row.get("bid_end")) or datetime.max,
            row.get("organisation", ""),
        ),
    )
    repair_organisation_names(rows)
    translation_status = add_hindi_translations(rows, old_rows)
    counts = enrich_counts(rows, old_by_id)
    slim_portal_fields(rows)
    track_portal_health(scan_status, prev_status, rows, counts)
    try:
        refresh_pdf = alert_updates(rows, old_by_id)
    except Exception as exc:   # alerts must never stop the data refresh
        print(f"update alert failed: {exc}")
        refresh_pdf = False
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(f"pdf_refresh={'1' if refresh_pdf else '0'}\n")
    errors = [f"{src}: {err}" for src, st in scan_status.items() for err in st.get("errors", [])]
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "base_version": VERSION,
        "count": len(rows),
        "counts": counts,
        "scan_status": scan_status,
        "translation_status": translation_status,
        "errors": errors,
        "portal_limits": {
            "max_detail_fetch_per_portal": MAX_DETAIL_FETCH_PER_PORTAL,
            "portal_budget_seconds": PORTAL_BUDGET_SECONDS,
            "detail_refresh_hours": DETAIL_REFRESH_HOURS,
            "note": "Organisation scan is full. Detail fetching is bounded for GitHub Actions; cache is preserved and scan_status reports partial runs.",
        },
        "tenders": rows,
    }
    tmp = DATA_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, DATA_PATH)
    print(f"saved {len(rows)} tenders")
    for source, status in scan_status.items():
        print(
            f"{source}: orgs {status['organisations_scanned']}/{status['organisations_total']}, "
            f"links {status['links_found']}, fetched {status['details_fetched']}, complete={status['complete']}"
        )
        for err in status.get("errors", [])[:8]:
            print(f"  warning: {err}")


if __name__ == "__main__":
    main()
