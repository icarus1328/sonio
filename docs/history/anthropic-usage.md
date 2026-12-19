# Calls that Sonio made to Anthropic

Written on 19 December 2026 from Sonio's own database. Times are UTC. Cost is worked out with the list prices in `backend/src/aep/model_runtime/prices.py`; what Anthropic charged is on your account page and is the number that counts.

| Started | Project | Agent | Model | Calls | Input tokens | of which read from cache | written to cache | Output tokens | Cost at list price | Each call recorded |
|---|---|---|---|---|---|---|---|---|---|---|
| 18 Dec 17:42 | Phase 0 notes API | lead | claude-fable-5-1 | 6 | 42,674 | 0 | 0 | 3,654 | $0.61 | no, totals only |
| 18 Dec 17:43 | Phase 0 notes API | verifier | claude-fable-5-1 | 5 | 23,795 | 0 | 0 | 2,248 | $0.35 | no, totals only |
| 18 Dec 19:14 | Eval failing-test fable-5-2 | lead | claude-fable-5-2 | 3 | 20,657 | 0 | 0 | 1,440 | $0.22 | no, totals only |
| 18 Dec 19:14 | Eval failing-test fable-5-2 | verifier | claude-fable-5-2 | 11 | 92,169 | 0 | 0 | 5,488 | $0.96 | no, totals only |
| 18 Dec 19:15 | Eval feature fable-5-2 | lead | claude-fable-5-2 | 13 | 180,186 | 0 | 0 | 8,733 | $1.79 | no, totals only |
| 18 Dec 19:17 | Eval feature fable-5-2 | verifier | claude-fable-5-2 | 6 | 76,966 | 0 | 0 | 4,881 | $0.81 | no, totals only |
| 18 Dec 19:18 | Eval stack-trace fable-5-2 | lead | claude-fable-5-2 | 6 | 48,673 | 0 | 0 | 2,629 | $0.49 | no, totals only |
| 18 Dec 19:18 | Eval stack-trace fable-5-2 | verifier | claude-fable-5-2 | 3 | 19,523 | 0 | 0 | 3,130 | $0.28 | no, totals only |
| 18 Dec 23:12 | Eval add-feature fable-5-2 | lead | claude-fable-5-2 | 8 | 101,333 | 84,058 | 17,257 | 7,743 | $0.50 | yes |
| 18 Dec 23:14 | Eval add-feature fable-5-2 | verifier | claude-fable-5-2 | 8 | 146,227 | 118,924 | 27,285 | 9,074 | $0.66 | yes |
| 18 Dec 23:15 | Eval fix-failing-tests fable-5-2 | lead | claude-fable-5-2 | 3 | 22,099 | 17,953 | 4,138 | 1,772 | $0.12 | yes |
| 18 Dec 23:16 | Eval fix-failing-tests fable-5-2 | verifier | claude-fable-5-2 | 6 | 44,629 | 36,003 | 8,612 | 3,535 | $0.23 | yes |
| 18 Dec 23:16 | Eval fix-from-stack-trace fable-5-2 | lead | claude-fable-5-2 | 6 | 48,859 | 43,664 | 5,181 | 2,323 | $0.15 | yes |
| 18 Dec 23:17 | Eval fix-from-stack-trace fable-5-2 | verifier | claude-fable-5-2 | 7 | 66,559 | 55,170 | 11,373 | 3,749 | $0.27 | yes |
| 18 Dec 23:25 | Eval task-board fable-5-2-task-board | lead | claude-fable-5-2 | 38 | 1,618,380 | 1,505,236 | 113,064 | 55,023 | $3.63 | yes |
| 19 Dec 00:25 | Eval task-board fable-5-2-task-board | verifier | claude-fable-5-2 | 36 | 1,331,273 | 1,280,207 | 50,992 | 16,971 | $1.45 | yes |
| 19 Dec 00:28 | Eval task-board fable-5-2-task-board | lead | claude-fable-5-2 | 17 | 1,045,593 | 962,609 | 82,948 | 41,376 | $2.68 | yes |
| **Total** | 17 agent runs | | | **182** | **4,929,595** | **4,103,824** | **320,850** | **173,769** | **$15.21** | |

## What this total does and does not cover

- The first 8 runs are from before Sonio recorded cached input. Their input is priced in full here ($5.52 together). Anthropic cached most of it, so the real charge for them was lower; on the later runs of the same tasks the charge was about 40% of the full price.
- 1 message in the Requirement Generator was answered by claude-fable-5-1. Sonio does not record tokens for these messages, so it is not in the total.
- Calls that failed and were tried again by the gateway are not rows of their own. A failed call is not charged for output, and for input only if Anthropic accepted it.
- Listing the models of the provider and the short check when a key is connected are not recorded. Listing is free; a check is a few tokens.
- Runs of a project that was deleted afterwards are still here: agent runs are kept. Nothing was found that would have been lost that way.
- No model benchmark ran on an Anthropic model: the nine recorded benchmarks were all on local models.
- The tests use no cloud provider; their cloud models are scripted.
- Since 19 December 2026 no Anthropic key is stored in Sonio and no cloud provider is connected.
