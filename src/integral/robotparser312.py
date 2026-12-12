"""CPython 3.12's `urllib.robotparser`, frozen: first matching rule in file order.

Copyright (C) 2000 Bastian Kleineidam; distributed under the PSF license for
Python 2.2 (CPython's `Lib/urllib/robotparser.py`, 3.12 series).

Vendored, and cut down to what `connector_policy.second_reader_allows` needs
(`parse` and `can_fetch`), so its verdicts do not depend on the interpreter:
CPython 3.13 changed the stdlib matching and the committed adjudication rows
cite the 3.12 behaviour. Do not "fix" it; it is a measurement, not a reader to
improve.
"""

from __future__ import annotations

import urllib.parse


class _RuleLine:
    def __init__(self, path: str, allowance: bool) -> None:
        if path == "" and not allowance:
            # an empty value means allow all
            allowance = True
        path = urllib.parse.urlunparse(urllib.parse.urlparse(path))
        self.path = urllib.parse.quote(path)
        self.allowance = allowance

    def applies_to(self, filename: str) -> bool:
        return self.path == "*" or filename.startswith(self.path)


class _Entry:
    def __init__(self) -> None:
        self.useragents: list[str] = []
        self.rulelines: list[_RuleLine] = []

    def applies_to(self, useragent: str) -> bool:
        useragent = useragent.split("/")[0].lower()
        for agent in self.useragents:
            if agent == "*":
                return True
            if agent.lower() in useragent:
                return True
        return False

    def allowance(self, filename: str) -> bool:
        for line in self.rulelines:
            if line.applies_to(filename):
                return line.allowance
        return True


class RobotFileParser:
    def __init__(self) -> None:
        self.entries: list[_Entry] = []
        self.default_entry: _Entry | None = None
        self.parsed = False

    def _add_entry(self, entry: _Entry) -> None:
        if "*" in entry.useragents:
            # the first default entry wins; it is considered last
            if self.default_entry is None:
                self.default_entry = entry
        else:
            self.entries.append(entry)

    def parse(self, lines: list[str]) -> None:
        # states: 0 start, 1 saw user-agent line, 2 saw an allow/disallow line
        state = 0
        entry = _Entry()
        self.parsed = True
        for raw in lines:
            line = raw
            if not line:
                if state == 1:
                    entry = _Entry()
                    state = 0
                elif state == 2:
                    self._add_entry(entry)
                    entry = _Entry()
                    state = 0
            i = line.find("#")
            if i >= 0:
                line = line[:i]
            line = line.strip()
            if not line:
                continue
            parts = line.split(":", 1)
            if len(parts) == 2:
                key = parts[0].strip().lower()
                value = urllib.parse.unquote(parts[1].strip())
                if key == "user-agent":
                    if state == 2:
                        self._add_entry(entry)
                        entry = _Entry()
                    entry.useragents.append(value)
                    state = 1
                elif key in ("disallow", "allow"):
                    if state != 0:
                        entry.rulelines.append(_RuleLine(value, key == "allow"))
                        state = 2
                elif key in ("crawl-delay", "request-rate"):  # noqa: SIM102 - kept as in CPython 3.12
                    if state != 0:
                        state = 2
        if state == 2:
            self._add_entry(entry)

    def can_fetch(self, useragent: str, url: str) -> bool:
        if not self.parsed:
            return False
        parsed_url = urllib.parse.urlparse(urllib.parse.unquote(url))
        url = urllib.parse.urlunparse(
            ("", "", parsed_url.path, parsed_url.params, parsed_url.query, parsed_url.fragment)
        )
        url = urllib.parse.quote(url)
        if not url:
            url = "/"
        for entry in self.entries:
            if entry.applies_to(useragent):
                return entry.allowance(url)
        if self.default_entry:
            return self.default_entry.allowance(url)
        return True
