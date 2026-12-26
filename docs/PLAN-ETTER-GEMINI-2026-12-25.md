# Plan etter Geminis fagfellevurdering

25. desember 2026 · skrevet av Claude (teknologi og kontroll) · motor [668c847](https://github.com/verrun-dev/verrun/commit/668c847c7c3fd57cdc1d918866a8e53eb101f150)

Grunnlag: Geminis tre svar i `docs/_24.12-respons_gemini.md` (svar 1), `docs/_24.12-respons_gemini 2.md` (svar 2) og `docs/_24.12-respons_gemini 3.md` (svar 3). Filen `docs/_24.12-respons_gemini` uten endelse er byte for byte lik svar 3.

## Kort svar

Ja, vi må endre tre ting. Men vi bør ikke følge Geminis rekkefølge.

1. **Promptene må rettes.** Gemini og Carbon har rett mot meg på alle tre punktene der refine-utkastet mitt kolliderer med validatoren. Utkastet mitt trekkes. Fire selvmotsigelser mellom prompter og rolledokumenter er bekreftet i teksten.
2. **Planløkken er den største målte bremsen, ikke skrivekallet.** Alle 7 store oppgaver som nådde planvurdering trengte minst én planrevisjon, i snitt 2,1. Små oppgaver trengte 0,8. Jeg har lest alle 46 blokkerende funn (steg 1): 43 % gjaldt krav uten en obligatorisk planlagt test, 43 % var reelle feil i planens løsning. Bare 4 % gjaldt åpne designvalg, som er det Gemini, Carbon og jeg pekte på.
3. **Bølgemotoren bør vente på en måling.** Geminis hovedforklaring (ett stort skrivekall med tekstankere som bommer) finnes ikke som stoppårsak i noen av de 11 store oppgavene vi har lagret. Alle tre stopp med «skriveren foreslo ingen endringer» skyldtes eksisterende tester utenfor omfanget, og to av de tre årsakene har motoren fått egne mekanismer for siden.

Gemini har lest koden nøye. Av 17 kodepåstander jeg ettergikk, stemmer 16 helt og én delvis. Svakheten ligger i slutningen fra koden til årsaken: Gemini så bare oppsummerte tall og kunne ikke åpne de lagrede tilstandene.

## Hva jeg ettergikk

Alt under er lest eller kjørt mot arbeidstreet på `668c847`. Ingen modellkall, ingen testsuite, ingen endring i sporede filer.

| # | Geminis påstand | Funn | Belegg |
|---|---|---|---|
| 1 | Listene i refineringen kuttes ved 16 før utfallet vurderes, og alle 12 seksjoner kreves uansett utfall | Bekreftet | `intake.py`, `validate_refinement` linje 214–217 og 231–236. Nytt forsøk gis bare for manglende seksjoner, tittel og tom filliste (`workflow.py` linje 607–611) |
| 2 | `SCOPE_REQUIRED` kan ikke passere 16 filer | Bekreftet | `scope_requests.py` linje 82 kaller `validate_refinement` på nytt |
| 3 | `planning.txt` og `plan-files.txt` gir motstridende beskjed om manglende filer | Bekreftet | Begge tekster lest. Den ene sier «Use SCOPE_REQUIRED», den andre ber planleggeren føre opp filen slik at motoren stopper |
| 4 | `orchestrator.md` overlater designvalg til eieren, `plan-review-notes.txt` blokkerer åpne designvalg | Bekreftet | Begge tekster lest |
| 5 | Planvurdereren `tester` får rolledokumentet for å skrive tester | Bekreftet | `defaults/verrun.toml`, `agents/tester.md` |
| 6 | Policydokumentene hashes inn i godkjenningen, men når aldri modellen | Bekreftet | `rules.py` linje 696, `workflow_context.py` leser bare rolledokumentet |
| 7 | `workflow_context.py` er ikke hashet | Bekreftet ved kjøring | `rules.guarded_sources()` gir 56 filer. `workflow_context.py` er ikke blant dem |
| 8 | Ny kjørt testmetode kreves bare for `feature` på `green` med ny testfil | Bekreftet | `quality.py` linje 254–257 |
| 9 | Plantekst sjekkes ikke mot omfanget når `plan_files` er deklarert | Bekreftet, men se merknad | `workflow_plan.py` linje 51–53 |
| 10 | Destruktive migreringer krever `risk = deep`, og refineren får ikke vite det | Bekreftet | `workflow_verification.py` linje 156–158. `refine.txt` nevner ikke regelen |
| 11 | Ingen forhåndskjøring av tester på `green` når det er flere enn én testfil | Bekreftet | `workflow_verification.py` linje 652–654 |
| 12 | Utvikleren kan bare sende tester tilbake når bygget rapporterer navngitte testfeil | Strukturen bekreftet, virkningen ikke vist | `corrections.py` linje 159, `workflow.py` linje 2236. Se neste kapittel |
| 13 | Skriverne får ikke listen over kallere utenfor omfanget | Bekreftet | `workflow_context.py` linje 33 |
| 14 | Claude og Antigravity startes i «plan mode», og agentene bruker krefter på det | Bekreftet | `provider_adapters/claude.py` linje 19, `gemini.py` linje 13 og 21. Utviklerrapportene i F001 og F002 nevner det |
| 15 | Byggets egne ord kuttes til 5 linjer og 600 tegn | Bekreftet | `quality.py` linje 342–343 |
| 16 | Inventarvernet gjelder bare `preserve`-ruten | Bekreftet | `workflow.py` linje 1474 og 2302 |
| 17 | Geminis sammenslåtte `refine.txt` oppfyller malen | Bekreftet teknisk | Samme åtte plassholdere, `Template.substitute` uten feil, «At most 16 entries» til stede |

Merknad til 9: at tekstsjekken hoppes over, er et bevisst valg i koden. De gamle tekstsjekkene leser prosa og kan gi falske stopp. Astra bør vurdere dette, ikke gjøre det på Geminis ord.

## Der Gemini tar feil eller ikke kunne se

### De 11 store oppgavene stoppet av andre grunner

Jeg åpnet `state.json` for alle lagrede oppgaver med minst 6 implementasjonsfiler. Alle er fra Verrun selv, på eldre motorversjoner.

| Oppgave | Filer | Rute | Planrevisjoner | Korreksjoner | Hvor det endte | Årsak |
|---|---:|---|---:|---:|---|---|
| F041 | 6 | green | 3 | 2 | Avbrutt, levert for hånd | Ingen motorstopp registrert |
| F045 | 7 | green | 1 | 2 | Skriveren foreslo ingen endring | Eksisterende test i `tests/test_commit.py` utenfor omfanget motsa de nye testene |
| F063 | 7 | green | 0 | 0 | Avbrutt under planlegging | Avbrutt fra terminalen |
| F075 | 7 | green | 0 | 0 | Levert for hånd etter refinering | Aldri kjørt videre |
| F076 | 7 | green | 0 | 0 | Levert for hånd etter refinering | Aldri kjørt videre |
| F078 | 6 | green | 1 | 3 | Korreksjonsgrensen | Tre sluttvurderinger |
| F083 | 12 | green | 3 | 0 | Planrevisjonsgrensen | Nådde aldri en skriver |
| F084 | 12 | green | 2 | 1 | Skriveren foreslo ingen endring | 30 feil i golden-prompter som ingen skriver fikk røre |
| F086 | 7 | red | 2 | 1 | Skriveren foreslo ingen endring | 10 feil i golden-prompter som ingen skriver fikk røre |
| F087 | 12 | green | 3 | 2 | Korreksjonsgrensen | Tre sluttvurderinger |
| F091 | 8 | green | 0 | 0 | Venter på avklaring | Refineren ba om avklaring |

Oppsummert:

| Hva som stoppet | Antall av 11 |
|---|---:|
| Kom aldri til planvurdering (avbrutt, levert for hånd eller venter) | 4 |
| Eksisterende tester utenfor omfanget | 3 |
| Korreksjonsgrensen i sluttvurderingen | 2 |
| Planrevisjonsgrensen | 1 |
| Avbrutt uten registrert stopp | 1 |
| Avvist tekstanker eller for mange endringsblokker | 0 |

Tre ting følger av dette:

* **Ankerforklaringen er en hypotese.** Den kan være riktig ved 20 filer, men ingenting i historikken viser den. Strengen «Expected one exact anchor» finnes i 10 lagrede tilstander, men tilstanden lagrer også filinnhold, så tallet kan ikke brukes som måling.
* **«GREEN-kompileringsfellen» traff ingen av dem.** 10 av de 11 hadde én testfil, så forhåndskjøringen gikk. I Python rapporterer dessuten testkjøreren en lastefeil som en navngitt testfeil (`unittest_junit.py` linje 59 og 80), så utvikleren har veien tilbake til testskriveren. Fellen kan være reell for Maven, der `test-compile` stopper før noen rapport skrives. Det er ikke prøvd.
* **To av de tre årsakene er borte.** Golden-promptene skrives nå av motoren selv (felle 2 i `AGENTS.md`). Endring av eksisterende testlinjer har fått `test_updates`. Tallet 0 av 11 sier derfor lite om dagens motor.

### Planløkken vokser med størrelsen

Dette er målt, og det støtter Geminis funn 5 og 8 og Carbons funn 2 og 4.

| Implementasjonsfiler | Oppgaver med planvurdering | Snitt planrevisjoner | Minst én revisjon | Traff grensen på 3 |
|---|---:|---:|---:|---:|
| 1–2 | 32 | 0,81 | 17 (53 %) | 2 |
| 3–5 | 28 | 1,14 | 21 (75 %) | 3 |
| 6 og flere | 7 | 2,14 | 7 (100 %) | 3 |

Hver revisjon koster tre modellkall (planlegger og to vurderere). En stor oppgave bruker altså i snitt seks til sju kall ekstra før noen har skrevet en linje.

### Andre rettelser

| Punkt | Geminis versjon | Det som stemmer |
|---|---|---|
| Vaktede filer | 11 filer i `GUARDED`, pluss importer | `guarded_sources()` gir 56 filer. Blant dem `call_budget.py`, `build_execution.py`, `prompts.py`, `discovery.py` og `source_links.py`. Geminis L7 endrer `call_budget.py` uten å nevne at det ugyldiggjør åpne godkjenninger. `AGENTS.md` lister bare 7 |
| Suiten i macOS-sandkassen | 136 `/tmp`-feil og 34 PTY-feil gjenstår (L1b) | Utdatert. Astra rapporterte 24.12. at hele suiten gikk grønn i `IsolatedExecution`: 3 003 tester, ingen hopp. Jeg har ikke ettergått det selv |
| `verrun-tools` | `vr-sync` bygger og aktiverer motoren. Pakk ut til `~/.local/share` | Gjetning ut fra filstørrelser. `vr-sync` lister arbeidstrær og endrer ingenting. Verktøyene ligger i `~/git/verrun-tools/` ([local-dev-tools.md](local-dev-tools.md)) |
| Sammenslått `refine.txt` | Ferdig til bruk | 7 817 byte mot 4 263 i dag, 83 % lengre. 23 av 53 originalsetninger er ordrett beholdt. Ett ledd er oppdiktet: «or high-blast-radius changes requiring mandatory human approval» har ingen regel i motoren |
| Måleprogram | 32 kjøringer pluss 4 mutasjonsprøver | Mitt anslag er rundt 500 modellkall, hvorav rundt 200 hos Codex. Det går ikke innenfor kvotegrensen på 75 % |
| Terskel «6 av 8» | Viser at målet er nådd | En motor som bare lykkes annenhver gang, består 6 av 8 i 14 % av forsøkene. En motor som faktisk lykkes 75 % av gangene, stryker i 32 %. Åtte kjøringer er for få til å skille |

## Hva vi må endre

### I mitt eget arbeid

| Fil | Endring |
|---|---|
| `build/Claude-refine-utkast.txt` | Trekkes. N1 («go no further») gir avvist svar to ganger. N3 har feil rekkefølge i rutevalget. N6 («do not cut the list») gir `Blocked` |
| `build/Claude-promptgjennomgang.md` | Tre rettelser: `workflow_context.py` er ikke hashet, `move_block` gjelder alle ruter, og skriverrapporter når ikke sluttvurdereren. «44 regler» rettes til 43 |

Jeg har ikke rørt filene ennå, siden du leser gjennomgangen.

### I promptene og rolledokumentene

Alt her er hashet. Det bør derfor samles i én endring, slik at åpne oppgaver godkjennes på nytt én gang.

| Hva | Fil | Hvorfor |
|---|---|---|
| Ny refine-prompt bygget på Carbons utkast | `prompts/refine.txt` | Tåler validatoren ved alle utfall. Rutevalg i rekkefølgen green, preserve, red |
| Fire tillegg fra Gemini | samme | Nummererte akseptansekriterier (AC1, AC2 …), `deep` ved destruktiv migrering, plass til `CHANGELOG.md`, formatreglene for `test_updates` |
| Stryk det oppdiktede leddet og «cannot fit safely without splitting» | samme | Det første har ingen regel bak seg. Det andre kan refineren ikke vurdere, og det kan gi unødige avklaringsstopp |
| «smallest … scope» ut av refinerens rolle | `defaults/agents/refiner.md` | Motsier «complete writable scope up front» |
| **Hvert krav og hver ny gren får en navngitt, obligatorisk test i planen. Ingen «valgfrie» eller «anbefalte» tester** | `prompts/planning.txt` | 20 av 46 blokkerende planfunn. Vurdererne blokkerer alltid på dette, og planleggeren får ikke vite det |
| «up to two relevant edge cases» ut | `prompts/planning.txt` | Motsier kravet over |
| «Leave architecture decisions to the owner» ut eller presisert | `defaults/agents/orchestrator.md` | Tekstene motsier hverandre, men bare 2 av 46 funn gjaldt dette. Lav prioritet |
| Én regel for manglende filer | `prompts/planning.txt`, `prompts/plan-files.txt` | Tekstene peker hver sin vei. 0 av 46 funn gjaldt dette. Lav prioritet |
| Krav om eksakte navn og signaturer på tvers av filer | `prompts/planning.txt` | Testskriver og utvikler arbeider hver for seg på `green`. 0 av 46 planfunn gjaldt dette, så behovet må vises i steg 0 før det tas med |
| Eget rolledokument for planvurdereren `tester` | ny `defaults/agents/plan-tester.md`, `defaults/verrun.toml` | Rollen vurderer en plan, men får beskjed om å skrive tester. Den må også få vite at rapporten blir testskriverens strategi |

### I veikartet

* Måling på dagens motor kommer før arkitekturvalg.
* Sluttkontrollen skjerpes før noen grense heves.
* Bølgemotoren (Geminis L6 og L7) og skrivbar arbeidskopi (L8) blir betingede. De bygges bare hvis målingen viser at skrivesteget er det som stopper.

## Planen

Rekkefølgen er valgt slik at hvert steg enten er billig eller kan avkreftes av et målt resultat.

| Steg | Mål | Hvem | Hashet endring | Kostnad |
|---|---|---|---|---|
| 0 | Vite hvor dagens motor stopper på 5, 10 og 15 filer | Thomas starter, Carbon skriver fasit, Claude ettergår | Nei | 6 kjøringer |
| 1 | Finne hva planvurdererne faktisk blokkerte på. **Gjort** | Claude | Nei | Ingen modellkall |
| 2 | Én samlet prompt- og rollepakke | Fable skriver, Astra integrerer, Carbon kontrollerer | Ja, én gang | Hel suite |
| 3 | Overleveringene mellom stegene | Fable og Astra | Nei | Hel suite |
| 4 | Sluttkontroll som fanger manglende deler | Astra, Fable skriver testene | Ja | Hel suite |
| 5 | Ny måling og valg av retning | Thomas | Nei | 6 kjøringer |

### Steg 0: Mål dagens motor

Seks faste bestillinger, tre i Verrun og tre i Spring Boot-piloten, på 5, 10 og 15 produksjonsfiler. Carbon skriver fasiten før kjøringen: forventede filer, rute og akseptansekriterier. For hver kjøring registreres stoppsted, planrevisjoner, korreksjoner, antall kall og avviste skriverforslag.

Piloten `hello-spring-15-filer` er klargjort. Den må startes av deg, fordi byggetillatelsen skal besvares av eieren.

* **Ferdig når:** seks utfall med stoppårsak ligger i `build/`, bundet til commit.
* **Avkrefter Gemini hvis:** minst to av tre oppgaver på 10 og 15 filer fullfører. Da er ikke skrivekallet hovedproblemet.
* **Bekrefter Gemini hvis:** skriveren får avvist forslag for anker eller antall blokker i minst to kjøringer.

### Steg 1: Les de 15 planrevisjonene (gjort 25.12.)

Jeg leste `result.json` for alle 48 vurderingskall i de sju store oppgavene. De ga 46 blokkerende funn. Grupperingen er min, gjort ved lesing. Grensen mellom de to største gruppene er skjønn i tre–fire tilfeller.

| Hva vurdereren blokkerte på | Funn | Andel |
|---|---:|---:|
| Et krav eller en gren uten obligatorisk planlagt test | 20 | 43 % |
| Feil i planens tekniske løsning, som ville gitt feil eller usikker kode | 20 | 43 % |
| Spesifikasjonen mot en regel i koden, eller vurderer mot vurderer | 3 | 7 % |
| Åpent valg som planen overlot til eieren | 2 | 4 % |
| Eksisterende test utenfor omfanget som ville feilet | 1 | 2 % |
| Manglende fil i omfanget | 0 | 0 % |
| Uenighet om navn eller signaturer mellom filer | 0 | 0 % |

Per oppgave:

| Oppgave | Filer | Vurderingskall | Blokkerende funn | Uten test | Løsningsfeil | Annet |
|---|---:|---:|---:|---:|---:|---:|
| F041 | 6 | 8 | 11 | 7 | 4 | 0 |
| F045 | 7 | 4 | 6 | 4 | 1 | 1 |
| F078 | 6 | 4 | 2 | 1 | 0 | 1 |
| F083 | 12 | 8 | 9 | 1 | 4 | 4 |
| F084 | 12 | 6 | 3 | 1 | 2 | 0 |
| F086 | 7 | 6 | 3 | 3 | 0 | 0 |
| F087 | 12 | 12 | 12 | 3 | 9 | 0 |
| **Sum** | | **48** | **46** | **20** | **20** | **6** |

Fire ting skiller seg ut:

* **Planleggeren kjenner ikke kravet vurdererne dømmer etter.** `plan-review-notes.txt` gjør det alltid blokkerende når ny atferd mangler en planlagt test. `planning.txt` ber om «concise criteria-to-verification mapping» og «up to two relevant edge cases». Vurdererne siterer planens egne ord tilbake: «only a recommended test», «left to code review», «optional test». Denne motstriden står i dagens prompter, og ingen av de tre gjennomgangene nevnte den.
* **Løsningsfeilene er reelle.** Foreldet testresultat vist som fakta, symlenker som følges ut av repoet, feil sted for en teller. Her gjør vurderingen jobben sin. Seks av de 20 gjelder sikkerhet. Planleggeren får i dag ikke vite risikonivået.
* **Nye funn i senere runder driver over halvparten av revisjonene.** 29 funn kom i første runde, 17 senere. 8 av 15 revisjoner ble utløst av funn som først ble reist i runde to eller senere. I F083 krevde arkitekten én ting i runde tre og testeren det motsatte i runde fire.
* **Rolledelingen er skjev.** Testeren sto for 26 av funnene, arkitekten 16 og sikkerhetsvurdereren 4. Femten av testerens 26 gjaldt manglende test. I F087 meldte tre vurderere samme feil hver for seg.

Etter mitt eget kriterium var planpromptdelen av steg 2 feil rettet: gruppene den dekket (åpne valg, manglende filer, signaturer) utgjør 2 av 46 funn. Steg 2 er endret under.

**Forbehold.** Alle 67 oppgaver med planvurdering er fra 14.–19. desember. Da var `planning.txt` én linje, og `plan-review-notes.txt` var 1 793 byte mot 2 939 i dag. Funnopprinnelse (`origin`) og stopp ved motstrid mellom vurderere kom til etterpå. Ingen planvurdert oppgave er kjørt i Verrun-repoet på dagens motor. Tallene viser hva som gikk galt den gangen, ikke hva som går galt nå.

### Steg 2: Prompt- og rollepakken

Innholdet står i tabellen over. Fable eier promptene. Golden-filene skrives av motoren. `defaults/` kan ingen Verrun-skriver endre, så dette gjøres i håndløkken.

Før pakken integreres, prøves refine-prompten alene mot de seks bestillingene fra steg 0. Det er seks refine-kall per variant. Refineren er Codex i standardoppsettet, så dette må veies mot kvotegrensen.

Planpromptdelen måles for seg: de samme bestillingene kjøres til og med planvurderingen, før og etter. Det er fire til fem kall per bestilling når planen går gjennom på første forsøk.

* **Ferdig når:** hel suite er grønn uten hopp, og refine-prøven gir null formatstopp og riktig rute i seks av seks.
* **Virket ikke hvis:** fildekningen mot fasiten blir dårligere enn med dagens prompt, eller refineren ber om avklaring på oppgaver som får plass.
* **Planpromptdelen virket ikke hvis:** andelen blokkerende funn om manglende test ikke faller, eller snittet av planrevisjoner på 10 og 15 filer ikke kommer under 1.

### Steg 3: Overleveringene

Ingen av filene er hashet. Golden-promptene endres og skrives på nytt av motoren.

| Endring | Fil | Eier |
|---|---|---|
| Lesestier og skrivbare stier vises hver for seg | `workflow_context.py` | Fable |
| Kallere utenfor omfanget til testskriver og utvikler | `workflow_context.py` | Fable |
| Risikonivået til planleggeren (6 av 20 løsningsfeil i planene gjaldt sikkerhet) | `workflow_context.py` | Fable |
| Kort sammendrag fra skriverne til sluttvurdereren | `workflow.py` | Astra |
| Notater fra første planrunde overlever ny vurdering | `workflow_reviews.py`, `workflow.py` | Astra |
| Motorens egne fakta om urørte testlinjer i kvalitetsresultatet | `workflow.py` | Astra |

* **Ferdig når:** hver endring har en test som feiler på gammel kode.
* **Virket ikke hvis:** tid og tenketokens for testskriver og utvikler på samme referanseoppgave ikke går ned.

### Steg 4: Sluttkontrollen

Dette er Geminis beste forslag og bør komme før noen grense heves.

| Endring | Fil | Hashet |
|---|---|---|
| Sluttvurdereren kvitterer hvert nummererte akseptansekriterium, og motoren nekter godkjenning når ett mangler | `workflow.py`, `rules.py`, `prompts/final-review-notes.txt` | Ja |
| Inventarvernet gjelder også refaktorering på `green` uten `test_updates` | `workflow.py` | Nei |
| Ny kjørt testmetode kreves for alle oppgavetyper på `green` med ny testfil | `quality.py` | Ja |
| Diffen grupperes med tester foran tilhørende produksjonskode, med filtabell øverst | `workflow.py` | Nei |

* **Ferdig når:** en kandidat der ett av åtte kriterier er fjernet, blir avvist.
* **Virket ikke hvis:** den samme kandidaten blir godkjent, eller små oppgaver bruker flere kall enn før.

### Steg 5: Ny måling og valg

De samme seks bestillingene kjøres på nytt. Resultatet velger retning:

| Målt utfall | Neste grep |
|---|---|
| 10 og 15 filer fullfører | Hev listegrensene til rundt 24, og mål på 20 filer |
| Planløkken stopper fortsatt | Mer arbeid i planleggingen, ikke i skrivingen |
| Skriveren stopper på anker eller blokker | Bølger innenfor én oppgave (Geminis L6 og L7) |
| Sluttvurderingen går i ring | Vurdering per del, eller to avhengige oppgaver med `--requires-source` |

Skrivbar arbeidskopi for skriverne (Geminis fase B) endrer en av rammene dine. Den vurderes bare hvis bølgene er bygget og ankerfeil fortsatt koster mye.

## Det du må avgjøre

1. **Starter du de seks målekjøringene i steg 0?** Uten dem velger vi arkitektur på en gjetning.
2. **Kan refine-prøven i steg 2 bruke Codex-kvote, eller skal refineren kjøres hos en annen leverandør i prøven?** Det siste gir et svakere resultat, fordi modellen er en annen enn i drift.
3. **Skal `AGENTS.md` få den riktige listen over vaktede filer?** Den nevner 7. Motoren hasher 56. En refiner som følger `AGENTS.md`, kan godkjenne omfang som ugyldiggjør åpne oppgaver uten å si fra.
4. **Skal jeg rette mine to filer i `build/` nå?**

## Ikke ettergått

* Om Maven faktisk havner i fellen ved kompileringsfeil i en testfil. Krever en prøve med `FakeQuality` eller piloten.
* Astras isolasjonskjøring med 3 003 tester.
* Geminis påstander om `openapi.py`, `migrations.py`, `module_red.py` og JVM-taket på 64 testfiler.
* Om «plan mode»-flaggene kan dempes uten å gi leserollene skriveverktøy.
* Hvorfor F041 ble avbrutt uten registrert stopp.
* Ingen av promptendringene er prøvd mot en modell.
