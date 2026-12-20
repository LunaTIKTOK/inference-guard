# Ten open-source projects, one at a time

These are proposed bets, not ten completed repos or novelty claims. Build the
smallest useful tool, test against a plain baseline, and stop if the extra layer
does not help. All public examples use invented or explicitly public data.

| Order | Problem | Minimum credible result |
| --- | --- | --- |
| 1 | **Inference reliability** | Bound time and attempts, preserve routing permissions, and show which real failure classes can and cannot recover. |
| 2 | **Duplicate public payments** | Invoice preflight matches purchase order, receipt and ledger; an independent reviewer reproduces duplicate flags without access to payment actions. |
| 3 | **Authority changes mid-workflow** | A delegated action is checked against current scope and revocation at execution, not approval time alone. Compare with a conventional backend. |
| 4 | **Ambiguous external writes** | After an API times out following a simulated commit, recover the original effect without issuing it again. Prove where the provider cannot support that guarantee. |
| 5 | **Agent work acceptance** | An independent party re-runs the exact frozen check against the exact deliverable. Compare review time and false accepts with ordinary evidence packets. |
| 6 | **Policy and form drift** | Replay the same dated cases against old and new source rules; surface the decisions that changed and the specific rule behind each. |
| 7 | **Cost overruns across agents** | Reserve and reconcile a shared budget under concurrent tasks and ambiguous billing, with no silent double-spend in the test ledger. |
| 8 | **Privacy-aware workflow replay** | Reproduce decisions from minimal evidence while showing which omitted facts make a case impossible to verify. No private raw data in releases. |
| 9 | **Fair, measurable intake automation** | Benchmark bilingual document intake on hand-labeled fixtures; route incomplete or ambiguous cases to staff rather than rejecting them. |
| 10 | **Physical-world forecast validation** | Test whether soil and water measurements improve future predictions over weather and persistence baselines, holding out seasons or plots. No causal or carbon-credit claims from prediction alone. |

Projects 3 and 5 already have Petit Lapin prototypes. Reuse and improve them
rather than publishing renamed copies. Project 2 is the next build; only project 1
is being implemented here.
