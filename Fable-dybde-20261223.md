# Verrun: dyp gjennomgang (Fable, 2026-12-23)

Grunnlag: HEAD `8ecc9d1` med `79669a7` og `f641883`. Bare lesing, pluss ett lesende kall til
`rules.guarded_sources()` uten bytekode. Ingen tester, bygg eller modellkall er kjørt. Alt som ikke er merket
«hypotese» er lest i koden. Linjer i `main.py` er omtrentlige der jeg bare har diffen.

Merk: oppdraget ba om Ultracode, men forbød underagenter og nye modellkall. Jeg har fulgt forbudet og arbeidet
alene.

## Kort svar

| # | Funn | Type | Alder | Godkjenning berøres |
|---|------|------|-------|---------------------|
| 1 | Fast `/tmp` i produksjonskoden stopper suiten i egen sandkasse | Produksjon | Eldre | Ja (`build_execution.py`) |
| 2 | Arkivert GREEN bindes ikke til gjeldende policy når en COMPLETED-oppgave meldes verifisert | Hypotese | Eldre, synlig etter `f641883` | Nei (`main.py`) |
| 3 | Refine-nøkkelen endres alltid etter første flytt til REFINING, så lagret svar gjenbrukes ikke | Bevist ved lesing | Eldre (F2) | Nei (`workflow.py`) |
| 4 | Tre små rester i `79669a7`: bare steg sammenlignes, lås kan gi `Blocked`, manuell `--pipeline` på BACKLOG | Robusthet | Nye | Nei |

Jeg fant ingen vei der de tre rettelsene gir en falsk «verifisert levering» for en oppgave som er kjørt på
dagens motor. Funn 2 gjelder oppgaver fullført før oppgraderingen.

## 1. Kan tryggheten i de tre rettelsene motbevises?

### Sporet ansvar

```
new --auto / resume --auto
   │  (ulåst) check_commit_at_startup ── spørsmål r/p ──► auto.patch_delivery (kun i minnet)
   ▼
state.lock()  ── les tilstand på nytt ── steg == forventet? ── nei ► STOPPED
   │ ja
   ├─ patch valgt ► data["patch_delivery"]=True, lagres her
   ▼
… RED, GREEN, review, sluttgodkjenning …
   ▼
auto_result:  patch ► approved_candidate + candidate.diff + green_records ► 0
              ellers ► verified_delivery (commit på grenen) ► 0
              alt annet ► STOPPED
```

| Ansvar | Hvor | Vurdering |
|--------|------|-----------|
| Eksplisitt patch | `Auto.patch_delivery`, lagres under lås i `_main` (hunk ca. 1841-1862); `commit_offer` gir `None`; `views.delivery_lookup` gjør «committable» til «patch» | Holder. Valget kan ikke bli til en commit senere. |
| Pause og kansellering | `expected` settes for kjedet `refine` (BACKLOG), båret `run` (REFINED) og automatisk resume; sjekkes rett etter låst lesing | Holder for stegendring. Se funn 4a. |
| Resume fra BACKLOG | `refine_first` → `enter_refinement`, deretter `expected = "REFINED"` | Holder. |
| Resume fra REFINED | Ny gren: pipeline-krav, leveransesjekk før kall, `expected = "REFINED"` | Holder. Lukker hullet fra første rapport. |
| Pipeline | Samsvar utsettes til låst lesing for automatisk resume | Holder for automatisk. Se funn 4c. |
| Arkivert diff | `approved_candidate` kaller `prepare(write=False)`, som i COMPLETED leser `exported_diff` og krever at sluttgodkjenningens `diff_hash` er kandidaten (`rules.py:704-710`) | Holder. Filen leses faktisk. |
| Review | `review["binding"] == flow.binding(diff=True)` og `APPROVED` (`main.py:1243-1245`) | Holder. |
| GREEN | `commit.green_records` (`commit.py:153-170`): `verified_candidate` er kandidaten, og én bunke der alle poster er bestått for samme kandidat og mappe | Holder mot tilstanden. Se funn 2. |

Patch-veien og commit-veien stiller nå samme krav. Det er en reell forbedring fra 0.3.1, der patch ble meldt
uten kontroll av godkjenning og GREEN.

### `evidence/groups.py` og testtap i preserve

Det jeg vet:
- Inventaret ligger per gruppe, `report_key(port, etikett)` (`quality.py:554, 681`). Baseline bruker samme
  nøkler fra en egen `TreeQuality` (`workflow_verification.py:216-246`).
