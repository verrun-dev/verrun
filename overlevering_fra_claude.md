# Overlevering fra Claude (Fable 5.2) til Codex

Skrevet 23.12.2026 ca. kl. 11.00 CET. Gjelder arbeidet natt til 23.12 (ca. 03.55–06.40) i `~/git/verrun`
(GitHub `verrun-dev/verrun`) og Homebrew-tappen `verrun-dev/homebrew-tap`.

Denne filen er usporet og skal ikke committes. Den er skrevet på norsk fordi den er til Thomas og deg; alt som går
inn i repoet (kode, tester, docs, commit-meldinger) er på engelsk.

Andre kilder, i synkende detaljgrad:

| Fil | Innhold |
| --- | --- |
| `/Users/tandersen/Verrun-Fable-arbeidslogg.md` | Kronologisk logg med alle tall, sjekksummer og feilsteg |
| `/Users/tandersen/Verrun-Fable-morgenrapport.md` | Rapporten Thomas fikk |
| `~/git/verrun/Verrun-Fable-natt.md` | Nattens mandat (del 1) og analysene fra Astra og Opus (del 2–5). Les del 2–5 før du planlegger. |

## 1. Status på én side

| Tema | Tilstand |
| --- | --- |
| Gren | `main` = `origin/main` = `d16e264`. Ingen ucommittede endringer i sporede filer. |
| Utgivelse | `v0.3.1` (preview) på `95d91b7`, GitHub-prerelease, wheel og sdist lastet opp og sjekksum-kontrollert |
| Homebrew | Tap på `a44a4cc`, formel 0.3.1, `brew upgrade` og `brew test` bestått |
| Installert | `~/.local/bin/verrun` → `~/.local/share/verrun/venv-95d91b71378d` (0.3.1). `/opt/homebrew/bin/verrun` 0.3.1 |
| Hel suite lokalt | 2696 tester, 0 feil, 0 hoppet over, 684 s, på treet til `95d91b7` |
| CI | Kjøringene for `95d91b7` og `d16e264` er grønne på alle fire jobber (Linux og macOS, 3.11 og 3.x) |
| Åpne Verrun-oppgaver | Ingen funnet i `~/git/verrun`, webshop-orders eller verrun-gradle-demo |
| 0.5.0 Beta | Ikke forsvarlig ennå, se punkt 7 |

Usporede filer i repoet som tilhører Thomas og ikke skal røres eller committes: `.idea/`, `.DS_Store`,
`.verrun/.DS_Store`, `.verrun/verrun.local.toml.power`, `Verrun-Fable-natt.md`, `docs/FABLE-ARCHITECTURE.md`,
`docs/design/`. Bruk aldri `git add -A`; legg til navngitte filer.

## 2. Hva som ble levert

Alt er skrevet for hånd (av meg og to delegerte agenter), ikke gjennom Verrun.

| Commit | Tagg | Innhold | Hel suite i ren kopi |
| --- | --- | --- | --- |
| `cc75d1e` | 0.2.1 | Utgangspunkt | 2629 / 0 feil |
| `7104d75` | | Leveringskontroll som ready/blocked/unknown, svar `r`/`p`/Enter ved stopp, årsak når et forslag ikke gjenbrukes | 2662 / 0 feil |
| `9d98cde` | | Rapporten måler stopp og gjenbruk, velgertypene i én tabell, `fmt_path` tåler manglende hjemmemappe | 2689 / 0 feil |
| `0b73d31` | `v0.3.0` | Én miljøregel for motorens git-kall, README for ny bruker | 2693 / 0 feil |
| `efff488` | | Formel → 0.3.0 (kun `packaging/homebrew/verrun.rb`) | ikke kjørt |
| `95d91b7` | `v0.3.1` | Tre rettelser i stoppet før første kall | 2696 / 0 feil |
| `d16e264` | | Formel → 0.3.1 (kun `packaging/homebrew/verrun.rb`) | ikke kjørt |

### Kodesteder du bør kjenne

