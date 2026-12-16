---
name: slack-review-list
description: Use when assembling a list of PRs for review, even if Slack isn't mentioned.
---

# Slack Review List

User-level only. Find PRs in the requested source (e.g. child sessions or GitHub search). Honor the user's filters and count without padding. Use exact GitHub titles and canonical PR URLs.

Draft, don't post. Return only one fenced code block, one line per PR:

```
- :review: [PR Title](https://github.com/owner/repo/pull/123)
```
