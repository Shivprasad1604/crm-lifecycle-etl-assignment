"""Field cleaners: every messy pattern found in the extracts has a test."""
import datetime as dt
import unittest

import helpers  # noqa: F401  (sets sys.path)
from crm_etl import clean as C


class Email(unittest.TestCase):
    def test_padded_upper_case_is_fixed(self):
        self.assertEqual(C.clean_email("  HANA.PATEL@BRIGHT-WORKS-57.EXAMPLE.COM ")[0],
                         "hana.patel@bright-works-57.example.com")

    def test_issues_are_reported(self):
        _, issues = C.clean_email("  Liam.Muller@Orbit.Example.Com ")
        self.assertEqual(set(issues), {"email_padded", "email_case_fixed"})

    def test_invalid_emails_from_the_extract(self):
        for bad in ["john.doe@@mail.com", "no-at-sign.com", "a@b", "x y@z.com"]:
            with self.subTest(bad=bad):
                self.assertEqual(C.clean_email(bad), (None, ["email_invalid"]))

    def test_missing(self):
        self.assertEqual(C.clean_email(""), (None, ["email_missing"]))


class Phone(unittest.TestCase):
    def test_indian_international(self):
        self.assertEqual(C.clean_phone("+91 9877834855", "IN"), ("+919877834855", []))

    def test_nanp_gets_plus_one(self):
        self.assertEqual(C.clean_phone("(885) 555-6147", "US"), ("+18855556147", []))

    def test_placeholder_is_removed(self):
        self.assertEqual(C.clean_phone("12345", "US"), (None, ["phone_placeholder"]))

    def test_country_mismatch_is_kept_but_flagged(self):
        self.assertEqual(C.clean_phone("(588) 555-6363", "GB"), ("+15885556363", ["phone_country_mismatch"]))

    def test_garbage(self):
        self.assertEqual(C.clean_phone("call me", "IN")[0], None)


class Country(unittest.TestCase):
    def test_all_spellings_in_the_extract(self):
        cases = {"India": "IN", "india": "IN", "IN": "IN", "USA": "US", "US": "US", "United States": "US",
                 "UK": "GB", "United Kingdom": "GB", "Germany": "DE", "UAE": "AE"}
        for raw, code in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(C.clean_country(raw)[0], code)

    def test_unknown_and_missing(self):
        self.assertEqual(C.clean_country("Atlantis"), (None, ["country_unknown"]))
        self.assertEqual(C.clean_country(" "), (None, ["country_missing"]))


class Dates(unittest.TestCase):
    def test_three_formats(self):
        self.assertEqual(C.parse_date("2026-11-09")[0], dt.date(2026, 11, 9))
        self.assertEqual(C.parse_date("26/08/2026")[0], dt.date(2026, 8, 26))
        self.assertEqual(C.parse_date("09-Nov-2026")[0], dt.date(2026, 11, 9))

    def test_slash_dates_are_day_first_and_ambiguity_is_flagged(self):
        value, issues = C.parse_date("01/09/2026")
        self.assertEqual(value, dt.date(2026, 9, 1))
        self.assertIn("date_ambiguous", issues)

    def test_unparseable(self):
        self.assertEqual(C.parse_date("31/02/2026"), (None, ["date_unparseable"]))
        self.assertEqual(C.parse_date("soon"), (None, ["date_unparseable"]))


class Amounts(unittest.TestCase):
    def test_currency_strings(self):
        self.assertEqual(C.clean_amount("$48,000")[0], 48000.0)
        self.assertEqual(C.clean_amount("8000"), (8000.0, []))

    def test_bad_amounts(self):
        self.assertEqual(C.clean_amount("-5")[1], ["amount_non_positive"])
        self.assertEqual(C.clean_amount("abc")[1], ["amount_invalid"])
        self.assertEqual(C.clean_amount("")[1], ["amount_missing"])


class Enums(unittest.TestCase):
    def test_status_casing(self):
        allowed = {"converted": "Converted", "new": "New"}
        self.assertEqual(C.clean_enum("CONVERTED", allowed), ("Converted", ["casing_fixed"]))
        self.assertEqual(C.clean_enum("new", allowed)[0], "New")
        self.assertEqual(C.clean_enum("Maybe", allowed), (None, ["invalid_value"]))

    def test_names(self):
        self.assertEqual(C.clean_name("PRIYA")[0], "Priya")
        self.assertEqual(C.clean_name("McDonald")[0], "McDonald")


if __name__ == "__main__":
    unittest.main()
