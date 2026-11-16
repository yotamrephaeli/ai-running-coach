import re
from pathlib import Path

import coach.ai

PLAYBOOK = Path(coach.ai.__file__).parent / "prompts" / "playbook_he.md"
TEXT = PLAYBOOK.read_text(encoding="utf-8")
LEVELS = ("[מבוסס]", "[חלקי]", "[נוהג]")


def sources() -> dict[int, str]:
    section = TEXT.split("## מקורות", 1)[1]
    return {int(n): body for n, body in re.findall(r"^(\d+)\. (.+)$", section, re.MULTILINE)}


def test_every_cited_source_exists_and_has_a_link():
    listed = sources()
    cited = {int(n) for n in re.findall(r"\[(\d+)\]", TEXT.split("## מקורות", 1)[0])}
    assert cited <= set(listed), cited - set(listed)
    assert all("https://" in body for body in listed.values())


def test_every_source_is_cited():
    cited = {int(n) for n in re.findall(r"\[(\d+)\]", TEXT.split("## מקורות", 1)[0])}
    assert set(sources()) <= cited


def test_principles_carry_an_evidence_level():
    body = TEXT.split("## מקורות", 1)[0]
    bullets = [line for line in body.splitlines() if line.startswith("- ")]
    graded = [line for line in bullets if any(level in line for level in LEVELS)]
    assert len(graded) >= len(bullets) * 0.6
