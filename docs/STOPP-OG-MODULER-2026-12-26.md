# Verrun · Stopp, automatisering og modulgrenser, 26. desember 2026

**Anbefaling**

Start med de 33 budsjettstoppene. Vis hvor mange kall hele neste runde trenger, og la en eierbeslutning dekke akkurat den avtalte rammen. Mål virkningen før flere stopp får utløse automatisk arbeid.

## Hva ble integrert?

Utgangspunktet var `fa28fe50ceb9274e7aa21c1cf87743045b725ccd`. Carbons tre commits og to oppfølgingsrettelser kan leses hver for seg.

| Commit | Endring | Praktisk betydning |
| --- | --- | --- |
| `d9d0ee0` | Skiller tidsavbrudd hos tilbyder fra byggfeil og ukjent opphav | Ordet «timeout» er utilstrekkelig som grunn til å foreslå et nytt modellkall. |
| `e4cd368` | Flytter budsjett og bekreftelser til [automatic_run.py](../src/verrun/cli_commands/automatic_run.py) | Reglene kan prøves uten en terminal. Inndata hentes fortsatt av CLI-en. |
| `4dda566` | Samler neste steg og stoppmeldinger i [next_steps.py](../src/verrun/task_views/next_steps.py) | Terminal og statusklienter kan dele forklaringer og valg. |
| `fb3e6cb` | Strammer inn [rådene om nytt forsøk](../src/verrun/task_views/stop_decisions.py) | Avbrudd teller selv om øvrige oppgavedata mangler. Motstridende opplysninger om tilbyder eller rolle avvises. To mislykkede kontroller krever plass til minst to kall. |
| `0182fc2` | Utsetter oppslag i Git til en stoppmelding faktisk vises | Status unngår et ekstra leveranseoppslag ved vanlig kjøring og avsluttede oppgaver. `views.StopFacts` er fortsatt en klasse. |

`continuation_decision` gir råd. Denne leveransen starter ingen automatiske nye forsøk. Etter avbrutt modellkall teller forsøket mot rammen. Bare eieren kan bekrefte neste kall ved en interaktiv terminal med `verrun resume <ID>`. Verken `--auto` eller en prosess uten terminal kan erstatte svaret. M6 er uendret.

## Hva målingene viser

| Fil | Før | Etter | Forskjell |
| --- | ---: | ---: | ---: |
| `main.py` | 1 921 | 1 741 | −180 |
| `views.py` | 1 095 | 895 | −200 |
| `task_views/stop_decisions.py` | 301 | 449 | +148 |
| `cli_commands/automatic_run.py` | 0 | 294 | +294 |
| `task_views/next_steps.py` | 0 | 366 | +366 |

De to inngangsfilene har 380 færre linjer. Samlet har disse fem filene 428 flere. Antallet grupper med gjensidige importer er fortsatt én ved toppnivåimport og fire når vi også teller importer inne i funksjoner. Én gruppe har vokst fra fem til seks moduler. De nye testene øker antall steder som bytter ut funksjoner i testene fra 720 til 723.

```text
views → next_steps → stop_decisions → metrics → suggest → views
```

`metrics` importerer `suggest` inne i funksjoner. [stop_decisions.py](../src/verrun/task_views/stop_decisions.py) trenger bare `exhausted` og `stop_reason` derfra. Dette er et konkret sted å bryte sirkelen.

## Hvor mange stopp kan vi fjerne?

Carbons etterprøving av 96 eldre oppgaver fant 109 registrerte stopp, hvorav 102 var overganger mellom ulike tilstander. Sju var gjentatte hendelser i samme blokkerte tilstand. Ingen av de 109 var registrert som `FAILED`. Historikken kan derfor ikke vise hvor ofte tidsavbruddene vi nettopp rettet, oppstår.

| Streng gruppering | Antall | Hvordan vi bør bruke tallet |
| --- | ---: | --- |
| Ingen endringer fra skriveren og gjenkjennelig lagret svar | 4 | Prøv maksimalt ett nytt svar i en simulering. |
| Budsjett, fordelt på 27 spørsmål om ekstrakall og 6 nådde tak | 33 | Mål hvor mange som faktisk ville fått plass under en forhåndsvalgt grense. |
| Krever eier eller bedre data | 72 | Her ligger 7 kvotestopp som kan undersøkes hvis tidspunktet for nullstilling knyttes til riktig hendelse. |
| **Totalt** | **109** | **Ingen dokumentert besparelse i kall eller tid ennå.** |

Selv om alle sju kvotestoppene kvalifiserer, er tallet 11 mulige tilfeller uten utvidet ramme. Det tidligere anslaget på 62 blander flere typer stopp og kan ikke brukes som gevinstmål. En automatisk fortsettelse kan bruke flere modellkall.

## Tre prioriterte oppgaver

### 1. Gi ett forståelig valg når budsjettet stopper arbeidet

**Arbeidsordre.** Følg ett stopp fra [call_budget.py](../src/verrun/call_budget.py) gjennom `AutomaticRun` til terminal og JSON. Gjenbruk dagens telling av brukte og reserverte kall. Vis manglende antall, årsak og minste nye total. Hold ja til et konkret ekstrakall atskilt fra det å skrive inn et høyere totaltak. Ved avslag eller endret kandidat skal ingen nye kall starte.

