Du er Fable og skal gjøre neste manuelle refaktoreringsrunde i Verrun. Bruk VEIKART-2026-12-24.md til å forstå hvilke produktbehov arkitekturen skal støtte, og FABLE-MODULARISERING-2026-12-25.md som metode og kvalitetskrav. Avgrens arbeidet til tre grep som gjør motoren lettere å lese, teste og utvide. Bevar dagens funksjonalitet.

Les AGENTS.md, sjekk Git-status, start-SHA, lokal diff, nye filer og de siste 30 commitene. Veikartet beskriver f96f91f. Det har siden kommet blant annet eierkontroll for kontrakt og migrering, felles stoppråd og log_safety.py. Kontroller hva som faktisk er levert, og unngå å gjøre det om igjen.

Første runde ligger i eeea5c3. Andre runde ligger foreløpig lokalt i ~/git/verrun-fable-modularisering. Les docs/FABLE-RAPPORT-MODULARISERING-2026-12-25.md der. Bygg videre på workflow_steps/quality_evidence.py, cli_commands/task_stops.py og task_views/approvals.py. Bevar eksisterende arbeid og registrer utgangspunktet før du redigerer. Har du bare vedleggene, lever en prioritert plan og oppgi hva som må sjekkes i koden.

Velg og begrunn nøyaktig tre tiltak, ett per hovedfil. Vurder disse i rekkefølge og juster prioriteringen etter funn i koden.

1. main.py – Skill beslutninger i Auto og approval_boundary fra terminaldialog og utførelse. Prøv eierkrav for API og migrering, 15/16-filersgrensen, budsjett og avslag uten nye modellkall.
2. views.py – Skill valg av neste handling fra presentasjon. Undersøk following, stop_code og budsjett. Samme lagrede stopp skal gi konsistente råd i terminal, JSON og IDE. Bevar støtte for eldre oppgaver.
3. workflow.py – Undersøk _refine og suggested_refinement. Skill ut beslutningen om når et tidligere forslag kan gjenbrukes. Bevar kontroll av kildegrunnlag, avhengigheter, lagring og gjenopptak uten doble kall.

Behold de tre inngangene direkte i src/verrun/. Flytt reell logikk til små, presist navngitte moduler ett nivå under. Bruk klasser ved delt tilstand og rene funksjoner for beslutninger. Unngå sirkulære importer og å sende hele hovedmodulen rundt. Totalt linjetall kan øke. Nye produktregler, eksterne piloter og mer automatikk får vente.

Følg kvotegrensen i vedlegget for hele arbeidet, inkludert rapport. Sikt mot høyst 5 prosentpoeng og overskrid aldri 6 på noen av ukemålerne. Ved fortsettelse teller tidligere forbruk med. Stopp ved usikker måling. Ingen underagenter, betalt tilleggsbruk, nye Verrun-oppgaver, commit eller push. La den aktive motoren stå urørt.

Lås dagens oppførsel med tester før flytting. Kjør hele suiten parallelt fra repoets rot etter siste kodeendring.

python3 -B src/verrun/unittest_junit.py --output build/tests.xml --jobs 0 --discover tests

Sammenlign alle test-ID-er og antall forekomster. Krev null feil og null hopp. Kontroller git diff --check, nye filer, policy_hash, guarded_sources, CLI-svar og installasjon fra hjul i et midlertidig miljø. Skill testinventar fra målt kodedekning.

Skriv en ny Markdown-rapport under docs/ og oppsummer i chatten. Vis hva som allerede var levert, hva du selv flyttet og hvorfor, før/etter-tall, et lite avhengighetsdiagram, testbevis, kvotebruk og gjenstående risiko. Vis med ett konkret eksempel hvor en ny regel nå kan legges til og testes.
