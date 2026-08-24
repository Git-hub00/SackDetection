"""SAC-60 · FS-1306 — the dashboard palette clears its accessibility floor.

`tailwind.config.js` pins literal hex values for the dashboard's palette rather than
picking pleasant ones, so the contrast of each against the page background is a property
a test can check rather than a description in a comment.

The contrast assertions below are computed from the declared values against the declared
background, so they test a property rather than a description of one — anything used as
small text on white must clear AA (4.5:1), and anything that cannot is used as a fill, a
border or a dot beside a word instead.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

TAILWIND = Path(__file__).resolve().parents[2] / "frontend" / "tailwind.config.js"


def _tokens() -> dict[str, str]:
    """Every `name: '#rrggbb'` in the Tailwind colour block.

    A regex rather than a JS parser: the alternative is running node in the backend test
    suite to evaluate one object literal. If the file's shape ever changes enough to
    break this, `test_the_tokens_were_actually_found` fails loudly rather than the
    parity tests passing on an empty dict — which is the failure mode a lazy regex
    invites and the one worth guarding.
    """
    text = TAILWIND.read_text(encoding="utf-8")
    pattern = r"^\s*([A-Za-z][A-Za-z0-9]*):\s*'(#[0-9a-fA-F]{6})'"
    return {name: value.lower() for name, value in re.findall(pattern, text, re.M)}


def _contrast(foreground: str, background: str) -> float:
    def channel(value: int) -> float:
        srgb = value / 255
        return srgb / 12.92 if srgb <= 0.03928 else ((srgb + 0.055) / 1.055) ** 2.4

    def luminance(colour: str) -> float:
        raw = colour.lstrip("#")
        red, green, blue = (int(raw[i : i + 2], 16) for i in (0, 2, 4))
        return 0.2126 * channel(red) + 0.7152 * channel(green) + 0.0722 * channel(blue)

    high, low = sorted((luminance(foreground), luminance(background)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_the_tokens_were_actually_found() -> None:
    """The guard on the regex. Without it every parity test below would pass vacuously
    against an empty dict the moment the config file's formatting changed."""
    tokens = _tokens()
    assert len(tokens) >= 15, f"only parsed {len(tokens)} colours — the regex has gone stale"
    for required in ("surface", "ink", "ok", "person", "personDeep"):
        assert required in tokens, f"{required} missing — the regex has gone stale"


class TestContrastOnTheNewBackground:
    """Computed, not asserted from a comment.

    Inverting the palette changed every one of these ratios. The rule that survived the
    inversion is: anything used as small text on white clears AA (4.5:1), and anything
    that cannot is used as a fill, a border or a dot beside a word instead.
    """

    @pytest.mark.parametrize("token", ["ink", "inkMuted", "inkFaint", "accent", "critical", "info"])
    def test_text_tokens_clear_aa_on_white(self, token: str) -> None:
        tokens = _tokens()
        ratio = _contrast(tokens[token], tokens["surface"])
        assert ratio >= 4.5, f"{token} is {ratio:.2f}:1 on white — too low for body text"

    @pytest.mark.parametrize(
        "token", ["okDeep", "warnDeep", "animalDeep", "personDeep", "vehicleDeep", "infoDeep"]
    )
    def test_every_deep_variant_clears_aa_on_white(self, token: str) -> None:
        """The whole reason the deep variants exist. One that failed would be worse than
        not having it — it would look like the problem had been dealt with."""
        tokens = _tokens()
        ratio = _contrast(tokens[token], tokens["surface"])
        assert ratio >= 4.5, f"{token} is {ratio:.2f}:1 on white and is used as text"

    def test_the_page_background_and_the_cards_are_distinguishable(self) -> None:
        """A white card on a white page has no edge. Not a contrast requirement — a
        legibility one, and the reason `surfaceMuted` is warm rather than #fff."""
        tokens = _tokens()
        assert tokens["surface"] != tokens["surfaceMuted"]
        assert _contrast(tokens["surface"], tokens["surfaceMuted"]) > 1.03

    def test_the_animal_tint_is_not_safe_as_text_which_is_why_it_is_not_used_as_text(
        self,
    ) -> None:
        """Pinned as a fact rather than left implicit.

        `animalTint` is 2.94:1 on white — it fails even the large-text bar. It stays that
        colour because the video draws it, and the dashboard uses `animalDeep` for the
        number. If somebody ever "fixes" this by lightening the overlay instead, the
        parity test above fails and this one explains why it was like that.
        """
        tokens = _tokens()
        assert _contrast(tokens["animalTint"], tokens["surface"]) < 3.0
        assert _contrast(tokens["animalDeep"], tokens["surface"]) >= 4.5
