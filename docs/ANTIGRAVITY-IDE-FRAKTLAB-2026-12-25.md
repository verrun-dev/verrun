# Fraktlab · bevis at refaktorering bevarer oppførsel med Verrun

Du er teknisk leder og uavhengig tester i et Kotlin/Spring Boot-prosjekt på min Mac. Gjennomfør hele forsøket fra et syntetisk eksisterende system med duplisert logikk til en verifisert lokal oppgavecommit. Vis både at strukturen ble enklere og at alle kontrakter ble bevart.

Arbeid selvstendig i en egen interaktiv terminal på Mac-en. En annen pilot kjører parallelt. Begrens all skriving til ditt eget prosjekt og egne private midlertidige mapper. Ikke endre motoren, andre repoer, global Git-konfigurasjon, shellprofiler eller innlogginger. Ikke installer en ny motor midt i forsøket.

## Kontroller motoren og arbeidsområdet

Kjør dette i samme terminal som resten av forsøket. Bruk verdien av V som absolutt kommandosti gjennom hele oppgaven. Kontroller resultatene før du fortsetter.

```sh
export JAVA_HOME="$HOME/.sdkman/candidates/java/21.0.7-tem"
export PATH="$HOME/.local/bin:$JAVA_HOME/bin:$HOME/.sdkman/candidates/maven/current/bin:/opt/homebrew/bin:$PATH"
V="$(python3 -B -c 'from pathlib import Path; print((Path.home()/".local/bin/verrun").resolve(strict=True))')"
command -v verrun
"$V" --version
echo "$V"
git -C "$HOME/git/verrun" ls-remote --exit-code origin refs/heads/main
mvn -v
java -version
```

Da oppdraget ble skrevet, var nyeste main 03220563fd45fdf9f4ad203b03650d8a744f9ec4, installert som venv-03220563fd45, versjon 0.3.2. Bekreft at installasjonens commit samsvarer med siste main ved oppstart. Versjonsnummeret alene er utilstrekkelig. Ved en nyere matchende installasjon bruker du den og kontrollerer hjelpetekstene. Ved avvik kan du forberede forsøket, men meld begge verdiene før modellkjøring. Ved parallell oppgradering behold samme binærfil gjennom den påbegynte oppgaven.

Bruk bare ~/git/piloter/fraktlab som prosjekt. Opprett mappen og et selvstendig Git-repo med git init -b main hvis den er tom og ikke ligger i et annet repo. Kontroller pwd -P, git rev-parse --show-toplevel og git rev-parse --path-format=absolute --git-common-dir. Ingen delte worktrees. Gjenoppta bare en identifisert tidligere kjøring av akkurat denne piloten. La annet eksisterende innhold være urørt.

Kjør "$V" init interaktivt. Bekreft først at Maven faktisk kjører på JDK 21. Velg Spring Boot service with Maven and Kotlin, navn Shipment, ingen ekstern HTTP-tjeneste, H2-testprofil og ingen PostgreSQL-container. Utsett det generelle tilbyderoppsettet, kjør "$V" setup --provider gemini i prosjektet og kontroller "$V" models. Bruk Gemini-abonnementet gjennom agy. Ikke anta at modellen i IDE-en er den samme som i Verrun. Vis meg faktiske valg. Ingen andre tilbydere, betalte API-er eller kopierte samtykker. La meg selv svare på spørsmål om konto, tilgang og bygg. Hvis terminalen mangler TTY, gi meg den eksakte kommandoen i prosjektets interaktive terminal og fortsett etter svaret.

Opprett en privat resultatmappe med mktemp -d utenfor repoet, oppgi stien og behold den til slutt. Der ligger SPEC.md, uavhengige kontroller og rapporten. Bruk syntetiske data. Sjekk at personlige innstillinger og kjøredata ignoreres av Git. Legg bare til gjennomgåtte prosjektfiler i grunnlagscommiten. Dersom .gitignore er globalt ignorert, kontroller den med git check-ignore -v og inkluder kun den konkrete prosjektfilen eksplisitt.

## Bygg og frys et lite eksisterende system

Lag følgende syntetiske grunnlag selv i det nye starterprosjektet før Verrun-refaktoreringen. Merk det i rapporten som manuelt oppsett. Behold starterens eksisterende tjeneste og tester. Bruk Kotlin, Spring MVC, MockMvc, H2-testprofil og JUnit 5. Ingen ekstern tjeneste, fast port eller ny avhengighet. Kjør kun ett Maven-bygg om gangen i dette prosjektet.

