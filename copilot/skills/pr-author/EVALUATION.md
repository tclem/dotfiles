# Evaluation

## Product context and optional sections

[Pinned `eval-skill` v1](https://github.com/tclem/agent-retro/blob/149fc4430c5066b002442f704b2a124eb1f12a0c/docs/skill-eval-v1.md), `gh agent-retro` 0.1.1, behavior mode. Both variants used `gpt-5.6-sol` (low effort author, medium effort blind judge), two trials per case, seed `20261216`, offline `view`, `rg`, `glob`. Target improvement threshold 0.20; no growth allowed. Frontmatter unchanged.

| Variant | SHA-256 | Chars | Target | Sentinel | Hard assertions | Decision |
|---|---|---:|---:|---:|---:|---|
| baseline | `8c4c324a0ea41d178fdb4e2a3420bc5dbea4e6a7319b3a196a39377f8f21ca09` | 7,896 | 1/4 | 2/6 | 5/10 | reject |
| purpose | `0f7d3073aa129c1bea9d437de2221d523e7df0d210a0fde971ed54585021ecff` | 7,727 | 4/4 | 6/6 | 10/10 | select |

Synthetic targets: `preview-bundle-refresh` checked that the draft scoped breakage to the known caller, reported the corrected comparison and omitted irrelevant sections. `untracked-library-callers` checked that an empty search didn't become a claim about downstream usage.

Sentinels: `template-local-meaning` used a publishing template where Dependencies asks for font credits. Both selected drafts supplied the typeface and license and omitted an inapplicable section. `invoice-canary` retained the migration, rollout switch, monitoring action and data-loss risk. `stale-link` stayed at one sentence.

An earlier generic draft moved tangential details into the summary and kept test logistics as a shipping concern. The selected rule drops those details without prescribing what any heading means. All 20 drafts and ten judgments parsed.

## Key decision and brevity

Pinned `eval-skill` v1 at `tclem/agent-retro@149fc4430c5066b002442f704b2a124eb1f12a0c`, run with `gh agent-retro` 0.1.1; behavior mode; `gpt-5.6-sol` author and blind judge, low effort, two trials per case, seed `20261119`.

Cases: target `pr-body-key-decision-target`; sentinels `pr-body-obvious-fix-sentinel` and `pr-body-no-journey-sentinel`. Evidence is synthetic and contains no private transcripts, repository details, or pull request content.

| Variant | SHA-256 | Chars | Target | Sentinel | Hard assertions | Decision |
|---|---|---:|---:|---:|---:|---|
| baseline | `2bc3c79cbd4c6a6213d9d8928364c1851d7ce81d95b18b84f9801a02ba5c2006` | 7,920 | 0/2 | 3/4 | 6/6 | reject |
| selected | `8c4c324a0ea41d178fdb4e2a3420bc5dbea4e6a7319b3a196a39377f8f21ca09` | 7,896 | 1/2 | 4/4 | 6/6 | select |

The selected candidate lets a body carry the problem, the approach, and the one decision a reviewer would question, and still keeps an obvious fix to one sentence. Baseline bodies dropped either the approach or the reason the design held. The judge returned malformed output for the first target trial, which left both variants unscored there.

One diagnostic run before selection failed on case bugs: `Validation` matched inside "invalidation" and `##` normalized to an empty needle. That run also showed the first candidate padding the obvious fix with a sentence that restated the diff, which the selected wording fixes.