| Sted | Hva |
| --- | --- |
| `src/verrun/delivery.py` (ny, ikke voktet) | Den ene leveringskontrollen. Tri-state ready/blocked/unknown. Et tre som ikke kan leses er `unknown` og stopper. |
| `src/verrun/main.py:563–650` | `RECHECKS = 5`, `record_delivery_stop`, `keep_in_saved_state`, `carry_into_state`, `check_commit_at_startup`. Stopp før første kall skrives til `delivery-stops.json` i oppgavens lokale mappe når det ikke finnes lagret tilstand, og flettes inn i `state.json` ved fortsettelse. Grunnen: `core.State` avviser en annen pipeline enn den lagrede, så et stopp må ikke lagre en tilstand med standard-pipeline. |
| `src/verrun/suggest.py:288–430` | `REUSE_REASONS` (12 årsakskoder), `matching_suggestion`, `leads`. |
| `src/verrun/workflow.py:853` | Eneste sted `suggest.leads(...)` går inn i refine-prompten. Se åpent funn F2. |
| `src/verrun/test_selectors.py:22` (voktet) | `SELECTOR_KINDS`: velgertypene for `[quality.red]` som data. Brukes av `core`, `intake`, `suggest`, `workflow_context`, `workflow_verification`. |
| `src/verrun/core.py:720–727` (voktet) | `GIT_SYSTEM_OFF` og `git_environment()`. Brukes av `core.git_read`, `commit.git`, `initialize.git`, `worktree.git`. Fjerner alle `GIT_*` fra kallerens miljø unntatt `GIT_CONFIG_NOSYSTEM` og `GIT_ATTR_NOSYSTEM`. |
| `src/verrun/metrics.py` | `delivery_stops`, `suggest_reuse`, `start_lines` → `benchmark.delivery_stops` og `benchmark.suggest_reuse` i rapporten. |
| `src/verrun/build_execution.py:109–155` | `_COMMANDS`, `_APPLE_COMMANDS`, `_mac_command` (sandbox-profilen), `IsolatedExecution`. |
| `docs/plugin-quickstart.md` §6 | Hvilken fil som endres for ny teknologi, rapportformat, velgertype og byggprofil. |

Nye testfiler: `tests/test_delivery_readiness.py`, `tests/test_suggest_reuse_reasons.py`,
`tests/test_report_interventions.py`, `tests/test_selector_kinds.py`, `tests/test_git_environment.py`.

### Atferdsendringer en bruker merker

- Åpne oppgaver må godkjennes på nytt (`verrun approve ID --baseline`), fordi voktede moduler er endret:
  `core`, `intake`, `test_selectors`, `commit`, `ui`, `initialize`, `worktree`.
- `y` velger ikke lenger patch ved stopp på blokkerende filer. `p` er patch, `r` er ny kontroll, Enter er stopp.
- Repo uten commit får beskjed om å lage første commit selv, og tilbys ikke patch.

## 3. Hva som er verifisert, og hva som ikke er det

| Påstand | Grunnlag |
| --- | --- |
| Hel suite grønn på hvert av de fire leveransetrærne | Kjørt i ren kopi, `git write-tree` på commit = testet tre |
| Pakken bygger og installerer, 157 filer like kilden | Kontrollert for 0.3.0 og 0.3.1 |
| Publiserte artefakter = bygde | Lastet ned og sammenlignet sha256 |
| Ingen vei der unknown/blocked slipper gjennom til modellkall eller commit | Uavhengig gjennomgang av `cc75d1e..0b73d31 -- src/` (lesing og skript), ikke formelt bevist |
| Git-miljøregelen retter sandkassefeilene | Bekreftet for én fil i dag: `tests/test_suggest.py` gikk fra 86 feillinjer til 0 av 42 tester i sandkassen. **Hele suiten i sandkassen er ikke målt etter rettelsen.** |
| Gjenbruk av forslag sparer refine-kallet | Bare vist med `FakeProviders`. Ikke målt med ekte modeller. |
| Kortere reise, færre spørsmål | Ikke målt. Ingen før/etter på samme oppgave. |
| `efff488`, `d16e264` | Ikke suitetestet. De endrer bare formelfilen, som ingen test leser. CI er grønn på `d16e264`. |

## 4. Åpne funn