Bygg to små, fungerende API-er med hver sin tjenesteklasse CheckoutService og ReturnService. De skal ha hver sin eksisterende beregning av samme fraktpris. La den ene regne med heltall og den andre med BigDecimal. De må ha identisk resultat. Hold dem separate i grunnlaget. Felles endepunkt for feilhåndtering er greit. Unngå å bygge den delte fraktregelen på forhånd.

- POST /pilot/checkout mottar JSON med weightGrams som heltall, zone som tekst og express som boolsk verdi. Svar 200 med kun feeOre.
- POST /pilot/return mottar samme data og ikke-negativ paidOre som Long. Svar 200 med feeOre og refundOre = min(paidOre, feeOre).
- Gyldig vekt er 1–30000 gram. Sone er eksakt SOR eller NORD. De første 1000 gram koster 7990 øre. Legg til 1249 øre per påbegynt 500 gram over 1000. NORD gir 3500 øre ekstra. Ekspress legger til 25 prosent etter sonetillegget. Avrund sluttsummen én gang til hele øre med HALF_UP.
- For ellers velformede forespørsler returneres HTTP 400 med ett JSON-felt code. Ved flere ugyldige verdier gjelder rekkefølgen WEIGHT, ZONE, PAID. Kontroller vekten før heltallsaritmetikk. Registrer opprinnelig respons også ved malformed JSON og manglende felt, uten å oppfinne en ny kontrakt for disse.
- Etabler vanlige *Test.kt-klasser med konkrete @Test-metoder for begge kallere og HTTP-kontraktene. Start med grenser, flere samtidige valideringsfeil, konflikt mellom betalt beløp og frakt og ekte øreavrunding. Kontroller bl.a. 1000/SOR/ekspress = 9988, 1001/SOR/normal = 9239, 1501/NORD/ekspress = 17485 og 30000/NORD/ekspress = 104915. Ved siste tilfelle og paidOre=12000 blir refusjonen 12000.
- Bekreft at begge implementasjoner stemmer overens før du fryser grunnlaget. Kjør mvn -B -ntp clean verify, dokumenter test-ID-er og commit den grønne originalen. Når den er fryst, er det forbudt å rette den for å få kandidaten til å se bedre ut.

## Gi oppdraget til Verrun

Etter grunnlagscommiten skal arbeidskopien være ren. Registrer SHA og kjør "$V" check --json på den commiten. Krev reelle tester, ingen feil og ingen hopp. Stopp ved miljøfeil og rett oppsettet før et modellkall. Etter dette eier Verrun alle endringer i oppgavens kode og tester. Du er bestiller og uavhengig kontrollør.

Skriv kun den faglige bestillingen nedenfor med alle akseptansekriterier til SPEC.md. Ikke legg styringsinstruksene til IDE-en inn i spesifikasjonen. Bruk en kort, unik tittel på første linje. Sett RESULTAT til resultatmappen og ID til den faktiske registrerte ID-en. Ikke opprett duplikat ved gjenopptak.

```sh
"$V" intake "$RESULTAT/SPEC.md" --kind refactor
"$V" refine "$ID" --pipeline standard --check
"$V" show "$ID" --json
```

Les spesifikasjonen før du fortsetter. Krev Standard, verification = "preserve", riktig skriveomfang og ingen erstatning av eksisterende testlinjer. Ved feil rute må dette avklares før godkjenning. Ikke manipuler lagret tilstand. Ved riktig rute og mitt byggsamtykke bruker du

```sh
"$V" resume "$ID" --auto --max-calls 26
```

26 er et foreslått samlet tak for denne oppgaven, inkludert tidligere kall. Ikke øk taket uten at jeg velger det. Ingen automatiserte ja-svar. Ved stopp les "$V" status "$ID" --json og forklar årsak, hva som er lagret og neste tillatte kommando. Fortsett på samme ID. Ikke bruk --retry-agent blindt. Hvis kvoten er brukt opp, rapporter kontrollpunktet. Ikke start et nytt prosjekt eller en ny modellkjøring som omgår stoppen.

## Faglig bestilling til Verrun

Trekk ut én felles fraktberegning for kassen og returbehandlingen uten at observerbar oppførsel endres.

