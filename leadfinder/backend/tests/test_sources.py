import unittest

from leadfinder.domain import SearchQuery
from leadfinder.sources.base import SourceAdapter, SourceError, SourceNotConfigured
from leadfinder.sources.google_maps import ApifyProvider, GoogleMapsAdapter, OutscraperProvider
from leadfinder.sources.npi import NPIAdapter, parse_us_location
from leadfinder.sources.registry import SourceRegistry
from tests.helpers import FakeResponse, FakeSession, fixture


class OutscraperTests(unittest.TestCase):
    def test_maps_items_and_flags_closed(self):
        session = FakeSession(lambda *a: FakeResponse(json_data=fixture("outscraper.json")))
        adapter = GoogleMapsAdapter(OutscraperProvider(session, "key"))
        leads = list(adapter.search(SearchQuery("dentist", "Austin, TX", limit=10)))

        self.assertEqual([l.external_id for l in leads],
                         ["ChIJ_bright", "ChIJ_lake", "ChIJ_closed", "ChIJ_chain1", "ChIJ_chain2"])
        self.assertTrue(leads[2].extra["permanently_closed"])
        self.assertFalse(leads[0].extra["permanently_closed"])
        bright = leads[0]
        self.assertEqual(bright.source, "google_maps")
        self.assertEqual(bright.website, "https://www.brightsmileaustin.com/")
        self.assertEqual(bright.emails, ["hello@brightsmileaustin.com"])
        self.assertEqual(bright.rating, 4.8)
        self.assertEqual(bright.reviews_count, 212)
        call = session.calls[0]
        self.assertEqual(call["params"]["query"], "dentist, Austin, TX")
        self.assertEqual(call["params"]["limit"], 10)
        self.assertEqual(call["params"]["skip"], 0)

    def test_respects_limit(self):
        session = FakeSession(lambda *a: FakeResponse(json_data=fixture("outscraper.json")))
        adapter = GoogleMapsAdapter(OutscraperProvider(session, "key"))
        self.assertEqual(len(list(adapter.search(SearchQuery("dentist", "Austin", limit=2)))), 2)

    def test_polls_pending_requests(self):
        responses = [FakeResponse(json_data={"id": "r1", "status": "Pending",
                                             "results_location": "https://api.app.outscraper.com/requests/r1"}),
                     FakeResponse(json_data=fixture("outscraper.json"))]
        session = FakeSession(lambda *a: responses.pop(0))
        provider = OutscraperProvider(session, "key", poll_interval=0)
        leads = list(GoogleMapsAdapter(provider).search(SearchQuery("dentist", "Austin")))
        self.assertEqual(len(leads), 5)
        self.assertEqual(session.calls[1]["url"], "https://api.app.outscraper.com/requests/r1")

    def test_http_error_raises_source_error(self):
        session = FakeSession(lambda *a: FakeResponse(401, json_data={"error": "bad key"}))
        with self.assertRaises(SourceError):
            list(GoogleMapsAdapter(OutscraperProvider(session, "key")).search(SearchQuery("a", "b")))

    def test_not_configured(self):
        adapter = GoogleMapsAdapter(OutscraperProvider(FakeSession(lambda *a: None), ""))
        self.assertFalse(adapter.is_configured())
        self.assertFalse(adapter.info().configured)
        with self.assertRaises(SourceNotConfigured):
            list(adapter.search(SearchQuery("a", "b")))


class OutscraperPagingTests(unittest.TestCase):
    def test_pages_lazily_with_skip(self):
        places = [{"name": f"P{i}", "place_id": f"id{i}"} for i in range(250)]

        def handler(method, url, params, body):
            return FakeResponse(json_data={"status": "Success",
                                           "data": [places[params["skip"]:params["skip"] + params["limit"]]]})
        session = FakeSession(handler)
        stream = GoogleMapsAdapter(OutscraperProvider(session, "k")).search(SearchQuery("d", "NY", limit=300))
        first = [next(stream) for _ in range(120)]
        self.assertEqual(len(first), 120)
        self.assertEqual([c["params"]["skip"] for c in session.calls], [0, 100])   # third page not fetched yet
        rest = list(stream)
        self.assertEqual(len(first) + len(rest), 250)
        self.assertEqual([c["params"]["skip"] for c in session.calls], [0, 100, 200])


