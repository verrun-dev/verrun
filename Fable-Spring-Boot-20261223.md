# Verrun og én stor Spring Boot-feature (Fable, 2026-12-23)

Grunnlag: `dd2e7d5`. Bare lesing. Ingen tester, bygg eller modellkall. «Faktum» er lest i koden og kan testes.
«Hypotese» er en slutning jeg ikke har lest helt ut. Oppdraget nevnte Ultracode, men forbød ekstra agenter;
jeg har arbeidet alene.

## Kort svar

Én sammenhengende ordre-, reservasjons- og forsendelsesfeature kommer ikke gjennom som én oppgave i dag.
Filtaket på 16 er ikke den første reelle grensen. Det er tre andre:

| # | Første reelle blokkering | Når | Type |
|---|--------------------------|-----|------|
| 1 | Tester i flere moduler avvises når verifiseringen er RED | Refinering | Faktum |
| 2 | Bare én testklasse får negativ kontroll | RED | Faktum |
| 3 | Migrering krever integrasjonsbevis, og mangelen meldes først ved GREEN | Verifisering | Faktum, konsekvens delvis hypotese |

Å heve grensene løser ingen av de tre. Anbefalingen er delmål med eget bevis under én godkjent ramme.

## Scenarioet i filer

Kotlin, én Gradle-modul, pakke `fulfilment`. Kontrakten `openapi/fulfilment.yaml` finnes fra før.

| Lag | Filer | Antall |
|-----|-------|--------|
| Kontrollere | `OrderController`, `ReservationController`, `ShipmentController` | 3 |
| Tjenester | `OrderService`, `ReservationService`, `ShipmentService` | 3 |
| Samlet transaksjon | `FulfilmentService` (`@Transactional`) | 1 |
| Entiteter | `OrderEntity`, `ReservationEntity`, `ShipmentEntity` | 3 |
| Repository | tre grensesnitt | 3 |
| Idempotens | `IdempotencyKeyEntity`, `IdempotencyKeyRepository` | 2 |
| DTO-er | håndskrevet: 3 filer. Generert fra kontrakten: 0 | 3 eller 0 |
| Migrering | Flyway: `V42__fulfilment.sql`. Liquibase: ny XML pluss master | 1 eller 2 |
| **Produksjon** | | **16 til 20** |
| Tester | 3 kontroller, 3 tjeneste, rollback-IT, idempotens-IT, konkurranse-IT | 9 |

**Genererte filer.** Kode som `openapi-generator` skriver til `build/` kan aldri stå i omfanget
(`intake.py:494-496`). Er den sjekket inn, registreres den som `[[quality.derived]]`, og da nektes enhver
skriver (`intake.py:862-870`). Kontrakten selv kan bare endres når den har myndighet
`authoritative_editable` (`openapi.py:81-90`), og bare en eksisterende fil (`intake.py:528`).

## Hva som skjer i dag

### Innlesing

Faktum:
- Søket bruker de 14 første ordene i spesifikasjonen (`intake.py:301`) og gir åtte filutdrag og høyst åtte
  kontrakter (`intake.py:343`). Kontraktsoversikten er på høyst 4096 tegn (`openapi.py:28`).
- Spring-lagene er kjent av kjernen: `_EXAMPLE_ROLES`, `_ROLE_SUFFIXES` og `_ROLE_DIRECTORIES` står i
  `intake.py:184-203`, som er en voktet fil.
- Refineren svarer med én liste per filtype og én `red_suite` som er en streng (`intake.py:41-59`).

Hypotese: for tre ressurser i en stor kontrakt ser refineren en avkortet oversikt og må lese resten selv.

### Refinering, i den rekkefølgen koden sjekker

1. Hver liste har høyst 16 oppføringer (`intake.py:439-440`). Med håndskrevne DTO-er og Liquibase er
   produksjonslisten 20, og svaret avvises her. Med genererte DTO-er og Flyway er den nøyaktig 16 og slipper
   gjennom. Da legges ikke `CHANGELOG.md` til (`intake.py:462`).
