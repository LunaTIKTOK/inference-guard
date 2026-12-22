# CrewAI memory recall: timezone regression

[Upstream issue #11249](https://github.com/crewAIInc/crewAI/issues/11249) · [Base commit](https://github.com/crewAIInc/crewAI/commit/0a5b1bad5a4eece99d6e1c5b3ecba3bf2f727c20)

CrewAI can return an empty memory result when an ISO timestamp includes a UTC offset. The comparison used a timezone-aware cutoff against naive UTC memory records; the caught TypeError discarded the search result.

This focused candidate converts aware cutoffs to naive UTC once before filtering. It preserves the inclusive boundary, microsecond precision, existing caller/inferred-cutoff precedence, and naive timestamp behavior. It converts a terminal ISO `Z` to `+00:00` for Python 3.10 parsing compatibility.

## Reproduced results

Actual `RecallFlow.kickoff()` with deterministic embeddings, fake storage, mocked query analysis, and external network blocked (Windows loopback only for asyncio's socketpair).

| Snapshot | Timestamp cases |
| --- | --- |
| Unmodified main | 2 passed, 5 failed with naive/aware comparison TypeError |
| Candidate | 7 passed |

Verified on Windows Python 3.13, CrewAI and CrewAI Core source from the base commit, and release 1.15.54 dependencies in an isolated environment. No paid model or production data was used. Separate GPT-6.3 Astra review approved this narrow candidate. The underlying source has two existing lint findings unrelated to this patch; no unrelated changes were made.

## Reproduce

1. Check out the pinned upstream commit in a disposable clone.
2. Set up its test environment using the upstream contribution guide.
3. Copy `test_recall_flow_timezone.py` to `lib/crewai/tests/memory/`.
4. Run the regression test, then apply `timezone.patch` with `git apply` and repeat.

```sh
uv run pytest lib/crewai/tests/memory/test_recall_flow_timezone.py -n 0
```

On Windows, if pytest-recording blocks asyncio's internal socketpair, permit only loopback with `--allowed-hosts='^127\.0\.0\.1$,^::1$'`; retain the upstream external-network blocking flag.

## Limitations

Python 3.10 compatibility is by inspection, not a tested matrix. This test covers naive UTC stored records, positive/negative offsets, Z and explicit cutoffs. Aware stored records, malformed filters, real storage backends and the full test suite are outside this narrow regression. No upstream pull request or merge is claimed.

## Attribution

CrewAI is MIT-licensed; its license is included. Candidate and tests were written with GPT-6.3 Astra assistance and independently executed and reviewed. An upstream PR must disclose AI assistance and carry the required `llm-generated` label according to CrewAI's contribution rules.