- `compare_baseline_inventory` går gjennom baseline-gruppene og stopper ved forsvunne metoder
  (`quality.py:763-770`). Preserve krever i tillegg like nøkkelsett og ikke-tomme grupper
  (`workflow_verification.py:254-256`).
- `group_conflict` kjøres i `quality_checks` (`core.py:260-261`), altså ved lasting av innstillingene, før noen
  sjekk. Den dekker mappe og `.digests.json`, `-BASELINE`-varianten, loggnavn og de tre faste mappene, uten
  hensyn til store og små bokstaver.
- Etiketter er ASCII (`core.py:247`), så skråstrek og Unicode-normalisering er ikke en vei rundt.
- Gjenbruk: nøkkelen i baseline-lageret inneholder `guarded_sources()` (`baseline_cache.py:19-26, 39-42`), og
  `core.py`, `quality.py` og `evidence/groups.py` er alle hashet (bekreftet, 49 filer). Et inventar lagret av
  0.3.1 med kolliderende grupper kan derfor ikke hentes av HEAD.

Konklusjon: jeg finner ingen vei der to sjekker skjuler et testtap i preserve på HEAD, heller ikke via
baseline-lageret.

Ikke lest: hvordan `[quality.red]` navngir sine rapportgrupper, og om sjekknavn er begrenset til ASCII. Én
liten observasjon: første løkke i `group_conflict` (`groups.py:19-21`) registrerer loggnavn uten å sjekke
kollisjon mellom to sjekker som bare skiller seg i store og små bokstaver. Det kan overskrive en logg, ikke et
inventar.

## Funn 1: fast `/tmp` hindrer ubetjent dogfood på macOS

**Hvor.** `build_execution.py:75, 97, 174` (standard `scratch_root="/tmp"`), `check.py:184` og
`workflow_verification.py:356` (`dir="/tmp"`).

**Det jeg vet.** Sandkasseprofilen er «deny default» og gir skriving bare til WORK, SCRATCH og CACHE
(`build_execution.py:117-137, 247`). `TMPDIR` peker inn i SCRATCH (`quality.py:478`). `/tmp` er ikke med.
Overleveringen målte 136 feillinjer `[Errno 17] File exists: '/tmp'` i seks testfiler. `8ecc9d1` fjernet ett
av stedene (`tests_first_suite`), ikke de fem over.

**Hypotese.** Dette er nå den største gjenværende årsaken, og mange «følgefeil» i overleveringen er avledet av
den. Ikke målt etter `8ecc9d1`.

**Test eller produksjon.** Produksjon. To av stedene har ingen innsprøyting, så ingen test kan velge en annen
mappe. De sju testfilene som selv skriver `/tmp` er et testproblem i tillegg.

**Konsekvens.** GREEN for motoren kan ikke bestå i motorens egen sandkasse. Ubetjent dogfood stopper der.

**Minste rettelse uten flere rettigheter.** Én hjelper i `build_execution.py`: bruk `/tmp` når den er
skrivbar, ellers `tempfile.gettempdir()`. Bruk den på de fem stedene. Atferden er uendret for alle som ikke
kjører i sandkasse, og sandkassen får ingenting nytt: `TMPDIR` er allerede innvilget.

**Test som ville avkreftet.** Med `os.access("/tmp", W_OK)` satt til usann og `TMPDIR` til en midlertidig
mappe: `LocalExecution()`, `check.run` og en RED-verifisering skal fullføre uten å røre `/tmp`.

**Godkjenning.** Ja. `build_execution.py` er hashet. `check.py` og `workflow_verification.py` er det ikke.
`f641883` og `8ecc9d1` har allerede endret policyen i Unreleased, så dette koster ingen ekstra runde hvis det
kommer i samme utgivelse.

### Resten av dogfood-bildet

| Tema | Vet | Hypotese | Type |
|------|-----|----------|------|
| pty | `pty.openpty()` i `tests/init_support.py:126`, `test_presentation.py:385`, `test_wordmark.py:140`; profilen gir ingen pty; 34 feillinjer målt | Kan erstattes av en falsk strøm med `isatty()` der koden ikke trenger en ekte deskriptor | Test. Ikke gi profilen pty. |
| Bygg under bygg | `tests/test_isolated_execution.py:35` lager ekte `IsolatedExecution`; `available()` vil lykkes inne i sandkassen | Hvis en test faktisk starter `sandbox-exec`, feiler den nestet. Ikke lest om kjøreren er falsk | Test |
| Tidsavbrudd | Sjekken har tidsgrense (`quality.py:483`). Overleveringens måleskript hadde ingen | Hengingen på 56 minutter er ukjent. Mål én fil om gangen med grense | Måling, ikke motor |

