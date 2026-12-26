# FABLE-ARCHITECTURE.md

Arkitekturvurdering og overlevering for Verrun 0.2.0, 22. desember 2026.

**Hovedkonklusjon:** Verrun stopper på tellere, ikke på manglende fremgang. Seks adskilte regler avgjør «hva nå», og ingen av dem ser de andre. Historikken kan ikke vise hvilke tiltak som virker, fordi beslutningsgrunnlaget ikke lagres. Første oppgave er derfor å lagre det, uten å endre oppførsel.

## Grunnlag

- **SHA for analysen:** `faa9993a9eb50f8a69dfda5a5197df1837697096`, worktree `fable`, felles Git-database med `astra` og `antigravity`.
- **SHA nå:** Worktreet og GitHub `main` står på `cc75d1efcbd05279d1c707c1801180fecef9c5fe` (0.2.1 preview), to commits foran. Forskjellen er tester, dokumentasjon, pakking og versjonsnummeret i `src/verrun/__init__.py`. Alle linjehenvisninger i rapporten gjelder derfor fortsatt.
- **Modell:** De åtte opprinnelige funnene ble lest på Claude Opus 5.6. Kontrollen av plugin-rapporten, oppdateringen og denne rapporten er gjort på Claude Fable 5.2 med high effort.
- **Metode:** Kun lesing av kode. Ingen tester, modellkall eller Verrun-oppgaver er kjørt. Tallene kommer fra Codex Astras gjennomgang av 96 `state.json`, alle fra før 0.2.0.
- **Merking:** «Dokumentert» står i koden eller i Astras tall. «Antatt» er min vurdering. Linjer merket (O) ble lest på Opus og er ikke kontrollert på nytt. Etter en smal kontroll på Fable gjenstår bare én slik henvisning.

## Målinger

| Måling | Tall |
|---|---|
| Fullført gjennom Verrun | 40 av 96 |
| Levert for hånd | 28 av 96 |
| Godkjent etter første avslag i sluttreview | 10 av 32 |
| Godkjent av dem som nådde tredje kandidat | 4 av 14 |
| Manuelle leveringer som traff korreksjonsgrensen | 12 av 28 |
| GREEN-runder etter første reviewkorreksjon | 59, i alt 239 minutter |
| Blokkerende funn i senere sluttreviewrunder | 68: 16 `introduced`, 6 `missed`, 5 `unresolved`, 41 uten opphav |

**Hva tallene ikke kan vise:** Filendringer per revisjon er ikke registrert. Ingen av de 32 oppgavene har `finding_registry`. Lukkede funn etter runde 2 er ikke registrert. Andelen rene produksjonsrettelser og effekten av lukkede funn kan derfor ikke måles bakover.

**Hva de endrer:** Blant de 27 funnene med kjent opphav kommer 16 fra selve rettelsen. Regelen for sene `missed`-funn flyttes ned, og kontroll av `introduced` mot endrede filer flyttes opp. Med 41 funn uten opphav er dette en indikasjon, ikke en fordeling.

## Konklusjoner

1. **Flaskehalsen er konvergens etter første avslag i sluttreview** (dokumentert i tallene over).
2. **Seks regler, seks tellere** (dokumentert): korreksjonsgrense (`corrections.py`, `correction`), ekstrarunde (`workflow.py:1936-1959`), tomt forslag (`workflow.py:1334-1340`), automatisk nytt bygg (`workflow.py:1806-1811`), målrettet GREEN (`workflow.py:2483-2492`) og gjentatt feil (`workflow.py:1478-1487`).
3. **Målrettet GREEN er en ny manuell stopp** (dokumentert). Etter `e58e08a` stopper en kandidat som feiler sine egne RED-tester for eieren, uten korreksjon. Testen `test_parsed_failure_stops_for_owner_before_full_green_or_model_retry` bekrefter at det er tilsiktet. `resume` møter samme stopp: et feilet resultat lagres ikke som sjekkpunkt (`workflow_verification.py`, slutten av `quality_run`), kandidaten er uendret, `--retry-agent` gjelder bare lagrede modellsvar (`workflow.py:1094`), og `--recheck` avvises utenfor `IMPLEMENTATION` (`workflow.py:1776-1780`). Dette er lest i koden, ikke kjørt. Utveiene er ny baseline, import av en egen commit eller avbrudd.
4. **Nytt bygg av samme kandidat har ikke tak** (dokumentert). Motoren gjør ett per oppgave. `--recheck` gir korreksjonen tilbake og fjerner merket for gjentatt feil (`workflow.py:1785-1797`). Astra så tre feil og én bestått på samme kandidat.
5. **Testbevis er bundet til hele kandidaten** (dokumentert, `checkpoints.py:13-16`, `rules.py:1115`). Negativ RED kjøres på nytt også når bare produksjonskode er endret.

