---
name: pr-author
description: Use when creating a GitHub pull request, or when updating an existing PR's title or body so it matches what the code actually does.
user-invocable: true
---

# Authoring a Pull Request

User-level only. Apply the same rules to new and existing PRs.

Iterate on the live PR, not a draft in chat. Don't stage the body for sign-off.

## Before writing

Read the final diff against the intended base and check project guidance, product docs and release notes. Establish who uses the affected software, how it ships and what compatibility they're promised. An interface change shows what breaks, not who relies on it. Never invent consumers or infer none from missing evidence.

Read the repo's template, including its comments, and follow its structure. Use the repo's guidance to interpret each section, not what a similar heading meant elsewhere. Answer required sections as directed, no placeholders; ask if a required fact is missing.

Start with optional sections omitted. Add one only when a fact about this change answers the repo's question and matters to the reader's decision. Cut tangential details instead of moving them into the summary. Describe consequences of shipping, not implementation trivia or test logistics.

Keep requested evidence brief. State what was measured and what it demonstrates, no more.

## What the body is for

**Why does this diff exist?** When the why is obvious, stop after one sentence. Don't add a second to restate the diff. Otherwise give the problem or constraint, the approach and the one decision a reviewer would question in two to four sentences plus the issue link. Past a paragraph, name the reason — "the reviewer might wonder" isn't one.

- **Context, not completeness.** Cut surveys of alternatives, speculative compatibility arguments and taxonomies of neighboring concepts.
- **Describe the approach, never recap the diff.** "Moves retries into the client so callers stop double-retrying", not a file-by-file list.
- **Never narrate the dev journey.** No "tried X then Y", no "fixup after review", no changelog of iterations. State a decision as its current rationale ("uses Y because Z"), not as a fix-up story or a contrast with an earlier proposal — fix the stale doc instead of making the reader chase it.
- **Route nuance to where the reviewer meets it.** Only why the *whole* diff exists belongs in the body. Why one line reads as it does goes in a **code comment**; a point preempting a question about one hunk goes in a **PR review comment**. A thin body is usually finished, not incomplete.
- **Carry the causal chain with inline links.** Attach each link to its noun phrase so context rides along at zero length — the link replaces backstory, it doesn't add to it. Link to the thing's **canonical resource** (a flag to its flag page, a service to its catalog), not the PR that created it unless the PR *is* the canonical thing. Never a bare `#1234` or a trailing "Related PRs" line.
- **No process status.** No CI green/red, force-push notes, or self-review findings already fixed — the reviewer sees CI in GitHub.

## Decide: create or update

From the branch, run `gh pr view --json number,title,body,baseRefName 2>/dev/null`. If it returns a PR, this is an **update** — skip to [Update an existing PR](#update-an-existing-pr). Otherwise follow **Create**.

## Create

1. **Assess state.** `git rev-parse --abbrev-ref HEAD && git status --short && git remote get-url origin`. Extract owner/repo; get the default branch via `gh repo view --json defaultBranchRef --jq '.defaultBranchRef.name'`. If on the default branch, create a feature branch first.
2. **Commit.** Group changes into logical, atomic commits — one is fine if the change is cohesive. Subject lines under 72 chars, specific.
3. **Push.** `git push -u origin HEAD`. Don't merge or rebase the base branch just because it moved; update from base only on conflicts, failing checks, branch protection, or explicit request.
4. **Find the template.** Apply [Before writing](#before-writing).

   ```bash
   for f in .github/pull_request_template.md .github/PULL_REQUEST_TEMPLATE.md \
     docs/pull_request_template.md pull_request_template.md PULL_REQUEST_TEMPLATE.md \
     .github/PULL_REQUEST_TEMPLATE/*.md; do [ -f "$f" ] && echo "Found: $f"; done
   ```
5. **Detect chain-stacking.** When a project ships as a stack of dependent PRs, base PR k+1 on PR k's head branch, not the default branch, so the reviewer sees only what k+1 adds. Retarget to default only when PR k merges.

   ```bash
   default_branch=$(gh repo view --json defaultBranchRef --jq '.defaultBranchRef.name')
   if ! git merge-base --is-ancestor "origin/$default_branch" HEAD; then
     for ref in $(gh pr list --state open --json headRefName --jq '.[].headRefName'); do
       git merge-base --is-ancestor "origin/$ref" HEAD 2>/dev/null && echo "stacked on: $ref"
     done
   fi
   ```

   If stacked, pass `--base <stacked-branch>` to `gh pr create`; retarget after the upstream merges via [an API edit](#applying-edits).
6. **Write it.** Title: concise, following repo conventions (`feat:`, `fix:`). Link the issue if relevant. Skip boilerplate "Non-goals"/"Follow-ups"; mention exclusions only if omitting them would mislead. Append the GitHub Posting Protocol signature, never `Co-authored-by:`.
7. **Create** via [an API edit](#applying-edits): an app-native tool, or `gh pr create --draft --title … --body-file … --base <default>`. Draft is the usual default; drop `--draft` when the work is plainly finished. Display the PR URL.

## Update an existing PR

1. **Re-ground in the diff.** Never rewrite from memory or the old body.

   ```bash
   num=$(gh pr view --json number --jq .number)
   base=$(gh pr view --json baseRefName --jq .baseRefName)
   git fetch origin "$base"
   git diff --stat "origin/$base"...HEAD && git log --oneline "origin/$base"..HEAD
   git diff "origin/$base"...HEAD          # full diff; skim for surprises
   ```

2. **Rewrite from scratch.** Reapply [Before writing](#before-writing). Retitle if intent shifted. Preserve relevant context and requested evidence only after rechecking every claim against the final diff and current project context. Drop caveats resolved by later fixes.
3. **Apply** via [an API edit](#applying-edits).
4. **Don't touch unrelated state** — no new commits, rebase, base change, re-requested reviews, or close/reopen just because you're editing the body.

## Applying edits

Before posting, verify every claim in the title and body against the final diff and current project context.

Prefer an app-native PR tool if the session exposes one (GitHub MCP `update_pull_request`, or a host equivalent) — REST PATCH under the hood, no SAML or `read:org` scope. Write bodies to a git-local scratch file (`git rev-parse --git-path copilot-pr-body.md`) to dodge shell escaping, and include the signature block.

If there's no app-native tool, `gh pr create` / `gh pr edit --body-file` work — but `gh pr edit` routinely fails on the local token with an opaque `read:org` scope error. On that failure, PATCH directly (no extra scope):

```bash
jq -Rs '{body: .}' < body.md | gh api -X PATCH /repos/<owner>/<repo>/pulls/<num> --input -
```

The same pattern works for `title`, `base`, and `state`.

The Pull Request Authoring Gate fires on any PR mutation done this way — `gh pr edit`/`create`, `gh api …/pulls/…`, `curl` — even through bash. This skill must be loaded first; don't type the command and hope.

## Edge cases

- **No changes:** check for an existing PR; if unpushed commits exist, push and create.
- **PR already exists:** push new commits — it updates automatically.
- **On the default branch:** create a feature branch first.
