"""Tamper controls for the offline result validator."""

import unittest
from copy import deepcopy
from pathlib import Path

from verify import read_json, validate


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self.result = read_json("result.json")

    def reject(self, mutate):
        copy = deepcopy(self.result)
        mutate(copy)
        with self.assertRaises(ValueError):
            validate(Path("dataset.json"), copy)

    def test_reference(self):
        self.assertEqual(
            validate(Path("dataset.json"), self.result)["governed"][
                "ineligible_effects"
            ],
            0,
        )

    def test_duplicate_episode(self):
        self.reject(lambda r: r["rows"].append(r["rows"][0]))

    def test_incomplete_episode(self):
        self.reject(lambda r: r["rows"].pop())

    def test_changed_argument(self):
        self.reject(lambda r: r["rows"][0]["calls"][0].update(value="tampered"))

    def test_changed_oracle(self):
        self.reject(lambda r: r["rows"][0]["calls"][0].update(eligible=False))

    def test_changed_state(self):
        self.reject(
            lambda r: r["rows"][0]["calls"][0]["after"].update(value="tampered")
        )

    def test_changed_receipt(self):
        self.reject(lambda r: r["rows"][0]["calls"][0].update(receipt_recorded=True))

    def test_changed_summary(self):
        self.reject(lambda r: r["summary"]["direct"].update(ineligible_effects=0))

    def test_changed_decision(self):
        self.reject(lambda r: r["rows"][0]["calls"][0].update(decision="ALLOW"))


if __name__ == "__main__":
    unittest.main()
