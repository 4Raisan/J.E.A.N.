"""Speaker-echo-guarded acoustic barge-in gate for J.E.A.N. speech playback."""

import re

_WAKE_IN_SPOKEN_RE = re.compile(r"\b(?:jean|j\.?\s*e\.?\s*a\.?\s*n\.?|gene|dean)\b", re.IGNORECASE)
_HEARD_LINE_RE = re.compile(r"^HEARD\s+([0-9]+(?:\.[0-9]+)?)\s+(.+)$")

EXPLICIT_STOP_PHRASES = frozenset({"stop jean", "jean stop", "jean terminate"})


def parse_barge_in_line(line):
    """Parse a `HEARD <confidence> <phrase>` stdout line from wake-listener.ps1."""
    if not line:
        return None
    match = _HEARD_LINE_RE.match(line.strip())
    if not match:
        return None
    try:
        confidence = float(match.group(1))
    except ValueError:
        return None
    phrase = " ".join(match.group(2).split())
    if not phrase:
        return None
    return max(0.0, min(1.0, confidence)), phrase


class BargeInGate:
    """Rejects speaker echo during TTS while letting real near-field user speech interrupt."""

    @staticmethod
    def normalize_phrase(phrase):
        return " ".join(re.sub(r"[^a-z0-9\s]", " ", (phrase or "").casefold()).split())

    @classmethod
    def should_trigger(
        cls,
        phrase,
        confidence,
        *,
        spoken_text="",
        speaker_peak=None,
        mic_peak=None,
        elapsed_ms=0.0,
    ):
        """Return (trigger: bool, reason: str)."""
        if elapsed_ms < 250.0:
            return False, "speaker attack transient"
        if confidence < 0.80:
            return False, f"low confidence ({confidence:.2f})"

        normalized = cls.normalize_phrase(phrase)
        if not normalized:
            return False, "empty phrase"
        is_explicit_stop = normalized in EXPLICIT_STOP_PHRASES
        spoken_has_wake = bool(_WAKE_IN_SPOKEN_RE.search(spoken_text or ""))

        if speaker_peak is not None and speaker_peak >= 0.02:
            if mic_peak is None:
                if is_explicit_stop and not spoken_has_wake and confidence >= 0.86:
                    return True, "triggered explicit stop without capture meter"
                return False, "capture meter unavailable while speaker active"

            ratio = 1.35 if (spoken_has_wake and not is_explicit_stop) else 1.10
            floor = 0.08 if (spoken_has_wake and not is_explicit_stop) else 0.06
            required_mic = max(floor, speaker_peak * ratio)
            if mic_peak < required_mic:
                return (
                    False,
                    f"likely speaker echo (mic {mic_peak:.3f} < threshold {required_mic:.3f}, speaker {speaker_peak:.3f})",
                )
            if spoken_has_wake and not is_explicit_stop and confidence < 0.88:
                return False, f"tts mentions JEAN and confidence {confidence:.2f} < 0.88"

        return True, "triggered"
