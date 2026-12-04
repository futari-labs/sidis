# Orchestrator spec

**Status: NOT YET WRITTEN. Do not implement the graph's routing rules, the commit node's transition rules, or session lifecycle beyond what is already settled in `docs/brief.md` until this exists. If a task needs it, stop and raise a change request.**

To cover:
- Allowed state transitions for `instructional_state` and `learner_state`, and the evidence each one requires
- Field permissions: which fields the Teacher may propose, and which the commit node rejects
- Session lifecycle: start, inactivity timeout (proposed 30 minutes), explicit end, kill switch
- Phase selection: when a turn goes to the Teacher and when to the Examiner
- ESCALATE handling: whether the turn pauses with `interrupt()` or sends a holding reply while a human resolves the item asynchronously
- Fallback messages: the exact pre-written texts and who approves them
