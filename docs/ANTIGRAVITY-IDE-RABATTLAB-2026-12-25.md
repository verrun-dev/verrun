# Rabattlab · bevis ny funksjonalitet med Verrun

Du er teknisk leder og uavhengig tester for en Python-pilot på min Mac. Gjennomfør hele forsøket fra tomt repo til verifisert lokal oppgavecommit. Målet er en korrekt pris ned til siste øre, også når en naiv implementasjon består alle enkle eksempler.

Arbeid selvstendig i en egen interaktiv terminal på Mac-en. En annen pilot kjører parallelt. Begrens all skriving til ditt eget prosjekt og egne private midlertidige mapper. Ikke endre motoren, andre repoer, global Git-konfigurasjon, shellprofiler eller innlogginger. Ikke installer en ny motor midt i forsøket.

## Kontroller motoren og arbeidsområdet

Kjør dette i samme terminal som resten av forsøket. Bruk verdien av V som absolutt kommandosti gjennom hele oppgaven. Kontroller resultatene før du fortsetter.

```sh
export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"
V="$(python3 -B -c 'from pathlib import Path; print((Path.home()/".local/bin/verrun").resolve(strict=True))')"
command -v verrun
"$V" --version
echo "$V"
git -C "$HOME/git/verrun" ls-remote --exit-code origin refs/heads/main
python3 --version
```

Da oppdraget ble skrevet, var nyeste main 03220563fd45fdf9f4ad203b03650d8a744f9ec4, installert som venv-03220563fd45, versjon 0.3.2. Bekreft at installasjonens commit samsvarer med siste main ved oppstart. Versjonsnummeret alene er utilstrekkelig. Ved en nyere matchende installasjon bruker du den og kontrollerer hjelpetekstene. Ved avvik kan du forberede forsøket, men meld begge verdiene før modellkjøring. Ved parallell oppgradering behold samme binærfil gjennom den påbegynte oppgaven.

Bruk bare ~/git/piloter/rabattlab som prosjekt. Opprett mappen og et selvstendig Git-repo med git init -b main hvis den er tom og ikke ligger i et annet repo. Kontroller pwd -P, git rev-parse --show-toplevel og git rev-parse --path-format=absolute --git-common-dir. Ingen delte worktrees. Gjenoppta bare en identifisert tidligere kjøring av akkurat denne piloten. La annet eksisterende innhold være urørt.

Kjør "$V" init interaktivt. Velg Python with unittest og kontroller Python 3.11 eller nyere. Utsett det generelle tilbyderoppsettet, kjør "$V" setup --provider gemini i prosjektet og kontroller "$V" models. Bruk Gemini-abonnementet gjennom agy. Ikke anta at modellen i IDE-en er den samme som i Verrun. Vis meg faktiske valg. Ingen andre tilbydere, betalte API-er eller kopierte samtykker. La meg selv svare på spørsmål om konto, tilgang og bygg. Hvis terminalen mangler TTY, gi meg den eksakte kommandoen i prosjektets interaktive terminal og fortsett etter svaret.

Opprett en privat resultatmappe med mktemp -d utenfor repoet, oppgi stien og behold den til slutt. Der ligger SPEC.md, uavhengige kontroller og rapporten. Bruk syntetiske data. Sjekk at personlige innstillinger og kjøredata ignoreres av Git. Legg bare til gjennomgåtte prosjektfiler i grunnlagscommiten. Dersom .gitignore er globalt ignorert, kontroller den med git check-ignore -v og inkluder kun den konkrete prosjektfilen eksplisitt.

## Frys et kjørbart utgangspunkt

Behold starterens eksempel og alle tester. Lag bare kontrakten src/pricing.py med funksjonen quote(lines, coupon_ore=0) som foreløpig returnerer {}. Dette er en bevisst uferdig testmodell som lar en ekte forventning feile uten importfeil. Ikke legg inn beregningslogikk eller svar på eksemplene. Kontroller at startprosjektet er grønt og commit dette grunnlaget.

## Gi oppdraget til Verrun

Etter grunnlagscommiten skal arbeidskopien være ren. Registrer SHA og kjør "$V" check --json på den commiten. Krev reelle tester, ingen feil og ingen hopp. Stopp ved miljøfeil og rett oppsettet før et modellkall. Etter dette eier Verrun alle endringer i oppgavens kode og tester. Du er bestiller og uavhengig kontrollør.

Skriv kun den faglige bestillingen nedenfor med alle akseptansekriterier til SPEC.md. Ikke legg styringsinstruksene til IDE-en inn i spesifikasjonen. Bruk en kort, unik tittel på første linje. Sett RESULTAT til resultatmappen og ID til den faktiske registrerte ID-en. Ikke opprett duplikat ved gjenopptak.

```sh
"$V" intake "$RESULTAT/SPEC.md" --kind feature
"$V" refine "$ID" --pipeline standard --check
"$V" show "$ID" --json
```

Les spesifikasjonen før du fortsetter. Krev Standard, verification = "red", riktig skriveomfang og ingen erstatning av eksisterende testlinjer. Ved feil rute må dette avklares før godkjenning. Ikke manipuler lagret tilstand. Ved riktig rute og mitt byggsamtykke bruker du

```sh
"$V" resume "$ID" --auto --max-calls 26
```

26 er et foreslått samlet tak for denne oppgaven, inkludert tidligere kall. Ikke øk taket uten at jeg velger det. Ingen automatiserte ja-svar. Ved stopp les "$V" status "$ID" --json og forklar årsak, hva som er lagret og neste tillatte kommando. Fortsett på samme ID. Ikke bruk --retry-agent blindt. Hvis kvoten er brukt opp, rapporter kontrollpunktet. Ikke start et nytt prosjekt eller en ny modellkjøring som omgår stoppen.

