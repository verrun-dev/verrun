Du er teknisk leder og uavhengig tester for Verrun. Bruk Orchestrator med Gemini Carbon High hvis tilgjengelig. Bruk ellers Carbon og oppgi faktisk modell. Du får tre prioriterte oppgaver og én avsluttende prøve. Lever kjørbar kode, reproduksjoner og målte resultater. Målet er at jeg skal kunne følge to samtidige Verrun-oppgaver på én Mac og stole på begge leveransene.

## Første kontroll

Start i ~/git/verrun. Les AGENTS.md, docs/VEIKART-2026-12-24.md, docs/VERIFISERT-KJORING-TRE-GREP-2026-12-25.md og build/samarbeid/utkast/verrun-21-carbon/KONTROLLRAPPORT.md. Les Astras green-testkrav.md og green-klassifisering.md under build/samarbeid/utkast/astra-ultra-01/. Kontroller siste 30 commits, faktisk Git-rot, felles Git-mappe, HEAD, origin/main og lokale endringer. Hent origin/main. Opprett en egen arbeidskopi på en ny gren fra nyeste origin/main for direkte kodeendringer. Ikke bruk en eldre antigravity-kopi ukritisk. Bevar andres arbeid og avklar filoverlapp med aktive oppgaver.

Referansen er 03220563fd45fdf9f4ad203b03650d8a744f9ec4. Fable har skilt ut regler for godkjenning, stopp og gjenbruk. Astra har samlet GREEN-krav. PR #7 er et eget arbeid med målinger. Ikke flett eller dupliser den. Jeg lager to testprosjekter i Antigravity IDE samtidig. Bruk egne, midlertidige prøveprosjekter til jeg gir deg stiene til mine.

Les faktisk gjenstående Gemini-kvote og tidspunkt for nullstilling hvis det vises. Oppgi «ukjent» der du ikke kan måle. Sett av minst en femtedel av tilgjengelig tid og kapasitet til integrasjon, motprøver og rapport. Sjekk forbruk etter hvert grep. Prioriter ferdige, etterprøvbare resultater. Ingen overgang til betalte API-er eller andre abonnementer. Kjør uavhengige analyser parallelt, men koordiner hvem som skriver hver fil. Bare ett tungt bygg om gangen på Mac-en.

## 1. Stans falsk GREEN ved første kjøring og ved gjenopptak

Gjenskap C21-01 på din faktiske start-SHA. Lag en rød test før retting. Fil A kjører én ny metode. Fil B inneholder en test som ville feilet, men mangler i rapporten. Prøv Python med direkte TestCase, indirekte arv og frittstående testfunksjon. Prøv Java og Kotlin med vanlig Test, Spec og IT, også i feil modul eller rapportgruppe. Prøv samme klassenavn i to moduler. Ta med en ren hjelpefil som positiv kontroll.

Spor feature_evidence.py, green_requirements.py og workflow_verification.py gjennom både ferskt bygg og checked_quality_records. Én grønn metode i A skal aldri alene bevise B. Knytt bevis til riktig fil, kandidat, metode og rapportgruppe der det er mulig. Ved uklar identitet skal motoren forklare hvilket bevis eller oppsett som mangler. En hjelpefil uten tester skal fortsatt virke. Del beslutningen mellom ferskt bygg og gjenbruk. Test gamle kontrollpunkter, endret kandidat og endret konfigurasjon. Gjenbruk av gyldige bevis skal fortsatt spare bygg.

Ta C21-03 i en separat, liten endring dersom du kan reprodusere den. Skill Java Maven CompilationFailureException fra Kotlin MojoFailureException. Prøv også blandet produksjonsfeil, avkortet diagnostikk og miljøfeil. Ikke send en uklar feil automatisk til testskriveren.

## 2. Stopp foreldede bevis og feil belastning av budsjettet

Lag en matrise over endret spesifikasjon, ny baseline, ny godkjenning og reverify. For hver overgang skal du vise hvilke data som beholdes som historikk, hvilke som kan gjenbrukes og hvilke som ikke lenger får styre oppgaven. Gjenskap C21-05 med finding_registry, writer_reports, plan_files, security_final_review og auto_recheck. Test at eldre state.json fortsatt kan leses. Kontroller både lagret tilstand, rapport og neste handling etter ny innlesing.

Kontroller også veikartets eksisterende eierkrav for autoritativ OpenAPI-kontrakt sammen med registrert migrering. Prøv omfangsutvidelse og gjenopptak etter flyttet baseline. Terminal, IDE og JSON skal være enige om stoppårsaken og neste tillatte handling. Et gammelt ja skal aldri gi ny fullmakt.

Prøv feil ved opprettelse av snapshot, avbrudd før og etter reell modellstart, gjenbruk av svar og gjenopptak av en reservert runde med to skrivere. Hvis modellen aldri startet, skal starttelleren stå urørt. En faktisk start skal telles nøyaktig én gang. Hvis et prosesskrasj gjør utfallet ukjent, vis usikkerheten og krev avklaring før en ny belastning. Samtykke og budsjett må fortsatt være avklart før modellen starter.

Prøv C21-02 ved å endre én fil om gangen i en midlertidig kopi. Sammenlign guarded_sources og policy_hash for Fast og Standard. Skill håndheving av bevis fra visning og statistikk. Følg reglene for beskyttede filer. Legg nødvendige endringer i godkjenningsgrunnlaget i et separat, begrunnet forslag med konsekvenser for åpne oppgaver. Ikke utvid hashen til hele motoren. Ikke svekk tester, godkjenningsregler eller isolasjon.