| # | Funn | Alvor | Status |
| --- | --- | --- | --- |
| F1 | `tests/test_git_environment.py::test_no_variable_of_the_caller_chooses_the_repository_index_or_configuration` feiler i motorens sandkasse. Sandkassemiljøet setter `GIT_CONFIG_NOSYSTEM` og `GIT_ATTR_NOSYSTEM`, `git_environment()` beholder dem med vilje, og testen forventer bare `GIT_OPTIONAL_LOCKS` og `GIT_TERMINAL_PROMPT`. Testen er altså avhengig av kallerens miljø. Funnet i dag (kl. 10.55), etter 0.3.1. | Lav for brukere, men stopper GREEN ved dogfooding av motoren | Ikke rettet. Rettelse: la testen fjerne de to variablene fra `os.environ` før kallet (eller bruk `patch.dict(..., clear=True)` med det den trenger). Ikke voktet fil. |
| F2 | Ledetrådene fra et forslag står bare i første refine-prompt (`workflow.py:853`). Krasj mellom modellsvar og lagring koster ett ekstra refine-kall uten ledetråder. | Lav | Ikke rettet |
| F3 | Motoren består ikke egen suite i egen sandkasse. Før rettelsen: 1913 av 3022 feillinjer (inkl. subtester), 911 s. Etter-målingen av hele suiten ble aldri ferdig: den sto i 56 minutter før jeg stoppet den. Jeg vet ikke hva som hang. | Høy for dogfooding | Delvis rettet, resten umålt |
| F4 | RED blir ugyldig når en eksisterende test i RED-filen feiler i kjøremiljøet. Motoren oppdager det først etter at testskriveren er kalt. Kostet to Gemini-kall og 814 s i dogfooding-forsøk 1. | Middels | Årsaken i det ene tilfellet (`ui.fmt_path`) er rettet. Den generelle forkontrollen finnes ikke. |
| F5 | macOS-CI ble avbrutt tre ganger fordi GitHub ikke tildelte runner. Ingen testfeil. De to siste kjøringene er helt grønne. | Lav | Ingenting gjort |

### Sandkassemålingen før rettelsen (tre `3e4b174b`, = `9d98cde`)

Grupperte feillinjer, mine tall fra utskriften:

| Antall | Melding | Min tolkning |
| --- | --- | --- |
| 1161 | `git ... ls-files -z --cached` returnerte 12 | Motorens git-hjelpere fjernet `GIT_CONFIG_NOSYSTEM`, git leste `/etc/gitconfig` og ble nektet. Rettet i 0.3.0. |
| ca. 190 | `unable to access '/etc/gitconfig'`, `git init` feilet | Samme årsak, dels i testenes egne git-kall. Ikke bekreftet at alle er borte. |
| 136 | `[Errno 17] File exists: '/tmp'` | Tester som bruker `/tmp` direkte. Filer: `test_quality_checks` (46), `test_build_without_failed_test` (25), `test_unittest_junit` (17), `test_gradle_environment` (17), `test_terminal_colour` (10), `test_local_work` (10). |
| 34 | `out of pty devices` | Profilen gir ikke pty. Filer: `test_init` (19), `test_wordmark` (9), `test_proposal` (5), `test_presentation` (1). |
| resten | Følgefeil (`BACKLOG != COMPLETED` og lignende) | Trolig avledet av git-feilene. Ikke bekreftet. |

Tallene for «Xcode sin git-shim» (ca. 100) i morgenrapporten er et anslag fra meg, ikke en opptelling. Mål på nytt før
du stoler på det.

## 5. Dogfooding og piloter

| Forsøk | Utfall | Kall | Tid |
| --- | --- | --- | --- |
| Motoren på seg selv, «Show the engine fingerprint in verrun doctor», `run-all --isolated`, motor `7104d75` | Stoppet i Tests (TEST-RED, se F4) | Claude 1, Gemini 2 | 880 s |
| Syntetisk Python-prosjekt (wordcount), `run-all --isolated`, motor `9d98cde` | Fullført, commit på `verrun/F001` i en engangskopi, ikke pushet | Claude 3, Gemini 1 | 231 s |
| webshop-orders, verrun-gradle-demo | Ikke kjørt | 0 | – |

- Begge forsøk brukte Sonnet 5.6 som skriver, Gemini 4 som testskriver, Opus 5.5 som vurderer, og
  `independence = "session"` fordi Codex ikke ble brukt. Det er svakere uavhengighet enn Thomas sin profil.
- I piloten sto Gemini-testskriveren for 173 av 218 modellsekunder (79 %).
- Gradle-pilotene ble ikke kjørt fordi sandkassen ikke har nett og Gradle må hente avhengigheter.
- Oppgaven «engine fingerprint in doctor» er ikke levert. Den er en grei første dogfooding-oppgave når F1 og F3 er løst.

## 6. Arbeidsmåte og feller

1. **Vanlig `git` henger i `~/git/verrun`** (fsmonitor). Bruk alltid `git -c core.fsmonitor=false ...`. Motoren gjør
   det selv i egne kall.
