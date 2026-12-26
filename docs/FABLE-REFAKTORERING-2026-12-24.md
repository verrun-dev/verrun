# Fable 5.2 High – refaktorering med Verrun og teknologiprøver

Du er utvikler i en Verrun-oppgave. Les AGENTS.md og følg det godkjente omfanget. La den installerte motoren eie filendringene, bygg, godkjenninger og commit. Bruk en egen kopi av revisjonen som inneholder grep 1 og 2 i [veikartet](VEIKART-2026-12-24.md). Avklar hvem som kjører oppgaven før oppstart. Bruk en pågående oppgave fremfor å starte en kopi.

## Bestilling til Verrun

Bruk typen `refactor` og denne teksten ved registrering. Den skal inngå i spesifikasjonen som Fable får fra motoren.

> Extract saved log handling without changing behaviour. Use Standard, risk security, verification preserve. The independent test writer must add tests/test_log_safety_preserve.py as the sole test_file with red_suite test_log_safety_preserve. Add adversarial characterization tests using existing workflow exports and synthetic data, passing against the original and candidate (nested escaping, masking failure and safe file handling). No edits to existing tests. For production only edit src/verrun/workflow.py and create src/verrun/log_safety.py. Move the contiguous log helpers/constants LOG_DEPTH through clean_native_log out of workflow, keeping all existing workflow imports and runtime patch points functional. Keep thin workflow wrappers where needed: tests patch workflow.log_text for saved_log, workflow.saved_log and workflow.atomic_write for clean_native_log. Also preserve runtime workflow.redact_saved in saved_log and redact_history, and workflow.read_regular in clean_native_log. Pass these five dependencies at call time. Test patched redactor and reader refusal. Preserve public names and signatures, no requirement to patch private implementation details beyond these five dependencies. Keep the plan concise. No reverse import. Keep regexes, escaping, byte output, failure withholding, regular-file checks, interruption cleanup and history behaviour identical. See tests/test_log_redaction.py and tests/test_log_gaps.py as read-only evidence. No changes to policy, prompts, CLI or settings. Internal move only.

## Kontroller for den som kjører oppgaven

1. Bekreft at kontrolleren ligger utenfor målkopien. Bruk Fable 5.2 High som utvikler og en annen leverandør til uavhengig sluttvurdering. Behold alle budsjetter, tillatelser og omfangskontroller.
2. Sammenlign test-ID-er med baselinen for denne oppgaven. Sjekk spesielt nestet JSON, linjeskift, avbrudd, symlenker og maskeringsfeil med syntetiske data. Ingen rå logger skal lagres ved feil. Kontroller at eksisterende importnavn og erstatninger i testene fortsatt virker.
3. Bruk motorens parallelle GREEN når den dekker samme kode. Ellers kjør fra repoets rot på Mac med `python3 -B src/verrun/unittest_junit.py --output build/tests.xml --jobs 0 --discover tests`. Krev minst én test og null feil, feiltilstander og hopp. Kontroller `git diff --check`.
4. La den som har ansvar for teknologiprøver kjøre kandidatens `verrun check` fra to separate, rene pilotkopier med Java 21. Bruk Kotlin/Spring Boot med Maven og Java med Gradle. Sammenlign med samme pilotrevisjoner før uttrekket. Noter rapportgrupper, testantall, hopp, endrede kildefiler og etterlatte prosesser. Bruk ingen modellkall i disse byggprøvene.
5. Sammenlign også de 39 akseptansebeslutningene før og etter uttrekket. Rapporter både avvik fra historisk fasit og endringer fra aktuell baseline. Oppgi commit, faktisk rollefordeling, antall kall, stopp og eventuell manuell hjelp. Lever lokalt og la eieren beslutte publisering.

## Kjøringsrapport 24. desember 2026

**Oppdatert kl. 20.28.** Alle tre grepene er nå på lokal og ekstern `main` ved `17a82e5`. Den installerte motoren bruker samme revisjon. Tabellen og kjøringsloggen nedenfor beskriver situasjonen før innfletting.

Den andre Astra-chatten bekreftet at grep 1–3 var reservert til denne kjøringen. Utgangspunktet var `f96f91f`. Arbeidet ble gjort i egne kopier. Ingen push eller endring av den installerte motoren.

| Grep | Lokal revisjon | Hva kan tas i bruk |
| --- | --- | --- |
| Eiergodkjenning | `ab9335e` på main | Kombinasjonen redigerbar autoritativ OpenAPI-kontrakt og registrert migrering krever eier også ved få filer. Også additive endringer omfattes fordi innholdet er ukjent på dette tidspunktet. Uregistrerte mapper dekkes ikke av den nye regelen. Den gamle størrelsesgrensen og kontrollen av destruktiv SQL består. Endringen i beskyttede `rules.py` betyr ny godkjenning av åpne oppgaver ved senere installasjon. |
| Stopp og videre arbeid | `ebd8b9c` og `978077a` på main | Terminal, JSON og IDE bruker felles status med versjon, årsak og neste handling. Ved en ekstra runde i interaktiv automatisk kjøring kan eieren angi ny totalgrense eller trykke Enter for pause. Andre budsjettstopp kan fortsatt kreve en ny kommando. Effekt på faktisk fullføringsgrad er ikke målt. |
| Logguttrekk | `5b8d5b2` på `codex/veikart-logg` | Separat, lokalt testet forslag. Den installerte motoren har ikke fullført oppgaven. Hold grenen utenfor main frem til denne forskjellen er avklart. |