## De åtte funnene

| # | Funn | Viktigste belegg | Gjenstår |
|---|---|---|---|
| 1 | Reviewerne kan levere nye blokkerende funn uten ende | Opphav kreves fra runde 2, men kontrolleres ikke mot diffen (`rules.py:183-186`). Endringer siden forrige review kuttes ved 2048 byte (`workflow.py:1450-1453`). Lukking gjelder bare åpne ID-er, og hvert nytt blokkerende funn får ny ID uten kobling til eldre (`rules.py:189-232`). | Kontroll av `introduced` mot endrede filer, og løste ID-er med lukkebevis i reviewkonteksten. |
| 2 | Fremgang avgjøres av en teller og et ja/nei-felt | Standardgrense 2 (`defaults/verrun.toml:20`). Grensen inngår i policy-hashen (`rules.py:680`). GREEN-korreksjoner har ingen ekstrarunde. | Budsjett som følger registeret. |
| 3 | Ekstrarunden utelukker oppgaver nær mål | Krever `--auto` (`workflow.py:1937`), høyst to nye funn (`1948`) og minst ett funn i en testfil (`1959`). Ved avslag fra begge bygges det samlede funnet på sikkerhetsreviewens svar, som ikke har fremdriftsfeltet (`workflow.py:2220-2227`). | Vei for rene produksjonsrettelser og sikkerhetsoppgaver. |
| 4 | Kallgrensen rekker ikke til rundene motoren tillater | 8 kall for Fast og 18 for Standard, 11 og 26 ved stort scope (`commands.py:57-61`). En runde med begge skriverne koster 3 kall, så Fast rommer ikke runde 2. | Én forhåndsgodkjent ramme. |
| 5 | Tomt skriverforslag stopper oppgaven | Tomt gir `Blocked` (`workflow.py:1340`), avvist gir `Rejected` og nytt forsøk (`2417`). Svaret lagres før kontrollen, og det er tilsiktet (`1161-1162`, `1257-1258`). Hunks uten endring forkastes stille (`1331-1335`). | Lagre avvisningen med årsak og gi ett nytt forsøk. |
| 6 | Scope-stopp kaster arbeid motoren kan bevare | Modellens egen forespørsel bevarer arbeidet (`scope_requests.py:109-199`, O: funksjonene `park`, `question`, `resume_at` og `approve` ligger der, innholdet er ikke lest på nytt). Motorens egen oppdagelse stopper og ber om ny baseline (`workflow.py:1367-1379`). | Samme vei for begge. |
| 7 | Manuell overtakelse mister funnminnet | Adoption krever én commit rett på godkjent baseline og bare filer i scope (`adoption.py:16-28`). Bare planfunn følger med (`workflow.py:2058-2059`). | Åpne sluttreviewfunn som ubekreftede kontrollpunkter. |
| 8 | Beslutninger og persistens er spredt | Overgangene er eksplisitte og bør beholdes (`core.py:784-804`). Stoppårsaker leses fra fritekst (`metrics.py:277-299`). `workflow.py` har 2609 linjer. | Årsakskoder, skjemaversjon og nullstilling per gruppe. |

## Beslutningsfunksjonen

Tilstandsmaskinen beholdes som utfører. Beslutningen flyttes til én ren funksjon som returnerer `Decision(action, reason_code, evidence, cost)` og velger første regel som treffer:

| Fakta | Handling |
|---|---|
| Fil utenfor scope, eller sikkerhetsfunn uten fil i scope | Utvidet omfang, arbeidet bevares |
| Miljøfeil eller ingen testrapport | Ny verifikasjon, én gang, innenfor tidstak |
| Feil i oppgavens egne tester etter RED | Korreksjon hos kodeskriveren |
| Funnets filer tilhører den andre filgruppen | Annen skriverrolle |
| Tomt forslag med årsak | Etter årsaken, ett nytt forsøk |
| Samme kandidat og samme feil, ingen fremgang, eller tak nådd | Menneskelig overtakelse, med funnregisteret |

**Fremgang** er færre åpne ID-er i review, eller en ekte delmengde av feilende tester i GREEN. **Kostnad** styres av et tak i kall og minutter, godkjent sammen med scope. Én runde uten fremgang stopper.

**Testbevis** deles i lag med egne nøkler: baseline-inventar, negativ RED og kandidat-GREEN. Negativ RED kan gjenbrukes når bare produksjonskode endres. Reviewgodkjenninger gjenbrukes aldri, og slutt- og sikkerhetsreview kjøres alltid på den nye kandidaten.

## Åpne beslutninger