## Funn 2: arkivert GREEN og gjeldende policy

**Hvor.** `rules.py:704-710` (`prepare` returnerer tidlig i COMPLETED, før identitet og policy sammenlignes),
`commit.py:153-170` (`green_records` krever `policy_hash` bare for sjekkpunkter, ikke for bunker fra `gates`),
`main.py:1234-1246` og `auto_result`.

**Det jeg vet.** Kontrollen i COMPLETED er intern: diff, godkjenning, review og GREEN må stemme med hverandre.
Ingenting sammenligner med policyen motoren har nå.

**Hypotese.** Minste scenario:
1. På 0.3.1: innstillinger med `UNIT`/`JVM-core` og `UNIT-JVM`/`core`. En preserve-oppgave fullføres, patch
   er valgt, og patchen er ikke lagt inn.
2. Oppgradering til HEAD. Verrun nekter innstillingene. Eieren gir en gruppe nytt navn.
3. `resume --auto ID` melder «verified and approved as a patch».

GREEN-beviset er fra motoren som kunne skjule et testtap. Jeg har ikke bekreftet at ingen annen kontroll
(migrering, `flow_for`) stopper dette først.

**Konsekvens.** Smal: bare oppgaver fullført før oppgraderingen med kolliderende grupper. Men det er nettopp
tilfellet `f641883` skal beskytte.

**Minste rettelse.** I `approved_candidate`: krev at oppgavens lagrede `policy_hash` er dagens før noe meldes
som verifisert, ellers STOPPED med henvisning til `reverify`. Alternativt bare en linje i `CHANGELOG.md` om at
slike oppgaver må etterprøves.

**Test som ville avkreftet.** En COMPLETED-oppgave med patch og en `policy_hash` som ikke er dagens:
`auto_result` skal ikke gi 0. Består den på HEAD, er hypotesen feil og rettelsen unødvendig.

**Godkjenning.** Nei. `main.py` er ikke hashet.

## Funn 3: nytt refine-kall etter krasj (F2)

**Bevis for når nøkkelen endres.**
- Nøkkelen for et lagret svar er `json_sha([binding, modell, sha(prompt), skjema, tillatte])`
  (`workflow.py:1104-1114`). Prompten inneholder konteksten.
- Ledetrådene legges i konteksten bare når `reuse_refused` har et element (`workflow.py:850-853`).
- `reuse_refused` fylles bare når `suggested_refinement` kalles, og det skjer bare i BACKLOG
  (`workflow.py:816-817`).
- Før refineren kalles flyttes oppgaven til REFINING og lagres (`workflow.py:837-838`).

Ved krasj etter at svaret er skrevet, men før `pending_refinement` er lagret (`workflow.py:897-899`), starter
neste forsøk i REFINING. Ledetrådene mangler, prompten er en annen, nøkkelen treffer ikke. Dette skjer hver
gang ledetråder var med, ikke av og til.

**Minste tilstand.** Lagre ledetrådteksten som artefakt i samme lagring som flyttingen til REFINING, og legg
`{path, sha256}` i `data["suggest_reuse"]["leads"]`. I REFINING leses artefakten (`read_artifact` sjekker
hashen) og legges i konteksten uendret. Ikke kjør `matching_suggestion` på nytt: posten kan være endret, og da
skifter nøkkelen likevel.

**Utdatert kontekst.** `binding` i nøkkelen bærer kilden. Ny baseline sender oppgaven til BACKLOG, og der
beregnes alt på nytt. Fjern nøkkelen når oppgaven forlater REFINING.

**Test.** Falsk leverandør svarer én gang, lagringen av `pending_refinement` kaster én gang, deretter `resume`:
ett kall totalt, og prompten inneholder overskriften for ledetråder. Motprøve: etter ny baseline brukes ikke
den gamle artefakten.

