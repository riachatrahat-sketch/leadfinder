"""A deterministic fake internet for end-to-end tests: Outscraper, business
websites, Hunter, ZeroBounce and DNS-over-HTTPS, all behind one fake session.
The real provider classes run unchanged against it."""
from __future__ import annotations

import json
import random
import threading
from urllib.parse import parse_qs, urlparse


class FakeResponse:
    def __init__(self, status_code=200, json_data=None, text="", content_type=None):
        self.status_code = status_code
        self._json = json_data
        self.text = text if json_data is None else json.dumps(json_data)
        self.headers = {"Content-Type": content_type or ("application/json" if json_data is not None else "text/html")}

    def json(self):
        if self._json is None:
            raise ValueError("not json")
        return self._json


class FakeWeb:
    """Simulates ~`places` dental clinics in New York with realistic messiness."""

    def __init__(self, places: int = 180, seed: int = 7):
        rnd = random.Random(seed)
        self.lock = threading.Lock()
        self.calls: dict[str, int] = {}
        self.places: list[dict] = []
        self.sites: dict[str, str] = {}          # domain -> html
        self.hunter: dict[str, list[str]] = {}   # domain -> emails
        self.zb: dict[str, str] = {}             # email -> zerobounce status
        self.nxdomain: set[str] = set()
        boroughs = [("Manhattan", "10001"), ("Brooklyn", "11201"), ("Queens", "11354"), ("Bronx", "10451")]
        for i in range(places):
            borough, zipc = boroughs[i % 4]
            name = f"{rnd.choice(['Bright', 'Gentle', 'Park', 'City', 'Smile', 'Liberty', 'Hudson'])} Dental {i}"
            category, subtypes = "Dentist", "Dentist, Dental clinic"
            domain = f"dental{i}.com"
            site = f"https://www.{domain}/"
            place = {"name": name, "place_id": f"ChIJ{i:04d}", "full_address": f"{100 + i} Main St, {borough}, NY {zipc}",
                     "city": borough, "state": "New York", "postal_code": zipc, "country_code": "US",
                     "phone": f"+1 212-555-{i:04d}", "site": site, "category": category, "subtypes": subtypes,
                     "rating": round(3.5 + (i % 15) / 10, 1), "reviews": 5 + i * 3, "business_status": "OPERATIONAL",
                     "location_link": f"https://maps.google.com/?cid={i}"}
            kind = i % 20
            if kind == 0:
                place["business_status"] = "CLOSED_PERMANENTLY"
            elif kind == 1:
                place.update(name=f"Corner Pharmacy {i}", category="Pharmacy", subtypes="Pharmacy, Drugstore")
            elif kind == 2:
                place["site"] = None                                   # no website
            elif kind == 3:
                place["site"] = f"https://facebook.com/dental{i}"       # social link only
            elif kind == 4:
                place["site"] = f"https://smilechain.com/location-{i}"  # chain: same domain
            elif kind == 5:
                place["email_1"] = f"office@dental{i}.com"              # provider already has an email
            self.places.append(place)

            if kind in (0, 1, 2, 3):
                continue
            d = "smilechain.com" if kind == 4 else domain
            if kind in (6, 7, 8, 9, 10, 11, 12):
                person = f"dr.{name.split()[0].lower()}{i}@{d}"
                self.sites[d] = f'<html><a href="mailto:{person}">Email</a> info@{d}</html>'
                self.zb[person] = ["valid", "valid", "valid", "catch-all", "invalid", "unknown", "valid"][kind - 6]
                self.zb[f"info@{d}"] = "valid"
            elif kind in (13, 14):
                self.sites[d] = "<html>Call us! Contact form only.</html>"
                self.hunter[d] = [f"frontdesk@{d}"] if kind == 13 else []
                self.zb[f"frontdesk@{d}"] = "valid"
            elif kind == 15:
                self.sites[d] = f"<html>billing [at] dental{i} [dot] com</html>"
                self.zb[f"billing@{d}"] = "valid"
                self.nxdomain.add(d) if i % 40 == 15 else None
            elif kind == 4:
                self.sites[d] = '<html><a href="mailto:hello@smilechain.com">x</a></html>'
                self.zb["hello@smilechain.com"] = "valid"
            else:
                self.sites[d] = "<html>No email here</html>"
            self.zb.setdefault(f"office@dental{i}.com", "valid")

    def _count(self, key: str) -> None:
        with self.lock:
            self.calls[key] = self.calls.get(key, 0) + 1

    # ------------------------------------------------------------ session API
    def get(self, url, params=None, headers=None, timeout=None, **kw):
        u = urlparse(url)
        params = dict(params or {})
        params.update({k: v[0] for k, v in parse_qs(u.query).items()})
        host = u.hostname or ""
        if host == "api.app.outscraper.com":
            self._count("outscraper")
            skip, limit = int(params.get("skip", 0)), int(params.get("limit", 20))
            return FakeResponse(json_data={"id": "r1", "status": "Success", "data": [self.places[skip:skip + limit]]})
        if host == "api.hunter.io":
            self._count("hunter")
            emails = [{"value": e, "type": "personal", "confidence": 91} for e in self.hunter.get(params["domain"], [])]
            return FakeResponse(json_data={"data": {"emails": emails}})
        if host == "api.zerobounce.net":
            self._count("zerobounce")
            status = self.zb.get(params["email"], "unknown")
            return FakeResponse(json_data={"status": status, "sub_status": "mailbox_not_found" if status == "invalid" else ""})
        if host == "cloudflare-dns.com":
            self._count("dns")
            name = params["name"]
            if name in self.nxdomain:
                return FakeResponse(json_data={"Status": 3})
            return FakeResponse(json_data={"Status": 0, "Answer": [{"data": f"10 mx.{name}."}]})
        # business websites
        domain = host[4:] if host.startswith("www.") else host
        self._count("website")
        if u.path == "/robots.txt":
            return FakeResponse(404, text="")
        if domain in self.sites and u.path in ("/", ""):
            return FakeResponse(text=self.sites[domain])
        return FakeResponse(404, text="not found")

    def post(self, url, **kw):
        raise AssertionError(f"unexpected POST {url}")