2. `validate_scope` (`intake.py:488`). Migreringsfilen må ha en endelse i `source_extensions`, ellers:
   «neither a source file in a production directory» (`intake.py:531`). Init legger til ressursendelser den
   finner (`technologies/_jvm.py:40`); jeg har ikke lest hvilke.
3. Med JVM-selektor og RED må alle testfiler ligge i én modul eller toppmappe (`intake.py:561-562`). Flere
   testmapper tillates bare uten `modules` og med stiselektor (`intake.py:479-480`). I et flermodulrepo, der
   init skriver `modules = [...]` (`technologies/gradle.py:156`, `maven.py:144`), stopper derfor en feature med
   tester i `order/` og `shipping/` uansett antall filer. Dette er den første reelle blokkeringen der.

### Verifisering

Faktum:
- RED kjører én kommando med én selektor og godtar testene i den rapporten (`quality.py:632-660`). De åtte
  andre testfilene vises aldri røde før implementasjonen.
- Ligger en fil i omfanget under en registrert migreringsplassering, blir integrasjonsdekning påkrevd
  (`workflow_verification.py:321-324`, `verification_coverage.py:85-87`). Mangler oppsettet, kommer
  `CONFIGURATION_REQUIRED` først i GREEN (`workflow_verification.py:326-327`), altså etter testskriver og
  utvikler.
- Docker som ikke svarer gir `ENVIRONMENT_FAILURE` (`quality.py:653-654`).
- Kontrakten valideres bare når en kontraktfil er endret (`openapi.py:302-304`). Å implementere en uendret
  kontrakt gir ingen kontroll av at operasjonene er dekket.
- Én skriver kan levere høyst 24 endringsbiter per svar (`intake.py:878`), nye filer høyst 32 768 tegn.

Hypotese: den ubetjente, isolerte kjøringen er uten nett, så Testcontainers kan ikke hente eller starte en
database der. Rollback og konkurranse kan da bare bevises betjent, eller med en innebygd database.

### Støttes flere tester, kontraktendring og migrering i samme arbeid?

| Del | Støttet i dag | Grense |
|-----|---------------|--------|
| Flere testfiler | Ja, opptil 16 | Én RED-suite, én modul ved RED |
| Endre eksisterende testlinjer | Ja | 5 endringer, 40 linjer hver (`intake.py:34`) |
| Kontraktendring | Ja, med `authoritative_editable` | Anker pluss erstatning høyst 2048 byte (`intake.py:969`), kun eksisterende fil |
| Additiv migrering | Ja, når plasseringen er registrert | Se under |
| Alt i én oppgave | I prinsippet | Faller på punktene over |

## Flyway og Liquibase

| | Flyway | Liquibase |
|---|--------|-----------|
| Nye filer | 1 | 2 (ny endringslogg og tillegg i master), 1 med `includeAll` |
| Navn og format | Bare `V<versjon>__navn.sql` (`migrations.py:9`) | Bare XML, master må være `.xml` (`migrations.py:59-61`) |
| Rekkefølge | Ny versjon må være høyere enn alle godkjente (`migrations.py:241`) | Nye `changeSet` må komme etter de historiske |
| Historikk | Kan ikke endres eller slettes (`migrations.py:231`) | Samme, og master kan bare få tillegg på slutten |
| Tillatt innhold | SQL uten dynamiske konstruksjoner | Hviteliste av operasjoner og forhåndsbetingelser, ingen `${}`, ingen `runWith` |

Faktum: `flyway()` kaller `version()` på alle filer i plasseringen (`migrations.py:104-110`). En eksisterende
`R__views.sql` gir «Invalid Flyway versioned migration name» så snart en migrering røres. Liquibase i YAML
eller SQL-format støttes ikke.

**Utrygg migrering.** Destruktivt innhold krever risiko `deep` og eierens samtykke til nøyaktig SQL
(`workflow_verification.py:140-150`). Generatorer kan ikke skrive migreringer (`workflow_verification.py:408`).

Faktum med hypotese om konsekvens: kontrollen går bare over `[[quality.migrations]]`
(`migrations.py:219`). En migreringsmappe som ikke er registrert, men har `.sql` som kildeendelse, behandles
som vanlig produksjonsfil: ingen statisk kontroll og intet krav om integrasjonsbevis. Kjernen kjenner
allerede igjen slike stier (`intake.py:214-217`) uten å bruke det til vern.

