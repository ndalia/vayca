"""Small lexical retrieval vocabulary; never infer entitlements from missing evidence."""

import re


def evidence_query(text):
    explicit = re.search(
        r"(?:search|find) (?:my )?(?:documents|bookings|photos|evidence) (?:for |about )?(.+)",
        text,
        re.I,
    )
    if explicit:
        return explicit[1][:300]
    topics = {
        r"\b(?:bag|bags|baggage|luggage|carry.on)\b": "bag OR baggage OR luggage OR carry-on",
        r"\b(?:refundable|refund|cancellation policy)\b": "refund OR refundable OR cancellation",
        r"\b(?:check.?in instructions|check.?out|hotel instructions)\b": (
            "check-in OR check-out OR instructions"
        ),
        r"\b(?:seat assignment|which seat|my seat number)\b": "seat",
    }
    for pattern, query in topics.items():
        if re.search(pattern, text, re.I):
            return query
    return None