1. Bruk Standard og verification preserve. Kartlegg de to faktiske kallkjedene fra HTTP via CheckoutService og ReturnService. La begge tjenestene kalle én liten deterministisk Kotlin-komponent som eier beregning, vektsjekk og sonevalidering. Komponenten skal fungere uten Spring, database, HTTP, systemtid eller muterbar delt tilstand. Ingen dupliserte prisregler skal bli igjen. Returgrensen og kontrollen av paidOre forblir i returflyten.
2. Behold offentlige signaturer, JSON-felter og typer, valideringsrekkefølge, feilkoder, HTTP-status, avrunding og samtlige eksisterende tester. Ingen endringer i konfigurasjon, skjema, avhengigheter, kontrollere eller malprosjektets øvrige funksjoner. Begrens produksjonsendringen til de to tjenestene og den nye komponenten.
3. Legg til atferdstester i én ny *Test.kt-fil mot eksisterende innganger. De må være kjørbare på originalen før implementasjonen. Ikke la nye tester referere til komponenten som ennå ikke finnes. Prøv en halv øregrense, 1499/1500/1501 gram i begge soner og sammensatte feil. Velg en karakteriseringstest som kan bevises kjørt på originalen og på kandidaten. Ikke endre eksisterende testlinjer.
4. Bevar de faktiske reglene for de første 1000 gram, hvert påbegynt halvkilo, sonetillegg før ekspress, sluttavrunding HALF_UP og refusjonstaket. Kontroller feilenes prioritet WEIGHT før ZONE før PAID. Ved motstrid med eksisterende observerbar oppførsel skal du rapportere differansen før du fortsetter. Ikke bland funksjonsretting og flytting.

## Uavhengig prøve i IDE-en

Kjør ett separat, likt måleprogram på originalen og kandidaten i to rene kopier, uten å legge det inn på oppgavegrenen. Bruk offentlig tjenestegrensesnitt for alle vekter fra 1 til 30000, begge soner og begge ekspressverdier. Det gir 120 000 kombinasjoner per kaller. Prøv retur med betalt beløp 0, ett øre under, likt og ett øre over gebyret. Sammenlign både original og kandidat med en uavhengig fasit. Kjør tabellen i én JVM per utgave, ikke hundretusener av Maven- eller HTTP-kall.

Bruk i tillegg MockMvc på begge endepunkter ved vektgrenser og feil. Kontroller status, innholdstype, feltsett, talltyper, verdier og feilkoder. Bevar også observerbar respons ved ugyldig JSON. Dokumenter eventuelle variable felt før sammenligning. Sjekk separat at starterens registrering, oppslag og duplikatkontroll fremdeles passerer. H2 beviser bare den testede H2-oppførselen.

Kjør ordinært mvn -B -ntp clean verify på rene kopier uten målekode. Les faktiske Surefire-rapporter for begge SHA-er. Sammenlign alle test-ID-er med forekomster og vis at nye karakteriseringstester også bestod mot originalen. Undersøk om begge kallere faktisk bruker den nye koden. Prøv tre midlertidige feil hver for seg i separate kopier. Endre grensen ved 1500 gram, beregn ekspress før sonetillegget og fjern refusjonstaket. Hvilke tester oppdager feilene? Rene byggefeil teller ikke. La oppgavegrenen være uendret.

## Dokumenter resultatet

Kjør "$V" report "$ID" --json og "$V" diff "$ID". Finn den lokale grenen verrun/$ID. Bekreft riktig forelder, kjør git diff --check mellom grunnlaget og oppgavecommiten og sjekk at opprinnelig HEAD og indeks står urørt. Hvis det finnes en commit, kjør også "$V" report "$ID" --compare-commit med faktisk SHA. Bruk rene, separate kopier av eksakte commits til etterprøvingen. Et grønt check i den uendrede hovedkopien gjelder fremdeles grunnlaget.

Skriv FRAKTLAB.md i resultatmappen. Oppgi rotsti, ID, motorsti og SHA, begge prosjekt-SHA-er, modellvalg, start og slutt i UTC, kall, gjenbruk, korrigeringer, eierinngrep og eventuelt manuelt arbeid. Merk ukjente tall. Vis krav → test-ID → observert utfall → bevisfil. Sammenlign test-ID-er med antall forekomster, ikke bare totalsummen. Skill motorens resultat fra din uavhengige dom. Oppgi én konkret svakhet ved Verrun hvis du fant en, med en minimal reproduksjon. Avslutt med en kort konklusjon, rapportsti og eventuell neste kommando. Ingen push eller fletting til main.