2. **Kjør hel suite i en ren kopi**, ikke i arbeidstreet. Thomas sine usporede filer forurenser ellers, og suiten tar
   10–12 minutter. Kommandoen står i `AGENTS.md`. Kontroller at `git write-tree` for committen er treet du testet.
3. **Porten er lokal:** hel suite grønn, `git diff --check` rent, pakken bygger og installerer. Thomas har sagt at CI
   leses og rapporteres, men ikke ventes på.
4. **Voktede filer** (48 stk., `rules.guarded_sources()`) hashes inn i godkjenninger. Samle endringer i dem, og si fra
   i CHANGELOG at åpne oppgaver må godkjennes på nytt. Ikke voktet: `main.py`, `suggest.py`, `workflow.py`,
   `precheck.py`, `metrics.py`, `delivery.py`, `workflow_context.py`, `workflow_verification.py`.
5. **Golden-prompter** (`tests/golden/prompts/`) redigeres aldri for hånd. Kjør `tests/write_golden_prompts.py`.
6. **Ingen modellkall eller nettverk fra testene.** Bruk `FakeProviders` og `FakeQuality` i `tests/test_verrun.py`.
7. **En hoppet-over test er en feil.** Ikke løs pty- eller `/tmp`-problemene med `skipUnless`.
8. **Utgivelse** følger `docs/RELEASING.md`: versjon bare i `src/verrun/__init__.py`, annotert tagg på `main`,
   `gh release create ... --prerelease` med wheel og sdist, formelen i `packaging/homebrew/verrun.rb` er en kopi av
   tappens `Formula/verrun.rb`. Ikke flytt eksisterende tagger, ingen force-push, ingen PyPI.
9. **Kontroller pushen før du tagger.** Min første push av 0.3.1 feilet én gang, og taggen ble opprettet før `main`
   var oppe fordi kommandokjeden min ikke stoppet på feilen.
10. **Ubetjent Verrun-kjøring** skal gå med `run-all --isolated`. Ingen automatisk ja, ingen omgåelse av stopp.
11. **Pilotrepoer:** ikke push, tagg eller opprett PR der. Ikke legg pilotkilde eller brukerlogger i offentlige repoer.

### Fullmakter

Fullmakten jeg hadde (pushe til `main`, publisere prereleases, oppdatere tappen, oppgradere lokal motor) ble gitt for
nattoppdraget. Jeg kan ikke gi den videre. Avklar med Thomas hva du har lov til før du pusher eller publiserer.

Kvotegrensene den natten var: Fable ned til 50 % igjen av uken, Codex minst 75 % igjen. Ved avslutning sto Fable på
93 % igjen, og Codex på 99 % ifølge den lokale øktloggen (jeg gjorde ingen Codex-kall).

## 7. Forslag til plan videre

Rekkefølgen er valgt slik at hvert trinn gjør det neste billigere å kontrollere. Betatersklene står til slutt.

### Trinn 1: Gjør motorens suite grønn i motorens sandkasse (0.3.2)

Dette er forutsetningen for at Verrun kan utvikle Verrun ubetjent.

| Del | Arbeid | Ferdig når |
| --- | --- | --- |
| 1a | Rett F1 (testen i `test_git_environment.py`) | Filen er grønn både i og utenfor sandkassen |
| 1b | Mål hele suiten i sandkassen **én fil om gangen med tidsgrense per fil**, så du finner det som hang i 56 minutter | En tabell: fil, antall tester, feil, sekunder, eller «tidsavbrudd» |
| 1c | Rett testene som bruker `/tmp` direkte (seks filer, se punkt 4) til å bruke `tempfile` og `TMPDIR` | 0 feillinjer med `File exists: '/tmp'` |
| 1d | Avgjør pty: enten gi profilen pty (sikkerhetsvurdering, `build_execution.py` er trolig voktet, sjekk `rules.guarded_sources()`), eller la testene i `test_init`, `test_wordmark`, `test_proposal`, `test_presentation` bruke en falsk terminal | 0 feillinjer med `out of pty devices`, ingen skip |
| 1e | Gå gjennom det som står igjen etter 1b | Hele suiten: 0 feil i sandkassen og 0 feil utenfor |

Skriptet jeg brukte til målingen står i vedlegg A. Start med 1a og 1b; resten av trinnet bør styres av tallene fra 1b,
ikke av mine anslag.