## Bevis for transaksjon, rollback og kontrakt

Anbefaling, alt som vanlige tester og sjekker prosjektet eier:

| Egenskap | Test | Bevis i Verrun |
|----------|------|----------------|
| Rollback | IT som lar forsendelsen feile og krever null rader i ordre og reservasjon | RED-suiten, så den vises rød først |
| Idempotens | Samme nøkkel to ganger gir én ordre; unik indeks i migreringen | Integrasjonsrapport |
| Konkurranse | To tråder om siste enhet, nøyaktig én lykkes | Integrasjonsrapport |
| Kontraktsdekning | Kontrollerne implementerer genererte grensesnitt (`interfaceOnly`) | Kompilatoren i GREEN |

Kontraktsdekning via genererte grensesnitt krever ingen motorendring. Det er billigere og sterkere enn en ny
motorkontroll.

## Refaktorering: fra ett ønske til én verifisert leveranse

```
ønske ─► refinering ─► ramme (godkjennes én gang: alle filer, delmål, migrering, kontrakt)
                          │
        D1 persistens ──► D2 tjenester og transaksjon ──► D3 web og kontrakt
        egen RED/GREEN     baseline = D1 verifisert        baseline = D2 verifisert
                          │
                 integrert GREEN på toppen ─► én review ─► én sluttgodkjenning ─► én gren
```

| Lag | Innhold | Hashet i godkjenningen |
|-----|---------|------------------------|
| Teknologi-plugin | Lagmønstre for Spring, forslag til delmålsrekkefølge, sammenslåing av selektorer (`--tests A --tests B`, `-Dtest=A,B`), rapportmønstre | Nei. Bare forslag og kommandoform |
| Felles kjerne | Omfang, tak, RED/GREEN, inventar, migreringsregler, kontraktmyndighet, binding | Ja |
| Eksplisitt godkjent | Rammen med alle filer, kontraktendring, destruktiv SQL, sluttleveranse | Eierens handling |

**Trinn.**
1. Tidlige stopp uten modellkall (commit 1).
2. Negativ kontroll for alle nye testfiler (commit 2).
3. Flere moduler når RED-filen entydig gir modulen (commit 3).
4. Delmål: refineren foreslår rekkefølge, rammen godkjennes samlet. Hvert delmål har egne filer (høyst 16),
   egen RED og eget GREEN-bevis.
5. Bevisgjenbruk: GREEN-inventaret fra delmål N lagres som baseline-inventar for N+1 når treets fingeravtrykk,
   policy, opsjoner og kjøremiljø er like. Nøkkelen finnes allerede (`baseline_cache.py:39-42`).
6. Spring-rollene flyttes fra `intake.py` til teknologimodulen som utrygge forslag.

**Binding ved brudd.** Hvert delmål lagrer forgjengerens kandidathash, policyhash og sin del av rammen. Ved
gjenopptak sammenlignes alle tre. Avvik sender bare det delmålet og de etterfølgende tilbake; ferdige delmål
står. En rettelse i et tidligere delmål er lov innenfor rammen, men ugyldiggjør bevisene etter det.

**Mot å bare heve grensene.**

| | Heve 16 til 32 | Delmål |
|---|----------------|--------|
| Modulregelen | Uendret | Løst per delmål |
| Negativ kontroll | Fortsatt én suite | Én per delmål |
| Korreksjon | Hele kandidaten bygges og vurderes på nytt | Bare gjeldende delmål |
| Skriversvar | 24 biter for 20 filer | Lite per kall |
| Review | Én stor diff | Samme integrerte diff til slutt, med delbevis |
| Kostnad | Én linje | Reell utvikling |

Å heve taket er riktig som nødgrep for 17 til 20 filer i én modul. Det hjelper ikke på de tre blokkeringene.

**Terminalblokk (mål).**