Eksempel på et spørsmål om ekstrakall, når de får plass under gjeldende tak

> F001 needs 2 extra calls for the final reviews. Allow both now? [y/N]
> Enter pauses here. No new calls will start.

Ved for lavt tak må eieren fortsatt velge et tall. Vis for eksempel «8 used or reserved. 2 needed. Current limit 9. Enter a new total of at least 10, or press Enter to pause.»

**Ferdig når** en kontroll med to roller enten får plass samlet eller stopper før første kall. Simuler avslag, endret kandidat, utløpt grunnlag og dobbelt gjenopptak. Mål antall ekstra kommandoer og dobbelttellinger per leveranse. Ingen grense heves automatisk.

### 2. Bryt importringen og prøv automatisk fortsettelse uten å gjøre nye kall

**Arbeidsordre.** Flytt de to rene hjelpefunksjonene for kvote og stoppårsak med tilhørende konstanter til en liten modul. Behold gamle importnavn i [metrics.py](../src/verrun/metrics.py). Kjør beslutningen på lagrede, anonymiserte fakta. Lagre foreslått handling og grunn som målinger, uten å påvirke motorens valg. Registrer manglende data som ukjent.

**Ferdig når** en ny Python-prosess kan importere `stop_decisions` uten `metrics`, og to avspillinger gir identisk resultat. Vis én test for hver av de fire kandidatene til nytt skriversvar og de sju kvotetilfellene der underlaget tillater det. Bruk syntetiske tilfeller når hendelsesdata mangler. Krev null forslag om nye kall ved M6, endret grunnlag, uklart opphav, aktiv kjøring, avslag eller utilstrekkelig ramme. Vurder aktivering separat etter måling.

### 3. Gjør samtykke og lagring tydelige i oppsettet

**Arbeidsordre.** La [onboarding.py](../src/verrun/onboarding.py) vise effekten av de validerte innstillingene før de lagres. I dag kan brukeren svare nei til abonnement og ja til «Write .verrun/verrun.local.toml?». Vis nøyaktig hva som blir lagret og hva som fortsatt er sperret.

Eksempel når Gemini er valgt uten abonnementssamtykke

> Save Gemini roles without subscription permission? [y/N]
> Gemini calls through Verrun will stay blocked until you give permission.

**Ferdig når** tester dekker første gangs oppsett, eksisterende samtykke, tilbakekall, avbrudd, kun lokal tilbyder og en smal terminal. Enter skal verken gi eller oppheve et samtykke. Et nei til lagring skal bevare originalfilen. Ved avslutning skal det være klart om prosjektet kan kjøres, og hva som gjenstår.

## Verifikasjon


Testet kode var `0182fc2323b34304d45ae77f9c2c9a9e2d03ba84`. Rapporten er lagt til etter målingen. Ingen kjøring med ekte modeller inngikk i kontrollen.

| Kontroll | Resultat |
| --- | --- |
| Fire nye regresjonstester på Carbons leveranse | Alle fire gjenskapte feil før rettelse. |
| Målrettet kjøring etter rettelse | 44 av 44 besto. |
| Parallell lokal suite på Mac | 3 547 unike tester, 0 feil og 0 hopp på 333,572 sekunder. |
| Sammenligning av JUnit-rapporter | Samtlige 3 540 test-ID-er på `4dda566` er bevart. 7 nye i integrasjonen. |
| Målrettet mutasjonsprøve | Testene oppdaget alle seks tidligere uoppdagede endringer i de to berørte modulene. Sammenligningen av feilmelding ble tilpasset den nye koden i S1_M10. |
| Godkjenningsgrunnlag | Identisk for Fast og Standard i Python-testprosjektet. Alle 65 vernede kildefiler, 47 prompter og 18 standardfiler er uendret. |
| Git | `git diff --check` er ren. Ingen konflikt i endringsloggen. |

Carbons sammenligning med `924eee2` inkluderer 27 tester fra `fa28fe5`. Én eldre test ble erstattet fordi den forventet at fritekst alene kunne utløse råd om å prøve igjen. Carbons opprinnelige mutasjonsmåling fanget 47 av 70 endringer i en begrenset testsamling. Her ble bare de seks gjenstående i `stop_decisions` og `next_steps` prøvd på nytt. Det gir ingen ny totalscore for alle de 70.

Kommando fra roten av den rene integrasjonskopien

```sh
python3 -B src/verrun/unittest_junit.py --output build/tests.xml --jobs 0 --discover tests
```

En separat prøve av oppgave 2 flyttet 53 linjer til en midlertidig modul med eksisterende navn tilgjengelige fra `metrics`. Ved import av `stop_decisions` i en ny Python-prosess gikk antall innlastede Verrun-moduler fra **43 til 15**. 37 målrettede tester besto. Prototypen ble ikke flettet, og full suite er bare kjørt på integrasjonskoden. Målingen gjelder kobling mellom moduler. Den måler ikke oppstartstid.
