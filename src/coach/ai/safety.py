"""Deterministic backstops. The model handles nuance; these rules can't be talked out of."""

import re

_RED_FLAGS = re.compile(
    r"כאב(?:ים)?\s+(?:חד(?:ים)?\s+)?ב?חזה|לחץ\s+בחזה|התעלפ|עילפון|איבדתי\s+הכרה"
    r"|דפיקות\s+לב|קוצר\s+נשימה|קשה\s+לי\s+לנשום|סחרחורת\s+חזקה"
    r"|הקאתי\s+בכוונה|מקיא(?:ה)?\s+אחרי\s+(?:ה)?אוכל|מפסיק(?:ה)?\s+לאכול"
    r"|לא\s+אוכל(?:ת)?\s+כדי\s+לרזות|הפסיק\s+לי\s+המחזור"
    r"|chest\s+pain|faint",
    re.IGNORECASE,
)

# Requires a clear yes, and any negation wins over it.
_AFFIRMATIVE = re.compile(r"(?:^|[\s,.!])(?:כן|מאשר(?:ת)?|אישור|שלח|שלחי|תשלח|תשלחי|יאללה|בטח|yes)")
_NEGATIVE = re.compile(r"(?:^|[\s,.!])(?:לא|אל|אל\s+תשלח|ביטול|בטל|עזוב|no)(?:$|[\s,.!])")

SAFETY_INSTRUCTION = (
    "הודעת הספורטאי מכילה סימן אזהרה רפואי. עצור/י כעת ייעוץ אימונים והמלץ/י לפנות "
    "לגורם רפואי, לפי סעיף הבטיחות."
)


def has_red_flag(text: str) -> bool:
    return _RED_FLAGS.search(text) is not None


def is_confirmation(text: str) -> bool:
    return _AFFIRMATIVE.search(text) is not None and _NEGATIVE.search(text) is None
