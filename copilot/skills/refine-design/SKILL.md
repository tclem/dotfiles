---
name: refine-design
description: Use when starting complex coding tasks involving ownership, abstractions or scaling, or refining a working diff.
---

# Refine the design

User-level only. Skip mechanical edits. For assessment only, propose the concrete fix without running the loop.

To implement, first verify three distinct frontier models: author, rubber duck and reviewer (prefer Opus). Stop if unavailable or uncertain. No aliases, reuse, simulations or downgrades. Only the author edits.

Give the duck the original task and source before your proposal. Compare independent designs, then have it challenge your choice. Trace a caller and failure case. Can a better owner or representation eliminate complexity?

Implement the simplest complete design. Verify behavior, edge cases and hot-path costs at scale.

Have the third model review the net diff against the task without the debate. Seek concrete alternatives to needless layers, duplicated state or work. Keep useful boundaries. Replace losing designs, remove leftovers, recheck behavior and cost, then have the third model review the new diff.

Stop on a clean review. Report a blocker on cycles, missing peers or unresolved findings after three reviews. Never hand off unreviewed edits or ask the user to grade drafts.