1. **Stoppen i målrettet GREEN.** Jeg anbefaler å sende feilen til skriveren innenfor budsjettet.
2. **Tak for korreksjoner.** Jeg anbefaler 4 runder, godkjent sammen med scope, og stopp etter én runde uten fremgang.
3. **Forhåndsgodkjent kallramme.** Skal ett ja ved scope dekke grunnløp og korreksjonsreserve, i kall og minutter?
4. **Måling av 0.2.0.** Jeg anbefaler rundt ti ekte oppgaver parallelt med første oppgave.
5. **Policy-hash.** Endringer i prompter, policy-innstillinger og de 48 av 91 beskyttede modulene krever ny godkjenning av åpne oppgaver og tømmer baseline-cachen (`rules.py:661-683`, `baseline_cache.py:19-26`). `workflow.py`, `corrections.py` og `metrics.py` er ikke beskyttet. Skal et adaptivt tak være en policy-innstilling? Jeg anbefaler ja. Merk at `__init__.py` alltid er beskyttet (`rules.py:526`), så versjonsendringen i `cc75d1e` endrer policy-hashen alene.
6. **Rød CI er løst.** På `faa9993` feilet én av 2629 tester på Ubuntu med Python 3.11: `test_init · InterruptTest.test_ctrl_c_during_the_model_call_stops_the_provider_and_keeps_everything`. `b75ce29` retter PID-lesingen. På `cc75d1e` er begge Ubuntu-jobbene og macOS 3.x grønne, og macOS 3.11 ble avbrutt. Beslutningen bortfaller.
7. **Skrivetilgang.** Alt er kartlegging til implementering åpnes i worktreene.

## Anbefalt første implementeringsoppgave

**Lagre beslutningsgrunnlaget per korreksjonsrunde, uten å endre oppførsel.**

- **Observasjon:** Stoppårsaker leses fra fritekst (`metrics.py:277-299`). `state.json` mangler filendringer per revisjon.
- **Filer:** `src/verrun/corrections.py`, `src/verrun/workflow.py` (de seks stoppstedene) og `src/verrun/metrics.py`.
- **Oppgave:** Lagre for hver runde en årsakskode, åpne, lukkede og nye funn-ID-er med opphav, endrede filer gruppert i produksjon, test og dokumentasjon, mengden feilende tester, og brukte kall og sekunder. La `metrics` lese koden før teksten.
- **Avgrensning:** Ingen overgang, grense eller prompt endres. `core.py` og `review_tracking.py` røres ikke, for de er beskyttet.
- **Akseptansekriterium:** En oppgave kjørt med falske modeller gjennom to reviewkorreksjoner har alle feltene for begge rundene i `state.json`, policy-hashen er uendret, og ingen eksisterende test endrer utfall.
- **Risiko:** Nye felt i `correction_history` må ikke havne i prompter eller bindinger. Det må kontrolleres i oppgaven.

## Rekkefølgen etterpå

1. Kjør ekte oppgaver på 0.2.0 med den nye loggingen.
2. Lagre avvisningen av tomme forslag med årsak, og gi ett nytt forsøk.
3. Innfør kallrammen, slik at tillatte runder får plass.
4. Samle de seks reglene i beslutningsfunksjonen, først i skyggemodus.
5. Innfør fremgangsstyrt budsjett og lagdelt testbevis når målingene støtter det.
6. Scope-forespørsler fra motoren, deretter overtakelse fra worktree.

## Dette bør ikke bygges

- En høyere fast grense for alle.
- En ekstra modell som dømmer om det er fremgang.
- Automatisk nedgradering eller lukking av funn.
- Database, hendelseslager eller full omskriving av `workflow.py`.

## Antatt, ikke målt

- At 0.2.0 konvergerer bedre enn 10 av 32.
- At mønsteret gjelder andre kodebaser enn Verrun selv.
- Hvor mange av de 59 GREEN-rundene tiltakene treffer.
- At ustabile bygg er vanlige nok til å forsvare et eget tidstak.
- At ingen oppgaver står åpne etter 19. desember.

## Rettelser underveis

- **Reviewterskel:** Jeg foreslo å stramme terskelen for `blocking` i sluttreview. Kravet om konkret defekt står alt i `prompts/review.txt` og gjelder sluttreview (`workflow_context.py:159-160`, `256659a`). Forslaget er trukket.
- **Policy-hash:** Jeg skrev at hver endring i rekkefølgen tømmer baseline-cachen, og overleveringen sa at `workflow.py` er beskyttet. Begge deler var feil. Se beslutning 5.
- **Baseline-inventar:** Det kan ikke forklare den historiske GREEN-veksten, for ingen av de 96 oppgavene hadde det.
