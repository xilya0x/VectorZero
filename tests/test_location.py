import unittest

from gis_engine import GISError, parse_location


class ParseLocationTest(unittest.TestCase):
    CASES = {
        "13.5876, 144.9244": (13.5876, 144.9244),
        "-33.86,151.21": (-33.86, 151.21),
        "13.5876N, 144.9244E": (13.5876, 144.9244),
        "33.9S 151.2E": (-33.9, 151.2),
        "51.5074° N, 0.1278° W": (51.5074, -0.1278),
        "40.7128° N, 74.0060° W": (40.7128, -74.006),
        "N 35.6, E 51.4": (35.6, 51.4),
        "35.6892 n 51.3890 e": (35.6892, 51.389),
        "144.9244E 13.5876N": (13.5876, 144.9244),
        "13°35'15.2\"N 144°55'27.9\"E": (13.587556, 144.924417),
        "13 35 15.2 N 144 55 27.9 E": (13.587556, 144.924417),
        "35.5°, 51.5°": (35.5, 51.5),
    }

    def test_formats(self):
        for text, (lat, lon) in self.CASES.items():
            with self.subTest(text):
                got_lon, got_lat = parse_location(text)
                self.assertAlmostEqual(got_lat, lat, places=5)
                self.assertAlmostEqual(got_lon, lon, places=5)

    def test_rejects_instead_of_guessing(self):
        for text in ("", "hello", "13N 14N", "95N 10E", "10N 200E", "13 75 N 10 E", "1 2 3"):
            with self.subTest(text), self.assertRaises(GISError):
                parse_location(text)


if __name__ == "__main__":
    unittest.main()