class ApifyTests(unittest.TestCase):
    def test_maps_items(self):
        session = FakeSession(lambda *a: FakeResponse(json_data=fixture("apify.json")))
        adapter = GoogleMapsAdapter(ApifyProvider(session, "token"))
        leads = list(adapter.search(SearchQuery("dentist", "Austin, TX", limit=5)))
        self.assertEqual(len(leads), 2)
        self.assertTrue(leads[1].extra["permanently_closed"])
        self.assertEqual(leads[0].emails, ["dr.lee@brightsmileaustin.com"])
        self.assertEqual(leads[0].latitude, 30.26)
        body = session.calls[0]["json"]
        self.assertEqual(body["searchStringsArray"], ["dentist"])
        self.assertEqual(body["locationQuery"], "Austin, TX")
        self.assertEqual(body["maxCrawledPlacesPerSearch"], 5)


class NPITests(unittest.TestCase):
    def test_location_parsing(self):
        self.assertEqual(parse_us_location("Austin, TX"), {"city": "Austin", "state": "TX"})
        self.assertEqual(parse_us_location("Austin TX"), {"city": "Austin", "state": "TX"})
        self.assertEqual(parse_us_location("tx"), {"state": "TX"})
        self.assertEqual(parse_us_location("78701"), {"postal_code": "78701"})
        self.assertEqual(parse_us_location("Austin, TX 78701-1234"),
                         {"postal_code": "78701", "state": "TX", "city": "Austin"})

    def test_maps_results(self):
        session = FakeSession(lambda *a: FakeResponse(json_data=fixture("npi_page.json")))
        leads = list(NPIAdapter(session).search(SearchQuery("Dentist", "Austin, TX", limit=10)))
        self.assertEqual(len(leads), 2)  # deactivated record skipped
        org, person = leads
        self.assertEqual(org.name, "BRIGHT SMILE DENTAL PLLC")
        self.assertEqual(org.phone, "512-555-0101")  # LOCATION address, not MAILING
        self.assertEqual(org.postal_code, "78701")
        self.assertEqual(org.category, "Dentist, General Practice")
        self.assertEqual(org.extra["authorized_official"], "JANE LEE")
        self.assertEqual(person.name, "Maria Garcia, DDS")
        params = session.calls[0]["params"]
        self.assertEqual(params["taxonomy_description"], "Dentist")
        self.assertEqual(params["city"], "Austin")
        self.assertEqual(params["state"], "TX")

    def test_paginates(self):
        def page(i):
            return {"number": str(1000000000 + i), "enumeration_type": "NPI-2",
                    "basic": {"organization_name": f"Clinic {i}", "status": "A"}, "addresses": [], "taxonomies": []}

        def handler(method, url, params, body):
            skip, limit = params["skip"], params["limit"]
            total = 250
            return FakeResponse(json_data={"results": [page(i) for i in range(skip, min(skip + limit, total))]})

        session = FakeSession(handler)
        leads = list(NPIAdapter(session).search(SearchQuery("Dentist", "TX", limit=300)))
        self.assertEqual(len(leads), 250)
        self.assertEqual([c["params"]["skip"] for c in session.calls], [0, 200])

    def test_wildcard_retry_when_no_exact_taxonomy(self):
        def handler(method, url, params, body):
            if params["taxonomy_description"] == "dent":
                return FakeResponse(json_data={"result_count": 0, "results": []})
            return FakeResponse(json_data=fixture("npi_page.json"))

        session = FakeSession(handler)
        leads = list(NPIAdapter(session).search(SearchQuery("dent", "Austin, TX")))
        self.assertEqual(len(leads), 2)
        self.assertEqual(session.calls[1]["params"]["taxonomy_description"], "dent*")

    def test_api_errors(self):
        session = FakeSession(lambda *a: FakeResponse(json_data={"Errors": [{"description": "bad"}]}))
        with self.assertRaises(SourceError):
            list(NPIAdapter(session).search(SearchQuery("Dentist", "TX")))
        with self.assertRaises(SourceError):
            list(NPIAdapter(session).search(SearchQuery("Dentist", "")))


class RegistryTests(unittest.TestCase):
    def test_new_source_plugs_in_without_touching_others(self):
        class YelpAdapter(SourceAdapter):
            key, label = "yelp", "Yelp"

            def search(self, query):
                return iter(())

        registry = SourceRegistry()
        registry.register(YelpAdapter())
        self.assertEqual(registry.keys(), ["yelp"])
        with self.assertRaises(ValueError):
            registry.register(YelpAdapter())


if __name__ == "__main__":
    unittest.main()