### Trinn 2: Forkontroll av RED-filen før testskriveren kalles (F4)

Kjør de eksisterende testene i filene testskriveren skal utvide, i samme kjøremiljø som RED, før første testskriverkall.
Feiler de, stopp med en melding som sier at det er en eksisterende test og ikke testskriveren.

- Sted: der RED-kjøringen settes opp i `workflow.py` og `workflow_verification.py` (ikke voktet).
- Ferdig når: en test med `FakeProviders` viser null leverandørkall når en eksisterende test feiler i miljøet, og
  meldingen navngir testen.
- Effekt du kan måle: forsøk 1 hadde spart 814 s og to kall.

### Trinn 3: Dogfood motoren på seg selv

Kjør «Show the engine fingerprint in verrun doctor» på nytt med `run-all --isolated` og installert motor fra trinn 1–2.
Mål kall, aktiv tid, første avvisning. Dette er den første reelle prøven på om trinn 1 holdt.

Rett F2 gjennom Verrun som oppgave nummer to hvis den første går gjennom. Den er liten, avgrenset og i ikke-voktet kode.

### Trinn 4: Mål testskriveren

Samme oppgave to ganger, én med Gemini og én med Sonnet som testskriver. Sammenlign sekunder, antall rettelsesrunder
og om RED ble gyldig på første forsøk. Gemini sto for 79 % av modelltiden i den ene piloten og hadde 208 s uten
hendelse i forsøk 1. Én kjøring hver er lite; kall det en indikasjon, ikke et resultat.

### Trinn 5: Reell JVM-pilot med før/etter

webshop-orders F001 og en oppgave i verrun-gradle-demo. Det krever enten betjent kjøring eller at sandkassen får en
forhåndsfylt, skrivebeskyttet avhengighetscache (se `CACHE`-roten i `_mac_command`). Mål samme oppgave på 0.2.1 og på
gjeldende motor. Ingenting pushes i pilotrepoene.

### Trinn 6: Kvotestyring

- Codex skriver `rate_limits` i sin lokale øktlogg. Motoren kan lese det uten modellkall.
- Claude rapporterer saldo per kall, og motoren viser den allerede.
- Gemini gir ingenting; behandle som ukjent.
- Forslag: en reservegrense per leverandør i innstillingene, og stopp før kallet når saldoen er under grensen eller
  ukjent der brukeren har bedt om det. Dette berører trolig voktet kode (`providers.py`), så samle det i én endring.

### Trinn 7: Førstegangsreisen

Tell spørsmålene i `verrun init` og `verrun setup` før noe fjernes. Jeg kjørte aldri `setup`; samtykkene i pilotene
skrev jeg rett i en midlertidig profil. La deretter en person som ikke har skrevet Verrun, gå gjennom reisen.

### Trinn 8: Refaktorering, bare der det har gitt friksjon

`main.py` er 2154 linjer og `workflow.py` 2642. Jeg delte dem ikke. To steder ga faktisk friksjon i natt:

- Stopp-logikken i `main.py:563–650` hører hjemme sammen med `delivery.py`. Den ble vanskelig å få riktig fordi
  tilstandslagring, pipeline-festing og brukerdialog ligger i samme funksjon.
- `Workflow.__init__` setter `data["pipeline"]` til standard i minnet. Det var rotårsaken til 0.3.0-regresjonen.
  En eksplisitt «ikke valgt ennå»-verdi ville fjernet en hel feilklasse.

### Terskler for 0.5.0 Beta

| Krav | Status nå |
| --- | --- |
| Motoren leverer en endring på seg selv ubetjent | Nei (trinn 1–3) |
| Én JVM-pilot hele veien med før/etter-tall | Nei (trinn 5) |
| En bruker som ikke er forfatteren, har kjørt førstegangsreisen | Nei (trinn 7) |
| CI pålitelig på macOS | Usikkert; grønn i de to siste kjøringene, avbrutt uten runner i tre tidligere |

Forslag til versjoner: 0.3.2 etter trinn 1, 0.4.0 etter trinn 2–3, 0.5.0 Beta når alle fire kravene er oppfylt.

## Vedlegg A: Måleskript for suiten i motorens sandkasse

Skriptet lå i en midlertidig mappe som kan være slettet. Det bruker kandidatens egen profil (`build_execution`), gjør
ingen modellkall, og kjører bare på macOS. Sett `PAD` til en mappe du eier. `ref` må finnes i `~/git/verrun`.

