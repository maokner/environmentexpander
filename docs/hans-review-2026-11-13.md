# Review against Hans's November 11 guidance

Reviewed November 13, 2026 against the [4:33 PM Granola transcript](https://notes.granola.ai/d/514e3b79-b4a8-4d93-a58d-3f10b4299f4e), application code, optional training scaffold and frozen generated artifacts.

## Alignment

Hans specified the gateway model name `deepseek-flash` at 2:38-2:56.
At 13:23-13:57 he asked for environment/backend code and reuse of existing training frameworks.
Matt said he would investigate before Friday and try to generate data, without promising a finished training setup.
The longer, harder, cross-domain task discussion at 8:52-12:26 concerned Xuzhong's task-generation pipeline.
These small additive environment pilots do not complete that separate goal.

The two reviewed threads delivered gateway support, actual DeepSeek-written retail and airline expansions, and an investigation recommending the lab's existing trainer or provisionally TRL.
The environment-generation workflow follows Matt's subsequent instruction to inspect generated data before separate reference-model testing.
No replay or solver was run on these pending-review environments during this review.

## Findings fixed

1. The training admission helper originally bound review and solver assertions only to the initial database hash.
   A policy or checker change could therefore leave those assertions apparently valid.
   `bundle_digest` now binds all five artifacts plus task identity, lineage, split, seed and generator/tool/verifier revisions.
   Tests reject stale approval and stale solver evidence after policy changes.
2. The optional adapter duplicated the runner's public prompt and could drift into a different protocol.
   Both now call `episode_prompt`, with an equivalence test.
3. The top-level plan still presented the November 11 scope as current.
   It now separates the November 13 work from that historical presentation, and the framework investigation identifies the generation pin separately from its inspected release pin.
4. The generated outputs lived only under ignored `runs/`.
   The standalone demo now packages inspectable additions and a frozen evidence archive, including original/expanded databases, logs, tasks, tools, policy and license.

## Evidence checked

- All 40 manifest file-byte hashes match.
- Both custom audits pass when rerun on original records plus generated additions.
- Expanded state equals an additive merge, and every original record is unchanged.
- Upstream database schema validation passes in the isolated Python 3.13 runtime.
- Original snapshots and selected tasks exactly match the pinned maintained tau checkout.
- Retail adds six customers and twelve orders; airline adds six customers, six flights and six reservations.
- The six generation batches each passed on their first attempt.
- Application tests passed 99 cases; the expanded optional scaffold passed 20 synthetic tests.
- Ruff lint/format and whitespace checks pass.
- Desktop and mobile browser checks cover all twelve customer selections, both domains, valid inputs, four damaged-input controls, JSON dialogs and horizontal overflow.

## Remaining limits

These are two domains of one benchmark, with unchanged source tasks.
Repeated identity/address patterns and limited pilot scenario coverage remain visible in the demo.
Schema and accounting checks do not prove realism, task solvability, useful difficulty or training readiness.
Human approval, known-solution replay and independent fresh-model testing remain next steps.
The optional adapter uses the older original tau-bench derived retail scenario; it does not implement AppWorld or the maintained tau rollout lifecycle.
The container worker, dependency lock, authenticated publishing, tokenizer masks and actual trainer execution remain unimplemented.
The earlier six-task rental gateway pilot generated solutions for a deterministically expanded environment and remains separate evidence.
No model inference, training, container launch or compute provisioning was needed for this review.
