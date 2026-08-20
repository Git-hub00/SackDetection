"""A request body carrying a field the schema does not declare must be refused.

Found by probing, not by a test — which is why this file exists.

Before `extra="forbid"` on `schemas.api.Model`, an unknown key was silently dropped and
the call answered **200 with the row unchanged**. So `PUT /api/site {"site_nane": "…"}`
reported that a write had happened, returned a body that looked entirely correct, and left
the operator to discover from the screen that the name they had just set was still the old
one. A 2xx on a PUT is a claim the write landed.

That is this project's defining failure shape at the API boundary: an operation reports
success for something it did not do, and nothing surfaces the fact. It is also the shape
that is hardest to catch by reading, because the response is not wrong about anything it
says — it is wrong about what it omits.

These tests assert on the **stored row after the call**, not only on the status code. A
422 with the write having happened anyway would be a worse bug than the one being fixed,
and a status-code-only assertion would pass on it.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.postgres


class TestATypoInAFieldNameIsRefused:
    def test_the_call_is_422_and_names_the_field_it_does_not_know(self, client) -> None:
        response = client.put("/api/site", json={"site_nane": "Typo Mill"})

        assert response.status_code == 422
        # The operator has to be able to see WHICH key was wrong. A bare 422 sends them
        # looking for a server fault instead of at their own typo.
        assert "site_nane" in str(response.json()), response.json()

    def test_nothing_was_written(self, client) -> None:
        before = client.get("/api/site").json()

        client.put("/api/site", json={"site_nane": "Typo Mill"})

        assert client.get("/api/site").json() == before

    def test_a_typo_alongside_a_real_field_writes_neither(self, client) -> None:
        """The dangerous half. A body with one good key and one misspelled key must not
        half-apply: the operator believes both landed, and the response would show the one
        that did."""
        before = client.get("/api/site").json()

        response = client.put(
            "/api/site", json={"site_name": "Half Applied Mill", "clip_retention_dayz": 7}
        )

        assert response.status_code == 422
        assert client.get("/api/site").json() == before


class TestTheCorrectSpellingStillWorks:
    def test_a_known_field_is_written_and_read_back(self, client) -> None:
        """The other half of the rule. Forbidding extras must not forbid the real thing —
        a guard that refuses valid requests is a worse regression than the fault."""
        response = client.put("/api/site", json={"site_name": "Sri Lakshmi Rice Mill"})

        assert response.status_code == 200
        assert client.get("/api/site").json()["site_name"] == "Sri Lakshmi Rice Mill"

    def test_a_partial_body_leaves_the_other_fields_alone(self, client) -> None:
        client.put("/api/site", json={"clip_retention_days": 60})
        before = client.get("/api/site").json()

        client.put("/api/site", json={"site_name": "Only The Name"})

        after = client.get("/api/site").json()
        assert after["site_name"] == "Only The Name"
        assert after["clip_retention_days"] == before["clip_retention_days"]


class TestItAppliesToTheOtherWriteEndpoints:
    def test_creating_a_loading_point_refuses_an_unknown_field(self, client) -> None:
        response = client.post("/api/areas", json={"name": "Typo point", "notes": "plural"})

        assert response.status_code == 422
        assert "notes" in str(response.json())
        assert all(a["name"] != "Typo point" for a in client.get("/api/areas").json())