## Faglig bestilling til Verrun

Prissett en handlekurv med trinnvis rabatt og rettferdig kupongfordeling.

1. Implementer pricing.quote(lines, coupon_ore=0) i Python 3.11+ med standardbiblioteket. lines er en ikke-tom liste av tupler (sku, antall, enhetspris_ore). SKU matcher hele [A-Z][A-Z0-9]{0,15}. Krev positive heltall for antall og pris og ikke-negativ heltallskupong. Avvis bool, float, ugyldige SKU-er, feil form og motstridende priser for samme SKU med ValueError. Ikke endre inndata.
2. Slå sammen identiske SKU-er før rabatt. De tre første enhetene har full pris, enhet 4–9 får 5 prosent og fra og med enhet 10 får de neste 15 prosent. Rabatten gjelder bare enhetene i sitt trinn. Summer eksakt rabatt per SKU, avrund rabattbeløpet én gang til nærmeste øre med halve øre opp, og trekk det fra brutto. Ingen flyttall. Regn per SKU, aldri per enkelt enhet i produksjon.
3. Begrens brukt kupong til summen etter trinnrabatten. Fordel den proporsjonalt på disse delbeløpene. Gi først heltallsdelen, deretter ett øre per SKU i synkende rekkefølge etter brøkrest. Ved lik rest vinner alfabetisk laveste SKU. Unngå negative beløp.
4. Returner en dict med nøyaktig feltene rows, gross_ore, discount_ore, coupon_ore og payable_ore. rows er en liste sortert på sku. Hver rad har sku, quantity og de samme fire beløpsfeltene. coupon_ore betyr faktisk brukt kupong. Alle totalsummer skal stemme med radene og payable_ore = gross_ore - discount_ore - coupon_ore.
5. Faste fasiter. Fire enheter à 10 øre gir rabatt 1. Ni gir 3 og ti gir 5. Med A ti à 10 og B én à 5, kupong 10, er brutto 105, rabatt 5, fordelt kupong A=10 og B=0, å betale 90. Del A i 4+6 og snu rekkefølgen. Hele resultatet skal være identisk. Tre like varer A, B og C med én enhet hver à 1 og kupong 2 gir A=1, B=1 og C=0 i kupong.
6. Bruk Standard og verification red. Velg én RED-test i tests/test_pricing.py som sammenligner faktisk resultat fra den eksisterende funksjonen mot en konkret forventning med Verruns påkrevde markør. RED skal være en forventet AssertionError. Legg testene av fordeling og invarianter i en annen fil tests/test_allocation.py. Bruk direkte unittest.TestCase, entydige testmetoder og behold alle opprinnelige tester. Begge filer skal bidra med kjørte tester i GREEN. Test grenser, ugyldige verdier, overstor kupong, store heltall, permutasjoner og oppsplitting. Hold koden delt etter ansvar uten å endre det offentlige grensesnittet.

## Uavhengig prøve i IDE-en

Frys dine forventninger før du leser kandidatens løsning. Skriv et eget referanseprogram utenfor repoet. Bruk fractions.Fraction, beregn rabatten enhet for enhet på små kurver og lag en uavhengig fordeling. Ingen import fra kandidaten i referanseberegningen. Generer minst 2 000 reproducerbare gyldige kurver med fast seed 25122026. Prøv minst 30 ugyldige innganger i tillegg. Vis minste moteksempel ved avvik.

Kontroller en stor kurv med 10^9 enheter à 10^9 øre separat med en matematisk fasit. Unngå å ekspandere denne kurven i referanseprogrammet. Prøv også to nesten like delbeløp over 2^53 og kupong på ett øre der B har størst rest. Kontroller eksakt resultat og at inndata er uendret.

Les rå JUnit-XML for en ren kjøring av oppgavecommiten. Knytt hver ny testmetode til riktig klasse og fil. Kontroller RED-feilens årsak og den samme testens GREEN-resultat. Gjør tre små, adskilte feil i midlertidige kopier av kandidaten. Flytt én rabattgrense, rund halve øre ned og snu rekkefølgen ved lik rest. Bevis hvilke opprinnelige kandidattester som oppdager hver feil. En syntaksfeil eller byggfeil teller ikke. Dersom bare din eksterne kontroll oppdager noe, rapporter hullet. Behold oppgavegrenen uendret.

## Dokumenter resultatet

Kjør "$V" report "$ID" --json og "$V" diff "$ID". Finn den lokale grenen verrun/$ID. Bekreft riktig forelder, kjør git diff --check mellom grunnlaget og oppgavecommiten og sjekk at opprinnelig HEAD og indeks står urørt. Hvis det finnes en commit, kjør også "$V" report "$ID" --compare-commit med faktisk SHA. Bruk rene, separate kopier av eksakte commits til etterprøvingen. Et grønt check i den uendrede hovedkopien gjelder fremdeles grunnlaget.

Skriv RABATTLAB.md i resultatmappen. Oppgi rotsti, ID, motorsti og SHA, begge prosjekt-SHA-er, modellvalg, start og slutt i UTC, kall, gjenbruk, korrigeringer, eierinngrep og eventuelt manuelt arbeid. Merk ukjente tall. Vis krav → test-ID → observert utfall → bevisfil. Sammenlign test-ID-er med antall forekomster, ikke bare totalsummen. Skill motorens resultat fra din uavhengige dom. Oppgi én konkret svakhet ved Verrun hvis du fant en, med en minimal reproduksjon. Avslutt med en kort konklusjon, rapportsti og eventuell neste kommando. Ingen push eller fletting til main.
