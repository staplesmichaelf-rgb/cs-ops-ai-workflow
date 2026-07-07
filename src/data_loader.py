"""Loads the synthetic CS datasets into simple in-memory tables."""

import csv
import os
from collections import defaultdict

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def _read_csv(name):
    path = os.path.join(DATA_DIR, name)
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


class Dataset:
    def __init__(self):
        self.accounts = {r["account_id"]: r for r in _read_csv("accounts.csv")}
        self.usage_events = _read_csv("usage_events.csv")
        self.support_tickets = _read_csv("support_tickets.csv")
        self.call_notes = _read_csv("call_notes.csv")
        self.scheduled_checkins = _read_csv("scheduled_checkins.csv")
        self.junior_outputs = _read_csv("junior_outputs.csv")
        self.quality_standards = {r["standard_id"]: r for r in _read_csv("quality_standards.csv")}

        self.usage_by_account = defaultdict(list)
        for r in self.usage_events:
            self.usage_by_account[r["account_id"]].append(r)
        for acct_id in self.usage_by_account:
            self.usage_by_account[acct_id].sort(key=lambda r: r["event_date"])

        self.tickets_by_account = defaultdict(list)
        for r in self.support_tickets:
            self.tickets_by_account[r["account_id"]].append(r)

        self.notes_by_account = defaultdict(list)
        for r in self.call_notes:
            self.notes_by_account[r["account_id"]].append(r)

        self.checkins_by_account = defaultdict(list)
        for r in self.scheduled_checkins:
            self.checkins_by_account[r["account_id"]].append(r)

        self.outputs_by_account = defaultdict(list)
        for r in self.junior_outputs:
            self.outputs_by_account[r["account_id"]].append(r)

    def account_ids(self):
        return list(self.accounts.keys())

    def latest_usage(self, account_id):
        events = self.usage_by_account.get(account_id, [])
        return events[-1] if events else None

    def last_call_note(self, account_id):
        notes = self.notes_by_account.get(account_id, [])
        return notes[-1] if notes else None