**Sammenlignet med tidlig kontroll av eksisterende RED-feil (F4).** F2 sparer ett kall bare ved krasj. F4
kostet to kall og 814 s i en vanlig kjøring. F4 krever én målrettet kjøring av `[quality.red]` på uendret
kilde for en RED-fil som finnes fra før, uten modellkall. Forhåndssjekken kan ikke erstatte den: den kjører
sjekkene, ikke RED-kommandoen. F4 bør komme før F2.

**Godkjenning.** Nei for F2 (`workflow.py`). F4 avhenger av hvor kjøringen legges; `quality.py` er hashet.

## Funn 4: tre rester i `79669a7` (nye, lave)

a. **Bare steget sammenlignes.** `expected` fanger pause, kansellering og ny baseline. En endring som lar
   steget stå i REFINED mens spørsmålet venter, fanges ikke. Jeg fant ingen kommando som gjør det i dag
   (`_refine` nekter en ferdig spesifikasjon, `workflow.py:806-807`). Rettelse hvis ønsket: sammenlign også
   artefakthashen til spesifikasjonen.
b. **Låsen i `record_delivery_stop`.** Låsen er ikke-blokkerende (`core.py:870-878`), og kallet i
   `check_commit_at_startup` er ikke omgitt av `try`. En samtidig kort kommando gir `Blocked` før stopplinjene
   vises. Det stopper trygt, men uten forklaring. Rettelse: fang `Blocked` og skriv til `EARLY_STOPS`.
c. **Manuell `--pipeline` på BACKLOG.** Lagringen ved patch-valg skjer fortsatt etter at `Workflow.__init__`
   har satt standard-pipeline (`workflow.py:586-587`). Automatisk resume er nå unntatt. En manuell
   `resume ID --pipeline X` på samme BACKLOG avvises trolig fortsatt (hypotese). `refine ID --pipeline X`
   virker.

Felles test: to kommandoer mot samme oppgave der den ene holder låsen mens den andre registrerer en stopp.

## Rettelser til første rapport

| Påstand i første rapport | Riktig |
|--------------------------|--------|
| `build_profiles.py` er ikke voktet | Feil. Den er hashet via importlukkingen (`rules.py:523-546`), sammen med `build_execution.py`, `commit.py`, `technologies/__init__.py`, `_gradle.py` og `_pom.py`. `AGENTS.md` og `GUARDED` viser bare røttene. |
| Byggeprofil som data i `technologies/dotnet.py` er trygt | Feil plassering. `technologies/dotnet.py` er ikke hashet. `environment_error` avgjør miljøfeil og ville da ligget utenfor godkjenningen. |
| `resume --auto --no-check` mister flagget | Feil. `resume` har ikke flagget (`commands.py:208-211`). Bare `new` og `refine` har det. `enter_refinement` sender nå alle fire valg samlet. |
| Ingen kobling mellom forhåndssjekk og baseline | Feil. `precheck.gate` → `check.run` → `baseline_cache.store` (`precheck.py:66`, `check.py:156-157, 245`) fyller samme lager som GREEN leser. |

Ny observasjon om lageret: `check.py:157` bruker alle sjekker i nøkkelen, mens
`workflow_verification.py:192, 205` bruker bare dem oppgaven krever. Er listene ulike, bommer oppslaget og
baseline kjøres på nytt (hypotese om omfang). Mål andelen `check:baseline-inventory` i `reused`.

**Ett steg mot plugin uten domsmyndighet.** La en teknologimodul oppgi bare hvilke linjer av byggeutskriften
som vises, i dag strengbryteren i `BuildProfile.summary` (`build_profiles.py:262-276`). Det styrer
visning og utrygg kontekst til korreksjon, ikke bestått eller feilet. `environment_failure` blir i
`build_profiles.py`, som er hashet.

## De tre neste commitene

1. **Skrivbar arbeidsmappe uten fast `/tmp`.** Hjelperen i `build_execution.py`, brukt i `check.py` og
   `workflow_verification.py`, med testen fra funn 1. Samme utgivelse som policyendringen som allerede ligger
   i Unreleased.
2. **Testene uten pty og uten bokstavelig `/tmp`.** De tre pty-stedene og de sju testfilene. Deretter måling av
   hele suiten i sandkassen, én fil om gangen med tidsgrense. Ingen `skip`.
3. **Testen fra funn 2 først.** Er den rød, bind arkivert GREEN til gjeldende policy i `approved_candidate`. Er
   den grønn, bruk commiten på F4 i stedet. F2 og funn 4b kommer etter.

FABLE DYBDE FERDIG
