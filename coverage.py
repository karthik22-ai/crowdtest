"""Keeps track of which screens and controls somebody has tried, so people can be sent to the rest."""
import re
from urllib.parse import urlsplit

from common import LEAVE, LOCKED, RISKY

CONTROL = re.compile(r'^\[\d+\] (.+?) "(.*?)"(?: |$)')


def plain(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\d+", "#", text)).strip().lower()


def address(url: str) -> str:
    p = urlsplit(url)
    return p.path + ("#" + p.fragment if p.fragment else "")


class Coverage:
    sent_to = ""  # the address of the screen the last person was sent to

    def __init__(self, found: list[dict]):
        self.screens = [{"name": f["heading"] or f["title"] or address(f["url"]), "at": address(f["url"]), "url": f["url"], "heading": plain(f["heading"]), "by": set(), "sent": 0, "controls": []} for f in found]
        parsed = [[m.groups() + ("disabled" in c,) for c in f["controls"] if (m := CONTROL.match(c))] for f in found]
        on = {}
        for controls in parsed:
            for label in {plain(label) for _, label, _ in controls}:
                on[label] = on.get(label, 0) + 1
        menu = {label for label, n in on.items() if n >= 3 and n > len(found) / 2}  # the same menu everywhere: covered by visiting the screens
        for screen, controls in zip(self.screens, parsed):
            seen = set()
            for kind, label, disabled in controls:
                key = plain(label)
                if key and key not in menu | seen and kind != "link" and not disabled and not any(r.search(label) for r in (RISKY, LEAVE, LOCKED)):
                    seen.add(key)
                    screen["controls"].append({"kind": kind, "label": label, "key": key, "by": set(), "sent": 0})

    def arrive(self, name: str, url: str, heading: str, before: dict | None) -> dict | None:
        """Which mapped screen this is. A heading further down the same page does not count as leaving it."""
        here = [s for s in self.screens if s["at"] == address(url)]
        found = next((s for s in here if s["heading"] == plain(heading)), None) or (here[0] if len(here) == 1 else before if before in here else None)
        if found:
            found["by"].add(name)
        return found

    def use(self, name: str, screen: dict | None, label: str):
        key = plain(label)
        for c in screen["controls"] if screen and key else []:
            if c["key"] == key or (min(len(key), len(c["key"])) >= 25 and (c["key"].startswith(key) or key.startswith(c["key"]))):
                c["by"].add(name)

    def claim(self, most: int = 3) -> list[str]:
        """Up to three things nobody has tried, on one screen where possible. Nobody else is sent to them unless they stay untried."""
        for screen in sorted(self.screens, key=lambda s: (s["sent"], bool(s["by"]))):
            left = sorted((c for c in screen["controls"] if not c["by"] and c["sent"] < 2), key=lambda c: (c["sent"], c["kind"] != "button"))
            if left and left[0]["sent"] and any(not c["by"] and not c["sent"] for s in self.screens for c in s["controls"]):
                continue  # another screen still has something nobody was sent to
            if left or (not screen["by"] and screen["sent"] < 2):
                screen["sent"] += 1
                self.sent_to = screen["url"]
                for c in left[:most]:
                    c["sent"] += 1
                return [f'the "{screen["name"]}" screen'] + [f'{c["kind"]} "{c["label"]}" there' for c in left[:most]]
        return []

    def report(self) -> dict:
        controls = [c for s in self.screens for c in s["controls"]]
        return {"tried": sum(bool(c["by"]) for c in controls), "of": len(controls),
                "screens": [{"name": s["name"], "people": len(s["by"]), "untried": [c["label"] for c in s["controls"] if not c["by"]]} for s in self.screens]}
