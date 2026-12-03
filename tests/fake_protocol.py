"""A stand-in runtime protocol for turnaudit tests: turn files hold one tool event per line (JSON)."""
import json


class FakeProtocol:
    def parse(self, line):
        line = line.strip()
        return [json.loads(line)] if line.startswith('{') else []

    def tool_events(self, ev):
        return [ev]
