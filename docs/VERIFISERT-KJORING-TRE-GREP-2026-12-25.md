# Verrun på én Mac · tre grep før to samtidige leveranser

25. desember 2026 · [Arbeidsordre til Antigravity](ANTIGRAVITY-CARBON-HIGH-2026-12-25.md) · [Veikart](VEIKART-2026-12-24.md) · [Kontrollert main](https://github.com/verrun-dev/verrun/commit/03220563fd45fdf9f4ad203b03650d8a744f9ec4)

**Anbefaling.** Start med to separate Git-prosjekter i IDE-en. Bruk Antigravity Desktop til å prøve to Verrun-oppgaver i samme, uendrede arbeidskopi under kontrollerte forhold. Registrering og låser fungerte i en lokal prøve. Det gjenstår å vise to ferdige leveranser, avbrudd og gjenopptak. Agent of Empires (AoE) kan holde orden på terminalene. Verrun må fortsatt avgjøre hva som er godkjent.

```mermaid
flowchart LR
    A["1. Bevis hver test"] --> B["2. Gjenoppta riktig arbeid én gang"]
    B --> C["3. Lever to uavhengige oppgaver"]
    C --> D["Ekstraprøve · 10 + 10 filer i rekkefølge"]
```

## Hva er allerede gjort?

[Carbons kontroll](../build/samarbeid/utkast/verrun-21-carbon/KONTROLLRAPPORT.md) gjaldt et eldre tre. [Astra skilte ut feiltolkningen](../build/samarbeid/utkast/astra-ultra-01/green-klassifisering.md) og [samlet kravene til testbevis](../build/samarbeid/utkast/astra-ultra-01/green-testkrav.md). På dagens main bruker nytt bygg og gjenopptak felles krav. Det gjør det mulig å rette samme feil begge steder.

| Fra veikartet og Carbon | Kontroll på `0322056` | Neste beslutning |
|---|---|---|
| Eierkrav for kontrakt og migrering | [Registrert i reglene](../src/verrun/rules.py#L988) | Prøv nytt omfang og gammelt samtykke etter endret grunnlag. |
| Forklaring etter stopp | [Status har versjon, årsak og neste handling](../src/verrun/views.py#L685) | Sammenlign faktisk råd i terminal, IDE og JSON etter avbrudd. |
| Flytt loggmaskering | [Egen modul finnes](../src/verrun/log_safety.py) | Bruk en ny `preserve`-prøve med to kallere i Kotlin. |
| C21-04 om manglende promptinnhold | [Testen tilfører konteksten](../tests/test_prompts.py#L132). Startteksten fra hver av de tre malene finnes nå i to relevante `current-*`-filer. | Behold kontrollen. Den gamle observasjonen om null treff gjelder ikke lenger. |
| Eksterne kodebaser og større leveranser | To planlagte IDE-prosjekter. Ingen ferdig 20-filsprøve her. | Bruk konkrete akseptansetester og oppgi alle inngrep. |

## 1. Avslør falsk GREEN før mer parallellitet

Jeg prøvde en rapport med én ny, bestått metode i A og en manglende, feilende test i B. [Bevis for funksjonen](../src/verrun/feature_evidence.py), [GREEN-krav](../src/verrun/green_requirements.py) og [bruken av kontrollpunkter](../src/verrun/workflow_verification.py) er de viktige stedene å følge.

| Syntetisk prøve | Observert | Riktig utfall |
|---|---|---|
| B arver direkte fra Python `TestCase` | Stopp | Stopp |
| B arver indirekte eller har en frittstående testfunksjon | Godkjent både ved ny kontroll og gjenbruk. Én ny metode ble telt. | Be om bevis for B eller forklar at oppsettet ikke kan kjøre testen. |
| Bare `PriceTest` rapportert sammen med `SecuritySpec` eller `ITSecurity` | Én påkrevd klasse. Den manglende testen ble ikke fanget opp. | Krev riktig klasse i riktig modul og rapportgruppe når filen inneholder tester. |

Dette bekrefter deler av **C21-01**. Det sier ikke hvor ofte feilen rammer virkelige oppgaver. En ren hjelpefil må fortsatt være lov. En ny test som ikke kjøres, må ikke kunne skjules av en annen grønn fil.

**C21-03** er en mindre, selvstendig retting. [Maven-tolkeren](../src/verrun/build_profiles.py#L154) ga ingen diagnostikk for syntetisk Java `CompilationFailureException`, mens `MojoFailureException` ga treff. Prøv også blandede produksjons- og testfeil før rutingen endres.

## 2. Skill historikk fra gyldige bevis, og etterprøv kallbudsjettet

**C21-05.** En syntetisk retur til `BACKLOG` via [require_refinement](../src/verrun/rules.py#L1104) fjernet korrigeringshistorikken. `plan_files`, `finding_registry`, `writer_reports`, `security_final_review` og `auto_recheck` ble liggende. Det viser at data overlever. Om de påvirker neste beslutning, må prøves etter lagring og ny innlesing. Først da er det grunnlag for å samle nullstillingen i en egen modul.

**Budsjett.** [Koden belaster budsjettet før snapshot](../src/verrun/workflow.py#L857). Det er en observasjon av rekkefølgen. Carbon må fremprovosere feil før og etter start, telle reelle starter hos en falsk tilbyder og prøve gjenopptak. Kjent uteblitt start skal koste null. Et krasj med ukjent utfall skal være synlig.

**C21-02.** Jeg endret én fil om gangen i en midlertidig kopi. [Listen med vernede kildefiler](../src/verrun/rules.py#L527) reagerte på `quality.py`. Den reagerte ikke på `feature_evidence.py`, `green_requirements.py`, `workflow_verification.py` eller `ui.py`. Skill moduler som håndhever godkjenning fra ren presentasjon. Utvidelser av vernet må vurderes separat fordi åpne oppgaver kan kreve ny godkjenning.

## 3. Prøv to samtidige Verrun-oppgaver på Mac-en

Jeg kjørte [det lokale forsøket](../build/carbon-probe/sessions.py) fra en ren kildekopi på `0322056` med midlertidige Git-repoer og uten modellkall.

```sh
cd ~/git/verrun-fable-modularisering
python3 -B ~/git/verrun/build/carbon-probe/sessions.py
```

| Situasjon | Resultat og anbefaling |
|---|---|
| To samtidige registreringer i samme arbeidskopi | `F001` og `F002`. Mens den første var låst, ble et nytt forsøk på samme ID avvist. Den andre fikk lås. Den første fikk lås igjen etter frigivelse. HEAD, indeks og sporede filer var uendret. |
| To nye, tilknyttede Git-worktrees | Begge valgte `F001`. Grenen `verrun/F001` opprettet i den ene var synlig i den andre. Dette viser navnekollisjon, ikke overskriving. |
| To uavhengige Git-repoer i IDE-en | Anbefalt første pilot. Merk terminalene med prosjektsti og ID. Bruk en Python-funksjon med rabattgrenser i A og en Kotlin/Spring-refaktorering med `preserve` i B. |
| To agenter som selv redigerer motorkoden | Gi hver sin gren og arbeidskopi. Dette er en annen arbeidsform enn to oppdrag inne i Verrun. |

Årsaken ligger i [lokal tildeling av ID](../src/verrun/intake.py#L61), [lås per oppgave](../src/verrun/core.py#L893) og [felles Git-grener](../src/verrun/commit.py#L47). For to Verrun-oppgaver i samme prosjekt bør terminalene bruke samme stabile arbeidskopi uten `--worktree`. Vent med å flytte HEAD til begge er ferdige. [AoEs kommandoreferanse](https://www.agent-of-empires.com/docs/cli/reference/) beskriver valg av kommando og arbeidskopi.

**Utfordre Carbons statusregel.** [AoE bruker første treff i statusreglene](https://www.agent-of-empires.com/docs/guides/configuration/). Gammel fremdrift kan skjule et nytt spørsmål, og et gammelt spørsmål kan skjule ny fremdrift. Prøv begge retninger mot `verrun status F001 --json` når tilstanden kan leses. Merk låst eller ukjent tilstand tydelig. Ingen automatiske ja.

`aoe`, `tmux` og `tailscale` ble ikke funnet i PATH. Jeg installerte ingen av dem og åpnet ingen tjenester. [Mobilvisning over privat nett](https://www.agent-of-empires.com/guides/web-dashboard/) kan prøves senere med autentisering og lesetilgang først. Før daglig bruk må Carbon vise to verifiserte oppgavegrener med tidsmessig overlapp, avbrudd i A mens B fullfører, null doble kall og en trygg stopp ved konflikt.

### Ekstraprøve og videre prioritering

Prøv **20 produksjonsfiler som 10 + 10** med `--requires-source` der del to trenger innholdet fra del én. `--depends-on` uttrykker rekkefølge. Tell også andre filer, behold grensen på 16 implementasjonsfiler og eierkravet over 15 filer. Legg inn én feil som bare forekommer når begge delene kombineres. Dette er en sekvensiell leveranse.

Jeg ville brukt Gemini-kapasiteten på motprøvene og de to IDE-prosjektene. Skjermbildet viste 90 % ukekvote igjen og 20 t 58 min til nullstilling da det ble tatt. Det gir ingen garanti for kjøretid eller antall kall. Vent med en generell teknologikontrakt til to konkrete adaptere viser samme behov. Etter egen pilot kan 3–5 andre prøve oppstart. Avklar tilgang og rettigheter før bruk på jobb. Vent med skyportal, SSO og ny betalingsmodell til det finnes et konkret behov. Rapportert forbruk etter et kall gir alene ingen garanti for et hardt kronetak.

## Leveranse og kontroll

[Fables refaktorering](https://github.com/verrun-dev/verrun/commit/03220563fd45fdf9f4ad203b03650d8a744f9ec4) bygger på `8382c3b4a8bf0cb363e0368258d7b415a9577c96`. Jeg bevarte tidligere importnavn fra `views` og la til en regresjonstest. Seks moduler skiller godkjenning, stopp, testbevis og gjenbruk fra hovedflyten.

| Kontroll | Resultat |
|---|---|
| Filer før → etter | `main.py` 1 996 → 1 907 · `workflow.py` 1 961 → 1 760 · `views.py` 1 195 → 1 097 |
| Lokal parallell suite på main | 3 365 tidligere tester beholdt, 48 nye, 3 413 bestått. Ingen feil eller hopp. Linjedekning ble ikke målt. |
| Sammenligninger | 25 CLI-utskrifter, 68 godkjenningsvarianter, 12 288 automatiske avslagssituasjoner og 2 816 stoppkoder uten observerte avvik. |
| Publisering | [Fire grønne CI-jobber](https://github.com/verrun-dev/verrun/actions/runs/51849492154). Lokal main, origin/main og `~/git/verrun-worktrees/fable` på `03220563fd45fdf9f4ad203b03650d8a744f9ec4`. |
| Installasjon | `~/.local/bin/verrun` først i ny zsh foran Homebrew. Versjon 0.3.2, motor-ID `3dd71a650889`. Alle 211 pakkefiler samsvarer byte for byte med Git. |
| Andre arbeidskopier | `antigravity` og `astra` stod på `cc75d1e`, 124 commits bak. De ble ikke flyttet. Start nytt arbeid fra oppdatert origin/main. |

### Beslutningsgrunnlag per korrigeringsrunde

[PR #7](https://github.com/verrun-dev/verrun/pull/7) er et separat utkast mot main på `0c3e658265168c15af7d9dab5fb845a11db553b7`. Den er ikke flettet eller installert. På opprinnelig grunnlag var friteksten begrenset til 600 tegn og `reason_code` manglet. De historiske tallene 41 av 68 og 10 av 32 er oppgitt i bestillingen og er ikke telt på nytt.

Nye runder registrerer `review_finding`, `green_failure` eller `syntax`. Tomme og avviste forslag åpner ikke en egen runde. Målingene omfatter funn med opphav der det finnes, gruppert filoversikt ved beslutningen, tilgjengelige testfeil, startede kall og aktiv tid. `report --stats` viser årsakene. Gamle tilstander kan leses. Ingen motoravgjørelse bruker de nye målingene.

Antakelsen om uendret godkjenningsgrunnlag ble kontrollert på `tests/fixtures/python-project`. Alle 59 vernede filavtrykk og 47 promptavtrykk var uendret. Samme verdi ble målt på opprinnelig base, ny main og PR.

| Løp | Policy-hash før og etter |
|---|---|
| Fast | `631b868d1548200108dcbffb705a0da6f724ee8f18c724af3dc3293858894f9c` |
| Standard | `3d79cdaaf146838f32c4ac94c10dff53bcaa53d91651eacbfe80434fa7874d6b` |

Den første lokale PR-kjøringen oppdaget at jeg committet mens en test kontrollerte Git-status. På samme kode med Git i ro bestod alle 3 421 tester, med null feil og null hopp. [PR-kjøringen](https://github.com/verrun-dev/verrun/actions/runs/51849689356) fikk tre grønne jobber. GitHub manglet en macOS-maskin til Python 3.11. Jeg startet denne jobben på nytt uten å vente på resultatet.

Begge fulle lokale suiter brukte prosjektets parallelle kommando fra roten. `git diff --check` var ren for begge endringssettene.

```sh
python3 -B src/verrun/unittest_junit.py --output build/tests.xml --jobs 0 --discover tests
```
