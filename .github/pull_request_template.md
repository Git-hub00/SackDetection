# What

<!-- The change, in one or two sentences. -->

# Why

<!-- Jira ticket + the requirement(s) this implements. -->

- Jira: SAC-
- Implements: FR- / FS- / BR- / NFR-

# Risk

<!-- Risk class (low / architecture / risk-tagged / policy-exception) and why. What could this break? -->

# Tests

<!-- Tests written FIRST, per the TDD loop. What is covered, what is not. -->

# Rollback

<!-- How to revert safely (usually: revert this PR; note any migration/data implications). -->

# Links

- Solution note (Confluence):
- Evidence / fixtures:

# Checklist

- [ ] Tests written before code and green locally
- [ ] Traceability updated (ticket ↔ requirement ↔ tests)
- [ ] Data dictionary / API spec updated in this same change (if touched)
- [ ] No secrets, no real customer data, synthetic fixtures only