### Hvordan forslaget ble til

Første forsøk stoppet da sikkerhetsarbeidet manglet uavhengige tester. Neste forsøk ble avbrutt fordi en IDE-test på grunnlaget måtte rettes. Planvurderingene avdekket også to manglende krav til utskiftbare funksjoner. Forsøkene startet henholdsvis ett og fem modellkall.

På `978077a` kjørte installert Verrun 0.3.2 fra `f96f91f` oppgave F001 med Standard, security og preserve. Seks modellkall gikk til presisering, plan, tre uavhengige planvurderinger og testskriving. Fable 5.2 High laget planen. Astra vurderte arkitektur og sikkerhet, Gemini vurderte teststrategien og skrev 16 tester. Alle tre godkjente planen. Den isolerte kontrollen av originalen nådde tidsgrensen på 1 800 sekunder. I sandkassen ga `os.cpu_count()` ingen verdi, så `--jobs 0` falt tilbake til én arbeider per kjøring. En separat prøve avdekket også nektet tilgang til midlertidige arbeidsmapper.

En egen kjøring brukte installert Verruns `Providers.invoke` og `apply_edit_contract` uten å endre F001. Fable 5.2 High leverte produksjonsendringene i `3f424e1`. To separate statiske Astra-vurderinger godkjente forslaget med merknader til testene. Disse tre kallene ligger utenfor F001. Jeg rettet bare den nye testfilen i `5b8d5b2` for å unngå utskrift av syntetiske hemmeligheter og avhengighet av åpen standardinngang. Produksjonskoden er identisk med Fables forslag. Kontroll av Python-syntaksen viste uendrede funksjonskropper og konstanter i de 24 flyttede definisjonene. Tre omslagsfunksjoner sender inn avhengigheter ved kall. En overflødig fullkjøring på det første utkastet ble avbrutt etter feil ved inspeksjon av en prosessgruppe under høy belastning.

### Etterprøving

| Parallell kjøring | Bestått | Feil / hopp |
| --- | ---: | ---: |
| Før grepene, lagret rapport for `f96f91f` | 2 965 | 0 / 0 |
| Grep 1 og 2, `978077a` | 2 970 | 0 / 0 |
| `978077a` med endelig karakteriseringstest | 2 986 | 0 / 0 |
| Grep 3, `5b8d5b2` | 2 986 | 0 / 0 |

Ingen tap av test-ID-er. Sammenligning med antall forekomster av `origin`, `classname` og `name` ga nøyaktig samme resultat i de to siste kjøringene. De 16 testene besto også på begge versjoner med lukket standardinngang. Promptfiler og golden-filer er uendret. `git diff --check` er ren.

Alle 39 akseptansebeslutninger var like på `978077a` og `5b8d5b2`. Den frosne fasiten ga 37 av 39 treff på begge. G4-02 krever nå eier som forventet. G4-01 stopper ved den nye eiergrensen. G4-04 forutsetter at denne grensen ikke finnes og ender i en påstandsfeil i testdriveren. En separat simulering på `ebd8b9c` med eiergodkjenning lot G4-01 fullføre og stoppet G4-04 på kravet om godkjent deep-oppgave. Behold den frosne fasiten og legg til egne scenarier med det nye eiersteget.

| Teknologiprøve med Java 21 | Før og etter | Rapporter per kjøring |
| --- | --- | --- |
| Java, Gradle, `verrun-gradle-demo` på `3db61df` | 18 bestått | 1 Gradle-rapport |
| Kotlin, Spring Boot, Maven, `hello-spring-15-filer` på `77e0c4c` | 12 bestått | 3 Surefire-rapporter |

Begge brukte `verrun check` på rene kopier uten modellkall, feil, hopp eller kildeendringer. Ingen gjenværende Gradle- eller Maven-arbeidere ble observert ved kontroll. Prøvene måler bygg og rapportlesing. De dokumenterer ikke nyutvikling i disse teknologiene.

Lokale rapporter, akseptansesammenligning og endringsforslag ligger i `build/veikart-978077a/`. Se også `git diff 978077a..codex/veikart-logg`.

### Avsluttet oppfølging av F001

F001 står fortsatt stoppet på teststeget i den midlertidige kopien av `978077a`. Da eierens samtykke til bygg og inntil 18 kall kom, var `5b8d5b2` allerede med i `main`, med 25 senere commits. Loggmodulen og den nye testfilen er uendret siden `5b8d5b2`. Den installerte loggmodulen er byteidentisk med filen på `main`. Jeg lot kontrollpunktet stå og brukte ingen nye modellkall. En ny implementasjon på det gamle grunnlaget ville ikke verifisert koden som nå er installert. En fullstendig automatisk gjennomføring av `preserve` gjenstår å demonstrere på en ny oppgave.