```
F042 · Ordre, reservasjon og forsendelse · standard
  D1 persistens      ✓ verifisert   7 filer   RED 4/4   GREEN 212 tester    6 m
  D2 transaksjon     ▶ GREEN        6 filer   RED 9/9   bygger …            3 m
  D3 web og kontrakt · venter       5 filer
  Nå      D2 · integrasjonstester mot ny baseline (gjenbrukt inventar fra D1)
  Igjen   D3, integrert GREEN, sluttreview
  Tid     9 m brukt · ca. 14 m igjen        Kall 7 av 18
  Godkjent  ramme ✓ · migrering additiv ✓ · kontrakt uendret   Venter  sluttgodkjenning
```

## Tre små commits

**1. Stopp tidlig på migreringsoppsett.**
- Akseptanse: et omfang med migrering uten integrasjonsoppsett stopper ved omfangsgodkjenning med
  `CONFIGURATION_REQUIRED` og null skriverkall. En sti i en konvensjonell migreringsmappe uten dekkende
  `[[quality.migrations]]` avvises med hvilken innstilling som mangler.
- Negative tester: oppgave uten migrering påvirkes ikke; registrert plassering med integrasjonsrapporter går
  videre; `db/migration` i en testmappe utløser ikke avvisningen.
- Godkjenning: ja for avvisningen (`intake.py`), nei for den tidlige kontrollen.

**2. RED for alle nye testfiler.**
- Akseptanse: hver ny, godkjent testfil må ha minst én feilende test før implementasjon. Selektorene slås
  sammen i én kommando der teknologien oppgir formen, ellers kjøres de etter tur. Navnet hentes med
  `declared_suite_name` (`intake.py`, ny i `8ecc9d1`).
- Negative tester: en ny testfil som består før implementasjon stopper RED og navngis; eksisterende testfiler
  kreves ikke røde; en teknologi uten sammenslåing gir samme dom.
- Godkjenning: ja (`quality.py`).

**3. Tester i flere moduler ved RED.**
- Akseptanse: testfiler i to konfigurerte moduler godtas når RED-filene entydig gir modul per selektor.
- Negative tester: testfil utenfor `modules` avvises fortsatt (`intake.py:541`); en selektor som treffer to
  filer avvises; preserve er uendret.
- Forutsetning (hypotese): `{module}` kan utledes per RED-fil. Les `red_command` før arbeidet starter.
- Godkjenning: ja (`intake.py`).

## Frarådes

- **Heve filtaket som eneste tiltak.** Se tabellen over.
- **Én godkjenning per delmål i automatisk modus.** Det tredobler de manuelle stoppene. Rammen godkjennes
  én gang.
- **Ny motorkontroll av kontraktsdekning.** Genererte grensesnitt og kompilatoren gjør det allerede.
- **Plugin som bestemmer hva som er miljøfeil eller trygg SQL.** Teknologimodulene er ikke hashet.
- **Å gi den isolerte kjøringen nett eller Docker** for å få Testcontainers til å virke.

## Forsøk på å motbevise forslagene

| Forslag | Innvending | Står det? |
|---------|-----------|-----------|
| Delmål | Kan bygges av dagens oppgaver med avhengigheter og `run-all` (`main.py:1672-1683`) uten nytt begrep | Delvis. Jeg har ikke lest om neste oppgaves baseline inneholder forgjengerens commit. Gjør den ikke det, kreves manuell fletting mellom hver. Avklar før trinn 4. |
| Delmål | D3 avdekker feil i D1, og alt etterpå må bevises på nytt | Ja, det er kostnaden. Den er likevel lavere enn i dag, der alt alltid bevises på nytt. |
| RED for alle testfiler | Flere trege JVM-bygg | Bare uten sammenslåing. Mål tid per RED før og etter. |
| Tidlig integrasjonskontroll | Stopper eiere som ville sette opp senere | Samme stopp, bare før kallene er brukt. |
| Bevisgjenbruk mellom delmål | Kandidatens GREEN kan mangle sjekker baseline krever | Reell. Gjenbruk bare ved lik sjekkliste; ellers full kjøring. |

Ikke verifisert: `red_command`, `run-all` sin baseline, hva init legger i `source_extensions`, og all atferd
under kjøring.

FABLE SPRING FERDIG
