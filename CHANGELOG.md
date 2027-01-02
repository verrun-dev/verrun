# Changelog

## Unreleased

## 0.8.0b8 (beta 8), 2027-01-02

- Preserve Python dunder filenames such as `pkg/__init__.py` in `verrun show` and `verrun show --plan` by skipping Glow for documents that contain them.
- Run pytest in existing flat repositories, with root modules alongside tests/ or with both root and directory tests. Review the proposed files and checks before accepting.
- When Python tests are missing, init shows flat and src/ pytest examples alongside the unittest suggestion.
- Approve local checks with a lower model call limit at the terminal using `y 7`. The limit includes earlier calls for the task and applies only to the current part of a plan.
- A planner correcting a read-only test citation now sees which configured checks can collect its report. The same scope and evidence checks still apply.
- Test writers receive the missing test diagnostic without a private GREEN evidence path, including on resume. The local build record retains the path.
- An empty Antigravity result after a denied file read now reports a permission failure and avoids an automatic retry. This provider change can require [fresh approval on open tasks](README.md#upgrading-with-open-tasks).

## 0.8.0b7 (beta 7), 2026-12-31

- Maven setup can select a unit test in each strict dependency during RED. Review older standard filters with `verrun init --review-checks`. A dependency with no selected tests now gets setup advice before another test writer call.
- Verify Kotlin `internal` tests reported with the module suffix in JUnit XML. Existing tasks may need [fresh approval after upgrading](README.md#upgrading-with-open-tasks).
- Plans may cite an existing test alongside a configured check that covers it. The citation grants no permission to edit the file.

## 0.8.0b6 (beta 6), 2026-12-31

- The plan and final review schemas require security defects to be marked as blocking. A provider that still flags a note as a security defect continues to block approval.
- Resume from the original checkout after an interruption between final approval and the local commit. Confirm that commit separately without repeating the approved part's model calls.
- A soft hyphen within a word in a generated part description no longer costs another planning call. Paths, identifiers and evidence still require strict validation.
- The task summary states when characterisation tests passed on both the original and approved code, using matching saved PRESERVE results.
- Confirm the managed plan and first pending local build together. Each later part asks separately before it can run newly generated code with your permissions.
- Resume an owner-interrupted first check or build prompt in a later part without repeating integrated work. Keep unknown model outcomes and direct queues blocked.
- Keep the original request open when a shared settings commit is still missing after an early confirmation.
- Describe characterisation and baseline checks for PRESERVE and show a RED check only when required.
- When no tasks remain open, show the last recorded managed delivery and a command to inspect its report.
- Show the last observed part and stage in the original checkout during a managed run, including waits for terminal build permission. Call totals still update at checkpoints.
- Check explicitly selected offline Java tools before planning ordered milestones or a required acceptance check. Warn when isolated checks may need access to the host Docker socket.
- Identify the running engine in doctor and show its location on settings compatibility errors so you can check for another installation before editing verrun.toml.
- Show the title and planned branch for multi-part features and refactorings. Use an unambiguous branch name in resume and report hints and label the stable request ID separately.
- Keep existing shared settings and permissions. Frontend classification and the security review schema change the approval rules. Finish previously approved parts with the original engine or [review upgrade steps](README.md#upgrading-with-open-tasks) before continuing.
- Identify each private part by title and ID, explain when its saved specification can avoid a call and omit the single-task skip hint during managed checks.
- Continue the original request after setup without suggesting a second task. Show the name and any explicit PRESERVE requirement before the planning call.
- Show the project's available roles directly at first request and let the owner choose other providers with `b` before subscription consent.
- Explain Docker and Testcontainers failures before private builds spend model calls, and keep the stop visible in status and report until the next attempt.
- Defer optional display tools and diff viewer selection during setup for a first feature or refactoring.
- Show the confirmed verification requirement in each managed build prompt and point interrupted users back to the whole plan in the original checkout.
- Mark open plans based on a different commit in list, status and report so repeated titles are easier to distinguish.
- Honor explicit PRESERVE requests in new refactoring plans, show the required proof before approval and keep it through refinement, resume and delivery. Existing saved orders retain their original requirements.
- Resume a managed feature or refactoring by title, branch or ID with `verrun resume`. The same plan and terminal confirmation apply.
- Let trusted interactive feature and refactoring plans run without offline Java tools by requesting a separate local build permit per part. Unattended queues still require isolation.
- Offer setup again after an interrupted first request and show the exact shared files to commit before private planning.
- Ask once more if a terminal sends Ctrl-A before a yes at feature planning, launch, resume or build permission. Only a fresh affirmative answer grants permission.
- Keep recovery instructions in the original feature checkout and check isolated parts for unresolved model calls under lock on every supported build system.
- Resume a confirmed owner pause or a failed build environment check in the original feature checkout. Stop before confirmation if a model call has an unknown outcome.
- Point to baseline approval when a change to build checks invalidates a task's approval.
- Give managed features readable local branches and use a name, slug or ID to inspect or resume them. Use `--name` to override the title or `verrun rename FEATURE_ID "Title"` to change the local label.
- Detect staged npm frontends in Maven modules, check Node.js and npm during setup, and require a separate Vitest report when Maven runs the UI tests. Existing projects can review the new settings with `verrun init --review-checks`.
- Print the combined report path after delivery and count separate build permission questions across resumes independently of recorded stops.
- Use the recorded reason for a refinement retry when selecting local reminders for future work. Ignore older retries whose cause is unknown.
- Generate the optional Kotlin Spring Boot price lookup with [httpkt](https://github.com/httpkt/httpkt) 1.2.0 and test a stalled response body with WireMock.
- Document the [two Startlån deliveries](docs/startlaan.md) with independent follow-up checks and consolidate the remaining beta work in the [roadmap](docs/ROADMAP.md).

## 0.8.0b5 (beta 5), 2026-12-31

- Keep existing project settings and one-command permission limits. [Check upgrade steps for open tasks](README.md#upgrading-with-open-tasks).

- Show the next part and starting release when resuming after an upgrade. Stop before spending calls on incompatible approvals and recheck the saved order and permissions after confirmation.

- Resume compatible private orders across releases, including recognised beta 1–4 settings. Keep readiness tied to the exact engine and recheck each delivery.

- Keep approvals across future version-only updates. Beta 5 changes the approval rules once, so earlier approvals still need review.

## 0.8.0b4 (beta 4), 2026-12-31

- Show workflow, minimum test evidence and scheduled approvals before starting or resuming a managed feature.

- Offer setup inside the first interactive feature or refactor request and check for committed shared settings before spending a private planning call.

- Preview and choose a checkout workflow once with `verrun config workflow`. Apply it across private feature parts while retaining risk escalation, team verification and approval requirements.

## 0.8.0b3 (beta 3), 2026-12-30

- Reuse fixed, role-specific guidance from corrections in related completed tasks, including across private feature runs. Keep shared rules owner-approved.

- Track a managed feature or refactoring as one local task. Keep a combined receipt, per-part documents and all planning and delivery calls across resumes.

- Catch incompatible proof requirements before planning and apply the team minimum to every managed part, including small milestones.

- Avoid a repeat model call when the refiner also lists a proposed new file as an existing input. Automatic runs still validate the full write scope.

- Start a feature or refactoring at an interactive terminal without `--auto`. Build permission, team approvals and limits still apply. Use `new` for step-by-step work.

- See compatible pipelines and required approvals with `verrun config profile`. Choose `flow`, `standard` or `strict` locally, or restore team settings with `team`.

## 0.8.0b2 (beta 2), 2026-12-30

- Explain how to fix milestone order and changelog dependencies before retrying a plan.
- Detect conflicting manual changelog edits before starting a private plan. A strict project can still reserve release notes automatically.
- Keep numbered, dependent milestones separate in English and Norwegian requests. Check that the plan preserves their order even when a milestone needs several parts.
- Track earlier file owners when parts share files. Markdown drafts and generated plans now use the same dependency checks.
- Choose a committed acceptance program once with `verrun config acceptance FILE`. New managed plans show it for confirmation, including plans with one part.
- Continue the only unfinished multi-part run from its original checkout with `verrun feature --resume`. If several match, choose by ID.
- Start a refactoring with `verrun refactor SPEC.md` or a quoted request. Large changes use the same private plan and verification steps as features.

## 0.8.0b1 (beta 1), 2026-12-30

- Follow a real Maven feature in the README from project setup through interruption, resume and three verified local commits.

- Stop a terminal evidence exception if its saved task changes while you answer. Check the registered findings again before creating the commit.

- Record engine and prompt details for terminal evidence exceptions. Keep prompt wording out of the policy hash shown by `--version-details`.

- Add an opt-in binary check for compiled Java and Kotlin consumers and public JVM descriptors on the classpath.

- Use a fresh copy of the explicitly supplied offline Maven repository for a managed feature’s combined checks.

- Compose Markdown features into checked parts in a private clone, including an approved new module and its requested milestones. Resume with `feature --resume KEY`.
- Check requested acceptance evidence against the proposed tests and configured build checks before approval.
- Give planned GREEN writers independent source copies. Combine their changes for the first build and route confirmed test-local compiler errors to the test writer.
- Keep repository-local Git authorship for unsigned batches and module creation. Show specific recovery commands for signing and review stops.

- Add Verified Run as a co-author of candidate and feature commits by default. Use `git config verrun.coAuthor false` to opt out.
- Respect Git commit signing for local deliveries. If signing fails, unlock the key and retry without another model call.

- Reserve terminal `approve ID` exceptions for declared external requirements with matching structured findings, passing GREEN and independent security approval. Keep UNVERIFIED in the receipt and local commit.
- Reuse recent baseline evidence before a task only when the working copy, checks, policy and tools still match. Explicit and integrated checks still build.
- Read Markdown specifications directly in `feature` and `new`, and allow reuse of a cancelled task's title with a fresh task ID.
- Identify the running engine and policy in terminal version output or with `--version-details`.

- Give a stopped test writer one observation with `resume ID --retry-agent --test-feedback "…"` and show both sides when a new test remains disputed.
- Return a confirmed Maven type error in a new GREEN test to its writer with the compiler location, preserving production edits and all required reviews.
- Return a disputed test created by this task to the test writer once before the first GREEN implementation. Keep the approved scope and plan.
- Let a planner request an existing JVM build file after refinement. The owner still decides before any write.
- Answer an open question with `verrun refine ID --answer "…"` on the same task, keeping the original request and previous answers.
- Show the refiner which existing JVM build files can be proposed alongside source edits for owner approval.
- Recheck changelog entries against the archived diff after integration. Show the commit command when a queue part was approved without a commit.
- Record the selected gates and actual checks in task summaries, JSON status, commits and integrated feature checks.
- Opt into matching pre-existing skips with `[strictness] allow_skipped_tests = true`. Every report group must still run tests.
- Keep selected gates in a prepared feature without copying consent. Check the pinned file lists on direct resume before saving a new specification.

- Set team approval points and opt into a flow, standard or strict profile with per-gate overrides. Local settings can tighten team requirements.
- Lock the owner's acceptance directory, including nested helpers, during feature preparation, integration and final checks.

- Check a prepared feature’s exact file lists before replacing its request, allow one budgeted correction, and show automatic integration in the queue.
- Tell the refiner exactly where to put the full specification and distinguish a missing task ID from a size or redaction error.
- Let the last part of a refactoring plan list `deletes` with `verrun feature --plan PLAN.json --kind refactor`. The files are pinned, and no other part can delete.

- Interactive `init` and `setup` explain when to type `y` or `yes`, what Enter declines and which permissions were saved for the selected providers.
- Start a feature with `verrun feature "…"` or supply Markdown with `verrun new feature --file request.md`. All task kinds accept `--file`.
- Draft a validated plan offline with `verrun feature --file REQUEST.md --draft-plan PLAN.json` from [Markdown sections and file lists](docs/draft-plan.md).
- Preview a multi-part feature or refactoring with `verrun feature --plan plan.json`, run its pinned order in an independent clone and verify it with `verrun check --integrated PIN`.
- Recognize a local Maven parent's explicit Failsafe goal pair when a child activates it without overrides. Require both unit and integration reports for that module.

- Choose your own approvals during an interactive `--auto` run with `--ask-at scope`, `--ask-at plan` or `--ask-at final`. Repeat the option to combine them.
- With `[strictness] review = "none"`, the owner can personally review ordinary low-risk changes after GREEN. Security and deep tasks still require both model reviews.
- Hide credentials split by control characters in failure messages for disputed or changed tests.
- In a preserve task, reject an impossible test move during refinement when Verrun can already prove a conflict, such as a renamed test method.
- Allow two test classes to move into one when only one of them uses an unchanged test helper.
- Distinguish earlier approvals from current ones in `verrun status` when an open task needs a new baseline.
- Allow code and documentation tasks in projects with more than 32 OpenAPI contracts. When reference traversal hits a limit, select up to eight contracts by path and proximity.
- Keep files named by rejected OpenAPI contracts read-only. If a reference is unclear or traversal exceeds a limit, stop YAML and JSON changes and explain why.
- Require proof that inherited Python tests ran when the same change adds their support module, including tasks that start with a failing test or preserve behaviour.
- Prefer repository lessons that cover more of the task’s files when equally relevant lessons compete for space.
- Keep a matching lesson current when it falls outside the prompt budget. Saving the match adds no use unless a model saw the lesson and returned a validated answer.
- Preserve narrow spaces in numbers when showing the approved requirements.
- Label the model’s assessment in `SUMMARY.md` and remind you to compare each requirement with the diff after an automatic run.

## 0.7.0b1 (beta 1), 2026-12-30

- Check a feature across several task branches with `verrun check --together F001 F002 --acceptance acceptance/whole.py`. Commit the acceptance file outside the workspace before starting the first task. The command checks the listed deliveries, rebuilds the combined source and runs your acceptance check in a fresh clone.

- Keep tests that failed before a fix under their original names when a reviewer asks the test writer for changes.
- Return repeated decisions to the owner during plan review and let reviewers flag an unnecessary file without requesting permission to edit it.
- When only Verrun’s rules change, keep the saved work on an open, ready task until the owner approves a new baseline. Earlier approvals cannot be used under the new rules.

### Included from the 0.6.0b1 integration build

- After a quick test failure, suggest resuming at a terminal for full checks instead of repeating the same automatic check.
- If a failed GREEN sends the same code back for new test changes, show the earlier failure at final review and leave final approval to you, even with `--auto`.
- When moving Java or Kotlin tests between modules, check that copies of the test helpers they use still perform the same checks.
- Check for inherited tests in new Python test files, including base classes in other project files, when verifying a build or reusing its report.
- Respect changes to the lessons setting when retrying refinement after a missing permission, and hide the final review hint if you turned lessons off during the run.
- Run `verrun lessons` to see saved rules, when they apply and which completed tasks have suggestions waiting for review.
- Compare acceptance criteria from the approved specification with the final diff. Verrun lists them separately from the checks that passed.
- Parallel tasks can add release notes under Unreleased or [Unreleased] without blocking a source dependency. Verrun still checks every approved line.
- In a reading-only project, setup asks for missing permissions and lets you withdraw saved permissions by name.
- Only report that tests failed before the fix when Verrun accepted the test evidence. A check named CREDIT no longer counts as RED.
- Remind test writers to restore missing additions on retry. Plan reviewers keep the full test strategy when resolving earlier findings.
- Recheck saved GREEN evidence before final approval without running the build again.
- A Fast task can ask to start again with a reviewed plan when existing tests must change. You approve the switch and the exact replacements together.
- Show the same source requirement and next step in the terminal and JSON previews of run-all when the first eligible task needs an earlier change.
- Keep and show the original lessons when rechecking a test edit. A manual resume after interrupted refinement also reports a later change in the lessons setting.
- Choosing lessons on or off before the first setup keeps provider selection available even when the project supplies a custom settings example.
- Keep a concurrent change to your permissions when init, setup or config saves personal settings.
- Explain which task stops a batch, which work can proceed and how to continue. The JSON preview checks required source against the same evidence as the run.
- Leave repository lessons out of new tasks in one checkout with `verrun config lessons off`. Started tasks and approvals keep their original choice.
- Show the pinned lesson cards at scope approval. Distinguish a missing saved count from a card that was never sent.
- When no build matches, init gives Python projects without discoverable tests an example test filename.
- Show how to stage selected files and review their names before the first commit. Avoid adding untracked environment files by default.
- Allow reviewed JVM plans with one RED class and approved before_green replacements in existing unit tests across modules. Require full-build reports from every affected module.
- Ask only for missing permissions in setup. Saving an unfinished setup and revoking a permission now require an explicit choice.
- Ask for evidence from every newly planned Python test module when GREEN reports test origins, including on resume.
- List files promised by the approved plan but missing from the verified diff at final approval. Optional files in scope stay out of the warning.
- Return a missing new test file promised in the plan to the test writer within the correction limit. Recheck the plan at verification, import and approval.
- Offer only lessons from the final code review of the approved candidate after a correction.
- Tell the developer to cover untested acceptance criteria and preserve public contracts. Corrections now explain how to edit newly created files in the current candidate.
- Break the sentences of `init` between words where the window is narrower, also in the text you approve a model call on. Files and commands to copy stay as they are.
- Keep `.verrun/verrun.toml` as it is when someone creates, changes or deletes it while `init` waits for your answer. Init then stops, says what happened and saves nothing.
- Leave a build that cannot verify the repository, such as Python tests beside a Maven build, out of the choice `init` gives at a terminal, and name it. If one build is left, `init` proposes it directly.
- Say at `Continue to setup now?` in `init` what setup does there and what Enter does. Enter goes on to setup when the build checks are saved and a consent is missing, and ends `init` otherwise. A no is no longer shown as a warning: it names the one command that fits, and exit code 1 where that applies.
- Say after Ctrl-C or Ctrl-D in `init` what is kept: no starter is written and no settings are changed at those questions, and everything saved is kept at the setup question.
- Say in `init` that build checks and permissions are configured when setup is done, without promising that tasks can run, and name the first commit where it is missing.
- Say in `init` that missing documents can wait, what `d` and Enter do, and that a draft needs your yes before the model call.
- End `init` according to your answers. Leaving the build checks or the starter for later is no longer shown as a failure, and the next command fits what is saved.
- Show a short summary of the proposed build checks before the question in `init`. Answer `v` to read the whole file first.
- Say what `y` and Enter do right above the build checks question in `init`, and name what Enter does beside it.
- Count a repository lesson once per task with a validated reply, excluding interrupted or refused calls.
- Accept a test transfer reported by several checks, such as one check per JDK. Each report group still needs its own declared move.
- Send a plan outside the approved scope back to the planner once in every run, ask once about a file it needs, and let `resume` continue a task that stopped there.
- Give a new plan from `resume --retry-agent` its own correction when its text or declared files differ, and the same plan none.
- Keep the automatic retry of an empty implementation answer when sign-in or quota refuses the call, and use its saved answer after an interruption without a new call.
- Refuse a correction of the tests that loses a test accepted in RED. The test writer puts it back before GREEN, and the task stops if it stays away.
- Let `resume --from-commit` import a local commit in a task where Verrun itself added `CHANGELOG.md` to the scope.
- Tell you when GREEN still fails on a test RED accepted and the developer's report names it, and show how to correct the test or the code yourself through `worktree`.
- Say whether a RED test missing in GREEN was skipped, ran only in another place or is in no test report.
- Keep the reason for a test correction when `--auto` asks the test writer once more after an answer without changes, and name a lost RED test when the task stops there.

- Allow one budgeted implementation correction when a focused check fails only in existing RED tests in files with owner-approved test updates.
- Redact credentials split across Unicode line and paragraph separators in saved history and JSON logs.
- Separate read-only refinement context from writable candidates, structure prompt assembly into testable sections, and make large multi-module JVM split advice deterministic with same-package edges and integration-report checks.

- Stop unregistered Spring Liquibase changes when a YAML or JSON changelog or formatted SQL identifies the migration.
- Ask the developer to correct a candidate before GREEN if it leaves every production file in the approved plan unchanged.

- Allow a fresh `init` when only local Factory data remains and warn about deleted settings still tracked by Git.

- Include a tracked root OpenAPI or Swagger file in JVM build copies when tests reference it by a literal path.
- Explain failed or skipped tests in `check` before suggesting that integration reports might be missing.

- Show plan revisions and separate budget starts from saved planning calls in `report --stats`.
- Retain the completed build and its logs when test class or RED confirmation evidence is missing.
- Let verified integration regressions use the existing correction budget before a fresh full check.
- Allow repair of an existing unit regression that stops the build early when all approved RED tests passed.

- Show the delivery choices once more if you type `y` at a blocked startup check. Only `r` requests a new check.


- Keep nested `.env*` paths out of task copies and delivery checks, even when Git tracks them.

- Recheck a process group that macOS may still be releasing. Stop if its exit cannot be confirmed.

- Check required JVM reports even when you select one of several setup proposals.

- Keep Python tooling tests from masking JVM applications and ask before enabling Maven integration tests during setup.

- Tell the developer which tests were created by the task so a correction can avoid requesting an edit to a nonexistent original.
- Count reused checks on the original code even when a refactoring also moves tests.
- Show the completed build and the failed test discovery check together when a new Python test did not run.
- Count tests in JVM dependency groups and identify an oversized group before suggesting an order.
- Check a prepared feature’s exact file lists before replacing its request, allow one budgeted correction, and show automatic integration in the queue.
- Tell the refiner when GREEN and preserve tests may span modules without relaxing RED selection.
- Ask test writers to probe a required rule at its boundary and reviewers to distinguish method tests from protocol coverage.
- Keep an approval summary with its original attempt when replacing or reverifying a candidate.
- Give test and implementation writers the most specific configured module, including nested Maven and Gradle projects.
- Check new Python companion tests after RED and during preserve. Match new Go and C# test files to the reports for their packages and classes.
- Accept marked failures from multiple approved files when the Go profile runs the entire module and the selected file fails too.
- Count only methods reported in the changed test files for path-based runners and nextest. Require evidence for new targets after RED and on preserve and replay.
- Accept an approved edit when a writer spells its exact path from the root of its own temporary snapshot.
- Save a short local `SUMMARY.md` after final approval and update it when the local commit is created.
- Include the completed refinement call and its duration in the immediate command summary.
- Suggest a dependency order for large Java and Kotlin changes, keeping declared groups and their tests together. See the advice again with `verrun show` before approving any work.
- Recognise custom Gradle test tasks in nested modules under their Java and Kotlin source roots. A contract test alone does not certify integration.
- Verify each new test file when JUnit identifies source paths, including when a successful build is reused.
- Require reports for tested Maven modules and integration evidence from each migration module or its consumers when the dependency graph is configured.
- Verify helpers and setup in transferred JVM tests, accept intact Kotlin private helpers and recognise approved moves between report groups in the same module.
- Route a confirmed Maven or Gradle production compilation failure to correction when the unchanged source passes. Delivery still requires fresh integration reports.
- Require owner confirmation before another model call after a cancelled review with an unknown outcome, including on older tasks.
- Show the completed build and its evidence folder when GREEN stops because a new or existing test is missing, including after a module transfer.
- Propose per-module sources, reports and local dependencies for supported multi-module projects.
- Discover literal nested Maven and Gradle modules and show changes to the dependency graph during setup review.
- Transfer intact Java and Kotlin tests across modules with explicit human approval of source removals and method destinations, full report comparison and local Git delivery.
- Stop on cancelled reviews and exhausted writer attempts, including mixed failures within one review round.
- Bind cross-module regression tests to their own report groups and run independent checks for affected modules and their consumers first during preserve. Final verification still requires every configured check.
- Allow individual existing build descriptors in the approved project scope with human approval.
- Reject writer insertions inside existing annotated Java and Kotlin tests. Use an approved test update to change their bodies.

- Check Testcontainers and required report groups up front in check and init --review-checks. Missing setup can now stop check before a task starts.
- Check planned migrations before scope approval and suggest conventional versioned Flyway locations at init.
- Require evidence for new JVM tests even when their file names do not follow discovery conventions.
- Build upstream reactor dependencies during proposed Maven RED checks and flag Failsafe bindings that need review.
- Propose uncached Gradle test runs, include custom integration tasks and detect missing module reports.
- Show the failing test and its recorded assertion before missing integration reports. Delivery still requires the reports.

- Add stable stop codes on `Blocked` events (`configuration_required`, `missing_evidence`, `environment_failure`, `invalid_model_answer`, and existing stop categories) with specific causes and a single concrete next action in `status`, while keeping legacy `state.json` fallback and unknown stops classified as `other`.

- Remove the `views` -> `workflow` import cycle by moving `requires_cross_provider` into `task_views/stop_decisions.py` and importing shared helpers directly.

- Compute and show planned and worst-case model call counts within correction limits at startup (`--auto` uses the worst-case ceiling unless an explicit lower `--max-calls` is given) and display per-provider token usage with cache accounting differences and missing-measurement markers in `status`.

- Route bounded one-shot automatic self-repair in `--auto` through `continuation_decision` for completed invalid planner/reviewer answers, empty writer proposals, recoverable refinement validation errors, unconfirmed new-test discovery in GREEN, and first unambiguous `TARGETED-GREEN` failures across risk levels. Timeouts, process errors, unknown outcomes, environment/setup errors, and missing mandatory integration reports never retry automatically.

## 0.5.0b1 (beta 1), 2026-12-29

**Upgrading from 0.4.0.** The approval rules and model prompts changed. Run `verrun status ID` for each open task and review its next step. Renew the baseline with `verrun approve ID --baseline` only when prompted, or refine again if requested. After an interrupted model call, only the owner can authorise another call with `verrun resume ID` at an interactive terminal. The interrupted call still counts.

- Refresh Quick start, illustrate how the test strategy depends on the change and document how Verrun contributes to its own development.

- Include technical plan revisions and their reviews in the automatic call budget at the terminal. Explain the limit in approval summaries and stop for any blocking owner decision.

- Constrain plans to approved file operations. Allow one automatic correction or a request for precise additions before review. Sign-in checks do not spend the retry. Open tasks require fresh approval.

- Accept a single failing assertion in an existing test file after an exact owner-approved change when the same test passed before. Open tasks require fresh approval.

- Verify JVM characterisation methods in their own modules before and after a refactor, including builds with a separate integration check.

- Shorten the refinement instructions while keeping full source search, test selection and approval limits. Open tasks require fresh approval.

- Give refinement a bounded source directory listing for small snapshots and flag an absent changelog. Existing scope limits still apply.

- Prefer existing APIs for refactoring tests. Explain unresolved Kotlin references and skipped tests in optional previews. Open tasks require fresh approval.

- Explain automatic pipeline selection and show one recovery command when forced Fast conflicts with a required plan.

- Support one-time local approval of offline Maven inputs with config sandbox. Recheck the exact files before isolated builds. Open tasks require fresh approval.

- Show the single-task workflow in help and clarify when Enter stops a run or declines another correction.

- Give the test writer a safe source location for recognised JVM syntax errors when no RED test ran. Keep skipped tests out of the all-passed message.

- Deduplicate repeated read paths within the original limit and let automatic runs correct a missing title once within the existing refinement budget.

- Report missing build evidence explicitly before repeating approved failing tests against baseline code.

- Support private offline Gradle inputs for isolated Linux builds and explain incompatible macOS queues before a model call. Open tasks require fresh approval.

- Keep the first refusal as correction context when a call limit pauses refinement. The same two-attempt limit still applies.

- Explain known automatic stops before requesting build access and show how to request a fresh refinement when the saved answer lacks a title.

- Require matching test evidence for JVM methods with Unicode names and Kotlin backticks, including when reusing a verified build.
- Reject unexecuted async and generator tests in the bundled unittest runner. Open tasks on the previous engine need fresh approval.
- Recognize blank Maven log headers when routing a test compilation error and flag missing or removed .mvn/maven.config during setup and review.
- Coordinate .NET builds that share a writable dependency cache to avoid intermittent restore failures.
- Allow an explicitly provisioned offline JDK and Maven repository in isolated queues and check dependencies before model calls.
- Suggest file groups when a scope needs splitting. Creating and approving the tasks remains an owner decision.

- Keep the last consistent checkpoint if an automatic local rebuild is interrupted, including while announcing the rebuild. Interrupted model calls still require human confirmation.

- Keep queue ordering and readiness separate from disk reads. A saved baseline that cannot be checked now blocks the preview with `source_prerequisite_unverified`.

- Start `report --stats`, `run-all --dry-run --json`, `--version` and saved-record requests in the read-only controller without loading task execution or suggestion search.

- Keep the extracted kernel, candidate rules, isolated build profiles and shared test evidence under approval checks. Open tasks approved with the previous engine need fresh approval.

- Allow acyclic imports between private technology helpers and unambiguous data fields named `open` or `system` while rejecting unsafe operations before import.

- Show a Python 3.11 requirement when the prompt guide validator runs with an older interpreter.

- Report owner decisions, documentation writers and unreadable state in the queue preview so they cannot silently produce a false ready signal.

- Save the `--recheck` candidate marker and failed automatic rebuild outcome with the correction checkpoint, and settle any earlier interrupted rebuild on load without extra builds or model calls.

- Let plan reviews, final reviews, the status view and `run-all --dry-run --json` use one rule for the reviewers of the next call, so a security reviewer without consent, quota or a known model is reported per role and never shown as ready.

- Share batch queue selection between `verrun run-all` and a new read-only `verrun run-all --dry-run --json` preview that reports priority, blocking dependencies, unintegrated `requires_source` prerequisites, execution blockers and `first_eligible_id`.

- Add a closed-vocabulary `operator_status` view shared by `verrun status --json` and `verrun serve --stdio --read-only` to separate active runs, unknown-outcome interruptions, owner choices, baseline drift and unreadable state without prose parsing.

- Extract pure build-recheck rules into `workflow_steps/build_recheck.py`, prevent stale candidate note attribution, and finish failed automatic rebuilds at the call limit without an extra budget prompt.

- Check both project settings files before saving consent or accepting more calls, and keep reviewer reservations intact when calls are instrumented.

- Reject incomplete offline replay inputs, contradictory quota records and output paths that would overwrite an input.

- Show validated current vs proposed setup state, target file, project name and blocked-call warning before saving `.verrun/verrun.local.toml`, and wrap provider tables and previews cleanly for narrow terminals.

- Extract pure stop-reason and quota-expiry helpers into `stop_notes.py` (breaking the `stop_decisions -> metrics -> suggest -> views` import cycle) and add read-only offline replay/reconciliation in `stop_replay.py`.

- Show known call counts for the next round in CLI and controller status. Reserve reviewer groups together and recheck approvals before continuing.

## 0.4.0 (preview), 2026-12-26

- Keep personal settings variants such as `.verrun/verrun.local.toml.power` out of distribution archives.

- Advisory stop classification separates confirmed provider timeouts from build, unidentified and unknown-outcome interruptions.

- Maintainer docs describe the external `verrun-tools` helpers (`vr-test`, `vr-test-status`, `vr-sync`, `vr-ci`) for the full suite, JUnit freshness, worktrees and CI without model calls.

- A read-only `validate_prompt_guide.py` script compares the local prompt guide's documented limits and verification modes with current source, checks links and template syntax, and separates drift from manual review.

- GREEN verifies Python test discovery per file on new and resumed builds and rejects unmapped JVM integration tests.

- Approval checks now cover test evidence, baseline caching and state resets. Open tasks with earlier approvals need fresh approval.

- Refining again or changing the baseline clears obsolete review decisions and candidate data while retaining the archived attempt.

- Model calls interrupted after starting count against the allowance. An unknown outcome needs owner confirmation before another call.

- Maven test compilation failures with a `CompilationFailureException` footer can be routed to test correction.

- Maintainers can use `python3 tools/port.py` to check a revision and verify the packaged engine before switching installations.

- GREEN distinguishes Python test helpers from collected methods, supports nested pytest roots and reuses reportless checks for approved replacements.

- A fresh scope clears stale findings from older tasks and preserves the one automatic rebuild across baseline changes.

- The release check now compares inherited project documents and keeps failed test names and XML for exported revisions.

- GREEN checks async and imported Python test cases and verifies each identifiable Kotlin integration class in a shared source file.

- Status retains the call limit when setup is also required and marks only the resume command as needing a number.

- Spring Boot starters keep the requested HTTP route when its plural would be a reserved Java or Kotlin package name.

- Correction history records the reason, finding IDs and origins, changed files, failing tests, calls and active seconds per round. `report --stats` groups recorded corrections by `reason_code`.

- GREEN checks each identifiable new JUnit method in its class, module and report group, including when resuming or approving a candidate.

- `suggest` puts the most benefit for the least risk first, and says for each task what must be in place before it and when to stop.

- The Spring Boot starter can add a test against a real PostgreSQL in Docker, run by `mvn verify` with a report of its own. The default is no, and `mvn test` still needs no Docker.

- `init` in an empty repository also offers the Spring Boot service in Kotlin with Maven, with the same HTTP and PostgreSQL choices. Names the generated code uses itself, such as `UUID`, are no longer accepted for what the service manages.

- `init` in an empty repository offers a Spring Boot service with Maven, named after what it manages, with an optional HTTP lookup tested by WireMock, and lists the files, checks and dependencies of every starter before you say yes.

- `verrun new --describe` and `d1` in `suggest` ask a few questions, show what is confirmed, suggested or open, and let you change every answer before anything is registered.

- GREEN recognises Maven compiler footers and checks Python test syntax with a confirmed interpreter. Final review retains writer references across generated files and checks plan notes against the specification.

- Production and test prompts draw nearby lessons from the same directory. Reviews filter duplicates and conflicting titles, and `approve ID --lessons` can retire guidance when its files disappear.

- Interactive terminals show framed task progress, approvals and summaries. Init previews modules, full checks and the RED template before saving.

- Clearer prompts for large tasks: a required test per criterion, one answer for missing scope, and a verification order that keeps new declarations off preserve. The plan tester and the documentation writer have role documents of their own.

- GREEN can return a proven syntax error in a new test to its writer while retaining production changes. Missing symbols and signature mismatches still need implementation evidence.

- GREEN checks discovery of newly proposed tests across task kinds, including additions in existing files. Approved line replacements alone require no extra test method.

- Newly refined tasks carry separate read and write scope, plan declarations, caller hints and review identifiers between stages. Writers see only current plan notes.

- Python init and check reviews can recognise ordinary source modules with test filenames under `src/` and list them in the proposal evidence. Check reviews guard against moving accepted tests into production code.

- Quota recovery advice keeps writers and reviewers on separate providers when the pipeline requires it. Session-based pipelines can still suggest a provider switch.

- Interactive commands distinguish actions, file paths, questions and outcomes. `init --verbose` shows the files and examples behind the compact overview. `doctor` shows misplaced sources alongside missing tools.

- Task status explains changes to the source, specification and rules and counts affected files before suggesting whether to keep the saved scope.

- Quota recovery advice now checks reports from all tasks and suggestions in this checkout and shows when to check again if no provider is available.

- `verrun serve --stdio --read-only` offers versioned task, event and gate summaries without writing reports or accepting approvals.

- The call estimate for a revised plan now counts the reviews left in the new review round, instead of showing none while one of them is still to come.

- If you type a higher call limit at the terminal but it still falls short of the requested batch, Verrun lets you correct the total once before pausing. Enter pauses immediately.

- `verrun init` reads pytest 9 settings from `[pytest]` in `pytest.toml`, which comes first even when empty, and from native `[tool.pytest]` values in `pyproject.toml`. An existing `pytest.toml` becomes a working file.

- Both Python plugins now recognise `import os, pytest` and ignore apparent imports in strings or invalid source when explaining which runner to use.

- `verrun init` reads pytest settings from the first applicable configuration file. Comments and unrelated `pythonpath` settings no longer select pytest or suppress `-o pythonpath=src`.

- `verrun init` recognises a Python project with unittest also from `test.py` and names such as `testCalc.py` or `test2.py` directly in a top-level `test/` or `tests/`.

- The next step keeps showing `--retry-agent` for a task that stopped under another way of starting Verrun, such as `./verrun` before `verrun` or an older engine path.

- The next step now shows `--retry-agent` after a refused change of existing test lines in a refinement, a writer that calls approved test lines wrong, and a writer that repeats a refused proposal.

- When a plain resume would replay an empty writer answer, the next step now shows `--retry-agent` and offers `--recheck` first when the same failed build can run again.

- `verrun report --stats` and debug reports now distinguish malformed specifications, scope errors, failing baseline builds, writers returning no changes and reviews needing more evidence.

- When looking for pytest, the Python plugin ignores examples in strings and comments, recognises imports such as `import os, pytest` and stops reading test files once a setting or import confirms pytest.

- Recognising a Python project with unittest stops reading test files at the first one that uses unittest, and the evidence names that file instead of saying that every test file imports unittest.

- If the refiner marks a task ready without naming any implementation files, Verrun asks once more within the call limit. This shares the single retry for title and section errors.

- The proposed `verrun.toml` for a Python project with several unittest files now says, in a comment above the UNITTEST command, how to add `"--jobs", "0"` for a parallel GREEN when the test files are independent. The proposed command itself is unchanged.

- Ordinary checks now create their workspaces in the system temporary directory instead of always using `/tmp`.

- When more files use the scope files than are read, the planner and the reviewers are shown users of every scope file in turn. Before, the users of a file with few could all be left out behind those of a file with many.

- Isolated macOS checks run Python tests in parallel with private terminals and scratch folders. Child processes can enumerate their own open descriptors for faster startup. Renew open baseline approvals after upgrading.

- The planner and the reviewers of a task refined from now on are told which files outside the scope import or name a scope file, tests first, when `rg` is installed. It is a lead from file names and import lines and gives no edit permission. A task refined earlier keeps the prompts it had.

- `verrun init` proposes Maven commands with `-Dkotlin.compiler.daemon=false` for a project with Kotlin sources, so the check no longer stops on the Kotlin daemon as a background process. An existing `.verrun/verrun.toml` is not changed: add the flag to its `mvn` commands.

- Status and IDE clients share the terminal's next step and a versioned stop code. At an interactive automatic run's extra-call prompt, enter a new total to continue or press Enter to pause.

- Changing an editable authoritative OpenAPI contract and a registered migration together requires owner approval of the scope. Renew open baseline approvals after upgrading.

- A reviewed RED task can pair one JVM unit class with integration tests in other modules. Each additional class must prove a new method in its own full-build report group. Renew open baseline approvals after upgrading.

- The writers of a task refined from now on get a fuller map of their files. The test writer's map keeps every row of a scope of up to 16 files (it dropped 5 to 12 of them before), and the implementation writer is told which of its files are new and which exist in the baseline. A task refined earlier gets the prompts it had.

- A scope is called large above fifteen writable files, no longer above six: the advice to split the task and the stop of an automatic run for the owner's own approval both start there. A README and the changelog the engine adds itself count as files, which left four for code under the old threshold.

- `--requires-source` accepts a new block of release notes in a controller-added changelog while preserving every approved byte and file mode. Explicit changelogs and older approvals stay exact. Renew open baseline approvals after upgrading.

- `init` asks up to five short questions before it drafts `README.md` and `AGENTS.md` in a repository with no source or test file: what the project should solve, how it is used, its technology, its services and the rules for agents. Enter skips a question, the answers go into that one model call as the owner's statements and are saved nowhere, and a repository with source code is asked nothing new.
- The refiner's note for a request that asks for a migration in a project without `[[quality.migrations]]` names what the engine stops under `src/main/resources/db/` (a Liquibase changelog, an SQL file that a changelog includes, a Flyway migration) and no longer says that every migration file is refused.
- The layer examples for the refiner name the feature whose layers bear the request word most exactly, and no longer a short or common word: `default`, `a` and `in` are no features. A test named in front (`test_order_service.py`) is a unit test example, and a declared ending also counts after an abbreviation (`OrderDBGateway`). The note on database migrations is given when the request says migration, Flyway or Liquibase, not when it names `CHANGELOG.md`; file names that look like migrations stand in a list of their own, tracked files only. Renew open baseline approvals after upgrading.

- The explanation of a failed check no longer calls a script missing that a prepare step or the build writes, looks for a `{module}` script in every module, and names the JDK of `[quality.red]` also when `require_all_java_versions` is false.

- A lessons file that cannot be read is explained by the check the reader stopped at: the schema version, an entry that is no table, an invalid ID or two entries with one ID. Completion no longer says of a lesson that its files are gone when the task used it or added the file.

- Refinement discovery ranks by the module the request names (`modules` in `[quality]`, else the top folder), then by feature words in the file name, then by links: a folder called `service` or `provider` no longer puts every file in it first, and a layer word of the request no longer makes every file of that layer a match. An import counts as stated only when the whole package path agrees with one file or the line gives a relative path, so `import logging` and `java.util.List` are no links to project files. A file the request names by a feature word always stands in the evidence: among the eight paths, the linked files or a list of its own. A file name that cannot be printed takes no part, a changed line can no longer write a block of its own into the evidence, and paths of up to 200 bytes are listed (the limit was 128). Renew open baseline approvals after upgrading.

- A technology module can propose `[discovery.roles]` at `init`, so a project whose layers have names of their own gets them without hand editing. The table is checked like one a person writes. Renew open baseline approvals after upgrading.

- A project can declare its own layer names for the refiner's examples in `[discovery.roles]`, such as `Service = ["UseCase"]`. A test role is given only to a test file and a layer role only to other files, Liquibase changelogs and registered migration locations count as migrations, and a request that asks for a migration is told which `[[quality.migrations]]` layout is registered, or that none is. Renew open baseline approvals after upgrading.

- A failed check before the first model call names what the setup lacks: the missing program, script, JDK, module folder or migration master file, which command needs it, where Verrun looked and what to do.

- The refiner gets a repository lesson about a file that discovery names only as a lead: a layer example, a linked file, another matching test or a co-change hint. Lessons of the same top folder are ordered by the nearest folder, a lesson whose files are all gone is no longer shown, and an invalid `.verrun/lessons.toml` is reported with the entry and the check that stopped it.

- Refinement discovery follows imports and names from the files that match the request: a service, controller or test with no request word in its name is offered when it is linked to one that has. A module the request names comes first, a task ID is no search word, and further linked files are listed as unapproved leads that say whether the link is an import or a name match. Half of those lines are kept for tests, and the excerpt of one file is bounded. Renew open baseline approvals after upgrading.

- Refinement shows layer examples for a feature that two of controller, service and repository share, also when a name holds a technology word such as `OrderJpaRepository`, and names the layers the project lacks. The module the request names comes first, and a large file is named with its size instead of being left out. Renew open baseline approvals after upgrading.

- Pin an integration check to an exact PostgreSQL version. Liquibase checks catch conflicting database requirements and unsupported MERGE statements for literal Maven targets. Renew open baseline approvals after upgrading.

- Maven and Gradle setup can propose a module-local Liquibase location from a literal Spring change-log setting and a matching XML root. Review the integration reports separately.

- Maven and Gradle setup now proposes the JVM class selector and per-module unit test evidence rules for confirmed naming conventions. Existing configurations are unchanged.

- Combined builds can now route a known failing RED unit test to the usual correction budget when every required report is present and all other groups pass. GREEN still requires a complete passing rebuild.

- Feature scopes with ambiguous new test classes now stop before planning or approving an expansion. Set the matching module on each test class rule.

- GREEN-only features now need a new method in each recognized Java or Kotlin unit test class in its own module and report group, even without an explicit class rule.

- Unregistered SQL now stops the workflow in Spring `db/changelog/migrations/` and in `db/changelog/` trees with an approved Liquibase XML changelog.

- Changes confined to onboarding and display no longer invalidate open approvals. Shared source filters stay guarded. Renew open baseline approvals once after this upgrade.

- Test writers get a bounded map of approved tests, configured modules, selectors and nearby examples from the approved context. No extra source scan or extension of the write scope.

- A low-risk automatic run can correct remaining RED failures once within budget, including after partial progress. Every original case must run exactly once and no new failure may appear.

- Source checks enumerate tracked and untracked paths together and resolve shared policy imports once per check. Renew open baseline approvals after upgrading.

- Projects can declare `[[quality.test_classes]]` to require a new method from every matching new feature test class in the right module and report group, including on GREEN replay. Renew open baseline approvals after upgrading.
- `suggest` groups identical choices before numbering them. Use `--limit 5` for up to five choices from the same call. Plain `--json` still returns all checked rows.
- `new` and `intake` accept repeatable `--requires-source ID` to check that a completed task's verified edits are present before starting work. `--depends-on` still orders tasks. Renew open baseline approvals after upgrading.
- Cross-provider tasks remember which providers contributed to the current work. Resuming with different roles can no longer send a writer its own work to review. Renew open baseline approvals after upgrading.
- GREEN-only features with new test files must run at least one new test method. An extra parameter or a second report of an existing test cannot satisfy this check. Renew open baseline approvals after upgrading.
- Verrun checks migration locations, the Liquibase master and required integration report settings before writers start. GREEN also checks changed and generated Spring database resources for unregistered migrations. Renew baseline approvals for open tasks after upgrading.

## 0.3.2 (preview), 2026-12-23

**Upgrading with open tasks?** Review each saved baseline and renew approval with `verrun approve ID --baseline`. The verification rules changed.

- Terminal runs show a compact task summary with the current step, remaining steps, started calls, active time and reported tokens. Status and reports omit test steps the approved scope skips.
- A new Liquibase changeSet that runs an existing destructive SQL script requires explicit approval of that script, even when the script itself has not changed.
- Automatic delivery checks the current approval policy before confirming an archived result. Patch instructions require the approved diff, review and GREEN evidence, even when uncommitted baseline files prevent a commit.
- Verrun refuses ambiguous report groups before any check runs. Two groups could otherwise overwrite the same test inventory and hide a lost test. Rename one group if prompted.
- A tests-first selector can now be read from the candidate without writing to the system temporary folder. The build itself still runs in its own workspace.
- Automatic startup respects a pause or cancellation while the delivery question is open. Reports count early stops immediately. A chosen patch stays a patch even when a branch becomes available and requires intact approval, review, diff and GREEN evidence on resume.
- Automatic resume accepts a pipeline choice after a failed precheck and checks delivery before spending calls on a ready specification. Fatal Git lookup errors stop delivery, and folder suggestions report changes hidden by Git filters.

## 0.3.1 (preview), 2026-12-23

Three corrections to the stop before the first model call, found by a review of 0.3.0 the same day.

**Upgrading from 0.3.0:** the version in `__init__.py` is part of the approval policy. Open tasks with a saved baseline need a new approval.

### Changes

- A stop before the first model call no longer pins the default pipeline to the task. After such a stop in 0.3.0, `verrun resume ID --auto --pipeline NAME` was refused with "Pipeline is pinned to the task". The stop now saves only its own record, beside the task until the task has a state of its own.
- A stop leaves the rest of a saved task state as it is. In 0.3.0 it wrote the state the command had in memory, which could undo what another command had changed while the question waited.
- A repository with no commit yet is told to make its first commit and is not offered a patch. In 0.3.0 the patch could be chosen there, and the run then failed on the missing commit.

## 0.3.0 (preview), 2026-12-23

- **Know before the first call whether a commit can be made.** One check answers ready, blocked or unknown for `suggest`, `new --auto` and `resume --auto`. A working tree that could not be read stops the run and is never taken for a clean one.
- **Fix it and go on.** When an automatic run stops on your uncommitted files, fix them and answer `r` to have the check made again, or `p` for a verified patch. Nothing is registered twice and no model is called.
- **See why.** `refine` says why a recorded suggestion was not reused, and `verrun report` shows the stops and the reuse of each task.

**Upgrading from 0.2.1:** Run `verrun approve ID --baseline` for each open task after upgrading. Guarded modules changed (`__init__.py`, `core.py`, `intake.py`, `test_selectors.py`, `commit.py`, `ui.py`, `initialize.py`). The suggestion prompt changed. At the stop on blocking files, the answer `y` no longer selects the patch. Answer `p`.

### Changes

- One check now answers whether a verified local commit can be made: ready, blocked or unknown. `suggest`, `new --auto` and `resume --auto` use it. A working tree that could not be read is reported as unknown and stops before the first model call; it is no longer treated as clean.
- When `--auto` stops on blocking files at a terminal, answer `r` to have the check made again after you fix them, or `p` to continue with a verified patch. No new command and no model call is needed. The answer `y` no longer selects the patch.
- The stop no longer suggests committing your source files as "project setup". That command is offered only when every blocking file is one `verrun init` writes; for other files Verrun shows how to inspect them and stages, stashes and commits nothing.
- `suggest` says "clean working tree" only when the whole workspace is clean, names the folder when `--path` limited the search, and reports when the local-commit check could not be made.
- When a recorded suggestion holds a task's request and is not reused, `refine` now says why (for example an empty analysis, a title over 60 characters or a changed source) and stores the reason in the task state. The refiner then gets the suggestion's checked evidence as untrusted leads, never as scope.
- `suggest` asks for titles of at most 60 characters, the limit a task title already had, so that a suggestion with a completed analysis is not refused over its title.
- `verrun report` shows how often a run stopped before a model call because no verified local commit was possible, and whether the refinement reused a recorded suggestion or why not. `report --json` has the same values as `benchmark.delivery_stops` and `benchmark.suggest_reuse`.
- A path is shown as it is where the system names no home directory, as in an isolated build with no `HOME`. Before, shortening the path stopped the command with "Could not determine home directory".
- The RED selector kinds are defined in one place in the engine; behaviour, prompts and messages are unchanged. `docs/plugin-quickstart.md` says where to start when extending the engine with a technology, report format, selector kind or build profile.
- The engine's Git calls share one rule for their environment. They still ignore every `GIT_` variable of the caller, and now keep `GIT_CONFIG_NOSYSTEM` and `GIT_ATTR_NOSYSTEM` when the caller set them, so Git works where a sandbox denies the system configuration file.

## 0.2.1 (preview), 2026-12-22

- **Check a candidate sooner.** When the approved RED command selects one test file and the permit allows it, Verrun checks that file before starting the full suite. Successful candidates still need full GREEN.
- **Verify more of your project.** Review unit and integration coverage, protect registered database migrations, and validate configured OpenAPI contracts.
- **Follow up on findings.** Import local SARIF results and track remediation. A verified patch and a clean rescan are reported separately.

**Upgrading from 0.2.0:** Run `verrun approve ID --baseline` for each open task after upgrading. The verification rules and review prompts have changed.

### Changes

- Import local SARIF findings, register remediation tasks and distinguish verified patches from confirmed rescans.

- Show subscription consent only for active external roles and report recorded human interventions by type and task.

- Show bounded, unapproved vertical examples from tracked project layers during refinement discovery and identify layers with no eligible example.
- Protect registered Flyway and Liquibase migration history, require exact owner consent for destructive changes, and require passing integration reports before verification.
- Constrain later-review schemas to valid blocker origins and open finding IDs, and require an explicit closure list even when empty.
- Before full GREEN, use the approved RED selector on the candidate when it uniquely selects a test file and the build permit covers RED. Report test failures and blocked build environments separately, with evidence for the owner.
- Add owner-configured OpenAPI contracts with bounded model outlines, approved exact anchor edits, and structural and local-reference checks in GREEN.
- Discover and verify JDKs installed by Gradle in the user's toolchain directory on Linux and macOS.
- Automatic Maven checks use the approved dependency cache, reject unsafe settings or cache paths before probing, and reuse successful version probes within a local executor when the Maven and JDK identities are unchanged.
- Reuse verified `suggest` analysis for eligible low-risk changes when the source, request and kind still match, with the normal approvals, RED, GREEN and independent review.
- Decline automatic Maven proposals when a root or declared module binds Failsafe, so integration test reports can be configured manually.
- Show repository verification coverage in check and init review, and require fresh unit and integration reports for declared Maven Failsafe and Gradle integrationTest coverage.
- Detect uncommitted or untracked workspace files (such as `AGENTS.md` from `init`) that block local branch commits before the first model call in `--auto` runs, including `suggest → new --auto`, letting owners commit first or continue with a verified patch.
- Suggest a literal-pathspec Git commit command at startup that includes every blocking file (even beyond eight or with spaces) while leaving unrelated already-staged files untouched in the index.
- Share one commit/patch delivery assessment across `approve`, `status` and `commit`, recommending `git apply`, `git diff`, `git diff --cached` or `git diff HEAD` according to actual Git status instead of suggesting a blocked `verrun commit`.
- Extract pure test-selector and failure-ownership rules into `test_selectors.py` while keeping `quality.py` re-exports and `policy_hash` coverage intact.
- Reject legacy RED failures from another module when identical test suite names exist across modules and the report module is known.

## 0.2.0 (preview), 2026-12-21

- **Build and test support.** Configure C# VSTest projects, Vitest with npm, pnpm or Yarn, Go modules and Rust integration tests with nextest. Opt into installed technology plugins you trust.
- **Automatic runs and refactors.** Approve exact test or scope changes and continue in the same terminal. For behaviour-preserving refactors, GREEN checks that the baseline test inventory is intact. On supported systems an isolated batch queue runs builds offline.
- **Earlier diagnostics and stronger evidence.** Invalid diffs stop GREEN before the cold baseline build. Known .NET restore and SDK failures stop before a model retry. Reports show why a task paused and track approvals and verified attempts.

- Stop before a model retry when .NET reports NU1301 or NETSDK1045 and no tests ran.
- GREEN collects writer diff results before code generation or a cold baseline build. Generated files receive separate diff checks. Whitespace or fatal Git errors stop verification, and interrupted runs cancel baseline preparation.
- Paused automatic runs include approved calls still reserved for later stages and avoid suggesting the same insufficient limit.
- Maven setup declines nested reactors, missing module descriptors and src/it tests that need explicit reports.
- Maven discovery reads project XML, ignores commented modules and JDK hints, and refuses unsafe module selectors.
- A paused automatic run explains the minimum total for a refused round when its saved evidence still matches.
- Proposal workers and validation use the private build temp directory and explain when it cannot be created.
- Vitest discovery recognizes `resolve` and `join` from `__dirname` when a test refers to the root `openapi.yaml`.
- Distinguish context-only setup from a verified project and explain how to retry init or restore a trusted plugin.
- Monitor tasks, inspect diffs and confirm hash-bound owner decisions over JSON-RPC with `verrun serve --stdio`.
- Run an unattended queue with `verrun run-all --isolated` using offline build sandboxes on supported macOS and Linux systems.
- Skip cancelled tasks in a queue while keeping their dependants blocked. Preserve pipeline and retry options during automatic refinement.
- Assign roles to an opt-in loopback model server with bounded read-only snapshot tools and schema-checked replies.
- Validate nested XML suites, Go test event streams and TRX results, including the totals and the exact failed test.

**Upgrading** — Run `verrun approve ID --baseline` once for each open task after upgrading. Guarded modules and model prompts changed. Approval hashes now cover verification dependencies, including commit comparison and the active test report readers.

### Getting started and build tools

- .NET discovery respects an explicit non-test helper project and identifies conflicting test settings.
- .NET proposals list eligible shared MSBuild files in project ancestor folders as explicit read-only inputs.
- `verrun init` discovers Vitest projects with standard root ESLint or Playwright configs.
- Vitest proposals include tracked root TypeScript configs reached through explicit references or relative `extends`.
- Vitest proposals offer a readable, Git-indexed root `openapi.yaml` as a read-only workspace input when a matched test references it.
- When a Vitest project lacks a lockfile, init names the matching file and explains how to retry.
- Initialise Go modules with native test events, including a Go starter and explicit build paths.
- Verify a single C# test project with the built-in TRX logger.
- Verify Rust integration tests with nextest and explain how to move inline tests into separate files.
- Propose locked npm and pnpm installs for JavaScript and TypeScript projects using Vitest.
- Opt into trusted external technology packages by distribution and entry name in `VERRUN_TECHNOLOGIES`.
- Capture command output directly as a report with `report_stdout` and select the parser with `report_format`.

- Preparation steps check their declared input files and limit writes to the specific outputs of each step.
- Flat packages can name their production files explicitly without opening the whole repository root.
- Yarn Berry keeps the global cache between steps even when Git stores the archives. Include tracked patches and plugins in the snapshot. Update existing settings with `verrun init --review-checks`.
- A preparation step can create missing parent directories for declared build outputs. Unlisted files beside them still stop the check.
- `doctor` checks whether the configured Python interpreter can find modules such as pytest before a build.
- Yarn Berry treats Plug’n’Play files as root outputs and preserves versioned Zero-Installs archives in build copies.
- `init` finds root build files and all tested Maven and Gradle modules beyond the 5,000-path overview.
- `init --review-checks` now compares build settings and preparation steps, including module lists and Yarn lockfile changes.
- `verrun init` guides you through setup and offers a first build check, even before a starter's first commit.
- Empty repositories now offer starters for Python with unittest or pytest, Java with Maven or Gradle, and TypeScript with Yarn and Vitest.
- `init` asks which technology to use when several match, even with `--accept-proposal`. Importing `unittest.mock` alone no longer selects unittest.
- `setup` shows provider roles in a table, accepts names or numbers and retries invalid choices. Incomplete setup stops chained commands.
- `init`, `setup` and `check` distinguish provider sign-in from workspace builds, highlight paths and commands, and summarize multi-module projects and Kotlin DSL scripts.
- `doctor`, `check` and `suggest` show distinct headings and outcomes, with plain text for pipes and CI.
- Verrun discovers proposals and starters from individual files in `src/verrun/technologies/` and orders each list independently.
- Verrun runs installed technology modules in a separate Python process and validates their proposals, metadata and starter output. It rejects policy overrides, ambiguous JSON, missing JUnit evidence and unsafe starter paths.
- Build settings can specify preparation steps, output paths, test patterns and report identities for external tools.
- The pytest proposal requests xunit2 reports and uses explicit RED selectors.
- Yarn projects can use Vitest for RED and GREEN with JUnit reports.
- Gradle and Maven proposals use TOML dotted keys for large report maps. `init --review-checks` can update contiguous generated report rows.
- `init --review-checks` selects the accepted configuration when only one matching technology fits it, asks in a terminal when matches remain ambiguous, and lists the choices in `--json`.
- `init` and `init --review-checks` ignore tracked files deleted from the working tree even before `git rm`.
- `init --review-checks` migrates built-in JavaScript package-manager preparation steps across Yarn, npm and pnpm while preserving custom checks and comments, and validates the complete configuration before writing.

### Automatic runs and scope

- When a scope extension first adds production code, its approval shows the automatically required `CHANGELOG.md` edit.
- Refinement searches large file lists in batches and includes matching test excerpts even when ripgrep cannot run.
- In interactive `verrun suggest`, choose a number to start a task or press Enter to finish without registering one. The next question offers `--auto` and defaults to the usual approvals.
- At a terminal, `--auto` asks once before the first model call for permission to run the command's build checks, including preflight, baseline checks and the negative RED control.
- Every build process and runtime probe, including subruns, checks that permission covers the repository, task, setup, operation and execution mode.
- `--auto` shows its total model call budget up front, including corrections. Fast allows 8 calls and Standard 18. Four or more files or a security review raise these limits to 11 and 26. Set your own limit with `--max-calls N`.
- Without enforced OS isolation, unattended runs stop before spending model calls. `new --auto` stops before registration and `run-all` before starting a task. Batch previews remain available.
- `run-all` returns a nonzero exit status if any selected task remains incomplete, even when its individual command returned zero.
- Scopes over six files require an owner decision. Interactive plan revisions also ask before the second and each later round.
- When a model returns `SCOPE_REQUIRED`, interactive `--auto` shows the additional files or exact test updates for approval. It keeps existing work and open findings and sends additions to the appropriate writers. Unattended requests pause without spending a correction.
- Refinement reserves up to four of eight context slots for existing tests that match the request, giving rarer words more weight. It also lists further test paths and falls back to Python when ripgrep is unavailable.
- Refinement suggests tests and documentation that frequently changed alongside the proposed source files in local Git history.
- For large changes, the refiner can name up to 16 production or documentation files and 16 test files. Plans distinguish read-only tests, new files, additions and exact updates, including relevant edge cases.
- Verrun's own project roles now ask for all affected tests, exact test updates and verification of behaviour-preserving refactors.

### Refactoring and test updates

- File-based RED selection now supports tests across folders in projects without configured modules.
- The refiner sees the registered task kind and looks for assertions affected by changed business rules. Interactive `--auto` presents the exact replacements for a single approval.
- `verrun new refactor` can use `preserve` without a failing RED test. Optional additive characterisation tests must pass on the original code and again in full GREEN, which must retain the complete baseline test inventory.
- `move_block` transfers code blocks larger than 16,000 characters verbatim using the `<<MOVED_BLOCK>>` placeholder, including mixed line endings.
- Each approved change to existing test lines can specify `test_updates.phase` as `before_red` or `before_green`. An explicit phase takes precedence over marker detection. The negative control replays the locked RED tests after checking that GREEN contains exactly the approved updates.

### Reviews and project lessons

- Both interactive `--auto` and `approve ID --lessons` accept `y`, `yes` or `approve` to save the displayed lesson diff.
- Reviewers reserve blockers for concrete defects, requirement violations, security issues and missing test evidence. Style preferences are notes.
- Plan and final reviewers track open findings by ID, such as `CR-001`. Later reviews must close them explicitly and mark new blockers as `introduced` or `missed`.
- When the budget covers both reviews, security and code reviewers assess the same verified candidate and their findings go to the writers in one correction round.
- Follow-up reviews show the changes since the last review alongside the full candidate diff.
- Final reviewers explain the rule behind a failure. Writers check related cases and correct the cause within the approved scope.
- Final reviewers see complete earlier blocking findings, newest first, before shortened reports. When the 2,048-byte limit is reached, a count replaces the oldest omitted findings.
- `--auto` can reserve one extra correction within the call limit when all earlier findings are resolved and one or two new findings need regression tests. Earlier findings still count across build fixes and longer reviews, and all must fit the evidence limit.
- After GREEN and the review correction limit, interactive `verrun resume ID` offers one more targeted correction under the usual call budget, checks and independent review.
- Each model call can use up to five relevant lessons from `.verrun/lessons.toml`, selected by role and file path within a total of 1 KiB.
- Interactive `--auto` offers to save new lessons with one confirmation after verifying the local commit. Declining leaves the lessons file untouched.
- After a task completes, `verrun approve ID --lessons` shows the proposed lesson and usage changes for owner approval. Lessons unused for 30 tasks can be retired. The file changes only after confirmation.

### Diagnosing engine tasks

- Debug reports and saved run histories identify the last model call by time, including calls in the same second.
- `verrun report ID --debug [--json]` shows saved task progress, stop category, test counts, engine digests and open finding IDs without writing files or exposing raw notes.
- A contract test checks that each discovered starter includes its build inputs, writable source and tests in the first workspace.

### Verification, delivery and reports

- GREEN checks the original test inventory alongside the candidate on a cold run. Later runs can reuse matching, hash-verified baseline results and keep their own evidence copies.
- A passing `verrun check` can supply the baseline test inventory for matching tasks.
- GREEN compares logical test methods with the baseline and repeats the negative RED control on the original production code for accepted RED tests.
- Build checks use a restricted environment and clean up child processes on interruption.
- Verrun reads each test report once, checks suite and aggregate counts, and records SHA-256 digests of both the original and redacted reports. Inconsistent counts stop verification.
- The workflow and `verrun reverify` check the same checkpoint bindings and complete evidence manifests before reuse. Changed, extra or linked evidence files block review.
- `verrun worktree ID` shows local check commands and open blocking findings.
- `verrun resume ID --from-commit SHA` archives the previous attempt and takes a local proposal through fresh checks, independent review and final approval.
- `verrun reverify ID --from-commit SHA` records an immutable attempt. Identical content and parent allow reuse of checked evidence. Production-only edits trigger fresh GREEN and independent review. Final approval remains separate from a `VERIFIED` result.
- For changed tests or a new parent, re-verification on a RED route without a plan requires fresh owner approval, RED, GREEN, baseline inventory and independent review. Changed scope, stale refinement and unsupported routes pause for a decision.
- Historical commit comparisons check exact content and parent, so a copied candidate trailer cannot establish a match.
- Test copies preserve executable permissions on edited files, matching the mode kept by `verrun commit`.
- `--auto` verifies the approved commit, parent and contents on the local task branch before reporting success, including when resuming a completed task.
- `verrun report ID --compare-commit SHA` compares a local commit with the saved candidate and shows GREEN and final approval separately.
- `verrun report --stats --last N` summarizes recent activity, stop reasons, completion by scope, calls by stage and adopted or verified deliveries.

## 0.1.7 (preview), 2026-12-19

In short: Verrun can regenerate configured files during GREEN and include them in the reviewed commit. A final review finding can reach both writers in one correction round. At an interactive terminal, an automatic run can ask you to approve exact changes to existing tests and continue after your answer.

- An `--auto` run of a task whose specification changes existing test lines now asks the owner at the scope approval, after the diff, when the command runs at a terminal with interactive use on. The run continues after the owner's yes. Plan and final approvals stay automatic below deep risk. Deep-risk tasks still ask at each approval. Without interactive terminal use, the run stops at scope approval as before.
- A blocking finding of the final review or final security review whose `edits` name both an approved test file and an approved implementation file that a writer may still change now goes to both writers in one correction, test writer first, instead of only to the implementation writer. A test file with an approved test update does not count.
- `verrun new` and `verrun refine` check the project before the first model call by default at a terminal (standard input and output both a terminal); `--no-check` skips it, and pipes, scripts and CI are unchanged.
- Verrun's own settings let a task update `CHANGELOG.md`, as documentation, when the approved scope names it.
- An approved change of an existing test can now be the test that fails first. When its new lines carry the task's RED marker in an assertion message, Verrun makes the change before RED and runs it against the unchanged production code, so no second test has to repeat it. The scope approval says which changes are made before RED. The RED proof is bound to the exact test text that ran: GREEN and the final approval refuse any other text, and tests that change must fail before the fix again. Guarded modules and prompts changed, so every open task needs `verrun approve ID --baseline` once.
- `--check` on `verrun new` and `verrun refine` no longer trusts a passing record of `verrun check` from another source: after any change to a source file the checks run again before the first model call.
- The README has a quick start, a how-to table and a diagram of the parts.
- Under a typed `--max-calls`, a correction, a plan revision or a RED test correction starts only when its writer and the reviews that judge it all fit, and the stop says how many calls the round needs.
- A review finding may name in `edits` the files that must change. A blocking finding that names only files outside the approved scope stops the task at once, before any correction, plan revision or model call, and the files decide which writer corrects it. Findings without `edits` work as before. Guarded modules and prompts changed, so every open task needs `verrun approve ID --baseline` once.
- A plan review finding may carry an `origin` (introduced, missed, unresolved or decision). When every blocking finding of a plan review round is a decision, or a reviewer repeats a blocking finding on an identical plan, the task stops for the owner before any plan revision is called or counted, instead of ending at "Plan revision limit reached"; settle it and run `verrun refine ID`, or `verrun close ID`. Findings without `origin` work as before. Guarded modules and prompts changed, so every open task needs `verrun approve ID --baseline` once.
- A check in `[[quality.checks]]` may leave `reports` out and then passes on exit code 0: a linter, a type check, a formatter in check mode or a validation of configuration files can be a check without a script that writes JUnit XML. Its line in `verrun check` and in the summary of a GREEN says that no test report was asked for. A task may name test files only where at least one check has reports. Guarded modules changed, so every open task needs `verrun approve ID --baseline` once.
- At a terminal the live progress line starts with a mark that moves every second (`| / - \`), and a check or a model call shows its seconds from the first second. NO_COLOR now draws that line without colour; output that is not a terminal is unchanged.
- A project can name the files one of its own commands writes in `[[quality.derived]]` (a `name`, an `argv` and the `paths` it writes). Every GREEN build runs these commands first, in the candidate's folder, and adds what they changed below their paths to the candidate. Its hash, diff and commit include those files. The final approval, `verrun show` and the report group them by entry. No writer may name such a file. A command that writes outside its paths and the build folders, removes a file below its paths, leaves a file that is not text or adds a credential-shaped line stops the task, and a command that fails is a failed check under its name. Guarded modules changed, so every open task needs `verrun approve ID --baseline` once.
- Plan and final reviewers are told that a file the project's settings name as derived is written by a command of the project, never by a writer, so they judge it as following from its source and name the source file in a finding. Guarded prompts changed, so every open task needs `verrun approve ID --baseline` once.

## 0.1.6 (preview), 2026-12-18

In short: verrun can now tell you whether a project builds before a task spends its first model call, and where your accepted checks differ from what init would propose today. verrun check keeps a note of its last result that doctor shows, init offers a small Python or Maven starter in an empty repository, and a title the refiner got too long is asked for again instead of stopping the task.

**Upgrading:** nothing to do.

- `verrun init` in an empty repository, at a terminal, offers a small working starter: Python with unittest or Maven with Java 21. It shows every file in full and writes them only after a yes; nothing is run, downloaded or committed, and the end of init says how to commit the files. A repository that holds anything else, or where nobody can answer, is handled as before.
- `verrun init --review-checks` shows how the accepted checks in `.verrun/verrun.toml` differ from what init would propose today, with the reason where there is one, and changes the differing values only with a yes, leaving every other line as it was. `--json` prints the differences. `verrun check` points to it when a group of reports matched no file or held no test. init now lists `CHANGELOG.md` among the documentation files a task may change, when the file exists.
- `verrun new --check` and `verrun refine --check` run the project's checks before the first model call, and stop with no model call, the task still unrefined, when they fail; a record `verrun check` left that still holds and passed is trusted instead. `--no-check` skips it and is remembered for the task. A note names tracked source files that are not committed. The check runs only with `--check`, not by default at a terminal.
- `verrun check` leaves a small record, `.verrun/local/check/readiness.json`, of what it found: the source, the settings that decide how the checks run, and each check's result. `verrun check --json` names it in `readiness`, and `verrun doctor` prints one `Checks` line from it. No task reads it yet, and no check is skipped because of it.
- For a check that does not start Maven, `verrun check` says "The build could not fetch an artifact" instead of naming Maven.
- A refinement whose title is longer than 60 characters or on more than one line is asked for again once, as one with missing sections already was, instead of stopping the task. The two kinds share the one new attempt.

## 0.1.5 (preview), 2026-12-18

In short: an automatic run stops less often for reasons a person cannot act on, and says more when it does stop. A stop ends with why, what is safe and a next step that works; review findings are counted and shown; a build that fails although no test failed is explained and compared with the unchanged source.

**Upgrading:** guarded modules changed, so every open task needs `verrun approve ID --baseline` once. That approval keeps
the risk the task got when it was refined: a task of kind `security` that was refined with an earlier version keeps risk
`security`, also where the refiner would rate it `deep` today. For a fresh rating, run `verrun refine ID` before you approve.

- A task registered as kind `security` that the refinement rates `deep` keeps risk `deep`. `--auto` no longer approves its scope, plan or candidate, and it keeps every duty of security work: the plan, the independent security review of the plan and of the candidate, and adversarial tests.
- A test writer can no longer switch off an existing Python test by adding lines: a proposal that defines a name a second time in the same class or module, or that assigns, imports or deletes the name of an existing test, is refused before RED and goes back to the test writer.
- A build check that fails while no test failed (for example Maven exit code 1 with all tests passing, or a group of reports with no test) is now also built on the approved source. If that fails too, the task stops before any model is asked. The stop and the writer's correction prompt show what the build itself said, as untrusted build output.
- `--auto` stops and asks when a task changes production code and has no test file for it, instead of delivering untested code.
- In a later plan round, each plan reviewer gets the earlier plan and its own earlier findings, so it can say what was fixed.
- A model call that failed for another reason is no longer reported as "out of quota".
- A task closed with `verrun close ID --delivered-by-hand` stays closed, and the Next line after it names a command that works.
- `verrun new ... --auto` runs the request that was typed. It could start an older saved request with the same beginning.
- A stop ends with three things: why it stopped, what is safe to do, and a next step that can succeed.
- Final-review findings of different kinds (tests, code, documentation) are corrected in one correction instead of one per kind.
- A review's findings are counted in one line, and the blocking ones are shown in bold.
- One rule decides which approved test file a reported test belongs to. Two places could disagree, which refused valid test changes.

## 0.1.4 (preview), 2026-12-17

In short: `verrun status` shows what is open first, the final approval says what was chosen for you and whether the change is
committed, and `verrun init` proposes checks that fit more Maven and Gradle projects. Fewer runs stop over a detail in an answer.

**Upgrading:** guarded modules and a prompt changed, so every open task needs `verrun approve ID --baseline` once.
An answer saved for a stage that was not finished is asked for again.

- `verrun status` without an ID shows only open tasks, those that wait for you first, and counts the finished ones. `status ID`, `status --json` and `list` still hold every task. A cancelled task no longer says that it waits for an approval.
- The final approval and `verrun report` show **Chosen for you**: what the refiner decided where the request left a choice open.
- After a final approval without a commit, the last line says so and names `verrun commit ID`. `verrun status` says it too, and so does a declined or interrupted `verrun commit`. The commit message and the report shorten the command you typed.
- Ctrl-D at a question stops the command with one line instead of a traceback. No answer counts as no.
- `verrun init` asks for test reports only from the Maven modules that have tests. A module without tests made `verrun check` fail although Maven succeeded.
- The engine records which task, stage, source, plan and diff an answer belongs to. Models no longer repeat these values, so a
  typing error in one of them cannot cost a paid answer. An answer is also refused when the source changed while the model worked.
- A Gradle build that could not download a dependency or Gradle itself pauses the task as a failure of the environment, as
  for Maven. A plugin that cannot be fetched stays an ordinary failure: Gradle prints the same words when it does not exist.
- `verrun suggest` marks a suggestion that only adds tests and says what a passing test means. It mentions uncommitted changes only when they touch the files it searched.
- `verrun init` proposes the resource extensions it finds under `src/main/resources`, so a task can change those files.
- `verrun init` and `verrun setup` show a small wordmark in a terminal.
- A commit of test files only gets the prefix `test`, and the list of files before a commit names only files that differ from the baseline. `verrun status` says who allowed extra model calls, and a cancelled or completed task is no longer said to be resumable.
- `verrun init` and `verrun setup`: an answer to `[d/W]` that is not understood is asked once more, the next step follows the state of the repository, and the draft of README.md and AGENTS.md gets the checks you accepted.
- `verrun close ID --delivered-by-hand [--commit SHA]` records a task a person finished. `verrun report --stats` shows the autonomous share: completed tasks the engine committed without a raised limit, a takeover or a correction by a person, of all closed tasks that record this. The calls of `verrun suggest` have a line of their own.
- When one independent reviewer fails, the others finish and their reviews are saved. `verrun resume` calls only the reviewer that failed.
- The scope approval names the files that the specification mentions but the scope leaves out. `--auto` stops there when the specification asks for a change of a file that no task may change under `[classification]`.
- On the route without RED, the new tests run once on the unchanged production code before the implementation writer is called. The writer and the final reviewer are told the result, and `verrun status` and `verrun report` show it. It is not RED evidence and never stops a task. Two prompt texts change, so an open task needs `verrun approve ID --baseline` once.
- When the refiner leaves out a required section of the specification, it is asked once more with the reason, within the call limit. A refused answer is no longer saved for reuse, so `verrun resume` asks again instead of meeting the same refusal.

## 0.1.3 (preview), 2026-12-16

In short: the same engine as 0.1.2 with a new README. Nothing in the rules, the prompts or the commands changed, so an open task needs no new baseline approval.

- The README is rewritten around a new user's first task: install, `verrun init`, `verrun check`, one small task, and what each approval means.
- Links in the guide that led nowhere are corrected.

## 0.1.2 (preview), 2026-12-16

In short: `verrun check` runs your build checks with no model call, `verrun suggest` proposes small tasks with one, and `verrun report --stats` adds up what every task cost. `init` proposes checks for Gradle projects with the wrapper. Runs stop less often for something a writer can correct, and earlier when a correction gets nowhere. Saved logs and evidence hold fewer ways for a credential to slip through.

**Upgrading:** guarded modules and prompts changed, so every open task needs `verrun approve ID --baseline` once. Finish or cancel what is open first if you can.

- `verrun init` proposes the build checks for a Java or Kotlin project built with the Gradle wrapper. The check is `./gradlew --no-daemon --console=plain clean build`, the RED run is `test --tests` for the task's test class, and both read the JUnit XML in `build/test-results/test/`. The projects come from `include("name")` in the settings script and the JDK from `jvmToolchain(N)` or `JavaLanguageVersion.of(N)`, named from Java 17. The checks get a Gradle home of their own (`cache_env = "GRADLE_USER_HOME"`), and no Gradle program is required on PATH. A build without a usable wrapper, nested, computed, conditional, moved or renamed projects, a settings script that applies another, composite builds, Kotlin Multiplatform, Android and a source file in a folder named `build` get a reason instead of a proposal. A repository that got a Maven or Python proposal before still gets it. Tried on one Java project with one Gradle project; Kotlin and several projects are not yet tried on a real build.
- `verrun suggest [TYPE] [--path FOLDER]` proposes up to three small tasks before `verrun new`, each with the command that starts it. It makes one model call with the refiner's provider, model and effort, under the same consent and the same reported quota as a task, and never a second one: an answer that cannot be used, a provider error and a timeout end the command with an error. The model reads a read-only copy of the workspace and gets the recent commits from the controller. A suggestion is shown only when the controller found its evidence, a quote that is in a workspace file exactly once or a commit that exists, with at least one piece of code or history; with `TYPE` and `--path` only suggestions of that kind and inside that folder. The rest is dropped and counted with the reason. Nothing in the repository changes and no task is registered or started. The code that records a model call and reads the reported quota is now shared by tasks and this command; a task behaves as before.
- `verrun check`, with `--json`, runs the checks of `[[quality.checks]]` on a copy of the working tree as it stands, the way a GREEN runs them, without a model call, a sign-in, a consent or a task. It shows for each check whether it passed, its exit code and time, what each group of reports held, the suite names as the reports write them, and in plain words when a report pattern matched no file or the reports ran no test. Files a check left outside `build_directories` and source files it changed are named. A mistake in `[quality]` is then found before a task has spent model calls reaching its first check. The logs are in `.verrun/local/check/logs` and are replaced by the next run; nothing there is evidence of a task. `[quality.red]` is not tried.
- A check can start a script in the root of the repository as `./name`, such as `./gradlew`. It was refused as an invalid path, so a wrapper needed `["sh", "gradlew", ...]`. The command is started as written. What follows the `./` is held to the rules of every repository path: no `..`, no absolute path, nothing under `.git` and no `.env` file.
- A source file inside a folder that `build_directories` lists stops a task where it starts, before the refinement calls a model, and when a new baseline is approved. It was only found when the first check was about to run, after the calls for the refinement, the tests and the implementation. The message names the file and the folder and says what to change, and `verrun doctor` reports the same and is not ready. What `build_directories` means has not changed: a name matches a folder at any depth.
- A failed Maven check counts as a blocked build environment only when Maven itself says an artifact could not be fetched: its help link names a resolution error, or a goal failed on artifacts that could not be resolved, found or transferred. The words were looked for anywhere in the output, so a test that failed on Spring's `Could not resolve placeholder` or on an `UnknownHostException` stopped the task for the owner instead of going to a writer. A parent POM and a Surefire test provider that cannot be fetched are now recognized; they were missed when Maven ran offline.
- An automatic run tests a correction that proposes no file changes itself. When the build checks fail and the writer answers that nothing needs to change, a run with `--auto` builds the same candidate once more, without a model call and under the rules of `--recheck`. If the checks pass the run goes on, and the final reviewer, REPORT.md and `verrun status` say that the first build failed, on which check and test, and that the unchanged candidate passed when built again, so an unstable test is not hidden. If they fail again the run stops as before. It happens once per task, never for a failure in the task's own tests, and never without `--auto`. The correction call stays counted.
- Three stop messages say how to go on. `verrun approve ID` on a task that is paused or blocked at an approval names `verrun resume ID`, which asks again; nothing is approved from an interrupted stage. A text that matches a registered task says whether the whole text or only the first line matched and where that task stands, and that a new task needs a different first line when the old one is cancelled or completed. "Another controller owns this task" names the command, the process and its terminal: the controller that holds the task leaves them in its lock file, and a refused controller shows them only when they match a strict pattern.
- `verrun status` counts every finished model call, also while a running command waits for your answer at an approval. It showed the calls as they were last saved, so a run that had made eight calls could say two until the command ended. Status still writes nothing.
- A task can change existing test lines when the request changes what they check. The refinement lists the exact old and new lines with the reason, a person approves them as a diff with the scope, and the engine makes exactly those replacements after RED and before GREEN. No model gets write access to an existing test line, `--auto` never approves such a change, and before GREEN and at the final approval every other existing line must still be there. The reviewers see the list and are asked whether a check was weakened; a wrong line stops the task for the owner. A task without such changes works as before. The changed rules and prompts change the policy hash: open tasks need a new baseline approval.
- Saved evidence no longer holds a credential that line breaks run through. The saved copies of stdout.log, stderr.log, antigravity.log and a role's report.md mask it on every line it spans, also when the break is in its label, is written as an escape, or comes twice. Lines of words, names, numbers and file paths after a whole credential stay. A line without spaces that looks like none of these goes with the credential, and so do one or two ordinary lines right after it. Two kinds cannot be told from ordinary text and stay: a value in which every line looks like a word, a name or a number, and such a last line right after a first line long enough to be a whole credential. A line that ends in a host and a port is not read as a user and a password that go on in the next line. The checks that refuse an edit with credential-shaped text are unchanged. A provider's antigravity.log that cannot be read is replaced by one line that says so, a folder or pipe in its place too, and a link is removed without opening what it names. The result of the call is saved and the snapshot deleted in every case; only a raw log that can be neither cleaned nor removed stops the task, which names the file to delete. Control characters in the name, type or message of a failed test are shown as `?`. This changes no guarded file: open tasks need no new baseline.
- The test writer is told what the RED check asks for: every new test of what the change adds or fixes fails on an assertion, at least one does, and a new test that guards behavior that stays may pass. The answer to a refused RED says the same. The check itself is unchanged. The new prompt text changes the policy hash: open tasks need a new baseline approval.
- A plan review can mark a finding as a `note`, as a final review already could. A plan whose reviewers have only notes is no longer revised and reviewed again: the writers and the final reviewers get the notes, and the plan approval shows them and is bound to them. A finding that would give a wrong result, such as a missed criterion, broken behavior or an open design decision, is `blocking` and sends the plan back, also when the reviewer approved. A finding the security reviewer flags as a security defect is always blocking, and the other reviewers are told the same of theirs. A review without findings works as before. The changed rules and prompts change the policy hash: open tasks need a new baseline approval.
- `verrun report --stats`, with `--json`, shows totals over every saved task: outcomes, model calls, tokens per role and provider, active time, and the cost per completed task with cancelled tasks included. It reads the saved state only.
- `verrun report ID` no longer refuses after a change in the source, and no longer moves a cancelled task to Blocked. An error or Ctrl-C in the report leaves the task where it was. A cancelled task is shown as cancelled in every view, also when its baseline is out of date. The report leaves out the line counts of changes that are not verified when the source changed after the baseline.
- The planner, the orchestrator and every plan reviewer are now told how the task is verified: RED and then GREEN, with the name of the RED suite, or GREEN only. A plan for a task without RED is no longer sent back because it has no test that fails first. The new prompt texts change the policy hash: open tasks need a new baseline approval.
- GREEN now proves that each test that failed in RED ran and passed. A RED test that the build checks never ran, skipped, or only ran under that name in another module or class stops the task for the owner, who sees its name, instead of going unnoticed behind the counts. Reports with the same file name from different modules are all kept in the evidence. The unittest runner writes an attribute `origin` on each testcase. The changed rules change the policy hash: open tasks need a new baseline approval.
- Saved RED and GREEN evidence counts only under the rules it was made with. After a new baseline with changed rules, scope or verification, the checks run again also when the candidate is the same. Evidence that an earlier version saved is not reused. This changes no guarded file: open tasks need no new baseline.
- The saved provider logs no longer hold a credential that a JSON escape hid, such as a token after a label and an escaped tab or a key right after an escaped line break. Every quoted text in stdout.log, stderr.log and antigravity.log is also read without its escapes, four levels deep, and only a text that held a credential is written anew. Text that is nested deeper is left out. A log in which a credential can still be found afterwards, or whose redaction fails, is replaced by one line that says so. This changes no guarded file: open tasks need no new baseline.
- A correction that makes no progress stops the task before it costs another model call. The stop comes when the same candidate fails a check in the same way again, or when a writer sends the same refused edits again for the same candidate. It names the check or the reason and the owner's ways on. Times, addresses, folders and other numbers in a failure message do not count as a difference. A changed candidate, another failure or a new review finding gets its correction as before. The changed rules change the policy hash: open tasks need a new baseline approval.
- A formatting slip in a final reviewer's finding no longer stops the task: line breaks and tabs become spaces, a credential is redacted, and up to 50 findings of up to 2 000 characters are kept and counted in the verdict. The terminal shows the first 300 characters of each, blocking ones first, and says where the rest is. A finding with a wrong structure, an unknown severity, control characters or nothing left but a credential still stops the review. The changed rules change the policy hash: open tasks need a new baseline approval.
- A test correction can change a new test file with small edits. The earlier proposal of a test file that the task creates is kept and shown to its writer, also when a final review sends the tests back, so a large test file no longer has to be written again in full within the limit for new files. One edit with an empty before text still replaces the whole file. A test file that was there before the task works as before: its proposal is dropped, and its existing lines stay protected. The writer is now told what was dropped and must be sent again. The changed rules change the policy hash: open tasks need a new baseline approval.
- A writer's answer whose edits are too large, too many or wrongly formed goes back to that writer with the reason, within the correction and call limits, instead of stopping the task. Edits outside the approved scope, through a symlink, in a stage that changes no files or with credential-shaped text stop the task as before, also when the answer has a correctable error too. Credential-shaped text is now found in every part of an edit, not only in its `before` and `after` text.
- A plan now declares the files it writes. The planner and the orchestrator return `plan_files`, one path and change (`create`, `modify`, `add_tests` or `change_tests`) per file, and the controller checks that declaration before every plan review instead of reading the plan's prose. A file outside the approved scope, a change to existing test lines or an empty declaration stops the plan before any reviewer is called, with every such file named. Plan reviewers compare the declaration with the plan text. A plan without a declaration is checked as before. The new prompts and the change to `intake.py` change the policy hash, so open tasks on an upgraded engine need a new baseline approval.
- The final code reviewer can suggest up to two project conventions in the existing review call. They stay pending in local task evidence and appear in `verrun report ID`. Verrun leaves `AGENTS.md` unchanged. The new prompt and validation rules change the policy hash. Open tasks need `approve ID --baseline` after an upgrade.

- Verrun’s own isolated build now includes the documentation instructions its package test reads. This workspace change requires a new baseline for open tasks in this repository.
- `verrun report ID` now shows tokens by role alongside provider totals. The JSON benchmark adds `tokens_by_role` and keeps `tokens` grouped by provider.
- In this repository, documentation tasks have dedicated writing instructions, a document-only scope and a factual review against the source. These project instructions change the policy hash for tasks on Verrun itself.
- The refiner distinguishes internal implementation choices from design decisions when recommending Fast. The prompt changes the policy hash. Open tasks on an upgraded engine need a new baseline approval.
- Developing Verrun with Verrun no longer needs a second repository: the settings are in `.verrun/` here, so an installed release runs a task on Verrun in this checkout, on the ordinary paths `src/` and `tests/`. `docs/DOGFOODING.md` has the checks that the controller is the installed release and not this checkout. `profiles/verrun-engine/` moved to `.verrun/`, and the source distribution leaves out `.verrun/local/` and `.verrun/verrun.local.toml`.
- `verrun status ID` shows the subscription limits Claude reported with the task's last call: the five-hour and seven-day windows, when each resets, and whether extra usage is off. They come from the output of the call itself: no extra call, no credential read. Only an explicit `rejected` status with a future reset blocks a call before it starts. The stop shows the reset time and consumes no approved call. No controller module an approval depends on changed, so open tasks keep their policy hash.

## 0.1.1 (preview), 2026-12-12

- Every role gets the project's `AGENTS.md` in its prompt, up to 4096 bytes, marked as the project's own text that changes no rule, verdict or scope. A longer file is cut with a notice; a missing, empty or linked file leaves the prompt as it was. Credential-shaped text is replaced before the cut. The refiner keeps its excerpts as well. A task keeps the text it got with its baseline, through every stage and after `resume`, and takes the file again only with a new baseline; a task approved before this version gets none until then.
- Two new prompt files change the policy hash: a task that was open before this needs `approve ID --baseline` once.
- The shared defaults review on `claude-opus-5-5` instead of `claude-fable-5-2` (architect, code reviewer, security reviewer, still with effort high). On Claude plans Fable has a tighter allowance of its own, and three review roles used it up on ordinary tasks. A project that wants Fable names it per role in `.verrun/verrun.local.toml`; to save quota, set the reviewers to `claude-sonnet-5-5` there. The settings are part of the policy hash: an open task on the defaults needs `approve ID --baseline` once.
- An edit to a file outside the approved scope is refused with the file's name in the message.
- A heuristic preflight check of the plan, before any reviewer is called: a plan that names a new file outside the approved scope stops, with the file named. It reads the plan's text without a model and counts a path only where the plan marks it as new ("create", "new file", "(new)") and the path is neither in the repository nor among the approved files. It is not a full scope validation: a plan that changes an existing file outside the scope, or names a new file some other way, passes it. The edit contract is unchanged and still refuses every edit outside the approved files.
- The self-hosting profile lets a task be approved to change the engine's prompt wording: `.txt` under `engine/src/verrun/prompts`, and no other text file.
- README and roadmap for the launch: Homebrew first under Install, status badges, one subscription is enough, an excerpt of a whole run, what RED, independent review and "not a sandbox" mean, and the next steps in order.

## 0.1.0 (preview), 2026-12-12

The first version under the name Verrun and as an installable package. Before this the tool was "AI Software Factory" inside the httpkt repository; `docs/MIGRATING.md` says what changed and what does not carry over.

- The command `verrun`, Python 3.11+, standard library only.
- `verrun init` proposes build and test settings for Maven projects and for Python projects tested with `unittest`, written only after a yes at a terminal, or with `init --accept-proposal` where nobody can answer.
- `verrun setup --provider codex|claude|gemini` puts every role on one signed-in provider, for an owner with one subscription or a project kept to one. The proposed roles and models are shown before anything is written, and it needs a terminal. Reviews then run in separate sessions of that provider, not in separate providers; `verrun models` and the scope approval say which applies. A role moved to Gemini uses the model's preset and does not keep the effort it had.
- Fast and Standard pipelines, hard model-call budgets, executed RED and GREEN checks, independent reviews, approvals bound to the exact scope and candidate, checkpoints, local commits on `verrun/<ID>`. No merge, no push, no API keys.

Fixed after the first run with real models on another project:

- `init` writes a draft as Markdown when the model returns it as a quoted JSON string, and refuses one that is still a single line of escapes.
- A document `init` writes is added to `[workspace].files` and `[classification].documentation_files` in the settings it proposed. Settings someone has edited are left alone, with a note on what to add.
- A model remembered for `init` no longer makes `setup` skip the question about which providers to use.
- `refine` reads a file named with a `..` detour under its plain path. Files a writer may change must still be exact, and a path that leaves the repository is refused.
- `resume ID --auto` refines a task that is not refined yet, as `new --auto` does.
- The plan and review prompts say that the stage changes no files. Edits returned there are refused with a message that says so.
- A commit in a project with its code straight under `src` gets no scope: `feat: Add lookup`, not `feat(src): Add lookup`.
- After a stop at `--max-calls`, the text says to run the shown command with a higher limit.
- Reading the settings changed for the Gemini move, in a module the policy hash covers: a task that was open before this version needs `approve ID --baseline` once.
- The guide, the self-hosting profile and the tests use generic examples: nothing names the project Verrun grew up in.
