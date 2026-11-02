import pytest

from coach.ai.safety import has_red_flag, is_confirmation


@pytest.mark.parametrize(
    "text",
    [
        "יש לי כאב בחזה כשאני רץ",
        "כאבים בחזה אתמול",
        "התעלפתי באימון",
        "הרגשתי לחץ בחזה",
        "קוצר נשימה חריף",
        "אני לא אוכלת כדי לרזות",
        "chest pain during intervals",
    ],
)
def test_red_flags_are_detected(text):
    assert has_red_flag(text)


@pytest.mark.parametrize("text", ["עשיתי אינטרוולים", "כואבת לי הרגל קצת", "איך היה האימון?"])
def test_normal_messages_pass(text):
    assert not has_red_flag(text)


@pytest.mark.parametrize("text", ["כן", "כן, שלח", "מאשר", "תשלח בבקשה", "יאללה שלח"])
def test_clear_confirmations(text):
    assert is_confirmation(text)


@pytest.mark.parametrize(
    "text", ["לא", "לא, אל תשלח", "אל תשלח", "כן אבל לא היום", "ביטול", "אולי מחר", "מה דעתך?"]
)
def test_anything_else_is_not_a_confirmation(text):
    assert not is_confirmation(text)