```python
"""Run the engine's own GREEN check under the engine's macOS sandbox profile, with no model call.

Usage: python3 -B iso_suite.py <git ref in ~/git/verrun> [test file ...]
Mirrors IsolatedExecution: deny-default sandbox, private HOME/TMPDIR, clean environment.
Writes iso/<ref>/ and prints the unittest_junit summary.
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

REPO = Path("/Users/tandersen/git/verrun")
PAD = Path("/private/tmp/claude-501/s/714082380749/scratchpad/iso").resolve()  # change this
ref, files = sys.argv[1], sys.argv[2:]
top = PAD / ref.replace("/", "_")
shutil.rmtree(top, ignore_errors=True)
work, scratch, cache = top / "work", top / "scratch", top / "cache"
for path in (scratch / "home", scratch / "tmp", cache):
    path.mkdir(parents=True)
subprocess.run(["git", "-c", "core.fsmonitor=false", "clone", "-q", "--no-hardlinks", str(REPO), str(work)], check=True)
subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(work), "fetch", "-q", "origin", ref], check=True)
subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(work), "checkout", "-q", "--detach", "FETCH_HEAD"], check=True)
sys.path.insert(0, str(work / "src"))
from verrun import build_execution as be  # the profile under test is the candidate's own

commands = be._APPLE_COMMANDS + be._COMMANDS
env = {"PATH": os.pathsep.join(commands), "HOME": str(scratch / "home"), "TMPDIR": str(scratch / "tmp"),
       "PYTHONNOUSERSITE": "1", "LANG": "C", "PYTHONUTF8": "1", "GIT_CONFIG_NOSYSTEM": "1",
       "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_ATTR_NOSYSTEM": "1", "GIT_CEILING_DIRECTORIES": str(work.parent)}
python = next(str(Path(d) / "python3") for d in commands if (Path(d) / "python3").is_file())
target = files or ["--jobs", "0", "--discover", "tests"]
argv = [python, "-B", "src/verrun/unittest_junit.py", "--output", "build/tests.xml", *target]
wrapped = [*be._mac_command("/usr/bin/sandbox-exec", {"WORK": work, "SCRATCH": scratch, "CACHE": cache}, []), *argv]
started = time.time()
done = subprocess.run(wrapped, cwd=work, env=env, capture_output=True, text=True)
(top / "out.txt").write_text(done.stdout + "\n--- stderr ---\n" + done.stderr)
print(f"python={python} exit={done.returncode} seconds={time.time() - started:.0f}")
print("\n".join((done.stdout + done.stderr).splitlines()[-25:]))
```

Kjent svakhet: `subprocess.run` har ingen tidsgrense, så en test som henger, henger hele målingen. Legg på `timeout=`
og kjør fil for fil når du gjør trinn 1b. Miljøet her er min etterligning av `IsolatedExecution`; kontroller mot
klassen før du trekker konklusjoner om enkeltvariabler.

Kjøringen i dag, som ga F1:

```bash
python3 -B iso_suite.py main tests/test_suggest.py tests/test_git_environment.py
```

Resultat: 46 tester, 1 feil (F1), 0 hoppet over.

## Vedlegg B: Sjekksummer og identiteter

| Hva | Verdi |
| --- | --- |
| `v0.3.0` | `0b73d318b86af0e62eb31d321bd8b2fa397d35a1` |
| `v0.3.1` | `95d91b71378d8e4f4dfc614e59da7cbd106866c4` |
| `main` | `d16e264f0ad856e4b46fbe5289e6c6e77e61382a` |
| 0.3.1 sdist sha256 | `be22da18a3374ebde4865e3d67ff5a0147930075d7c137e0f6945b269e44206b` |
| 0.3.1 wheel sha256 | `27f4a066f534b9c36cd70863af052d7468d17a15773700eb84f45a34b5445e08` |
| Avtrykk installert 0.3.1 | `490435c8b87ad550` |
| Tidligere miljøer for tilbakeføring | `venv-0b73d318b86a` (0.3.0), `venv-9d98cdef3350`, `venv-7104d755fb5a`, `venv-cc75d1efcbd0` (0.2.1) |
| CI `95d91b7` | https://github.com/verrun-dev/verrun/actions/runs/51256762314 (grønn) |
| CI `d16e264` | https://github.com/verrun-dev/verrun/actions/runs/51256859025 (grønn) |
