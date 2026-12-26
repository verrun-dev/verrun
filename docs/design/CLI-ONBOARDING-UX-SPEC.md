# CLI Onboarding & Check UX-spesifikasjon (`init`, `setup`, `check`, `doctor`, `suggest`)

**Status:** Designspesifikasjon (ingen produksjonskode endret)
**Omfang:** `src/verrun/ui.py` (ny), `initialize.py`, `onboarding.py`, `check.py`, `review_checks.py`, `suggest.py`, `main.py`
**Policy-hash:** Uendret — ingen vernede filer (`core.py`, `providers.py`, `quality.py`, `intake.py`, `rules.py`, `classification.py`, `unittest_junit.py`, `prompts/`) berøres.

---

## 1. Feilanalyse fra Warp-økten (rotårsaker i dagens kode)

Gjennomgangen av den faktiske økten i Warp avdekket fem konkrete rotårsaker i kodebasen:

1. **Navnekollisjon i toppoverskrifter ([onboarding.py:296](file:///Users/tandersen/git/verrun/src/verrun/onboarding.py#L296) vs. [check.py:206](file:///Users/tandersen/git/verrun/src/verrun/check.py#L206) vs. [onboarding.py:625](file:///Users/tandersen/git/verrun/src/verrun/onboarding.py#L625))**
   - `doctor_text()` starter med `Verrun check · {root}` — nøyaktig samme tittel som `check.text()`!
   - `setup()` mangler sin egen `Verrun setup · {root}`-overskrift (i motsetning til `context_setup()` i [initialize.py:1113](file:///Users/tandersen/git/verrun/src/verrun/initialize.py#L1113)) og dumper hele `doctor_text(root, found, next_step=False)` via uformatert `out=print`. Brukeren svarte `y` på `Continue to setup now? [Y/n]` og ble møtt av en ensfarget, 35-linjers hvit tekstvegg med overskriften `Verrun check`.

2. **Ingen linjebryting på ordgrenser ([onboarding.py:697-701](file:///Users/tandersen/git/verrun/src/verrun/onboarding.py#L697-L701))**
   - `The project's roles: claude: architect, ...` bygges som én enkelt streng (~167 tegn), etterfulgt av én instruksjonslinje (~200 tegn). Uten `textwrap` på ordgrenser klipper terminalen midt inni ord (`t` / `est_writer`, `separat` / `e`).

3. **Syntakskollisjon i hakeparenteser `[...]` på tvers av spørsmålene**
   - Brukeren svarte nettopp `y` på `[y/N]` ([initialize.py:339](file:///Users/tandersen/git/verrun/src/verrun/initialize.py#L339)) og `[Y/n]` ([initialize.py:1097](file:///Users/tandersen/git/verrun/src/verrun/initialize.py#L1097)).
   - Neste spørsmål ([onboarding.py:702](file:///Users/tandersen/git/verrun/src/verrun/onboarding.py#L702)) bruker *samme hakeparentes-posisjon* for en liste av standardverdier: `Which signed-in providers do you want to use? [codex, claude, gemini] `.
   - Samtidig brukes `[...]` og `(...)` inkonsekvent i resten av onboarding-flyten:
     - [initialize.py:617](file:///Users/tandersen/git/verrun/src/verrun/initialize.py#L617): `[codex, claude, gemini] (codex)` (hakeparentes = valgmuligheter, parentes = default)
     - [initialize.py:632](file:///Users/tandersen/git/verrun/src/verrun/initialize.py#L632): `Model (gpt-6.2-sol):` (parentes = default, ingen klammer)
     - [onboarding.py:741](file:///Users/tandersen/git/verrun/src/verrun/onboarding.py#L741): `terminal, intellij, vscode, manual [terminal]` (uten klammer = valg, klammer = default — og tastefeil ignoreres stille!)

4. **Umiddelbar avbrytelse ved første tastefeil ([onboarding.py:702-706](file:///Users/tandersen/git/verrun/src/verrun/onboarding.py#L702-L706))**
   - Mens `[d/W]` ([initialize.py:817](file:///Users/tandersen/git/verrun/src/verrun/initialize.py#L817)) og starter-valget ([initialize.py:944](file:///Users/tandersen/git/verrun/src/verrun/initialize.py#L944)) allerede bruker `for attempt in (1, 2):`, splitter `setup()` svaret `"y"` til `["y"]`, konstaterer at `"y"` ikke er i `working`, skriver `Unknown or missing provider in: y. Nothing was written.` og returnerer `1` uten ny sjanse.

5. **Manglende kommandogrense mot neste køede kommando**
   - Når `setup` feiler med én enkelt hvit tekstlinje uten tydelig sluttmarkør, starter neste køede kommando i skallet (f.eks. `; verrun check`) umiddelbart sin live-spinner (`/ [GRADLE] Working · 24 s`) på linjen rett under. Det ser ut som `setup` fortsatte å kjøre på tross av feilen.

---

## 2. Feilsikker interaksjonskontrakt (Prompt Grammar & Error Recovery)

Én felles kontrakt gjelder for alle interaktive spørsmål i Verrun. Hakeparenteser `[...]` reserveres **utelukkende** for enkelttast-valg.

### 2.1 Fire strengt adskilte spørsmålstyper

| Type | Prefiks | Syntaks | Tillatt input | Feilhåndtering |
| --- | --- | --- | --- | --- |
| **A. Binær ja/nei** | `?` | `? <Question>? [y/N]: ` / `[Y/n]: ` | `y`, `yes`, `n`, `no`, `Enter` (stor bokstav = default) | Re-prompt maks 2 ganger: `↳ Answer y or n (Enter = no).` Aldri stille antakelse ved samtykke. |
| **B. Enkeltvalg** | `›` | `› <Prompt> (1-N or name, default: 1 · terminal): ` | Nummer (`1`), navn (`terminal`), `Enter` (= default) | Valg listes alltid på egne linjer (`1.`, `2.`, …) over spørsmålet. Re-prompt maks 2 ganger. Aldri stille fallback ([onboarding.py:741](file:///Users/tandersen/git/verrun/src/verrun/onboarding.py#L741)). |
| **C. Flervalg (providers)** | `›` | `› Providers to use (Enter = all, or names/numbers in priority order): ` | `Enter`, `all`, `*`, eller tall/navn med komma eller mellomrom | Egen 3-raders justert tabell over spørsmålet. Spesialhjelp for `y`/`yes`. Maks 3 forsøk (se §2.2). |
| **D. Styringsgodkjenning** | `?` | Samme `?`-prefiks, lest fra `/dev/tty` med `termios.tcflush` | `y`, `yes`, `approve`, `c`/`commit` (der tilbudt), `n`, `Enter` | Beholder [main.py:83](file:///Users/tandersen/git/verrun/src/verrun/main.py#L83) sin sikkerhetskontrakt mot piped/agent-svar. Ved avslag vises tydelig footer (`✗ Approval declined`). |

**Hvorfor nummerert + navngitt hybrid-input fremfor rå piltast-avhuking (`curses`/raw `termios`)?**
Rå TUI-biblioteker eller `termios` raw mode bryter lett i Warp AI-blokker, SSH-sesjoner, `tmux`, skjermlesere og Verruns eksisterende pty-testrammeverk (`converse()` i `tests/init_support.py`). Hybrid-input gir lavest mulig tastefeilrisiko, støtter prioritert rekkefølge (`2, 1`), og krever null eksterne avhengigheter (Python 3.11+ stdlib).

### 2.2 Tilgivende tolking og re-prompt-maskin for provider-valg (`ask_providers`)

Merk at **rekkefølgen betyr noe**: `local_sections()` ([onboarding.py:456](file:///Users/tandersen/git/verrun/src/verrun/onboarding.py#L456)) setter `target = usable[0]`, slik at roller på bortvalgte providers flyttes til den *første* provideren brukeren oppgir.

Parser-regler (i denne rekkefølgen):

1. **Tom streng (`Enter`), `all`, `*`** → velger alle tilgjengelige/brukbare providers i standardrekkefølge.
2. **Spesialfelle for `y` / `yes` (løser Warp-feilen direkte):**
   - Tolkes **verken** som fatal feil eller blind bekreftelse.
   - Skriver én gul hjelpelinje og spør på nytt **uten å telle som feilforsøk** (maks én slik påminnelse før den teller):
     ```text
       ↳ Did you mean all signed-in providers (codex, claude, gemini)?
         Press Enter to confirm, or type names/numbers (e.g. 1, 2).
     ```
3. **Tokenisering:** Split på `,` og/eller mellomrom (`re.split(r"[\s,]+", answer)`), `lower()`, fjern duplikater og **bevar rekkefølgen**.
   - Tall `1..N` mappes til rad `#1..#N` i den viste rollematrisen.
   - Navn valideres mot kjente providers i `cfg["providers"]`.
4. **Kjent, men ikke tilgjengelig provider** (f.eks. `gemini` når `agy` mangler eller ikke er innlogget):
   ```text
     ! gemini (agy) is not signed in here.
       Available: 1=codex, 2=claude (or press Enter for both).
   ```
5. **Ukjent token** (f.eks. `cluade`):
   ```text
     ! Unknown provider 'cluade'.
       Enter names or numbers from 1=codex, 2=claude, 3=gemini, or Enter for all.
   ```
6. **Maks 3 feilforsøk på rad** → avslutter kontrollert med exit-kode `1` og rød footer (`✗ Setup aborted · nothing written to .verrun/verrun.local.toml`). Ved `Ctrl-C` / `Ctrl-D` returneres exit-kode `130` med samme tydelige sluttmarkør.

### 2.3 Tydelige kommandogrenser (Header, Overgang og Outcome Footer)

Hver kommando (`init`, `setup`, `doctor`, `check`, `suggest`) får:

- **Unik toppbanner (bredde `min(columns, 78)`):**
  - `━━ Verrun init · <project> ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━`
  - `━━ Verrun setup · <project> ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━`
  - `━━ Verrun doctor · <project> ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━` *(erstatter dagens feilaktige `Verrun check · {root}` i `doctor_text()`!)*
  - `━━ Verrun check · <project> ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━`
  - `━━ Verrun suggest · <project> ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━`
- **Eksplisitt sluttmarkør (Footer):**
  - **Suksess (`exit 0`):** `✓ <Command> complete · <kort oppsummering>` (fet grønn)
  - **Ufullstendig (`exit 1`, f.eks. manglende samtykke):** `⚠ <Command> incomplete · <årsak>` (fet gul)
  - **Avbrutt / feilet (`exit 1` eller `130`):** `✗ <Command> aborted · nothing written to <fil>` (fet rød), **alltid** fulgt av en dimmet horisontal skillelinje (`─` * 78) og tom linje slik at en køet kommando i terminalen (`/ [GRADLE] Working · 24 s`) er visuelt adskilt.

Ved kjedet overgang `init` → `setup` (når brukeren svarer `y` på `Continue to setup now? [Y/n]: `) printes `✓ Init complete · .verrun/verrun.toml written`, én tom linje, og deretter `━━ Verrun setup · <project> ━━`. Wordmarken vises fortsatt bare én gang per brukertastet kommando (beholder gjeldende oppførsel i [main.py:1318](file:///Users/tandersen/git/verrun/src/verrun/main.py#L1318)).

---

## 3. Semantisk farge-, typografi- og layoutkontrakt

### 3.1 Maks 6 semantiske ANSI-roller

Verrun bruker kun standard 16-fargers ECMA-48 SGR-koder `{0, 1, 2, 31, 32, 33, 36}` — aldri `\x1b[90m` (bright black, dårlig kontrast i lyse terminaler) og aldri hardkodede RGB-verdier. `\x1b[2m` (Dim) skalerer automatisk mot forgrunnsfargen i både **Warp Dark** og **lyse temaer**, og harmonerer med den eksisterende paletten i [progress.py:113-121](file:///Users/tandersen/git/verrun/src/verrun/progress.py#L113-L121).

| # | Rolle | SGR-kode | Bruk | Eksempel |
| --- | --- | --- | --- | --- |
| 1 | **Actionable Command** | `\x1b[1;36m` (fet cyan) | Kommandoer brukeren kan kopiere og kjøre. **Alltid** på egen 4-mellomroms innrykket linje uten `$`-prefiks (slik at trippelklikk kan limes rett inn i zsh), aldri gjemt inne i prosa. | `    verrun setup` |
| 2 | **Primary / Heading** | `\x1b[1m` (fet) | Seksjonstitler, aktive fil-/binærnavn, provider-navn og spørsmålstekst. | `Environment & sign-in`, `verrun.local.toml` |
| 3 | **Muted / Context** | `\x1b[2m` (dim) | Katalogprefikser, hjelpetekst, linjerammer (`━`, `─`, `↳`), kommentarer (`# ...`) og suitelister. | `.verrun/`, `~/.nvm/…/bin/` |
| 4 | **Success / Verified** | `\x1b[32m` / `\x1b[1;32m` (grønn) | Beståtte sjekker, bekreftede innlogginger, fullførte kommandoer. | `✓ signed in`, `✓ passed`, `✓ Setup complete` |
| 5 | **Warning / Pending** | `\x1b[33m` / `\x1b[1;33m` (gul) | Manglende samtykke, redusert uavhengighet, re-prompt-hint, ufullstendig status. | `⚠ not confirmed`, `⚠ session review`, `↳` |
| 6 | **Error / Aborted** | `\x1b[31m` / `\x1b[1;31m` (rød) | Manglende verktøy, feilede sjekker, avbrutt kommando. | `✗ missing`, `✗ FAILED`, `✗ Setup aborted` |

**Fallback-kontrakt (ingen ANSI):**
Ved `NO_COLOR` satt, `TERM=dumb`, `--json`, pipe/redirect (ikke-TTY) eller CI (`CI_VARIABLES` i `progress.py`), sendes **null** ANSI-sekvenser. Kolonnejustering, linjebryting, symboler (`✓`, `⚠`, `✗`, `›`, `?`, `↳`) og tydelige statusord (`signed in`, `SETUP REQUIRED`, `aborted`) gjør fortsatt hele utskriften lesbar i ren tekst.

*(Merk: `tests/test_terminal_style.py` sjekker `ALLOWED = {"0", "1", "31", "32", "33", "36"}` på workflow-linjer fra `progress.say()`. Når `ui.py` brukes for onboarding/check-visningene og holder seg adskilt fra `progress.say()` sine eksisterende mønstre, påvirkes ikke workflow-testene.)*

### 3.2 Filstier, binærstier og visning av kommandoer

- **Repo-relative filer (`fmt_path`):** Katalogprefikset dimmes, filnavnet er fet:
  - `.verrun/` *(dim)* + `verrun.toml` *(fet)*
  - `.verrun/` *(dim)* + `verrun.local.toml` *(fet)*
- **Systembinærer:** `$HOME` forkortes til `~`. Hvis katalogprefikset er lengre enn 36 tegn i en kompakt tabell, forkortes midtleddene (`~/.nvm/…/bin/` *(dim)* + `claude` *(fet)*). Full sti vises fortsatt i `verrun doctor --verbose` og alltid i `--json`.
- **Ingen skjulte kommandoer i prosa:**
  - *Før:* `Subscription use confirmed: no · verrun setup saves it for this project`
  - *Etter:*
    ```text
      Subscription use    ⚠ not confirmed
        verrun setup
    ```
    (eller i `setup` sin `Next`-blokk der den uansett hører hjemme, som én samlet kommandoblokk med `#`-kommentar i dim).

### 3.3 Kompakt 3-raders rollematrise & ord-bevisst linjebryting

Erstatt den 167 tegn lange semikolon-setningen i [onboarding.py:697](file:///Users/tandersen/git/verrun/src/verrun/onboarding.py#L697) med en kolonnejustert tabell per provider:

```text
  #  Provider  Status        Assigned roles
  1  codex     ✓ signed in   developer, orchestrator, planner, refiner
  2  claude    ✓ signed in   architect, code_reviewer, security_reviewer
  3  gemini    ✓ signed in   documentation, test_writer, tester
```

- Alle prosatekster wrappes via `textwrap.fill(text, width=min(columns, 84), break_long_words=False, break_on_hyphens=False)` slik at `test_writer`, `security_reviewer` og `separate` aldri deles midt i et ord.
- Hvis en providers roller blir lengre enn terminalbredden, wrappes de med hengende innrykk under kolonnen `Assigned roles` (kolonne 30).

### 3.4 Komprimert miljøsjekk inne i `setup`

`setup()` skal **ikke** lenger dumpe alle 35 linjene fra `doctor_text()` (som `Credential variables kept away from agents`, `Pipelines`, `Optional tools` i lang liste). Det hører hjemme i `verrun doctor`!
I `setup` vises bare det som styrer valgene brukeren straks skal ta (ca. 8–10 linjer):
- `Environment & sign-in` (providers med status og kortet binærsti + evt. manglende Java/build-verktøy).
- Én dimmet peker: `Run verrun doctor for full diagnostics.` (som egen linje).

---

## 4. Komplette Før/Etter-mockups

### 4.1 FØR (faktisk Warp-økt gjenskapt linje for linje)

```text
Continue to setup now? [Y/n] y

Verrun check · /Users/tandersen/git/piloter/webshop-orders
Version and help probes only: no model call, no account usage check.

Required
  python   3.14.3
  git      /usr/bin/git

AI providers (at least one signed-in official CLI)
  codex    0.173.0 · /opt/homebrew/bin/codex · signed in (ChatGPT)
  claude   2.1.335 · /Users/tandersen/.nvm/versions/node/v22.23.4/bin/claude · signed in (subscription max_20x)
  gemini   1.5.32 · /Users/tandersen/.local/bin/agy · model catalog available (Google account)

Build checks (needed for RED and GREEN)
  java 21  openjdk version "21.0.7" 2025-04-15 LTS
  Checks   never run here: verrun check

Recommended (Verrun works without them, output is then plain text)
  glow     /opt/homebrew/bin/glow
  delta    /opt/homebrew/bin/delta
  bat      /opt/homebrew/bin/bat
  rg       /opt/homebrew/bin/rg

Project authorization
  Subscription use confirmed: no · verrun setup saves it for this project
  Claude authorized for this project: no · verrun setup saves it, if Claude runs a role
  A sign-in is not a consent, and a consent is not an approval.

Configuration
  Personal settings: .verrun/verrun.local.toml (present)
  Pipelines, the steps a task goes through: fast, standard
  Models, who runs each role (provider, model, effort), the same in every pipeline: verrun models
  Credential variables kept away from agents: AGY_REQUIRE_AUTHENTICATED_UI_BOOTSTRAP, ...

Status: SETUP REQUIRED · subscription use not confirmed; Claude not authorized for this project
  A valid sign-in does not show that paid overages, purchased credits and extra usage are off; that is checked in each account.

The project's roles: claude: architect, code_reviewer, security_reviewer; codex: developer, orchestrator, planner, refiner; gemini: documentation, test_writer, t
est_writer
Enter keeps them on the providers you have. Name fewer providers for a simpler local setup: their roles move to the first one you name, with separat
e review sessions where one provider reviews itself.
Which signed-in providers do you want to use? [codex, claude, gemini] y
Unknown or missing provider in: y. Nothing was written.
/ [GRADLE] Working · 24 s
```

*(Problemene i én skjerm: feil overskrift `Verrun check`, 35 hvite linjer støy, ordknekking i `t/est_writer` og `separat/e`, tvetydig `[codex, claude, gemini]`, fatal exit på `y`, ingen sluttmarkør før neste kommando starter.)*

---

### 4.2 ETTER — Scenario A: `init` → `setup` (med feiltasting `y` → re-prompt → fullført)

*(Hver linje er ≤ 80 tegn og wrappet utelukkende på ordgrenser.)*

```text
✓ Init complete · .verrun/verrun.toml written

? Continue to setup now? [Y/n]: y

━━ Verrun setup · webshop-orders ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  Checks sign-in, assigns roles, and saves your consents.
  No model call is made.

Environment & sign-in
  codex    0.173.0   ✓ signed in         /opt/homebrew/bin/codex
  claude   2.1.335   ✓ signed in         ~/.nvm/…/bin/claude
  gemini   1.5.32    ✓ catalog ready     ~/.local/bin/agy
  java 21  21.0.7    ✓ available
  build    never run · check after setup with verrun check
  Run verrun doctor for full diagnostics.

Providers & roles
  #  Provider  Status        Assigned roles
  1  codex     ✓ signed in   developer, orchestrator, planner, refiner
  2  claude    ✓ signed in   architect, code_reviewer, security_reviewer
  3  gemini    ✓ signed in   documentation, test_writer, tester

  Press Enter to keep all three providers above. Or type fewer names/numbers
  (for example: 1, 2 or claude). Unselected roles move to the first provider
  you name, using separate review sessions where one provider reviews itself.

› Providers to use (Enter = all, or names/numbers in priority order): y
  ↳ Did you mean all signed-in providers (codex, claude, gemini)?
    Press Enter to confirm, or type names/numbers (for example: 1, 2).

› Providers to use (Enter = all, or names/numbers in priority order):
  ✓ Selected all 3 providers (cross-provider reviews kept).

Consents
  Verify in each provider account that paid overages, purchased credits, and
  extra usage are turned off. Enter always answers no.

? Use your existing subscriptions for this project with paid overages and
  extra API spending disabled? [y/N]: y
? Allow Verrun to use your Claude subscription for this project until you
  revoke permission? [y/N]: y

Proposed changes · .verrun/verrun.local.toml
  subscription_confirmed = true
  claude_authorized      = true

? Write .verrun/verrun.local.toml? [y/N]: y
  ✓ Saved .verrun/verrun.local.toml

Diff viewer
  1. terminal  (this terminal)
  2. intellij  (IntelliJ IDEA)
  3. vscode    (VS Code)
  4. manual    (two folders you open yourself)

› Where should candidate diffs open? (1-4 or name, default: 1 · terminal):
  ✓ Kept terminal. Change later with: verrun config diff-viewer

✓ Setup complete · ready to verify build checks and start a task

Next
    verrun check                           # verify Gradle checks on this tree
    verrun new "Describe a small change"   # start your first task
    verrun models                          # inspect roles and pipelines
```

---

### 4.3 ETTER — Scenario B: Avbrutt `setup` fulgt av køet `; verrun check`

```text
› Providers to use (Enter = all, or names/numbers in priority order): zzz
  ! Unknown provider 'zzz'.
    Enter names or numbers from 1=codex, 2=claude, 3=gemini, or Enter for all.

› Providers to use (Enter = all, or names/numbers in priority order): foo
  ! Unknown provider 'foo'.
    Enter names or numbers from 1=codex, 2=claude, 3=gemini, or Enter for all.

› Providers to use (Enter = all, or names/numbers in priority order): bar
  ! Unknown provider 'bar'. Too many invalid answers (3/3).

✗ Setup aborted · nothing written to .verrun/verrun.local.toml

Next
    verrun setup                           # run setup again when ready
──────────────────────────────────────────────────────────────────────────────

━━ Verrun check · webshop-orders ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  Runs [[quality.checks]] on a copy of the working tree. No model call.

/ [GRADLE] Working · 24 s
```

*(Skillelinjen + `✗ Setup aborted` gjør det umulig å forveksle avslutningen på `setup` med oppstarten av `verrun check`.)*

---

### 4.4 ETTER — Scenario C: Frittstående `verrun check` (multimodulær Gradle)

```text
━━ Verrun check · webshop-orders ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  Runs [[quality.checks]] on a copy of the working tree. No model call.

Source
  70 files copied

Checks
  GRADLE     ✓ passed · exit 0 · 14.2s · JDK 21.0.7
    domain     10 tests · 0 failed · 0 skipped · 3 reports
               MoneyTest, OrderDomainValidationTest, OrderStatusTest
    pricing     6 tests · 0 failed · 0 skipped · 1 report
               PricingEngineTest
    inventory   3 tests · 0 failed · 0 skipped · 1 report
               InventoryServiceTest
    order-app   7 tests · 0 failed · 0 skipped · 3 reports
               OrderLifecycleIntegrationTest, OrderRepositoryTest,
               OrderControllerTest

Files
  Written outside build_directories   none
  Source files changed by a check     none

RED
  not tried (runs per task with [quality.red] and the task's test file)

Logs  .verrun/local/check/logs  (replaced by the next run)

✓ Check passed · 26 tests · 14.2s

Next
    verrun suggest                         # propose up to 3 small tasks
    verrun new "Describe a small change"   # start a task
```

---

### 4.5 Annotert ANSI-fargekart (én utskrift)

```text
[1;36m━━[0m [1mVerrun setup · webshop-orders[0m [2m━━━━━━━━━━━━━━━━━━[0m
  [2mChecks sign-in, assigns roles, and saves your consents.[0m

[1mEnvironment & sign-in[0m
  codex    [2m0.173.0[0m   [32m✓ signed in[0m       [2m/opt/homebrew/bin/[0m[1mcodex[0m
  claude   [2m2.1.335[0m   [32m✓ signed in[0m       [2m~/.nvm/…/bin/[0m[1mclaude[0m
  gemini   [2m1.5.32[0m    [33m⚠ catalog ready[0m   [2m~/.local/bin/[0m[1magy[0m

[1m? Write[0m [2m.verrun/[0m[1mverrun.local.toml[0m[1m? [y/N]:[0m
  [33m↳ Answer y or n (Enter = no).[0m

[1;31m✗ Setup aborted[0m · nothing written to [2m.verrun/[0m[1mverrun.local.toml[0m
[1;32m✓ Setup complete[0m · ready to verify build checks

[1mNext[0m
    [1;36mverrun check[0m                           [2m# verify Gradle checks[0m
```

---

## 5. Implementeringsarkitektur og stegvis utrullingsplan

Hele redesignet kan rulles ut **uten å røre en eneste vernet fil** — åpne oppgaver trenger ingen ny `approve --baseline`.

### 5.1 Ny hjelpemodul: `src/verrun/ui.py` (~140 linjer, kun stdlib)

Samler visning og input-kontrakt på ett sted (utenfor policy-hashen):

```python
def enabled(stream=None) -> bool: ...          # tty, not NO_COLOR, not TERM=dumb, not CI
def width(cap=84) -> int: ...                  # shutil.get_terminal_size((80, 24)).columns
def header(command, project, subtitle=None) -> str: ...
def footer(status, title, detail=None, *, rule=False) -> str: ...  # "ok"|"warn"|"error"
def cmd_block(items: list[tuple[str, str]]) -> str: ...  # [(command, comment), ...]
def fmt_path(path, *, home=None, max_dir=36) -> str: ...
def badge(kind, text) -> str: ...              # "ok"|"warn"|"error"|"muted"
def wrap(text, *, indent="", subsequent_indent=None, width=None) -> str: ...
def role_table(providers, roles, statuses) -> str: ...
def ask_yes_no(ask, question, *, default=False, out=print, attempts=2) -> bool: ...
def ask_choice(ask, prompt, options, *, default=0, out=print, attempts=2) -> str: ...
def ask_providers(ask, working, known, roles, statuses, *, out=print, attempts=3) -> list[str] | None: ...
```

### 5.2 Fire små, isolerte Verrun-oppgaver

| Oppgave | Berørte filer | Innhold | Eksisterende tester å sjekke (`test_updates`) |
| --- | --- | --- | --- |
| **UX-1: `ui.py` + `doctor`-overskrift** | `src/verrun/ui.py`, `src/verrun/onboarding.py` | Opprett `ui.py`. Endre `doctor_text()` fra `Verrun check · {root}` til `Verrun doctor · {root}` via `ui.header()`. | `tests/test_init.py` (linje 176, 257, 650 hevder `Verrun check · {repo}` for `doctor`/`setup`). |
| **UX-2: Feilsikre prompts i `setup` og `init`** | `src/verrun/onboarding.py`, `src/verrun/initialize.py`, `src/verrun/review_checks.py` | Bytt ut `onboarding.py:697-706` med `ui.role_table()` + `ui.ask_providers()` (inkl. `y`/`yes`-påminnelse og 3 forsøk). Bytt `onboarding.py:741` med `ui.ask_choice()`. Bruk `ui.ask_yes_no()` overalt. Komprimer miljøsjekken inne i `setup()`. | `tests/test_init.py` (linje 634, 647, 662, 683, 870, 892, 893, 918), `tests/test_proposal.py:25`, `tests/test_wordmark.py:90,98`. |
| **UX-3: Semantisk styling i `check` og `suggest`** | `src/verrun/check.py`, `src/verrun/suggest.py` | Bruk `ui.header()`, `ui.footer()`, `ui.badge()`, `ui.cmd_block()` og kolonnejusterte modulgrupper i `check.text()` og `suggest.text()`. | `tests/test_check.py`, `tests/test_suggest_*.py` (sjekk eventuelle eksakte tekstassertions). |
| **UX-4: Kommandogrenser & footer i `main.py`** | `src/verrun/main.py` | Legg på `ui.footer(..., rule=True)` ved avbrutt `setup`/`init` og rydd opp overgangen fra `init` til `setup` (én wordmark, separat header per kommando). | `tests/test_wordmark.py`, `tests/test_end_of_input.py`. |

### 5.3 Tilbakestillings- og kompatibilitetssjekk
- `--json`-utdata er **100 % uendret** i alle kommandoer.
- `NO_COLOR=1` og rør (`| cat`) gir ren tekst uten en eneste ANSI-sekvens.
- `verrun doctor --verbose` beholder fulle, uforkortede binærstier.
- Ingen endring i `.verrun/verrun.toml`, `.verrun/verrun.local.toml`-formatet eller godkjenningslogikken (`terminal_answer` / `tcflush`).
