# Examiner spec

**Status: NOT YET WRITTEN. Do not implement the Examiner subgraph or its store until this exists.**

Already settled (see `docs/brief.md`):
- The Examiner is a LangGraph subgraph with its own state schema.
- Its data (test items, responses, pre/post scores) lives in a separate store with its own DB role.
- Teacher code never imports Examiner code or reads test items or scores.
- Examiner turns skip the Sentinel but still pass the output guard.

To cover:
- Pre-test and post-test timing and triggers
- Item bank format, versioning, and who approves items
- Scoring rules, frozen before data collection
- What the student sees during and after a test
- How results join learner records (controlled pseudonymous mapping)
