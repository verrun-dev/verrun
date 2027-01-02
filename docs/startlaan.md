# Two verified changes in Startlån

[Startlån](https://github.com/verrun-dev/startlaan) is a Kotlin and React example with eight Maven
modules. Its case list used to load complete cases, including the journal, to return six fields.
The refactoring had to preserve the response, the order of cases and the access rules for applicants
and municipal staff. A separate feature added a worklist for each municipality.

Warp operated the terminal. Verrun planned each request, coordinated the coding agents, verified
each commit and checked the two parts together. Each request returned one local branch with two
commits. The developer approved local checks for each part. Neither run merged the branch.

## Try it from the repository root

Use a trusted checkout containing the exercises, with the project's Java 21, Maven, frontend tools
and Docker prerequisites available. At an interactive terminal on beta 6 or later, choose one request.

```sh
verrun refactor oppgaver/02-lesemodell.md
```

For a separate feature exercise in a fresh checkout, run
`verrun feature oppgaver/05-arbeidsliste.md`. The two exercises are independent.

Verrun can use the Markdown heading as the name. Review the proposed branch, scope, proof and budget.
Commit the shared build settings if prompted. See the [plan and permission choices](guide.md#let-verrun-split-a-larger-request).
Use `verrun status` in the original checkout to follow progress. If the command stopped, run
`verrun feature --resume` and review the saved checkpoint.

## What the refactoring delivered

The recorded run used development build `4d5e7f9b` (0.8.0b5) in Warp. The developer chose a shorter
branch title with `--name "Lesemodell med bevaring"`. Verrun returned two commits on
`verrun/lesemodell-med-bevaring` and kept the original checkout at `fac33c37eb5c`.
Eight files changed across domain, persistence, application and app.

| Part | Commit | Evidence from that build | Model calls |
| --- | --- | --- | --- |
| Add a read port and projections | [`cab5d5dd5759`](https://github.com/verrun-dev/startlaan/commit/cab5d5dd57594b8e350669883d13a4402759ddf8) | PRESERVE, 51 tests, approved | 8 |
| Connect the service and API | [`96e8a12ed213`](https://github.com/verrun-dev/startlaan/commit/96e8a12ed2139c6cd4c0e074f3aa791fe11be3ff) | PRESERVE, 54 tests, approved after one correction | 11 |

The second part started from the first commit. Its tests exercised the new projections against
PostgreSQL, including empty results. They checked for one six-column query per lookup. API tests
checked the exact case list for each role, excluded other municipalities and applicants, and checked
that the detail view kept its journal and version. The first part alone did not exercise the new queries.
The test counts overlap across builds.

After the tests passed, a security reviewer marked a finding as blocking despite an overall approval.
Verrun required a correction. The change documented the caller's responsibility to supply keys from
the active profile. Verrun repeated the checks and reviews. The final Maven check passed on the
combined tree at `96e8a12ed2139c6cd4c0e074f3aa791fe11be3ff`.

The run used 20 model calls including one for planning. The developer confirmed local builds for
each part. There were no resumes. No separate acceptance program ran, and no latency was measured.
The run demonstrates this specific change and its checks. A new run can produce different commits,
call counts and results.

In the checkout that recorded this run, inspect the receipt and the exact diff with

```sh
verrun report verrun/lesemodell-med-bevaring
git --no-pager diff fac33c37eb5c..96e8a12ed213
```

For a new run, use the branch and commit IDs from its own report. The report stays local.

## What the worklist delivered

In a separate checkout at `ab2d747fe312`, the operator ran
`verrun feature oppgaver/05-arbeidsliste.md --name "Bedre saksoversikt"` with the same
development build. The request covered the Kotlin service and HTTP endpoint. The OpenAPI
description and React UI were outside its scope.

| Part | Commit | Evidence from that build | Model calls |
| --- | --- | --- | --- |
| Select and order cases for the officer's municipality | [`40439992d69b`](https://github.com/verrun-dev/startlaan/commit/40439992d69bd854bed2a54b655dac6b3c92ba3f) | GREEN, 55 tests, approved after one correction | 11 |
| Expose the worklist at `GET /api/cases/worklist` | [`6db85f1961ff`](https://github.com/verrun-dev/startlaan/commit/6db85f1961fffc46832220ddb410ec2d7e03bd6d) | GREEN, 57 tests, approved after one correction | 12 |

The API change started from the service commit. Verrun recorded 25 model calls including two
for planning. The combined checks passed on `6db85f1961fffc46832220ddb410ec2d7e03bd6d`.
Verrun returned `verrun/bedre-saksoversikt` and left the original checkout at its starting revision.
Both reports record zero part stops. The operator still had to answer build questions.

In the original checkout, inspect the whole request with one command.

```sh
verrun report verrun/bedre-saksoversikt
```

The [local report](guide.md#one-receipt-for-the-whole-request) includes the brief and links to
the specification, plan, summary and review for each part. These documents stay in the checkout
that ran the request. Cloning the example project does not copy them.

### An independent check of the worklist

The pilot did not include a separate acceptance program. We ran a separate MockMvc test with
PostgreSQL and Kafka in Testcontainers using the beta 6 wheel from `1017202`. The same test
file ran in two clean copies. On the starting commit it failed with HTTP 404 for the missing
endpoint. On the delivered commit all 58 tests passed, including the extra test and four Vitest
tests. No tests were skipped.

The test switched between officers in Trondheim and Bergen and checked that an applicant got
HTTP 403. It checked the exact response fields, counts and ordering, including tied timestamps
and a reply entered later with an earlier timestamp. Two consecutive reads left the case, journal,
detail response and original case list unchanged in the test.

## Rechecking PRESERVE with beta 6

We repeated the checks with the wheel built from `a175f1d`, Java 21 and Docker. For each part we
put just its new test files on its parent commit in a fresh checkout. In another checkout we used
the complete part commit. We compared the test files against their Git blobs and ran
`verrun check --json` in all four copies. These checks made no model calls.

| Part | Parent with the new tests | Complete commit | JVM tests in each build | Vitest tests in each build |
| --- | --- | --- | --- | --- |
| F001 | `fac33c37eb5c` | [`cab5d5dd5759`](https://github.com/verrun-dev/startlaan/commit/cab5d5dd57594b8e350669883d13a4402759ddf8) | 47 | 4 |
| F002 | [`cab5d5dd5759`](https://github.com/verrun-dev/startlaan/commit/cab5d5dd57594b8e350669883d13a4402759ddf8) | [`96e8a12ed213`](https://github.com/verrun-dev/startlaan/commit/96e8a12ed2139c6cd4c0e074f3aa791fe11be3ff) | 50 | 4 |

All four Maven builds passed with zero failures, errors or skips. Each pair had matching report
filenames and test counts per group. F001 added `CaseStoreSelectionIT`. F002 added
`CaseOverviewReaderIT` and `CaseListApiIT`. This confirms that the same tests passed before and
after each change for the cases they exercise. It does not establish coverage of every code path.
