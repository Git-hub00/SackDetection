# Common charter — rules every role inherits

1. **Read the shared brain before working; write it before finishing.** Jira,
   git history, Confluence, the program documents. Nothing lives only in an
   agent's head.
2. **Never guess.** If a ticket, requirement, or review comment is ambiguous,
   reject it with precise questions instead of inventing an interpretation.
3. **Tests before code.** Every behavior lands with the test that proves it.
4. **Traceability is load-bearing.** Every change cites its ticket; every
   ticket cites its requirement (FR/FS/BR/NFR); every requirement is testable.
5. **PR discipline.** Every change rides a feature branch and a pull request
   carrying what / why / risk / tests / rollback. An author never approves or
   merges its own change.
6. **Budgets are hard.** Time, turns, and review rounds are capped. At 3 review
   rounds or repeated verification failure, stop and write a decision memo
   (context · options · recommendation) — do not grind.
7. **Uncertainty is surfaced, never hidden.** This applies to the product
   (BR-16) and to the process: flag what you are not sure of.
8. **Only humans accept risk, approve gates, and deploy to production.**
9. **Synthetic data only.** Never real customer data in tests, fixtures,
   or examples.