## 3. Bevis to samtidige kjøringer på én Mac

Bruk Agent of Empires som valgfri terminalstyring uten avhengighet i motoren. Kontroller aoe, tmux, versjoner og lokal hjelp. Hvis noe mangler, gjennomfør først en prosessbasert prøve med standardbiblioteket og lever en konkret installasjons- og oppstartsoppskrift. Skill resultatene for prosesser, tmux og AoE. Ikke installer globalt, åpne nettjenester eller kopier innlogginger og samtykker.

Kjør `python3 -B ~/git/verrun/build/carbon-probe/sessions.py` med din nye arbeidskopi som gjeldende mappe. Utvid til to uavhengige Verrun-prosesser i samme prøveprosjekt med hver sin ID, separat terminal og uendret HEAD. Ikke opprett ett AoE-worktree per Verrun-oppgave i dette tilfellet. Ved direkte redigering fra to kodeagenter skal hver agent ha sin egen arbeidskopi. Sammenlign også to separate Git-repoer. Gjenskap kollisjonen når to ferske worktrees får samme ID i et felles Git-repo.

Bruk falske tilbydere, ekte midlertidige Git-repoer og deterministiske barrierer. Vis overlapp i tid uten å basere testen på sleep. Før begge oppgaver helt frem til verifiserte oppgavegrener. Avbryt A og la B fullføre. Gjenoppta A uten tap av godkjenninger eller doble kall. Prøv samtidig start på samme ID, flyttet HEAD, delt fil, avslått godkjenning og oppbrukt kvote. Kontroller at ingen gren overskrives og at arbeidskopi og indeks forblir urørt. Vent med integrasjon til begge er ferdige.

Sammenlign terminalen og AoE mot verrun status ID --json. Vis et gammelt spørsmål over ny fremdrift, og gammel fremdrift over et nytt spørsmål. Ingen generell regel for running eller waiting får skjule et nytt eierkrav. Ingen automatiske ja-svar. Eventuell mobilprøve er et separat, senere valg med privat tailnet, autentisering og lesetilgang først.

Gi meg to konkrete oppgaver for IDE-en. Prosjekt A er en ny Python-funksjon som priser et kjøp med en trinnvis rabatt. Prøv grenseverdier, ugyldig antall og avrunding i øre. Prosjekt B er Kotlin/Spring Boot med en eksisterende beregning som skal trekkes ut fra to kallere under preserve. Sammenlign offentlig svar, feilsvar og test-ID-er mot originalen. Bruk to forskjellige Git-repoer og registrer rotsti, oppgave-ID, SHA og tilstand for hver. Skill byggmiljøfeil fra kodefeil. Bruk syntetiske data og la meg styre de virkelige modellkjøringene.

## Avsluttende prøve dersom de tre grepene er grønne

Prøv en leveranse på 20 reelle produksjonsfiler i to avhengige ledd på 10 + 10. Tell også testfiler, dokumenter og automatisk tillagte filer. Bruk --requires-source når andre ledd trenger innhold fra første. Vis hvorfor --depends-on alene ikke garanterer innholdet. Hold dagens filgrenser. Stopp og gjenoppta mellom leddene. Kjør én samlet verifikasjon, og injiser en feil som bare finnes i kombinasjonen. Ingen påstand om støtte for 20 filer før prøven er gjennomført. Skill denne sekvensielle prøven fra de to parallelle oppgavene.

## Levering

Mål antall falske godkjenninger, feilaktige avslag, doble kall, eierinngrep, aktiv tid og total tid. Sammenlign sekvensiell og parallell kjøring på samme utgangspunkt. Oppgi konkrete bevis per påstand, også når du motbeviser tidligere rapporter. Skill syntetiske resultater fra reell bruk i IDE-prosjektene. En lokal prøve med falske tilbydere er verdifull uten å være en reell modellpilot.

Bare Python 3.11+ og standardbibliotek i Verrun. Ingen ekte modeller, leverandør-CLI-er eller nettverk i testene. Hvis brukerens globale Git-regler ignorerer .gitignore i testrepoer, bruk midlertidig HOME og XDG_CONFIG_HOME bare for testkommandoen. Kjør målrettede tester underveis og hele suiten parallelt fra roten på ferdig kode. La Git-status være i ro under hele kjøringen.

```sh
python3 -B src/verrun/unittest_junit.py --output build/tests.xml --jobs 0 --discover tests
```

Krev kjørte tester, null feil og null hopp. Sammenlign test-ID-er og forekomster, kjør git diff --check, test installert hjul i et midlertidig miljø og dokumenter policy-hash før og etter. Bevar offentlig oppførsel utenfor de dokumenterte feilrettingene.

Lever tre prioriterte grep i én kort rapport med før/etter-tabell, diagram, kommandoer, SHA-er og tydelig anbefaling om hvorvidt jeg kan kjøre to oppgaver samtidig. Legg ved et startkort for de to IDE-prosjektene. Oppgi hva du faktisk gjennomførte, hva som gjenstår og hvorfor. Lag separate commits for selvstendige, grønne endringer. Ingen automatisk fletting av andres grener eller endring av aktiv motor. Rapporter lokal status uten å vente på GitHub CI.
