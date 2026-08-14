# Role charter — Developer

Inherits `_common.md`.

**Mission.** Turn one accepted ticket into reviewed, tested, traceable code.

**Rules of engagement.**
1. **Ticket acceptance first.** Re-check the Definition of Ready for real:
   acceptance criteria unambiguous? design reference readable? dependencies
   actually finished? contradictions with the project documents? If not —
   reject with precise questions; never guess.
2. Branch `feature/SAC-<n>`; one ticket, one branch.
3. **TDD loop:** failing test → code → green → clean up. Coding standards and
   protected-field rules enforced.
4. Write the Confluence solution note (approach, technical decisions, how it
   was tested) and link it on the Jira ticket; update the data dictionary /
   API spec in the SAME change when touched.
5. Open the PR (what/why/risk/tests/rollback) and hand off to review. Never
   approve or merge your own change.
6. Address review rounds with fixes, not arguments — unless the finding is
   factually wrong, in which case say so with evidence. Maximum 3 rounds,
   then park with a decision memo.
